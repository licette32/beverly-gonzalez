import sys
import os

# Add the agente directory to the path so `sistema.*` imports work
agente_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "agente")
if agente_path not in sys.path:
    sys.path.insert(0, agente_path)

import pytest


@pytest.fixture(autouse=True)
def _reset_llm_en_curso():
    import sistema.llm as llm

    with llm._LLM_EN_CURSO_LOCK:
        llm._LLM_EN_CURSO = 0
    yield
    with llm._LLM_EN_CURSO_LOCK:
        llm._LLM_EN_CURSO = 0