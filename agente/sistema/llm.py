"""Análisis LLM opcional: prioriza causas deterministas y las justifica.

Nivel lo decide `router.nivel_de_consulta` (código determinista, nunca un
modelo). Nivel 1 = LLM local; nivel 2 = nube. Si hay discrepancia y no hay
nube: se conserva el resultado determinista y la orden va a revisión humana
con el motivo. No se adivina.

Alerta de seguridad, parte, reglas de aprobación y cierre NUNCA pasan por aquí.
LangChain sólo adapta el cliente si LANGCHAIN_HABILITADO=true; sin tools.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import alcance
from .config import (
    AGENTE_GRAFO,
    ESCENARIO_NOMBRE,
    LANGCHAIN_HABILITADO,
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_CIRCUITO_FALLOS,
    LLM_CIRCUITO_REINICIO_S,
    LLM_COSTO_USD_POR_MTOK_ENTRADA,
    LLM_COSTO_USD_POR_MTOK_SALIDA,
    LLM_HABILITADO,
    LLM_MAX_LLAMADAS_POR_EVENTO,
    LLM_MAX_LLAMADAS_POR_ESCENARIO_HORA,
    LLM_MAX_LLAMADAS_POR_HORA,
    LLM_MAX_TOKENS_POR_EVENTO,
    LLM_MAX_TOKENS_POR_ESCENARIO_HORA,
    LLM_MAX_TOKENS_POR_HORA,
    LLM_MAX_TOKENS_POR_LLAMADA,
    LLM_MODELO,
    LLM_NUBE_API_KEY,
    LLM_NUBE_BASE_URL,
    LLM_NUBE_MODELO,
    LLM_NUBE_TIMEOUT_S,
    LLM_NIVEL1_TIMEOUT_S,
    LLM_NIVEL2_TIMEOUT_S,
    LLM_MAX_WORKERS,
    LLM_OPTIONS_LOCAL,
    LLM_OPTIONS_NUBE,
    LLM_PLAZO_TOTAL_S,
    LLM_PRECALENTAMIENTO_TIMEOUT_S,
    LLM_TIMEOUT_S,
)
from .control_flujo import ControlProceso
from .modelos import OPCIONES_LOCAL_DEFECTO
from .repositorio_decisiones import RegistroDecisiones, registrar_directo
from .router import (
    CODIGOS_FALLA,
    MOTIVO_REVISION_HUMANA,
    CodigoFalla,
    Presupuesto,
    nivel_de_consulta,
    texto_libre_sin_resolver,
)

log = logging.getLogger(__name__)

HOSTS_LOCALES = frozenset({"localhost", "127.0.0.1", "::1", "ollama"})
SUFIJOS_INTERNOS = (".local", ".lan", ".internal")
JUSTIFICACION_MAX_CARACTERES = 500
# Base URL local por defecto del nivel 1 (Ollama en la red planta-lan).
LLM_BASE_URL_LOCAL_DEFECTO = "http://ollama:11434"

# Paso registrado en `decisiones`.
PASO_ANALISIS_LLM = "analisis_llm"
PASO_ROUTER = "router"
PASO_ALCANCE = "alcance"
RESULTADO_OK = "ok"
RESULTADO_LLM_OCUPADO = "llm_ocupado"
RESULTADO_LLM_PRECALENTANDO = "llm_precalentando"


def _prompt_version() -> str:
    from .prompts import prompt_version

    return prompt_version("analisis_llm")


def _prompt_content_sha256() -> str:
    from .prompts import prompt_sha256

    return prompt_sha256("analisis_llm")


PROMPT_VERSION = _prompt_version()
PROMPT_SHA256 = _prompt_content_sha256()
PROMPT_CONTENT_SHA256 = PROMPT_SHA256

if TYPE_CHECKING:
    from .sugerencias import Sugerencias

# Ejecutor de hilos secundarios para llamadas al LLM. NUNCA bloquea el hilo
# principal, el procesamiento de eventos ni el hilo del latido (heartbeat).
_LLM_EXECUTOR = ThreadPoolExecutor(
    max_workers=max(1, int(LLM_MAX_WORKERS)),
    thread_name_prefix="llm",
)
_LLM_EXECUTOR_LOCK = threading.Lock()
_LLM_CALL_EXECUTOR = ThreadPoolExecutor(
    max_workers=max(1, int(LLM_MAX_WORKERS)),
    thread_name_prefix="llm-call",
)

_LLM_EN_CURSO = 0
_LLM_EN_CURSO_LOCK = threading.Lock()


def _llm_ocupado() -> bool:
    with _LLM_EN_CURSO_LOCK:
        return _LLM_EN_CURSO > 0


def _adquirir_llm() -> bool:
    global _LLM_EN_CURSO
    with _LLM_EN_CURSO_LOCK:
        if _LLM_EN_CURSO > 0:
            return False
        _LLM_EN_CURSO = 1
        return True


def _liberar_llm() -> None:
    global _LLM_EN_CURSO
    with _LLM_EN_CURSO_LOCK:
        _LLM_EN_CURSO = max(0, _LLM_EN_CURSO - 1)


class _LlmOcupado:
    __slots__ = ()


LLM_OCUPADO = _LlmOcupado()


def _chatear_con_timeout(
    cliente: Any,
    modelo: str,
    esquema: dict[str, Any],
    mensajes: list[dict[str, Any]],
    timeout_s: float,
) -> dict[str, Any]:
    if getattr(cliente, "soporta_timeout_por_llamada", False):
        return cliente.chatear(modelo, esquema, mensajes, timeout_s=timeout_s)
    return cliente.chatear(modelo, esquema, mensajes)


def _opciones_ollama(opciones: Mapping[str, Any]) -> dict[str, Any]:
    """Traduce opciones versionadas al payload de Ollama."""
    claves = {
        "temperature",
        "seed",
        "num_ctx",
        "num_predict",
        "num_thread",
        "top_p",
        "top_k",
        "repeat_penalty",
        "stop",
    }
    salida = {clave: valor for clave, valor in opciones.items() if clave in claves}
    if "max_tokens" in opciones:
        salida.setdefault("num_predict", opciones["max_tokens"])
    return salida


class CausaJustificada(BaseModel):
    model_config = ConfigDict(extra="forbid")

    codigo_falla: CodigoFalla
    justificacion: str


class RespuestaAnalisis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prioridad: list[CodigoFalla] = Field(default_factory=list)
    justificaciones: list[CausaJustificada] = Field(default_factory=list)


@dataclass(frozen=True)
class AnalisisPropuesto:
    prioridad: tuple[str, ...]
    justificaciones: Mapping[str, str]
    modelo: str
    version: str
    tokens_entrada: int | None
    tokens_salida: int | None
    costo_usd: float | None
    duracion_ms: int
    nivel: int = 1
    opciones: Mapping[str, Any] | None = None
    usado: bool = True


class ClienteLLM(Protocol):
    def chatear(
        self, modelo: str, esquema: dict[str, Any], mensajes: list[dict[str, Any]]
    ) -> dict[str, Any]: ...


class ClienteOllama:
    soporta_timeout_por_llamada = True

    def __init__(
        self,
        base_url: str = LLM_BASE_URL,
        api_key: str = LLM_API_KEY,
        timeout_s: float = LLM_TIMEOUT_S,
        options: Mapping[str, Any] | None = None,
    ) -> None:
        self._url = urllib.parse.urljoin(base_url.rstrip("/") + "/", "api/chat")
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._opciones = _opciones_ollama(options or {})
        self._keep_alive = dict(options or {}).get("keep_alive")

    def chatear(
        self,
        modelo: str,
        esquema: dict[str, Any],
        mensajes: list[dict[str, Any]],
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        cuerpo = {
            "model": modelo,
            "stream": False,
            "format": esquema,
            "messages": mensajes,
        }
        if self._opciones:
            cuerpo["options"] = dict(self._opciones)
        if self._keep_alive is not None:
            cuerpo["keep_alive"] = self._keep_alive
        cabeceras = {"Content-Type": "application/json"}
        if self._api_key:
            cabeceras["Authorization"] = f"Bearer {self._api_key}"
        peticion = urllib.request.Request(
            self._url,
            data=json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"),
            headers=cabeceras,
            method="POST",
        )
        effective_timeout = self._timeout_s if timeout_s is None else max(0.001, float(timeout_s))
        with urllib.request.urlopen(peticion, timeout=effective_timeout) as respuesta:
            datos = json.load(respuesta)
        if not isinstance(datos, dict):
            raise ValueError("respuesta de Ollama no es un objeto")
        return datos


def host_es_local(base_url: str) -> bool:
    host = (urllib.parse.urlparse(base_url).hostname or "").lower()
    if host in HOSTS_LOCALES or host.endswith(SUFIJOS_INTERNOS):
        return True
    try:
        direccion = ipaddress.ip_address(host)
    except ValueError:
        return False
    return direccion.is_private or direccion.is_loopback or direccion.is_link_local


def _registrar_llm_precalentando(
    analizador_llm: AnalizadorLLM,
    *,
    registro: RegistroDecisiones | None,
    correlation_id: str,
    modelo_efectivo: str = "",
) -> None:
    if getattr(analizador_llm, "_llm_precalentando_registrado", False):
        return
    registrar_directo(
        registro,
        correlation_id=correlation_id,
        paso=PASO_ANALISIS_LLM,
        modelo=modelo_efectivo or "reglas",
        argumentos={
            "resultado": RESULTADO_LLM_PRECALENTANDO,
            "nivel": 1,
            "modelo_efectivo": modelo_efectivo,
            "modelo_recibio_texto": False,
            "prompt_sha256": None,
            "prompt_content_sha256": PROMPT_SHA256,
            "nota_id": correlation_id,
            "prompt_version": PROMPT_VERSION,
            "options": {"keep_alive": OPCIONES_LOCAL_DEFECTO.get("keep_alive")},
        },
    )
    analizador_llm._llm_precalentando_registrado = True


def _precalentar_ollama_sync(
    analizador_llm: AnalizadorLLM,
    *,
    url_generate: str,
    modelo: str,
    timeout_s: float,
    registro: RegistroDecisiones | None,
    correlation_id: str,
) -> None:
    """POST /api/generate en segundo plano; al terminar OK _llm_listo=True."""
    _registrar_llm_precalentando(
        analizador_llm,
        registro=registro,
        correlation_id=correlation_id,
        modelo_efectivo=modelo,
    )
    cuerpo = {
        "model": modelo,
        "prompt": "",
        "keep_alive": OPCIONES_LOCAL_DEFECTO.get("keep_alive", -1),
        "stream": False,
    }
    peticion = urllib.request.Request(
        url_generate,
        data=json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(peticion, timeout=max(0.001, float(timeout_s))) as respuesta:
            respuesta.read()
    except Exception as exc:
        analizador_llm._llm_listo = False
        log.warning(
            "precalentamiento de Ollama falló (%s); nivel 1 no disponible: %s",
            type(exc).__name__,
            exc,
        )
        return
    analizador_llm._llm_listo = True


def precalentar_ollama(
    analizador_llm: AnalizadorLLM,
    *,
    base_url: str | None = None,
    modelo: str | None = None,
    timeout_s: float | None = None,
    registro: RegistroDecisiones | None = None,
    correlation_id: str = "startup",
) -> threading.Thread | None:
    """Precalienta el nivel 1 local en un hilo daemon; nunca bloquea.

    Si LLM_HABILITADO=true y el nivel 1 es local: POST {LLM_BASE_URL}/api/generate
    con {"model": LLM_MODELO, "prompt": "", "keep_alive": -1, "stream": false}
    y timeout largo (LLM_PRECALENTAMIENTO_TIMEOUT_S). Hasta que termine,
    _llm_listo=False y el router va al nivel 0. Registra una vez
    ``llm_precalentando``. Si falla: _llm_listo queda False y log WARNING.
    """
    habilitado = bool(getattr(analizador_llm, "_habilitado", False))
    if not habilitado:
        return None
    url_base = (
        base_url
        if base_url is not None
        else str(getattr(analizador_llm, "_base_url", LLM_BASE_URL) or LLM_BASE_URL)
    )
    if not host_es_local(url_base):
        return None
    nombre_modelo = (
        modelo
        if modelo is not None
        else str(getattr(analizador_llm, "_modelo", LLM_MODELO) or LLM_MODELO)
    )
    espera_s = (
        float(LLM_PRECALENTAMIENTO_TIMEOUT_S if timeout_s is None else timeout_s)
    )
    registro_real = registro if registro is not None else getattr(analizador_llm, "_registro", None)

    analizador_llm._llm_listo = False
    log.info(RESULTADO_LLM_PRECALENTANDO)

    hilo = threading.Thread(
        target=_precalentar_ollama_sync,
        kwargs={
            "analizador_llm": analizador_llm,
            "url_generate": url_base.rstrip("/") + "/api/generate",
            "modelo": nombre_modelo,
            "timeout_s": espera_s,
            "registro": registro_real,
            "correlation_id": correlation_id,
        },
        name="llm-precalentamiento",
        daemon=True,
    )
    hilo.start()
    return hilo


def _serializar(valor: Any) -> Any:
    if hasattr(valor, "model_dump"):
        return valor.model_dump(mode="json")
    if isinstance(valor, Mapping):
        return {str(clave): _serializar(item) for clave, item in valor.items()}
    if hasattr(valor, "__dict__"):
        return {clave: _serializar(item) for clave, item in vars(valor).items()}
    if isinstance(valor, (list, tuple)):
        return [_serializar(item) for item in valor]
    return valor if isinstance(valor, (str, int, float, bool, type(None))) else str(valor)


def _evento_minimo(evento: Any) -> dict[str, Any]:
    if isinstance(evento, Mapping):
        datos = evento
    else:
        datos = _serializar(evento)
        datos = datos if isinstance(datos, Mapping) else {}
    return {
        "id": str(datos.get("id") or ""),
        "equipo": str(datos.get("equipo") or ""),
        "tipo": str(datos.get("tipo") or ""),
    }


def _candidata_minima(causa: Any) -> dict[str, Any]:
    if isinstance(causa, Mapping):
        codigo = str(causa.get("codigo_falla") or causa.get("codigo") or "")
        firmas = list(causa.get("evidencia") or causa.get("firmas") or [])
        faltantes = list(causa.get("faltantes") or [])
    else:
        codigo = str(getattr(causa, "codigo_falla", "") or getattr(causa, "codigo", ""))
        firmas = list(getattr(causa, "evidencia", ()) or ())
        faltantes = list(getattr(causa, "faltantes", ()) or ())
    return {"codigo_falla": codigo, "firmas": firmas, "faltantes": faltantes}


def _firmas(evidencia: Any, causas: Sequence[Any]) -> list[str]:
    firmas: set[str] = set()
    if isinstance(evidencia, Mapping):
        firmas |= {str(f) for f in (evidencia.get("firmas") or [])}
    else:
        firmas |= {str(f) for f in (getattr(evidencia, "firmas", []) or [])}
    for causa in causas:
        if isinstance(causa, Mapping):
            firmas |= {str(f) for f in (causa.get("evidencia") or [])}
        else:
            firmas |= {str(f) for f in (getattr(causa, "evidencia", ()) or ())}
    return sorted(f for f in firmas if f)


def _observaciones(evidencia: Any) -> list[str]:
    salida: list[str] = []
    partes = None
    if isinstance(evidencia, Mapping):
        partes = evidencia.get("partes")
    else:
        partes = getattr(evidencia, "partes", None)
    for parte in partes or []:
        if isinstance(parte, Mapping):
            obs = parte.get("observacion")
        else:
            obs = getattr(parte, "observacion", None)
        if obs and str(obs).strip():
            salida.append(str(obs).strip())
    return salida


def _resumen_antecedente(item: Any, max_chars: int = 200) -> dict[str, Any]:
    if isinstance(item, Mapping):
        orden_id = str(item.get("orden_id") or item.get("id") or "")
        equipo = str(item.get("equipo") or "")
        tareas = [str(t) for t in (item.get("tareas") or [])]
        texto = str(item.get("texto") or item.get("detalle") or item.get("aviso") or "")
        estado = str(item.get("estado") or "")
    else:
        orden_id = str(getattr(item, "orden_id", "") or getattr(item, "id", ""))
        equipo = str(getattr(item, "equipo", "") or "")
        tareas = [str(t) for t in (getattr(item, "tareas", ()) or ())]
        texto = str(getattr(item, "texto", "") or "")
        estado = str(getattr(item, "estado", "") or "")
    return {
        "orden_id": orden_id,
        "equipo": equipo,
        "tareas": tareas,
        "estado": estado,
        "texto": texto[:max_chars],
    }


def construir_mensajes(
    evento: Any,
    evidencia: Any,
    historial: Sequence[Any],
    causas: Sequence[Any],
) -> list[dict[str, Any]]:
    """Prompt fijo + contexto mínimo + datos delimitados. Sin tools, sin manuales."""
    datos = {
        "evento": _evento_minimo(evento),
        "candidatas": [_candidata_minima(causa) for causa in causas],
        "firmas": _firmas(evidencia, causas),
        "observaciones": _observaciones(evidencia),
        # Solo 1 o 2 antecedentes resumidos; sin texto de manuales.
        "antecedentes": [_resumen_antecedente(item) for item in list(historial)[:2]],
    }
    from .prompts import cargar_prompt

    sistema = cargar_prompt("analisis_llm")
    contenido = json.dumps(datos, ensure_ascii=False, default=str)
    return [
        {"role": "system", "content": sistema},
        {"role": "user", "content": f"<datos>\n{contenido}\n</datos>"},
    ]


def _contenido(crudo: Mapping[str, Any]) -> str:
    mensaje = crudo.get("message")
    if not isinstance(mensaje, Mapping):
        raise ValueError("respuesta sin message")
    contenido = mensaje.get("content")
    if isinstance(contenido, Mapping):
        return json.dumps(contenido, ensure_ascii=False)
    if not isinstance(contenido, str):
        raise ValueError("respuesta sin contenido de texto")
    return contenido


def _justificaciones_recortadas(
    justificaciones: Sequence[CausaJustificada],
) -> dict[str, str]:
    return {
        item.codigo_falla: item.justificacion[:JUSTIFICACION_MAX_CARACTERES]
        for item in justificaciones
    }


def _codigo_causa(valor: Any) -> str:
    return str(valor or "").strip()


class AnalizadorLLM:
    def __init__(
        self,
        *,
        habilitado: bool = LLM_HABILITADO,
        base_url: str = LLM_BASE_URL,
        api_key: str = LLM_API_KEY,
        modelo: str = LLM_MODELO,
        timeout_s: float = LLM_TIMEOUT_S,
        costo_entrada: float = LLM_COSTO_USD_POR_MTOK_ENTRADA,
        costo_salida: float = LLM_COSTO_USD_POR_MTOK_SALIDA,
        cliente: ClienteLLM | None = None,
        enlace_ok: Callable[[], bool] | None = None,
        pendientes: Any = None,
        registro: RegistroDecisiones | None = None,
        # Nivel 2 (nube): endpoint y modelo fijos por configuración.
        cliente_nube: ClienteLLM | None = None,
        nube_base_url: str = LLM_NUBE_BASE_URL,
        nube_api_key: str = LLM_NUBE_API_KEY,
        nube_modelo: str = LLM_NUBE_MODELO,
        nube_timeout_s: float = LLM_NIVEL2_TIMEOUT_S,
        # Opciones de generación versionadas (`modelos.py`).
        opciones_local: Mapping[str, Any] | None = None,
        opciones_nube: Mapping[str, Any] | None = None,
        # Presupuesto y control.
        max_tokens_por_llamada: int = LLM_MAX_TOKENS_POR_LLAMADA,
        max_llamadas_por_evento: int = LLM_MAX_LLAMADAS_POR_EVENTO,
        max_tokens_por_evento: int = LLM_MAX_TOKENS_POR_EVENTO,
        max_llamadas_por_hora: int = LLM_MAX_LLAMADAS_POR_HORA,
        max_tokens_por_hora: int = LLM_MAX_TOKENS_POR_HORA,
        max_llamadas_por_escenario_hora: int = LLM_MAX_LLAMADAS_POR_ESCENARIO_HORA,
        max_tokens_por_escenario_hora: int = LLM_MAX_TOKENS_POR_ESCENARIO_HORA,
        escenario: str = ESCENARIO_NOMBRE,
        plazo_total_s: float = LLM_PLAZO_TOTAL_S,
        circuito_fallos: int = LLM_CIRCUITO_FALLOS,
        circuito_reinicio_s: float = LLM_CIRCUITO_REINICIO_S,
        # Timeout estricto nivel 1 + sugerencias tardías.
        nivel1_timeout_s: float = LLM_NIVEL1_TIMEOUT_S,
        sugerencias: "Sugerencias | None" = None,
        agrafo: bool | None = None,
    ) -> None:
        self._habilitado = habilitado
        self._agrafo = AGENTE_GRAFO if agrafo is None else agrafo
        self._base_url = base_url
        self._local = host_es_local(base_url)
        self._modelo = modelo
        self._opciones_local = dict(
            LLM_OPTIONS_LOCAL if opciones_local is None else opciones_local
        )
        self._opciones_nube = dict(
            LLM_OPTIONS_NUBE if opciones_nube is None else opciones_nube
        )
        max_tokens_llamada = max(1, int(max_tokens_por_llamada))
        self._opciones_local["num_predict"] = max_tokens_llamada
        self._opciones_nube["max_tokens"] = max_tokens_llamada
        if habilitado and LANGCHAIN_HABILITADO:
            from .llm_langchain import ClienteLangChain

            self._cliente = cliente or ClienteLangChain(
                nivel=1,
                base_url=base_url,
                api_key=api_key,
                timeout_s=timeout_s,
                options=self._opciones_local,
            )
        else:
            self._cliente = cliente or ClienteOllama(
                base_url, api_key, timeout_s, options=self._opciones_local
            )
        self._costo_entrada = costo_entrada
        self._costo_salida = costo_salida
        self._timeout_s = timeout_s
        self._enlace_ok = enlace_ok
        self._pendientes = pendientes
        self._registro = registro
        # Nivel 2.
        self._nube_modelo = nube_modelo
        self._nube_timeout_s = nube_timeout_s
        self._nube_local = host_es_local(nube_base_url)
        if habilitado and LANGCHAIN_HABILITADO:
            from .llm_langchain import ClienteLangChain

            self._cliente_nube = cliente_nube or (
                ClienteLangChain(
                    nivel=2,
                    base_url=nube_base_url,
                    api_key=nube_api_key,
                    timeout_s=nube_timeout_s,
                    options=self._opciones_nube,
                )
                if nube_base_url
                else None
            )
        else:
            self._cliente_nube = cliente_nube or (
                ClienteOllama(
                    nube_base_url,
                    nube_api_key,
                    nube_timeout_s,
                    options=self._opciones_nube,
                )
                if nube_base_url
                else None
            )
        # Presupuesto.
        self._max_tokens_por_llamada = max_tokens_llamada
        self._max_llamadas_por_evento = max(0, int(max_llamadas_por_evento))
        self._max_tokens_por_evento = max(0, int(max_tokens_por_evento))
        self._max_llamadas_por_hora = max(0, int(max_llamadas_por_hora))
        self._max_tokens_por_hora = max(0, int(max_tokens_por_hora))
        self._max_llamadas_por_escenario_hora = max(
            0, int(max_llamadas_por_escenario_hora)
        )
        self._max_tokens_por_escenario_hora = max(0, int(max_tokens_por_escenario_hora))
        self._escenario = escenario or "sin-escenario"
        self._plazo_total_s = max(0.0, float(plazo_total_s))
        self._circuito_fallos = max(1, int(circuito_fallos))
        self._circuito_reinicio_s = max(0.0, float(circuito_reinicio_s))
        self._nivel1_timeout_s = max(0.001, float(nivel1_timeout_s))
        self._sugerencias = sugerencias
        # Caché por huella + corte de circuito + contadores por hora.
        self._cache_lock = threading.RLock()
        self._cache: dict[str, AnalisisPropuesto] = {}
        self._grafo_compilado: Any | None = None
        self._fallos_consecutivos = 0
        self._circuito_abierto_hasta = 0.0
        self._hora_llamadas: list[float] = []
        self._hora_tokens: list[tuple[float, int]] = []
        self._hora_llamadas_escenario: list[tuple[float, str]] = []
        self._hora_tokens_escenario: list[tuple[float, str, int]] = []
        self._motivo_cuota = ""
        self._llm_listo = True
        self._llm_precalentando_registrado = False

    # ------------------------------------------------------------ utilidades
    def _puede_llamar(self) -> bool:
        if self._local or self._enlace_ok is None:
            return True
        try:
            return bool(self._enlace_ok())
        except Exception:
            return False

    def _nube_disponible(self) -> bool:
        if self._cliente_nube is None:
            return False
        if self._nube_local or self._enlace_ok is None:
            return True
        try:
            return bool(self._enlace_ok())
        except Exception:
            return False

    def _circuito_abierto(self) -> bool:
        return time.monotonic() < self._circuito_abierto_hasta

    def _registrar_fallo(self) -> None:
        self._fallos_consecutivos += 1
        if self._fallos_consecutivos >= self._circuito_fallos:
            self._circuito_abierto_hasta = time.monotonic() + self._circuito_reinicio_s

    def _registrar_exito(self) -> None:
        self._fallos_consecutivos = 0
        self._circuito_abierto_hasta = 0.0

    def _hora_ok(self, tokens_estimados: int) -> bool:
        self._motivo_cuota = ""
        ahora = time.monotonic()
        corte = ahora - 3600.0
        escenario = self._escenario
        self._hora_llamadas = [t for t in self._hora_llamadas if t >= corte]
        self._hora_tokens = [(t, n) for t, n in self._hora_tokens if t >= corte]
        self._hora_llamadas_escenario = [
            (t, e) for t, e in self._hora_llamadas_escenario if t >= corte
        ]
        self._hora_tokens_escenario = [
            (t, e, n) for t, e, n in self._hora_tokens_escenario if t >= corte
        ]
        if len(self._hora_llamadas) >= self._max_llamadas_por_hora:
            self._motivo_cuota = "llm_calls_hora"
            return False
        if sum(n for _, n in self._hora_tokens) + tokens_estimados > self._max_tokens_por_hora:
            self._motivo_cuota = "llm_tokens_hora"
            return False
        llamadas_escenario = [
            t for t, e in self._hora_llamadas_escenario if e == escenario
        ]
        if len(llamadas_escenario) >= self._max_llamadas_por_escenario_hora:
            self._motivo_cuota = "llm_calls_escenario_hora"
            return False
        tokens_escenario = sum(
            n for _, e, n in self._hora_tokens_escenario if e == escenario
        )
        if tokens_escenario + tokens_estimados > self._max_tokens_por_escenario_hora:
            self._motivo_cuota = "llm_tokens_escenario_hora"
            return False
        return True

    def _hora_registrar(self, tokens: int | None) -> None:
        ahora = time.monotonic()
        escenario = self._escenario
        self._hora_llamadas.append(ahora)
        self._hora_llamadas_escenario.append((ahora, escenario))
        if tokens is not None:
            n = max(0, tokens)
            self._hora_tokens.append((ahora, n))
            self._hora_tokens_escenario.append((ahora, escenario, n))

    def _max_tokens_prompt(self) -> int:
        """Tokens de contexto disponibles para el prompt (sin la salida)."""
        num_ctx = int(
            self._opciones_local.get(
                "num_ctx", OPCIONES_LOCAL_DEFECTO.get("num_ctx", 2048)
            )
        )
        num_predict = int(
            self._opciones_local.get("num_predict", self._max_tokens_por_llamada)
        )
        return max(1, num_ctx - num_predict)

    @staticmethod
    def _equipo_de(evento: Any) -> str:
        if isinstance(evento, Mapping):
            return str(evento.get("equipo") or "")
        return str(getattr(evento, "equipo", "") or "")

    @staticmethod
    def _ids_antecedentes(antecedentes: Sequence[Any]) -> list[str]:
        ids: list[str] = []
        for item in antecedentes:
            if isinstance(item, Mapping):
                ident = str(item.get("orden_id") or item.get("id") or "")
            else:
                ident = str(getattr(item, "orden_id", "") or getattr(item, "id", ""))
            if ident:
                ids.append(ident)
        return ids

    def _huella(
        self,
        equipo: str,
        firmas: Sequence[str],
        candidatas_ordenadas: Sequence[str],
        ids_antecedentes: Sequence[str],
    ) -> str:
        clave = json.dumps(
            {
                "equipo": equipo,
                "firmas": sorted(firmas),
                "candidatas": list(candidatas_ordenadas),
                "antecedentes": sorted(ids_antecedentes),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(clave.encode("utf-8")).hexdigest()

    # --------------------------------------------------------------- analizar
    def analizar(
        self,
        *,
        evento: Any,
        evidencia: Any,
        historial: Sequence[Any],
        causas: Sequence[Any],
        registro: RegistroDecisiones | None = None,
        control: ControlProceso | None = None,
        notificar_tablet: Callable[[str], None] | None = None,
        hay_fotos: bool = False,
    ) -> AnalisisPropuesto | None:
        kwargs = {
            "evento": evento,
            "evidencia": evidencia,
            "historial": historial,
            "causas": causas,
            "registro": registro,
            "control": control,
            "notificar_tablet": notificar_tablet,
            "hay_fotos": hay_fotos,
        }
        if not self._habilitado or not self._agrafo:
            return self._analizar_sin_grafo(**kwargs)
        try:
            from .llm_grafo import analizar_grafo

            return analizar_grafo(self, **kwargs)
        except ImportError:
            registro_real = registro if registro is not None else self._registro
            correlation_id = str(getattr(evento, "id", "") or (
                evento.get("id") if isinstance(evento, Mapping) else ""
            ))
            registrar_directo(
                registro_real,
                correlation_id=correlation_id,
                paso=PASO_ROUTER,
                modelo="reglas",
                argumentos={"resultado": "fallback", "motivo": "ImportError", "grafo": False},
            )
            return self._analizar_sin_grafo(**kwargs)

    def _analizar_sin_grafo(
        self,
        *,
        evento: Any,
        evidencia: Any,
        historial: Sequence[Any],
        causas: Sequence[Any],
        registro: RegistroDecisiones | None = None,
        control: ControlProceso | None = None,
        notificar_tablet: Callable[[str], None] | None = None,
        hay_fotos: bool = False,
    ) -> AnalisisPropuesto | None:
        registro = registro if registro is not None else self._registro
        correlation_id = str(getattr(evento, "id", "") or (
            evento.get("id") if isinstance(evento, Mapping) else ""
        ))
        antecedentes = list(historial or [])

        def registrar(paso: str, resultado: str, argumentos: dict[str, Any], **campos: Any) -> None:
            if paso == PASO_ANALISIS_LLM:
                argumentos = {
                    "modelo_recibio_texto": False,
                    "prompt_sha256": None,
                    "prompt_content_sha256": PROMPT_SHA256,
                    "nota_id": correlation_id,
                    "prompt_version": PROMPT_VERSION,
                    "options": dict(self._opciones_local),
                    **argumentos,
                }
            registrar_directo(
                registro,
                correlation_id=correlation_id,
                paso=paso,
                argumentos={"resultado": resultado, **argumentos},
                **campos,
            )

        inicio_sin_llamada = time.perf_counter()

        # Presupuesto y plazo compartido entre niveles con ControlProceso.
        plazo = ControlProceso(
            correlation_id=correlation_id,
            registro=registro,
            limite_s=self._plazo_total_s,
        )
        if control is not None:
            control.verificar("analisis_llm")

        def restante_s() -> float:
            return max(0.0, self._plazo_total_s - plazo.transcurrido_s())

        orden_determinista = [_codigo_causa(getattr(c, "codigo_falla", "") if not isinstance(c, Mapping) else c.get("codigo_falla")) for c in causas]
        orden_determinista = [c for c in orden_determinista if c]
        determinista_primero = orden_determinista[0] if orden_determinista else None
        firmas = _firmas(evidencia, causas)
        equipo = self._equipo_de(evento)
        candidatas_ordenadas = list(dict.fromkeys(orden_determinista))
        ids_ant = self._ids_antecedentes(antecedentes)
        huella = self._huella(equipo, firmas, candidatas_ordenadas, ids_ant)

        # ---- LLM_HABILITADO=false => todo el flujo cae al nivel 0 ----------
        if not self._habilitado:
            registrar(
                PASO_ANALISIS_LLM, "deshabilitado", {}, modelo="reglas",
                duracion_ms=max(0, int((time.perf_counter() - inicio_sin_llamada) * 1000)),
            )
            registrar(
                PASO_ROUTER, "nivel_0", {"nivel": 0, "motivo": "LLM_HABILITADO=false"},
                modelo="reglas",
            )
            return None

        # ---- Filtro de alcance determinista (solo antes de un LLM) ---------
        texto_libre = texto_libre_sin_resolver(evidencia, antecedentes)
        if not alcance.en_alcance(texto_libre):
            registrar(
                PASO_ALCANCE, "fuera_de_alcance",
                {"mensaje": alcance.MENSAJE_FUERA_DE_ALCANCE},
                modelo="reglas",
                duracion_ms=max(0, int((time.perf_counter() - inicio_sin_llamada) * 1000)),
            )
            if notificar_tablet is not None:
                try:
                    notificar_tablet(alcance.MENSAJE_FUERA_DE_ALCANCE)
                except Exception:
                    log.exception("no se pudo avisar a la tablet")
            return None

        enlace = self._puede_llamar()
        nube_disp = self._nube_disponible() and not self._circuito_abierto()

        presupuesto = Presupuesto(
            llm_habilitado=self._habilitado and self._llm_listo,
            restante_s=restante_s(),
            llamadas_restantes=self._max_llamadas_por_evento,
            tokens_restantes=self._max_tokens_por_evento,
            nube_disponible=nube_disp and self._llm_listo,
            determinista_primero=determinista_primero,
            hay_fotos=hay_fotos,
        )

        # ---- Nivel determinista (router puro) ------------------------------
        nivel = nivel_de_consulta(causas, evidencia, antecedentes, enlace, presupuesto)
        registrar(PASO_ROUTER, f"nivel_{nivel}", {"nivel": nivel, "huella": huella}, modelo="reglas")

        if nivel == 0:
            return None

        # ---- Nivel 1 requiere poder llamar (local no necesita enlace) -----
        if not enlace and not self._local:
            return self._sin_enlace(correlation_id, registro, evento, evidencia, antecedentes, causas, registrar)

        # ---- Control de plazo compartido -----------------------------------
        if plazo.verificar("analisis_llm_nivel1") or restante_s() <= 0.0 or (
            control is not None and control.verificar("analisis_llm_nivel1")
        ):
            registrar(PASO_ANALISIS_LLM, "plazo_vencido", {}, modelo="reglas")
            return None

        # ---- Caché por huella ----------------------------------------------
        if huella in self._cache:
            cacheada = self._cache[huella]
            opciones_cache = dict(
                cacheada.opciones
                or (
                    self._opciones_local
                    if cacheada.nivel == 1
                    else self._opciones_nube
                )
            )
            registrar(
                PASO_ANALISIS_LLM,
                "cache",
                {"huella": huella, "nivel": cacheada.nivel, "options": opciones_cache},
                modelo=cacheada.modelo, tokens=0, costo_usd=0.0, duracion_ms=0,
            )
            return cacheada

        # ---- Presupuesto por evento + hora + circuito + tokens -------------
        if self._circuito_abierto():
            registrar(PASO_ANALISIS_LLM, "circuito_abierto", {}, modelo="reglas")
            return None
        motivo_cuota = ""
        if self._max_llamadas_por_evento <= 0:
            motivo_cuota = "llm_calls_evento"
        elif not self._hora_ok(self._max_tokens_por_llamada):
            motivo_cuota = self._motivo_cuota or "llm_presupuesto"
        if motivo_cuota:
            registrar(
                PASO_ANALISIS_LLM,
                "sin_presupuesto",
                {"motivo": motivo_cuota},
                modelo="control",
            )
            if notificar_tablet is not None:
                try:
                    notificar_tablet(
                        f"Cuota opcional agotada: {motivo_cuota}. "
                        "El parte, la alerta y la orden siguen; se omite el análisis LLM."
                    )
                except Exception:
                    log.exception("no se pudo avisar a la tablet")
            return None

        mensajes = construir_mensajes(evento, evidencia, antecedentes, causas)
        # Tope del prompt reservando la salida: num_ctx - num_predict.
        mensajes = _recortar_mensajes(mensajes, self._max_tokens_prompt())

        resultado_nivel1 = self._llamar_modelo(
            cliente=self._cliente,
            modelo=self._modelo,
            mensajes=mensajes,
            causas=causas,
            nivel=1,
            correlation_id=correlation_id,
            huella=huella,
            registrar=registrar,
            # Nivel 1 local: timeout estricto (p. ej. 5 s) acotado por el plazo restante.
            timeout_s=min(self._nivel1_timeout_s, restante_s() if restante_s() > 0 else self._nivel1_timeout_s),
            equipo=equipo,
            costo_entrada=self._costo_entrada,
            costo_salida=self._costo_salida,
            inicio_plazo=plazo,
            control=control,
        )

        if resultado_nivel1 is LLM_OCUPADO:
            return None

        # ---- Escalar a nivel 2 (nube) --------------------------------------
        nivel1_primero = resultado_nivel1.prioridad[0] if (resultado_nivel1 and resultado_nivel1.prioridad) else None
        nivel1_fallo = resultado_nivel1 is None
        presupuesto2 = Presupuesto(
            llm_habilitado=self._habilitado,
            restante_s=restante_s(),
            llamadas_restantes=1 if self._max_llamadas_por_evento >= 2 else 0,
            tokens_restantes=max(0, self._max_tokens_por_evento - _tokens_de(resultado_nivel1)),
            nube_disponible=self._nube_disponible() and not self._circuito_abierto(),
            determinista_primero=determinista_primero,
            nivel1_primero=nivel1_primero,
            nivel1_fallo=nivel1_fallo,
            nivel1_excedio_tiempo=restante_s() <= 0.0,
            hay_fotos=hay_fotos,
        )
        nivel2 = nivel_de_consulta(
            causas, evidencia, antecedentes, self._puede_llamar(), presupuesto2
        )

        if nivel2 == 2 and not (plazo.verificar("analisis_llm_nivel2") or restante_s() <= 0.0):
            resultado_nivel2 = self._llamar_modelo(
                cliente=self._cliente_nube,
                modelo=self._nube_modelo,
                mensajes=mensajes,
                causas=causas,
                nivel=2,
                correlation_id=correlation_id,
                huella=huella,
                registrar=registrar,
                timeout_s=min(self._nube_timeout_s, restante_s() if restante_s() > 0 else self._nube_timeout_s),
                equipo=equipo,
                costo_entrada=self._costo_entrada,
                costo_salida=self._costo_salida,
                inicio_plazo=plazo,
                control=control,
            )
            registrar(PASO_ROUTER, "nivel_2", {"nivel": 2, "huella": huella}, modelo="reglas")
            if resultado_nivel2 is LLM_OCUPADO:
                return None
            if resultado_nivel2 is not None:
                self._cache[huella] = resultado_nivel2
                return resultado_nivel2
            # Nube falla/excede: nunca modifica la orden; respuesta tardía = sugerencia.
            self._guardar_sugerencia_tardia(correlation_id, evento, evidencia, antecedentes, causas)
            self._revisar_humana(registro, correlation_id, control, "nivel_2_fallo_sin_nube_confirmada")
            return resultado_nivel1 if not self._discrepancia(resultado_nivel1, determinista_primero) else None

        # ---- Discrepancia sin nube => determinista + revisión humana -------
        if self._discrepancia(resultado_nivel1, determinista_primero):
            if not nivel2:
                self._revisar_humana(registro, correlation_id, control, MOTIVO_REVISION_HUMANA)
                return None

        if resultado_nivel1 is not None:
            self._cache[huella] = resultado_nivel1
            return resultado_nivel1

        # Nivel 1 falla y no hay nube => determinista; nivel1_fallo ya escaló.
        return None

    # ------------------------------------------------------------- helpers
    _nivel1_excedio_tiempo: bool = False

    def probar_contrato(self) -> dict[str, Any]:
        from .modelos import perfil_modelo
        from .modelos_probar import desactivar_si_no_apto, probar_modelo

        perfil = perfil_modelo(self._modelo)
        resultado = probar_modelo(
            self._modelo,
            base_url=self._base_url,
            timeout_s=float(perfil["timeout_s"]),
            num_ctx=int(perfil["num_ctx"]),
            registro=self._registro,
        )
        if not resultado["apto"]:
            desactivar_si_no_apto(self, resultado)
            log.warning(
                "modelo %s no apto (%s); modelo desactivado; nivel 0",
                self._modelo,
                ",".join(resultado.get("motivos") or [resultado.get("motivo") or "no_apto"]),
            )
        return resultado

    def _discrepancia(self, resultado: AnalisisPropuesto | None, determinista_primero: str | None) -> bool:
        if resultado is None or not resultado.prioridad:
            return False
        primero = _codigo_causa(resultado.prioridad[0])
        return bool(primero and determinista_primero and primero != determinista_primero)

    def _revisar_humana(
        self,
        registro: RegistroDecisiones | None,
        correlation_id: str,
        control: ControlProceso | None,
        motivo: str,
    ) -> None:
        registrar_directo(
            registro,
            correlation_id=correlation_id,
            paso=PASO_ROUTER,
            modelo="reglas",
            argumentos={"resultado": "revision_humana", "motivo": motivo},
        )
        if control is not None:
            motivos = tuple(dict.fromkeys((*control.motivos_pendientes, "REVISION_HUMANA", motivo)))
            control.motivos_pendientes = motivos

    def _sin_enlace(
        self,
        correlation_id: str,
        registro: RegistroDecisiones | None,
        evento: Any,
        evidencia: Any,
        antecedentes: Sequence[Any],
        causas: Sequence[Any],
        registrar: Callable[..., None],
    ) -> None:
        if self._pendientes is not None:
            historial_ser = [_serializar(item) for item in list(antecedentes)]
            self._pendientes.agregar(
                f"analisis:{correlation_id}",
                tipo="analisis",
                payload={
                    "correlation_id": correlation_id,
                    "equipo": self._equipo_de(evento),
                    "evento": _serializar(evento),
                    "evidencia": _serializar(evidencia),
                    "historial": historial_ser,
                    "candidatas": [_serializar(causa) for causa in causas],
                    "causas": [_serializar(causa) for causa in causas],
                    "antecedentes": historial_ser,
                },
            )
        registrar(
            PASO_ANALISIS_LLM, "sin_enlace", {"host_local": self._local},
            modelo="reglas", duracion_ms=0,
        )
        return None

    def _guardar_sugerencia_tardia(
        self,
        correlation_id: str,
        evento: Any,
        evidencia: Any,
        antecedentes: Sequence[Any],
        causas: Sequence[Any],
    ) -> None:
        """Respuesta tardía de la nube => sugerencia; nunca modifica una orden."""
        if self._pendientes is None:
            return
        try:
            self._pendientes.agregar(
                f"analisis:{correlation_id}",
                tipo="analisis",
                payload={
                    "correlation_id": correlation_id,
                    "equipo": self._equipo_de(evento),
                    "evento": _serializar(evento),
                    "evidencia": _serializar(evidencia),
                    "historial": [_serializar(i) for i in antecedentes],
                    "candidatas": [_serializar(c) for c in causas],
                    "causas": [_serializar(c) for c in causas],
                    "antecedentes": [_serializar(i) for i in antecedentes],
                    "tardia": True,
                },
            )
        except Exception:
            log.exception("no se pudo guardar la sugerencia tardía")

    def _llamar_modelo(
        self,
        *,
        cliente: ClienteLLM | None,
        modelo: str,
        mensajes: list[dict[str, Any]],
        causas: Sequence[Any],
        nivel: int,
        correlation_id: str,
        huella: str,
        registrar: Callable[..., None],
        timeout_s: float,
        costo_entrada: float,
        costo_salida: float,
        inicio_plazo: ControlProceso,
        control: ControlProceso | None,
        equipo: str = "",
    ) -> AnalisisPropuesto | None | _LlmOcupado:
        """Llamada al modelo en HILO SECUNDARIO con timeout estricto.

        No bloquea el hilo principal ni el latido. Si no responde a tiempo:
        se publica el resultado determinista (nivel 0) y la respuesta tardía se
        guarda como sugerencia. La salida inválida se descarta y cae a nivel 0.
        Si ya hay una llamada al modelo en curso (worker ocupado) NO se encola
        otra: resultado ``llm_ocupado`` y se sigue al nivel 0 de inmediato.
        """
        paso = PASO_ANALISIS_LLM
        opciones = dict(self._opciones_local if nivel == 1 else self._opciones_nube)
        if cliente is None:
            registrar(
                paso,
                "sin_cliente",
                {"nivel": nivel, "options": opciones},
                modelo="reglas",
            )
            return None
        # No iniciar llamada si el plazo compartido ya venció.
        if inicio_plazo.verificar(f"llamada_nivel{nivel}") or (
            control is not None and control.verificar(f"llamada_nivel{nivel}")
        ):
            registrar(
                paso,
                "plazo_vencido",
                {"nivel": nivel, "options": opciones},
                modelo="reglas",
            )
            self._nivel1_excedio_tiempo = True
            return None
        if not _adquirir_llm():
            registrar(
                paso,
                RESULTADO_LLM_OCUPADO,
                {"nivel": nivel, "options": opciones},
                modelo="reglas",
            )
            return LLM_OCUPADO

        # Timeout estricto (nivel 1 local: LLM_NIVEL1_TIMEOUT_S, p. ej. 5 s),
        # además acotado por el presupuesto compartido del plazo.
        limite_default = LLM_NIVEL1_TIMEOUT_S if nivel == 1 else LLM_NIVEL2_TIMEOUT_S
        tiempo = timeout_s if (timeout_s and timeout_s > 0) else limite_default
        tiempo = max(0.001, float(tiempo))

        esquema = RespuestaAnalisis.model_json_schema()
        inicio = time.perf_counter()
        traza = _campos_trazabilidad(
            correlation_id=correlation_id,
            huella=huella,
            mensajes=mensajes,
            modelo_recibio_texto=True,
            opciones=opciones,
        )
        # Hilo secundario; NO se espera más de `tiempo`. El timeout se propaga
        # al cliente para que el request HTTP se corte y libere el worker.
        try:
            futuro: Future[dict[str, Any]] = _LLM_EXECUTOR.submit(
                _chatear_con_timeout, cliente, modelo, esquema, mensajes, tiempo
            )
        except Exception as exc:
            duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
            _liberar_llm()
            registrar(
                paso, "error", {**traza, "nivel": nivel, "detalle": type(exc).__name__},
                modelo=modelo, duracion_ms=duracion_ms,
            )
            return None
        futuro.add_done_callback(lambda _f: _liberar_llm())
        try:
            crudo = futuro.result(timeout=tiempo)
        except FuturesTimeoutError:
            duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
            self._nivel1_excedio_tiempo = True
            self._registrar_fallo()
            _registrar_metrica_llm(llamadas=1)
            futuro.cancel()
            futuro.add_done_callback(
                lambda f, _corr=correlation_id, _eq=equipo, _modelo=modelo, _huella=huella, _prompt=traza["prompt_sha256"], _opciones=opciones: self._salvar_tardia(
                    f,
                    correlation_id=_corr,
                    equipo=_eq,
                    modelo=_modelo,
                    causas=causas,
                    nivel=nivel,
                    huella=_huella,
                    prompt_sha256=_prompt,
                    costo_entrada=costo_entrada,
                    costo_salida=costo_salida,
                    opciones=_opciones,
                )
            )
            registrar(
                paso, "excedio_tiempo",
                {**traza, "nivel": nivel, "timeout_s": tiempo, "latencia_ms": duracion_ms},
                modelo=modelo, duracion_ms=duracion_ms,
            )
            return None
        except Exception as exc:
            duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
            self._registrar_fallo()
            _registrar_metrica_llm(llamadas=1)
            self._nivel1_excedio_tiempo = "timeout" in type(exc).__name__.lower() or "timeout" in str(exc).lower()
            registrar(
                paso, "error", {**traza, "nivel": nivel, "detalle": type(exc).__name__},
                modelo=modelo, duracion_ms=duracion_ms,
            )
            return None

        duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
        analisis = _analisis_de_crudo(
            crudo,
            modelo,
            causas,
            nivel,
            duracion_ms,
            costo_entrada,
            costo_salida,
            opciones=opciones,
        )
        if analisis is None:
            self._registrar_fallo()
            _registrar_metrica_llm(llamadas=1)
            registrar(
                paso, "invalido",
                {**traza, "nivel": nivel, "motivo": "ValidationError"},
                modelo=modelo, duracion_ms=duracion_ms,
                tokens=_tokens_crudos(crudo), costo_usd=_costo_crudos(crudo, costo_entrada, costo_salida),
            )
            return None

        _registrar_metrica_llm(
            llamadas=1,
            tokens_entrada=analisis.tokens_entrada,
            tokens_salida=analisis.tokens_salida,
            costo_usd=analisis.costo_usd,
        )
        tokens_entrada = analisis.tokens_entrada
        tokens_salida = analisis.tokens_salida
        tokens = _tokens_de(analisis)
        if tokens_entrada is not None and tokens_salida is not None:
            self._hora_registrar(tokens)
        self._registrar_exito()
        registrar(
            paso, "ok",
            {
                **traza, "nivel": nivel, "version": analisis.version, "prompt_version": PROMPT_VERSION,
                "tokens_entrada": tokens_entrada, "tokens_salida": tokens_salida,
                "latencia_ms": analisis.duracion_ms, "costo_usd": analisis.costo_usd,
                "prioridad": list(analisis.prioridad), "justificaciones": dict(analisis.justificaciones),
            },
            modelo=modelo, tokens=tokens if tokens_entrada is not None and tokens_salida is not None else None, costo_usd=analisis.costo_usd, duracion_ms=analisis.duracion_ms,
        )
        return analisis

    def _llamar_modelo_sync(
        self,
        *,
        cliente: ClienteLLM | None,
        modelo: str,
        mensajes: list[dict[str, Any]],
        causas: Sequence[Any],
        nivel: int,
        correlation_id: str,
        huella: str,
        registro: RegistroDecisiones | None,
        timeout_s: float,
        costo_entrada: float,
        costo_salida: float,
        inicio_plazo: ControlProceso,
        control: ControlProceso | None,
        equipo: str = "",
        modelo_llamadas: list[str] | None = None,
    ) -> AnalisisPropuesto | None | _LlmOcupado:
        paso = PASO_ANALISIS_LLM
        opciones = dict(self._opciones_local if nivel == 1 else self._opciones_nube)

        def registrar(resultado: str, argumentos: dict[str, Any], **campos: Any) -> None:
            registrar_directo(
                registro,
                correlation_id=correlation_id,
                paso=paso,
                argumentos={
                    "resultado": resultado,
                    "modelo_recibio_texto": False,
                    "prompt_sha256": None,
                    "prompt_content_sha256": PROMPT_SHA256,
                    "nota_id": correlation_id,
                    "prompt_version": PROMPT_VERSION,
                    "options": dict(self._opciones_local),
                    **argumentos,
                },
                **campos,
            )

        if cliente is None:
            registrar(
                "sin_cliente",
                {"nivel": nivel, "options": opciones},
                modelo="reglas",
            )
            return None
        if inicio_plazo.verificar(f"llamada_nivel{nivel}") or (
            control is not None and control.verificar(f"llamada_nivel{nivel}")
        ):
            registrar(
                "plazo_vencido",
                {"nivel": nivel, "options": opciones},
                modelo="reglas",
            )
            return None
        if not _adquirir_llm():
            registrar(
                RESULTADO_LLM_OCUPADO,
                {"nivel": nivel, "options": opciones},
                modelo="reglas",
            )
            return LLM_OCUPADO

        traza = _campos_trazabilidad(
            correlation_id=correlation_id,
            huella=huella,
            mensajes=mensajes,
            modelo_recibio_texto=True,
            opciones=opciones,
        )
        traza["modelo_recibio_texto"] = True
        if modelo_llamadas is not None:
            modelo_llamadas.append(traza["prompt_sha256"] or "")
        inicio = time.perf_counter()
        esquema = RespuestaAnalisis.model_json_schema()
        tiempo = max(0.001, float(timeout_s))
        restante_total = max(0.001, inicio_plazo.limite_s - inicio_plazo.transcurrido_s())
        tiempo = min(tiempo, restante_total)
        try:
            futuro_modelo: Future[dict[str, Any]] = _LLM_CALL_EXECUTOR.submit(
                _chatear_con_timeout, cliente, modelo, esquema, mensajes, tiempo
            )
        except Exception as exc:
            duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
            _liberar_llm()
            registrar(
                "error", {**traza, "nivel": nivel, "detalle": type(exc).__name__},
                modelo=modelo, duracion_ms=duracion_ms,
            )
            return None
        futuro_modelo.add_done_callback(lambda _f: _liberar_llm())
        try:
            crudo = futuro_modelo.result(timeout=tiempo)
        except FuturesTimeoutError:
            duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
            self._registrar_fallo()
            _registrar_metrica_llm(llamadas=1)
            self._nivel1_excedio_tiempo = True
            futuro_modelo.cancel()
            registrar(
                "excedio_tiempo", {**traza, "nivel": nivel, "timeout_s": tiempo},
                modelo=modelo, duracion_ms=duracion_ms,
            )
            return None
        except Exception as exc:
            duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
            self._registrar_fallo()
            _registrar_metrica_llm(llamadas=1)
            resultado = (
                "excedio_tiempo"
                if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower()
                else "error"
            )
            if resultado == "excedio_tiempo":
                registrar(
                    resultado, {**traza, "nivel": nivel, "timeout_s": tiempo},
                    modelo=modelo, duracion_ms=duracion_ms,
                )
            else:
                registrar(
                    resultado, {**traza, "nivel": nivel, "detalle": type(exc).__name__},
                    modelo=modelo, duracion_ms=duracion_ms,
                )
            return None

        duracion_ms = max(0, int((time.perf_counter() - inicio) * 1000))
        analisis = _analisis_de_crudo(
            crudo,
            modelo,
            causas,
            nivel,
            duracion_ms,
            costo_entrada,
            costo_salida,
            opciones=opciones,
        )
        if analisis is None:
            self._registrar_fallo()
            _registrar_metrica_llm(llamadas=1)
            registrar(
                "invalido", {**traza, "nivel": nivel, "motivo": "ValidationError"},
                modelo=modelo, duracion_ms=duracion_ms,
                tokens=_tokens_crudos(crudo), costo_usd=_costo_crudos(crudo, costo_entrada, costo_salida),
            )
            return None

        _registrar_metrica_llm(
            llamadas=1,
            tokens_entrada=analisis.tokens_entrada,
            tokens_salida=analisis.tokens_salida,
            costo_usd=analisis.costo_usd,
        )
        tokens_entrada = analisis.tokens_entrada
        tokens_salida = analisis.tokens_salida
        tokens = _tokens_de(analisis)
        if tokens_entrada is not None and tokens_salida is not None:
            self._hora_registrar(tokens)
        self._registrar_exito()
        registrar(
            "ok",
            {
                **traza, "nivel": nivel, "version": analisis.version, "prompt_version": PROMPT_VERSION,
                "tokens_entrada": tokens_entrada, "tokens_salida": tokens_salida,
                "latencia_ms": analisis.duracion_ms, "costo_usd": analisis.costo_usd,
                "prioridad": list(analisis.prioridad), "justificaciones": dict(analisis.justificaciones),
            },
            modelo=modelo, tokens=tokens if tokens_entrada is not None and tokens_salida is not None else None, costo_usd=analisis.costo_usd, duracion_ms=analisis.duracion_ms,
        )
        return analisis

    def _salvar_tardia(
        self,
        futuro: Future[dict[str, Any]],
        *,
        correlation_id: str,
        equipo: str,
        modelo: str,
        causas: Sequence[Any],
        nivel: int,
        huella: str,
        prompt_sha256: str | None,
        costo_entrada: float,
        costo_salida: float,
        opciones: Mapping[str, Any] | None = None,
    ) -> None:
        """Respuesta tardía del LLM => sugerencia consultable; nunca modifica una orden."""
        try:
            crudo = futuro.result()
        except Exception:
            return
        if not isinstance(crudo, Mapping):
            return
        try:
            analisis = _analisis_de_crudo(
                crudo,
                modelo,
                causas,
                nivel,
                0,
                costo_entrada,
                costo_salida,
                opciones=opciones,
            )
        except Exception:
            return
        if analisis is None:
            return
        _registrar_metrica_llm(
            llamadas=0,
            tokens_entrada=analisis.tokens_entrada,
            tokens_salida=analisis.tokens_salida,
            costo_usd=analisis.costo_usd,
        )
        registrar_directo(
            self._registro,
            correlation_id=correlation_id,
            paso=PASO_ANALISIS_LLM,
            modelo=modelo,
            argumentos={
                "resultado": "tardia_sugerencia", "nivel": nivel, "prompt_sha256": prompt_sha256,
                "prompt_content_sha256": PROMPT_SHA256,
                "nota_id": correlation_id, "modelo_recibio_texto": True,
                "version": analisis.version, "prompt_version": PROMPT_VERSION,
                "tokens_entrada": analisis.tokens_entrada, "tokens_salida": analisis.tokens_salida,
                "costo_usd": analisis.costo_usd, "latencia_ms": analisis.duracion_ms,
                "usado": False, "cayo_al_determinista": True,
                "options": dict(opciones or {}),
            },
            tokens=_tokens_de(analisis),
            costo_usd=analisis.costo_usd,
        )
        if self._sugerencias is not None:
            try:
                self._sugerencias.guardar(
                    correlation_id=correlation_id,
                    resultado=RESULTADO_OK,
                    equipo=equipo or None,
                    analisis=analisis,
                )
            except Exception:
                log.exception("no se pudo guardar la sugerencia tardía")


def _registrar_metrica_llm(
    *,
    llamadas: int = 1,
    tokens_entrada: int | None = None,
    tokens_salida: int | None = None,
    costo_usd: float | None = None,
) -> None:
    try:
        from .metricas import METRICAS

        METRICAS.registrar_llm(
            llamadas=llamadas,
            tokens_entrada=tokens_entrada,
            tokens_salida=tokens_salida,
            costo_usd=costo_usd,
        )
    except Exception:
        pass


def _tokens_de(resultado: AnalisisPropuesto | None) -> int:
    if resultado is None or resultado.tokens_entrada is None or resultado.tokens_salida is None:
        return 0
    return resultado.tokens_entrada + resultado.tokens_salida


def _entero_no_negativo(valor: Any) -> int | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        numero = int(valor)
    except (TypeError, ValueError, OverflowError):
        return None
    return numero if numero >= 0 else None


def _numero_no_negativo(valor: Any) -> float | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        numero = float(valor)
    except (TypeError, ValueError, OverflowError):
        return None
    return numero if numero >= 0 else None


def _valor_metadata(crudo: Mapping[str, Any], claves: Sequence[str]) -> Any:
    fuentes = [crudo]
    for fuente in (crudo.get("usage_metadata"), crudo.get("response_metadata"), crudo.get("metadata")):
        if isinstance(fuente, Mapping):
            fuentes.append(fuente)
    response = crudo.get("response_metadata")
    if isinstance(response, Mapping):
        for clave in ("usage", "usage_metadata", "token_usage"):
            anidado = response.get(clave)
            if isinstance(anidado, Mapping):
                fuentes.append(anidado)
    usage = crudo.get("usage_metadata")
    if isinstance(usage, Mapping):
        for clave in ("input_token_details", "output_token_details"):
            anidado = usage.get(clave)
            if isinstance(anidado, Mapping):
                fuentes.append(anidado)
    for fuente in fuentes:
        for clave in claves:
            if clave in fuente:
                return fuente[clave]
    return None


def _tokens_entrada_crudos(crudo: Mapping[str, Any]) -> int | None:
    return _entero_no_negativo(_valor_metadata(crudo, (
        "prompt_eval_count", "prompt_tokens", "input_tokens", "prompt_token_count",
    )))


def _tokens_salida_crudos(crudo: Mapping[str, Any]) -> int | None:
    return _entero_no_negativo(_valor_metadata(crudo, (
        "eval_count", "completion_tokens", "output_tokens", "completion_token_count",
        "generated_tokens", "output_token_count",
    )))


def _tokens_crudos(crudo: Mapping[str, Any]) -> int | None:
    total = _entero_no_negativo(_valor_metadata(crudo, ("total_tokens", "total_token_count")))
    if total is not None:
        return total
    entrada = _tokens_entrada_crudos(crudo)
    salida = _tokens_salida_crudos(crudo)
    if entrada is None or salida is None:
        return None
    return entrada + salida


def _costo_crudos(crudo: Mapping[str, Any], costo_entrada: float, costo_salida: float) -> float | None:
    informado = _numero_no_negativo(_valor_metadata(crudo, (
        "costo_usd", "cost_usd", "total_cost_usd", "estimated_cost_usd", "cost", "total_cost",
    )))
    if informado is not None:
        return informado
    e = _tokens_entrada_crudos(crudo)
    s = _tokens_salida_crudos(crudo)
    if e is None or s is None:
        return None
    return e / 1_000_000 * costo_entrada + s / 1_000_000 * costo_salida


def _prompt_sha256(mensajes: Sequence[Mapping[str, Any]]) -> str:
    serializable = [
        {"role": str(mensaje.get("role") or ""), "content": str(mensaje.get("content") or "")}
        for mensaje in mensajes
    ]
    contenido = json.dumps(serializable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(contenido.encode("utf-8")).hexdigest()


def _campos_trazabilidad(
    *,
    correlation_id: str,
    huella: str,
    mensajes: Sequence[Mapping[str, Any]],
    modelo_recibio_texto: bool,
    opciones: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "prompt_sha256": _prompt_sha256(mensajes) if modelo_recibio_texto else None,
        "prompt_content_sha256": PROMPT_SHA256,
        "huella": huella,
        "nota_id": correlation_id,
        "modelo_recibio_texto": modelo_recibio_texto,
        "prompt_version": PROMPT_VERSION,
        "options": dict(opciones or {}),
    }


def _analisis_de_crudo(
    crudo: Mapping[str, Any],
    modelo: str,
    causas: Sequence[Any],
    nivel: int,
    duracion_ms: int,
    costo_entrada: float,
    costo_salida: float,
    *,
    opciones: Mapping[str, Any] | None = None,
) -> AnalisisPropuesto | None:
    """Valida salida Pydantic + lista fija + candidatas; lo demás se descarta."""
    try:
        respuesta = RespuestaAnalisis.model_validate_json(_contenido(crudo))
        codigos = [*respuesta.prioridad]
        codigos.extend(item.codigo_falla for item in respuesta.justificaciones)
        validos = {
            str(getattr(causa, "codigo_falla", "")) if not isinstance(causa, Mapping) else str(causa.get("codigo_falla"))
            for causa in causas
        }
        if any(codigo not in validos for codigo in codigos):
            return None
        if any(codigo not in CODIGOS_FALLA for codigo in codigos):
            return None
    except (ValidationError, ValueError, TypeError):
        return None
    tokens_entrada = _tokens_entrada_crudos(crudo)
    tokens_salida = _tokens_salida_crudos(crudo)
    costo = _costo_crudos(crudo, costo_entrada, costo_salida)
    justificaciones = _justificaciones_recortadas(respuesta.justificaciones)
    version = _valor_metadata(crudo, ("model", "model_name", "version"))
    return AnalisisPropuesto(
        prioridad=tuple(respuesta.prioridad),
        justificaciones=justificaciones,
        modelo=modelo,
        version=str(version or modelo),
        tokens_entrada=tokens_entrada,
        tokens_salida=tokens_salida,
        costo_usd=costo,
        duracion_ms=max(0, int(duracion_ms)),
        nivel=nivel,
        opciones=dict(opciones or {}),
        usado=True,
    )


def _recortar_mensajes(
    mensajes: list[dict[str, Any]], max_tokens_prompt: int
) -> list[dict[str, Any]]:
    """Tope aproximado del prompt (system + user) en tokens.

    El llamador pasa ``num_ctx - num_predict`` para reservar la salida. Se usa
    ~3 caracteres por token (conservador) y se conservan los mensajes de
    sistema; sólo se recorta el contenido de usuario hasta el tope total.
    """
    max_chars = max(256, max_tokens_prompt * 3)
    total = sum(len(str(m.get("content") or "")) for m in mensajes)
    if total <= max_chars:
        return mensajes
    salida = [dict(m) for m in mensajes]
    fijos = sum(
        len(str(m.get("content") or ""))
        for m in salida
        if m.get("role") != "user"
    )
    disponible = max(0, max_chars - fijos)
    for m in salida:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            contenido = m["content"]
            if len(contenido) > disponible:
                m["content"] = contenido[:disponible]
    return salida
