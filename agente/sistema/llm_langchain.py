from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .llm import RespuestaAnalisis


class ClienteLangChain:
    soporta_timeout_por_llamada = True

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

    def _cadena(self, modelo: str, timeout_s: float | None = None) -> Any:
        if self._runnable is not None:
            return self._runnable
        if self._nivel == 1:
            from langchain_ollama import ChatOllama

            effective_timeout = self._timeout_s if timeout_s is None else max(0.001, float(timeout_s))
            opciones: dict[str, Any] = {
                "model": modelo,
                "base_url": self._base_url,
                "temperature": 0,
                "num_ctx": 2048,
                "num_predict": 384,
                "num_thread": 2,
                "reasoning": False,
                "client_kwargs": {"timeout": effective_timeout},
            }
            if timeout_s is not None:
                import httpx

                opciones["sync_client_kwargs"] = {"transport": httpx.HTTPTransport(retries=0)}
            chat = ChatOllama(**opciones)
            return chat.with_structured_output(
                RespuestaAnalisis,
                method="json_schema",
                include_raw=True,
            )
        from langchain_nvidia_ai_endpoints import ChatNVIDIA

        effective_timeout = self._timeout_s if timeout_s is None else max(0.001, float(timeout_s))
        chat = ChatNVIDIA(
            model=modelo,
            api_key=self._api_key,
            base_url=self._base_url or None,
        )
        cliente_interno = getattr(chat, "_client", None)
        if timeout_s is not None and cliente_interno is not None and hasattr(cliente_interno, "timeout"):
            cliente_interno.timeout = effective_timeout
        return chat.with_structured_output(RespuestaAnalisis, include_raw=True)

    @staticmethod
    def _mensajes(mensajes: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
        return [
            (
                str(mensaje.get("role") or ""),
                str(mensaje.get("content") or ""),
            )
            for mensaje in mensajes
        ]

    @staticmethod
    def _parsed(resultado: Any) -> RespuestaAnalisis:
        if isinstance(resultado, RespuestaAnalisis):
            return resultado
        if isinstance(resultado, Mapping) and "parsed" in resultado:
            if resultado.get("parsing_error") is not None:
                raise ValueError("salida estructurada invalida")
            parsed = resultado.get("parsed")
            if parsed is None:
                raise ValueError("salida estructurada invalida")
            if isinstance(parsed, RespuestaAnalisis):
                return parsed
            return RespuestaAnalisis.model_validate(parsed)
        return RespuestaAnalisis.model_validate(resultado)

    @staticmethod
    def _metadata(raw: Any, clave: str) -> Mapping[str, Any]:
        valor = getattr(raw, clave, None)
        return valor if isinstance(valor, Mapping) else {}

    def _metadatos_resultado(self, resultado: Any, raw: Any) -> dict[str, Any]:
        usage = self._metadata(raw, "usage_metadata")
        response = self._metadata(raw, "response_metadata")
        respuesta_usage = response.get("usage_metadata") or response.get("usage") or response.get("token_usage") or {}
        respuesta_usage = respuesta_usage if isinstance(respuesta_usage, Mapping) else {}
        modelo_raw = getattr(raw, "model", None) or response.get("model") or response.get("model_name")
        salida: dict[str, Any] = {
            "usage_metadata": dict(usage or respuesta_usage),
            "response_metadata": dict(response),
            "model": modelo_raw,
        }
        for clave in ("total_tokens", "prompt_tokens", "completion_tokens", "prompt_eval_count", "eval_count"):
            if clave in usage:
                salida[clave] = usage[clave]
            elif clave in respuesta_usage:
                salida[clave] = respuesta_usage[clave]
            elif clave in response:
                salida[clave] = response[clave]
        for clave in ("costo_usd", "cost_usd", "total_cost_usd", "estimated_cost_usd", "cost", "total_cost"):
            if clave in response:
                salida[clave] = response[clave]
            elif clave in respuesta_usage:
                salida[clave] = respuesta_usage[clave]
        if isinstance(resultado, Mapping):
            for clave in ("usage_metadata", "response_metadata", "model", "version"):
                if clave in resultado:
                    salida[clave] = resultado[clave]
        return salida

    def invocar_estructurado(
        self, modelo: str, mensajes: Sequence[Mapping[str, Any]]
    ) -> RespuestaAnalisis:
        resultado = self._cadena(modelo).invoke(self._mensajes(mensajes))
        return self._parsed(resultado)

    def chatear(
        self,
        modelo: str,
        esquema: dict[str, Any],
        mensajes: list[dict[str, Any]],
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        effective_timeout = None if timeout_s is None else max(0.001, float(timeout_s))
        resultado = self._cadena(modelo, timeout_s=effective_timeout).invoke(self._mensajes(mensajes))
        estructurada = self._parsed(resultado)
        raw = resultado.get("raw") if isinstance(resultado, Mapping) else resultado
        metadatos = self._metadatos_resultado(resultado, raw)
        return {
            "model": metadatos.pop("model", None) or modelo,
            "message": {"content": estructurada.model_dump_json()},
            **metadatos,
        }
