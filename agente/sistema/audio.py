from __future__ import annotations

import io
import logging
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturoTimeout
from pathlib import Path
from typing import Any

from .config import (
    AUDIO_INTENTOS,
    AUDIO_MAX_BYTES,
    AUDIO_MAX_DURACION_S,
    AUDIO_TIMEOUT_S,
    PLANTA_BASE_URL,
    URL_MAX,
)
from .limites import Limite, leer_limitado

log = logging.getLogger(__name__)


def _normalizar_wav(
    datos: bytes,
    max_duracion_s: float,
    al_limitar: Callable[[Limite], None] | None,
) -> Path:
    if not (datos.startswith(b"RIFF") and datos[8:12] == b"WAVE"):
        archivo = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
        with archivo:
            archivo.write(datos)
        return Path(archivo.name)
    try:
        with wave.open(io.BytesIO(datos), "rb") as origen:
            canales = origen.getnchannels()
            ancho = origen.getsampwidth()
            frecuencia = origen.getframerate()
            if frecuencia <= 0:
                raise ValueError("frecuencia inválida")
            total_frames = origen.getnframes()
            duracion = total_frames / frecuencia
            frames_a_leer = total_frames
            if duracion > max_duracion_s:
                frames_a_leer = max(0, int(max_duracion_s * frecuencia))
                if al_limitar is not None:
                    al_limitar(
                        Limite(
                            "audio_duracion",
                            f"{duracion:.3f}>{max_duracion_s:.3f}",
                            {
                                "duracion_s": round(duracion, 3),
                                "maximo_s": max_duracion_s,
                            },
                        )
                    )
            frames = origen.readframes(frames_a_leer)
    except (EOFError, ValueError, wave.Error) as exc:
        raise RuntimeError("el audio no es un WAV válido") from exc

    archivo = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    archivo.close()
    try:
        with wave.open(archivo.name, "wb") as destino:
            destino.setnchannels(canales)
            destino.setsampwidth(ancho)
            destino.setframerate(frecuencia)
            destino.writeframes(frames)
    except (OSError, wave.Error):
        Path(archivo.name).unlink(missing_ok=True)
        raise
    return Path(archivo.name)


def descargar_audio(
    nota_id: str,
    audio_url: str,
    *,
    max_bytes: int = AUDIO_MAX_BYTES,
    max_duracion_s: float = AUDIO_MAX_DURACION_S,
    al_limitar: Callable[[Limite], None] | None = None,
) -> Path:
    if len(audio_url) > URL_MAX:
        if al_limitar is not None:
            al_limitar(Limite("url_audio", f"{len(audio_url)}>{URL_MAX}"))
        raise RuntimeError(f"audio_url de la nota {nota_id} excede el límite")
    url = urllib.parse.urljoin(PLANTA_BASE_URL, audio_url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    ultimo: Exception | None = None
    for intento in range(1, AUDIO_INTENTOS + 1):
        try:
            with opener.open(url, timeout=AUDIO_TIMEOUT_S) as respuesta:
                datos, truncado = leer_limitado(respuesta, max_bytes)
            if truncado:
                if al_limitar is not None:
                    al_limitar(
                        Limite(
                            "audio_bytes",
                            f">{max_bytes}",
                            {"maximo": max_bytes},
                        )
                    )
            return _normalizar_wav(datos, max_duracion_s, al_limitar)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            ultimo = exc
            log.warning(
                "descarga de %s falló (%s/%s): %s",
                url,
                intento,
                AUDIO_INTENTOS,
                exc,
            )
            if intento < AUDIO_INTENTOS:
                time.sleep(0.5 * intento)
    raise RuntimeError(f"no se pudo descargar {url}") from ultimo


def _transcribir(
    transcriptor: Any,
    ruta: Path,
    prompt: str | None,
    al_adquirir_lock: Callable[[], None] | None,
    conservar_archivo: bool,
) -> str:
    try:
        opciones: dict[str, object] = {}
        if prompt is not None:
            opciones["prompt"] = prompt
        if al_adquirir_lock is not None:
            opciones["al_adquirir_lock"] = al_adquirir_lock
        return transcriptor.transcribir(ruta, **opciones)
    finally:
        if not conservar_archivo:
            ruta.unlink(missing_ok=True)


def transcribir_con_limite(
    executor: ThreadPoolExecutor,
    transcriptor: Any,
    ruta: Path,
    limite_s: float,
    *,
    nota_id: str,
    avisar: Callable[[], None] | None = None,
    prompt: str | None = None,
    al_adquirir_lock: Callable[[], None] | None = None,
    cronometrar_desde_lock: bool = False,
    conservar_archivo: bool = False,
) -> str | None:
    """Transcribe con límite de tiempo; el texto se limpia siempre."""
    futuro: Future[str]
    if cronometrar_desde_lock:
        tomado = threading.Event()

        def al_tomar() -> None:
            tomado.set()
            if al_adquirir_lock is not None:
                al_adquirir_lock()

        futuro = executor.submit(
            _transcribir, transcriptor, ruta, prompt, al_tomar, conservar_archivo
        )
        tomado.wait()
    else:
        futuro = executor.submit(
            _transcribir,
            transcriptor,
            ruta,
            prompt,
            al_adquirir_lock,
            conservar_archivo,
        )
    try:
        return futuro.result(timeout=limite_s)
    except FuturoTimeout:
        if futuro.cancel() and not conservar_archivo:
            ruta.unlink(missing_ok=True)
        log.error(
            "nota %s: la transcripción superó el límite de %.0f s; se corta",
            nota_id,
            limite_s,
        )
    except Exception as exc:
        log.error("nota %s: falló la transcripción: %s", nota_id, exc)
    if avisar is not None:
        avisar()
    return None
