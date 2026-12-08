"""Sugerencias consultables: resultados de re-ejecutar análisis tras un reintento.

Una sugerencia NUNCA modifica una orden ya publicada; es información adicional
para revisión humana, persistida en la tabla ``sugerencias``.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .llm import AnalisisPropuesto

RESULTADO_OK = "ok"
RESULTADO_LLM_DESHABILITADO = "llm_deshabilitado"

SCHEMA_SUGERENCIAS = """
CREATE TABLE IF NOT EXISTS sugerencias (
    id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    equipo TEXT,
    tipo TEXT NOT NULL DEFAULT 'analisis',
    resultado TEXT NOT NULL,
    prioridad TEXT NOT NULL DEFAULT '[]',
    justificaciones TEXT NOT NULL DEFAULT '{}',
    modelo TEXT,
    version TEXT,
    tokens_entrada INTEGER,
    tokens_salida INTEGER,
    costo_usd REAL,
    duracion_ms INTEGER NOT NULL DEFAULT 0,
    analisis TEXT NOT NULL DEFAULT '{}',
    creado_ts TEXT NOT NULL
)
"""


def _json(valor: Any) -> str:
    try:
        return json.dumps(valor, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return json.dumps(str(valor), ensure_ascii=False)


class Sugerencias:
    def __init__(self, ruta: str | Path) -> None:
        ruta_p = Path(ruta)
        ruta_p.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conexion = sqlite3.connect(str(ruta_p), check_same_thread=False)
        with self._lock:
            self._conexion.execute(SCHEMA_SUGERENCIAS)
            self._migrar_nulos()
            self._conexion.execute(
                "CREATE INDEX IF NOT EXISTS sugerencias_correlation ON sugerencias (correlation_id)"
            )
            self._conexion.commit()

    def _migrar_nulos(self) -> None:
        requeridas = {"tokens_entrada", "tokens_salida", "costo_usd"}
        info = self._conexion.execute("PRAGMA table_info(sugerencias)").fetchall()
        if not any(str(col[1]) in requeridas and bool(col[3]) for col in info):
            return
        columnas = [str(col[1]) for col in info]
        self._conexion.execute("DROP INDEX IF EXISTS sugerencias_correlation")
        self._conexion.execute("ALTER TABLE sugerencias RENAME TO sugerencias_old")
        self._conexion.execute(
            SCHEMA_SUGERENCIAS.replace(
                "CREATE TABLE IF NOT EXISTS sugerencias", "CREATE TABLE sugerencias",
            )
        )
        nombres = ", ".join(columnas)
        self._conexion.execute(
            f"INSERT INTO sugerencias ({nombres}) SELECT {nombres} FROM sugerencias_old"
        )
        self._conexion.execute("DROP TABLE sugerencias_old")
        self._conexion.commit()

    def guardar(
        self,
        *,
        correlation_id: str,
        resultado: str,
        equipo: str | None = None,
        tipo: str = "analisis",
        analisis: AnalisisPropuesto | None = None,
    ) -> str:
        ident = f"sugerencia:{correlation_id}:{uuid.uuid4().hex}"
        if analisis is None:
            prioridad: list[str] = []
            justificaciones: dict[str, str] = {}
            modelo = None
            version = None
            tokens_entrada = None
            tokens_salida = None
            costo = None
            duracion_ms = 0
            crudo: dict[str, Any] = {}
        else:
            prioridad = list(analisis.prioridad)
            justificaciones = dict(analisis.justificaciones)
            modelo = analisis.modelo
            version = analisis.version
            tokens_entrada = analisis.tokens_entrada
            tokens_salida = analisis.tokens_salida
            costo = analisis.costo_usd
            duracion_ms = analisis.duracion_ms
            crudo = {
                "prioridad": prioridad,
                "justificaciones": justificaciones,
                "modelo": modelo,
                "version": version,
                "tokens_entrada": tokens_entrada,
                "tokens_salida": tokens_salida,
                "costo_usd": costo,
                "duracion_ms": duracion_ms,
            }
        with self._lock:
            self._conexion.execute(
                """
                INSERT INTO sugerencias (
                    id, correlation_id, equipo, tipo, resultado,
                    prioridad, justificaciones, modelo, version,
                    tokens_entrada, tokens_salida, costo_usd, duracion_ms,
                    analisis, creado_ts
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ident,
                    correlation_id,
                    equipo,
                    tipo,
                    resultado,
                    _json(prioridad),
                    _json(justificaciones),
                    modelo,
                    version,
                    tokens_entrada,
                    tokens_salida,
                    costo,
                    duracion_ms,
                    _json(crudo),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            self._conexion.commit()
        return ident

    def listar(self, correlation_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if correlation_id is None:
                filas = self._conexion.execute(
                    "SELECT * FROM sugerencias ORDER BY creado_ts ASC, rowid ASC"
                ).fetchall()
            else:
                filas = self._conexion.execute(
                    "SELECT * FROM sugerencias WHERE correlation_id = ? ORDER BY creado_ts ASC, rowid ASC",
                    (correlation_id,),
                ).fetchall()
        cols = [
            "id", "correlation_id", "equipo", "tipo", "resultado",
            "prioridad", "justificaciones", "modelo", "version",
            "tokens_entrada", "tokens_salida", "costo_usd", "duracion_ms",
            "analisis", "creado_ts",
        ]
        salida: list[dict[str, Any]] = []
        for fila in filas:
            item = dict(zip(cols, fila))
            for clave in ("prioridad", "justificaciones", "analisis"):
                try:
                    item[clave] = json.loads(item.get(clave) or ("[]" if clave == "prioridad" else "{}"))
                except (TypeError, ValueError):
                    pass
            salida.append(item)
        return salida

    def cantidad(self) -> int:
        with self._lock:
            fila = self._conexion.execute("SELECT COUNT(*) FROM sugerencias").fetchone()
        return int(fila[0]) if fila else 0

    def cerrar(self) -> None:
        with self._lock:
            self._conexion.close()
