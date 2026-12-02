"""Costos desde la tabla `decisiones` (repositorio_decisiones).

Solo se reportan números medidos; el resto se marca SUPUESTO. No inventa
métricas. `tokens por tarea`, `costo por nota`, `costo por orden` y proyección
de presupuesto para N notas. Funciona con filas reales (Postgres) o un `fake`
en tests. Salida JSON y tabla markdown.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Constantes del curso (SUPUESTO explícito).
# ---------------------------------------------------------------------------
PROPORCION_ESCALADO_DEFECTO = 16 / 84  # 16 eventos Escalado de 84 (corridas del corrector).
NOTAS_PROYECTADAS_DEFECTO = 1000
TOKENS_ENTRADA_POR_LLAMADA_SUPUESTO = 330  # SUPUESTO.
TOKENS_SALIDA_POR_LLAMADA_SUPUESTO = 70    # SUPUESTO.
LLAMADAS_POR_NOTA_ESCALADA_DEFECTO = 1

# Precios NVIDIA por millón de tokens (variables de entorno; default inventado
# que dice SUPUESTO; NO medido contra la API real).
# Defaults inventados (no medidos contra la API real); marcado SUPUESTO.
NVIDIA_PRECIO_ENTRADA_POR_MTOK = float(os.getenv("NVIDIA_PRECIO_ENTRADA_POR_MTOK", "0.5"))  # SUPUESTO
NVIDIA_PRECIO_SALIDA_POR_MTOK = float(os.getenv("NVIDIA_PRECIO_SALIDA_POR_MTOK", "1.5"))    # SUPUESTO
NVIDIA_PRECIO_DEFAULT_SUPUESTO = True

PASO_ANALISIS_LLM = "analisis_llm"
PASO_PUBLICAR_ORDEN = "publicar_orden"

# Columnas `decisiones` (repositorio_decisiones.DDL_TABLA).
_COLUMNAS = (
    "id", "correlation_id", "tarea", "paso", "modelo", "herramienta",
    "argumentos", "tokens", "costo_usd", "duracion_ms", "creado_ts",
)


@dataclass(frozen=True)
class FilaDecision:
    correlation_id: str
    paso: str
    tarea: str | None = None
    modelo: str = "reglas"
    tokens: int = 0
    costo_usd: float = 0.0
    duracion_ms: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    orden_id: str | None = None
    nota_id: str | None = None
    creado_ts: str | None = None
    argumentos: Mapping[str, Any] = field(default_factory=dict)


def _argumentos(valor: Any) -> Mapping[str, Any]:
    if isinstance(valor, Mapping):
        return valor
    if isinstance(valor, str) and valor.strip():
        try:
            datos = json.loads(valor)
            return datos if isinstance(datos, Mapping) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def _int(valor: Any) -> int:
    try:
        return max(0, int(valor or 0))
    except (ValueError, TypeError):
        return 0


def _float(valor: Any) -> float:
    try:
        return float(valor or 0.0)
    except (ValueError, TypeError):
        return 0.0


def fila_desde_mapping(fila: Mapping[str, Any]) -> FilaDecision:
    """Normaliza una fila `decisiones` (o un objeto `DecisionRegistrada`)."""
    arg = _argumentos(fila.get("argumentos"))
    tokens = _int(fila.get("tokens"))
    tokens_entrada = _int(arg.get("tokens_entrada"))
    tokens_salida = _int(arg.get("tokens_salida"))
    if not tokens_entrada and not tokens_salida and tokens:
        tokens_entrada = tokens
    arg_orden = arg.get("orden")
    orden_en_arg = arg_orden.get("id") if isinstance(arg_orden, Mapping) else None
    orden_id = (fila.get("orden_id") or arg.get("orden_id") or orden_en_arg) or None
    nota_id = fila.get("nota_id") or arg.get("nota_id") or arg.get("nota") or None
    return FilaDecision(
        correlation_id=str(fila.get("correlation_id") or ""),
        paso=str(fila.get("paso") or ""),
        tarea=(str(fila["tarea"]) if fila.get("tarea") is not None else None),
        modelo=str(fila.get("modelo") or "reglas"),
        tokens=tokens,
        costo_usd=_float(fila.get("costo_usd")),
        duracion_ms=_int(fila.get("duracion_ms")),
        tokens_entrada=tokens_entrada,
        tokens_salida=tokens_salida,
        orden_id=(str(orden_id) if orden_id else None),
        nota_id=(str(nota_id) if nota_id else None),
        creado_ts=(str(fila["creado_ts"]) if fila.get("creado_ts") is not None else None),
        argumentos=arg,
    )


def fila_desde_objeto(obj: Any) -> FilaDecision:
    """Acepta `DecisionRegistrada`, dataclass o namespace."""
    if isinstance(obj, Mapping):
        return fila_desde_mapping(obj)
    return fila_desde_mapping(
        {
            "correlation_id": getattr(obj, "correlation_id", ""),
            "paso": getattr(obj, "paso", ""),
            "tarea": getattr(obj, "tarea", None),
            "modelo": getattr(obj, "modelo", "reglas"),
            "argumentos": getattr(obj, "argumentos", {}),
            "tokens": getattr(obj, "tokens", 0),
            "costo_usd": getattr(obj, "costo_usd", 0.0),
            "duracion_ms": getattr(obj, "duracion_ms", 0),
            "creado_ts": getattr(obj, "creado_ts", None),
        }
    )


def normalizar_filas(filas: Iterable[Any]) -> list[FilaDecision]:
    return [fila_desde_objeto(f) for f in filas]


def cargar_decisiones_postgres(dsn: str, correlation_id: str | None = None) -> list[FilaDecision]:
    """Lee la tabla `decisiones` real (Postgres). No disponible sin DSN."""
    if not dsn:
        return []
    import psycopg  # dependencia del agente; diferida

    sql = (
        "SELECT id, correlation_id, tarea, paso, modelo, herramienta, argumentos, "
        "tokens, costo_usd, duracion_ms, creado_ts FROM decisiones"
    )
    params: tuple[Any, ...] = ()
    if correlation_id is not None:
        sql += " WHERE correlation_id = %s"
        params = (correlation_id,)
    sql += " ORDER BY creado_ts, id"
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        filas = cur.fetchall()
    salida: list[FilaDecision] = []
    for f in filas:
        salida.append(
            fila_desde_mapping(
                {
                    "id": f[0], "correlation_id": f[1], "tarea": f[2], "paso": f[3],
                    "modelo": f[4], "herramienta": f[5], "argumentos": f[6],
                    "tokens": f[7], "costo_usd": f[8], "duracion_ms": f[9], "creado_ts": f[10],
                }
            )
        )
    return salida


# ---------------------------------------------------------------------------
# Agregados.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TokensTarea:
    tarea: str
    llamadas: int
    tokens: int
    tokens_entrada: int
    tokens_salida: int
    costo_usd: float
    duracion_ms: int

    def json(self) -> dict[str, Any]:
        return {
            "tarea": self.tarea, "llamadas": self.llamadas, "tokens": self.tokens,
            "tokens_entrada": self.tokens_entrada, "tokens_salida": self.tokens_salida,
            "costo_usd": round(self.costo_usd, 8), "duracion_ms": self.duracion_ms,
        }


def tokens_por_tarea(filas: Iterable[Any]) -> list[TokensTarea]:
    """Agrupa tokens/costo por tarea (`tarea` o, si falta, `paso`)."""
    acc: dict[str, dict[str, float]] = {}
    for fila in normalizar_filas(filas):
        clave = fila.tarea or fila.paso or "(sin tarea)"
        a = acc.setdefault(clave, {"llamadas": 0, "tokens": 0, "e": 0, "s": 0, "c": 0.0, "d": 0})
        a["llamadas"] += 1
        a["tokens"] += fila.tokens or (fila.tokens_entrada + fila.tokens_salida)
        a["e"] += fila.tokens_entrada
        a["s"] += fila.tokens_salida
        a["c"] += fila.costo_usd
        a["d"] += fila.duracion_ms
    salida = [
        TokensTarea(
            tarea=k, llamadas=int(v["llamadas"]), tokens=int(v["tokens"]),
            tokens_entrada=int(v["e"]), tokens_salida=int(v["s"]),
            costo_usd=v["c"], duracion_ms=int(v["d"]),
        )
        for k, v in acc.items()
    ]
    return sorted(salida, key=lambda t: (-t.tokens, t.tarea))


@dataclass(frozen=True)
class CostoAgrupado:
    clave: str
    notas_o_ordenes: int
    llamadas: int
    tokens: int
    costo_usd: float
    medido: bool = True

    def json(self) -> dict[str, Any]:
        return {
            "clave": self.clave, "llamadas": self.llamadas, "tokens": self.tokens,
            "costo_usd": round(self.costo_usd, 8), "medido": self.medido,
        }


def _clave_nota(fila: FilaDecision, clave_nota: str) -> str:
    if clave_nota == "nota_id" and fila.nota_id:
        return fila.nota_id
    if clave_nota == "correlation_id":
        return fila.correlation_id
    return getattr(fila, clave_nota, None) or fila.nota_id or fila.correlation_id or "(sin nota)"


def costo_por_nota(
    filas: Iterable[Any],
    *,
    clave_nota: str = "correlation_id",
    solo_llm: bool = True,
) -> list[CostoAgrupado]:
    """Costo por nota. `nota_id` (col/correlation_id). Por defecto solo LLM."""
    acc: dict[str, dict[str, float]] = {}
    for fila in normalizar_filas(filas):
        if solo_llm and fila.paso != PASO_ANALISIS_LLM:
            continue
        clave = _clave_nota(fila, clave_nota)
        a = acc.setdefault(clave, {"n": 0, "l": 0, "t": 0, "c": 0.0})
        a["n"] += 1
        a["l"] += 1
        a["t"] += fila.tokens or (fila.tokens_entrada + fila.tokens_salida)
        a["c"] += fila.costo_usd
    salida = [
        CostoAgrupado(clave=k, notas_o_ordenes=int(v["n"]), llamadas=int(v["l"]), tokens=int(v["t"]), costo_usd=v["c"])
        for k, v in acc.items()
    ]
    return sorted(salida, key=lambda c: (-c.costo_usd, -c.tokens, c.clave))


def costo_por_orden(
    filas: Iterable[Any],
    *,
    clave_orden: str = "correlation_id",
) -> list[CostoAgrupado]:
    """Costo por orden. Suma LLM del evento de la orden; orden por `orden_id`/correlation."""
    acc: dict[str, dict[str, float]] = {}
    # órdenes conocidas (publicar_orden) para no contar eventos sin orden.
    ordenes_correlation: set[str] = set()
    filas_norm = normalizar_filas(filas)
    for fila in filas_norm:
        if fila.paso == PASO_PUBLICAR_ORDEN or fila.orden_id:
            ordenes_correlation.add(fila.orden_id or fila.correlation_id)
    for fila in filas_norm:
        if fila.paso != PASO_ANALISIS_LLM and fila.tokens == 0 and fila.costo_usd == 0.0:
            continue
        clave = fila.orden_id or (
            fila.correlation_id if clave_orden == "correlation_id" else (fila.nota_id or fila.correlation_id)
        ) or "(sin orden)"
        a = acc.setdefault(clave, {"n": 0, "l": 0, "t": 0, "c": 0.0})
        a["n"] += 1
        a["l"] += 1
        a["t"] += fila.tokens or (fila.tokens_entrada + fila.tokens_salida)
        a["c"] += fila.costo_usd
    salida = [
        CostoAgrupado(clave=k, notas_o_ordenes=int(v["n"]), llamadas=int(v["l"]), tokens=int(v["t"]), costo_usd=v["c"])
        for k, v in acc.items()
    ]
    return sorted(salida, key=lambda c: (-c.costo_usd, -c.tokens, c.clave))


# ---------------------------------------------------------------------------
# Proyección de presupuesto.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ProyeccionPresupuesto:
    notas_proyectadas: int
    proporcion_escalado: float
    eventos_escalado: float
    llamadas_por_nota_escalada: float
    llamadas_totales: float
    tokens_entrada_por_llamada: float
    tokens_salida_por_llamada: float
    tokens_entrada_totales: float
    tokens_salida_totales: float
    tokens_totales: float
    precio_entrada_por_mtok: float
    precio_salida_por_mtok: float
    costo_total_usd: float
    costo_por_nota_usd: float
    costo_por_orden_usd: float | None
    # honestidad
    tokens_supuesto: bool
    precios_supuesto: bool
    proporcion_medida: bool
    precio_origen: str
    notas: tuple[str, ...] = ()
    # medido desde `decisiones`, si hay datos
    tokens_entrada_medidos_por_llamada: float | None = None
    tokens_salida_medidos_por_llamada: float | None = None
    costo_medido_total_usd: float | None = None
    notas_medidas: int | None = None

    def json(self) -> dict[str, Any]:
        return {
            "notas_proyectadas": self.notas_proyectadas,
            "proporcion_escalado": round(self.proporcion_escalado, 6),
            "eventos_escalado": round(self.eventos_escalado, 4),
            "llamadas_por_nota_escalada": self.llamadas_por_nota_escalada,
            "llamadas_totales": round(self.llamadas_totales, 4),
            "tokens_entrada_por_llamada": self.tokens_entrada_por_llamada,
            "tokens_salida_por_llamada": self.tokens_salida_por_llamada,
            "tokens_entrada_totales": round(self.tokens_entrada_totales, 2),
            "tokens_salida_totales": round(self.tokens_salida_totales, 2),
            "tokens_totales": round(self.tokens_totales, 2),
            "precio_entrada_por_mtok": self.precio_entrada_por_mtok,
            "precio_salida_por_mtok": self.precio_salida_por_mtok,
            "costo_total_usd": round(self.costo_total_usd, 8),
            "costo_por_nota_usd": round(self.costo_por_nota_usd, 10),
            "costo_por_orden_usd": (round(self.costo_por_orden_usd, 10) if self.costo_por_orden_usd is not None else None),
            "tokens_supuesto": self.tokens_supuesto,
            "precios_supuesto": self.precios_supuesto,
            "proporcion_medida": self.proporcion_medida,
            "precio_origen": self.precio_origen,
            "tokens_entrada_medidos_por_llamada": self.tokens_entrada_medidos_por_llamada,
            "tokens_salida_medidos_por_llamada": self.tokens_salida_medidos_por_llamada,
            "costo_medido_total_usd": self.costo_medido_total_usd,
            "notas_medidas": self.notas_medidas,
            "notas": list(self.notas),
        }


def proyectar_presupuesto(
    filas: Iterable[Any] = (),
    *,
    notas_proyectadas: int = NOTAS_PROYECTADAS_DEFECTO,
    proporcion_escalado: float = PROPORCION_ESCALADO_DEFECTO,
    llamadas_por_nota_escalada: float = LLAMADAS_POR_NOTA_ESCALADA_DEFECTO,
    tokens_entrada_por_llamada: float = TOKENS_ENTRADA_POR_LLAMADA_SUPUESTO,
    tokens_salida_por_llamada: float = TOKENS_SALIDA_POR_LLAMADA_SUPUESTO,
    precio_entrada_por_mtok: float | None = None,
    precio_salida_por_mtok: float | None = None,
    ordenes_medidas: int | None = None,
) -> ProyeccionPresupuesto:
    """Proyección para `notas_proyectadas`. Tokens 330/70 SUPUESTO; precios SUPUESTO."""
    # Precios NVIDIA: env > arg; default inventado marcado SUPUESTO.
    precio_entrada_env = os.getenv("NVIDIA_PRECIO_ENTRADA_POR_MTOK")
    precio_salida_env = os.getenv("NVIDIA_PRECIO_SALIDA_POR_MTOK")
    if precio_entrada_por_mtok is not None:
        p_in = float(precio_entrada_por_mtok)
        origen_in = "argumento"
    elif precio_entrada_env is not None and precio_entrada_env != "":
        p_in = float(precio_entrada_env)
        origen_in = "env:NVIDIA_PRECIO_ENTRADA_POR_MTOK"
    else:
        p_in = NVIDIA_PRECIO_ENTRADA_POR_MTOK
        origen_in = "SUPUESTO"
    if precio_salida_por_mtok is not None:
        p_out = float(precio_salida_por_mtok)
        origen_out = "argumento"
    elif precio_salida_env is not None and precio_salida_env != "":
        p_out = float(precio_salida_env)
        origen_out = "env:NVIDIA_PRECIO_SALIDA_POR_MTOK"
    else:
        p_out = NVIDIA_PRECIO_SALIDA_POR_MTOK
        origen_out = "SUPUESTO"
    precios_supuesto = (origen_in == "SUPUESTO" or origen_out == "SUPUESTO")
    precio_origen = f"entrada={origen_in}; salida={origen_out}"

    # Tokens medidos (si hay `decisiones` LLM).
    filas_norm = [f for f in normalizar_filas(filas) if f.paso == PASO_ANALISIS_LLM]
    e_med = s_med = 0
    for f in filas_norm:
        e_med += f.tokens_entrada
        s_med += f.tokens_salida
    llamadas_medidas = len(filas_norm)
    t_e_medido = (e_med / llamadas_medidas) if llamadas_medidas else None
    t_s_medido = (s_med / llamadas_medidas) if llamadas_medidas else None
    notas_medidas = len({f.correlation_id for f in filas_norm}) or None
    costo_medido_total = sum(f.costo_usd for f in filas_norm) if filas_norm else None

    eventos_escalado = float(notas_proyectadas) * float(proporcion_escalado)
    llamadas_totales = eventos_escalado * float(llamadas_por_nota_escalada)
    total_e = llamadas_totales * float(tokens_entrada_por_llamada)
    total_s = llamadas_totales * float(tokens_salida_por_llamada)
    costo = (total_e / 1_000_000) * p_in + (total_s / 1_000_000) * p_out
    costo_por_nota = costo / notas_proyectadas if notas_proyectadas else 0.0
    ordenes = ordenes_medidas if ordenes_medidas is not None else None
    # costo por orden ≈ solo eventos Escalado generan orden (Escalado→orden).
    costo_por_orden = (costo / eventos_escalado) if eventos_escalado else None

    notas_txt = [
        "SUPUESTO: tokens_entrada=330 y tokens_salida=70 por llamada.",
        "proporcion_escalado=16/84 (16 eventos Escalado de 84, corridas del corrector).",
        "Precios NVIDIA por millón de tokens: variable de entorno; default inventado SUPUESTO; NO medido contra la API real.",
    ]
    if not filas_norm:
        notas_txt.append("Sin filas `decisiones` LLM medidas; proyección 100% SUPUESTO sobre supuestos.")

    return ProyeccionPresupuesto(
        notas_proyectadas=int(notas_proyectadas),
        proporcion_escalado=float(proporcion_escalado),
        eventos_escalado=eventos_escalado,
        llamadas_por_nota_escalada=float(llamadas_por_nota_escalada),
        llamadas_totales=llamadas_totales,
        tokens_entrada_por_llamada=float(tokens_entrada_por_llamada),
        tokens_salida_por_llamada=float(tokens_salida_por_llamada),
        tokens_entrada_totales=total_e,
        tokens_salida_totales=total_s,
        tokens_totales=total_e + total_s,
        precio_entrada_por_mtok=p_in,
        precio_salida_por_mtok=p_out,
        costo_total_usd=costo,
        costo_por_nota_usd=costo_por_nota,
        costo_por_orden_usd=costo_por_orden,
        tokens_supuesto=True,
        precios_supuesto=precios_supuesto,
        proporcion_medida=True,
        precio_origen=precio_origen,
        notas=tuple(notas_txt),
        tokens_entrada_medidos_por_llamada=(round(t_e_medido, 2) if t_e_medido is not None else None),
        tokens_salida_medidos_por_llamada=(round(t_s_medido, 2) if t_s_medido is not None else None),
        costo_medido_total_usd=(round(costo_medido_total, 8) if costo_medido_total is not None else None),
        notas_medidas=notas_medidas,
    )


def _md_tabla(encabezados: list[str], filas: list[list[Any]]) -> str:
    lineas = ["| " + " | ".join(encabezados) + " |", "|" + "|".join(["---"] * len(encabezados)) + "|"]
    for fila in filas:
        lineas.append("| " + " | ".join(str(c) for c in fila) + " |")
    return "\n".join(lineas)


def markdown_costos(proyeccion: ProyeccionPresupuesto, tokens_tarea: list[TokensTarea]) -> str:
    """Tabla markdown: proyección + tokens por tarea + MEDIDO/SUPUESTO."""
    p = proyeccion.json()
    estado_tokens = "SUPUESTO"
    estado_precios = "SUPUESTO" if proyeccion.precios_supuesto else "MEDIDO"
    proy_tabla = _md_tabla(
        ["Métrica", "Valor", "MEDIDO/SUPUESTO"],
        [
            ["notas proyectadas", p["notas_proyectadas"], "SUPUESTO"],
            ["proporción Escalado", p["proporcion_escalado"], "MEDIDO (16/84 corrector)"],
            ["eventos Escalado", p["eventos_escalado"], "derivado"],
            ["llamadas totales", p["llamadas_totales"], "derivado"],
            ["tokens entrada/llamada", p["tokens_entrada_por_llamada"], estado_tokens],
            ["tokens salida/llamada", p["tokens_salida_por_llamada"], estado_tokens],
            ["tokens entrada totales", p["tokens_entrada_totales"], "derivado"],
            ["tokens salida totales", p["tokens_salida_totales"], "derivado"],
            ["tokens totales", p["tokens_totales"], "derivado"],
            ["precio entrada /1M tok", p["precio_entrada_por_mtok"], estado_precios],
            ["precio salida /1M tok", p["precio_salida_por_mtok"], estado_precios],
            ["costo total USD", p["costo_total_usd"], "derivado/SUPUESTO"],
            ["costo por nota USD", p["costo_por_nota_usd"], "derivado/SUPUESTO"],
            ["costo por orden USD", p["costo_por_orden_usd"], "derivado/SUPUESTO"],
            ["tokens medidos entrada/llamada", p["tokens_entrada_medidos_por_llamada"] or "no medido", "MEDIDO" if p["tokens_entrada_medidos_por_llamada"] is not None else "no medido"],
            ["tokens medidos salida/llamada", p["tokens_salida_medidos_por_llamada"] or "no medido", "MEDIDO" if p["tokens_salida_medidos_por_llamada"] is not None else "no medido"],
            ["costo medido total USD", p["costo_medido_total_usd"] if p["costo_medido_total_usd"] is not None else "no medido", "MEDIDO" if p["costo_medido_total_usd"] is not None else "no medido"],
        ],
    )
    tarea_tabla = _md_tabla(
        ["tarea", "llamadas", "tokens", "tokens entrada", "tokens salida", "costo USD", "MEDIDO/SUPUESTO"],
        [[t.tarea, t.llamadas, t.tokens, t.tokens_entrada, t.tokens_salida, round(t.costo_usd, 8), "MEDIDO"] for t in tokens_tarea]
        or [["(sin datos `decisiones`)", 0, 0, 0, 0, 0, "no medido"]],
    )
    notas = "\n".join(f"- {n}" for n in proyeccion.notas)
    return f"## Proyección presupuesto ({p['notas_proyectadas']} notas)\n\n{proy_tabla}\n\n## Tokens por tarea\n\n{tarea_tabla}\n\n{notas}\n"


def json_costos(proyeccion: ProyeccionPresupuesto, tokens_tarea: list[TokensTarea]) -> str:
    return json.dumps(
        {"proyeccion": proyeccion.json(), "tokens_por_tarea": [t.json() for t in tokens_tarea]},
        ensure_ascii=False, indent=2, sort_keys=True,
    )
