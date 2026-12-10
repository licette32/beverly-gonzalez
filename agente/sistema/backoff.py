from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from enum import Enum
from typing import Any

from .repositorio_decisiones import MODELO_CONTROL, RegistroDecisiones, registrar_directo


class EstadoBreaker(Enum):
    cerrado = "cerrado"
    abierto = "abierto"
    semiabierto = "semiabierto"


class BackoffCircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        reset_timeout_s: float = 5.0,
        backoff_base_s: float = 0.5,
        backoff_cap_s: float = 10.0,
        jitter: bool = True,
        reloj: Callable[[], float] = time.monotonic,
        aleatorio: Any | None = None,
        registro: RegistroDecisiones | None = None,
        correlation_id: str = "backoff",
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.reset_timeout_s = max(0.0, float(reset_timeout_s))
        self.backoff_base_s = max(0.0, float(backoff_base_s))
        self.backoff_cap_s = max(0.0, float(backoff_cap_s))
        self.jitter = bool(jitter)
        self._reloj = reloj
        self._aleatorio = aleatorio if aleatorio is not None else random.Random()
        self._registro = registro
        self._correlation_id = correlation_id
        self._lock = threading.RLock()
        self._estado = EstadoBreaker.cerrado
        self._fallos = 0
        self._retraso_actual = 0.0
        self._proximo_intento = 0.0
        self._prueba_en_curso = False

    @property
    def estado(self) -> EstadoBreaker:
        with self._lock:
            return self._estado

    @property
    def fallos(self) -> int:
        with self._lock:
            return self._fallos

    @property
    def retraso_actual(self) -> float:
        with self._lock:
            return self._retraso_actual

    @property
    def proximo_intento(self) -> float:
        with self._lock:
            return self._proximo_intento

    def _registrar(self, paso: str, argumentos: dict[str, Any]) -> None:
        registrar_directo(
            self._registro,
            correlation_id=self._correlation_id,
            paso=paso,
            modelo=MODELO_CONTROL,
            argumentos=argumentos,
        )

    def _techo(self) -> float:
        if self.backoff_base_s <= 0 or self.backoff_cap_s <= 0:
            return 0.0
        exponente = max(0, self._fallos - 1)
        return min(self.backoff_cap_s, self.backoff_base_s * (2**exponente))

    def _retraso(self) -> float:
        techo = self._techo()
        if not self.jitter:
            return techo
        return self._aleatorio.uniform(0.0, techo)

    def allow(self) -> bool:
        with self._lock:
            ahora = self._reloj()
            if self._estado == EstadoBreaker.cerrado:
                return True
            if self._estado == EstadoBreaker.semiabierto:
                if self._prueba_en_curso:
                    return False
                self._prueba_en_curso = True
                self._registrar(
                    "breaker_semiabierto",
                    {"intentos": self._fallos, "retraso_s": self._retraso_actual},
                )
                return True
            if ahora < self._proximo_intento or self._prueba_en_curso:
                return False
            self._estado = EstadoBreaker.semiabierto
            self._prueba_en_curso = True
            self._registrar(
                "breaker_semiabierto",
                {"intentos": self._fallos, "retraso_s": self._retraso_actual},
            )
            return True

    def record_failure(self, motivo: str = "") -> float:
        with self._lock:
            ahora = self._reloj()
            anterior = self._estado
            self._fallos += 1
            self._retraso_actual = self._retraso()
            self._registrar(
                "backoff_reintento",
                {
                    "intento": self._fallos,
                    "retraso_s": round(self._retraso_actual, 6),
                    "estado": anterior.value,
                    "motivo": motivo[:200],
                },
            )
            abrir = self._fallos >= self.failure_threshold or anterior in {
                EstadoBreaker.abierto,
                EstadoBreaker.semiabierto,
            }
            if abrir:
                self._estado = EstadoBreaker.abierto
                self._proximo_intento = ahora + self.reset_timeout_s
                self._prueba_en_curso = False
                if anterior != EstadoBreaker.abierto:
                    self._registrar(
                        "breaker_abierto",
                        {
                            "intentos": self._fallos,
                            "reset_timeout_s": self.reset_timeout_s,
                            "retraso_s": round(self._retraso_actual, 6),
                            "motivo": motivo[:200],
                        },
                    )
            else:
                self._estado = EstadoBreaker.cerrado
                self._proximo_intento = ahora + self._retraso_actual
                self._prueba_en_curso = False
            return self._retraso_actual

    def record_success(self) -> None:
        with self._lock:
            anterior = self._estado
            self._estado = EstadoBreaker.cerrado
            self._fallos = 0
            self._retraso_actual = 0.0
            self._proximo_intento = 0.0
            self._prueba_en_curso = False
            if anterior != EstadoBreaker.cerrado:
                self._registrar("breaker_cerrado", {"estado_anterior": anterior.value})

    def retraso_proximo(self, intervalo_s: float) -> float:
        with self._lock:
            if self._fallos == 0:
                return max(0.0, intervalo_s)
            if self._estado == EstadoBreaker.abierto:
                return max(0.0, self._proximo_intento - self._reloj())
            if self._estado == EstadoBreaker.semiabierto:
                return 0.0
            return max(0.0, self._retraso_actual)

    def reset_on_recovery(self) -> None:
        self.record_success()
