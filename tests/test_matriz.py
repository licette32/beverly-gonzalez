"""PASO 4: tests de `evaluacion/matriz.py`. Sin inventar números."""

from __future__ import annotations

import json

from evaluacion.matriz import (
    NIVEL1_LATENCIA_CALIENTE_S,
    NIVEL1_LATENCIA_FRIO_S,
    NIVEL1_MODELO,
    NIVEL2_ESTADO,
    TAREAS,
    json_matriz,
    markdown_matriz,
    matriz_tareas,
)

TAREAS_REQ = {
    "transcripción", "extracción del parte", "respuestas del operador",
    "alerta de seguridad", "análisis de causas", "visión", "cierre",
}


def test_tareas_completas():
    tareas = {f.tarea for f in matriz_tareas()}
    assert TAREAS_REQ <= tareas
    assert set(TAREAS) <= TAREAS_REQ


def test_tareas_sin_llm_acierto_latencia_costo_cero():
    por_tarea = {f.tarea: f for f in matriz_tareas()}
    alerta = por_tarea["alerta de seguridad"]
    assert alerta.nivel == 0
    assert alerta.acierto == 0 and alerta.latencia_s == 0 and alerta.costo_usd == 0
    # extracción / respuestas / cierre sin LLM
    for t in ("extracción del parte", "respuestas del operador", "cierre"):
        f = por_tarea[t]
        assert f.nivel == 0 and f.acierto == 0 and f.latencia_s == 0 and f.costo_usd == 0


def test_nivel_1_local_medido():
    n1 = [f for f in matriz_tareas() if f.nivel == 1 and f.modelo == NIVEL1_MODELO]
    assert n1
    f = n1[0]
    assert f.modelo == "qwen2.5:1.5b"
    assert f.latencia_s == NIVEL1_LATENCIA_CALIENTE_S == 3.0
    assert NIVEL1_LATENCIA_FRIO_S == 17.0
    assert f.estado == "MEDIDO"
    # acierto no medido sin dataset
    assert f.acierto is None


def test_nivel_2_nvidia_medido():
    n2 = [f for f in matriz_tareas() if f.nivel == 2]
    assert n2
    f = n2[0]
    assert f.modelo == "nemotron-3.5-lightning-30b-a3b"
    assert f.estado == NIVEL2_ESTADO == "MEDIDO"
    assert f.latencia_s == 8.29
    assert f.acierto is None and f.costo_usd is None  # acierto/costo no medidos
    assert "34" in f.notas and "50" in f.notas


def test_no_dataset_marca_no_medido():
    vision = {f.tarea: f for f in matriz_tareas()}["visión"]
    assert vision.estado == "no medido"
    assert vision.acierto is None and vision.latencia_s is None and vision.costo_usd is None
    assert vision.motivo


def test_json_y_markdown():
    js = json.loads(json_matriz())
    assert isinstance(js, list) and js
    md = markdown_matriz()
    assert md.startswith("| tarea | nivel | modelo")
    assert "no medido" in md
    assert NIVEL2_ESTADO in md
