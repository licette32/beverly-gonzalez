# Configuración

Variables de entorno, checkpoint de LangGraph y límites para hardware limitado. Sin valores reales: los ejemplos están en `.env.example`.

Las variables de entorno están documentadas en `.env.example`. La sección LLM incluye Nivel 1, Nivel 2 (`LLM_NUBE_*`), timeouts (`LLM_NIVEL1_TIMEOUT_S`, `LLM_NIVEL2_TIMEOUT_S`, `LLM_NUBE_TIMEOUT_S`, `LLM_PLAZO_TOTAL_S`, `LLM_TIMEOUT_S`), límites (`LLM_MAX_*`), circuito (`LLM_CIRCUITO_*`), costos, `LANGCHAIN_HABILITADO`, `AGENTE_GRAFO`, y todas las `VISION_*`; hay placeholders vacíos para claves (`LLM_API_KEY`, `LLM_NUBE_API_KEY`, `VISION_API_KEY`) y no se incluyen valores reales. Con `LLM_HABILITADO=false` todo el flujo corre en nivel 0. Con `LLM_HABILITADO=false`, `LANGCHAIN_HABILITADO=true` + `AGENTE_GRAFO=true` no habilita LLM, no importa LangChain/LangGraph ni construye el grafo. Con `LLM_HABILITADO=true`, `LANGCHAIN_HABILITADO=true` + `AGENTE_GRAFO=true` usa LangChain + LangGraph mínimo sobre `AnalizadorLLM.analizar`, sin tools; `AGENTE_GRAFO=false` conserva `AnalizadorLLM`. El grafo compilado se cachea por instancia. `GRAFO_CHECKPOINT` default `false`. Si `GRAFO_CHECKPOINT=true`, `POSTGRES_DSN` está configurado y el checkpointer puede iniciarse, LangGraph usa `PostgresSaver` (`langgraph-checkpoint-postgres`); `POSTGRES_DSN` apunta al Postgres del proyecto y `PostgresSaver.setup()` intenta crear las tablas `checkpoint*`. `analizar_grafo` pasa `configurable.thread_id` (`correlation_id`, o un id nuevo si está vacío); el plazo total incluye construcción del grafo y ejecución, con per-call timeouts acotados al restante. Si `GRAFO_CHECKPOINT=false`, no hay `POSTGRES_DSN`, o el checkpointer no puede iniciarse, el flujo determinista sigue sin checkpoint.

Checkpoint LangGraph vs. historial de negocio: si se activa checkpoint, se guarda estado del grafo y suspensiones (`interrupt`) por `thread_id`; **no** es historial de negocio. `repositorio_ordenes` sigue siendo el historial de negocio: órdenes, aprobación, estado, evento_ids, ejecutor, repuestos, reservas, cierres, habilitaciones, auditoría y reanudación de órdenes pendientes; no se reemplaza por el checkpointer y el LLM no decide seguridad, aprobación, estado ni cierre.

### Hardware limitado (8 GB RAM)

Contrato: **4 CPU + 8 GiB total**, no por contenedor. En 8 GB sin GPU, la opción mínima es `LLM_HABILITADO=false`, no iniciar Ollama, `VISION_HABILITADO=false`, `INDEXAR_PG_AL_ARRANCAR=0`. Con LLM nivel 1, `LLM_MAX_WORKERS=1`; `AGENTE_GRAFO=false` + `LANGCHAIN_HABILITADO=false` reducen orquestación pero no memoria del modelo; `GRAFO_CHECKPOINT=false` por defecto.

```powershell
$env:LLM_HABILITADO = 'true'
$env:LLM_MAX_WORKERS = '1'
$env:VISION_HABILITADO = 'false'
$env:INDEXAR_PG_AL_ARRANCAR = '0'
$env:OLLAMA_CPUS = '2'
$env:OLLAMA_MEMORY = '4g'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
$env:OLLAMA_KEEP_ALIVE = '-1'
$env:LLM_MODELO = 'qwen2.5:1.5b'
```

**Modelo por defecto:** `qwen2.5:1.5b`. **Medido en esta PC:** **3 s caliente / 17 s frío / 986 MB** (histórico, ver [docs/MEDICIONES.md](MEDICIONES.md)). Nombre/tag y opciones de generación se versionan en `agente/sistema/modelos.py`.

**Alternativa para equipos con más RAM/CPU:** `LLM_MODELO=qwen3.5:2b`. No viable medido en la PC de prueba de 8 GB (0,72 tok/s en una corrida en frío); no se afirma que corra bien en otro hardware.

**Cómo instalarlo:**

```powershell
docker compose exec ollama ollama pull <modelo>
```

`<modelo>` = `qwen2.5:1.5b` o `qwen3.5:2b`. Si el modelo no está instalado, el sistema cae al **nivel 0 determinista** (diseño, no un error). El modelo efectivo es el de `docker compose exec ollama ollama list`; `LLM_MODELO` debe coincidir con un modelo ya presente.

Cambios `ChatOllama`: `temperature=0`, `seed=42`, `num_ctx=2048`, `num_predict=1024`, `num_thread=2`, `keep_alive=-1`, `reasoning=false`. Nombre/tag y opciones se versionan en `agente/sistema/modelos.py`; `num_predict` se ata a `LLM_MAX_TOKENS_POR_LLAMADA`. El prompt se recorta a `num_ctx - num_predict = 1024` tokens (3072 caracteres a 3 chars/token), así que 1024 de prompt + 1024 de salida no se pisan. `num_ctx` más chico puede recortar contexto; `num_predict` insuficiente puede dejar JSON incompleto. `reasoning=false`, `num_ctx`, `num_predict`, `num_thread`, `OLLAMA_KEEP_ALIVE=-1`, `OLLAMA_MEMORY=4g`, `OLLAMA_CPUS=2`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `LLM_MAX_WORKERS=1`. Efectos **SUPUESTO/no medido**; verificar `tormenta-perfecta`, `ataque`, latencia, `prompt_eval_count`, `eval_count`, aciertos y `docker stats`. `OLLAMA_KEEP_ALIVE=-1` mantiene el modelo cargado; usar `5m` reduce memoria inactiva, pero el arranque en frío puede exceder `LLM_NIVEL1_TIMEOUT_S`, y el timeout de nivel 1 es 5 s. El arranque en frío medido es 17 s; verificar en hardware real.

**Límites `docker-compose.yml` + `docker-compose.llm.yml`:** `agente` `cpus=1.5`, `memory=1g`; `postgres` `cpus=0.5`, `memory=512m`. `agente`+Postgres `2.0 CPU` + `1.5 GiB`. Con Ollama `2` + `4g`, `agente`+Postgres+Ollama `4.0 CPU` + `5.5 GiB`; memoria por límites `5.5g`, con `4.0 CPU`. **Suma de CPU `4.0`; memoria por límites `5.5g`.** Cumplir `4` + `8` total con `planta-*` sólo si el resto de servicios no supera `memoria restante 2.5g` y `CPU disponible`; verificar `docker stats`, `planta-*`, otros servicios y no subir por contenedor. Sin Ollama (`LLM_HABILITADO=false`, no iniciarlo), `agente`+Postgres queda en `2.0` + `1.5`; esto no apaga `faster-whisper`, `VISION`, `PHOTO`, `RAG`, checkpoint ni resto salvo lo indicado.

Checkpoint de LangGraph está **desactivado por defecto** (`GRAFO_CHECKPOINT=false`): el estado contiene objetos no serializables (`inicio_plazo`, `control`, `registro`, `notificar_tablet`, `evento`, `evidencia`; también `ControlProceso`), y activar checkpoint puede registrar `TypeError` / fallar serialización en `analisis_llm`, sumando al circuit breaker. No se afirma checkpoint activo ni recuperable para `analizar_grafo`; test `test_grafo_con_checkpointer_real_devuelve_resultado_memorysaver` queda `xfail(strict=False)`. El historial de negocio sigue en `repositorio_ordenes`.
