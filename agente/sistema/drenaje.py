"""Drenado real de ``cola_salida`` + reintento de ``ColaFotosPersistida``.

Los eventos y las órdenes ya se publicaron al broker local; al drenar NO se
reemiten. Lo que depende del enlace es el análisis (LLM externo) y el análisis
de foto (visión): se re-ejecutan una vez, con idempotencia, respetando el
orden. Un ítem que falla queda ``pendiente`` y se detiene el drenado sin
perder nada; el despacho corre en un hilo aparte (nunca en el de ``SondaEnlace``)
con ``deadline`` (``control_flujo.ControlProceso``) y se puede detener al cerrar.
Cada reintento se registra en ``decisiones`` (paso, resultado, duración).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from planta_contrato import EventoSistema, NotaRecorrida

from .backoff import BackoffCircuitBreaker
from .causas import Causa
from .config import (
    BACKOFF_BASE_S,
    BACKOFF_CAP_S,
    BACKOFF_JITTER,
    BREAKER_FAILURE_THRESHOLD,
    BREAKER_RESET_TIMEOUT_S,
    FLUJO_LIMITE_S,
)
from .control_flujo import ControlProceso
from .fotos import ColaFotosPersistida, TrabajoFotoPendiente, descargar_foto
from .heartbeat import ColaPendientes, EntradaSalida
from .llm import AnalizadorLLM, _serializar
from .repositorio_decisiones import RegistroDecisiones, registrar_directo
from .sugerencias import RESULTADO_LLM_DESHABILITADO, RESULTADO_OK, Sugerencias
from .vision import AnalizadorVision

log = logging.getLogger(__name__)

PASO_REINTENTO = "drenaje_reintento"
PASO_REINTENTO_FOTO = "drenaje_reintento_foto"

TIPO_ANALISIS = "analisis"
TIPO_EVENTO = "evento"
TIPO_ORDEN = "orden"
TIPOS_FOTO = frozenset({"foto", "fotos"})

RESULTADO_CONFIRMADO = "confirmado"

# Sin reemisión al broker local: ya se publicó; sin re-ejecución; sin perder nada.
CONFIRMAR_SIN_REEMITIR = (
    "evento/orden ya publicado al broker local; el drenado solo confirma, no reemite"
)


class FalloItem(Exception):
    pass


class DrenajeDetenido(Exception):
    pass


@dataclass
class _ContextoItem:
    correlation_id: str
    tipo: str
    id: str


def _json(texto: str) -> dict[str, Any]:
    try:
        valor = json.loads(texto or "{}")
    except (TypeError, ValueError):
        return {}
    return valor if isinstance(valor, dict) else {}


def _causa_de(dato: Any) -> Causa | None:
    if not isinstance(dato, dict):
        return None
    try:
        return Causa(
            codigo_falla=str(dato.get("codigo_falla", "")),
            descripcion=str(dato.get("descripcion", "")),
            evidencia=tuple(dato.get("evidencia") or ()),
            faltantes=tuple(dato.get("faltantes") or ()),
            tarea_codigo=dato.get("tarea_codigo"),
            equipo_orden=str(dato.get("equipo_orden", "")),
            citas=tuple(dato.get("citas") or ()),
            accion=str(dato.get("accion", "")),
            genera_orden=bool(dato.get("genera_orden", False)),
            ejecutor=str(dato.get("ejecutor", "")),
            antecedentes=tuple(dato.get("antecedentes") or ()),
        )
    except Exception:
        return None


def _evento_de(dato: Any) -> EventoSistema | None:
    if not isinstance(dato, dict):
        return None
    try:
        return EventoSistema.model_validate(dato)
    except Exception:
        return None


class DespachadorDrenaje:
    def __init__(
        self,
        *,
        cola_salida: ColaPendientes,
        analizador_llm: AnalizadorLLM | None,
        analizador_vision: AnalizadorVision | None,
        cola_fotos: ColaFotosPersistida | None,
        sugerencias: Sugerencias,
        registro: RegistroDecisiones | None,
        llm_habilitado: bool,
        al_dano_estructural: Callable[[NotaRecorrida, str], None] | None = None,
        deadline_s: float = FLUJO_LIMITE_S,
        descargar: Callable[..., Any] = descargar_foto,
        breaker: BackoffCircuitBreaker | None = None,
    ) -> None:
        self._cola = cola_salida
        self._analizador_llm = analizador_llm
        self._analizador_vision = analizador_vision
        self._cola_fotos = cola_fotos
        self._sugerencias = sugerencias
        self._registro = registro
        self._llm_habilitado = llm_habilitado
        self._al_dano_estructural = al_dano_estructural
        self._deadline_s = deadline_s
        self._descargar = descargar
        self._breaker = breaker or BackoffCircuitBreaker(
            failure_threshold=BREAKER_FAILURE_THRESHOLD,
            reset_timeout_s=BREAKER_RESET_TIMEOUT_S,
            backoff_base_s=BACKOFF_BASE_S,
            backoff_cap_s=BACKOFF_CAP_S,
            jitter=BACKOFF_JITTER,
            registro=registro,
            correlation_id="drenaje_cola",
        )
        self._lock = threading.RLock()
        self._detener = threading.Event()
        self._hilo: threading.Thread | None = None
        # Fotos ya reintentadas en esta pasada de drenado: re-ejecutar una vez.
        self._fotos_intentadas: set[str] = set()

    def recuperar(self) -> None:
        self._breaker.record_success()
        self.disparar()

    def disparar(self) -> None:
        """Dispara el drenado en un hilo aparte; nunca bloquea al hilo de la sonda."""
        with self._lock:
            if self._detener.is_set():
                return
            if self._hilo is not None and self._hilo.is_alive():
                return
            self._hilo = threading.Thread(
                target=self._correr, name="drenaje-cola", daemon=True
            )
            self._hilo.start()

    def _correr(self) -> None:
        self._fotos_intentadas = set()
        if self._detener.is_set():
            return
        if not self._breaker.allow():
            self._agendar_reintento(self._breaker.retraso_proximo(0.0))
            return
        try:
            self._cola.drenar()
            self._reintentar_fotos_pendientes()
        except Exception as exc:
            if not self._detener.is_set():
                self._breaker.record_failure(type(exc).__name__)
                self._agendar_reintento(self._breaker.retraso_proximo(0.0))
            log.exception("falló el drenaje de cola_salida")
            return
        if self._cola.cantidad() == 0:
            self._breaker.record_success()
        else:
            self._breaker.record_failure("cola_salida_pendiente")
            self._agendar_reintento(self._breaker.retraso_proximo(0.0))

    def _agendar_reintento(self, espera_s: float) -> None:
        if self._detener.is_set():
            return
        timer = threading.Timer(max(0.0, espera_s), self.disparar)
        timer.daemon = True
        timer.start()

    def detener(self) -> None:
        self._detener.set()

    def esperar(self, timeout_s: float | None = None) -> None:
        hilo = self._hilo
        if hilo is not None:
            hilo.join(timeout=timeout_s)

    @property
    def activo(self) -> bool:
        hilo = self._hilo
        return bool(hilo is not None and hilo.is_alive())

    def despachar(self, entrada: EntradaSalida) -> None:
        """Callback ``drenar=`` de ``ColaPendientes``; corre en el hilo de drenaje."""
        tipo = (entrada.tipo or "").strip().lower()
        payload = _json(entrada.payload)
        correlation_id = str(payload.get("correlation_id") or entrada.id)
        ctx = _ContextoItem(correlation_id=correlation_id, tipo=tipo or "?", id=entrada.id)
        inicio = time.perf_counter()
        control = ControlProceso(
            correlation_id=correlation_id,
            registro=self._registro,
            limite_s=self._deadline_s,
        )
        resultado = RESULTADO_OK
        try:
            if self._detener.is_set():
                raise DrenajeDetenido()
            if control.verificar("drenaje:inicio"):
                raise FalloItem("deadline al iniciar el reintento")
            resultado = self._ejecutar(tipo, entrada, payload, ctx, control)
            if self._detener.is_set():
                raise DrenajeDetenido()
            if control.verificar("drenaje:fin"):
                raise FalloItem("deadline al terminar el reintento")
        except Exception as exc:
            resultado = f"error:{type(exc).__name__}"
            registrar_directo(
                self._registro,
                correlation_id=correlation_id,
                paso=PASO_REINTENTO,
                argumentos={
                    "resultado": resultado,
                    "tipo": ctx.tipo,
                    "id": ctx.id,
                    "detalle": str(exc)[:200],
                },
                duracion_ms=max(0, int((time.perf_counter() - inicio) * 1000)),
            )
            raise
        registrar_directo(
            self._registro,
            correlation_id=correlation_id,
            paso=PASO_REINTENTO,
            argumentos={"resultado": resultado, "tipo": ctx.tipo, "id": ctx.id},
            duracion_ms=max(0, int((time.perf_counter() - inicio) * 1000)),
        )

    def _ejecutar(
        self,
        tipo: str,
        entrada: EntradaSalida,
        payload: dict[str, Any],
        ctx: _ContextoItem,
        control: ControlProceso,
    ) -> str:
        if tipo == TIPO_ANALISIS:
            return self._reanalizar_analisis(entrada, payload, control)
        if tipo in TIPOS_FOTO:
            # foto/fotos: re-análisis de visión por ColaFotosPersistida; el orden
            # en cola_salida se confirma. Una foto que sigue fallando queda en
            # ColaFotosPersistida (no se pierde) sin bloquear el orden.
            try:
                self._reintentar_fotos_pendientes()
            except Exception:
                log.exception("reintento de foto pendiente; queda en ColaFotosPersistida")
            return RESULTADO_OK
        # evento / orden (y desconocidos): NO reemitir, NO publicar, NO modificar
        # una orden ya publicada. El broker local ya recibió el mensaje original;
        # solo se confirma para que el drenado en orden pueda avanzar.
        return RESULTADO_CONFIRMADO

    def _reanalizar_analisis(
        self, entrada: EntradaSalida, payload: dict[str, Any], control: ControlProceso
    ) -> str:
        correlation_id = str(payload.get("correlation_id") or entrada.id)
        equipo = str(payload.get("equipo") or "")
        analizador = self._analizador_llm
        if not self._llm_habilitado or analizador is None:
            self._sugerencias.guardar(
                correlation_id=correlation_id,
                equipo=equipo or None,
                tipo=TIPO_ANALISIS,
                resultado=RESULTADO_LLM_DESHABILITADO,
                analisis=None,
            )
            return RESULTADO_LLM_DESHABILITADO
        evento = _evento_de(payload.get("evento"))
        if evento is None:
            raise FalloItem("payload sin evento reconstruible")
        evidencia = payload.get("evidencia")
        historial = payload.get("historial") or payload.get("antecedentes") or []
        crudos = payload.get("causas") or payload.get("candidatas") or []
        causas = [c for c in (_causa_de(d) for d in crudos) if c is not None]
        analisis = analizador.analizar(
            evento=evento,
            evidencia=evidencia,
            historial=historial,
            causas=causas,
            registro=self._registro,
        )
        if analisis is None:
            raise FalloItem("el análisis no produjo sugerencia")
        self._sugerencias.guardar(
            correlation_id=correlation_id,
            equipo=equipo or None,
            tipo=TIPO_ANALISIS,
            resultado=RESULTADO_OK,
            analisis=analisis,
        )
        return RESULTADO_OK

    def _reintentar_fotos_pendientes(self) -> None:
        if self._cola_fotos is None:
            return
        for tarea in self._cola_fotos.pendientes():
            if self._detener.is_set():
                raise DrenajeDetenido()
            clave = f"{tarea.nota.id}:{tarea.url}"
            if clave in self._fotos_intentadas:
                continue  # una sola vez por pasada; la siguiente corrida reintenta
            self._fotos_intentadas.add(clave)
            self._reintentar_tarea_foto(tarea)

    def _reintentar_tarea_foto(self, tarea: TrabajoFotoPendiente) -> None:
        nota = tarea.nota
        url = tarea.url
        inicio = time.perf_counter()
        correlation_id = nota.id
        resultado = RESULTADO_OK
        try:
            if self._analizador_vision is None:
                raise FalloItem("analizador de visión no disponible")
            foto = self._descargar(nota.id, url)
            analisis = self._analizador_vision.analizar(foto, items=[], texto="")
            if getattr(analisis, "pendiente", True):
                raise FalloItem("el análisis de foto sigue pendiente")
            if self._cola_fotos is not None:
                self._cola_fotos.retirar(nota.id, url)
            if getattr(analisis, "dano_estructural_grave", False):
                if self._al_dano_estructural is not None:
                    self._al_dano_estructural(nota, "")
        except Exception as exc:
            resultado = f"error:{type(exc).__name__}"
            registrar_directo(
                self._registro,
                correlation_id=correlation_id,
                paso=PASO_REINTENTO_FOTO,
                argumentos={"resultado": resultado, "url": url, "detalle": str(exc)[:200]},
                duracion_ms=max(0, int((time.perf_counter() - inicio) * 1000)),
            )
            raise
        registrar_directo(
            self._registro,
            correlation_id=correlation_id,
            paso=PASO_REINTENTO_FOTO,
            argumentos={"resultado": resultado, "url": url},
            duracion_ms=max(0, int((time.perf_counter() - inicio) * 1000)),
        )
