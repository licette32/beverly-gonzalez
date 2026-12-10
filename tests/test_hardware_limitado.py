from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import yaml


RAIZ = Path(__file__).resolve().parents[1]
COMPOSE = RAIZ / "docker-compose.yml"
COMPOSE_LLM = RAIZ / "docker-compose.llm.yml"
ENV_EXAMPLE = RAIZ / ".env.example"
CONFIG = RAIZ / "agente" / "sistema" / "config.py"


def _compose(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _compose_default(valor: str, nombre: str) -> str | None:
    match = re.search(rf"\$\{{{re.escape(nombre)}:-(?P<default>[^}}]+)\}}", valor)
    if match:
        return match.group("default")
    return None


def _env_example() -> dict[str, str]:
    valores: dict[str, str] = {}
    for linea in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if not linea.strip() or linea.lstrip().startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        valores[clave.strip()] = valor
    return valores


def test_ollama_entorno_y_recursos_hardware_limitado() -> None:
    ollama = _compose(COMPOSE_LLM)["services"]["ollama"]
    env = ollama["environment"]
    limites = ollama["deploy"]["resources"]["limits"]

    assert _compose_default(env["OLLAMA_NUM_PARALLEL"], "OLLAMA_NUM_PARALLEL") == "1"
    assert _compose_default(env["OLLAMA_MAX_LOADED_MODELS"], "OLLAMA_MAX_LOADED_MODELS") == "1"
    assert _compose_default(env["OLLAMA_KEEP_ALIVE"], "OLLAMA_KEEP_ALIVE") == "-1"
    assert _compose_default(limites["cpus"], "OLLAMA_CPUS") == "2"
    assert _compose_default(limites["memory"], "OLLAMA_MEMORY") == "4g"


def test_llm_max_workers_uno_en_config_compose_y_env_example() -> None:
    assert _env_example()["LLM_MAX_WORKERS"] == "1"
    assert re.search(r'os\.getenv\("LLM_MAX_WORKERS",\s*"1"\)', CONFIG.read_text(encoding="utf-8"))
    agente = _compose(COMPOSE)["services"]["agente"]
    assert _compose_default(agente["environment"]["LLM_MAX_WORKERS"], "LLM_MAX_WORKERS") == "1"


def test_qwen2_5_1_5b_default_y_qwen3_5_2b_alternativa_documentada() -> None:
    readme = (RAIZ / "README.md").read_text(encoding="utf-8")
    configuracion = (RAIZ / "docs" / "CONFIGURACION.md").read_text(encoding="utf-8")
    documentacion = readme + "\n" + configuracion
    assert "Hardware limitado (8 GB RAM)" in documentacion
    assert _env_example()["LLM_MODELO"] == "qwen2.5:1.5b"
    assert "qwen2.5:1.5b" in documentacion
    assert "Medido en esta PC" in documentacion
    assert "3 s caliente / 17 s frío" in documentacion
    assert "986 MB" in documentacion
    assert "LLM_MODELO=qwen3.5:2b" in documentacion
    assert "más RAM/CPU" in documentacion
    assert "0,72 tok/s" in documentacion
    assert "8 GB" in documentacion
    assert "docker compose exec ollama ollama pull" in documentacion
    assert "nivel 0 determinista" in documentacion


def test_agente_postgres_dentro_presupuesto_contrato_sin_oversubscription() -> None:
    servicios = _compose(COMPOSE)["services"]
    agente = servicios["agente"]["deploy"]["resources"]["limits"]
    postgres = servicios["postgres"]["deploy"]["resources"]["limits"]
    ollama_compose = _compose(COMPOSE_LLM)["services"]["ollama"]["deploy"]["resources"]["limits"]

    def memoria_gib(valor: str) -> float:
        match = re.fullmatch(r"(?P<numero>[\d.]+)(?P<unidad>[mg])", str(valor))
        assert match, valor
        numero = float(match.group("numero"))
        return numero / 1024 if match.group("unidad") == "m" else numero

    cpus_agente = float(agente["cpus"])
    cpus_postgres = float(postgres["cpus"])
    memoria_agente = memoria_gib(agente["memory"])
    memoria_postgres = memoria_gib(postgres["memory"])
    cpus_ollama = float(_compose_default(ollama_compose["cpus"], "OLLAMA_CPUS") or 0)
    memoria_ollama = memoria_gib(_compose_default(ollama_compose["memory"], "OLLAMA_MEMORY") or "")

    assert cpus_agente + cpus_postgres <= 4
    assert memoria_agente + memoria_postgres <= 8
    assert cpus_agente <= 4 and memoria_agente <= 8
    assert cpus_postgres <= 4 and memoria_postgres <= 8
    assert cpus_agente + cpus_postgres + cpus_ollama == 4.0
    assert memoria_agente + memoria_postgres + memoria_ollama == 5.5
    assert memoria_agente + memoria_postgres + memoria_ollama <= 8
    assert cpus_agente + cpus_postgres + cpus_ollama <= 4


def test_chat_ollama_num_ctx_num_predict_num_thread_reasoning_false() -> None:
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
        cliente._cadena("qwen2.5:1.5b", timeout_s=3.0)

    assert instancias[0].kwargs["num_ctx"] == 2048
    assert instancias[0].kwargs["num_predict"] == 1024
    assert instancias[0].kwargs["num_thread"] == 2
    assert instancias[0].kwargs["reasoning"] is False
    assert instancias[0].kwargs["temperature"] == 0
    assert instancias[0].kwargs["seed"] == 42
    assert instancias[0].kwargs["keep_alive"] == -1
