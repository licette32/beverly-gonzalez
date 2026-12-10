from __future__ import annotations

import threading
import time
from typing import Any

from sistema.llm import PASO_ANALISIS_LLM, AnalisisPropuesto
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from test_decisiones import evento_sensor
from test_llm_grafo import (
    CAUSAS,
    EVIDENCIA,
    ClienteFalso,
    analizador,
    contenido,
)
from test_llm_niveles import ANTECEDENTE

RESULTADO_LLM_OCUPADO = "llm_ocupado"


class ClienteBloqueado(ClienteFalso):
    def __init__(self) -> None:
        super().__init__(contenido(["F04", "F05"]))
        self.comenzado = threading.Event()
        self.soltar = threading.Event()

    def chatear(self, modelo: str, esquema: dict[str, Any], mensajes: list[dict[str, Any]]) -> dict[str, Any]:
        self.llamadas.append((modelo, mensajes))
        self.comenzado.set()
        self.soltar.wait(10)
        return {"model": modelo, "message": {"content": contenido(["F04", "F05"])}}


def _analizar(a: Any, registro: RegistroDecisionesMemoria, evento_id: str) -> AnalisisPropuesto | None:
    return a.analizar(
        evento=evento_sensor(equipo="B-101", evento_id=evento_id),
        evidencia=EVIDENCIA,
        historial=[ANTECEDENTE],
        causas=CAUSAS,
        registro=registro,
    )


def _filas_ocupado(registro: RegistroDecisionesMemoria, correlation_id: str) -> list[Any]:
    return [
        fila
        for fila in registro.listar(correlation_id)
        if fila.paso == PASO_ANALISIS_LLM
        and fila.argumentos.get("resultado") == RESULTADO_LLM_OCUPADO
    ]


def test_segunda_llamada_con_worker_ocupado_vuelve_inmediato_sin_sumar_fallo() -> None:
    for grafo in (True, False):
        cliente = ClienteBloqueado()
        registro = RegistroDecisionesMemoria()
        a = analizador(cliente, agrafo=grafo, registro=registro, nivel1_timeout_s=1.0, plazo_total_s=5.0)

        primero = threading.Thread(target=_analizar, args=(a, registro, "E-1"), daemon=True)
        primero.start()
        assert cliente.comenzado.wait(2), grafo
        # Dejar que el primero siga en curso; la segunda no debe encolarse.
        fallos_antes = a._fallos_consecutivos
        inicio = time.monotonic()
        resultado = _analizar(a, registro, "E-2")
        duracion = time.monotonic() - inicio

        assert resultado is None, grafo
        assert duracion < 0.1, (grafo, duracion)
        assert a._fallos_consecutivos == fallos_antes, grafo
        filas = _filas_ocupado(registro, "E-2")
        assert len(filas) == 1, (grafo, [f.argumentos for f in registro.listar("E-2")])
        assert filas[0].modelo == "reglas", grafo
        # No se encoló una llamada nueva al cliente.
        assert len(cliente.llamadas) == 1, grafo

        cliente.soltar.set()
        primero.join(timeout=3)
        assert not primero.is_alive(), grafo
