from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
AGENTE = RAIZ / "agente"


def test_default_llm_model_qwen35_2b_sin_override_env() -> None:
    env = os.environ.copy()
    env.pop("LLM_MODELO", None)
    env["PYTHONPATH"] = str(AGENTE) + os.pathsep + env.get("PYTHONPATH", "")
    resultado = subprocess.run(
        [sys.executable, "-c", "from sistema.config import LLM_MODELO; print(LLM_MODELO)"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert resultado.stdout.strip() == "qwen3.5:2b"


def test_repo_defaults_llm_model_qwen35_2b() -> None:
    env_example = (RAIZ / ".env.example").read_text(encoding="utf-8")
    compose = (RAIZ / "docker-compose.yml").read_text(encoding="utf-8")

    assert "LLM_MODELO=qwen3.5:2b" in env_example
    assert "${LLM_MODELO:-qwen3.5:2b}" in compose
    assert "${LLM_MODELO:-qwen2.5:1.5b}" not in compose
    assert "LLM_MODELO=ministral-3:3b" not in env_example
