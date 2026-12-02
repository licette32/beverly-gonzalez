"""PASO 4: tests de `evaluacion/costos.py` con datos sintéticos. Sin red."""

from __future__ import annotations

import json

from evaluacion.costos import (
    PASO_ANALISIS_LLM,
    PROPORCION_ESCALADO_DEFECTO,
    costo_por_nota,
    costo_por_orden,
    json_costos,
    markdown_costos,
    proyectar_presupuesto,
    tokens_por_tarea,
)


def _llm(corr, tarea="analisis_llm", e=330, s=70, costo=0.0001, paso=PASO_ANALISIS_LLM, **extra):
    return {
        "correlation_id": corr, "paso": paso, "tarea": tarea, "modelo": "qwen2.5:1.5b",
        "tokens": e + s, "costo_usd": costo, "duracion_ms": 100,
        "argumentos": {"tokens_entrada": e, "tokens_salida": s, **extra},
    }


def test_tokens_por_tarea_agrupa():
    filas = [
        _llm("E-1", tarea="analisis_causas", e=330, s=70),
        _llm("E-1", tarea="analisis_causas", e=100, s=20),
        _llm("E-2", tarea="vision", paso="vision", e=50, s=10, costo=0.0),
    ]
    out = {t.tarea: t for t in tokens_por_tarea(filas)}
    assert out["analisis_causas"].llamadas == 2
    assert out["analisis_causas"].tokens == 330 + 70 + 100 + 20
    assert out["analisis_causas"].tokens_entrada == 430
    assert out["analisis_causas"].tokens_salida == 90
    assert out["vision"].tokens == 60


def test_costo_por_nota_solo_llm():
    filas = [
        _llm("NOTA-1", e=330, s=70, costo=0.001),
        _llm("NOTA-1", e=100, s=20, costo=0.0005),
        {"correlation_id": "NOTA-1", "paso": "causas_probables", "tokens": 0, "costo_usd": 0.0, "argumentos": {}},
        _llm("NOTA-2", e=330, s=70, costo=0.001),
    ]
    por = {c.clave: c for c in costo_por_nota(filas)}
    assert por["NOTA-1"].llamadas == 2
    assert por["NOTA-1"].tokens == 330 + 70 + 100 + 20
    assert round(por["NOTA-1"].costo_usd, 6) == 0.0015
    assert por["NOTA-2"].llamadas == 1


def test_costo_por_orden():
    filas = [
        _llm("E-1", e=330, s=70, costo=0.001, orden_id="O-1"),
        _llm("E-1", e=100, s=20, costo=0.0005, orden_id="O-1"),
        {"correlation_id": "E-1", "paso": "publicar_orden", "tarea": "T-B-ACE", "tokens": 0, "costo_usd": 0.0, "argumentos": {}, "orden_id": "O-1"},
        _llm("E-2", e=330, s=70, costo=0.001, orden_id="O-2"),
    ]
    por = {c.clave: c for c in costo_por_orden(filas)}
    assert por["O-1"].llamadas == 2
    assert round(por["O-1"].costo_usd, 6) == 0.0015
    assert por["O-2"].llamadas == 1


def test_proporcion_escalado_16_de_84():
    assert abs(PROPORCION_ESCALADO_DEFECTO - 16 / 84) < 1e-9


def test_proyectar_presupuesto_1000_notas():
    p = proyectar_presupuesto([], notas_proyectadas=1000)
    assert p.notas_proyectadas == 1000
    assert abs(p.proporcion_escalado - 16 / 84) < 1e-9
    assert abs(p.eventos_escalado - 1000 * 16 / 84) < 1e-6
    assert abs(p.llamadas_totales - 1000 * 16 / 84) < 1e-6
    assert p.tokens_entrada_por_llamada == 330 and p.tokens_salida_por_llamada == 70
    esperado_e = 1000 * 16 / 84 * 330
    esperado_s = 1000 * 16 / 84 * 70
    assert abs(p.tokens_entrada_totales - esperado_e) < 1e-6
    assert abs(p.tokens_salida_totales - esperado_s) < 1e-6
    assert abs(p.tokens_totales - (esperado_e + esperado_s)) < 1e-6
    # precios SUPUESTO por defecto
    assert p.precios_supuesto is True
    assert p.tokens_supuesto is True
    assert p.proporcion_medida is True
    assert p.precio_origen == "entrada=SUPUESTO; salida=SUPUESTO"
    # sin datos medidos
    assert p.tokens_entrada_medidos_por_llamada is None
    assert p.costo_medido_total_usd is None
    assert p.notas_medidas is None


def test_proyectar_precios_env_nvidia(monkeypatch):
    monkeypatch.setenv("NVIDIA_PRECIO_ENTRADA_POR_MTOK", "0.5")
    monkeypatch.setenv("NVIDIA_PRECIO_SALIDA_POR_MTOK", "1.5")
    p = proyectar_presupuesto([], notas_proyectadas=1000)
    assert p.precio_entrada_por_mtok == 0.5
    assert p.precio_salida_por_mtok == 1.5
    assert p.precios_supuesto is False
    esp_e = p.tokens_entrada_totales / 1_000_000 * 0.5
    esp_s = p.tokens_salida_totales / 1_000_000 * 1.5
    assert abs(p.costo_total_usd - (esp_e + esp_s)) < 1e-9
    assert p.costo_por_nota_usd == p.costo_total_usd / 1000


def test_proyectar_usa_tokens_medidos_si_hay_decisiones():
    filas = [_llm("E-1", e=330, s=70, costo=0.002), _llm("E-2", e=330, s=70, costo=0.002)]
    p = proyectar_presupuesto(filas, notas_proyectadas=1000)
    assert p.tokens_entrada_medidos_por_llamada == 330
    assert p.tokens_salida_medidos_por_llamada == 70
    assert p.costo_medido_total_usd == 0.004
    assert p.notas_medidas == 2
    # proyección sigue usando supuestos explícitos
    assert p.tokens_entrada_por_llamada == 330


def test_salida_json_y_markdown():
    p = proyectar_presupuesto([], notas_proyectadas=1000)
    tt = tokens_por_tarea([_llm("E-1", e=330, s=70)])
    js = json.loads(json_costos(p, tt))
    assert js["proyeccion"]["notas_proyectadas"] == 1000
    assert js["tokens_por_tarea"]
    md = markdown_costos(p, tt)
    assert "|" in md and "SUPUESTO" in md and "MEDIDO" in md
    assert "notas proyectadas" in md
