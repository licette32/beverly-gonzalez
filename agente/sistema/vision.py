from __future__ import annotations

import base64
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from .config import (
    VISION_API_KEY,
    VISION_BASE_URL,
    VISION_HABILITADO,
    VISION_MODELO,
    VISION_TIMEOUT_S,
)
from .fotos import AnalisisFoto, Foto
from .llm import ClienteLLM, ClienteOllama, _contenido
from .parte import ItemParte

PROMPT_VISION = (
    "Analizá la foto de una planta industrial. Devolvé JSON conforme al esquema. "
    "Marcá dano_estructural_grave=true solo si hay evidencia visual clara de daño "
    "estructural grave, fuga activa desde ruptura, niple roto o pared de línea dañada. "
    "No inventes valores ni citas. Si no está claro, usá false. Asigná tag/variable/fila "
    "si podés inferirlo sin duda; si no, null."
)


class RespuestaVision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dano_estructural_grave: bool = False
    evidencia: str = ""
    tag: str | None = None
    variable: str | None = None
    fila: int | None = None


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
    ) -> None:
        self._habilitado = habilitado
        self._modelo = modelo
        self._cliente = cliente or ClienteOllama(base_url, api_key, timeout_s)
        self._enlace_ok = enlace_ok
        self._pendientes = pendientes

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
            crudo = self._cliente.chatear(
                self._modelo,
                RespuestaVision.model_json_schema(),
                [
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "instruccion": PROMPT_VISION,
                                "texto_nota": texto,
                                "filas": filas,
                                "foto": foto.url,
                            },
                            ensure_ascii=False,
                        ),
                        "images": [imagen],
                    }
                ],
            )
            respuesta = RespuestaVision.model_validate_json(_contenido(crudo))
            return AnalisisFoto(
                foto=foto.url,
                pendiente=False,
                dano_estructural_grave=respuesta.dano_estructural_grave,
                evidencia=respuesta.evidencia,
                tag=respuesta.tag,
                variable=respuesta.variable,
                fila=respuesta.fila,
            )
        except Exception:
            self._marcar_pendiente(foto)
            return AnalisisFoto(foto=foto.url, pendiente=True, evidencia="análisis pendiente")

    def _marcar_pendiente(self, foto: Foto) -> None:
        if self._pendientes is not None:
            self._pendientes.agregar(f"foto:{foto.nota_id}:{foto.url}")
