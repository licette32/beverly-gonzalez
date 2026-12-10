"""Configuración versionada de modelos LLM.

Única fuente de verdad para nombre, tag, nivel y opciones de generación.
No contiene endpoints ni claves: eso sigue en variables de entorno.
Cada opción incluye su razón en ``razones``.
"""

from __future__ import annotations

from typing import Any

MODELOS_VERSION = 1

MODELOS: dict[str, dict[str, Any]] = {
    "local": {
        "nombre": "qwen2.5:1.5b",
        "tag": "qwen2.5:1.5b",
        "nivel": 1,
        "options": {
            "temperature": 0,
            "seed": 42,
            "num_ctx": 2048,
            "num_predict": 1024,
            "num_thread": 2,
            "keep_alive": -1,
        },
        "razones": {
            "temperature": "Clasificación determinista: no se busca creatividad.",
            "seed": "Semilla fija para reproducibilidad; el proveedor puede ignorarla.",
            "num_ctx": "Prompt típico (330 tokens SUPUESTO) + 1024 de salida = 1354; 2048 deja margen.",
            "num_predict": "Igual a LLM_MAX_TOKENS_POR_LLAMADA para evitar JSON incompleto.",
            "num_thread": "Hardware de 2 núcleos; no saturar el host.",
            "keep_alive": "Igual al precalentamiento (-1); mantiene el modelo cargado.",
        },
    },
    "nube": {
        "nombre": "nemotron-3.5-lightning-30b-a3b",
        "tag": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nivel": 2,
        "options": {
            "temperature": 0,
            "seed": 42,
            "max_tokens": 1024,
        },
        "razones": {
            "temperature": "Misma tarea determinista que el nivel local.",
            "seed": "Reproducibilidad; el endpoint puede ignorarla.",
            "max_tokens": "Mismo tope por llamada que el nivel local; acota el costo.",
        },
    },
}

MODELO_LOCAL_DEFECTO = str(MODELOS["local"]["tag"])
MODELO_NUBE_DEFECTO = str(MODELOS["nube"]["tag"])
OPCIONES_LOCAL_DEFECTO: dict[str, Any] = dict(MODELOS["local"]["options"])
OPCIONES_NUBE_DEFECTO: dict[str, Any] = dict(MODELOS["nube"]["options"])

PERFILES_MODELOS: dict[str, dict[str, Any]] = {
    modelo: {
        "modelo": modelo,
        "tag": modelo,
        "timeout_s": 120.0,
        "nivel1_timeout_s": 5.0,
        "num_ctx": 2048,
        "soporta_json_schema": None,
        "json_schema_medido": False,
        "medido": False,
    }
    for modelo in (
        "ministral-3:3b",
        "qwen3.5:2b",
        "qwen3.5:4b",
        "qwen3.5:9b",
        "gemma4:e2b",
        "gemma3:1b",
        "qwen2.5:1.5b",
    )
}

PERFILES = PERFILES_MODELOS
MODELOS_LOCALES_CONTRATO = tuple(PERFILES_MODELOS)


def perfil_modelo(modelo: str) -> dict[str, Any]:
    perfil = PERFILES_MODELOS.get(modelo)
    if perfil is not None:
        return dict(perfil)
    return {
        "modelo": modelo,
        "tag": modelo,
        "timeout_s": 120.0,
        "nivel1_timeout_s": 5.0,
        "num_ctx": 2048,
        "soporta_json_schema": None,
        "json_schema_medido": False,
        "medido": False,
    }


def modelo_de_nivel(nivel: int) -> dict[str, Any]:
    for modelo in MODELOS.values():
        if int(modelo["nivel"]) == int(nivel):
            return modelo
    raise ValueError(f"nivel de modelo desconocido: {nivel}")


def opciones_de_nivel(nivel: int) -> dict[str, Any]:
    return dict(modelo_de_nivel(nivel)["options"])
