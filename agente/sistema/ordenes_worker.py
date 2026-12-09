from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from planta_contrato import (
    EventoSistema,
    MensajeTablet,
    NotaRecorrida,
    OrdenSistema,
    Topicos,
)

from . import tools
from .causas import EvidenciaEquipo
from .catalogo import EstadoPlanta
from .corte import mensaje_corte
from .flujo import CatalogoFlujo, CatalogoTools, ResultadoFlujo
from .flujo import procesar as procesar_flujo
from .llm import AnalizadorLLM
from .ordenes import ErrorEstadoEsperado, RepositorioOrdenes, publicar_orden
from .repositorio_decisiones import (
    MODELO_CONTROL,
    RegistroDecisiones,
    argumentos_historial_ordenes,
    medir_y_registrar,
    registrar_directo,
    registrar_herramienta,
)
from .repositorio_ordenes import ErrorPersistenciaOrden
from .tools import ErrorInfo

log = logging.getLogger(__name__)

ClaveOrden = tuple[str, frozenset[str]]
REINTENTOS_PUBLICAR_ORDEN = 3
ESPERA_PUBLICAR_ORDEN_S = 2


@dataclass(frozen=True)
class TrabajoOrden:
    evento: EventoSistema
    evidencia: EvidenciaEquipo
    fotos_pendientes_de_analisis: bool = False
    sin_llm: bool = False


def _historial_por_equipo(
    equipo: str,
    correlation_id: str,
    registro: RegistroDecisiones | None = None,
) -> Sequence[Any]:
    respuesta = registrar_herramienta(
        registro,
        correlation_id,
        "historial_ordenes",
        argumentos_historial_ordenes(equipo),
        tools.historial_ordenes,
        equipo,
        registro=registro,
        correlation_id=correlation_id,
    )
    return list(respuesta.ordenes)


def _nota_de_evento(evento: EventoSistema) -> NotaRecorrida:
    nota_id = evento.nota_ids[0] if evento.nota_ids else evento.id
    return NotaRecorrida(
        id=nota_id,
        ts=evento.ts,
        operador="agente",
        audio_url=None,
        fotos=[],
        recorrida_id=evento.id,
    )


class WorkerOrdenes(threading.Thread):
    def __init__(
        self,
        publicador: Callable[[str, Any], None],
        repositorio: RepositorioOrdenes,
        *,
        catalogo: CatalogoFlujo | None = None,
        estado_bombas: Callable[[], dict[str, str] | None] | None = None,
        historial: Callable[[str], Sequence[Any]] | None = None,
        procesar: Callable[..., ResultadoFlujo] | None = None,
        registro: RegistroDecisiones | None = None,
        analizador: AnalizadorLLM | None = None,
    ) -> None:
        super().__init__(name="ordenes", daemon=True)
        self._publicador = publicador
        self._repositorio = repositorio
        self._catalogo = catalogo if catalogo is not None else CatalogoTools()
        estado = EstadoPlanta()
        self._estado_bombas = (
            estado_bombas if estado_bombas is not None else estado.estado_bombas
        )
        self._historial_fn = historial
        self._procesar = procesar if procesar is not None else procesar_flujo
        self._registro = registro
        self._analizador = analizador
        self._cola: queue.Queue[TrabajoOrden | None] = queue.Queue()
        self._cache: dict[ClaveOrden, str] = {}
        self._lock = threading.Lock()

    def encolar(
        self,
        evento: EventoSistema,
        evidencia: EvidenciaEquipo,
        fotos_pendientes_de_analisis: bool = False,
    ) -> None:
        self._encolar(evento, evidencia, fotos_pendientes_de_analisis, False)

    def encolar_sin_llm(
        self,
        evento: EventoSistema,
        evidencia: EvidenciaEquipo,
        fotos_pendientes_de_analisis: bool = False,
    ) -> None:
        self._encolar(evento, evidencia, fotos_pendientes_de_analisis, True)

    def _encolar(
        self,
        evento: EventoSistema,
        evidencia: EvidenciaEquipo,
        fotos_pendientes_de_analisis: bool,
        sin_llm: bool,
    ) -> None:
        self._cola.put_nowait(
            TrabajoOrden(
                evento,
                evidencia,
                fotos_pendientes_de_analisis,
                sin_llm,
            )
        )

    def detener(self) -> None:
        self._cola.put_nowait(None)

    def run(self) -> None:
        while True:
            trabajo = self._cola.get()
            try:
                if trabajo is None:
                    return
                self._procesar_trabajo(trabajo)
            except ErrorInfo as exc:
                log.warning("corte por herramienta: %s %s", exc.codigo, exc.mensaje)
                registrar_directo(
                    self._registro,
                    correlation_id=trabajo.evento.id,
                    paso="tool_timeout",
                    modelo=MODELO_CONTROL,
                    herramienta=exc.codigo,
                    argumentos={
                        "resultado": "corte",
                        "codigo": exc.codigo,
                        "mensaje": exc.mensaje,
                    },
                )
                self._avisar_corte(trabajo, "api")
            except Exception:
                log.exception("falló la generación de orden")
            finally:
                self._cola.task_done()

    @staticmethod
    def _clave(orden: OrdenSistema) -> ClaveOrden:
        return (orden.equipo, frozenset(orden.tareas))

    def _ya_abierta(self, orden: OrdenSistema) -> bool:
        clave = self._clave(orden)
        try:
            abiertas = list(self._repositorio.ordenes_abiertas(orden.equipo))
        except Exception:
            log.exception("no se pudieron consultar las órdenes abiertas")
            with self._lock:
                return clave in self._cache
        claves = {self._clave(abierta) for abierta in abiertas}
        with self._lock:
            viejas = [
                clave_cache
                for clave_cache in self._cache
                if clave_cache[0] == orden.equipo and clave_cache not in claves
            ]
            for clave_cache in viejas:
                self._cache.pop(clave_cache, None)
            for abierta in abiertas:
                self._cache.setdefault(self._clave(abierta), abierta.id)
            return clave in self._cache

    def _estado_actual(self) -> dict[str, str] | None:
        try:
            return self._estado_bombas()
        except Exception:
            log.exception("no se pudo leer el estado de las bombas")
            return None

    def _avisar_corte(self, trabajo: TrabajoOrden, motivo: str) -> None:
        try:
            self._publicador(
                Topicos.TABLET, mensaje_corte(_nota_de_evento(trabajo.evento), motivo)
            )
        except Exception:
            log.exception("no se pudo avisar el corte %s a la tablet", motivo)

    def _avisar_tablet(self, trabajo: TrabajoOrden, texto: str) -> None:
        evento = trabajo.evento
        nota_id = evento.nota_ids[0] if evento.nota_ids else evento.id
        try:
            self._publicador(
                Topicos.TABLET,
                MensajeTablet(
                    id=str(
                        uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"pia3:cuota:{evento.id}:{texto}",
                        )
                    ),
                    ts=datetime.now(timezone.utc),
                    nota_ids=[nota_id],
                    texto=texto,
                    pantalla=None,
                    espera_respuesta=False,
                ),
            )
        except Exception:
            log.exception("no se pudo avisar un mensaje a la tablet")

    def _historial(self, equipo: str, correlation_id: str) -> Sequence[Any]:
        try:
            if self._historial_fn is not None:
                return self._historial_fn(equipo)
            return _historial_por_equipo(equipo, correlation_id, self._registro)
        except ErrorInfo:
            raise
        except Exception:
            log.warning("no se pudo leer el historial de %s; se sigue sin reordenar", equipo)
            return []

    def _procesar_trabajo(self, trabajo: TrabajoOrden) -> None:
        evento = trabajo.evento
        correlation_id = evento.id
        equipo = evento.equipo or ""
        try:
            from .logs import CORRELATION_ID, NOTA_ID, PASO

            contexto_correlation = CORRELATION_ID.set(correlation_id)
            contexto_nota = NOTA_ID.set(evento.nota_ids[0] if evento.nota_ids else evento.id)
            contexto_paso = PASO.set("procesar_orden")
        except Exception:
            contexto_correlation = contexto_nota = contexto_paso = None
        try:
            self._procesar_trabajo_con_contexto(trabajo)
        finally:
            try:
                from .logs import CORRELATION_ID, NOTA_ID, PASO

                if contexto_correlation is not None:
                    CORRELATION_ID.reset(contexto_correlation)
                if contexto_nota is not None:
                    NOTA_ID.reset(contexto_nota)
                if contexto_paso is not None:
                    PASO.reset(contexto_paso)
            except Exception:
                pass

    def _procesar_trabajo_con_contexto(self, trabajo: TrabajoOrden) -> None:
        evento = trabajo.evento
        correlation_id = evento.id
        equipo = evento.equipo or ""
        estado_bombas = self._estado_actual()
        historial = self._historial(equipo, correlation_id)
        opciones: dict[str, Any] = {}
        if self._registro is not None:
            opciones["registro"] = self._registro
        if self._analizador is not None and not trabajo.sin_llm:
            opciones["analizador"] = self._analizador
        else:
            opciones["analizador"] = None
        opciones["notificar_tablet"] = lambda detalle: self._avisar_tablet(
            trabajo, detalle
        )
        resultado = self._procesar(
            evento,
            trabajo.evidencia,
            historial,
            self._catalogo,
            estado_bombas,
            trabajo.fotos_pendientes_de_analisis,
            **opciones,
        )
        log.info("diagnóstico evento=%s equipo=%s historial=%d causas=%s", evento.id, equipo, len(historial), [(c.codigo_falla, c.accion, c.tarea_codigo) for c in resultado.causas])
        if "LIMITE_TIEMPO" in resultado.problemas:
            if resultado.orden is not None:
                try:
                    self._repositorio.guardar(resultado.orden)
                except Exception:
                    log.exception(
                        "no se pudo guardar la orden pendiente del evento %s",
                        evento.id,
                    )
            log.warning("deadline alcanzado en el evento %s; no se publica", evento.id)
            self._avisar_corte(trabajo, "deadline")
            return
        if resultado.orden is None:
            log.info(
                "sin orden para el evento %s: %s", evento.id, resultado.problemas
            )
            return
        orden = resultado.orden
        if self._ya_abierta(orden):
            log.info(
                "orden duplicada omitida id=%s equipo=%s tareas=%s",
                orden.id,
                orden.equipo,
                ",".join(orden.tareas),
            )
            return
        publicada = None
        for intento in range(1, REINTENTOS_PUBLICAR_ORDEN + 1):
            try:
                publicada = medir_y_registrar(
                    self._registro,
                    correlation_id,
                    "publicar_orden",
                    publicar_orden,
                    orden,
                    None,
                    self._publicador,
                    repositorio=self._repositorio,
                    argumentos={
                        "orden_id": orden.id,
                        "evento_ids": list(orden.evento_ids),
                        "estado": orden.estado.value,
                        "equipo": orden.equipo,
                    },
                )
                break
            except ErrorEstadoEsperado as exc:
                log.error("conflicto de estado al publicar orden %s: %s", orden.id, exc)
                return
            except ErrorPersistenciaOrden as exc:
                if intento == REINTENTOS_PUBLICAR_ORDEN:
                    log.error(
                        "no se pudo publicar la orden %s tras %d intentos: %s",
                        orden.id,
                        intento,
                        exc,
                    )
                    return
                log.warning(
                    "falló el intento %d/%d de publicar la orden %s: %s",
                    intento,
                    REINTENTOS_PUBLICAR_ORDEN,
                    orden.id,
                    exc,
                )
                time.sleep(ESPERA_PUBLICAR_ORDEN_S)
        if publicada is not None:
            with self._lock:
                self._cache[self._clave(publicada)] = publicada.id
            log.info(
                "orden publicada id=%s equipo=%s tareas=%s estado=%s",
                publicada.id,
                publicada.equipo,
                ",".join(publicada.tareas),
                publicada.estado.value,
            )
