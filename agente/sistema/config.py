import os

from .modelos import (
    MODELO_LOCAL_DEFECTO,
    MODELO_NUBE_DEFECTO,
    OPCIONES_LOCAL_DEFECTO,
    OPCIONES_NUBE_DEFECTO,
)

MQTT_HOST = os.getenv("MQTT_HOST", "broker")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
SISTEMA = os.getenv("SISTEMA_NOMBRE", "pia3-agente-planta")
HEARTBEAT_S = int(os.getenv("HEARTBEAT_S", "30"))
ENLACE_SONDA_URL = os.getenv("ENLACE_SONDA_URL", "http://enlace:8081/estado")
ENLACE_SONDA_TIMEOUT_S = float(os.getenv("ENLACE_SONDA_TIMEOUT_S", "2"))
ENLACE_SONDA_INTERVALO_S = float(os.getenv("ENLACE_SONDA_INTERVALO_S", "5"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
PLANTA_BASE_URL = os.getenv("PLANTA_BASE_URL", "http://sim:8100")
AUDIO_TIMEOUT_S = float(os.getenv("AUDIO_TIMEOUT_S", "60"))
AUDIO_INTENTOS = int(os.getenv("AUDIO_INTENTOS", "3"))
PHOTO_TIMEOUT_S = float(os.getenv("PHOTO_TIMEOUT_S", os.getenv("AUDIO_TIMEOUT_S", "60")))
PHOTO_INTENTOS = int(os.getenv("PHOTO_INTENTOS", os.getenv("AUDIO_INTENTOS", "3")))
VISION_HABILITADO = os.getenv("VISION_HABILITADO", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
VISION_BASE_URL = os.getenv("VISION_BASE_URL", os.getenv("LLM_BASE_URL", "http://localhost:11434"))
VISION_API_KEY = os.getenv("VISION_API_KEY", os.getenv("LLM_API_KEY", ""))
VISION_MODELO = os.getenv("VISION_MODELO", "qwen3.5:4b")
VISION_TIMEOUT_S = float(os.getenv("VISION_TIMEOUT_S", os.getenv("LLM_TIMEOUT_S", "120")))
POSTGRES_DSN = os.getenv("POSTGRES_DSN", "")
POSTGRES_REINTENTO_S = float(os.getenv("POSTGRES_REINTENTO_S", "2"))
EMBEDDING_DIM = int(os.getenv("EMBEDDING_DIM", "4096"))
PG_TIMEOUT_S = float(os.getenv("PG_TIMEOUT_S", "5"))
INDEXAR_PG_AL_ARRANCAR = os.getenv("INDEXAR_PG_AL_ARRANCAR", "1")
CATALOGO_TIMEOUT_S = float(os.getenv("CATALOGO_TIMEOUT_S", "5"))
HISTORIAN_TIMEOUT_S = float(os.getenv("HISTORIAN_TIMEOUT_S", "5"))
HISTORIAL_TIMEOUT_S = float(os.getenv("HISTORIAL_TIMEOUT_S", "5"))
PREGUNTA_TIMEOUT_S = float(os.getenv("PREGUNTA_TIMEOUT_S", "60"))
LLM_HABILITADO = os.getenv("LLM_HABILITADO", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
LANGCHAIN_HABILITADO = os.getenv("LANGCHAIN_HABILITADO", "true").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
AGENTE_GRAFO = os.getenv("AGENTE_GRAFO", "true").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
GRAFO_CHECKPOINT = os.getenv("GRAFO_CHECKPOINT", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODELO = os.getenv("LLM_MODELO", MODELO_LOCAL_DEFECTO)
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "120"))
LLM_COSTO_USD_POR_MTOK_ENTRADA = float(
    os.getenv("LLM_COSTO_USD_POR_MTOK_ENTRADA", "0")
)
LLM_COSTO_USD_POR_MTOK_SALIDA = float(
    os.getenv("LLM_COSTO_USD_POR_MTOK_SALIDA", "0")
)
# Nivel 1: agente alcanza Ollama local en la red planta-lan (no localhost).
# El default seguro por seguridad es LLM_HABILITADO=false en .env.example,
# pero el flujo funciona con LLM_HABILITADO=true.
LLM_BASE_URL_LOCAL_DEFECTO = "http://ollama:11434"
# Nivel 2 (nube): endpoint y modelo fijos por configuración; nada de la
# entrada puede cambiarlos. Vacío => nube no disponible.
LLM_NUBE_BASE_URL = os.getenv("LLM_NUBE_BASE_URL", "")
LLM_NUBE_API_KEY = os.getenv("LLM_NUBE_API_KEY", "")
LLM_NUBE_MODELO = os.getenv("LLM_NUBE_MODELO", MODELO_NUBE_DEFECTO)
LLM_NUBE_TIMEOUT_S = float(os.getenv("LLM_NUBE_TIMEOUT_S", "8"))
# Presupuesto conservador por defecto (todo overridable por entorno).
LLM_MAX_TOKENS_POR_LLAMADA = int(
    os.getenv("LLM_MAX_TOKENS_POR_LLAMADA", str(OPCIONES_LOCAL_DEFECTO["num_predict"]))
)
# Opciones efectivas de generación, versionadas en `modelos.py`. El tope de
# salida queda atado a LLM_MAX_TOKENS_POR_LLAMADA para no exceder el presupuesto.
LLM_OPTIONS_LOCAL: dict[str, object] = {
    **OPCIONES_LOCAL_DEFECTO,
    "num_predict": LLM_MAX_TOKENS_POR_LLAMADA,
}
LLM_OPTIONS_NUBE: dict[str, object] = {
    **OPCIONES_NUBE_DEFECTO,
    "max_tokens": LLM_MAX_TOKENS_POR_LLAMADA,
}
LLM_MAX_LLAMADAS_POR_EVENTO = int(os.getenv("LLM_MAX_LLAMADAS_POR_EVENTO", "2"))
LLM_MAX_TOKENS_POR_EVENTO = int(os.getenv("LLM_MAX_TOKENS_POR_EVENTO", "4096"))
LLM_MAX_LLAMADAS_POR_HORA = int(os.getenv("LLM_MAX_LLAMADAS_POR_HORA", "60"))
LLM_MAX_TOKENS_POR_HORA = int(os.getenv("LLM_MAX_TOKENS_POR_HORA", "100000"))
LLM_PLAZO_TOTAL_S = float(os.getenv("LLM_PLAZO_TOTAL_S", "15"))
# Timeout estricto de nivel 1 (LLM local). Pasado esto: publicar nivel 0 y
# guardar la respuesta tardía como sugerencia. El hilo principal/latido no se bloquea.
LLM_NIVEL1_TIMEOUT_S = float(os.getenv("LLM_NIVEL1_TIMEOUT_S", "5"))
LLM_NIVEL2_TIMEOUT_S = float(os.getenv("LLM_NIVEL2_TIMEOUT_S", os.getenv("LLM_NUBE_TIMEOUT_S", "8")))
# Hilos secundarios para llamadas al LLM (nunca bloquean hilo principal/latido).
LLM_MAX_WORKERS = int(os.getenv("LLM_MAX_WORKERS", "1"))
# Precalentamiento de Ollama en segundo plano (nivel 1 local): timeout largo.
LLM_PRECALENTAMIENTO_TIMEOUT_S = float(os.getenv("LLM_PRECALENTAMIENTO_TIMEOUT_S", "900"))
LLM_CIRCUITO_FALLOS = int(os.getenv("LLM_CIRCUITO_FALLOS", "3"))
LLM_CIRCUITO_REINICIO_S = float(os.getenv("LLM_CIRCUITO_REINICIO_S", "30"))
TRANSCRIPCION_LIMITE_S = float(os.getenv("TRANSCRIPCION_LIMITE_S", "90"))
MAX_CORRECCIONES = int(os.getenv("MAX_CORRECCIONES", "5"))
SENSORES_HORIZONTE_HORAS = float(os.getenv("SENSORES_HORIZONTE_HORAS", "6"))
SENSORES_MAX_LECTURAS = int(os.getenv("SENSORES_MAX_LECTURAS", "500"))
SENSORES_ANOMALIA_VENTANA_MIN = float(
    os.getenv("SENSORES_ANOMALIA_VENTANA_MIN", "30")
)
SENSORES_ANOMALIA_MINIMO = int(os.getenv("SENSORES_ANOMALIA_MINIMO", "6"))
SENSORES_ANOMALIA_SPAN_MIN = float(os.getenv("SENSORES_ANOMALIA_SPAN_MIN", "10"))

MANUALES_TIMEOUT_S = float(os.getenv("MANUALES_TIMEOUT_S", "15"))
MANUALES_TEXTO_MAX = int(os.getenv("MANUALES_TEXTO_MAX", "400"))
FLUJO_LIMITE_S = float(os.getenv("FLUJO_LIMITE_S", "600"))
REINTENTOS_TOOL_LECTURA = int(os.getenv("REINTENTOS_TOOL_LECTURA", "2"))
ESPERA_REINTENTO_TOOL_S = float(os.getenv("ESPERA_REINTENTO_TOOL_S", "0.5"))
UMBRAL_LOOP_PASOS = int(os.getenv("UMBRAL_LOOP_PASOS", "3"))
MANUALES_TIPOS = frozenset({"manual_fabricante", "manual_operadora"})
MANUALES_DOCS = frozenset({"TX350-D", "MBP-4", "FC48-3"})

# Secciones dedicadas a modelos o plantas que no aplican a PIA-3 (Anexo,
# "trampas del corpus"). No incluye secciones mixtas como TX350-D §1.1/§2.1,
# MBP-4 §1.1/§5.3, FC48-3 §2.1 o CT-SVP-2025 §1.1: mezclan contenido valido
# con menciones a otros modelos y se devuelven completas.
MANUALES_SECCIONES_EXCLUIDAS = frozenset(
    {
        "TX350-D §3.3",
        "MBP-4 §17",
        "MBP-4 §17.1",
        "MBP-4 §17.2",
        "MBP-4 §17.3",
    }
)
