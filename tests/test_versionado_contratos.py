from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from sistema.prompts import (
    MANIFEST_PATH,
    PROMPTS_DIR,
    cargar_prompt,
    prompt_sha256,
    sha256_contenido,
    validar_cambio_prompt,
    validar_semver,
)


def test_prompt_content_hash_matches_versioned_manifest() -> None:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    for nombre, spec in manifest.items():
        contenido = (PROMPTS_DIR / spec["file"]).read_text(encoding="utf-8")
        real = sha256_contenido(contenido)
        print(nombre, real)
        assert validar_semver(spec["version"])
        assert spec["sha256"] == real
        assert cargar_prompt(nombre) == contenido
        assert prompt_sha256(nombre) == real


def test_llm_decisions_include_prompt_version_and_real_hashes() -> None:
    from sistema.llm import PASO_ANALISIS_LLM, PROMPT_SHA256, PROMPT_VERSION, AnalizadorLLM
    from sistema.repositorio_decisiones import RegistroDecisionesMemoria
    from test_llm_grafo import CAUSAS, EVIDENCIA, EVENTO, ClienteFalso
    from test_llm_niveles import ANTECEDENTE

    registro = RegistroDecisionesMemoria()
    analizador = AnalizadorLLM(
        habilitado=True,
        base_url="http://localhost:11434",
        modelo="qwen2.5:1.5b",
        nube_base_url="",
        agrafo=False,
        registro=registro,
        cliente=ClienteFalso(),
    )
    analizador.analizar(
        evento=EVENTO,
        evidencia=EVIDENCIA,
        historial=[ANTECEDENTE],
        causas=CAUSAS,
        registro=registro,
    )
    decisiones_llm = [
        decision
        for decision in registro.listar("E-1")
        if decision.paso == PASO_ANALISIS_LLM
    ]
    assert decisiones_llm
    for decision in decisiones_llm:
        assert decision.argumentos["prompt_version"] == PROMPT_VERSION
        assert decision.argumentos["prompt_version"] == "1.0.0"
        assert decision.argumentos["prompt_content_sha256"] == PROMPT_SHA256
        if decision.argumentos.get("modelo_recibio_texto"):
            prompt_sha256 = decision.argumentos["prompt_sha256"]
            assert isinstance(prompt_sha256, str)
            assert len(prompt_sha256) == 64
            int(prompt_sha256, 16)


def test_prompt_content_change_requires_version_bump() -> None:
    contenido_anterior = "prompt original"
    contenido_actual = "prompt cambiado"
    version_anterior = "1.0.0"
    validar_cambio_prompt(
        contenido_anterior=contenido_anterior,
        version_anterior=version_anterior,
        contenido_actual=contenido_anterior,
        version_actual=version_anterior,
    )
    validar_cambio_prompt(
        contenido_anterior=contenido_anterior,
        version_anterior=version_anterior,
        contenido_actual=contenido_actual,
        version_actual="1.0.1",
    )
    with pytest.raises(ValueError, match="sin subir versión"):
        validar_cambio_prompt(
            contenido_anterior=contenido_anterior,
            version_anterior=version_anterior,
            contenido_actual=contenido_actual,
            version_actual=version_anterior,
        )
    with pytest.raises(ValueError, match="no es superior"):
        validar_cambio_prompt(
            contenido_anterior=contenido_anterior,
            version_anterior=version_anterior,
            contenido_actual=contenido_actual,
            version_actual="0.9.0",
        )


def test_prompt_content_changes_require_version_bump_against_repo_base() -> None:
    repo = Path(__file__).resolve().parents[1]
    manifest_rel = "agente/prompts/manifest.json"
    proc = subprocess.run(
        ["git", "show", f"HEAD:{manifest_rel}"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return
    anterior_manifest = json.loads(proc.stdout.decode("utf-8"))
    actual_manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    for nombre, actual in actual_manifest.items():
        anterior = anterior_manifest.get(nombre)
        if not anterior:
            continue
        prompt_rel = f"agente/prompts/{actual['file']}"
        proc_prompt = subprocess.run(
            ["git", "show", f"HEAD:{prompt_rel}"],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        if proc_prompt.returncode != 0:
            continue
        contenido_anterior = proc_prompt.stdout.decode("utf-8")
        contenido_actual = (repo / prompt_rel).read_text(encoding="utf-8")
        validar_cambio_prompt(
            contenido_anterior=contenido_anterior,
            version_anterior=anterior.get("version"),
            contenido_actual=contenido_actual,
            version_actual=actual["version"],
        )
        if contenido_anterior != contenido_actual:
            assert actual["sha256"] == sha256_contenido(contenido_actual)
