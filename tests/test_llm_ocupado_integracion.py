from __future__ import annotations

import threading
import time
from typing import Any
from unittest.mock import patch

from planta_contrato import Topicos

from sistema.causas import EvidenciaEquipo
from sistema.flujo import procesar
from sistema.heartbeat import Latido
from sistema.llm import PASO_ANALISIS_LLM, AnalizadorLLM
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from test_decisiones import DESDE, HASTA, CatalogoFalso, causa_orden
from test_decisiones import evento_sensor
from test_llm_niveles import ANTECEDENTE


class ClienteDiezSegundos:
    def __init__(self) -> None:
        self.comenzado = threading.Event()
        self.soltar = threading.Event()
        self.llamadas = 0
        self._lock = threading.Lock()

    def chatear(self, modelo: str, esquema: dict[str, Any], mensajes: list[dict[str, Any]]) -> dict[str, Any]:
        with self._lock:
            self.llamadas += 1
        self.comenzado.set()
        self.soltar.wait(10)
        return {"model": modelo, "message": {"content": '{"prioridad": [], "justificaciones": []}'}}


class ClienteMQTTFalso:
    def __init__(self) -> None:
        self.publicaciones: list[tuple[str, Any]] = []
        self._lock = threading.Lock()

    def publicar(self, topico: str, mensaje: Any) -> None:
        with self._lock:
            self.publicaciones.append((topico, mensaje))

    def cantidad(self) -> int:
        with self._lock:
            return len([topico for topico, _ in self.publicaciones if topico == Topicos.ESTADO])


def _causas() -> list[Any]:
    base = causa_orden()  # F04
    otra = base.__class__(**{**base.__dict__, "codigo_falla": "F05"})
    return [base, otra]


def _procesar_nota(
    analizador: AnalizadorLLM,
    registro: RegistroDecisionesMemoria,
    nota_id: str,
) -> Any:
    evento = evento_sensor(equipo="B-101", evento_id=nota_id)
    evidencia = EvidenciaEquipo("B-101", DESDE, HASTA, ())
    with patch("sistema.flujo.causas_probables", return_value=_causas()):
        return procesar(
            evento,
            evidencia,
            [ANTECEDENTE],
            CatalogoFalso(),
            {"B-101": "marcha"},
            registro=registro,
            analizador=analizador,
        )


def test_nota_lenta_segunda_nota_no_espera_y_latido_sigue_publicando() -> None:
    cliente = ClienteDiezSegundos()
    registro = RegistroDecisionesMemoria()
    analizador = AnalizadorLLM(
        habilitado=True,
        agrafo=True,
        base_url="http://localhost:11434",
        modelo="modelo-lento",
        cliente=cliente,
        nube_base_url="",
        registro=registro,
        nivel1_timeout_s=1.0,
        plazo_total_s=1.0,
    )

    mqtt = ClienteMQTTFalso()
    from sistema.llm_grafo import precalentar_grafo

    precalentar_grafo(analizador)
    latido = Latido(
        mqtt,  # type: ignore[arg-type]
        "test-llm-ocupado",
        intervalo_s=0.05,  # type: ignore[arg-type]
        pendientes=lambda: 0,
        enlace_ok=lambda: True,
    )
    latido.start()
    try:
        time.sleep(0.12)
        latidos_inicio = mqtt.cantidad()
        assert latidos_inicio >= 1

        inicio_primera = time.monotonic()
        _procesar_nota(analizador, registro, "NOTA-1")
        duracion_primera = time.monotonic() - inicio_primera
        # Propiedad esencial: no espera los 10 s del cliente (timeout/plazo ~1 s).
        # Margen amplio para absorber jitter de CI y contención del executor global de 1 worker.
        assert duracion_primera < 5.0
        assert cliente.comenzado.is_set()
        latidos_tras_primera = mqtt.cantidad()
        assert latidos_tras_primera > latidos_inicio

        inicio_segunda = time.monotonic()
        _procesar_nota(analizador, registro, "NOTA-2")
        duracion_segunda = time.monotonic() - inicio_segunda

        # Propiedad esencial: la segunda nota no espera los 10 s del cliente bloqueado.
        # Margen amplio para absorber jitter de CI y de máquinas con carga.
        assert duracion_segunda < 1.0, duracion_segunda
        assert cliente.llamadas == 1

        filas_segunda = [
            fila
            for fila in registro.listar("NOTA-2")
            if fila.paso == PASO_ANALISIS_LLM
        ]
        assert any(
            fila.argumentos.get("resultado") == "llm_ocupado" and fila.modelo == "reglas"
            for fila in filas_segunda
        )

        latidos_tras_segunda = mqtt.cantidad()
        time.sleep(0.15)
        assert mqtt.cantidad() > latidos_tras_segunda
        assert latido.is_alive()
    finally:
        cliente.soltar.set()
        latido.detener()
        latido.join(timeout=2)
