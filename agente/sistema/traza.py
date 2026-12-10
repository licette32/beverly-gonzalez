from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .logs import sanitizar
from .repositorio_decisiones import _argumentos_seguros

ORDEN_KEYS = {"orden_id", "order_id", "id_orden"}
EVENTO_KEYS = {
    "evento_id",
    "event_id",
    "evento_ids",
    "event_ids",
    "nota_ids",
    "nota_id",
    "mensaje_id",
}
CIERRE_KEYS = {"cierre_id", "closure_id", "nota_cierre_id", "id_cierre"}
CIERRE_PASOS = {
    "registrar_cierre",
    "aplicar_cierre",
    "cierre",
    "cerrar",
    "certificar",
    "observar",
    "cierre_procesado",
    "cierre_recibido",
}


def _ids(valor: Any) -> set[str]:
    if isinstance(valor, str):
        return {valor} if valor else set()
    if isinstance(valor, Sequence) and not isinstance(valor, (str, bytes)):
        salida = set()
        for item in valor:
            if isinstance(item, str) and item:
                salida.add(item)
        return salida
    return set()


def _escanear(
    valor: Any,
    *,
    ordenes: set[str],
    eventos: set[str],
    cierres: set[str],
) -> None:
    if isinstance(valor, Mapping):
        for clave, item in valor.items():
            normal = str(clave).lower()
            if normal in ORDEN_KEYS:
                ordenes.update(_ids(item))
            if normal in EVENTO_KEYS:
                eventos.update(_ids(item))
            if normal in CIERRE_KEYS:
                cierres.update(_ids(item))
            _escanear(item, ordenes=ordenes, eventos=eventos, cierres=cierres)
    elif isinstance(valor, Sequence) and not isinstance(valor, (str, bytes)):
        for item in valor:
            _escanear(item, ordenes=ordenes, eventos=eventos, cierres=cierres)


def _paso_salida(decision: Any) -> dict[str, Any]:
    return {
        "id": decision.id,
        "correlation_id": decision.correlation_id,
        "paso": decision.paso,
        "modelo": decision.modelo,
        "herramienta": decision.herramienta,
        "argumentos": _argumentos_seguros(dict(decision.argumentos or {})),
        "tokens": decision.tokens,
        "costo_usd": decision.costo_usd,
        "duracion_ms": decision.duracion_ms,
        "creado_ts": decision.creado_ts.isoformat()
        if hasattr(decision.creado_ts, "isoformat")
        else str(decision.creado_ts),
    }


def reconstruir_traza(correlation_id: str, registro: Any) -> dict[str, Any]:
    correlation_id = str(correlation_id or "")
    try:
        decisiones = list(registro.listar(correlation_id)) if registro is not None else []
    except Exception:
        return {
            "correlation_id": sanitizar(correlation_id),
            "evento": {"id": correlation_id},
            "orden": None,
            "cierre": None,
            "evento_ids": [correlation_id] if correlation_id else [],
            "orden_ids": [],
            "cierre_ids": [],
            "pasos": [],
            "error": "no se pudo leer RegistroDecisiones",
        }

    ordenes: set[str] = set()
    eventos: set[str] = {correlation_id} if correlation_id else set()
    cierres: set[str] = set()
    for decision in decisiones:
        try:
            eventos.add(decision.correlation_id)
            argumentos = dict(decision.argumentos or {})
            _escanear(argumentos, ordenes=ordenes, eventos=eventos, cierres=cierres)
            if decision.paso in CIERRE_PASOS:
                cierres.update(_ids(argumentos.get("nota_id")))
                cierres.update(_ids(argumentos.get("cierre_id")))
            if decision.paso in {"republicar_aprobada", "publicar_orden"}:
                eventos.update(_ids(argumentos.get("evento_ids")))
        except Exception:
            pass

    orden_id = sorted(ordenes)[0] if ordenes else None
    cierre_id = sorted(cierres)[0] if cierres else None
    pasos = sorted(
        (_paso_salida(decision) for decision in decisiones),
        key=lambda paso: paso["creado_ts"],
    )
    return {
        "correlation_id": sanitizar(correlation_id),
        "evento": {"id": correlation_id},
        "orden": (
            {"id": orden_id}
            | next(
                (
                    {
                        "estado": (decision.argumentos or {}).get("estado"),
                        "equipo": (decision.argumentos or {}).get("equipo"),
                    }
                    for decision in decisiones
                    if (decision.argumentos or {}).get("orden_id") == orden_id
                ),
                {},
            )
            if orden_id
            else None
        ),
        "cierre": {"id": cierre_id} if cierre_id else None,
        "evento_ids": sorted(eventos),
        "orden_ids": sorted(ordenes),
        "cierre_ids": sorted(cierres),
        "pasos": pasos,
    }
