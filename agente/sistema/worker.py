import logging
import queue
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from planta_contrato import NotaRecorrida, Topicos

from . import audio, fotos
from .coordinador import CoordinadorPartes
from .config import ESCENARIO_NOMBRE, NOTA_TEXTO_MAX
from .cuotas import CuotasOpcionales
from .fotos import Foto
from .corte import LIMITE_TRANSCRIPCION_S, mensaje_corte
from .limites import (
    Limite,
    avisar_limite,
    avisar_limites,
    limitar_nota,
    recortar_texto,
)
from .mqtt import ClienteMQTT
from .repositorio_decisiones import RegistroDecisiones
from .seguridad import detectar
from .transcripcion import Transcriptor

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TrabajoNota:
    nota: NotaRecorrida
    recibido_en: float
    ruta: Path | None = None
    descarga_s: float = 0.0
    fotos: tuple[Foto, ...] = ()
    permitir_llm: bool = True
    fotos_vision_permitidas: int = 0


def _duracion_wav(ruta: Path) -> float:
    try:
        with wave.open(str(ruta), "rb") as archivo:
            frecuencia = archivo.getframerate()
            if frecuencia <= 0:
                return 0.0
            return archivo.getnframes() / frecuencia
    except (EOFError, OSError, wave.Error, ValueError):
        return 0.0


class WorkerNotas(threading.Thread):
    def __init__(
        self,
        cliente: ClienteMQTT,
        transcriptor: Transcriptor,
        coordinador: CoordinadorPartes,
        limite_transcripcion_s: float = LIMITE_TRANSCRIPCION_S,
        *,
        registro: RegistroDecisiones | None = None,
        cuotas: CuotasOpcionales | None = None,
    ):
        super().__init__(name="notas", daemon=True)
        self._cliente = cliente
        self._transcriptor = transcriptor
        self._coordinador = coordinador
        self._limite_transcripcion_s = limite_transcripcion_s
        self._registro = registro
        self._cuotas = cuotas if cuotas is not None else CuotasOpcionales(escenario=ESCENARIO_NOMBRE)
        self._local = threading.local()
        # Un solo hilo estable para transcribir (OpenMP) y poder cortar por tiempo.
        self._transcripcion = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="transcribir"
        )
        self._cola: queue.Queue[TrabajoNota | None] = queue.Queue()
        self._descargas = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="descargas"
        )

    def encolar(self, nota: NotaRecorrida) -> None:
        nota, limites = limitar_nota(nota)
        decision = self._cuotas.evaluar_nota(nota, fotos=nota.fotos)
        limites.extend(decision.motivos)
        avisar_limites(
            self._cliente.publicar,
            self._registro,
            nota_id=nota.id,
            limites=limites,
            ts=nota.ts,
        )
        if nota.audio_url is None and not nota.fotos:
            log.warning("nota %s sin audio_url ni fotos", nota.id)
            return
        trabajo = TrabajoNota(
            nota,
            time.perf_counter(),
            permitir_llm=decision.permitir_llm,
            fotos_vision_permitidas=decision.fotos_vision_permitidas,
        )
        self._descargas.submit(self._descargar_nota, trabajo)

    def detener(self) -> None:
        self._descargas.shutdown(wait=False, cancel_futures=True)
        self._transcripcion.shutdown(wait=False, cancel_futures=True)
        self._cola.put_nowait(None)

    def _descargar_nota(self, trabajo: TrabajoNota) -> None:
        # La descarga arranca apenas llega la nota, fuera de la cola de
        # transcripción, para que no haga esperar a las notas siguientes.
        nota = trabajo.nota
        t0 = time.perf_counter()
        ruta: Path | None = None
        audio_fallido = False
        fotos_descargadas: list[Foto] = []
        limites: list[Limite] = []
        self._local.limites = limites
        try:
            if nota.audio_url is not None:
                try:
                    ruta = self._descargar(nota.id, nota.audio_url)
                except Exception:
                    log.exception("no se pudo descargar la nota %s", nota.id)
                    audio_fallido = True
            try:
                fotos_descargar = list(
                    nota.fotos[: trabajo.fotos_vision_permitidas]
                )
                fotos_descargadas = fotos.descargar_fotos(
                    nota.id,
                    fotos_descargar,
                    al_limitar=limites.append,
                )
            except Exception:
                log.exception("no se pudieron descargar las fotos de %s", nota.id)
        finally:
            self._local.limites = None
        audio_limites = []
        if ruta is not None:
            recorrida_id = nota.recorrida_id or nota.id
            audio_limites = self._cuotas.registrar_audio(
                recorrida_id, _duracion_wav(ruta)
            )
            if audio_limites:
                limites.extend(audio_limites)
        avisar_limites(
            self._cliente.publicar,
            self._registro,
            nota_id=nota.id,
            limites=limites,
            ts=nota.ts,
        )
        if audio_fallido and ruta is None and not fotos_descargadas:
            self._avisar_corte(nota, "descarga")
            return
        if audio_fallido:
            self._avisar_corte(nota, "descarga")
        self._cola.put_nowait(
            TrabajoNota(
                nota,
                trabajo.recibido_en,
                ruta,
                time.perf_counter() - t0,
                tuple(fotos_descargadas),
                permitir_llm=trabajo.permitir_llm and not audio_limites,
                fotos_vision_permitidas=trabajo.fotos_vision_permitidas,
            )
        )

    def run(self) -> None:
        while True:
            trabajo = self._cola.get()
            try:
                if trabajo is None:
                    return
                self._procesar(trabajo)
            except Exception:
                log.exception("falló el procesamiento de una nota")
            finally:
                self._cola.task_done()

    def _procesar(self, trabajo: TrabajoNota) -> None:
        nota = trabajo.nota
        ruta = trabajo.ruta
        t1 = time.perf_counter()
        try:
            from .metricas import METRICAS

            METRICAS.registrar_nota_procesada()
        except Exception:
            pass
        try:
            from .logs import CORRELATION_ID, NOTA_ID, PASO

            contexto_correlation = CORRELATION_ID.set(nota.recorrida_id or nota.id)
            contexto_nota = NOTA_ID.set(nota.id)
            contexto_paso = PASO.set("procesar_nota")
        except Exception:
            contexto_correlation = contexto_nota = contexto_paso = None
        try:
            self._procesar_con_contexto(trabajo, nota, ruta, t1)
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

    def _procesar_con_contexto(
        self, trabajo: TrabajoNota, nota: NotaRecorrida, ruta: Path | None, t1: float
    ) -> None:
        texto = ""
        detecciones = []
        if ruta is None:
            log.warning("nota %s sin audio descargado", nota.id)
        else:
            transcrito = self._transcribir_con_limite(nota, ruta)
            if transcrito is None:
                if not trabajo.fotos:
                    return
                texto = ""
            else:
                texto = transcrito
                detecciones = detectar(texto)
        largo_texto = len(texto)
        texto, recortado = recortar_texto(texto, NOTA_TEXTO_MAX)
        if recortado:
            avisar_limite(
                self._cliente.publicar,
                self._registro,
                nota_id=nota.id,
                motivo="texto_nota",
                detalle=f"{largo_texto}>{NOTA_TEXTO_MAX}",
                meta={"maximo": NOTA_TEXTO_MAX},
                ts=nota.ts,
            )
        t2 = time.perf_counter()
        log.info("nota %s texto_len=%s", nota.id, len(texto))
        t3 = time.perf_counter()
        opciones: dict[str, object] = {}
        if trabajo.fotos:
            opciones["fotos"] = trabajo.fotos
        if not trabajo.permitir_llm:
            opciones["permitir_llm"] = False
        try:
            self._coordinador.procesar_nota(nota, texto, detecciones, **opciones)
        finally:
            for foto in trabajo.fotos:
                if foto.ruta is not None:
                    foto.ruta.unlink(missing_ok=True)
        t4 = time.perf_counter()
        log.info(
            "nota %s descarga=%.2fs transcripcion=%.2fs deteccion=%.3fs "
            "publicacion=%.3fs total=%.2fs categorias=%s",
            nota.id,
            trabajo.descarga_s,
            t2 - t1,
            t3 - t2,
            t4 - t3,
            t4 - trabajo.recibido_en,
            ",".join(deteccion.categoria for deteccion in detecciones) or "ninguna",
        )

    def _avisar_corte(self, nota: NotaRecorrida, motivo: str) -> None:
        try:
            self._cliente.publicar(Topicos.TABLET, mensaje_corte(nota, motivo))
        except Exception:
            log.exception("no se pudo publicar el aviso de corte de %s", nota.id)

    def _transcribir_con_limite(self, nota: NotaRecorrida, ruta: Path) -> str | None:
        """Transcribe con tiempo maximo. Si se agota o falla, avisa a la tablet."""
        return audio.transcribir_con_limite(
            self._transcripcion,
            self._transcriptor,
            ruta,
            self._limite_transcripcion_s,
            nota_id=nota.id,
            avisar=lambda: self._avisar_corte(nota, "transcripcion"),
        )

    def _descargar(self, nota_id: str, audio_url: str) -> Path:
        limites = getattr(self._local, "limites", None)
        return audio.descargar_audio(
            nota_id,
            audio_url,
            al_limitar=limites.append if limites is not None else None,
        )
