from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

CORRELATION_ID: ContextVar[str | None] = ContextVar("correlation_id", default=None)
NOTA_ID: ContextVar[str | None] = ContextVar("nota_id", default=None)
PASO: ContextVar[str | None] = ContextVar("paso", default=None)

SECRETO_CLAVES = {
    "api_key",
    "apikey",
    "authorization",
    "clave",
    "credential",
    "credentials",
    "key",
    "llm_api_key",
    "nube_api_key",
    "password",
    "passwd",
    "secret",
    "token",
    "vision_api_key",
}

_RE_BEARER = re.compile(r"(?i)\b(bearer|basic|token)\s+[a-z0-9._~+/=-]+")
_RE_CLAVE_VALOR = re.compile(
    r"(?i)\b(api[_-]?key|token|password|passwd|secret|authorization|credential|clave|"
    r"cli_auth_token|llm_api_key|nube_api_key|llm_nube_api_key|vision_api_key|mqtt_password)"
    r"\s*[:=]\s*[^\s,;&]+"
)
_RE_QUERY_SECRETA = re.compile(
    r"(?i)([?&](?:api[_-]?key|token|password|passwd|secret|auth|authorization|key)=)"
    r"[^&\s]+"
)
_RE_USUARIO_URL = re.compile(r"(?i)\b(postgres(?:ql)?://)[^@/\s]+@")
_RE_SECRETOS_LITERALES = re.compile(
    r"(?i)\b(sk-[a-z0-9_-]+|nvapi-[a-z0-9_-]+|ghp_[a-z0-9_]+|xox[baprs]-[a-z0-9-]+)\b"
)


def sanitizar(valor: Any) -> Any:
    try:
        texto = str(valor)
    except Exception:
        return "<no serializable>"
    texto = _RE_BEARER.sub(r"\1 <redacted>", texto)
    texto = _RE_CLAVE_VALOR.sub(lambda m: m.group(0).split("=")[0] + "=<redacted>" if "=" in m.group(0) else m.group(0).split(":")[0] + ":<redacted>", texto)
    texto = _RE_QUERY_SECRETA.sub(r"\1<redacted>", texto)
    texto = _RE_USUARIO_URL.sub(r"\1<redacted>@", texto)
    texto = _RE_SECRETOS_LITERALES.sub("<redacted>", texto)
    return texto



def _mensaje(record: logging.LogRecord) -> str:
    try:
        return sanitizar(record.getMessage())
    except Exception:
        try:
            return sanitizar(str(record.msg))
        except Exception:
            return "<mensaje no disponible>"


def _excepcion(record: logging.LogRecord) -> str:
    if not record.exc_info:
        return ""
    try:
        formateador = logging.Formatter()
        return sanitizar(formateador.formatException(record.exc_info))
    except Exception:
        return ""


class SanitizarFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = sanitizar(record.msg)
            record.args = ()
        except Exception:
            pass
        return True


class TextoFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__(
            "%(ts)s %(level)s %(logger)s %(message)s "
            "correlation_id=%(correlation_id)s nota_id=%(nota_id)s paso=%(paso)s"
        )

    def format(self, record: logging.LogRecord) -> str:
        try:
            record.ts = datetime.fromtimestamp(record.created, timezone.utc).isoformat()
            record.level = record.levelname
            record.logger = record.name
            record.correlation_id = CORRELATION_ID.get() or "-"
            record.nota_id = NOTA_ID.get() or "-"
            record.paso = PASO.get() or "-"
            mensaje = _mensaje(record)
            original = record.getMessage
            record.getMessage = lambda mensaje=mensaje: mensaje  # type: ignore[method-assign]
            try:
                salida = super().format(record)
            finally:
                record.getMessage = original  # type: ignore[method-assign]
            return sanitizar(salida)
        except Exception:
            return sanitizar(_mensaje(record))


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        try:
            datos = {
                "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "msg": _mensaje(record),
                "correlation_id": CORRELATION_ID.get(),
                "nota_id": NOTA_ID.get(),
                "paso": PASO.get(),
            }
            exc = _excepcion(record)
            if exc:
                datos["exc"] = exc
            return json.dumps(datos, ensure_ascii=False, default=str)
        except Exception:
            return json.dumps(
                {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "level": getattr(record, "levelname", "ERROR"),
                    "logger": getattr(record, "name", "logs"),
                    "msg": _mensaje(record),
                    "correlation_id": CORRELATION_ID.get(),
                    "nota_id": NOTA_ID.get(),
                    "paso": PASO.get(),
                },
                ensure_ascii=False,
            )


def configurar_logging(level: str = "INFO", log_format: str = "text") -> None:
    try:
        formato = (log_format or "text").strip().lower()
        formatter: logging.Formatter
        if formato == "json":
            formatter = JsonFormatter()
        else:
            formatter = TextoFormatter()
        raiz = logging.getLogger()
        raiz.setLevel((level or "INFO").upper())
        for manejador in list(raiz.handlers):
            raiz.removeHandler(manejador)
        manejador = logging.StreamHandler()
        manejador.setFormatter(formatter)
        raiz.addHandler(manejador)
    except Exception:
        logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO))
