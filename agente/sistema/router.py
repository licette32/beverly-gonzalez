"""Router determinista de nivel de consulta (nivel 0/1/2).

Función pura, sin I/O. El nivel lo decide código determinista, nunca un modelo.
Solo se consulta un LLM si hay información nueva que las reglas no pueden leer.
Alerta de seguridad, parte, reglas de aprobación y cierre NUNCA pasan por aquí.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .seguridad import normalizar

Nivel = Literal[0, 1, 2]

# Códigos de causa de lista fija (causas.py: FALLAS + inspecciones).
CodigoFalla = Literal[
    "F01", "F02", "F03", "F04", "F05", "F06", "F07", "F08", "F09", "F10",
    "I-VIB", "I-VAL",
]
CODIGOS_FALLA: tuple[str, ...] = (
    "F01", "F02", "F03", "F04", "F05", "F06", "F07", "F08", "F09", "F10",
    "I-VIB", "I-VAL",
)

# Primero determinista por defecto cuando no hay candidatas.
SIN_CANDIDATA = ""

# Señales de solo vibración sin información adicional -> nivel 0 (ej. I-VIB).
SOLO_VIBRACION = frozenset({"vibracion", "vibracion_sube", "vibracion_sin_cambio"})

# Frase fija cuando hay discrepancia y no se puede confirmar con nube.
MOTIVO_REVISION_HUMANA = "REVISION_HUMANA_DISCREPANCIA"

# Campos que pueden contener texto libre no resuelto por reglas.
# NO incluye firmas (evidencia), descripciones fijas ni ids de antecedentes.
_CAMPOS_TEXTO_LIBRE = (
    "observacion", "observaciones", "texto", "comentario",
    "nota", "notas", "aviso", "trabajo_realizado", "detalle",
)


@dataclass(frozen=True)
class Presupuesto:
    """Presupuesto restante y resultado del nivel 1 (dato, no I/O).

    Nivel 1 condiciones se reflejan aquí para que la función siga siendo pura:
    `nivel_de_consulta` se puede volver a invocar tras correr el nivel 1.
    """

    llm_habilitado: bool = False
    restante_s: float = 0.0
    llamadas_restantes: int = 0
    tokens_restantes: int = 0
    nube_disponible: bool = True
    # Resultado del nivel 1 (se llena al re-invocar para evaluar nivel 2).
    nivel1_primero: str | None = None
    nivel1_fallo: bool = False
    nivel1_excedio_tiempo: bool = False
    determinista_primero: str | None = None
    hay_fotos: bool = False

    def hay_presupuesto(self) -> bool:
        return (
            self.restante_s > 0.0
            and self.llamadas_restantes > 0
            and self.tokens_restantes > 0
        )


def _candidatas_codigos(candidatas: Sequence[Any]) -> list[str]:
    codigos: list[str] = []
    for candidata in candidatas:
        if isinstance(candidata, str):
            codigo = candidata
        elif isinstance(candidata, Mapping):
            codigo = str(candidata.get("codigo_falla") or candidata.get("codigo") or "")
        else:
            codigo = str(getattr(candidata, "codigo_falla", "") or getattr(candidata, "codigo", ""))
        codigo = codigo.strip()
        if codigo:
            codigos.append(codigo)
    return codigos


def _orden_determinista(candidatas: Sequence[Any]) -> list[str]:
    """Candidatas ya ordenadas por el determinista; preserva orden y dedup."""
    return list(dict.fromkeys(_candidatas_codigos(candidatas)))


def _extraer_texto(valor: Any, salida: list[str]) -> None:
    if valor is None:
        return
    if isinstance(valor, str):
        texto = valor.strip()
        if texto:
            salida.append(texto)
        return
    if isinstance(valor, Mapping):
        for clave, item in valor.items():
            if str(clave) in _CAMPOS_TEXTO_LIBRE or str(clave) == "partes":
                _extraer_texto(item, salida)
        return
    if isinstance(valor, (list, tuple, set)):
        for item in valor:
            _extraer_texto(item, salida)
        return
    # Objeto con atributos (ItemParte, AntecedenteOrden, EvidenciaEquipo, ...).
    for campo in _CAMPOS_TEXTO_LIBRE:
        atributo = getattr(valor, campo, None)
        if atributo is not None and atributo is not valor:
            _extraer_texto(atributo, salida)
    partes = getattr(valor, "partes", None)
    if partes:
        _extraer_texto(partes, salida)


def texto_libre_sin_resolver(evidencia: Any, antecedentes: Sequence[Any]) -> str:
    """Texto libre no resuelto por reglas: observaciones + antecedentes."""
    salida: list[str] = []
    _extraer_texto(evidencia, salida)
    _extraer_texto(list(antecedentes), salida)
    return " \n ".join(dict.fromkeys(salida))


def _tiene_fotos(evidencia: Any) -> bool:
    if evidencia is None:
        return False
    if isinstance(evidencia, Mapping):
        fotos = evidencia.get("fotos") or evidencia.get("fotos_pendientes_de_analisis")
        if fotos:
            return True
    elif bool(
        getattr(evidencia, "fotos", None)
        or getattr(evidencia, "fotos_pendientes_de_analisis", None)
    ):
        return True
    # Fotos en partes embebidas (FilaParte/ItemParte no las tienen; dato extra).
    partes = evidencia.get("partes") if isinstance(evidencia, Mapping) else getattr(evidencia, "partes", None)
    for parte in partes or []:
        if (parte.get("fotos") if isinstance(parte, Mapping) else getattr(parte, "fotos", None)):
            return True
    return False


def _solo_vibracion(codigos: Sequence[str], evidencia: Any, texto_libre: str) -> bool:
    """Ambigüedad solo por vibración sin información adicional -> nivel 0."""
    firmas: list[str] = []
    if isinstance(evidencia, Mapping):
        firmas = [str(x) for x in (evidencia.get("firmas") or [])]
    else:
        firmas = [str(x) for x in getattr(evidencia, "firmas", []) or []]
    señales = {normalizar(f).replace(" ", "_") for f in firmas}
    if texto_libre.strip():
        return False
    # I-VIB (inspección por vibración) sin información extra.
    if set(codigos) <= {"I-VIB"} or "i-vib" in {c.lower() for c in codigos}:
        return True
    return bool(señales) and señales <= SOLO_VIBRACION


def nivel_de_consulta(
    candidatas: Sequence[Any],
    evidencia: Any,
    antecedentes: Sequence[Any],
    enlace_ok: bool,
    presupuesto: Presupuesto,
) -> Nivel:
    """Decide el nivel de consulta. Función pura, sin I/O.

    Nivel 0: candidato único o con evidencia que lo separa; o ambigüedad sin
        información adicional (p. ej. solo vibración -> I-VIB). Por defecto.
    Nivel 1 (local): ambigüedad + texto libre sin resolver + LLM_HABILITADO.
    Nivel 2 (nube): (nivel 1 propone primero distinto del determinista, o nivel
        1 falla, o nivel 1 excede su tiempo, o hay fotos) + enlace_ok + presupuesto.

    Sin nube ante discrepancia: no se asciende; el llamador conserva el
    determinista y manda la orden a revisión humana con motivo. No se adivina.
    """
    orden = _orden_determinista(candidatas)
    texto_libre = texto_libre_sin_resolver(evidencia, antecedentes)
    hay_fotos = _tiene_fotos(evidencia) or presupuesto.hay_fotos
    presupuesto_ok = presupuesto.hay_presupuesto() and presupuesto.nube_disponible

    # Ambigüedad: más de una candidata y ninguna la separa deterministamente.
    ambiguo = len(orden) > 1
    # "hay candidato único o con evidencia que lo separa": no ambiguo.
    determinista_primero = presupuesto.determinista_primero or (orden[0] if orden else None)

    # --- Nivel 2 (nube) ---------------------------------------------------
    nivel1_primero = presupuesto.nivel1_primero
    discrepancia = (
        nivel1_primero is not None
        and determinista_primero is not None
        and nivel1_primero.strip() != (determinista_primero or "").strip()
    )
    escalar_nivel2 = (
        discrepancia
        or presupuesto.nivel1_fallo
        or presupuesto.nivel1_excedio_tiempo
        or hay_fotos
    )
    if escalar_nivel2 and bool(enlace_ok) and presupuesto_ok:
        return 2

    # --- Nivel 1 (local) --------------------------------------------------
    # Solo si hay ambigüedad Y texto libre sin resolver Y LLM_HABILITADO.
    nivel1_ya_corrio = nivel1_primero is not None or presupuesto.nivel1_fallo
    if (
        ambiguo
        and texto_libre.strip()
        and presupuesto.llm_habilitado
        and not nivel1_ya_corrio
        and presupuesto.llamadas_restantes > 0
        and presupuesto.tokens_restantes > 0
        and presupuesto.restante_s > 0.0
        and not _solo_vibracion(orden, evidencia, texto_libre)
    ):
        return 1

    # --- Nivel 0 ----------------------------------------------------------
    return 0


def presupuesto_inicial(
    *,
    llm_habilitado: bool,
    restante_s: float,
    llamadas_restantes: int,
    tokens_restantes: int,
    nube_disponible: bool = True,
    determinista_primero: str | None = None,
) -> Presupuesto:
    return Presupuesto(
        llm_habilitado=llm_habilitado,
        restante_s=max(0.0, restante_s),
        llamadas_restantes=max(0, llamadas_restantes),
        tokens_restantes=max(0, tokens_restantes),
        nube_disponible=nube_disponible,
        determinista_primero=determinista_primero,
    )


def con_nivel1(presupuesto: Presupuesto, **cambios: Any) -> Presupuesto:
    """Copia el presupuesto anotando el resultado del nivel 1 (sigue pura)."""
    return replace(presupuesto, **cambios)
