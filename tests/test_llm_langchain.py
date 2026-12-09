from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from sistema.causas import EvidenciaEquipo
from sistema.flujo import procesar
from sistema.historial_causas import AntecedenteOrden
from sistema.llm import (
    AnalizadorLLM,
    CausaJustificada,
    ClienteOllama,
    RespuestaAnalisis,
    _analisis_de_crudo,
)
from sistema.llm_langchain import ClienteLangChain
from test_decisiones import DESDE, HASTA, CatalogoFalso, causa_orden, evento_sensor

VALIDA = RespuestaAnalisis(
    prioridad=["F04"],
    justificaciones=[
        CausaJustificada(codigo_falla="F04", justificacion="evidencia compatible")
    ],
)


class RunnableFalso:
    def __init__(self, resultado: Any = VALIDA, *, fallar: bool = False) -> None:
        self.resultado = resultado
        self.fallar = fallar
        self.llamadas: list[list[tuple[str, str]]] = []

    def invoke(self, mensajes: list[tuple[str, str]]) -> Any:
        self.llamadas.append(mensajes)
        if self.fallar:
            raise RuntimeError("LangChain no disponible")
        return self.resultado


MENSAJES = [
    {"role": "system", "content": "sistema"},
    {"role": "user", "content": "datos"},
]

ANTECEDENTE = AntecedenteOrden(
    orden_id="O-ANT-1",
    fecha=DESDE,
    equipo="B-101",
    tareas=(),
    estado="cerrada",
    ejecutor="propio",
    texto="vibración extra en B-101 sin cerrar por reglas",
)


def test_cliente_langchain_devuelve_respuesta_analisis_valida() -> None:
    runnable = RunnableFalso(VALIDA)
    cliente = ClienteLangChain(runnable=runnable, nivel=1)

    resultado = cliente.invocar_estructurado("qwen3.5:2b", MENSAJES)

    assert isinstance(resultado, RespuestaAnalisis)
    assert resultado == VALIDA
    assert runnable.llamadas == [[("system", "sistema"), ("user", "datos")]]

    crudo = cliente.chatear("qwen3.5:2b", {}, MENSAJES.copy())
    analisis = _analisis_de_crudo(
        crudo,
        "qwen3.5:2b",
        [{"codigo_falla": "F04"}],
        1,
        0,
        0.0,
        0.0,
    )
    assert analisis is not None
    assert analisis.prioridad == ("F04",)


def test_fallo_langchain_cae_a_nivel_0() -> None:
    base = causa_orden()
    causas = [
        base,
        base.__class__(**{**base.__dict__, "codigo_falla": "F05"}),
    ]
    evidencia = EvidenciaEquipo("B-101", DESDE, HASTA, ())
    analizador = AnalizadorLLM(
        habilitado=True,
        base_url="http://localhost:11434",
        cliente=ClienteLangChain(runnable=RunnableFalso(fallar=True)),
        nube_base_url="",
        modelo="qwen3.5:2b",
    )

    def _correr(analizador_llm: AnalizadorLLM | None):
        with patch("sistema.flujo.causas_probables", return_value=causas):
            return procesar(
                evento_sensor(equipo="B-101", evento_id="E-1"),
                evidencia,
                [ANTECEDENTE],
                CatalogoFalso(),
                {"B-101": "marcha"},
                analizador=analizador_llm,
            )

    con_langchain = _correr(analizador)
    sin_llm = _correr(None)

    assert con_langchain == sin_llm


def test_flag_false_conserva_cliente_ollama() -> None:
    with patch("sistema.llm.LANGCHAIN_HABILITADO", False):
        analizador = AnalizadorLLM(
            base_url="http://localhost:11434",
            nube_base_url="http://nube.invalid",
        )

    assert isinstance(analizador._cliente, ClienteOllama)
    assert isinstance(analizador._cliente_nube, ClienteOllama)


def test_flag_true_selecciona_cliente_langchain() -> None:
    with patch("sistema.llm.LANGCHAIN_HABILITADO", True):
        analizador = AnalizadorLLM(
            habilitado=True,
            base_url="http://localhost:11434",
            nube_base_url="http://nube.invalid",
        )

    assert isinstance(analizador._cliente, ClienteLangChain)
    assert isinstance(analizador._cliente_nube, ClienteLangChain)


def test_chat_ollama_structured_output_json_schema() -> None:
    instancias = []

    class ChatOllamaFalso:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            instancias.append(self)

        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            self.schema = schema
            self.kwargs_salida = kwargs
            return self

    modulo = SimpleNamespace(ChatOllama=ChatOllamaFalso)
    cliente = ClienteLangChain(nivel=1, base_url="http://localhost:11434")

    with patch.dict(sys.modules, {"langchain_ollama": modulo}):
        cliente._cadena("qwen3.5:2b")

    assert len(instancias) == 1
    assert instancias[0].kwargs == {
        "model": "qwen3.5:2b",
        "base_url": "http://localhost:11434",
        "temperature": 0,
        "seed": 42,
        "num_ctx": 2048,
        "num_predict": 1024,
        "num_thread": 2,
        "keep_alive": -1,
        "reasoning": False,
        "client_kwargs": {"timeout": 5.0},
    }
    assert instancias[0].schema is RespuestaAnalisis
    assert instancias[0].kwargs_salida == {"method": "json_schema", "include_raw": True}


def test_chat_nvidia_structured_output() -> None:
    instancias = []

    class ChatNVIDIAFalso:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            instancias.append(self)

        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            self.schema = schema
            self.kwargs_salida = kwargs
            return self

    modulo = SimpleNamespace(ChatNVIDIA=ChatNVIDIAFalso)
    cliente = ClienteLangChain(
        nivel=2,
        base_url="http://nube.invalid",
        api_key="test",
    )

    with patch.dict(sys.modules, {"langchain_nvidia_ai_endpoints": modulo}):
        cliente._cadena("nvidia/nemotron-3.5-lightning-30b-a3b")

    assert len(instancias) == 1
    assert instancias[0].kwargs == {
        "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "api_key": "test",
        "base_url": "http://nube.invalid",
        "temperature": 0,
        "seed": 42,
        "max_completion_tokens": 1024,
    }
    assert instancias[0].schema is RespuestaAnalisis
    assert instancias[0].kwargs_salida == {"include_raw": True}
