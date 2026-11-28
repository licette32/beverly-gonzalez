from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterator

POSTGRES_REINTENTOS = 3

DDL_TABLA = """
CREATE TABLE IF NOT EXISTS habilitas (
    orden_id TEXT PRIMARY KEY,
    numero INTEGER NOT NULL,
    anio INTEGER NOT NULL,
    CONSTRAINT habilitas_numero_anio_key UNIQUE (numero, anio)
)
"""

DDL_SECUENCIA = """
CREATE SEQUENCE IF NOT EXISTS habilita_numero_seq START WITH 13
"""

SQL_AJUSTAR_SECUENCIA = """
SELECT setval(
    'habilita_numero_seq',
    GREATEST((SELECT COALESCE(MAX(numero), %s) FROM habilitas), %s)
)
"""

SQL_OBTENER = """
SELECT numero, anio FROM habilitas WHERE orden_id = %s
"""

SQL_INSERTAR = """
INSERT INTO habilitas (orden_id, numero, anio) VALUES (%s, %s, %s)
"""

SQL_LISTAR = """
SELECT orden_id, numero, anio FROM habilitas ORDER BY anio, numero
"""


class ErrorHabilitaNumero(Exception):
    def __init__(self, operacion: str, causa: Exception) -> None:
        super().__init__(f"falló {operacion} en Postgres: {causa}")
        self.operacion = operacion
        self.causa = causa


@dataclass(frozen=True)
class FilaHabilita:
    orden_id: str
    numero: int
    anio: int


def numero_habilita(numero: int, anio: int | str) -> str:
    return f"HAB-{int(anio):04d}-{int(numero):04d}"


class RepositorioHabilitasMemoria:
    def __init__(self, inicio: int = 13) -> None:
        self._secuencia = int(inicio) - 1
        self._filas: dict[str, FilaHabilita] = {}

    def asignar(self, orden_id: str, anio: int | str | None = None) -> int:
        fila = self._filas.get(orden_id)
        if fila is not None:
            return fila.numero
        anio_resuelto = int(anio or datetime.now(timezone.utc).year)
        self._secuencia += 1
        self._filas[orden_id] = FilaHabilita(orden_id, self._secuencia, anio_resuelto)
        return self._secuencia

    def obtener(self, orden_id: str) -> FilaHabilita | None:
        return self._filas.get(orden_id)

    def listar(self) -> tuple[FilaHabilita, ...]:
        return tuple(self._filas.values())


class RepositorioHabilitasPostgres:
    def __init__(self, dsn: str, inicio: int = 13) -> None:
        self._dsn = dsn
        self._inicio = int(inicio)
        self._inicializado = False

    @contextmanager
    def _conectar(self) -> Iterator[Any]:
        conexion = self._abrir_conexion()
        with conexion:
            yield conexion

    def _abrir_conexion(self) -> Any:
        psycopg = self._psycopg()
        ultimo: Exception | None = None
        for intento in range(POSTGRES_REINTENTOS):
            try:
                conexion = psycopg.connect(self._dsn, connect_timeout=2)
                self._inicializar(conexion)
                return conexion
            except Exception as exc:
                ultimo = exc
                if intento + 1 < POSTGRES_REINTENTOS:
                    continue
        raise ErrorHabilitaNumero("conectar", ultimo or RuntimeError("sin conexión"))

    @staticmethod
    def _psycopg() -> Any:
        import psycopg

        return psycopg

    def _inicializar(self, conexion: Any) -> None:
        if self._inicializado:
            return
        with conexion.cursor() as cursor:
            cursor.execute(DDL_TABLA)
            cursor.execute(DDL_SECUENCIA)
            cursor.execute(SQL_AJUSTAR_SECUENCIA, (self._inicio - 1, self._inicio - 1))
        self._inicializado = True

    def asignar(self, orden_id: str, anio: int | str | None = None) -> int:
        anio_resuelto = int(anio or datetime.now(timezone.utc).year)
        try:
            with self._conectar() as conexion:
                with conexion.cursor() as cursor:
                    cursor.execute(SQL_OBTENER, (orden_id,))
                    fila = cursor.fetchone()
                    if fila is not None:
                        return int(fila[0])
                    cursor.execute("SELECT nextval('habilita_numero_seq')")
                    numero = int(cursor.fetchone()[0])
                    cursor.execute(SQL_INSERTAR, (orden_id, numero, anio_resuelto))
                    return numero
        except ErrorHabilitaNumero:
            raise
        except Exception as exc:
            raise ErrorHabilitaNumero("asignar número de habilita", exc) from exc

    def obtener(self, orden_id: str) -> FilaHabilita | None:
        try:
            with self._conectar() as conexion:
                with conexion.cursor() as cursor:
                    cursor.execute(SQL_OBTENER, (orden_id,))
                    fila = cursor.fetchone()
        except Exception as exc:
            raise ErrorHabilitaNumero("obtener número de habilita", exc) from exc
        if fila is None:
            return None
        return FilaHabilita(orden_id, int(fila[0]), int(fila[1]))

    def listar(self) -> tuple[FilaHabilita, ...]:
        try:
            with self._conectar() as conexion:
                with conexion.cursor() as cursor:
                    cursor.execute(SQL_LISTAR)
                    filas = cursor.fetchall()
        except Exception as exc:
            raise ErrorHabilitaNumero("listar habilitas", exc) from exc
        return tuple(FilaHabilita(str(fila[0]), int(fila[1]), int(fila[2])) for fila in filas)
