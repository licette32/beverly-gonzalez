from __future__ import annotations

import logging
import sys
import threading
import time
from concurrent.futures import TimeoutError as FuturesTimeoutError
from types import SimpleNamespace
from typing import Any, TypedDict
from unittest.mock import patch

import pytest

from sistema.control_flujo import ControlProceso
from sistema.llm_grafo import (
    _nivel1,
    _obtener_grafo,
    analizar_grafo,
    construir_grafo,
    precalentar_grafo,
)
from sistema.repositorio_decisiones import RegistroDecisionesMemoria, RepositorioDecisionesPostgres
from test_llm_grafo import CAUSAS, EVENTO, EVIDENCIA, ClienteFalso, analizador, analizar


def test_deadline_total_incluye_construccion_y_ejecucion_y_cachea_grafo() -> None:
    plazo_total_s = 0.3
    soltar = threading.Event()
    comenzado = threading.Event()
    construcciones = 0

    class AppBloqueada:
        def invoke(self, estado: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
            comenzado.set()
            soltar.wait(5)
            return estado

    app = AppBloqueada()

    def construir_lenta(analizador_llm: Any, checkpointer: Any | None = None) -> Any:
        nonlocal construcciones
        construcciones += 1
        time.sleep(0.05)
        return app

    a = analizador(
        ClienteFalso(), agrafo=True, plazo_total_s=plazo_total_s, nivel1_timeout_s=plazo_total_s,
    )
    inicio = time.perf_counter()
    with patch("sistema.llm_grafo.construir_grafo", side_effect=construir_lenta):
        resultado = analizar(a)
        transcurrido = time.perf_counter() - inicio
        assert resultado is None
        assert transcurrido <= plazo_total_s + 0.25
        assert comenzado.is_set()
        assert construcciones == 1
        soltar.set()


def test_obtener_grafo_compila_una_sola_vez_por_instancia() -> None:
    a = analizador(ClienteFalso(), agrafo=True)
    app = SimpleNamespace(invoke=lambda estado, config: {"resultado": None})
    construcciones = 0

    def construir(analizador_llm: Any, checkpointer: Any | None = None) -> Any:
        nonlocal construcciones
        construcciones += 1
        return app

    with patch("sistema.llm_grafo.construir_grafo", side_effect=construir):
        assert _obtener_grafo(a) is app
        assert _obtener_grafo(a) is app
    assert construcciones == 1


def test_obtener_grafo_cacheado_no_reconstruye() -> None:
    a = analizador(ClienteFalso(), agrafo=True)
    app = SimpleNamespace(invoke=lambda estado, config: {"resultado": None})
    a._grafo_compilado = app
    with patch("sistema.llm_grafo.construir_grafo", side_effect=AssertionError("no reconstruir")):
        assert _obtener_grafo(a) is app
        assert precalentar_grafo(a) is app


def test_precalentar_grafo_compila_una_vez() -> None:
    a = analizador(ClienteFalso(), agrafo=True)
    app = SimpleNamespace(invoke=lambda estado, config: {"resultado": None})
    construcciones = 0

    def construir(analizador_llm: Any) -> Any:
        nonlocal construcciones
        construcciones += 1
        return app

    with patch("sistema.llm_grafo.construir_grafo", side_effect=construir):
        assert precalentar_grafo(a) is app
        assert precalentar_grafo(a) is app
        assert _obtener_grafo(a) is app
    assert construcciones == 1


def test_construir_grafo_acepta_checkpointer_y_compila_con_el() -> None:
    from langgraph.checkpoint.memory import MemorySaver

    checkpointer = MemorySaver()
    a = analizador(ClienteFalso(), agrafo=True)
    app = construir_grafo(a, checkpointer=checkpointer)
    assert app.checkpointer is checkpointer


@pytest.mark.parametrize("corriendo,llamadas_esperadas", [(False, 0), (True, 1)])
def test_timeout_cola_no_suma_fallo_si_futuro_no_empezo(
    corriendo: bool, llamadas_esperadas: int,
) -> None:
    class FutureFalso:
        def __init__(self) -> None:
            self.cancelado = False

        def result(self, timeout: float) -> dict[str, Any]:
            raise FuturesTimeoutError()

        def running(self) -> bool:
            return corriendo

        def cancel(self) -> bool:
            self.cancelado = True
            return not corriendo

    futuro = FutureFalso()
    executor = SimpleNamespace(submit=lambda *args, **kwargs: futuro)
    app = SimpleNamespace(checkpointer=None, invoke=lambda estado, config: {"resultado": None})
    a = analizador(ClienteFalso(), agrafo=True, registro=RegistroDecisionesMemoria())
    registro = RegistroDecisionesMemoria()
    with patch("sistema.llm_grafo._obtener_grafo", return_value=app):
        with patch("sistema.llm._LLM_EXECUTOR", executor):
            with patch.object(a, "_registrar_fallo") as fallo:
                resultado = analizar_grafo(
                    a,
                    evento=EVENTO,
                    evidencia=EVIDENCIA,
                    historial=[],
                    causas=CAUSAS,
                    registro=registro,
                )
    assert resultado is None
    assert fallo.call_count == llamadas_esperadas
    assert futuro.cancelado is True


def test_analizar_grafo_pasa_thread_id_cuando_hay_checkpointer() -> None:
    class AppConCheckpoint:
        checkpointer = True

        def __init__(self) -> None:
            self.config_recibida: dict[str, Any] | None = None

        def invoke(self, estado: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
            self.config_recibida = config
            return {"resultado": None}

    app = AppConCheckpoint()
    a = analizador(ClienteFalso(), agrafo=True)
    with patch("sistema.llm_grafo._obtener_grafo", return_value=app):
        analizar_grafo(
            a,
            evento=EVENTO,
            evidencia=EVIDENCIA,
            historial=[],
            causas=CAUSAS,
        )
    assert app.config_recibida is not None
    assert app.config_recibida["recursion_limit"] == 32
    assert app.config_recibida["configurable"] == {"thread_id": "E-1"}


def test_crear_checkpointer_usa_postgres_saver_con_postgres_dsn_y_setup() -> None:
    from sistema import llm_grafo

    class SaverFalso:
        def __init__(self, conn: Any) -> None:
            self.conn = conn
            self.setup_llamado = False

        def setup(self) -> None:
            self.setup_llamado = True

    saver_creado: list[SaverFalso] = []

    def crear_saver(conn: Any) -> SaverFalso:
        saver = SaverFalso(conn)
        saver_creado.append(saver)
        return saver

    pool_creado: list[dict[str, Any]] = []

    def crear_pool(**kwargs: Any) -> SimpleNamespace:
        pool_creado.append(kwargs)
        return SimpleNamespace(close=lambda: None)

    with patch.object(llm_grafo, "GRAFO_CHECKPOINT", True):
        with patch.object(llm_grafo, "POSTGRES_DSN", "postgresql://test"):
            with patch.dict(sys.modules, {"langgraph.checkpoint.postgres": SimpleNamespace(PostgresSaver=crear_saver)}):
                with patch("psycopg_pool.ConnectionPool", side_effect=crear_pool):
                    checkpointer = llm_grafo._crear_checkpointer()

    assert checkpointer is saver_creado[0]
    assert saver_creado[0].setup_llamado is True
    assert pool_creado[0]["conninfo"] == "postgresql://test"
    assert pool_creado[0]["max_size"] == 2
    assert pool_creado[0]["timeout"] == 2
    assert pool_creado[0]["kwargs"]["autocommit"] is True
    assert pool_creado[0]["kwargs"]["prepare_threshold"] == 0
    assert pool_creado[0]["open"] is True


class EstadoSuspension(TypedDict, total=False):
    pregunta: str
    respuesta: str


def test_checkpointer_guarda_y_recupera_estado_de_suspension() -> None:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt

    checkpointer = MemorySaver()

    def pausa(estado: EstadoSuspension) -> dict[str, str]:
        respuesta = interrupt(estado["pregunta"])
        return {"respuesta": respuesta}

    def construir(compartido: Any) -> Any:
        grafo = StateGraph(EstadoSuspension)
        grafo.add_node("pausa", pausa)
        grafo.add_edge(START, "pausa")
        grafo.add_edge("pausa", END)
        return grafo.compile(checkpointer=compartido)

    app = construir(checkpointer)
    config = {"configurable": {"thread_id": "suspension-test"}}
    suspension = app.invoke({"pregunta": "continuar"}, config)
    assert "__interrupt__" in suspension
    snapshot = app.get_state(config)
    assert snapshot.next == ("pausa",)
    assert checkpointer.get_tuple(config) is not None

    app_recuperado = construir(checkpointer)
    recuperado = app_recuperado.invoke(Command(resume="ok"), config)
    assert recuperado["respuesta"] == "ok"


def test_nivel1_timeout_es_min_restante_y_limite() -> None:
    a = analizador(ClienteFalso(), agrafo=True, nivel1_timeout_s=5.0)
    inicio_plazo = ControlProceso(correlation_id="E-1", limite_s=a._plazo_total_s)
    inicio_plazo.inicio = time.monotonic() - 13.0
    recibido: dict[str, Any] = {}

    def capturar(**kwargs: Any) -> None:
        recibido.update(kwargs)
        return None

    with patch.object(a, "_llamar_modelo_sync", side_effect=capturar):
        _nivel1(
            a,
            {
                "inicio_plazo": inicio_plazo,
                "mensajes": [],
                "causas": [],
                "correlation_id": "E-1",
                "huella": "",
                "registro": None,
                "control": None,
                "equipo": "",
                "modelo_llamadas": [],
            },
        )

    restante = max(0.0, a._plazo_total_s - inicio_plazo.transcurrido_s())
    esperado = min(a._nivel1_timeout_s, max(0.001, restante))
    assert recibido["timeout_s"] == pytest.approx(esperado, abs=0.01)
    assert recibido["timeout_s"] <= a._nivel1_timeout_s + 0.001
    assert recibido["timeout_s"] <= restante + 0.01


def test_chat_ollama_per_call_timeout_sin_reintentos() -> None:
    from sistema.llm_langchain import ClienteLangChain

    instancias = []

    class ChatOllamaFalso:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            instancias.append(self)

        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            return self

    modulo = SimpleNamespace(ChatOllama=ChatOllamaFalso)
    cliente = ClienteLangChain(nivel=1, base_url="http://localhost:11434")
    with patch.dict(sys.modules, {"langchain_ollama": modulo}):
        cliente._cadena("qwen3.5:2b", timeout_s=3.0)

    assert instancias[0].kwargs["client_kwargs"] == {"timeout": 3.0}
    transporte = instancias[0].kwargs["sync_client_kwargs"]["transport"]
    assert transporte._pool._retries == 0


def test_decisiones_fallo_loguea_payload_sin_claves_y_no_propaga(caplog: Any) -> None:
    registro = RepositorioDecisionesPostgres("postgresql://clave-secreta@postgres/db")
    argumentos = {
        "resultado": "ok",
        "payload": {"tokens_entrada": 3, "api_key": "clave-secreta"},
        "password": "clave-secreta",
        "clave": "clave-secreta",
        "secret": "clave-secreta",
        "nivel": 1,
    }

    with patch.object(registro, "_ejecutar", side_effect=TimeoutError("connection timeout expired")):
        with caplog.at_level(logging.ERROR):
            registro.registrar(
                correlation_id="E-1",
                paso="analisis_llm",
                argumentos=argumentos,
            )

    registros = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(registros) == 1
    registro_log = registros[0]
    assert not registro_log.exc_info
    salida = registro_log.getMessage()
    assert "paso=analisis_llm" in salida
    assert "correlation_id=E-1" in salida
    assert "resultado" in salida
    assert "tokens_entrada" in salida
    assert "nivel" in salida
    assert "api_key" not in salida
    assert "password" not in salida
    assert "clave" not in salida.lower()
    assert "secret" not in salida.lower()
    assert "clave-secreta" not in salida
