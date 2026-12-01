"""PASO 4: nivel_de_consulta puro. Un test por nivel + condiciones. Sin red."""

from __future__ import annotations

from sistema.router import Presupuesto, nivel_de_consulta

F04 = {"codigo_falla": "F04", "evidencia": ["temp_aceite_sube_gradual"], "faltantes": []}
F03 = {"codigo_falla": "F03", "evidencia": ["vibracion_acelera"], "faltantes": []}
F02 = {"codigo_falla": "F02", "evidencia": ["vibracion_sube"], "faltantes": []}


def _presupuesto(**kw):
    base = dict(
        llm_habilitado=True, restante_s=10.0, llamadas_restantes=2, tokens_restantes=1000
    )
    base.update(kw)
    return Presupuesto(**base)


def _texto_libre(t="nota libre sin cerrar por reglas"):
    return [{"orden_id": "O-1", "texto": t}]


# --------------------------------------------------------------- Nivel 0
def test_nivel_0_candidato_unico():
    assert nivel_de_consulta([F04], {}, [], True, _presupuesto()) == 0


def test_nivel_0_ambiguedad_sin_informacion_adicional():
    # ambigüedad (2 candidatas) pero sin texto libre -> nivel 0
    assert nivel_de_consulta([F04, F03], {"firmas": ["vibracion_sube"]}, [], True, _presupuesto()) == 0


def test_nivel_0_solo_vibracion():
    cands = [
        {"codigo_falla": "F02"}, {"codigo_falla": "F03"}, {"codigo_falla": "F06"},
    ]
    assert nivel_de_consulta(cands, {"firmas": ["vibracion_sube"]}, [], True, _presupuesto()) == 0


def test_nivel_0_por_defecto_sin_candidatas():
    assert nivel_de_consulta([], {}, [], True, _presupuesto()) == 0


# --------------------------------------------------------------- Nivel 1
def test_nivel_1_ambiguedad_y_texto_libre():
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto()) == 1


def test_nivel_1_requiere_llm_habilitado():
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(llm_habilitado=False)) == 0


def test_ambiguedad_sin_texto_libre_no_llama():
    assert nivel_de_consulta([F04, F03], {}, [], True, _presupuesto()) == 0


def test_nivel_1_requiere_presupuesto():
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(restante_s=0.0)) == 0
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(llamadas_restantes=0)) == 0
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(tokens_restantes=0)) == 0


# --------------------------------------------------------------- Nivel 2
def test_nivel_2_discrepancia_nivel1_escala():
    p = _presupuesto(determinista_primero="F04", nivel1_primero="F03")
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, p) == 2


def test_nivel_2_nivel1_falla_o_excede_tiempo():
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(nivel1_fallo=True)) == 2
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(nivel1_excedio_tiempo=True)) == 2


def test_nivel_2_hay_fotos():
    p = _presupuesto(hay_fotos=True)
    assert nivel_de_consulta([F04, F03], {"fotos": ["x.jpg"]}, _texto_libre(), True, p) == 2


def test_nivel_2_requiere_enlace_ok_y_presupuesto():
    p = _presupuesto(determinista_primero="F04", nivel1_primero="F03")
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), False, p) == 1 or nivel_de_consulta([F04, F03], {}, _texto_libre(), False, p) == 0
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(determinista_primero="F04", nivel1_primero="F03", llamadas_restantes=0)) != 2
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, _presupuesto(determinista_primero="F04", nivel1_primero="F03", restante_s=0.0)) != 2


def test_sin_nube_discrepancia_no_es_nivel_2():
    p = _presupuesto(determinista_primero="F04", nivel1_primero="F03", nube_disponible=False)
    assert nivel_de_consulta([F04, F03], {}, _texto_libre(), True, p) != 2
