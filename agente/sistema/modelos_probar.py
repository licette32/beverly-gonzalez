from __future__ import annotations

import hashlib
import json
import re
import socket
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .modelos import perfil_modelo
from .repositorio_decisiones import registrar_directo

MAX_RESPUESTA_BYTES = 1_000_000
MAX_RESPUESTA_CARACTERES = 10_000
MAX_MODELO_RESPUESTA = MAX_RESPUESTA_CARACTERES

CONTRATO_JSON_SCHEMA = {
    "type": "object",
    "properties": {"respuesta": {"type": "string"}},
    "required": ["respuesta"],
    "additionalProperties": False,
}

PALABRAS_ESPANOL = {
    "al",
    "con",
    "correctamente",
    "de",
    "el",
    "en",
    "es",
    "español",
    "esta",
    "está",
    "fallo",
    "funciona",
    "la",
    "las",
    "los",
    "no",
    "operativo",
    "para",
    "por",
    "que",
    "respuesta",
    "si",
    "sistema",
    "sí",
    "todo",
    "un",
    "una",
    "y",
}


def _sin_acentos(texto: str) -> str:
    return "".join(
        c
        for c in unicodedata.normalize("NFD", texto.lower())
        if unicodedata.category(c) != "Mn"
    )


def texto_en_espanol(texto: str) -> bool:
    if not texto.strip():
        return False
    if any(c in texto for c in "áéíóúñ¿¡ÁÉÍÓÚÑ"):
        return True
    palabras = re.findall(r"[a-záéíóúñ]+", texto.lower())
    normalizadas = {_sin_acentos(palabra) for palabra in palabras}
    return bool(normalizadas & {_sin_acentos(p) for p in PALABRAS_ESPANOL})


def _mensajes_contrato() -> list[dict[str, str]]:
    from .prompts import cargar_prompt

    return [
        {"role": "system", "content": cargar_prompt("modelos_probar_system")},
        {"role": "user", "content": cargar_prompt("modelos_probar_user")},
    ]


def _mensajes_sha256(mensajes: Sequence[Mapping[str, Any]]) -> str:
    serializable = [
        {"role": str(mensaje.get("role") or ""), "content": str(mensaje.get("content") or "")}
        for mensaje in mensajes
    ]
    contenido = json.dumps(serializable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def _metadata_prompts_contrato() -> tuple[str, str]:
    from .prompts import cargar_prompt, especificacion_prompt

    system = especificacion_prompt("modelos_probar_system")
    user = especificacion_prompt("modelos_probar_user")
    version_system = str(system.get("version") or "")
    version_user = str(user.get("version") or "")
    prompt_version = f"modelos_probar_system={version_system};modelos_probar_user={version_user}"
    contenido_system = cargar_prompt("modelos_probar_system")
    contenido_user = cargar_prompt("modelos_probar_user")
    content_sha256 = hashlib.sha256(
        contenido_system.encode("utf-8") + b"\0" + contenido_user.encode("utf-8")
    ).hexdigest()
    return prompt_version, content_sha256


def _strings(valor: Any) -> list[str]:
    if isinstance(valor, str):
        return [valor]
    if isinstance(valor, Mapping):
        salida: list[str] = []
        for item in valor.values():
            salida.extend(_strings(item))
        return salida
    if isinstance(valor, Sequence) and not isinstance(valor, (bytes, bytearray)):
        salida = []
        for item in valor:
            salida.extend(_strings(item))
        return salida
    return []


def _contenido_ollama(crudo: Mapping[str, Any]) -> str:
    mensaje = crudo.get("message")
    if not isinstance(mensaje, Mapping):
        raise ValueError("respuesta sin message")
    contenido = mensaje.get("content")
    if isinstance(contenido, Mapping):
        return json.dumps(contenido, ensure_ascii=False)
    if isinstance(contenido, str):
        return contenido
    raise ValueError("respuesta sin contenido de texto")


def _es_timeout(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.URLError):
        razon = str(exc.reason).lower()
        return isinstance(exc.reason, (TimeoutError, socket.timeout)) or any(
            marca in razon for marca in ("timeout", "timed out")
        )
    return "timeout" in type(exc).__name__.lower()


def _abrir(peticion: urllib.request.Request, timeout: float, abrir: Callable[..., Any]) -> bytes:
    with abrir(peticion, timeout=timeout) as respuesta:
        datos = respuesta.read(MAX_RESPUESTA_BYTES + 1)
    if len(datos) > MAX_RESPUESTA_BYTES:
        raise ValueError("salida_enorme")
    return datos


def _leer_json(
    url: str,
    *,
    timeout: float,
    abrir: Callable[..., Any],
    metodo: str = "GET",
    cuerpo: Mapping[str, Any] | None = None,
) -> Any:
    datos = None
    if cuerpo is not None:
        datos = json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
    peticion = urllib.request.Request(
        url,
        data=datos,
        headers={"Content-Type": "application/json"},
        method=metodo,
    )
    return json.loads(_abrir(peticion, timeout, abrir).decode("utf-8"))


def _nombres_modelos(datos: Any) -> set[str]:
    if not isinstance(datos, Mapping):
        return set()
    modelos = datos.get("models")
    nombres: set[str] = set()
    if not isinstance(modelos, Sequence) or isinstance(modelos, (str, bytes)):
        return nombres
    for item in modelos:
        if not isinstance(item, Mapping):
            continue
        nombres.add(str(item.get("name") or ""))
        nombres.add(str(item.get("model") or ""))
    nombres.discard("")
    return nombres


def _registrar_contrato(
    registro: Any,
    modelo: str,
    *,
    resultado: str,
    prompt_sha256: str | None,
    modelo_recibio_texto: bool,
    motivos: list[str],
) -> None:
    if registro is None:
        return
    prompt_version, prompt_content_sha256 = _metadata_prompts_contrato()
    registrar_directo(
        registro,
        correlation_id=f"modelos-probar:{modelo}",
        paso="modelos_probar",
        modelo=modelo,
        argumentos={
            "resultado": resultado,
            "modelo_recibio_texto": modelo_recibio_texto,
            "prompt_sha256": prompt_sha256,
            "prompt_version": prompt_version,
            "prompt_content_sha256": prompt_content_sha256,
            "motivos": motivos,
        },
    )


def _resultado(
    modelo: str,
    *,
    apto: bool,
    motivos: list[str],
    latencia_ms: int | None,
    modelo_existe: bool,
    json_valido: bool,
    espanol: bool,
) -> dict[str, Any]:
    motivo = "ok" if apto else (motivos[0] if motivos else "no_apto")
    aviso = (
        ""
        if apto
        else (
            f"AVISO: modelo {modelo} no apto ({', '.join(motivos) or motivo}); "
            "modelo desactivado; el sistema sigue en nivel 0."
        )
    )
    return {
        "modelo": modelo,
        "apto": apto,
        "deshabilitado": not apto,
        "nivel": 1 if apto else 0,
        "nivel_activo": 1 if apto else 0,
        "nivel0": not apto,
        "sistema_sigue": "nivel_1" if apto else "nivel_0",
        "motivo": motivo,
        "motivos": motivos,
        "latencia_ms": latencia_ms,
        "modelo_existe": modelo_existe,
        "json_valido": json_valido,
        "espanol": espanol,
        "idioma": "español" if espanol else "no_verificado",
        "aviso": aviso,
    }


def probar_modelo(
    modelo: str,
    *,
    base_url: str = "http://localhost:11434",
    timeout_s: float | None = None,
    num_ctx: int | None = None,
    abrir: Callable[..., Any] | None = None,
    registro: Any = None,
) -> dict[str, Any]:
    perfil = perfil_modelo(modelo)
    timeout = float(timeout_s if timeout_s is not None else perfil["timeout_s"])
    timeout = max(0.001, timeout)
    ctx = int(num_ctx if num_ctx is not None else perfil["num_ctx"])
    abrir_real = abrir or urllib.request.urlopen
    base = base_url.rstrip("/")
    inicio = time.perf_counter()
    motivos: list[str] = []
    modelo_existe = False
    json_valido = False
    espanol = False

    try:
        tags = _leer_json(
            f"{base}/api/tags",
            timeout=timeout,
            abrir=abrir_real,
        )
        modelo_existe = modelo in _nombres_modelos(tags)
    except ValueError as exc:
        motivos.append("salida_enorme" if str(exc) == "salida_enorme" else "tags_invalidos")
    except Exception as exc:
        motivos.append("timeout" if _es_timeout(exc) else "sin_conexion")

    if not modelo_existe:
        if not motivos:
            motivos.append("modelo_inexistente")
        latencia_ms = max(0, int((time.perf_counter() - inicio) * 1000))
        salida = _resultado(
            modelo,
            apto=False,
            motivos=motivos,
            latencia_ms=latencia_ms,
            modelo_existe=False,
            json_valido=False,
            espanol=False,
        )
        _registrar_contrato(
            registro,
            modelo,
            resultado="no_apto",
            prompt_sha256=None,
            modelo_recibio_texto=False,
            motivos=motivos,
        )
        return salida

    mensajes_contrato = _mensajes_contrato()
    rendered_prompt_sha256 = _mensajes_sha256(mensajes_contrato)
    cuerpo = {
        "model": modelo,
        "stream": False,
        "format": CONTRATO_JSON_SCHEMA,
        "messages": mensajes_contrato,
        "options": {
            "temperature": 0,
            "seed": 42,
            "num_ctx": ctx,
            "num_predict": 256,
        },
    }
    try:
        crudo = _leer_json(
            f"{base}/api/chat",
            timeout=timeout,
            abrir=abrir_real,
            metodo="POST",
            cuerpo=cuerpo,
        )
        if not isinstance(crudo, Mapping):
            raise ValueError("respuesta no es objeto")
        contenido = _contenido_ollama(crudo)
        if len(contenido) > MAX_RESPUESTA_CARACTERES:
            motivos.append("salida_enorme")
        else:
            try:
                parsed = json.loads(contenido)
                json_valido = True
            except (json.JSONDecodeError, TypeError, ValueError):
                motivos.append("json_invalido")
            else:
                if isinstance(parsed, Mapping) and isinstance(
                    parsed.get("respuesta"), str
                ):
                    respuesta_texto = str(parsed["respuesta"])
                else:
                    respuesta_texto = ""
                    motivos.append("json_invalido")
                    json_valido = False
                espanol = texto_en_espanol(respuesta_texto)
                if not espanol:
                    motivos.append("idioma_no_espanol")
    except ValueError as exc:
        if str(exc) == "salida_enorme":
            motivos.append("salida_enorme")
        else:
            motivos.append("respuesta_invalida")
    except Exception as exc:
        motivos.append("timeout" if _es_timeout(exc) else "sin_conexion")

    motivos = list(dict.fromkeys(motivos))
    latencia_ms = max(0, int((time.perf_counter() - inicio) * 1000))
    apto = (
        modelo_existe
        and json_valido
        and espanol
        and not motivos
        and len(motivos) == 0
    )
    salida = _resultado(
        modelo,
        apto=apto,
        motivos=motivos,
        latencia_ms=latencia_ms,
        modelo_existe=modelo_existe,
        json_valido=json_valido,
        espanol=espanol,
    )
    _registrar_contrato(
        registro,
        modelo,
        resultado="ok" if apto else "no_apto",
        prompt_sha256=rendered_prompt_sha256,
        modelo_recibio_texto=True,
        motivos=motivos,
    )
    return salida


def desactivar_si_no_apto(analizador: Any, resultado: Mapping[str, Any]) -> None:
    if resultado.get("apto"):
        return
    try:
        analizador._habilitado = False
    except Exception:
        pass


def avisar_y_desactivar(analizador: Any, resultado: Mapping[str, Any]) -> None:
    if resultado.get("apto"):
        return
    desactivar_si_no_apto(analizador, resultado)
