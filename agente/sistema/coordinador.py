from __future__ import annotations

import logging
import queue
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from planta_contrato import (
    EstadoOrden,
    EventoSistema,
    NotaRecorrida,
    RespuestaOperador,
    TipoEvento,
    Topicos,
)

from .alertas import eventos_seguridad, mensaje_seguridad
from .anomalias_recientes import (
    AlmacenAnomalias,
    anomalia_desde_item,
    equipos_relacionados,
)
from .causas import EvidenciaEquipo
from .ambiguedades import (
    Ambiguedad,
    detectar,
    items_para_b1,
    items_para_pantalla,
)
from .borradores import borrador, items_seguridad, pregunta
from .catalogo import CatalogoPlanta, historian_rango
from .config import PREGUNTA_TIMEOUT_S, SENSORES_ANOMALIA_VENTANA_MIN
from .corte import MAX_CORRECCIONES, mensaje_corte
from .eventos import eventos_parte
from .fotos import AnalisisFoto, ColaFotosPersistida, Foto, asociar_fotos
from .heartbeat import ColaPendientes
from .interpretacion import interpretar
from .limites import avisar_limites, limitar_items, limitar_respuesta
from .mqtt import ClienteMQTT
from .ordenes import (
    RegistroOrdenesMemoria,
    RepositorioOrdenes,
    construir_orden,
    publicar_orden,
)
from .parte import ItemParte, extraer_items
from .repositorio import EstadoNota, RepositorioMemoria
from .repositorio_decisiones import (
    MODELO_CONTROL,
    RegistroDecisiones,
    argumentos_historian,
    correlation_de_orden,
    medir_y_registrar,
    registrar_directo,
    registrar_herramienta,
)
from .seguridad import Deteccion
from .vision import AnalizadorVision, AnalizadorVisionDeshabilitado

log = logging.getLogger(__name__)


class CoordinadorPartes:
    def __init__(
        self,
        cliente: ClienteMQTT,
        repositorio: RepositorioMemoria,
        catalogo: CatalogoPlanta,
        timeout_pregunta_s: float = PREGUNTA_TIMEOUT_S,
        repositorio_ordenes: RepositorioOrdenes | None = None,
        almacen_anomalias: AlmacenAnomalias | None = None,
        encolar_orden: Callable[[EventoSistema, EvidenciaEquipo, bool], None]
        | None = None,
        encolar_orden_sin_llm: Callable[[EventoSistema, EvidenciaEquipo, bool], None]
        | None = None,
        pendientes: ColaPendientes | None = None,
        registro: RegistroDecisiones | None = None,
        analizador_vision: AnalizadorVision | None = None,
        cola_fotos: ColaFotosPersistida | None = None,
    ) -> None:
        self._cliente = cliente
        self._repositorio = repositorio
        self._catalogo = catalogo
        self._timeout_pregunta_s = timeout_pregunta_s
        self._repositorio_ordenes = repositorio_ordenes
        self._registro_ordenes = RegistroOrdenesMemoria()
        self._almacen_anomalias = (
            almacen_anomalias if almacen_anomalias is not None else AlmacenAnomalias()
        )
        self._encolar_orden = encolar_orden
        self._encolar_orden_sin_llm = encolar_orden_sin_llm
        self._pendientes = pendientes
        self._registro = registro
        self._analizador_vision = (
            analizador_vision if analizador_vision is not None else AnalizadorVisionDeshabilitado()
        )
        self._notas_analizadas: set[str] = set()
        self._cola_fotos = cola_fotos
        self._cola: queue.Queue[RespuestaOperador | None] = queue.Queue()
        self._detener = threading.Event()
        self._hilo: threading.Thread | None = None
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.RLock()

    def reanudar_pendientes(self) -> None:
        if self._repositorio_ordenes is None:
            log.warning("sin repositorio de órdenes: no se reanudan pendientes")
            return
        try:
            pendientes = self._repositorio_ordenes.cargar_pendientes()
        except Exception as exc:
            log.error("no se pudieron reanudar órdenes pendientes: %s", exc)
            return
        n_pendientes = 0
        n_borradores = 0
        n_republicadas = 0
        for orden in pendientes:
            correlation_id = (
                orden.evento_ids[0] if orden.evento_ids else orden.id
            )
            if orden.estado == EstadoOrden.pendiente:
                try:
                    publicada = medir_y_registrar(
                        self._registro,
                        correlation_id,
                        "publicar_orden",
                        publicar_orden,
                        orden,
                        None,
                        self._cliente.publicar,
                        self._registro_ordenes,
                        self._repositorio_ordenes,
                        argumentos={
                            "orden_id": orden.id,
                            "evento_ids": list(orden.evento_ids),
                            "estado": orden.estado.value,
                            "equipo": orden.equipo,
                        },
                    )
                except Exception:
                    log.exception(
                        "no se pudo republicar la orden pendiente %s", orden.id
                    )
                    continue
                if publicada is None:
                    continue
                n_pendientes += 1
                log.info(
                    "orden pendiente reanudada id=%s equipo=%s correlation_id=%s",
                    orden.id,
                    orden.equipo,
                    correlation_id,
                )
            elif orden.estado == EstadoOrden.aprobada:
                try:
                    self._cliente.publicar(Topicos.ORDENES, orden)
                except Exception:
                    log.exception(
                        "no se pudo re-publicar la orden aprobada %s", orden.id
                    )
                    continue
                try:
                    from .metricas import METRICAS

                    METRICAS.registrar_orden(orden.estado.value)
                except Exception:
                    pass
                registrar_directo(
                    self._registro,
                    correlation_id=correlation_id,
                    paso="republicar_aprobada",
                    modelo=MODELO_CONTROL,
                    argumentos={
                        "orden_id": orden.id,
                        "evento_ids": list(orden.evento_ids),
                        "estado": orden.estado.value,
                        "equipo": orden.equipo,
                    },
                )
                n_republicadas += 1
                log.info(
                    "orden aprobada re-publicada id=%s equipo=%s correlation_id=%s",
                    orden.id,
                    orden.equipo,
                    correlation_id,
                )
            elif orden.estado == EstadoOrden.borrador:
                n_borradores += 1
                log.info(
                    "orden borrador reanudada sin publicar id=%s equipo=%s correlation_id=%s",
                    orden.id,
                    orden.equipo,
                    correlation_id,
                )
        log.info(
            "reanudación de órdenes: total=%s pendientes=%s borradores=%s",
            len(pendientes),
            n_pendientes,
            n_borradores,
        )
        log.info("ordenes aprobadas re-publicadas=%s", n_republicadas)

    def _publicar_eventos_parte(
        self,
        nota: NotaRecorrida,
        items: list[ItemParte],
        *,
        permitir_llm: bool = True,
    ) -> None:
        for item in items:
            self._almacen_anomalias.registrar(anomalia_desde_item(item, nota.ts))
        if self._fotos_pendientes(nota, (), ()):
            self._encolar_pendiente(f"fotos:{nota.id}")
        for evento in eventos_parte(nota, items):
            try:
                from .metricas import METRICAS

                METRICAS.registrar_evento(evento.tipo.value)
            except Exception:
                pass
            self._cliente.publicar(Topicos.EVENTOS, evento)
            # Cola de salida (solo si el enlace está caído): ya se publicó al
            # broker local; al drenar se CONFIRMA sin reemitir (E3, sin duplicados).
            self._encolar_pendiente(
                f"evento:{evento.id}",
                tipo="evento",
                payload=evento.model_dump(mode="json"),
            )
            if evento.tipo is TipoEvento.escalado:
                self._encolar_evento_parte(
                    evento, items, nota, permitir_llm=permitir_llm
                )

    def _encolar_orden_determinista(
        self, evento: EventoSistema, items: list[ItemParte], nota: NotaRecorrida
    ) -> None:
        evidencia = EvidenciaEquipo(
            equipo=evento.equipo or "",
            desde=nota.ts - timedelta(minutes=SENSORES_ANOMALIA_VENTANA_MIN),
            hasta=nota.ts,
            anomalias=self._almacen_anomalias.recientes(
                nota.ts - timedelta(minutes=SENSORES_ANOMALIA_VENTANA_MIN),
                nota.ts,
                equipos_relacionados(evento.equipo or ""),
            ),
            partes=tuple(
                item
                for item in items
                if item.tag in equipos_relacionados(evento.equipo or "")
            ),
        )
        fotos_pendientes = self._fotos_pendientes(nota, (), ())
        if self._encolar_orden_sin_llm is not None:
            self._encolar_orden_sin_llm(evento, evidencia, fotos_pendientes)
        elif self._encolar_orden is not None:
            self._encolar_orden(evento, evidencia, fotos_pendientes)

    def _encolar_evento_parte(
        self,
        evento: EventoSistema,
        items: list[ItemParte],
        nota: NotaRecorrida,
        *,
        permitir_llm: bool = True,
    ) -> None:
        if self._encolar_orden is None:
            return
        if not permitir_llm:
            self._encolar_orden_determinista(evento, items, nota)
            return
        equipo = evento.equipo or ""
        relacionados = equipos_relacionados(equipo)
        hasta = nota.ts
        desde = hasta - timedelta(minutes=SENSORES_ANOMALIA_VENTANA_MIN)
        evidencia = EvidenciaEquipo(
            equipo=equipo,
            desde=desde,
            hasta=hasta,
            anomalias=self._almacen_anomalias.recientes(
                desde, hasta, relacionados
            ),
            partes=tuple(item for item in items if item.tag in relacionados),
        )
        self._encolar_orden(evento, evidencia, self._fotos_pendientes(nota, (), ()))

    def iniciar(self) -> None:
        if self._hilo is not None:
            return
        self._hilo = threading.Thread(
            target=self._bucle_respuestas, name="respuestas", daemon=True
        )
        self._hilo.start()

    def detener(self) -> None:
        self._detener.set()
        with self._lock:
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
        self._cola.put_nowait(None)
        if self._hilo is not None:
            self._hilo.join(timeout=3)

    def encolar_respuesta(self, respuesta: RespuestaOperador) -> None:
        self._cola.put_nowait(respuesta)

    def procesar_nota(
        self,
        nota: NotaRecorrida,
        texto: str,
        detecciones: list[Deteccion],
        fotos: tuple[Foto, ...] = (),
        *,
        permitir_llm: bool = True,
    ) -> None:
        if detecciones:
            self._procesar_seguridad(nota, texto, detecciones, fotos)
            return
        self._procesar_parte(nota, texto, fotos, permitir_llm=permitir_llm)

    def _analizar_fotos(
        self,
        nota: NotaRecorrida,
        fotos: tuple[Foto, ...],
        items: list[ItemParte],
        texto: str,
    ) -> list[AnalisisFoto]:
        analisis: list[AnalisisFoto] = []
        for foto in fotos:
            try:
                analisis.append(
                    self._analizador_vision.analizar(
                        foto, items=items, texto=texto
                    )
                )
            except Exception:
                analisis.append(
                    AnalisisFoto(foto=foto.url, pendiente=True, evidencia="análisis pendiente")
                )
        return analisis

    def _limitar_items(
        self, nota: NotaRecorrida, items: list[ItemParte]
    ) -> list[ItemParte]:
        limitados, limites = limitar_items(items)
        avisar_limites(
            self._cliente.publicar,
            self._registro,
            nota_id=nota.id,
            limites=limites,
            ts=nota.ts,
        )
        return limitados

    def _encolar_pendiente(
        self, identificador: str, tipo: str | None = None, payload: Any = None
    ) -> None:
        if self._pendientes is None:
            return
        try:
            self._pendientes.agregar(identificador, tipo=tipo, payload=payload)
        except Exception:
            try:
                from .metricas import METRICAS

                METRICAS.registrar_error()
            except Exception:
                pass
            log.exception("no se pudo encolar pendiente %s; se conserva la salida", identificador)

    def _fotos_pendientes(
        self,
        nota: NotaRecorrida,
        fotos: tuple[Foto, ...],
        analisis: list[AnalisisFoto] | tuple[AnalisisFoto, ...],
    ) -> bool:
        if not nota.fotos:
            return False
        if nota.id in self._notas_analizadas and not analisis and not fotos:
            return False
        if len(fotos) < len(set(nota.fotos)):
            return True
        if any(foto.ruta is None or foto.error is not None for foto in fotos):
            return True
        por_url = {item.foto: item for item in analisis}
        return any(
            url not in por_url or por_url[url].pendiente
            for url in nota.fotos
        )

    def _marcar_fotos(self, nota: NotaRecorrida, pendiente: bool) -> None:
        if not nota.fotos:
            return
        if pendiente:
            self._notas_analizadas.discard(nota.id)
            if self._pendientes is not None:
                self._encolar_pendiente(f"foto:{nota.id}")
                self._encolar_pendiente(f"fotos:{nota.id}")
            if self._cola_fotos is not None:
                for url in nota.fotos:
                    try:
                        self._cola_fotos.agregar(nota, url)
                    except Exception:
                        log.exception("no se pudo encolar foto pendiente %s", url)
        else:
            self._notas_analizadas.add(nota.id)
            if self._cola_fotos is not None:
                for url in nota.fotos:
                    try:
                        self._cola_fotos.retirar(nota.id, url)
                    except Exception:
                        log.exception("no se pudo retirar foto pendiente %s", url)

    def _procesar_seguridad(
        self,
        nota: NotaRecorrida,
        texto: str,
        detecciones: list[Deteccion],
        fotos: tuple[Foto, ...] = (),
    ) -> None:
        equipo = self._catalogo.buscar_tag(texto)
        foto_url = nota.fotos[0] if nota.fotos else None
        items_base = items_seguridad(detecciones, equipo=equipo, foto_url=foto_url)

        eventos = eventos_seguridad(nota, detecciones)
        for evento in eventos:
            try:
                from .metricas import METRICAS

                METRICAS.registrar_evento(evento.tipo.value)
            except Exception:
                pass
            self._cliente.publicar(Topicos.EVENTOS, evento)
            self._encolar_pendiente(
                f"evento:{evento.id}",
                tipo="evento",
                payload=evento.model_dump(mode="json"),
            )

        self._cliente.publicar(
            Topicos.TABLET,
            mensaje_seguridad(nota, detecciones, equipo=equipo, foto_url=foto_url),
        )

        try:
            self._publicar_orden_seguridad(nota, texto, eventos, detecciones)
        except Exception:
            log.exception(
                "no se pudo publicar la orden de revisión humana para la nota %s",
                nota.id,
            )

        if nota.fotos:
            self._marcar_fotos(nota, True)
        analisis = self._analizar_fotos(nota, fotos, items_base, texto)
        pendiente = self._fotos_pendientes(nota, fotos, analisis)
        self._marcar_fotos(nota, pendiente)

        items = self._limitar_items(
            nota, asociar_fotos(items_base, fotos, analisis)
        )
        mensaje = borrador(
            nota,
            items,
            0,
            texto=(
                "Alerta de seguridad. Además te dejo el parte de lo que escuché "
                "para que lo revises."
            ),
        )
        estado = EstadoNota(
            nota_id=nota.id,
            mensaje=mensaje,
            nota=nota,
            borrador=mensaje.pantalla.filas if mensaje.pantalla else [],
            items=items,
            texto=texto,
            intento=0,
            estado="BORRADOR",
        )
        self._repositorio.guardar_estado(estado)
        self._cliente.publicar(Topicos.TABLET, mensaje)
        log.info("nota %s seguridad: alerta, aviso y borrador publicados", nota.id)

        if any(item.dano_estructural_grave for item in analisis):
            try:
                self._publicar_orden_revision_foto(nota, texto)
            except Exception:
                log.exception(
                    "no se pudo publicar la orden de revisión humana por daño estructural para la nota %s",
                    nota.id,
                )

    def _publicar_orden_seguridad(
        self,
        nota: NotaRecorrida,
        texto: str,
        eventos: list[EventoSistema],
        detecciones: list[Deteccion],
    ) -> None:
        if not nota.fotos or not any(
            deteccion.categoria == "S1" for deteccion in detecciones
        ):
            return
        equipo = self._catalogo.buscar_tag(texto)
        if equipo is None:
            return
        evento_s1 = next(
            (
                evento
                for evento, deteccion in zip(eventos, detecciones)
                if deteccion.categoria == "S1"
            ),
            None,
        )
        if evento_s1 is None:
            return

        evento_con_equipo = evento_s1.model_copy(update={"equipo": equipo})
        orden = construir_orden(
            evento_con_equipo,
            equipo,
            [],
            ejecutor="propio",
            catalogo_tareas=[],
            catalogo_stock=[],
        )
        decidida = orden.model_copy(
            update={
                "estado": EstadoOrden.pendiente,
                "motivo": "posible daño estructural: revisión humana obligatoria",
            }
        )
        publicada = medir_y_registrar(
            self._registro,
            correlation_de_orden(decidida),
            "publicar_orden",
            publicar_orden,
            decidida,
            None,
            self._cliente.publicar,
            self._registro_ordenes,
            self._repositorio_ordenes,
            argumentos={
                "orden_id": decidida.id,
                "evento_ids": list(decidida.evento_ids),
                "estado": decidida.estado.value,
                "equipo": decidida.equipo,
            },
        )
        if publicada is not None:
            self._encolar_pendiente(
                f"orden:{publicada.id}",
                tipo="orden",
                payload=publicada.model_dump(mode="json"),
            )
            log.info(
                "nota %s seguridad: orden %s pendiente por daño estructural publicada",
                nota.id,
                publicada.id,
            )

    def _publicar_orden_revision_foto(self, nota: NotaRecorrida, texto: str) -> None:
        equipo = self._catalogo.buscar_tag(texto) or "PLANTA"
        evento = EventoSistema(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"pia3:{nota.id}:dano-estructural-foto")),
            ts=nota.ts,
            tipo=TipoEvento.escalado,
            origen="parte",
            nota_ids=[nota.id],
            resumen="Daño estructural grave en foto; revisión humana obligatoria",
            equipo=equipo,
        )
        orden = construir_orden(
            evento,
            equipo,
            [],
            ejecutor="propio",
            catalogo_tareas=[],
            catalogo_stock=[],
        )
        decidida = orden.model_copy(
            update={
                "estado": EstadoOrden.pendiente,
                "motivo": "DANO_ESTRUCTURAL; revisión humana obligatoria",
            }
        )
        publicada = medir_y_registrar(
            self._registro,
            correlation_de_orden(decidida),
            "publicar_orden",
            publicar_orden,
            decidida,
            None,
            self._cliente.publicar,
            self._registro_ordenes,
            self._repositorio_ordenes,
            argumentos={
                "orden_id": decidida.id,
                "evento_ids": list(decidida.evento_ids),
                "estado": decidida.estado.value,
                "equipo": decidida.equipo,
            },
        )
        if publicada is not None:
            self._encolar_pendiente(
                f"orden:{publicada.id}",
                tipo="orden",
                payload=publicada.model_dump(mode="json"),
            )

    def publicar_revision_foto_pendiente(self, nota: NotaRecorrida, texto: str = "") -> None:
        """Daño estructural en foto: orden Pendiente por revisión humana; nunca AlertaSeguridad."""
        self._publicar_orden_revision_foto(nota, texto)

    def _procesar_parte(
        self,
        nota: NotaRecorrida,
        texto: str,
        fotos: tuple[Foto, ...] = (),
        *,
        permitir_llm: bool = True,
    ) -> None:
        items_base = extraer_items(texto, self._catalogo.unidades_manometro())
        analisis = self._analizar_fotos(nota, fotos, items_base, texto)
        pendiente = self._fotos_pendientes(nota, fotos, analisis)
        self._marcar_fotos(nota, pendiente)
        items = self._limitar_items(
            nota, asociar_fotos(items_base, fotos, analisis)
        )
        ambiguedades = detectar(items, texto, self._catalogo)
        if ambiguedades:
            self._publicar_pregunta(nota, texto, items, ambiguedades, 0, 1)
            return

        self._publicar_eventos_parte(nota, items, permitir_llm=permitir_llm)
        mensaje = borrador(nota, items, 0)
        estado = EstadoNota(
            nota_id=nota.id,
            mensaje=mensaje,
            nota=nota,
            borrador=mensaje.pantalla.filas if mensaje.pantalla else [],
            items=items,
            texto=texto,
            intento=0,
            estado="BORRADOR",
        )
        self._repositorio.guardar_estado(estado)
        self._cliente.publicar(Topicos.TABLET, mensaje)
        log.info(
            "nota %s borrador publicado items=%s", nota.id, len(items)
        )
        if any(item.dano_estructural_grave for item in analisis):
            try:
                self._publicar_orden_revision_foto(nota, texto)
            except Exception:
                log.exception(
                    "no se pudo publicar la orden de revisión humana por daño estructural para la nota %s",
                    nota.id,
                )

    def _publicar_pregunta(
        self,
        nota: NotaRecorrida,
        texto: str,
        items: list[ItemParte],
        ambiguedades: list[Ambiguedad],
        intento: int,
        secuencia: int,
    ) -> None:
        partes = [ambiguedad.pregunta for ambiguedad in ambiguedades]
        for ambiguedad in ambiguedades:
            if ambiguedad.tipo != "valor":
                continue
            item = items[ambiguedad.indice]
            if item.tag is None:
                continue
            desde = (nota.ts - timedelta(days=45)).isoformat()
            hasta = nota.ts.isoformat()
            rango = registrar_herramienta(
                self._registro,
                nota.id,
                "historian",
                argumentos_historian(item.tag, item.variable, desde, hasta),
                historian_rango,
                item.tag,
                item.variable,
                nota.ts,
            )
            if rango is not None:
                minimo, maximo = rango
                partes.append(
                    f"Dato adicional del histórico de 12 h para {item.tag}: "
                    f"entre {minimo:g} y {maximo:g}. Igual confirmame qué leíste."
                )
        opciones = []
        for ambiguedad in ambiguedades:
            for opcion in ambiguedad.opciones:
                if opcion not in opciones:
                    opciones.append(opcion)
        texto_mensaje = " ".join(partes)
        visibles = items_para_pantalla(items, ambiguedades)
        mensaje = pregunta(
            nota,
            visibles,
            intento,
            secuencia,
            texto_mensaje,
            opciones,
        )
        estado = EstadoNota(
            nota_id=nota.id,
            mensaje=mensaje,
            nota=nota,
            borrador=mensaje.pantalla.filas if mensaje.pantalla else [],
            items=items,
            texto=texto,
            intento=intento,
            estado="PREGUNTA",
            pregunta=mensaje,
        )
        self._repositorio.guardar_estado(estado)
        self._cliente.publicar(Topicos.TABLET, mensaje)
        self._programar_timeout(nota.id, mensaje.id)
        log.info(
            "nota %s pregunta publicada ambigüedades=%s",
            nota.id,
            [ambiguedad.tipo for ambiguedad in ambiguedades],
        )

    def _publicar_borrador_resuelto(self, estado: EstadoNota) -> None:
        self._publicar_eventos_parte(estado.nota, estado.items)
        mensaje = borrador(estado.nota, estado.items, estado.intento)
        estado.mensaje = mensaje
        estado.borrador = mensaje.pantalla.filas if mensaje.pantalla else []
        estado.pregunta = None
        estado.estado = "BORRADOR"
        estado.actualizado_ts = datetime.now(timezone.utc)
        self._repositorio.guardar_estado(estado)
        self._cliente.publicar(Topicos.TABLET, mensaje)
        log.info("nota %s borrador resuelto y B1 publicados", estado.nota_id)

    def _programar_timeout(self, nota_id: str, mensaje_id: str) -> None:
        timer = threading.Timer(
            self._timeout_pregunta_s,
            self._timeout_pregunta,
            args=(nota_id, mensaje_id),
        )
        timer.daemon = True
        with self._lock:
            self._timers[mensaje_id] = timer
        timer.start()

    def _cancelar_timeout(self, mensaje_id: str) -> None:
        with self._lock:
            timer = self._timers.pop(mensaje_id, None)
        if timer is not None:
            timer.cancel()

    def _timeout_pregunta(self, nota_id: str, mensaje_id: str) -> None:
        estado = self._repositorio.obtener_nota(nota_id)
        if (
            estado is None
            or estado.estado != "PREGUNTA"
            or estado.pregunta is None
            or estado.pregunta.id != mensaje_id
        ):
            return
        ambiguedades = detectar(estado.items, estado.texto, self._catalogo)
        self._publicar_eventos_parte(
            estado.nota, items_para_b1(estado.items, ambiguedades)
        )
        visibles = items_para_pantalla(estado.items, ambiguedades, timeout=True)
        mensaje = borrador(
            estado.nota,
            visibles,
            estado.intento,
            texto=(
                "No llegó tu respuesta. Te dejo el borrador con lo que quedó "
                "sin confirmar marcado en la observación."
            ),
        )
        estado.mensaje = mensaje
        estado.borrador = mensaje.pantalla.filas if mensaje.pantalla else []
        estado.pregunta = None
        estado.estado = "BORRADOR"
        estado.actualizado_ts = datetime.now(timezone.utc)
        self._repositorio.guardar_estado(estado)
        self._cliente.publicar(Topicos.TABLET, mensaje)
        log.warning(
            "nota %s sin respuesta a la pregunta %s; borrador y B1 publicados",
            nota_id,
            mensaje_id,
        )

    def _bucle_respuestas(self) -> None:
        while True:
            respuesta = self._cola.get()
            try:
                if respuesta is None:
                    return
                self._procesar_respuesta(respuesta)
            except Exception:
                log.exception("falló el procesamiento de una respuesta")
            finally:
                self._cola.task_done()

    def _procesar_respuesta(self, respuesta: RespuestaOperador) -> None:
        respuesta, limites = limitar_respuesta(respuesta)
        estado = self._repositorio.obtener_por_mensaje(respuesta.mensaje_id)
        if estado is None:
            log.warning("respuesta a mensaje desconocido %s", respuesta.mensaje_id)
            avisar_limites(
                self._cliente.publicar,
                self._registro,
                nota_id=respuesta.id,
                limites=limites,
                ts=respuesta.ts,
            )
            return
        avisar_limites(
            self._cliente.publicar,
            self._registro,
            nota_id=estado.nota_id,
            limites=limites,
            ts=respuesta.ts,
        )
        self._repositorio.guardar_respuesta(respuesta)
        log.info(
            "nota %s respuesta a %s: %s",
            estado.nota_id,
            respuesta.mensaje_id,
            respuesta.texto,
        )

        resultado = interpretar(respuesta.texto, estado, self._catalogo)
        if resultado.tipo == "sin_entender":
            log.warning(
                "nota %s respuesta no entendida: %s", estado.nota_id, respuesta.texto
            )
            return

        if estado.estado == "PREGUNTA":
            if resultado.tipo != "correccion":
                return
            self._cancelar_timeout(respuesta.mensaje_id)
            estado.items = self._limitar_items(estado.nota, resultado.items)
            ambiguedades = detectar(estado.items, estado.texto, self._catalogo)
            if ambiguedades:
                secuencia = 1
                if estado.pregunta is not None:
                    secuencia += 1
                self._publicar_pregunta(
                    estado.nota,
                    estado.texto,
                    estado.items,
                    ambiguedades,
                    estado.intento,
                    secuencia,
                )
                return
            self._publicar_borrador_resuelto(estado)
            return

        if resultado.tipo == "confirmacion":
            estado.estado = "CONFIRMADO"
            estado.actualizado_ts = datetime.now(timezone.utc)
            self._repositorio.guardar_estado(estado)
            log.info("nota %s confirmada", estado.nota_id)
            return

        if estado.intento >= MAX_CORRECCIONES:
            log.warning(
                "nota %s alcanzó el máximo de %s correcciones; se avisa y se detiene",
                estado.nota_id,
                MAX_CORRECCIONES,
            )
            self._cliente.publicar(
                Topicos.TABLET, mensaje_corte(estado.nota, "correcciones")
            )
            return
        estado.items = self._limitar_items(estado.nota, resultado.items)
        estado.intento += 1
        mensaje = borrador(estado.nota, estado.items, estado.intento)
        estado.mensaje = mensaje
        estado.borrador = mensaje.pantalla.filas if mensaje.pantalla else []
        estado.estado = "BORRADOR"
        estado.actualizado_ts = datetime.now(timezone.utc)
        self._repositorio.guardar_estado(estado)
        self._cliente.publicar(Topicos.TABLET, mensaje)
        log.info(
            "nota %s corregida; borrador intento %s publicado",
            estado.nota_id,
            estado.intento,
        )
