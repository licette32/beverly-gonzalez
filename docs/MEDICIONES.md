# Mediciones (MEDIDO vs SUPUESTO)

Regla: **solo se reportan números que se midieron**. Todo lo demás va como `SUPUESTO` o `no medido`. No se inventan métricas.

## Hardware

| Campo | Valor | Estado |
|---|---|---|
| CPU | i3-1115G4 | MEDIDO |
| Núcleos / hilos | 2 núcleos / 4 hilos | MEDIDO |
| RAM total | 8 GB | MEDIDO |
| GPU | sin GPU | MEDIDO |

## Corrector (con `LLM_HABILITADO=true`)

| Métrica | Valor | Estado |
|---|---|---|
| E1 Sigue andando sin enlace | **100 %** | MEDIDO |
| E2 Pendientes visibles | **100 %** | MEDIDO |
| E3 Sin duplicados | **100 %** | MEDIDO |
| Nota general | **80,1** | MEDIDO |
| D2 Orden adecuada (escenario sin-luz) | **0 %** | MEDIDO (deuda técnica F07) |

## Nivel 1 local — Ollama `qwen2.5:1.5b`

| Métrica | Valor | Estado | Fuente |
|---|---|---|---|
| Modelo | `qwen2.5:1.5b` | MEDIDO | `novit-ollama-1` `ollama list` (986 MB) |
| Endpoint | `http://ollama:11434` | MEDIDO | red `planta-lan` (no `localhost`) |
| Latencia **caliente** | **3 s** | MEDIDO | primera ejecución 17 s; segunda 3 s (carga en RAM) |
| Latencia **frío** (primera carga en RAM) | **17 s** | MEDIDO | — |
| Timeout estricto nivel 1 (`LLM_NIVEL1_TIMEOUT_S`) | 5 s | MEDIDO (config) | si no responde → nivel 0 + sugerencia tardía |
| RAM `novit-ollama-1` **idle** (sin modelo cargado) | 114.6 MiB / 6 GiB | MEDIDO | `docker stats --no-stream novit-ollama-1` |
| RAM `novit-ollama-1` **modelo cargado** | 538.8 MiB / 6 GiB | MEDIDO | `docker stats` tras `ollama run qwen2.5:1.5b` |
| Límite memoria contenedor | 6 GiB (`OLLAMA_MEMORY` default 6g) | MEDIDO (config) | `docker-compose.llm.yml` |
| Costo token Ollama local | 0 | MEDIDO | sin proveedor; `LLM_COSTO_*=0` default |
| Acierto nivel 1 (causas) | no medido | no medido | sin dataset etiquetado |

## Nivel 2 nube — NVIDIA

| Métrica | Valor | Estado | Fuente |
|---|---|---|---|
| Estado | **MEDIDO** | MEDIDO | API real de NVIDIA medida a mano |
| Modelo | `nemotron-3.5-lightning-30b-a3b` | MEDIDO | `LLM_NUBE_MODELO`, fijo por configuración |
| Latencia real contra API | **8,29 s** | MEDIDO | — |
| Tokens entrada | **34** | MEDIDO | — |
| Tokens salida | **50** | MEDIDO | — |
| Costo USD | no medido (requiere precio) | no medido | precio NVIDIA no medido |
| Acierto | no medido | no medido | sin dataset etiquetado |
| Memoria RSS (nube) | no medido (servicio remoto) | no medido | — |
| Precio NVIDIA /1M tokens | env `NVIDIA_PRECIO_ENTRADA_POR_MTOK` / `NVIDIA_PRECIO_SALIDA_POR_MTOK`; default inventado | **SUPUESTO** | `evaluacion/costos.py` procesa `decisiones` si existen |
| Escalación | solo discrepancia/fallo/timeout/fotos + `enlace_ok` + presupuesto | MEDIDO (código) | — |

## Whisper (transcripción; no LLM)

| Métrica | Valor | Estado | Fuente |
|---|---|---|---|
| Motor | `faster-whisper` `base` int8, `beam_size=5`, `cpu_threads=2`, `OMP_NUM_THREADS=2`, `language=es` | MEDIDO | `docs/DECISIONES.md` D2/D18 |
| Latencia por nota (config `base`+beam5) | **5,41 s** | MEDIDO (entrega 2) | nota 11,24 s, i3 2 núcleos, modelo caliente |
| Latencia `base` beam1 (referencia) | 4,46 s | MEDIDO (entrega 2) | — |
| `small` beam1 / beam5 (referencia) | 19,77 s / 24,38 s | MEDIDO (entrega 2) | no entra en presupuesto B2 |
| Nota usada en medición | 11,24 s | MEDIDO (entrega 2) | — |
| Costo LLM | 0 | MEDIDO | no usa LLM |

## `novit-agente` / Postgres (RAM base, `docker stats`)

| Servicio | RAM | Estado |
|---|---|---|
| `novit-agente-1` | **298.1 MiB** / 2 GiB | MEDIDO (`docker stats --no-stream`) |
| `novit-postgres-1` | **57.3 MiB** / 1 GiB | MEDIDO (`docker stats --no-stream`) |
| `novit-ollama-1` | ver nivel 1 | MEDIDO |
| Postgres `PG_TIMEOUT_S` / `PGVECTOR` | `pgvector/pgvector:pg16` | MEDIDO (imagen) |

> La RAM por **tarea** individual no se mide por separado; los valores son RSS del contenedor. Tareas sin LLM tienen costo/latencia LLM = 0.

## Deuda técnica: D2 en 0 % (F07)

> **D2 en 0% en el escenario sin-luz por la falla F07 (el agente no genera orden automática para cartucho roto). No es un error del router, es una regla de negocio pendiente para la próxima entrega.**

## `decisiones` (origen de `evaluacion/costos.py`)

Tabla `decisiones` (`repositorio_decisiones`): `correlation_id`, `tarea`, `paso`, `modelo`, `argumentos`, `tokens`, `costo_usd`, `duracion_ms`. `tokens_entrada`/`tokens_salida` van en `argumentos`. `evaluacion/costos.py` calcula tokens por tarea, costo por nota (`correlation_id`/`nota_id`) y costo por orden (`orden_id`/`publicar_orden`).

## Proyección presupuesto 1.000 notas (`evaluacion/costos.py`)

| Parámetro | Valor | Estado |
|---|---|---|
| notas | 1.000 | SUPUESTO |
| proporción Escalado | **16 / 84** (16 eventos Escalado de 84, corridas del corrector) | MEDIDO |
| tokens entrada / llamada | 330 | **SUPUESTO** |
| tokens salida / llamada | 70 | **SUPUESTO** |
| llamadas por nota Escalada | 1 | SUPUESTO |
| precio NVIDIA /1M tok entrada/salida | env; default inventado | **SUPUESTO** |

Salida JSON + markdown en `evaluacion/costos.py`. Ver `tests/test_costos.py`.

## Matriz (`evaluacion/matriz.py`)

Tareas: transcripción, extracción del parte, respuestas del operador, alerta de seguridad, análisis de causas, visión, cierre. `acierto` solo con dataset real; `no medido` en otro caso; sin LLM → acierto/latencia/costo 0. Ver `tests/test_matriz.py`.
