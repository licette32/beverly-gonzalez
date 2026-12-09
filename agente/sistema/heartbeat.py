import json
import logging
import os
import sqlite3
import threading
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from planta_contrato import EstadoSistema, Topicos

from .backoff import BackoffCircuitBreaker
from .config import (
    BACKOFF_BASE_S,
    BACKOFF_CAP_S,
    BACKOFF_JITTER,
    BREAKER_FAILURE_THRESHOLD,
    BREAKER_RESET_TIMEOUT_S,
    ENLACE_SONDA_INTERVALO_S,
    ENLACE_SONDA_TIMEOUT_S,
    ENLACE_SONDA_URL,
)
from .mqtt import ClienteMQTT
from .repositorio_decisiones import RegistroDecisiones

log = logging.getLogger(__name__)

# Cola de salida persistida: sobrevive a un reinicio. Ver Anexo 3 (E · Sin enlace).
RUTA_COLA_SALIDA = Path(
    os.getenv("COLA_SALIDA_DB", "").strip()
    or str(Path(__file__).resolve().parents[1] / "datos" / "cola_salida.sqlite3")
)

ESTADO_PENDIENTE = "pendiente"
ESTADO_PROCESADO = "procesado"


@dataclass(frozen=True)
class EntradaSalida:
    """Fila de ``cola_salida``: una salida al exterior pendiente de drenar."""

    id: str
    tipo: str
    payload: str
    creado_ts: str
    estado: str


def _payload_json(payload: Any) -> str:
    if payload is None:
        return "{}"
    if isinstance(payload, str):
        return payload
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump(mode="json")
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return json.dumps({"valor": str(payload)}, ensure_ascii=False)


class ColaPendientes:
    """Cola de salida persistida con drenaje en orden e idempotencia.

    Reemplaza el set en memoria: mientras ``enlace_ok`` es ``false`` se encola lo
    que sale al exterior en la tabla ``cola_salida`` (id determinista, tipo,
    payload, creado_ts, estado); al volver el enlace se drena en orden de
    ``creado_ts`` y con idempotencia (cada fila se procesa una sola vez, sin
    duplicar eventos ni órdenes) y persiste a través de reinicios.

    ``pendientes_sincronizar`` equivale a la cantidad de filas ``pendiente``.
    """

    def __init__(
        self,
        ruta: str | Path | None = None,
        arriba_inicial: bool = True,
        drenar: Callable[[EntradaSalida], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._arriba = arriba_inicial
        self._drenar_cb = drenar
        if ruta is None:
            destino = ":memory:"
        else:
            ruta_p = Path(ruta)
            if str(ruta) != ":memory:":
                ruta_p.parent.mkdir(parents=True, exist_ok=True)
                destino = str(ruta_p)
            else:
                destino = ":memory:"
        self._conexion = sqlite3.connect(destino, check_same_thread=False)
        with self._lock:
            self._conexion.execute(
                """
                CREATE TABLE IF NOT EXISTS cola_salida (
                    id TEXT PRIMARY KEY,
                    tipo TEXT NOT NULL DEFAULT '',
                    payload TEXT NOT NULL DEFAULT '{}',
                    creado_ts TEXT NOT NULL,
                    estado TEXT NOT NULL DEFAULT 'pendiente'
                )
                """
            )
            self._conexion.execute(
                """
                CREATE INDEX IF NOT EXISTS cola_salida_orden
                ON cola_salida (estado, creado_ts)
                """
            )
            self._conexion.commit()

    def set_drenar(self, drenar: Callable[[EntradaSalida], None] | None) -> None:
        """Conecta el despachador por ítem (``drenar=``); no reemite, re-ejecuta."""
        with self._lock:
            self._drenar_cb = drenar

    @property
    def arriba(self) -> bool:
        with self._lock:
            return self._arriba

    def actualizar_enlace(self, arriba: bool, drenar: bool = True) -> bool:
        with self._lock:
            cambiado = arriba != self._arriba
            self._arriba = arriba
        if arriba and drenar:
            # Al volver el enlace se drena en orden; también tras un reinicio.
            self.drenar()
        return arriba if cambiado else False

    def agregar(
        self,
        identificador: str,
        tipo: str | None = None,
        payload: Any = None,
    ) -> None:
        """Encola una salida al exterior si el enlace está caído.

        ``identificador`` es el id determinista; repetirlo no duplica la fila.
        """
        ident = str(identificador)
        if not ident:
            return
        tipo_fila = tipo if tipo is not None else ident.split(":", 1)[0]
        with self._lock:
            if self._arriba:
                # Encolar lo que sale al exterior solo si enlace_ok=false.
                return
            # Persistencia idempotente: no duplicar eventos ni órdenes.
            self._conexion.execute(
                """
                INSERT INTO cola_salida (id, tipo, payload, creado_ts, estado)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                (
                    ident,
                    str(tipo_fila),
                    _payload_json(payload),
                    datetime.now(timezone.utc).isoformat(),
                    ESTADO_PENDIENTE,
                ),
            )
            self._conexion.commit()

    def cantidad(self) -> int:
        with self._lock:
            fila = self._conexion.execute(
                "SELECT COUNT(*) FROM cola_salida WHERE estado = ?",
                (ESTADO_PENDIENTE,),
            ).fetchone()
        return int(fila[0]) if fila else 0

    def ids(self) -> tuple[str, ...]:
        with self._lock:
            filas = self._conexion.execute(
                "SELECT id FROM cola_salida WHERE estado = ? ORDER BY id",
                (ESTADO_PENDIENTE,),
            ).fetchall()
        return tuple(str(f[0]) for f in filas)

    def pendientes(self) -> list[EntradaSalida]:
        """Filas pendientes en orden de drenaje (creado_ts, inserción)."""
        with self._lock:
            filas = self._conexion.execute(
                """
                SELECT id, tipo, payload, creado_ts, estado
                FROM cola_salida
                WHERE estado = ?
                ORDER BY creado_ts ASC, rowid ASC
                """,
                (ESTADO_PENDIENTE,),
            ).fetchall()
        return [EntradaSalida(*map(str, f)) for f in filas]

    def pendientes_sincronizar(self) -> int:
        return self.cantidad()

    def drenar(self) -> int:
        """Drena en orden y con idempotencia; devuelve cuántas se procesaron.

        Con callback ``drenar`` se invoca por fila en orden; si falla, la fila
        queda ``pendiente`` y se detiene el drenaje (no se salta el orden).
        """
        procesadas = 0
        with self._lock:
            while True:
                fila = self._conexion.execute(
                    """
                    SELECT id, tipo, payload, creado_ts, estado
                    FROM cola_salida
                    WHERE estado = ?
                    ORDER BY creado_ts ASC, rowid ASC
                    LIMIT 1
                    """,
                    (ESTADO_PENDIENTE,),
                ).fetchone()
                if fila is None:
                    break
                entrada = EntradaSalida(*map(str, fila))
                if self._drenar_cb is not None:
                    try:
                        self._drenar_cb(entrada)
                    except Exception:
                        log.exception(
                            "no se pudo drenar la salida %s; queda pendiente",
                            entrada.id,
                        )
                        break
                # Marcado condicional: procesa una sola vez (sin duplicados).
                cur = self._conexion.execute(
                    """
                    UPDATE cola_salida SET estado = ?
                    WHERE id = ? AND estado = ?
                    """,
                    (ESTADO_PROCESADO, entrada.id, ESTADO_PENDIENTE),
                )
                self._conexion.commit()
                if cur.rowcount == 0:
                    continue
                procesadas += 1
        return procesadas

    def cerrar(self) -> None:
        with self._lock:
            self._conexion.close()


# Alias explícito para la cola de salida persistida.
ColaSalida = ColaPendientes


class SondaEnlace(threading.Thread):
    def __init__(
        self,
        url: str = ENLACE_SONDA_URL,
        timeout_s: float = ENLACE_SONDA_TIMEOUT_S,
        intervalo_s: float = ENLACE_SONDA_INTERVALO_S,
        urlopen: Callable[[str, float], Any] | None = None,
        al_cambio: Callable[[bool], None] | None = None,
        arriba_inicial: bool = True,
        breaker: BackoffCircuitBreaker | None = None,
        registro: RegistroDecisiones | None = None,
    ) -> None:
        super().__init__(name="sonda-enlace", daemon=True)
        self._url = url
        self._timeout_s = timeout_s
        self._intervalo_s = intervalo_s
        self._urlopen = urlopen if urlopen is not None else urllib.request.urlopen
        self._al_cambio = al_cambio
        self._arriba = arriba_inicial
        self._detener = threading.Event()
        self._breaker = breaker or BackoffCircuitBreaker(
            failure_threshold=BREAKER_FAILURE_THRESHOLD,
            reset_timeout_s=BREAKER_RESET_TIMEOUT_S,
            backoff_base_s=BACKOFF_BASE_S,
            backoff_cap_s=BACKOFF_CAP_S,
            jitter=BACKOFF_JITTER,
            registro=registro,
            correlation_id="sonda_enlace",
        )

    @property
    def arriba(self) -> bool:
        return self._arriba

    def _marcar(self, arriba: bool) -> bool:
        if arriba == self._arriba:
            return arriba
        self._arriba = arriba
        if self._al_cambio is not None:
            try:
                self._al_cambio(arriba)
            except Exception:
                log.exception("falló el aviso de cambio de enlace")
        return arriba

    def probar(self) -> bool:
        if not self._breaker.allow():
            return self._arriba
        try:
            with self._urlopen(self._url, timeout=self._timeout_s) as respuesta:
                datos = json.load(respuesta)
                if isinstance(datos, dict) and "arriba" in datos:
                    arriba = bool(datos.get("arriba", True))
                else:
                    arriba = False
        except Exception as exc:
            log.warning("sonda de enlace sin respuesta: %s", exc)
            arriba = False
        if arriba:
            self._breaker.record_success()
            self._marcar(True)
        else:
            self._breaker.record_failure("sonda_sin_respuesta_o_arriba_false")
            self._marcar(False)
        return arriba

    def espera_s(self, intervalo_s: float | None = None) -> float:
        return self._breaker.retraso_proximo(
            self._intervalo_s if intervalo_s is None else intervalo_s
        )

    def run(self) -> None:
        while not self._detener.is_set():
            self.probar()
            if self._detener.wait(self.espera_s()):
                return

    def detener(self) -> None:
        self._detener.set()


class Latido(threading.Thread):
    def __init__(
        self,
        cliente: ClienteMQTT,
        sistema: str,
        intervalo_s: int,
        pendientes: Callable[[], int] | None = None,
        enlace_ok: Callable[[], bool] | None = None,
    ):
        super().__init__(name="latido", daemon=True)
        self._cliente = cliente
        self._sistema = sistema
        self._intervalo_s = intervalo_s
        self._pendientes = pendientes
        self._enlace_ok = enlace_ok
        self._detener = threading.Event()

    def run(self) -> None:
        self._publicar()
        while not self._detener.wait(self._intervalo_s):
            self._publicar()

    def detener(self) -> None:
        self._detener.set()

    def _publicar(self) -> None:
        pendientes = self._valor(self._pendientes, 0, "pendientes")
        enlace_ok = self._valor(self._enlace_ok, True, "enlace")
        estado = EstadoSistema(
            ts=datetime.now(timezone.utc),
            sistema=self._sistema,
            enlace_ok=enlace_ok,
            pendientes_sincronizar=pendientes,
        )
        try:
            self._cliente.publicar(Topicos.ESTADO, estado)
        except Exception:
            log.exception("no se pudo publicar el latido")

    @staticmethod
    def _valor(funcion: Callable[[], Any] | None, defecto: Any, nombre: str) -> Any:
        if funcion is None:
            return defecto
        try:
            return funcion()
        except Exception:
            log.exception("no se pudo consultar %s para el latido", nombre)
            return defecto
