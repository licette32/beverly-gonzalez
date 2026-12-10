from __future__ import annotations

import io
import json
import logging
from typing import Any

from sistema import main


class RespuestaFalsa(io.StringIO):
    def __enter__(self) -> RespuestaFalsa:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _configurar(monkeypatch: Any, modelo: str = "qwen2.5:1.5b") -> None:
    monkeypatch.setattr(main, "LLM_HABILITADO", True)
    monkeypatch.setattr(main, "LLM_MODELO", modelo)
    monkeypatch.setattr(main, "LLM_BASE_URL", "http://ollama:11434")


def test_aviso_modelo_llm_no_figura_en_api_tags(monkeypatch: Any, caplog: Any) -> None:
    _configurar(monkeypatch)
    llamadas: list[tuple[Any, int]] = []

    def responder(peticion: Any, timeout: int) -> RespuestaFalsa:
        llamadas.append((peticion, timeout))
        return RespuestaFalsa(json.dumps({"models": [{"name": "qwen3.5:2b"}]}))

    monkeypatch.setattr(main.urllib.request, "urlopen", responder)
    with caplog.at_level(logging.WARNING):
        assert main._avisar_modelo_llm_disponible() is False

    peticion, timeout = llamadas[0]
    assert peticion.full_url == "http://ollama:11434/api/tags"
    assert peticion.get_method() == "GET"
    assert timeout == 2
    mensaje = caplog.records[0].getMessage()
    assert "LLM_MODELO=qwen2.5:1.5b no figura en GET" in mensaje
    assert "http://ollama:11434/api/tags" in mensaje
    assert "docker compose exec ollama ollama list" in mensaje
    assert "El modelo efectivo es el de" in mensaje
    assert "LLM_MODELO debe coincidir con un modelo ya presente" in mensaje


def test_aviso_modelo_llm_ok_si_esta_presente(monkeypatch: Any, caplog: Any) -> None:
    _configurar(monkeypatch)

    def responder(peticion: Any, timeout: int) -> RespuestaFalsa:
        return RespuestaFalsa(json.dumps({"models": [{"model": "qwen2.5:1.5b"}]}))

    monkeypatch.setattr(main.urllib.request, "urlopen", responder)
    with caplog.at_level(logging.WARNING):
        assert main._avisar_modelo_llm_disponible() is True
    assert caplog.records == []


def test_aviso_modelo_llm_get_falla_no_rompe_arranque(monkeypatch: Any, caplog: Any) -> None:
    _configurar(monkeypatch)

    def responder(peticion: Any, timeout: int) -> RespuestaFalsa:
        raise TimeoutError("timed out")

    monkeypatch.setattr(main.urllib.request, "urlopen", responder)
    with caplog.at_level(logging.WARNING):
        assert main._avisar_modelo_llm_disponible() is False
    mensaje = caplog.records[0].getMessage()
    assert "no se pudo verificar LLM_MODELO=qwen2.5:1.5b" in mensaje
    assert "GET http://ollama:11434/api/tags" in mensaje
    assert "TimeoutError" in mensaje


def test_aviso_modelo_llm_apagado_no_llama(monkeypatch: Any) -> None:
    _configurar(monkeypatch)
    monkeypatch.setattr(main, "LLM_HABILITADO", False)

    def responder(peticion: Any, timeout: int) -> RespuestaFalsa:
        raise AssertionError("no debe llamar")

    monkeypatch.setattr(main.urllib.request, "urlopen", responder)
    assert main._avisar_modelo_llm_disponible() is True
    main._lanzar_aviso_modelo_llm()


def test_lanzar_aviso_modelo_llm_usa_hilo_daemon(monkeypatch: Any) -> None:
    _configurar(monkeypatch)
    creados: list[Any] = []

    class ThreadFalso:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.iniciado = False
            creados.append(self)

        def start(self) -> None:
            self.iniciado = True

    monkeypatch.setattr(main.threading, "Thread", ThreadFalso)
    main._lanzar_aviso_modelo_llm()
    assert creados[0].kwargs["target"] is main._avisar_modelo_llm_disponible
    assert creados[0].kwargs["daemon"] is True
    assert creados[0].iniciado is True
