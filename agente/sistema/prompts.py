from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"
MANIFEST_PATH = PROMPTS_DIR / "manifest.json"

SEMVER_RE = re.compile(
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
)


def sha256_contenido(contenido: str) -> str:
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def validar_semver(version: str) -> bool:
    return bool(SEMVER_RE.fullmatch(str(version)))


def _version_tuple(version: str) -> tuple[int, int, int]:
    if not validar_semver(version):
        raise ValueError(f"versión semver inválida: {version!r}")
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)


def _manifest() -> dict[str, dict[str, Any]]:
    with MANIFEST_PATH.open(encoding="utf-8") as f:
        datos = json.load(f)
    if not isinstance(datos, dict):
        raise ValueError("manifest de prompts inválido")
    return datos


def especificacion_prompt(nombre: str) -> dict[str, Any]:
    spec = _manifest().get(nombre)
    if not isinstance(spec, dict):
        raise KeyError(f"prompt desconocido: {nombre}")
    return dict(spec)


def cargar_prompt(nombre: str) -> str:
    spec = especificacion_prompt(nombre)
    version = str(spec.get("version") or "")
    esperado = str(spec.get("sha256") or "")
    archivo = str(spec.get("file") or "")
    if not validar_semver(version):
        raise ValueError(f"versión semver inválida para {nombre}: {version!r}")
    if not re.fullmatch(r"[a-f0-9]{64}", esperado):
        raise ValueError(f"sha256 inválido para {nombre}")
    ruta = PROMPTS_DIR / archivo
    contenido = ruta.read_text(encoding="utf-8")
    real = sha256_contenido(contenido)
    if real != esperado:
        raise ValueError(
            f"prompt {nombre} cambió sin actualizar sha256; versión {version}"
        )
    return contenido


def prompt_version(nombre: str) -> str:
    return str(especificacion_prompt(nombre).get("version") or "")


def prompt_sha256(nombre: str) -> str:
    contenido = cargar_prompt(nombre)
    return sha256_contenido(contenido)


def validar_cambio_prompt(
    *,
    contenido_anterior: str | None,
    version_anterior: str | None,
    contenido_actual: str,
    version_actual: str,
) -> None:
    if not validar_semver(version_actual):
        raise ValueError(f"versión semver inválida: {version_actual!r}")
    if contenido_anterior is None:
        return
    if contenido_anterior == contenido_actual:
        return
    if version_anterior == version_actual:
        raise ValueError("contenido de prompt cambió sin subir versión")
    if version_anterior is None:
        return
    if _version_tuple(version_actual) <= _version_tuple(version_anterior):
        raise ValueError("versión nueva de prompt no es superior a la anterior")
