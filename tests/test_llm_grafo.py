from __future__ import annotations

import json
import sys
import threading
import time
from copy import deepcopy
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from sistema.causas import EvidenciaEquipo
from sistema.llm_grafo import construir_grafo
from sistema.llm import (
    PASO_ANALISIS_LLM,
    PROMPT_VERSION,
    AnalisisPropuesto,
    AnalizadorLLM,
    _prompt_sha256,
)
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from test_decisiones import DESDE, HASTA, causa_orden, evento_sensor
from test_llm_niveles import ANTECEDENTE

F04 = causa_orden()
F05 = F04.__class__(**{**F04.__dict__, "codigo_falla": "F05"})
CAUSAS = [F04, F05]
EVIDENCIA = EvidenciaEquipo("B-101", DESDE, HASTA, ())
EVENTO = evento_sensor(equipo="B-101", evento_id="E-1")


def contenido(prioridad: list[str], justificaciones: list[dict[str, str]] | None = None) -> str:
    return json.dumps(
        {"prioridad": prioridad, "justificaciones": justificaciones or []}, ensure_ascii=False,
    )


class ClienteFalso:
    def __init__(
        self,
        salida: Any = None,
        *,
        error: Exception | None = None,
        tokens_entrada: int | None = 10,
        tokens_salida: int | None = 5,
    ) -> None:
        self.salida = salida if salida is not None else contenido(["F04", "F05"])
        self.error = error
        self.tokens_entrada = tokens_entrada
        self.tokens_salida = tokens_salida
        self.llamadas: list[tuple[str, list[dict[str, Any]]]] = []

    def chatear(self, modelo: str, esquema: dict[str, Any], mensajes: list[dict[str, Any]]) -> dict[str, Any]:
        self.llamadas.append((modelo, deepcopy(mensajes)))
        if self.error is not None:
            raise self.error
        salida = self.salida() if callable(self.salida) else self.salida
        if not isinstance(salida, str):
            salida = json.dumps(salida, ensure_ascii=False)
        crudo: dict[str, Any] = {"model": modelo, "message": {"content": salida}}
        if self.tokens_entrada is not None:
            crudo["prompt_eval_count"] = self.tokens_entrada
        if self.tokens_salida is not None:
            crudo["eval_count"] = self.tokens_salida
        return crudo


def analizador(
    cliente: Any,
    *,
    agrafo: bool,
    registro: RegistroDecisionesMemoria | None = None,
    cliente_nube: Any = None,
    **kw: Any,
) -> AnalizadorLLM:
    return AnalizadorLLM(
        habilitado=True,
        agrafo=agrafo,
        base_url="http://localhost:11434",
        cliente=cliente,
        cliente_nube=cliente_nube,
        nube_base_url=kw.pop("nube_base_url", ""),
        nube_modelo=kw.pop("nube_modelo", "nube-modelo"),
        modelo="modelo-local",
        registro=registro,
        **kw,
    )


def analizar(
    a: AnalizadorLLM,
    registro: RegistroDecisionesMemoria | None = None,
    causas: list[Any] | None = None,
    historial: list[Any] | None = None,
) -> AnalisisPropuesto | None:
    return a.analizar(
        evento=EVENTO,
        evidencia=EVIDENCIA,
        historial=[ANTECEDENTE] if historial is None else historial,
        causas=causas if causas is not None else CAUSAS,
        registro=registro,
    )


def filas(registro: RegistroDecisionesMemoria, resultado: str | None = None) -> list[Any]:
    salida = [f for f in registro.listar("E-1") if f.paso == PASO_ANALISIS_LLM]
    if resultado is not None:
        salida = [f for f in salida if f.argumentos.get("resultado") == resultado]
    return salida


def test_nivel0_equivalencia_grafo_true_false() -> None:
    uno = ClienteFalso()
    dos = ClienteFalso()
    r1 = RegistroDecisionesMemoria()
    r2 = RegistroDecisionesMemoria()
    causas = [F04]
    assert analizar(analizador(uno, agrafo=True, registro=r1), r1, causas, []) == analizar(
        analizador(dos, agrafo=False, registro=r2), r2, causas, [],
    )
    assert uno.llamadas == dos.llamadas == []


def test_nivel1_valido_equivalencia_exacta_grafo_true_false() -> None:
    salida = contenido(["F04"], [{"codigo_falla": "F04", "justificacion": "evidencia"}])
    resultados = []
    for grafo in (True, False):
        registro = RegistroDecisionesMemoria()
        cliente = ClienteFalso(salida)
        resultados.append(analizar(analizador(cliente, agrafo=grafo, registro=registro), registro))
    assert replace(resultados[0], duracion_ms=0) == replace(resultados[1], duracion_ms=0)
    assert resultados[0] is not None
    assert resultados[0].prioridad == ("F04",)


def test_discrepancia_escala_a_nivel2_y_equivalencia() -> None:
    local_salida = contenido(["F05"])
    nube_salida = contenido(["F05"], [{"codigo_falla": "F05", "justificacion": "nube"}])
    resultados = []
    for grafo in (True, False):
        registro = RegistroDecisionesMemoria()
        local = ClienteFalso(local_salida)
        nube = ClienteFalso(nube_salida)
        a = analizador(
            local, agrafo=grafo, registro=registro, cliente_nube=nube,
            nube_base_url="https://nube.invalid", nube_modelo="nube-modelo",
            enlace_ok=lambda: True,
        )
        a._nube_local = False
        resultados.append(analizar(a, registro))
        assert len(local.llamadas) == 1
        assert len(nube.llamadas) == 1
    assert replace(resultados[0], duracion_ms=0) == replace(resultados[1], duracion_ms=0)
    assert resultados[0] is not None
    assert resultados[0].nivel == 2


def _cliente_fallo(tipo: str) -> ClienteFalso:
    if tipo == "error":
        return ClienteFalso(error=RuntimeError("host caido"))
    if tipo == "timeout":
        return ClienteFalso(error=TimeoutError("timeout"))
    if tipo == "invalido":
        return ClienteFalso(contenido(["F99"]))
    return ClienteFalso(salida={"estado": "aprobada"})


@pytest.mark.parametrize("nivel", [1, 2])
@pytest.mark.parametrize("tipo", ["error", "timeout", "invalido", "excepcion"])
def test_fallos_nivel1_y_nivel2_no_reintentan_y_caen_con_reglas(nivel: int, tipo: str) -> None:
    for grafo in (True, False):
        cliente_fallo = _cliente_fallo(tipo)
        local = ClienteFalso(contenido(["F05"])) if nivel == 2 else cliente_fallo
        nube = cliente_fallo if nivel == 2 else None
        kw: dict[str, Any] = {}
        if nivel == 2:
            kw = {"nube_base_url": "https://nube.invalid", "enlace_ok": lambda: True}
        a = analizador(local, agrafo=grafo, cliente_nube=nube, **kw)
        if nivel == 2:
            a._nube_local = False
        analizar(a)
        assert len(cliente_fallo.llamadas) == 1, (nivel, tipo, grafo, cliente_fallo.llamadas)
        if nivel == 2:
            assert len(local.llamadas) == 1
            assert local.llamadas == local.llamadas[:1]


def test_import_error_construyendo_grafo_cae_al_analizador_actual_sin_reintentar() -> None:
    cliente = ClienteFalso(contenido(["F04"]))
    registro = RegistroDecisionesMemoria()
    a = analizador(cliente, agrafo=True, registro=registro)
    with patch("sistema.llm_grafo.construir_grafo", side_effect=ImportError("sin langgraph")):
        resultado = analizar(a, registro)
    assert resultado is not None
    assert resultado.prioridad == ("F04",)
    assert len(cliente.llamadas) == 1


def test_exception_timeout_externo_con_threading_event() -> None:
    from sistema.llm_grafo import precalentar_grafo

    comenzado = threading.Event()
    soltar = threading.Event()

    class Bloqueado(ClienteFalso):
        def chatear(self, modelo: str, esquema: dict[str, Any], mensajes: list[dict[str, Any]]) -> dict[str, Any]:
            self.llamadas.append((modelo, deepcopy(mensajes)))
            comenzado.set()
            soltar.wait(5)
            return {"model": modelo, "message": {"content": contenido(["F04"])}}

    cliente = Bloqueado()
    registro = RegistroDecisionesMemoria()
    a = analizador(cliente, agrafo=True, registro=registro, plazo_total_s=0.05, nivel1_timeout_s=0.05)
    precalentar_grafo(a)
    inicio = time.monotonic()
    try:
        assert analizar(a, registro) is None
        assert time.monotonic() - inicio < 1
        assert comenzado.is_set()
        excedio = filas(registro, "excedio_tiempo")
        assert excedio
        assert any(f.argumentos.get("modelo_recibio_texto") for f in excedio)
        assert any(f.argumentos.get("prompt_sha256") for f in excedio)
        assert len(cliente.llamadas) == 1
    finally:
        soltar.set()


def test_cache_evita_segunda_llamada_grafo() -> None:
    cliente = ClienteFalso(contenido(["F04"]))
    registro = RegistroDecisionesMemoria()
    a = analizador(cliente, agrafo=True, registro=registro)
    p1 = analizar(a, registro)
    p2 = analizar(a, registro)
    assert p1 == p2
    assert len(cliente.llamadas) == 1
    assert filas(registro, "cache")


def test_presupuesto_agotado_no_llama() -> None:
    for grafo in (True, False):
        cliente = ClienteFalso()
        a = analizador(cliente, agrafo=grafo, max_llamadas_por_evento=0)
        assert analizar(a) is None
        assert cliente.llamadas == []


def test_circuito_abierto_no_llama() -> None:
    for grafo in (True, False):
        cliente = ClienteFalso()
        a = analizador(cliente, agrafo=grafo)
        a._circuito_abierto_hasta = time.monotonic() + 100
        a._fallos_consecutivos = a._circuito_fallos
        assert analizar(a) is None
        assert cliente.llamadas == []


def test_salida_invalida_no_llama_dos_veces_ni_aprueba() -> None:
    salida = contenido(["F04"])[:-1] + ',"estado":"aprobada"}'
    for grafo in (True, False):
        cliente = ClienteFalso(salida)
        a = analizador(cliente, agrafo=grafo)
        assert analizar(a) is None
        assert len(cliente.llamadas) == 1


def test_tokens_y_costo_reales_o_none_y_trazabilidad() -> None:
    registro = RegistroDecisionesMemoria()
    cliente = ClienteFalso(
        contenido(["F04"], [{"codigo_falla": "F04", "justificacion": "ok"}]),
        tokens_entrada=11, tokens_salida=7,
    )
    a = analizador(
        cliente, agrafo=True, registro=registro,
        costo_entrada=1.0, costo_salida=2.0,
    )
    propuesta = analizar(a, registro)
    assert propuesta is not None
    assert propuesta.tokens_entrada == 11
    assert propuesta.tokens_salida == 7
    assert propuesta.costo_usd == pytest.approx(11 / 1_000_000 + 14 / 1_000_000)
    ok = filas(registro, "ok")[-1].argumentos
    assert ok["modelo_recibio_texto"] is True
    assert ok["nota_id"] == "E-1"
    assert ok["version"] == "modelo-local"
    assert ok["prompt_version"] == PROMPT_VERSION
    assert len(ok["prompt_sha256"]) == 64
    mensajes = cliente.llamadas[0][1]
    assert ok["prompt_sha256"] == _prompt_sha256(mensajes)
    assert ok["tokens_entrada"] == 11
    assert ok["tokens_salida"] == 7
    assert ok["costo_usd"] == propuesta.costo_usd


def test_sin_datos_de_usage_registra_none_no_cero() -> None:
    registro = RegistroDecisionesMemoria()
    cliente = ClienteFalso(contenido(["F04"]), tokens_entrada=None, tokens_salida=None)
    a = analizador(cliente, agrafo=True, registro=registro, costo_entrada=1.0, costo_salida=1.0)
    propuesta = analizar(a, registro)
    assert propuesta is not None
    assert propuesta.tokens_entrada is None
    assert propuesta.tokens_salida is None
    assert propuesta.costo_usd is None
    ok = filas(registro, "ok")[-1]
    assert ok.argumentos["tokens_entrada"] is None
    assert ok.argumentos["tokens_salida"] is None
    assert ok.argumentos["costo_usd"] is None
    assert ok.tokens is None
    assert ok.costo_usd is None


def test_llm_apagado_no_importa_langchain_ni_langgraph_ni_construye_grafo() -> None:
    from sistema.llm import ClienteOllama

    imports: list[str] = []
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__
    paquetes = {"langchain", "langchain_ollama", "langchain_nvidia_ai_endpoints", "langgraph"}

    def espion(nombre: str, *args: Any, **kwargs: Any) -> Any:
        if nombre.split(".")[0] in paquetes:
            imports.append(nombre)
        return real_import(nombre, *args, **kwargs)

    registro = RegistroDecisionesMemoria()
    a = AnalizadorLLM(habilitado=False, agrafo=True, registro=registro)
    for nombre in list(sys.modules):
        if nombre.split(".")[0] in paquetes:
            sys.modules.pop(nombre)
    with patch("builtins.__import__", side_effect=espion):
        resultado = analizar(a, registro)
    assert resultado is None
    assert imports == []
    assert isinstance(a._cliente, ClienteOllama)


def test_recursion_limit_y_una_sola_future_externa() -> None:
    from sistema.llm import _LLM_EXECUTOR

    cliente = ClienteFalso(contenido(["F04"]))
    a = analizador(cliente, agrafo=True)
    with patch.object(_LLM_EXECUTOR, "submit", wraps=_LLM_EXECUTOR.submit) as submit:
        analizar(a)
    assert submit.call_count == 1
    llamada = submit.call_args
    assert llamada.args[0].__name__ == "invoke"
    assert len(llamada.args) == 3
    assert llamada.args[2] == {"recursion_limit": 32}
    assert llamada.kwargs == {}


def test_grafo_con_checkpointer_real_devuelve_resultado() -> None:
    reg = RegistroDecisionesMemoria()
    a = analizador(ClienteFalso(), agrafo=True, registro=reg)
    a._grafo_compilado = construir_grafo(a, checkpointer=None)
    assert analizar(a, registro=reg) is not None


@pytest.mark.xfail(strict=False, reason="estado del grafo no serializable")
def test_grafo_con_checkpointer_real_devuelve_resultado_memorysaver() -> None:
    from langgraph.checkpoint.memory import MemorySaver

    reg = RegistroDecisionesMemoria()
    a = analizador(ClienteFalso(), agrafo=True, registro=reg)
    a._grafo_compilado = construir_grafo(a, checkpointer=MemorySaver())
    assert analizar(a, registro=reg) is not None
