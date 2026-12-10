from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from .config import (
    ID_MAX,
    VISION_API_KEY,
    VISION_BASE_URL,
    VISION_HABILITADO,
    VISION_MODELO,
    VISION_TIMEOUT_S,
)
from .fotos import AnalisisFoto, Foto
from .llm import ClienteLLM, ClienteOllama, _contenido
from .parte import ItemParte
from .repositorio_decisiones import (
    MODELO_CONTROL,
    RegistroDecisiones,
    registrar_directo,
)

from .prompts import prompt_sha256 as _prompt_sha256_registry
from .prompts import prompt_version as _prompt_version_registry


def _prompt_vision() -> str:
    from .prompts import cargar_prompt

    return cargar_prompt("vision")


PROMPT_VISION = _prompt_vision()
PROMPT_VISION_VERSION = _prompt_version_registry("vision")
PROMPT_VISION_SHA256 = _prompt_sha256_registry("vision")
PROMPT_VISION_CONTENT_SHA256 = PROMPT_VISION_SHA256
PROMPT_VERSION = PROMPT_VISION_VERSION
PROMPT_SHA256 = PROMPT_VISION_SHA256


class RespuestaVision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    dano_estructural_grave: bool = False
    evidencia: str = ""
    tag: str | None = None
    variable: str | None = None
    fila: int | None = None


def _registrar_vision(
    registro: RegistroDecisiones | None,
    foto: Foto,
    motivo: str,
    detalle: str = "",
) -> None:
    registrar_directo(
        registro,
        correlation_id=foto.nota_id,
        paso="vision_respuesta_rechazada",
        modelo=MODELO_CONTROL,
        argumentos={
            "motivo": motivo,
            "detalle": detalle,
            "foto": foto.url,
            "prompt_version": PROMPT_VISION_VERSION,
            "prompt_sha256": PROMPT_VISION_SHA256,
            "prompt_content_sha256": PROMPT_VISION_SHA256,
        },
    )


def _registrar_vision_llm(
    registro: RegistroDecisiones | None,
    foto: Foto,
    *,
    modelo: str,
    resultado: str,
    prompt_sha256: str,
) -> None:
    registrar_directo(
        registro,
        correlation_id=foto.nota_id,
        paso="vision_llm",
        modelo=modelo,
        argumentos={
            "resultado": resultado,
            "modelo_recibio_texto": True,
            "nota_id": foto.nota_id,
            "prompt_version": PROMPT_VISION_VERSION,
            "prompt_sha256": prompt_sha256,
            "prompt_content_sha256": PROMPT_VISION_SHA256,
        },
    )


def _sanitizar_respuesta_vision(
    respuesta: RespuestaVision,
    items: Sequence[ItemParte],
    foto: Foto,
    registro: RegistroDecisiones | None,
) -> RespuestaVision:
    tag = respuesta.tag
    variable = respuesta.variable
    fila = respuesta.fila
    motivos: list[str] = []
    tags = {item.tag for item in items}
    variables = {item.variable for item in items}
    pares = {(item.tag, item.variable) for item in items}

    if fila is not None:
        if not 0 <= fila < len(items):
            fila = None
            motivos.append("fila_fuera_de_rango")
        else:
            item = items[fila]
            if tag is not None and tag != item.tag:
                tag = None
                motivos.append("tag_no_coincide_con_fila")
            if variable is not None and variable != item.variable:
                variable = None
                motivos.append("variable_no_coincide_con_fila")
    if tag is not None:
        if len(tag) > ID_MAX or tag not in tags:
            tag = None
            motivos.append("tag_no_verificable")
    if variable is not None:
        if len(variable) > ID_MAX or variable not in variables:
            variable = None
            motivos.append("variable_no_verificable")
    if tag is not None and variable is not None and (tag, variable) not in pares:
        tag = None
        variable = None
        motivos.append("tag_variable_no_coinciden")

    if motivos:
        _registrar_vision(registro, foto, ",".join(motivos))
    return respuesta.model_copy(update={"tag": tag, "variable": variable, "fila": fila})


class AnalizadorVision(Protocol):
    def analizar(
        self, foto: Foto, *, items: Sequence[ItemParte], texto: str
    ) -> AnalisisFoto: ...


class AnalizadorVisionDeshabilitado:
    def analizar(
        self, foto: Foto, *, items: Sequence[ItemParte], texto: str
    ) -> AnalisisFoto:
        return AnalisisFoto(foto=foto.url, pendiente=True, evidencia="vision no disponible")


class AnalizadorVisionOllama:
    def __init__(
        self,
        *,
        habilitado: bool = VISION_HABILITADO,
        base_url: str = VISION_BASE_URL,
        api_key: str = VISION_API_KEY,
        modelo: str = VISION_MODELO,
        timeout_s: float = VISION_TIMEOUT_S,
        cliente: ClienteLLM | None = None,
        enlace_ok: Callable[[], bool] | None = None,
        pendientes: Any = None,
        registro: RegistroDecisiones | None = None,
    ) -> None:
        self._habilitado = habilitado
        self._modelo = modelo
        self._cliente = cliente or ClienteOllama(base_url, api_key, timeout_s)
        self._enlace_ok = enlace_ok
        self._pendientes = pendientes
        self._registro = registro

    def _puede_llamar(self) -> bool:
        if self._enlace_ok is None:
            return True
        try:
            return bool(self._enlace_ok())
        except Exception:
            return False

    def analizar(
        self, foto: Foto, *, items: Sequence[ItemParte], texto: str
    ) -> AnalisisFoto:
        if not self._habilitado or foto.ruta is None:
            self._marcar_pendiente(foto)
            return AnalisisFoto(foto=foto.url, pendiente=True, evidencia="sin imagen local")
        if not self._puede_llamar():
            self._marcar_pendiente(foto)
            return AnalisisFoto(foto=foto.url, pendiente=True, evidencia="sin enlace")
        try:
            imagen = base64.b64encode(Path(foto.ruta).read_bytes()).decode("ascii")
            filas = [
                {
                    "tag": item.tag,
                    "variable": item.variable,
                    "valor": item.valor,
                    "unidad": item.unidad,
                    "observacion": item.observacion,
                    "foto": item.foto,
                    "fila": indice,
                }
                for indice, item in enumerate(items)
            ]
            contenido = json.dumps(
                {
                    "instruccion": PROMPT_VISION,
                    "texto_nota": texto,
                    "filas": filas,
                    "foto": foto.url,
                },
                ensure_ascii=False,
            )
            prompt_rendered_sha256 = hashlib.sha256(
                contenido.encode("utf-8")
            ).hexdigest()
            try:
                crudo = self._cliente.chatear(
                    self._modelo,
                    RespuestaVision.model_json_schema(),
                    [
                        {
                            "role": "user",
                            "content": contenido,
                            "images": [imagen],
                        }
                    ],
                )
            except Exception:
                _registrar_vision_llm(
                    self._registro,
                    foto,
                    modelo=self._modelo,
                    resultado="error",
                    prompt_sha256=prompt_rendered_sha256,
                )
                raise
            try:
                respuesta = RespuestaVision.model_validate_json(_contenido(crudo))
            except Exception as exc:
                _registrar_vision_llm(
                    self._registro,
                    foto,
                    modelo=self._modelo,
                    resultado="invalido",
                    prompt_sha256=prompt_rendered_sha256,
                )
                _registrar_vision(
                    self._registro,
                    foto,
                    "schema_invalido",
                    type(exc).__name__,
                )
                self._marcar_pendiente(foto)
                return AnalisisFoto(
                    foto=foto.url, pendiente=True, evidencia="análisis pendiente"
                )
            _registrar_vision_llm(
                self._registro,
                foto,
                modelo=self._modelo,
                resultado="ok",
                prompt_sha256=prompt_rendered_sha256,
            )
            respuesta = _sanitizar_respuesta_vision(
                respuesta, items, foto, self._registro
            )
            return AnalisisFoto(
                foto=foto.url,
                pendiente=False,
                dano_estructural_grave=respuesta.dano_estructural_grave,
                evidencia=respuesta.evidencia,
                tag=respuesta.tag,
                variable=respuesta.variable,
                fila=respuesta.fila,
            )
        except Exception as exc:
            _registrar_vision(
                self._registro, foto, "falla_vision", type(exc).__name__
            )
            self._marcar_pendiente(foto)
            return AnalisisFoto(foto=foto.url, pendiente=True, evidencia="análisis pendiente")

    def _marcar_pendiente(self, foto: Foto) -> None:
        if self._pendientes is not None:
            self._pendientes.agregar(f"foto:{foto.nota_id}:{foto.url}")
