from __future__ import annotations

import math
import threading
from collections import Counter, deque
from typing import Any

MAX_MUESTRAS = 1000


def _numero(valor: Any) -> float | None:
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numero):
        return None
    return max(0.0, numero)


def _entero(valor: Any) -> int | None:
    try:
        numero = int(valor)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0, numero)


def _percentil(valores: list[float], p: float) -> float | None:
    if not valores:
        return None
    ordenados = sorted(valores)
    if len(ordenados) == 1:
        return ordenados[0]
    posicion = (len(ordenados) - 1) * p
    inferior = int(math.floor(posicion))
    superior = int(math.ceil(posicion))
    if inferior == superior:
        return ordenados[inferior]
    peso = posicion - inferior
    return ordenados[inferior] * (1 - peso) + ordenados[superior] * peso


def _copia(valor: Any) -> Any:
    if isinstance(valor, Counter):
        return dict(valor)
    if isinstance(valor, dict):
        return {str(clave): _copia(item) for clave, item in valor.items()}
    if isinstance(valor, list):
        return [_copia(item) for item in valor]
    return valor


class Metricas:
    def __init__(self, max_muestras: int = MAX_MUESTRAS) -> None:
        self._lock = threading.RLock()
        self._max_muestras = max(1, int(max_muestras))
        self._notas_procesadas = 0
        self._eventos_por_tipo: Counter[str] = Counter()
        self._ordenes_por_estado: Counter[str] = Counter()
        self._latencias: dict[str, deque[float]] = {}
        self._errores = 0
        self._fallos_enlace = 0
        self._breaker_estado = "cerrado"
        self._pendientes_sincronizar = 0
        self._llm_llamadas: int | None = None
        self._llm_tokens_entrada: int | None = None
        self._llm_tokens_salida: int | None = None
        self._llm_costo_usd: float | None = None
        self._cuotas_excedidas = 0
        self._mensajes_descartados = 0

    def registrar_nota_procesada(self, cantidad: int = 1) -> None:
        try:
            with self._lock:
                self._notas_procesadas += max(0, int(cantidad))
        except Exception:
            pass

    def registrar_evento(self, tipo: str, cantidad: int = 1) -> None:
        try:
            with self._lock:
                self._eventos_por_tipo[str(tipo or "desconocido")] += max(0, int(cantidad))
        except Exception:
            pass

    def registrar_orden(self, estado: str, cantidad: int = 1) -> None:
        try:
            with self._lock:
                self._ordenes_por_estado[str(estado or "desconocido")] += max(0, int(cantidad))
        except Exception:
            pass

    def registrar_latencia(self, paso: str, segundos: float) -> None:
        try:
            numero = _numero(segundos)
            if numero is None:
                return
            clave = str(paso or "sin_paso")
            with self._lock:
                muestras = self._latencias.setdefault(
                    clave, deque(maxlen=self._max_muestras)
                )
                muestras.append(numero)
        except Exception:
            pass

    def registrar_error(self, cantidad: int = 1) -> None:
        try:
            with self._lock:
                self._errores += max(0, int(cantidad))
        except Exception:
            pass

    def registrar_fallo_enlace(self, cantidad: int = 1) -> None:
        try:
            with self._lock:
                self._fallos_enlace += max(0, int(cantidad))
        except Exception:
            pass

    def set_breaker_estado(self, estado: str) -> None:
        try:
            with self._lock:
                self._breaker_estado = str(estado or "cerrado")
        except Exception:
            pass

    def set_pendientes_sincronizar(self, cantidad: int) -> None:
        try:
            with self._lock:
                self._pendientes_sincronizar = max(0, int(cantidad))
        except Exception:
            pass

    def registrar_llm(
        self,
        *,
        llamadas: int = 1,
        tokens_entrada: int | None = None,
        tokens_salida: int | None = None,
        costo_usd: float | None = None,
    ) -> None:
        try:
            with self._lock:
                self._llm_llamadas = (self._llm_llamadas or 0) + max(0, int(llamadas))
                if tokens_entrada is not None:
                    self._llm_tokens_entrada = (self._llm_tokens_entrada or 0) + max(
                        0, int(tokens_entrada)
                    )
                if tokens_salida is not None:
                    self._llm_tokens_salida = (self._llm_tokens_salida or 0) + max(
                        0, int(tokens_salida)
                    )
                costo = _numero(costo_usd)
                if costo is not None:
                    self._llm_costo_usd = (self._llm_costo_usd or 0.0) + costo
        except Exception:
            pass

    def registrar_cuota_excedida(self, cantidad: int = 1) -> None:
        try:
            with self._lock:
                self._cuotas_excedidas += max(0, int(cantidad))
        except Exception:
            pass

    def registrar_mensaje_descartado(self, cantidad: int = 1) -> None:
        try:
            with self._lock:
                self._mensajes_descartados += max(0, int(cantidad))
        except Exception:
            pass

    def snapshot(self) -> dict[str, Any]:
        try:
            with self._lock:
                latencias = {}
                for paso, muestras in self._latencias.items():
                    valores = list(muestras)
                    latencias[paso] = {
                        "count": len(valores),
                        "p50": _percentil(valores, 0.50),
                        "p95": _percentil(valores, 0.95),
                    }
                return {
                    "notas_procesadas": self._notas_procesadas,
                    "eventos_por_tipo": _copia(self._eventos_por_tipo),
                    "ordenes_por_estado": _copia(self._ordenes_por_estado),
                    "latencia_por_paso": latencias,
                    "errores": self._errores,
                    "fallos_enlace": self._fallos_enlace,
                    "breaker_estado": self._breaker_estado,
                    "pendientes_sincronizar": self._pendientes_sincronizar,
                    "llm_llamadas": self._llm_llamadas,
                    "llm_tokens_entrada": self._llm_tokens_entrada,
                    "llm_tokens_salida": self._llm_tokens_salida,
                    "llm_tokens": (
                        self._llm_tokens_entrada + self._llm_tokens_salida
                        if self._llm_tokens_entrada is not None
                        and self._llm_tokens_salida is not None
                        else None
                    ),
                    "llm_costo_usd": self._llm_costo_usd,
                    "cuotas_excedidas": self._cuotas_excedidas,
                    "mensajes_descartados": self._mensajes_descartados,
                }
        except Exception:
            return {
                "notas_procesadas": 0,
                "eventos_por_tipo": {},
                "ordenes_por_estado": {},
                "latencia_por_paso": {},
                "errores": 0,
                "fallos_enlace": 0,
                "breaker_estado": "desconocido",
                "pendientes_sincronizar": 0,
                "llm_llamadas": None,
                "llm_tokens_entrada": None,
                "llm_tokens_salida": None,
                "llm_tokens": None,
                "llm_costo_usd": None,
                "cuotas_excedidas": 0,
                "mensajes_descartados": 0,
            }

    def reset(self) -> None:
        try:
            with self._lock:
                self._notas_procesadas = 0
                self._eventos_por_tipo.clear()
                self._ordenes_por_estado.clear()
                self._latencias.clear()
                self._errores = 0
                self._fallos_enlace = 0
                self._breaker_estado = "cerrado"
                self._pendientes_sincronizar = 0
                self._llm_llamadas = None
                self._llm_tokens_entrada = None
                self._llm_tokens_salida = None
                self._llm_costo_usd = None
                self._cuotas_excedidas = 0
                self._mensajes_descartados = 0
        except Exception:
            pass


METRICAS = Metricas()
