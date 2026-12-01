from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from planta_contrato import NotaRecorrida

from .config import PHOTO_INTENTOS, PHOTO_TIMEOUT_S, PLANTA_BASE_URL
from .parte import ItemParte

log = logging.getLogger(__name__)
TAG_SIN_EQUIPO = "SIN-EQUIPO"
RUTA_COLA_FOTOS = Path(
    os.getenv("FOTOS_COLA_DB", "").strip()
    or str(Path(__file__).resolve().parents[1] / "datos" / "fotos_pendientes.sqlite3")
)

CATEGORIAS_A_VARIABLE = {
    "empaquetadura": "goteo_empaquetadura",
    "correas": "estado_correas",
    "manometro_diferencial": "presion_diferencial",
    "rotura_descarga": "condicion_insegura",
    "trabajo_terminado": "estado",
}


@dataclass(frozen=True)
class Foto:
    nota_id: str
    url: str
    ruta: Path | None = None
    error: str | None = None


@dataclass(frozen=True)
class AnalisisFoto:
    foto: str
    pendiente: bool = True
    dano_estructural_grave: bool = False
    evidencia: str = ""
    tag: str | None = None
    variable: str | None = None
    fila: int | None = None


def _sufijo(url: str) -> str:
    nombre = Path(urllib.parse.urlparse(url).path).name
    sufijo = Path(nombre).suffix.lower()
    if sufijo in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}:
        return sufijo
    return ".jpg"


def descargar_foto(nota_id: str, foto_url: str, timeout_s: float | None = None) -> Foto:
    url = urllib.parse.urljoin(PLANTA_BASE_URL, foto_url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    timeout = PHOTO_TIMEOUT_S if timeout_s is None else timeout_s
    intentos = max(1, PHOTO_INTENTOS)
    ultimo: Exception | None = None
    for intento in range(1, intentos + 1):
        try:
            with opener.open(url, timeout=timeout) as respuesta:
                datos = respuesta.read()
            archivo = tempfile.NamedTemporaryFile(
                prefix=f"{nota_id}-foto-",
                suffix=_sufijo(foto_url),
                delete=False,
            )
            with archivo:
                archivo.write(datos)
            return Foto(nota_id=nota_id, url=foto_url, ruta=Path(archivo.name))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            ultimo = exc
            log.warning(
                "descarga de foto %s falló (%s/%s): %s",
                url,
                intento,
                intentos,
                exc,
            )
            if intento < intentos:
                time.sleep(0.5 * intento)
    return Foto(
        nota_id=nota_id,
        url=foto_url,
        ruta=None,
        error=f"no se pudo descargar {url}: {ultimo}",
    )


def descargar_fotos(
    nota_id: str, fotos: Sequence[str], timeout_s: float | None = None
) -> list[Foto]:
    return [descargar_foto(nota_id, url, timeout_s) for url in fotos]


@dataclass(frozen=True)
class TrabajoFotoPendiente:
    nota: NotaRecorrida
    url: str


class ColaFotosPersistida:
    def __init__(self, ruta: Path | str | None = None) -> None:
        # Ruta por argumento, o por FOTOS_COLA_DB (RUTA_COLA_FOTOS).
        self._ruta = Path(ruta) if ruta is not None else Path(RUTA_COLA_FOTOS)
        self._ruta.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conexion = sqlite3.connect(str(self._ruta), check_same_thread=False)
        self._conexion.execute(
            """
            CREATE TABLE IF NOT EXISTS fotos_pendientes (
                clave TEXT PRIMARY KEY,
                nota_id TEXT NOT NULL,
                foto_url TEXT NOT NULL,
                nota_json TEXT NOT NULL
            )
            """
        )
        self._conexion.commit()

    def agregar(self, nota: NotaRecorrida, url: str) -> None:
        clave = f"{nota.id}:{url}"
        with self._lock:
            self._conexion.execute(
                """
                INSERT INTO fotos_pendientes (clave, nota_id, foto_url, nota_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(clave) DO UPDATE SET nota_json=excluded.nota_json
                """,
                (clave, nota.id, url, nota.model_dump_json()),
            )
            self._conexion.commit()

    def retirar(self, nota_id: str, url: str) -> None:
        with self._lock:
            self._conexion.execute(
                "DELETE FROM fotos_pendientes WHERE clave = ?",
                (f"{nota_id}:{url}",),
            )
            self._conexion.commit()

    def pendientes(self) -> list[TrabajoFotoPendiente]:
        with self._lock:
            filas = self._conexion.execute(
                "SELECT nota_json, foto_url FROM fotos_pendientes ORDER BY clave"
            ).fetchall()
        salida: list[TrabajoFotoPendiente] = []
        for nota_json, url in filas:
            try:
                salida.append(TrabajoFotoPendiente(NotaRecorrida.model_validate_json(nota_json), url))
            except Exception:
                log.exception("no se pudo restaurar foto pendiente")
        return salida

    def cantidad(self) -> int:
        with self._lock:
            fila = self._conexion.execute("SELECT COUNT(*) FROM fotos_pendientes").fetchone()
        return int(fila[0]) if fila else 0

    def cerrar(self) -> None:
        with self._lock:
            self._conexion.close()


def _norm(valor: str | None) -> str:
    return (valor or "").strip().lower()


def _categoria(foto_url: str) -> str | None:
    partes = [p for p in urllib.parse.urlparse(foto_url).path.split("/") if p]
    if len(partes) < 2:
        return None
    return _norm(partes[-2])


def _puntaje(item: ItemParte, analisis: AnalisisFoto | None, foto_url: str, indice: int) -> int:
    puntaje = 0
    if analisis is not None:
        if analisis.fila == indice:
            puntaje += 100
        if _norm(analisis.tag) and _norm(analisis.tag) == _norm(item.tag):
            puntaje += 50
        if _norm(analisis.variable) and _norm(analisis.variable) == _norm(item.variable):
            puntaje += 40
    categoria = _categoria(foto_url)
    variable = CATEGORIAS_A_VARIABLE.get(categoria or "")
    if variable and _norm(item.variable) == _norm(variable):
        puntaje += 20
    if item.foto and _norm(item.foto) == _norm(foto_url):
        puntaje += 10
    return puntaje


def _agregar_observacion(observacion: str | None, agregado: str) -> str:
    if not observacion:
        return agregado
    if agregado in observacion:
        return observacion
    return f"{observacion}; {agregado}"


def asociar_fotos(
    items: Sequence[ItemParte],
    fotos: Sequence[Foto],
    analisis: Sequence[AnalisisFoto] = (),
) -> list[ItemParte]:
    por_url = {a.foto: a for a in analisis}
    salida = [item for item in items]
    if not salida and fotos:
        salida = [
            ItemParte(
                tag=TAG_SIN_EQUIPO,
                variable="foto",
                valor=None,
                unidad=None,
                observacion=None,
            )
        ]

    for foto in fotos:
        resultado = por_url.get(foto.url)
        candidatos = sorted(
            range(len(salida)),
            key=lambda i: (_puntaje(salida[i], resultado, foto.url, i), -i),
            reverse=True,
        )
        if not candidatos:
            salida.append(
                ItemParte(
                    tag=TAG_SIN_EQUIPO,
                    variable="foto",
                    valor=None,
                    unidad=None,
                    observacion=None,
                    foto=foto.url,
                )
            )
            indice = len(salida) - 1
        else:
            indice = candidatos[0]
        item = salida[indice]
        observacion = item.observacion
        if item.foto is None:
            observacion = _agregar_observacion(observacion, f"foto: {foto.url}")
        if foto.error is not None:
            observacion = _agregar_observacion(observacion, "foto_pendiente")
        if resultado is None or resultado.pendiente:
            observacion = _agregar_observacion(observacion, "foto_pendiente")
        if resultado is not None:
            if resultado.evidencia:
                observacion = _agregar_observacion(observacion, f"vision: {resultado.evidencia}")
            if resultado.dano_estructural_grave:
                observacion = _agregar_observacion(observacion, "dano_estructural_grave")
        salida[indice] = replace(
            item,
            observacion=observacion,
            foto=item.foto or foto.url,
        )
    return salida
