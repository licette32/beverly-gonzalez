from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from planta_contrato import NotaRecorrida

from .config import (
    CUOTA_AUDIO_RECORRIDA_S,
    CUOTA_FOTOS_RECORRIDA,
    CUOTA_NOTAS_HORA_ESCENARIO,
    CUOTA_NOTAS_HORA_OPERADOR,
    CUOTA_NOTAS_RECORRIDA,
    FOTOS_MAX_POR_NOTA,
    ID_MAX,
    OPERADOR_MAX,
)
from .limites import Limite

VENTANA_HORA_S = 3600.0


@dataclass(frozen=True)
class DecisionCuotas:
    permitir_llm: bool
    fotos_vision_permitidas: int
    motivos: tuple[Limite, ...]


def _clave(valor: str, maximo: int = ID_MAX) -> str:
    return (valor or "sin-valor")[:maximo]


def _recortar_lista(lista: list[float], ahora: float) -> None:
    corte = ahora - VENTANA_HORA_S
    while lista and lista[0] < corte:
        lista.pop(0)


class CuotasOpcionales:
    def __init__(
        self,
        *,
        escenario: str,
        notas_hora_operador: int = CUOTA_NOTAS_HORA_OPERADOR,
        notas_hora_escenario: int = CUOTA_NOTAS_HORA_ESCENARIO,
        notas_recorrida: int = CUOTA_NOTAS_RECORRIDA,
        fotos_recorrida: int = CUOTA_FOTOS_RECORRIDA,
        audio_recorrida_s: float = CUOTA_AUDIO_RECORRIDA_S,
        fotos_max_por_nota: int = FOTOS_MAX_POR_NOTA,
    ) -> None:
        self._escenario = _clave(escenario, 128) or "sin-escenario"
        self._notas_hora_operador = max(0, int(notas_hora_operador))
        self._notas_hora_escenario = max(0, int(notas_hora_escenario))
        self._notas_recorrida_max = max(0, int(notas_recorrida))
        self._fotos_recorrida_max = max(0, int(fotos_recorrida))
        self._audio_recorrida_max = max(0.0, float(audio_recorrida_s))
        self._fotos_max_por_nota = max(0, int(fotos_max_por_nota))
        self._lock = threading.RLock()
        self._notas_operador: dict[str, list[float]] = {}
        self._notas_escenario: list[float] = []
        self._notas_recorrida: dict[str, int] = {}
        self._fotos_recorrida: dict[str, int] = {}
        self._audio_recorrida: dict[str, float] = {}

    def _limpiar(self, ahora: float) -> None:
        _recortar_lista(self._notas_escenario, ahora)
        for lista in self._notas_operador.values():
            _recortar_lista(lista, ahora)

    def evaluar_nota(
        self,
        nota: NotaRecorrida,
        *,
        fotos: Sequence[str] | None = None,
        ahora: float | None = None,
    ) -> DecisionCuotas:
        momento = time.monotonic() if ahora is None else ahora
        operador = _clave(nota.operador, OPERADOR_MAX) or "sin-operador"
        recorrida = _clave(nota.recorrida_id or nota.id) or "sin-recorrida"
        urls_fotos = list(nota.fotos if fotos is None else fotos)
        motivos: list[Limite] = []

        with self._lock:
            self._limpiar(momento)
            lista_operador = self._notas_operador.setdefault(operador, [])
            contador_recorrida = self._notas_recorrida.get(recorrida, 0)
            contador_fotos = self._fotos_recorrida.get(recorrida, 0)

            if len(lista_operador) >= self._notas_hora_operador:
                motivos.append(
                    Limite(
                        "cuota_notas_hora_operador",
                        f"{len(lista_operador)}>={self._notas_hora_operador}",
                        {"operador": operador, "maximo": self._notas_hora_operador},
                    )
                )
            if len(self._notas_escenario) >= self._notas_hora_escenario:
                motivos.append(
                    Limite(
                        "cuota_notas_hora_escenario",
                        f"{len(self._notas_escenario)}>={self._notas_hora_escenario}",
                        {
                            "escenario": self._escenario,
                            "maximo": self._notas_hora_escenario,
                        },
                    )
                )
            if contador_recorrida >= self._notas_recorrida_max:
                motivos.append(
                    Limite(
                        "cuota_notas_recorrida",
                        f"{contador_recorrida}>={self._notas_recorrida_max}",
                        {"recorrida_id": recorrida, "maximo": self._notas_recorrida_max},
                    )
                )

            fotos_disponibles = max(0, self._fotos_recorrida_max - contador_fotos)
            fotos_permitidas = min(
                len(urls_fotos), fotos_disponibles, self._fotos_max_por_nota
            )
            if contador_fotos + len(urls_fotos) > self._fotos_recorrida_max:
                motivos.append(
                    Limite(
                        "cuota_fotos_recorrida",
                        f"{contador_fotos + len(urls_fotos)}>{self._fotos_recorrida_max}",
                        {
                            "recorrida_id": recorrida,
                            "cantidad": len(urls_fotos),
                            "maximo": self._fotos_recorrida_max,
                        },
                    )
                )

            lista_operador.append(momento)
            self._notas_escenario.append(momento)
            self._notas_recorrida[recorrida] = contador_recorrida + 1
            self._fotos_recorrida[recorrida] = min(
                self._fotos_recorrida_max, contador_fotos + len(urls_fotos)
            ) if self._fotos_recorrida_max else contador_fotos

        permitir_llm = not motivos
        return DecisionCuotas(
            permitir_llm=permitir_llm,
            fotos_vision_permitidas=fotos_permitidas,
            motivos=tuple(motivos),
        )

    def registrar_audio(
        self,
        recorrida_id: str,
        segundos: float,
        *,
        ahora: float | None = None,
    ) -> list[Limite]:
        if not recorrida_id:
            recorrida_id = "sin-recorrida"
        recorrida = _clave(recorrida_id)
        segundos = max(0.0, float(segundos))
        with self._lock:
            usado = self._audio_recorrida.get(recorrida, 0.0)
            nuevo = usado + segundos
            self._audio_recorrida[recorrida] = nuevo
            if nuevo <= self._audio_recorrida_max:
                return []
            return [
                Limite(
                    "cuota_audio_recorrida",
                    f"{nuevo:.3f}>{self._audio_recorrida_max:.3f}",
                    {
                        "recorrida_id": recorrida,
                        "segundos": round(nuevo, 3),
                        "maximo": self._audio_recorrida_max,
                    },
                )
            ]
