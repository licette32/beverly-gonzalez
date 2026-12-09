from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from evaluacion import costos, retrieval_eval, verdad
from evaluacion import evaluar as evaluacion
from evaluacion.__main__ import main as python_m_evaluacion_main

RAIZ = Path(__file__).resolve().parents[1]


def test_evaluar_reducida_unifica_verdad_retrieval_costos_latencia_y_aciertos(
    tmp_path: Path,
) -> None:
    salida = tmp_path / "evaluacion_final.json"
    assert evaluacion.main(["--reducida", "--salida", str(salida)]) == 0
    datos = json.loads(salida.read_text(encoding="utf-8"))

    assert datos["reducida"] is True
    assert set(("aciertos", "costo", "latencia")) <= set(datos)
    assert datos["aciertos"]["parte"] == {
        "equipo": 100.0,
        "variable": 100.0,
        "valor": 100.0,
        "unidad": 100.0,
    }
    assert datos["aciertos"]["retrieval"] == {"hit@5": 1.0, "recall@5": 1.0}
    assert datos["costo"]["medido"] is False
    assert datos["latencia"]["total_ms"] >= 0
    assert datos["latencia"]["verdad_ms"] >= 0
    assert datos["latencia"]["retrieval_ms"] >= 0
    assert datos["latencia"]["costos_ms"] >= 0
    assert datos["fuentes"]["datos_planta"] is False
    assert evaluacion.SALIDA_DEFECTO.name == "evaluacion_final.json"
    assert evaluacion.SALIDA_DEFECTO.parent.name == "resultados"


def test_python_m_evaluacion_main_delega(tmp_path: Path) -> None:
    salida = tmp_path / "python-m.json"
    assert python_m_evaluacion_main(["--reducida", "--salida", str(salida)]) == 0
    datos = json.loads(salida.read_text(encoding="utf-8"))
    assert datos["aciertos"]
    assert datos["costo"]
    assert datos["latencia"]


def test_reducida_llama_verdad_retrieval_y_costos(monkeypatch: Any) -> None:
    llamadas: list[str] = []

    def verdad_falsa(corrida: dict[str, Any]) -> dict[str, Any]:
        llamadas.append("verdad")
        return {
            "campos": {campo: [1, 1] for campo in evaluacion.CAMPOS_PARTE},
            "fallos": [],
            "sin_borrador": [],
            "preguntaron": {},
            "con_ambiguedad": {},
        }

    def retrieval_falsa() -> dict[str, Any]:
        llamadas.append("retrieval_eval")
        return {"hit@5": 1.0, "recall@5": 1.0, "total": {"hit@5": 1.0, "recall@5": 1.0}}

    class PresupuestoFalso:
        def json(self) -> dict[str, Any]:
            return {"costo_total_usd": None}

    def costos_falsos(filas: Any, **kwargs: Any) -> PresupuestoFalso:
        llamadas.append("costos")
        return PresupuestoFalso()

    monkeypatch.setattr(verdad, "evaluar", verdad_falsa)
    monkeypatch.setattr(retrieval_eval, "evaluar_reducida", retrieval_falsa)
    monkeypatch.setattr(costos, "proyectar_presupuesto", costos_falsos)
    resultado = evaluacion.evaluar_reducida()

    assert llamadas == ["verdad", "retrieval_eval", "costos"]
    assert resultado["aciertos"]["parte"]["equipo"] == 100.0
    assert resultado["costo"]["presupuesto"] == {"costo_total_usd": None}


def test_retrieval_reducida_es_rapida_y_sin_datos_planta() -> None:
    resultado = retrieval_eval.evaluar_reducida()
    assert resultado["suite"] == 2
    assert resultado["hit@5"] == 1.0
    assert resultado["recall@5"] == 1.0
    assert resultado["fuente"] == "reducida sintetica sin datos planta"


def test_ci_github_actions_tests_y_evaluacion_reducida_sin_docker_secretos() -> None:
    ruta = RAIZ / ".github" / "workflows" / "ci.yml"
    texto = ruta.read_text(encoding="utf-8")
    workflow = yaml.safe_load(texto)

    assert workflow["permissions"] == {"contents": read_permission()}
    jobs = workflow["jobs"]
    tests = jobs["tests"]
    evaluacion_reducida = jobs["evaluacion_reducida"]
    assert tests["runs-on"] == evaluacion_reducida["runs-on"] == "ubuntu-latest"

    def pasos(job: dict[str, Any]) -> list[dict[str, Any]]:
        return list(job["steps"])

    test_steps = pasos(tests)
    eval_steps = pasos(evaluacion_reducida)
    for job_steps in (test_steps, eval_steps):
        setup = next(step for step in job_steps if step.get("name") == "Python 3.11")
        assert setup["with"]["python-version"] == "3.11"
        assert setup["with"]["cache"] == "pip"
        install = next(step for step in job_steps if step.get("name") == "Install requirements")
        assert "agente/requirements.txt" in install["run"]
    assert any(step.get("run") == "python -m pytest tests -q" for step in test_steps)
    assert any(step.get("run") == "python -m evaluacion --reducida" for step in eval_steps)
    assert "docker" not in texto.lower()
    assert "postgres" not in texto.lower() or 'POSTGRES_DSN: ""' in texto
    assert "secrets." not in texto
    assert "LLM_API_KEY" not in texto
    assert "CLI_AUTH_TOKEN" not in texto


def read_permission() -> str:
    return "read"
