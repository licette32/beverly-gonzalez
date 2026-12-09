from __future__ import annotations

import io
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from sistema import config
from sistema.llm import (
    PASO_ANALISIS_LLM,
    AnalizadorLLM,
    ClienteOllama,
    _recortar_mensajes,
)
from sistema.llm_langchain import ClienteLangChain
from sistema.modelos import (
    MODELO_LOCAL_DEFECTO,
    MODELO_NUBE_DEFECTO,
    MODELOS,
    MODELOS_VERSION,
    OPCIONES_LOCAL_DEFECTO,
    OPCIONES_NUBE_DEFECTO,
)
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from test_llm_grafo import CAUSAS, EVIDENCIA, EVENTO, ClienteFalso
from test_llm_niveles import ANTECEDENTE


class _Respuesta(io.BytesIO):
    def __enter__(self) -> "_Respuesta":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


def _capturar_payload(monkeypatch: Any, cliente: ClienteOllama) -> dict[str, Any]:
    capturado: dict[str, Any] = {}

    def urlopen(peticion: Any, timeout: float | None = None) -> _Respuesta:
        capturado["body"] = json.loads(peticion.data.decode("utf-8"))
        capturado["timeout"] = timeout
        return _Respuesta(
            json.dumps({"message": {"content": "{}"}}).encode("utf-8")
        )

    monkeypatch.setattr("sistema.llm.urllib.request.urlopen", urlopen)
    cliente.chatear(
        "modelo-prueba",
        {"type": "object"},
        [{"role": "user", "content": "hola"}],
        timeout_s=2.5,
    )
    return capturado


def test_modelos_versionado_con_razon_por_cada_option() -> None:
    assert MODELOS_VERSION >= 1
    for clave in ("local", "nube"):
        modelo = MODELOS[clave]
        assert modelo["nombre"]
        assert modelo["tag"]
        assert modelo["nivel"] in (1, 2)
        assert set(modelo["options"]) == set(modelo["razones"])
    assert MODELO_LOCAL_DEFECTO == "qwen2.5:1.5b"
    assert MODELO_NUBE_DEFECTO == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert OPCIONES_LOCAL_DEFECTO == {
        "temperature": 0,
        "seed": 42,
        "num_ctx": 2048,
        "num_predict": 1024,
        "num_thread": 2,
        "keep_alive": -1,
    }
    assert OPCIONES_NUBE_DEFECTO == {
        "temperature": 0,
        "seed": 42,
        "max_tokens": 1024,
    }


def test_config_deriva_options_del_archivo_versionado() -> None:
    assert config.LLM_MODELO == MODELO_LOCAL_DEFECTO
    assert config.LLM_NUBE_MODELO == MODELO_NUBE_DEFECTO
    assert config.LLM_OPTIONS_LOCAL == {
        **OPCIONES_LOCAL_DEFECTO,
        "num_predict": config.LLM_MAX_TOKENS_POR_LLAMADA,
    }
    assert config.LLM_OPTIONS_NUBE == {
        **OPCIONES_NUBE_DEFECTO,
        "max_tokens": config.LLM_MAX_TOKENS_POR_LLAMADA,
    }


def test_cliente_ollama_envia_options_y_keep_alive(monkeypatch: Any) -> None:
    cliente = ClienteOllama(
        "http://localhost:11434", "", 5.0, options=OPCIONES_LOCAL_DEFECTO
    )
    capturado = _capturar_payload(monkeypatch, cliente)
    assert capturado["body"]["options"] == {
        "temperature": 0,
        "seed": 42,
        "num_ctx": 2048,
        "num_predict": 1024,
        "num_thread": 2,
    }
    assert capturado["body"]["keep_alive"] == -1
    assert capturado["body"]["format"] == {"type": "object"}
    assert capturado["timeout"] == 2.5


def test_cliente_ollama_nube_traduce_max_tokens(monkeypatch: Any) -> None:
    cliente = ClienteOllama(
        "http://nube.invalid", "clave", 5.0, options=OPCIONES_NUBE_DEFECTO
    )
    capturado = _capturar_payload(monkeypatch, cliente)
    assert capturado["body"]["options"] == {
        "temperature": 0,
        "seed": 42,
        "num_predict": 1024,
    }
    assert "keep_alive" not in capturado["body"]


def test_cliente_langchain_ollama_envia_options() -> None:
    instancias: list[Any] = []

    class ChatOllamaFalso:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            instancias.append(self)

        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            return self

    modulo = SimpleNamespace(ChatOllama=ChatOllamaFalso)
    cliente = ClienteLangChain(
        nivel=1,
        base_url="http://localhost:11434",
        options=OPCIONES_LOCAL_DEFECTO,
    )
    with patch.dict(sys.modules, {"langchain_ollama": modulo}):
        cliente._cadena("qwen2.5:1.5b", timeout_s=4.0)

    kwargs = instancias[0].kwargs
    assert kwargs["temperature"] == 0
    assert kwargs["seed"] == 42
    assert kwargs["num_ctx"] == 2048
    assert kwargs["num_predict"] == 1024
    assert kwargs["num_thread"] == 2
    assert kwargs["keep_alive"] == -1
    assert kwargs["reasoning"] is False
    assert kwargs["client_kwargs"] == {"timeout": 4.0}


def test_cliente_langchain_nvidia_envia_options() -> None:
    instancias: list[Any] = []

    class ChatNVIDIAFalso:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            instancias.append(self)

        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            return self

    modulo = SimpleNamespace(ChatNVIDIA=ChatNVIDIAFalso)
    cliente = ClienteLangChain(
        nivel=2,
        base_url="https://nube.example",
        api_key="test",
        options=OPCIONES_NUBE_DEFECTO,
    )
    with patch.dict(sys.modules, {"langchain_nvidia_ai_endpoints": modulo}):
        cliente._cadena("nvidia/nemotron-3.5-lightning-30b-a3b")

    kwargs = instancias[0].kwargs
    assert kwargs["temperature"] == 0
    assert kwargs["seed"] == 42
    assert kwargs["max_completion_tokens"] == 1024


def _analizador_sin_grafo(cliente: Any, registro: RegistroDecisionesMemoria) -> AnalizadorLLM:
    return AnalizadorLLM(
        habilitado=True,
        agrafo=False,
        base_url="http://localhost:11434",
        cliente=cliente,
        nube_base_url="",
        modelo="modelo-local",
        registro=registro,
        max_tokens_por_llamada=1024,
    )


def _analizar(a: AnalizadorLLM, registro: RegistroDecisionesMemoria) -> Any:
    return a.analizar(
        evento=EVENTO,
        evidencia=EVIDENCIA,
        historial=[ANTECEDENTE],
        causas=CAUSAS,
        registro=registro,
    )


def test_decision_registra_modelo_y_options() -> None:
    registro = RegistroDecisionesMemoria()
    a = _analizador_sin_grafo(ClienteFalso(), registro)
    assert _analizar(a, registro) is not None

    filas = [
        f
        for f in registro.listar("E-1")
        if f.paso == PASO_ANALISIS_LLM and f.argumentos.get("resultado") == "ok"
    ]
    assert len(filas) == 1
    assert filas[0].modelo == "modelo-local"
    assert filas[0].argumentos["options"] == config.LLM_OPTIONS_LOCAL


def test_decision_cache_registra_options() -> None:
    registro = RegistroDecisionesMemoria()
    a = _analizador_sin_grafo(ClienteFalso(), registro)
    assert _analizar(a, registro) is not None
    assert _analizar(a, registro) is not None

    cache = [
        f
        for f in registro.listar("E-1")
        if f.paso == PASO_ANALISIS_LLM and f.argumentos.get("resultado") == "cache"
    ]
    assert len(cache) == 1
    assert cache[0].argumentos["options"] == config.LLM_OPTIONS_LOCAL


class _ClienteConTimeout:
    soporta_timeout_por_llamada = True

    def __init__(self) -> None:
        self.timeouts: list[float | None] = []

    def chatear(
        self,
        modelo: str,
        esquema: dict[str, Any],
        mensajes: list[dict[str, Any]],
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        self.timeouts.append(timeout_s)
        return {
            "model": modelo,
            "message": {
                "content": json.dumps(
                    {"prioridad": ["F04", "F05"], "justificaciones": []}
                )
            },
            "prompt_eval_count": 10,
            "eval_count": 5,
        }


def test_camino_async_propaga_timeout_por_llamada() -> None:
    registro = RegistroDecisionesMemoria()
    cliente = _ClienteConTimeout()
    a = AnalizadorLLM(
        habilitado=True,
        agrafo=False,
        base_url="http://localhost:11434",
        cliente=cliente,
        nube_base_url="",
        modelo="modelo-local",
        registro=registro,
        nivel1_timeout_s=1.5,
        plazo_total_s=15,
    )
    assert _analizar(a, registro) is not None
    assert cliente.timeouts
    assert 0 < cliente.timeouts[0] <= 1.5


def test_recorte_presupuesta_la_salida_y_no_se_pisa() -> None:
    assert (
        config.LLM_OPTIONS_LOCAL["num_ctx"]
        - config.LLM_OPTIONS_LOCAL["num_predict"]
        == 1024
    )
    a = AnalizadorLLM(
        habilitado=False,
        agrafo=False,
        base_url="http://localhost:11434",
        modelo="modelo-local",
        nube_base_url="",
    )
    assert a._max_tokens_prompt() == 1024

    sistema = "s" * 577
    usuario = "u" * 10000
    salida = _recortar_mensajes(
        [
            {"role": "system", "content": sistema},
            {"role": "user", "content": usuario},
        ],
        a._max_tokens_prompt(),
    )
    total = sum(len(m["content"]) for m in salida)
    assert total == 1024 * 3
    assert len(salida[0]["content"]) == 577
    assert len(salida[1]["content"]) == 1024 * 3 - 577

    tipico = [
        {"role": "system", "content": "s" * 577},
        {"role": "user", "content": "u" * 400},
    ]
    assert _recortar_mensajes(tipico, a._max_tokens_prompt()) == tipico
