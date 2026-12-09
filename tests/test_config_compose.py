from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parents[1]
CONFIG = RAIZ / "agente" / "sistema" / "config.py"
COMPOSE = RAIZ / "docker-compose.yml"
ENV_EXAMPLE = RAIZ / ".env.example"

SCOPE_PREFIXES = ("LLM_", "VISION_")
SCOPE_EXTRA = frozenset({"LANGCHAIN_HABILITADO", "AGENTE_GRAFO"})

SECRET_PATTERNS = {
    "private_key": re.compile(r"BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY"),
    "openai_key": re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    "nvidia_key": re.compile(r"\bnvapi-[A-Za-z0-9_-]{16,}"),
    "github_key": re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}"),
    "github_pat": re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    "aws_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "bearer_token": re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}"),
}


def _config_getenv_default(nombre: str):
    arbol = ast.parse(CONFIG.read_text(encoding="utf-8"))
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        if not isinstance(nodo.func, ast.Attribute) or nodo.func.attr != "getenv":
            continue
        if not isinstance(nodo.func.value, ast.Name) or nodo.func.value.id != "os":
            continue
        if not nodo.args or not isinstance(nodo.args[0], ast.Constant):
            continue
        if nodo.args[0].value != nombre:
            continue
        if len(nodo.args) < 2:
            return None
        if isinstance(nodo.args[1], ast.Constant):
            return nodo.args[1].value
        return ast.unparse(nodo.args[1])
    return None


def _config_vars() -> set[str]:
    arbol = ast.parse(CONFIG.read_text(encoding="utf-8"))
    nombres: set[str] = set()
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        if not isinstance(nodo.func, ast.Attribute) or nodo.func.attr != "getenv":
            continue
        if not isinstance(nodo.func.value, ast.Name) or nodo.func.value.id != "os":
            continue
        if not nodo.args or not isinstance(nodo.args[0], ast.Constant):
            continue
        nombre = nodo.args[0].value
        if isinstance(nombre, str):
            nombres.add(nombre)
    return nombres


def _vars_alcance() -> set[str]:
    return {
        nombre
        for nombre in _config_vars()
        if nombre.startswith(SCOPE_PREFIXES) or nombre in SCOPE_EXTRA
    }


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def _compose_vars() -> set[str]:
    entorno = _compose()["services"]["agente"].get("environment") or {}
    return set(entorno)


def _compose_value(nombre: str) -> str:
    entorno = _compose()["services"]["agente"].get("environment") or {}
    valor = entorno.get(nombre, "")
    return str(valor)


def _env_example() -> dict[str, str]:
    valores: dict[str, str] = {}
    for linea in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if not linea.strip() or linea.lstrip().startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        valores[clave.strip()] = valor
    return valores


def _compose_default(valor: str, nombre: str) -> str | None:
    coincidencia = re.search(rf"\$\{{{re.escape(nombre)}:-(?P<default>[^}}]+)\}}", valor)
    if coincidencia:
        return coincidencia.group("default")
    return None


def test_todas_las_variables_llm_y_vision_estan_pasadas_al_contenedor():
    assert _vars_alcance() - _compose_vars() == set()


def test_env_example_documenta_todas_las_variables_llm_y_vision():
    assert _vars_alcance() - set(_env_example()) == set()


def test_defaults_llm_habilitado_false_en_config_compose_y_env_example():
    nombre = "LLM_HABILITADO"
    assert _config_getenv_default(nombre) == "false"
    assert _env_example()[nombre] == "false"
    assert _compose_default(_compose_value(nombre), nombre) == "false"
    assert _compose_value(nombre).startswith("${LLM_HABILITADO:-")


def test_defaults_modelo_llm_unicos_en_config_compose_env_example():
    from sistema.modelos import MODELO_LOCAL_DEFECTO, MODELO_NUBE_DEFECTO

    assert _config_getenv_default("LLM_MODELO") == "MODELO_LOCAL_DEFECTO"
    assert _env_example()["LLM_MODELO"] == MODELO_LOCAL_DEFECTO
    assert _compose_default(_compose_value("LLM_MODELO"), "LLM_MODELO") == MODELO_LOCAL_DEFECTO
    assert _config_getenv_default("LLM_NUBE_MODELO") == "MODELO_NUBE_DEFECTO"
    assert _env_example()["LLM_NUBE_MODELO"] == MODELO_NUBE_DEFECTO
    assert (
        _compose_default(_compose_value("LLM_NUBE_MODELO"), "LLM_NUBE_MODELO")
        == MODELO_NUBE_DEFECTO
    )


def test_langchain_y_grafo_activos_por_defecto_sin_habilitar_llm():
    assert _env_example()["LANGCHAIN_HABILITADO"] == "true"
    assert _compose_default(_compose_value("LANGCHAIN_HABILITADO"), "LANGCHAIN_HABILITADO") == "true"
    assert _config_getenv_default("LANGCHAIN_HABILITADO") == "true"
    assert _env_example()["AGENTE_GRAFO"] == "true"
    assert _compose_default(_compose_value("AGENTE_GRAFO"), "AGENTE_GRAFO") == "true"
    assert _config_getenv_default("AGENTE_GRAFO") == "true"
    assert _env_example()["LLM_HABILITADO"] == "false"
    assert _compose_default(_compose_value("LLM_HABILITADO"), "LLM_HABILITADO") == "false"


def test_variables_llm_y_vision_no_tienen_dos_defaults_distintos_en_env_compose():
    env = _env_example()
    compose = _compose_value
    for nombre in sorted(_vars_alcance()):
        if nombre not in env:
            continue
        valor_compose = compose(nombre)
        match = re.search(rf"\$\{{{re.escape(nombre)}:-(?P<default>[^}}]*)\}}", valor_compose)
        if not match:
            continue
        default_compose = match.group("default")
        if nombre == "LLM_BASE_URL":
            continue
        if nombre == "VISION_BASE_URL":
            continue
        if nombre == "VISION_API_KEY" or nombre.endswith("_API_KEY"):
            if env[nombre] == "" and default_compose == "":
                continue
        if nombre == "LLM_NUBE_BASE_URL" or nombre == "LLM_NUBE_MODELO":
            if env[nombre] == "" and default_compose == "":
                continue
        if nombre == "LLM_NUBE_API_KEY" and env[nombre] == "" and default_compose == "":
            continue
        if nombre == "LLM_NUBE_TIMEOUT_S":
            if env[nombre] == default_compose:
                continue
        if default_compose.startswith("${"):
            continue
        assert env[nombre] == default_compose, nombre


def test_no_hay_env_claves_ni_secretos_reales_en_repo():
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=RAIZ, text=True, encoding="utf-8"
    ).split("\0")
    findings: list[tuple[str, str]] = []
    hallazgos_nombre: list[str] = []

    for rel in tracked:
        if not rel:
            continue
        base = rel.rsplit("/", 1)[-1]
        if base == ".env" or base.startswith(".env.") and base != ".env.example":
            hallazgos_nombre.append(rel)
        if base == ".env":
            continue
        if base.startswith(".env.") and base != ".env.example":
            continue
        if rel.startswith((".git/", "correccion/")):
            continue
        path = RAIZ / rel
        if not path.is_file():
            continue
        try:
            contenido = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for nombre, patron in SECRET_PATTERNS.items():
            if patron.search(contenido):
                findings.append((rel, nombre))

    assert hallazgos_nombre == []
    assert findings == []


def test_env_example_solo_placeholders_para_claves():
    env = _env_example()
    for clave in ("LLM_API_KEY", "LLM_NUBE_API_KEY", "VISION_API_KEY"):
        assert clave in env
        assert env[clave] == ""
    contenido = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert ".env.example" not in contenido
