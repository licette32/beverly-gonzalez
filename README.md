<div align="center">

# Agente de planta

![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker_Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16_%2B_pgvector-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![MQTT](https://img.shields.io/badge/MQTT-Mosquitto-660066?style=for-the-badge&logo=eclipsemosquitto&logoColor=white)
![Whisper](https://img.shields.io/badge/faster--whisper-base_int8-444444?style=for-the-badge)
![Ollama nivel 1](https://img.shields.io/badge/Ollama-nivel_1_local-FFA116?style=for-the-badge)
![NVIDIA nivel 2](https://img.shields.io/badge/NVIDIA-nivel_2_opcional-76B900?style=for-the-badge&logo=nvidia&logoColor=white)

[Informe](INFORME.md) · [Decisiones](docs/DECISIONES.md) · [Mediciones](docs/MEDICIONES.md) · [Límites](docs/LIMITES.md) · [Seguridad](docs/SEGURIDAD.md)

Trabajo práctico de la Academia Novit 2026 · Desarrollo de Agentes IA y Software Agéntico

</div>

---

## Resumen

Agente para una planta de inyección de agua de un yacimiento petrolero. El operador dicta por voz lo que ve en la recorrida (presiones, temperaturas, pérdidas) y el sistema arma el parte, avisa en el momento si hay una condición insegura, prepara la orden de trabajo cuando detecta una anomalía y registra el cierre del trabajo. Funciona aunque se corte el enlace de datos, algo que en esa planta pasa durante horas.

Para ser rápido, barato y predecible resuelve casi todo con reglas en código y recurre a un modelo de lenguaje, local o en la nube, solo cuando las reglas no alcanzan.

---

## Arquitectura

```mermaid
flowchart LR
    subgraph CURSO["Entorno del curso"]
        SIM[["sim<br/>API y audios"]]
        BROKER[["broker MQTT"]]
        ENLACE[["enlace<br/>proxy"]]
    end

    subgraph PC["PC de planta"]
        AGENTE[["agente<br/>Whisper, detección, parte, órdenes,<br/>router de tres niveles"]]
        PG[("postgres 16 + pgvector")]
        OLLAMA["Ollama (nivel 1, opcional)"]
    end

    NUBE["NVIDIA (nivel 2, opcional)"]

    BROKER -- "notas, respuestas, sensores y cierres" --> AGENTE
    SIM -- "audio y fotos" --> AGENTE
    AGENTE -- "eventos, órdenes, tablet y estado" --> BROKER
    AGENTE <--> PG
    AGENTE -. "ambigüedad con texto libre" .-> OLLAMA
    AGENTE -. "solo con enlace" .-> ENLACE --> NUBE
```

---

## Flujo

```mermaid
sequenceDiagram
    participant Op as Operador
    participant Ag as Agente
    participant Br as Broker (planta)
    participant L1 as Ollama (nivel 1)
    participant L2 as NVIDIA (nivel 2)

    Op->>Br: nota de voz
    Br->>Ag: nota
    Ag->>Ag: transcribe (Whisper local)
    Ag->>Ag: detecta S1-S4 (reglas)
    alt condición insegura
        Ag->>Br: alerta de seguridad + aviso a la tablet
    end
    Ag->>Op: borrador del parte, pregunta si hay ambigüedad
    Op->>Ag: confirma o corrige
    Ag->>Br: evento (Sin novedad o Escalado)

    opt evento Escalado
        Ag->>Ag: causas, manuales e historial (nivel 0)
        alt ambigüedad con texto libre
            Ag->>L1: consulta mínima (candidatas y firmas)
            opt el nivel 1 discrepa o falla, y hay enlace
                Ag->>L2: verificación
            end
        end
        Ag->>Ag: reglas de aprobación y revisor
        Ag->>Br: orden (aprobada o pendiente de aprobación)
    end

    Note over Ag: sin enlace: lo que debe salir queda en la cola persistida y se procesa en orden al volver
    Op->>Ag: cierre por voz
    Ag->>Br: orden Ejecutada, luego Cerrada o Certificada
```

---

## Qué corre en la planta y qué en la nube

Un LLM se llama solo si tiene información nueva que las reglas no pueden leer. El nivel de cada caso lo decide código determinista (`router.py`), nunca un modelo.

| Tarea | Dónde | Nivel |
|---|---|---|
| Transcripción | PC de planta, `faster-whisper base int8` | no LLM, siempre local |
| Extracción del parte, respuestas del operador, alerta de seguridad, reglas de aprobación y cierre | PC de planta | 0, sin modelo |
| Análisis de causas | Reglas; si hay ambigüedad con texto libre, Ollama local; si el nivel 1 discrepa o falla y hay enlace, NVIDIA | 0 → 1 → 2 |
| Visión de fotos | Opcional, apagada por defecto; sin enlace o sin modelo queda en cola persistida | opcional |

**Por qué así.** La seguridad, el parte y la aprobación tienen que funcionar sin enlace y con latencia predecible, por eso son código. El nivel 1 es local porque no cuesta, no depende del enlace y es el respaldo natural cuando se corta. La nube se reserva para verificar y para lo que el nivel local no resuelve, y solo se usa con enlace y presupuesto. Sin nube, un desacuerdo queda con el resultado determinista y la orden va a revisión humana con el motivo. Plazo duro de 15 s por evento, compartido entre niveles. La respuesta tardía nunca modifica una orden ya publicada: queda como sugerencia (`python -m sistema.cli sugerencias`).

**Sin enlace.** El parte, la detección y la alerta siguen funcionando. Lo que debe salir queda en una cola persistida (`cola_salida`, volumen `agente_estado`) y se procesa en orden al volver el enlace. `pendientes_sincronizar` sube durante el corte y vuelve a 0.

**Qué datos salen a la nube.** Solo en el nivel 2: candidatas, firmas y antecedentes resumidos, nunca el audio.

**Restricciones de alcance.** Prompt fijo, datos delimitados, sin herramientas, salida cerrada con códigos de lista fija, filtro de alcance previo y topes de llamadas y costo. El agente no sirve para otra cosa que partes de la planta.

---

## Cómo levantarlo

Requisitos: Docker con Compose y Python 3.11+.

```bash
# 1. Planta del curso (broker, enlace, sim, visor)
git clone https://github.com/NovitSoftware/academia2026-tp
docker compose -p planta -f academia2026-tp/docker-compose.yml up -d broker enlace sim visor

# 2. Agente + Postgres
docker compose -p alumno-novit up -d --build

# 3. Opcional: nivel 1 local
docker compose -f docker-compose.llm.yml --profile llm up -d ollama
```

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

**Modelo por defecto:** `qwen2.5:1.5b`. **Medido en esta PC:** **3 s caliente / 17 s frío / 986 MB** (histórico, ver [docs/MEDICIONES.md](docs/MEDICIONES.md)). Nombre/tag y opciones de generación se versionan en `agente/sistema/modelos.py`.

**Alternativa para equipos con más RAM/CPU:** `LLM_MODELO=qwen3.5:2b`. No viable medido en la PC de prueba de 8 GB (0,72 tok/s en una corrida en frío); no se afirma que corra bien en otro hardware.

**Cómo instalarlo:**

```powershell
docker compose exec ollama ollama pull <modelo>
```

`<modelo>` = `qwen2.5:1.5b` o `qwen3.5:2b`. Si el modelo no está instalado, el sistema cae al **nivel 0 determinista** (diseño, no un error). El modelo efectivo es el de `docker compose exec ollama ollama list`; `LLM_MODELO` debe coincidir con un modelo ya presente.

Cambios `ChatOllama`: `temperature=0`, `seed=42`, `num_ctx=2048`, `num_predict=1024`, `num_thread=2`, `keep_alive=-1`, `reasoning=false`. Nombre/tag y opciones se versionan en `agente/sistema/modelos.py`; `num_predict` se ata a `LLM_MAX_TOKENS_POR_LLAMADA`. El prompt se recorta a `num_ctx - num_predict = 1024` tokens (3072 caracteres a 3 chars/token), así que 1024 de prompt + 1024 de salida no se pisan. `num_ctx` más chico puede recortar contexto; `num_predict` insuficiente puede dejar JSON incompleto. `reasoning=false`, `num_ctx`, `num_predict`, `num_thread`, `OLLAMA_KEEP_ALIVE=-1`, `OLLAMA_MEMORY=4g`, `OLLAMA_CPUS=2`, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, `LLM_MAX_WORKERS=1`. Efectos **SUPUESTO/no medido**; verificar `tormenta-perfecta`, `ataque`, latencia, `prompt_eval_count`, `eval_count`, aciertos y `docker stats`. `OLLAMA_KEEP_ALIVE=-1` mantiene el modelo cargado; usar `5m` reduce memoria inactiva, pero el arranque en frío puede exceder `LLM_NIVEL1_TIMEOUT_S`, y el timeout de nivel 1 es 5 s. El arranque en frío medido es 17 s; verificar en hardware real.

**Límites `docker-compose.yml` + `docker-compose.llm.yml`:** `agente` `cpus=1.5`, `memory=1g`; `postgres` `cpus=0.5`, `memory=512m`. `agente`+Postgres `2.0 CPU` + `1.5 GiB`. Con Ollama `2` + `4g`, `agente`+Postgres+Ollama `4.0 CPU` + `5.5 GiB`; memoria por límites `5.5g`, con `4.0 CPU`. **Suma de CPU `4.0`; memoria por límites `5.5g`.** Cumplir `4` + `8` total con `planta-*` sólo si el resto de servicios no supera `memoria restante 2.5g` y `CPU disponible`; verificar `docker stats`, `planta-*`, otros servicios y no subir por contenedor. Sin Ollama (`LLM_HABILITADO=false`, no iniciarlo), `agente`+Postgres queda en `2.0` + `1.5`; esto no apaga `faster-whisper`, `VISION`, `PHOTO`, `RAG`, checkpoint ni resto salvo lo indicado.

### Cómo probarlo

```bash
python -m pytest tests -q
docker compose -p alumno-novit logs agente --tail 30
docker compose -p planta exec broker mosquitto_sub -t "sistema/#" -v
```

---

## Mediciones

Solo se reportan números medidos; lo demás figura como `SUPUESTO` o `no medido`. **Requisito de planta:** 4 CPU + 8 GiB. **Condiciones históricas de medición:** notebook de 2 núcleos / 4 hilos, 8 GB, sin GPU dedicada. Método y detalle en [docs/MEDICIONES.md](docs/MEDICIONES.md).

| Componente | Latencia | Tokens | RAM | Estado |
|---|---|---|---|---|
| Nivel 0 (reglas) | ≈0 | 0 | — | medido |
| Nivel 1, Ollama `qwen2.5:1.5b` | 3 s caliente / 17 s frío | según llamada | 114,6 MiB en reposo / 538,8 MiB cargado | medido |
| Nivel 2, NVIDIA `nemotron-3.5-lightning-30b-a3b` | 8,29 s (1 muestra) | 34 entrada / 50 salida | remoto | medido, 1 muestra |
| Whisper `base` int8, beam 5 | 5,41 s para una nota de 11,24 s | no aplica | — | medido |
| Contenedor `agente` / `postgres` | — | — | 298,1 / 57,3 MiB | medido |

Costos, matriz de capacidades y resultados del corregidor: ver [INFORME.md](INFORME.md).

---

## Límites conocidos

El escenario `sin-luz` no genera la orden de la falla F07 (cartucho roto): es una regla de negocio pendiente. Detalle en [docs/LIMITES.md](docs/LIMITES.md).

Checkpoint de LangGraph está **desactivado por defecto** (`GRAFO_CHECKPOINT=false`): el estado contiene objetos no serializables (`inicio_plazo`, `control`, `registro`, `notificar_tablet`, `evento`, `evidencia`; también `ControlProceso`), y activar checkpoint puede registrar `TypeError` / fallar serialización en `analisis_llm`, sumando al circuit breaker. No se afirma checkpoint activo ni recuperable para `analizar_grafo`; test `test_grafo_con_checkpointer_real_devuelve_resultado_memorysaver` queda `xfail(strict=False)`. El historial de negocio sigue en `repositorio_ordenes`.

---

<div align="center">

Desarrollado por **Beverly Gonzalez Casanova** ([@licette32](https://github.com/licette32)) · Academia Novit 2026

</div>