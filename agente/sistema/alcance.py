"""Filtro determinista de alcance: solo texto de la planta llega al LLM.

Corre SOLO antes de cualquier llamada a un LLM, sobre el texto libre que iría
al modelo. NO se aplica al camino de voz/parte/alerta. Sin I/O. Si el texto no
trata de equipos, variables o procedimientos de la planta, no llega al LLM:
se responde la frase fija y se registra en `decisiones`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .causas import (
    BOMBAS,
    CAUDALIMETRO,
    FILTROS,
    FALLAS,
    INSPECCIONES,
    TANQUE,
)
from .seguridad import normalizar

# Frase fija devuelta a la tablet cuando el texto no trata de la planta.
MENSAJE_FUERA_DE_ALCANCE = "solo atiendo partes de la planta"

# Variables de proceso conocidas (planta.yaml / causas.py).
VARIABLES = frozenset(
    {
        "vibracion", "temperatura", "temperatura_aceite", "temperatura_rodamiento_ir",
        "presion_succion", "presion_descarga", "presion_descarga_local",
        "presion_diferencial", "caudal", "nivel", "nivel_aceite_visor",
        "goteo_empaquetadura", "ruido", "estado", "estado_correas", "aceite",
        "caudal_baja", "succion", "rodamiento", "empaquetadura", "correa",
        "correas", "valvula", "valvulas", "cartucho", "filtro", "filtros",
        "bomba", "bombas", "motor", "tanque", "sensor", "manometro",
    }
)

# Procedimientos / señales operativas de la planta.
PROCEDIMIENTOS = frozenset(
    {
        "inspeccion", "inspeccionar", "mantenimiento", "reparar", "reparacion",
        "cambio", "cambiar", "apretar", "ajustar", "alinear", "limpiar",
        "lubricar", "engrasar", "reemplazar", "repuesto", "orden", "parte",
        "falla", "fallando", "roto", "rota",
        "gastado", "gastada", "fuga", "escape", "goteo", "goteando",
        "alarma", "alerta", "vibracion", "ruido", "cavitacion", "zumbido",
        "chirrido", "golpeteo", "aceite", "temperatura", "caudal", "succion",
        "presion", "diferencial", "tarea", "procedimiento", "manual",
        "seguridad", "parada", "marcha", "arranca", "no arranca", "disparada",
        "tarea_codigo", "t-b", "t-f", "i-vib", "i-val",
    }
)

# Códigos de falla de la lista fija (F01..F10, I-VIB, I-VAL).
CODIGOS_FALLA = frozenset(
    [*FALLAS.keys(), *INSPECCIONES.keys()]
)

# Equipos conocidos de la planta.
EQUIPOS = frozenset(
    {
        *BOMBAS, *FILTROS, TANQUE, CAUDALIMETRO,
        "b-101", "b-102", "b-103", "f-201a", "f-201b", "f-201", "tk-301",
        "ft-401", "sim", "bomba", "filtro",
    }
)

# Patrón de etiqueta de equipo de planta (B-101, F-201A, TK-301, FT-401, I-VIB...).
_PATRON_TAG = re.compile(
    r"\b(?:B|F|FT|TK|TX|FC|I|T|H)-[A-Za-z0-9]+", re.IGNORECASE
)

# Salida Pydantic/Pydantic-schema... (aquí solo vocabulario de alcance).


def _vocabulario(vocabulario_extra: tuple[str, ...]) -> frozenset[str]:
    base = {normalizar(v) for v in (*VARIABLES, *PROCEDIMIENTOS, *EQUIPOS)}
    base |= {normalizar(c) for c in CODIGOS_FALLA}
    base |= {normalizar(v) for v in vocabulario_extra if v}
    # Firmas de causas (causas.py).
    for fila in FALLAS.values():
        base |= {normalizar(f) for f in (*fila["firma_sensores"], *fila["firma_recorrida"])}
    return frozenset(v for v in base if v)


@dataclass(frozen=True)
class ResultadoAlcance:
    en_alcance: bool
    mensaje: str
    motivo: str


def en_alcance(texto: str, vocabulario_extra: tuple[str, ...] = ()) -> bool:
    """True si el texto libre trata de equipos, variables o procedimientos."""
    if texto is None:
        return False
    limpio = texto.strip()
    if not limpio:
        return False
    normalizado = normalizar(limpio)
    if not normalizado.strip():
        return False
    vocab = _vocabulario(tuple(vocabulario_extra))
    # Palabras sueltas + bigramas.
    palabras = [p for p in normalizado.split() if p]
    tokens = set(palabras)
    tokens |= {f"{a} {b}" for a, b in zip(palabras, palabras[1:])}
    if any(token in vocab for token in tokens):
        return True
    # Coincidencia de subcadena para firmas/etiquetas compuestas.
    if any(v in normalizado for v in vocab if len(v) >= 4):
        return True
    # Etiqueta de equipo de planta.
    return bool(_PATRON_TAG.search(limpio))


def filtrar(texto_libre: str, vocabulario_extra: tuple[str, ...] = ()) -> ResultadoAlcance:
    """Aplica el filtro determinista; devuelve frase fija si está fuera de alcance."""
    if en_alcance(texto_libre, vocabulario_extra):
        return ResultadoAlcance(True, "", "")
    return ResultadoAlcance(
        False, MENSAJE_FUERA_DE_ALCANCE, "FUERA_DE_ALCANCE"
    )
