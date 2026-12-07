from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .llm import RespuestaAnalisis


class ClienteLangChain:
    def __init__(
        self,
        *,
        nivel: int = 1,
        base_url: str = "",
        api_key: str = "",
        timeout_s: float = 5.0,
        runnable: Any | None = None,
    ) -> None:
        self._nivel = nivel
        self._base_url = base_url
        self._api_key = api_key
        self._timeout_s = max(0.001, float(timeout_s))
        self._runnable = runnable

    def _cadena(self, modelo: str) -> Any:
        if self._runnable is not None:
            return self._runnable
        if self._nivel == 1:
            from langchain_ollama import ChatOllama

            chat = ChatOllama(
                model=modelo,
                base_url=self._base_url,
                temperature=0,
            )
            return chat.with_structured_output(
                RespuestaAnalisis,
                method="json_schema",
            )
        from langchain_nvidia_ai_endpoints import ChatNVIDIA

        chat = ChatNVIDIA(
            model=modelo,
            api_key=self._api_key,
            base_url=self._base_url or None,
        )
        return chat.with_structured_output(RespuestaAnalisis)

    @staticmethod
    def _mensajes(mensajes: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
        return [
            (
                str(mensaje.get("role") or ""),
                str(mensaje.get("content") or ""),
            )
            for mensaje in mensajes
        ]

    def invocar_estructurado(
        self, modelo: str, mensajes: Sequence[Mapping[str, Any]]
    ) -> RespuestaAnalisis:
        resultado = self._cadena(modelo).invoke(self._mensajes(mensajes))
        if isinstance(resultado, RespuestaAnalisis):
            return resultado
        return RespuestaAnalisis.model_validate(resultado)

    def chatear(
        self, modelo: str, esquema: dict[str, Any], mensajes: list[dict[str, Any]]
    ) -> dict[str, Any]:
        estructurada = self.invocar_estructurado(modelo, mensajes)
        return {
            "model": modelo,
            "message": {"content": estructurada.model_dump_json()},
        }
