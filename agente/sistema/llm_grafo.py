from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, TimeoutError as FuturesTimeoutError
from typing import Any, TypedDict

from .config import CUOTA_TOTAL, GRAFO_CHECKPOINT, POSTGRES_DSN
from .control_flujo import ControlProceso
from .llm import (
    LLM_OCUPADO,
    MOTIVO_REVISION_HUMANA,
    PASO_ALCANCE,
    PASO_ANALISIS_LLM,
    PASO_ROUTER,
    PROMPT_CONTENT_SHA256,
    PROMPT_VERSION,
    RESULTADO_LLM_OCUPADO,
    AnalisisPropuesto,
    AnalizadorLLM,
    _codigo_causa,
    _firmas,
    _llm_ocupado,
    _recortar_mensajes,
    construir_mensajes,
)
from .repositorio_decisiones import RegistroDecisiones, registrar_directo
from .router import Presupuesto, nivel_de_consulta, texto_libre_sin_resolver

GRAFO_RECURSION_LIMIT = max(1, CUOTA_TOTAL)

log = logging.getLogger(__name__)


class EstadoAnalisis(TypedDict, total=False):
    evento: Any
    evidencia: Any
    historial: list[Any]
    causas: list[Any]
    registro: RegistroDecisiones | None
    control: ControlProceso | None
    notificar_tablet: Callable[[str], None] | None
    hay_fotos: bool
    correlation_id: str
    inicio_plazo: ControlProceso
    modelo_llamadas: list[str]
    mensajes: list[dict[str, Any]]
    huella: str
    determinista_primero: str | None
    equipo: str
    enlace_ok: bool
    nube_disponible: bool
    nivel_inicial: int
    nivel1_resultado: AnalisisPropuesto | None
    nivel1_primero: str | None
    nivel1_fallo: bool
    nivel1_excedio_tiempo: bool
    nivel1_llamado: bool
    nivel2: int
    nivel2_resultado: AnalisisPropuesto | None
    nivel2_llamado: bool
    resultado: AnalisisPropuesto | None
    siguiente: str


def _restante(analizador: AnalizadorLLM, plazo: ControlProceso) -> float:
    return max(0.0, analizador._plazo_total_s - plazo.transcurrido_s())


def _crear_checkpointer() -> Any | None:
    if not GRAFO_CHECKPOINT or not POSTGRES_DSN:
        return None
    conexion = None
    try:
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        conexion = ConnectionPool(
            conninfo=POSTGRES_DSN,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            max_size=2,
            open=True,
            timeout=2,
        )
        checkpointer = PostgresSaver(conexion)
        checkpointer.setup()
        return checkpointer
    except Exception as exc:
        if conexion is not None:
            try:
                conexion.close()
            except Exception:
                pass
        log.error(
            "no se pudo iniciar checkpointer LangGraph Postgres; se continúa sin checkpoint",
            extra={"error": type(exc).__name__},
        )
        return None


def _registro(analizador: AnalizadorLLM, state: EstadoAnalisis) -> RegistroDecisiones | None:
    registro = state.get("registro")
    return registro if registro is not None else analizador._registro


def _registrar(
    analizador: AnalizadorLLM,
    state: EstadoAnalisis,
    paso: str,
    resultado: str,
    argumentos: dict[str, Any],
    **campos: Any,
) -> None:
    correlation_id = state.get("correlation_id", "")
    if paso == PASO_ANALISIS_LLM:
        argumentos = {
            "modelo_recibio_texto": False,
            "prompt_sha256": None,
            "prompt_content_sha256": PROMPT_CONTENT_SHA256,
            "nota_id": correlation_id,
            "prompt_version": PROMPT_VERSION,
            "options": dict(analizador._opciones_local),
            **argumentos,
        }
    registrar_directo(
        _registro(analizador, state),
        correlation_id=correlation_id,
        paso=paso,
        argumentos={"resultado": resultado, **argumentos},
        **campos,
    )


def _iniciar(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    evento = state.get("evento")
    evidencia = state.get("evidencia")
    antecedentes = list(state.get("historial") or [])
    causas = list(state.get("causas") or [])
    correlation_id = str(getattr(evento, "id", "") or (
        evento.get("id") if isinstance(evento, Mapping) else ""
    ))
    orden = [
        _codigo_causa(getattr(c, "codigo_falla", "") if not isinstance(c, Mapping) else c.get("codigo_falla"))
        for c in causas
    ]
    orden = [c for c in orden if c]
    firmas = _firmas(evidencia, causas)
    equipo = analizador._equipo_de(evento)
    candidatas = list(dict.fromkeys(orden))
    ids_ant = analizador._ids_antecedentes(antecedentes)
    return {
        **state,
        "historial": antecedentes,
        "causas": causas,
        "correlation_id": correlation_id,
        "determinista_primero": orden[0] if orden else None,
        "firmas": firmas,
        "equipo": equipo,
        "huella": analizador._huella(equipo, firmas, candidatas, ids_ant),
    }


def _filtro_alcance(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    from . import alcance

    texto = texto_libre_sin_resolver(state.get("evidencia"), state.get("historial") or [])
    if alcance.en_alcance(texto):
        return {**state, "siguiente": "router"}
    _registrar(
        analizador, state, PASO_ALCANCE, "fuera_de_alcance",
        {"mensaje": alcance.MENSAJE_FUERA_DE_ALCANCE}, modelo="reglas",
    )
    notificar = state.get("notificar_tablet")
    if notificar is not None:
        try:
            notificar(alcance.MENSAJE_FUERA_DE_ALCANCE)
        except Exception:
            pass
    return {**state, "resultado": None, "siguiente": "fallback"}


def _router_inicial(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    evento = state.get("evento")
    evidencia = state.get("evidencia")
    antecedentes = state.get("historial") or []
    causas = state.get("causas") or []
    enlace = analizador._puede_llamar()
    nube_disp = analizador._nube_disponible() and not analizador._circuito_abierto()
    estado = {**state, "enlace_ok": enlace, "nube_disponible": nube_disp}
    presupuesto = Presupuesto(
        llm_habilitado=analizador._habilitado and analizador._llm_listo,
        restante_s=_restante(analizador, state["inicio_plazo"]),
        llamadas_restantes=analizador._max_llamadas_por_evento,
        tokens_restantes=analizador._max_tokens_por_evento,
        nube_disponible=nube_disp and analizador._llm_listo,
        determinista_primero=state.get("determinista_primero"),
        hay_fotos=bool(state.get("hay_fotos")),
    )
    nivel = nivel_de_consulta(causas, evidencia, antecedentes, enlace, presupuesto)
    huella = state.get("huella", "")
    _registrar(analizador, estado, PASO_ROUTER, f"nivel_{nivel}", {"nivel": nivel, "huella": huella}, modelo="reglas")
    if nivel == 0:
        return {**estado, "nivel_inicial": nivel, "resultado": None, "siguiente": "fallback"}
    if not enlace and not analizador._local:
        return {**estado, "nivel_inicial": nivel, "siguiente": "sin_enlace"}

    inicio_plazo = state["inicio_plazo"]
    control = state.get("control")
    plazo_vencido = inicio_plazo.verificar("analisis_llm_nivel1") or _restante(analizador, inicio_plazo) <= 0.0 or (
        control is not None and control.verificar("analisis_llm_nivel1")
    )
    if plazo_vencido:
        _registrar(analizador, estado, PASO_ANALISIS_LLM, "plazo_vencido", {}, modelo="reglas")
        return {**estado, "nivel_inicial": nivel, "resultado": None, "siguiente": "fallback"}
    if huella in analizador._cache:
        cacheada = analizador._cache[huella]
        opciones_cache = dict(
            cacheada.opciones
            or (
                analizador._opciones_local
                if cacheada.nivel == 1
                else analizador._opciones_nube
            )
        )
        _registrar(
            analizador, estado, PASO_ANALISIS_LLM, "cache",
            {"huella": huella, "nivel": cacheada.nivel, "options": opciones_cache},
            modelo=cacheada.modelo, tokens=0, costo_usd=0.0, duracion_ms=0,
        )
        return {**estado, "nivel_inicial": nivel, "resultado": cacheada, "siguiente": "cache_return"}
    if analizador._circuito_abierto():
        _registrar(analizador, estado, PASO_ANALISIS_LLM, "circuito_abierto", {}, modelo="reglas")
        return {**estado, "nivel_inicial": nivel, "resultado": None, "siguiente": "fallback"}
    motivo_cuota = ""
    if analizador._max_llamadas_por_evento <= 0:
        motivo_cuota = "llm_calls_evento"
    elif not analizador._hora_ok(analizador._max_tokens_por_llamada):
        motivo_cuota = analizador._motivo_cuota or "llm_presupuesto"
    if motivo_cuota:
        _registrar(
            analizador,
            estado,
            PASO_ANALISIS_LLM,
            "sin_presupuesto",
            {"motivo": motivo_cuota},
            modelo="control",
        )
        notificar = state.get("notificar_tablet")
        if notificar is not None:
            try:
                notificar(
                    f"Cuota opcional agotada: {motivo_cuota}. "
                    "El parte, la alerta y la orden siguen; se omite el análisis LLM."
                )
            except Exception:
                pass
        return {**estado, "nivel_inicial": nivel, "resultado": None, "siguiente": "fallback"}

    mensajes = _recortar_mensajes(
        construir_mensajes(evento, evidencia, antecedentes, causas),
        analizador._max_tokens_prompt(),
    )
    return {**estado, "nivel_inicial": nivel, "mensajes": mensajes, "siguiente": "nivel1"}


def _nivel1(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    inicio_plazo = state["inicio_plazo"]
    restante = _restante(analizador, inicio_plazo)
    resultado = analizador._llamar_modelo_sync(
        cliente=analizador._cliente,
        modelo=analizador._modelo,
        mensajes=state.get("mensajes") or [],
        causas=state.get("causas") or [],
        nivel=1,
        correlation_id=state.get("correlation_id", ""),
        huella=state.get("huella", ""),
        registro=state.get("registro"),
        timeout_s=min(analizador._nivel1_timeout_s, max(0.001, restante)),
        costo_entrada=analizador._costo_entrada,
        costo_salida=analizador._costo_salida,
        inicio_plazo=inicio_plazo,
        control=state.get("control"),
        equipo=state.get("equipo", ""),
        modelo_llamadas=state.get("modelo_llamadas"),
    )
    ocupado = resultado is LLM_OCUPADO
    return {
        **state,
        "nivel1_resultado": None if ocupado else resultado,
        "nivel1_llamado": not ocupado,
        "llm_ocupado": ocupado,
    }


def _router_nivel2(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    if state.get("llm_ocupado"):
        return {**state, "resultado": None, "siguiente": "fallback"}
    resultado_nivel1 = state.get("nivel1_resultado")
    nivel1_primero = resultado_nivel1.prioridad[0] if resultado_nivel1 and resultado_nivel1.prioridad else None
    nivel1_fallo = resultado_nivel1 is None
    restante = _restante(analizador, state["inicio_plazo"])
    nube_disp = analizador._nube_disponible() and not analizador._circuito_abierto()
    tokens_nivel1 = (
        (resultado_nivel1.tokens_entrada or 0) + (resultado_nivel1.tokens_salida or 0)
        if resultado_nivel1 is not None else 0
    )
    presupuesto2 = Presupuesto(
        llm_habilitado=analizador._habilitado,
        restante_s=restante,
        llamadas_restantes=1 if analizador._max_llamadas_por_evento >= 2 else 0,
        tokens_restantes=max(0, analizador._max_tokens_por_evento - tokens_nivel1),
        nube_disponible=nube_disp,
        determinista_primero=state.get("determinista_primero"),
        nivel1_primero=nivel1_primero,
        nivel1_fallo=nivel1_fallo,
        nivel1_excedio_tiempo=restante <= 0.0,
        hay_fotos=bool(state.get("hay_fotos")),
    )
    nivel2 = nivel_de_consulta(
        state.get("causas") or [], state.get("evidencia"), state.get("historial") or [],
        analizador._puede_llamar(), presupuesto2,
    )
    nueva = {
        **state,
        "nivel1_primero": nivel1_primero,
        "nivel1_fallo": nivel1_fallo,
        "nivel1_excedio_tiempo": restante <= 0.0,
        "nivel2": nivel2,
        "nube_disponible": nube_disp,
    }
    if nivel2 == 2 and not (state["inicio_plazo"].verificar("analisis_llm_nivel2") or restante <= 0.0):
        control = state.get("control")
        if control is None or not control.verificar("analisis_llm_nivel2"):
            return {**nueva, "siguiente": "nivel2"}
    return {**nueva, "siguiente": "fusion"}


def _nivel2(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    inicio_plazo = state["inicio_plazo"]
    restante = _restante(analizador, inicio_plazo)
    resultado = analizador._llamar_modelo_sync(
        cliente=analizador._cliente_nube,
        modelo=analizador._nube_modelo,
        mensajes=state.get("mensajes") or [],
        causas=state.get("causas") or [],
        nivel=2,
        correlation_id=state.get("correlation_id", ""),
        huella=state.get("huella", ""),
        registro=state.get("registro"),
        timeout_s=min(analizador._nube_timeout_s, max(0.001, restante)),
        costo_entrada=analizador._costo_entrada,
        costo_salida=analizador._costo_salida,
        inicio_plazo=inicio_plazo,
        control=state.get("control"),
        equipo=state.get("equipo", ""),
        modelo_llamadas=state.get("modelo_llamadas"),
    )
    ocupado = resultado is LLM_OCUPADO
    if ocupado:
        return {**state, "resultado": None, "llm_ocupado": True}
    return {**state, "nivel2_resultado": resultado, "nivel2_llamado": True}


def _fusion(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    evento = state.get("evento")
    evidencia = state.get("evidencia")
    antecedentes = state.get("historial") or []
    causas = state.get("causas") or []
    correlation_id = state.get("correlation_id", "")
    registro = _registro(analizador, state)
    control = state.get("control")
    determinista_primero = state.get("determinista_primero")
    resultado_nivel1 = state.get("nivel1_resultado")
    huella = state.get("huella", "")

    if state.get("llm_ocupado"):
        return {**state, "resultado": None}

    if state.get("nivel2_llamado"):
        _registrar(analizador, state, PASO_ROUTER, "nivel_2", {"nivel": 2, "huella": huella}, modelo="reglas")
        resultado_nivel2 = state.get("nivel2_resultado")
        if resultado_nivel2 is not None:
            analizador._cache[huella] = resultado_nivel2
            return {**state, "resultado": resultado_nivel2}
        analizador._guardar_sugerencia_tardia(correlation_id, evento, evidencia, antecedentes, causas)
        analizador._revisar_humana(registro, correlation_id, control, "nivel_2_fallo_sin_nube_confirmada")
        resultado = resultado_nivel1 if not analizador._discrepancia(resultado_nivel1, determinista_primero) else None
        return {**state, "resultado": resultado}

    if analizador._discrepancia(resultado_nivel1, determinista_primero):
        if not state.get("nivel2"):
            analizador._revisar_humana(registro, correlation_id, control, MOTIVO_REVISION_HUMANA)
            return {**state, "resultado": None}
    if resultado_nivel1 is not None:
        analizador._cache[huella] = resultado_nivel1
        return {**state, "resultado": resultado_nivel1}
    return {**state, "resultado": None}


def _sin_enlace(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    correlation_id = state.get("correlation_id", "")
    analizador._sin_enlace(
        correlation_id, _registro(analizador, state), state.get("evento"), state.get("evidencia"),
        state.get("historial") or [], state.get("causas") or [],
        lambda paso, resultado, argumentos, **campos: _registrar(analizador, state, paso, resultado, argumentos, **campos),
    )
    return {**state, "resultado": None}


def _fallback(analizador: AnalizadorLLM, state: EstadoAnalisis) -> EstadoAnalisis:
    return {**state, "resultado": None}


def construir_grafo(analizador: AnalizadorLLM, checkpointer: Any | None = None) -> Any:
    from langgraph.graph import END, START, StateGraph

    if checkpointer is None:
        checkpointer = _crear_checkpointer()
    grafo = StateGraph(EstadoAnalisis)
    grafo.add_node("iniciar", lambda s: _iniciar(analizador, s))
    grafo.add_node("filtro_alcance", lambda s: _filtro_alcance(analizador, s))
    grafo.add_node("router_inicial", lambda s: _router_inicial(analizador, s))
    grafo.add_node("nivel1", lambda s: _nivel1(analizador, s))
    grafo.add_node("router_nivel2", lambda s: _router_nivel2(analizador, s))
    grafo.add_node("nivel2", lambda s: _nivel2(analizador, s))
    grafo.add_node("fusion", lambda s: _fusion(analizador, s))
    grafo.add_node("sin_enlace", lambda s: _sin_enlace(analizador, s))
    grafo.add_node("fallback", lambda s: _fallback(analizador, s))
    grafo.add_node("cache_return", lambda s: s)
    grafo.add_edge(START, "iniciar")
    grafo.add_edge("iniciar", "filtro_alcance")
    grafo.add_conditional_edges("filtro_alcance", lambda s: s.get("siguiente", "fallback"), {"fallback": "fallback", "router": "router_inicial"})
    grafo.add_conditional_edges(
        "router_inicial", lambda s: s.get("siguiente", "fallback"),
        {"fallback": "fallback", "sin_enlace": "sin_enlace", "cache_return": "cache_return", "nivel1": "nivel1"},
    )
    grafo.add_edge("nivel1", "router_nivel2")
    grafo.add_conditional_edges("router_nivel2", lambda s: s.get("siguiente", "fusion"), {"nivel2": "nivel2", "fusion": "fusion"})
    grafo.add_edge("nivel2", "fusion")
    grafo.add_edge("fusion", END)
    grafo.add_edge("sin_enlace", END)
    grafo.add_edge("fallback", END)
    grafo.add_edge("cache_return", END)
    return grafo.compile(checkpointer=checkpointer)


def precalentar_grafo(analizador: AnalizadorLLM) -> Any:
    app = getattr(analizador, "_grafo_compilado", None)
    if app is not None:
        return app
    with analizador._cache_lock:
        app = getattr(analizador, "_grafo_compilado", None)
        if app is not None:
            return app
        app = construir_grafo(analizador)
        analizador._grafo_compilado = app
        return app


def _obtener_grafo(analizador: AnalizadorLLM) -> Any:
    app = getattr(analizador, "_grafo_compilado", None)
    if app is not None:
        return app
    return precalentar_grafo(analizador)


def analizar_grafo(
    analizador: AnalizadorLLM,
    *,
    evento: Any,
    evidencia: Any,
    historial: Sequence[Any],
    causas: Sequence[Any],
    registro: RegistroDecisiones | None = None,
    control: ControlProceso | None = None,
    notificar_tablet: Callable[[str], None] | None = None,
    hay_fotos: bool = False,
) -> AnalisisPropuesto | None:
    from .llm import _LLM_EXECUTOR

    inicio_plazo = ControlProceso(
        correlation_id="", registro=None, limite_s=analizador._plazo_total_s,
    )
    correlation_id = str(getattr(evento, "id", "") or (
        evento.get("id") if isinstance(evento, Mapping) else ""
    ))
    registro_real = registro if registro is not None else analizador._registro
    inicio_plazo.correlation_id = correlation_id
    inicio_plazo.registro = registro_real
    app = _obtener_grafo(analizador)
    if control is not None:
        control.verificar("analisis_llm")
    modelo_llamadas: list[str] = []
    estado: EstadoAnalisis = {
        "evento": evento,
        "evidencia": evidencia,
        "historial": list(historial or []),
        "causas": list(causas or []),
        "registro": registro_real,
        "control": control,
        "notificar_tablet": notificar_tablet,
        "hay_fotos": hay_fotos,
        "correlation_id": correlation_id,
        "inicio_plazo": inicio_plazo,
        "modelo_llamadas": modelo_llamadas,
        "resultado": None,
    }
    restante = _restante(analizador, inicio_plazo)
    if restante <= 0.0:
        analizador._registrar_fallo()
        _registrar(
            analizador, estado, PASO_ANALISIS_LLM, "excedio_tiempo",
            {
                "grafo": True, "timeout_s": 0.0,
                "modelo_recibio_texto": False, "prompt_sha256": None,
            },
            modelo=analizador._modelo,
        )
        return None
    if _llm_ocupado():
        _registrar(
            analizador, estado, PASO_ANALISIS_LLM, RESULTADO_LLM_OCUPADO,
            {"nivel": 1}, modelo="reglas",
        )
        return None
    config: dict[str, Any] = {"recursion_limit": GRAFO_RECURSION_LIMIT}
    if getattr(app, "checkpointer", None) is not None:
        config["configurable"] = {"thread_id": correlation_id or str(uuid.uuid4())}
    futuro: Future[EstadoAnalisis] = _LLM_EXECUTOR.submit(
        app.invoke, estado, config,
    )
    try:
        salida = futuro.result(timeout=restante)
    except FuturesTimeoutError:
        futuro_iniciado = futuro.running()
        futuro.cancel()
        if futuro_iniciado:
            analizador._registrar_fallo()
        _registrar(
            analizador, estado, PASO_ANALISIS_LLM, "excedio_tiempo",
            {
                "grafo": True, "timeout_s": restante,
                "modelo_recibio_texto": bool(modelo_llamadas),
                "prompt_sha256": modelo_llamadas[-1] if modelo_llamadas else None,
            },
            modelo=analizador._modelo,
        )
        return None
    except Exception as exc:
        futuro.cancel()
        analizador._registrar_fallo()
        es_recursion = type(exc).__name__ == "GraphRecursionError"
        resultado = "sin_presupuesto" if es_recursion else "error"
        argumentos = {
            "grafo": True,
            "detalle": type(exc).__name__,
            "modelo_recibio_texto": bool(modelo_llamadas),
            "prompt_sha256": modelo_llamadas[-1] if modelo_llamadas else None,
        }
        if es_recursion:
            argumentos["motivo"] = "CUOTA_TOTAL"
            argumentos["maximo"] = GRAFO_RECURSION_LIMIT
        _registrar(
            analizador, estado, PASO_ANALISIS_LLM, resultado,
            argumentos,
            modelo="control" if es_recursion else analizador._modelo,
        )
        if es_recursion and notificar_tablet is not None:
            try:
                notificar_tablet(
                    "Cuota opcional agotada: CUOTA_TOTAL. "
                    "El parte, la alerta y la orden siguen; se omite el análisis LLM."
                )
            except Exception:
                pass
        return None
    if isinstance(salida, Mapping):
        resultado = salida.get("resultado")
        if isinstance(resultado, AnalisisPropuesto):
            return resultado
    return None
