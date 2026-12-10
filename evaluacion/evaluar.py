from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import costos, retrieval_eval, verdad

RAIZ = Path(__file__).resolve().parents[1]
RESULTADOS = Path(__file__).resolve().parent / "resultados"
SALIDA_DEFECTO = RESULTADOS / "evaluacion_final.json"

CAMPOS_PARTE = ("equipo", "variable", "valor", "unidad")


def _pct(aciertos: int, total: int) -> float | None:
    return round(aciertos / total * 100, 1) if total else None


def _aciertos_parte(resultado: dict[str, Any]) -> dict[str, float | None]:
    campos = resultado.get("campos") or {}
    salida: dict[str, float | None] = {}
    for campo in CAMPOS_PARTE:
        aciertos, total = campos.get(campo, [0, 0])
        salida[campo] = _pct(int(aciertos or 0), int(total or 0))
    return salida


def _aciertos_retrieval(resultado: dict[str, Any]) -> dict[str, float | None]:
    total = resultado.get("total") if isinstance(resultado.get("total"), dict) else resultado
    hit = total.get("hit@5", resultado.get("hit@5")) if isinstance(total, dict) else None
    recall = total.get("recall@5", resultado.get("recall@5")) if isinstance(total, dict) else None
    return {"hit@5": hit, "recall@5": recall}


def _corrida_verdad_reducida() -> dict[str, Any]:
    nota_id = "REDUCIDA-1"
    item = {
        "tag": "B-101",
        "variable": "presion_descarga",
        "valor": 112,
        "unidad": "kg/cm2",
    }
    return {
        "verdad": [
            {
                "nota_id": nota_id,
                "items": [item],
                "ambiguedades": [],
            }
        ],
        "registro": [
            {
                "topico": "sistema/tablet",
                "valido": True,
                "payload": {
                    "nota_ids": [nota_id],
                    "pantalla": {"filas": [item]},
                },
            }
        ],
    }


def _resultado(
    *,
    reducida: bool,
    verdad_resultado: dict[str, Any],
    retrieval_resultado: dict[str, Any],
    costo_resultado: dict[str, Any],
    latencia: dict[str, Any],
    fuentes: dict[str, Any],
) -> dict[str, Any]:
    return {
        "reducida": reducida,
        "aciertos": {
            "parte": _aciertos_parte(verdad_resultado),
            "retrieval": _aciertos_retrieval(retrieval_resultado),
        },
        "costo": costo_resultado,
        "latencia": latencia,
        "verdad": verdad_resultado,
        "retrieval": retrieval_resultado,
        "costos": costo_resultado,
        "fuentes": fuentes,
    }


def _ejecutar_verdad_reducida() -> tuple[dict[str, Any], float]:
    inicio = time.perf_counter()
    resultado = verdad.evaluar(_corrida_verdad_reducida())
    return resultado, (time.perf_counter() - inicio) * 1000


def _ejecutar_retrieval_reducida() -> tuple[dict[str, Any], float]:
    inicio = time.perf_counter()
    resultado = retrieval_eval.evaluar_reducida()
    return resultado, (time.perf_counter() - inicio) * 1000


def _ejecutar_costos_reducida() -> tuple[dict[str, Any], float]:
    inicio = time.perf_counter()
    presupuesto = costos.proyectar_presupuesto([], notas_proyectadas=1).json()
    por_tarea: list[dict[str, Any]] = []
    resultado = {"presupuesto": presupuesto, "por_tarea": por_tarea, "medido": False}
    return resultado, (time.perf_counter() - inicio) * 1000


def evaluar_reducida() -> dict[str, Any]:
    inicio_total = time.perf_counter()
    verdad_resultado, verdad_ms = _ejecutar_verdad_reducida()
    retrieval_resultado, retrieval_ms = _ejecutar_retrieval_reducida()
    costo_resultado, costos_ms = _ejecutar_costos_reducida()
    total_ms = (time.perf_counter() - inicio_total) * 1000
    return _resultado(
        reducida=True,
        verdad_resultado=verdad_resultado,
        retrieval_resultado=retrieval_resultado,
        costo_resultado=costo_resultado,
        latencia={
            "total_ms": round(total_ms, 3),
            "verdad_ms": round(verdad_ms, 3),
            "retrieval_ms": round(retrieval_ms, 3),
            "costos_ms": round(costos_ms, 3),
        },
        fuentes={
            "datos_planta": False,
            "verdad": "sintetico reducido",
            "retrieval": "sintetico reducido sin corpus",
            "costos": "proyeccion sin filas medidas",
        },
    )


def _ejecutar_verdad_completa() -> tuple[dict[str, Any], float]:
    inicio = time.perf_counter()
    ruta = os.environ.get("EVALUACION_CORRIDA") or os.environ.get("CORRIDA")
    if not ruta:
        resultado = {
            "campos": {campo: [0, 0] for campo in CAMPOS_PARTE},
            "fallos": [],
            "sin_borrador": [],
            "preguntaron": {},
            "con_ambiguedad": {},
            "estado": "no medido",
        }
        return resultado, (time.perf_counter() - inicio) * 1000
    corrida = verdad.cargar(ruta)
    resultado = verdad.evaluar(corrida)
    return resultado, (time.perf_counter() - inicio) * 1000


def _ejecutar_retrieval_completa() -> tuple[dict[str, Any], float]:
    inicio = time.perf_counter()
    curso = Path(
        os.environ.get("PLANTA_CURSO")
        or os.environ.get("EVALUACION_CURSO")
        or RAIZ.parent / "novit-curso" / "academia2026-tp"
    ).resolve()
    api = os.environ.get("PLANTA_API", "http://localhost:8100")
    salida_retrieval = RESULTADOS / "retrieval.json"
    argv_anterior = sys.argv
    sys.argv = [
        "retrieval_eval.py",
        "--curso",
        str(curso),
        "--api",
        api,
    ]
    try:
        retrieval_eval.main()
    finally:
        sys.argv = argv_anterior
    if salida_retrieval.exists():
        resultado = json.loads(salida_retrieval.read_text(encoding="utf-8"))
    else:
        resultado = {"hit@5": None, "recall@5": None, "estado": "no medido"}
    return resultado, (time.perf_counter() - inicio) * 1000


def _ejecutar_costos_completos() -> tuple[dict[str, Any], float]:
    inicio = time.perf_counter()
    dsn = os.environ.get("POSTGRES_DSN", "")
    filas = costos.cargar_decisiones_postgres(dsn) if dsn else []
    presupuesto = costos.proyectar_presupuesto(filas).json()
    por_tarea = [t.json() for t in costos.tokens_por_tarea(filas)]
    por_nota = [c.json() for c in costos.costo_por_nota(filas)]
    por_orden = [c.json() for c in costos.costo_por_orden(filas)]
    resultado = {
        "presupuesto": presupuesto,
        "por_tarea": por_tarea,
        "por_nota": por_nota,
        "por_orden": por_orden,
        "medido": bool(filas),
    }
    return resultado, (time.perf_counter() - inicio) * 1000


def evaluar_completa() -> dict[str, Any]:
    inicio_total = time.perf_counter()
    verdad_resultado, verdad_ms = _ejecutar_verdad_completa()
    retrieval_resultado, retrieval_ms = _ejecutar_retrieval_completa()
    costo_resultado, costos_ms = _ejecutar_costos_completos()
    total_ms = (time.perf_counter() - inicio_total) * 1000
    return _resultado(
        reducida=False,
        verdad_resultado=verdad_resultado,
        retrieval_resultado=retrieval_resultado,
        costo_resultado=costo_resultado,
        latencia={
            "total_ms": round(total_ms, 3),
            "verdad_ms": round(verdad_ms, 3),
            "retrieval_ms": round(retrieval_ms, 3),
            "costos_ms": round(costos_ms, 3),
        },
        fuentes={
            "corrida": os.environ.get("EVALUACION_CORRIDA") or os.environ.get("CORRIDA"),
            "curso": os.environ.get("PLANTA_CURSO") or os.environ.get("EVALUACION_CURSO"),
            "postgres": bool(os.environ.get("POSTGRES_DSN")),
            "retrieval_json": str(RESULTADOS / "retrieval.json"),
        },
    )


def ejecutar(reducida: bool = False) -> dict[str, Any]:
    return evaluar_reducida() if reducida else evaluar_completa()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluación unificada")
    parser.add_argument("--reducida", action="store_true")
    parser.add_argument("--salida", type=Path, default=SALIDA_DEFECTO)
    args = parser.parse_args(argv)
    resultado = ejecutar(reducida=args.reducida)
    salida = args.salida
    salida.parent.mkdir(parents=True, exist_ok=True)
    salida.write_text(
        json.dumps(resultado, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    resumen = {
        "salida": str(salida),
        "aciertos": resultado["aciertos"],
        "costo": resultado["costo"],
        "latencia": resultado["latencia"],
    }
    print(json.dumps(resumen, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
