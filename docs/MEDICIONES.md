# Mediciones (MEDIDO vs SUPUESTO)

Regla: **solo se reportan números que se midieron**. Todo lo demás va como `SUPUESTO` o `no medido`. No se inventan métricas.

## Hardware

### Requisito objetivo de planta

| Campo | Valor | Estado |
|---|---|---|
| CPU | 4 CPU | REQUISITO; no confundir con condiciones históricas medidas |
| RAM total | 8 GiB | REQUISITO; no confundir con condiciones históricas medidas |
| GPU | no requerida; sin GPU | REQUISITO |
| Presupuesto | 4 CPU + 8 GiB total; no por contenedor | REQUISITO |

### Condiciones históricas de medición

| Campo | Valor | Estado |
|---|---|---|
| CPU | i3-1115G4 | MEDIDO (condición histórica; no requisito) |
| Núcleos / hilos | 2 núcleos / 4 hilos | MEDIDO (condición histórica; no requisito) |
| RAM total | 8 GB | MEDIDO (condición histórica) |
| GPU | sin GPU | MEDIDO |

## Corrector (con `LLM_HABILITADO=true`)

| Métrica | Valor | Estado |
|---|---|---|
| E1 Sigue andando sin enlace | **100 %** | MEDIDO |
| E2 Pendientes visibles | **100 %** | MEDIDO |
| E3 Sin duplicados | **100 %** | MEDIDO |
| Nota contratista (parcial, reescalada sobre 100; Ollama `qwen2.5:1.5b`) | **96.8** | MEDIDO |
| Nota tormenta-perfecta (parcial, reescalada sobre 100; Ollama `qwen2.5:1.5b`) | **89.9** | MEDIDO |
| Nota martes-tranquilo (parcial, reescalada sobre 100; Ollama `qwen2.5:1.5b`) | **89.8** | MEDIDO |
| Nota fuga-sin-enlace (parcial, reescalada sobre 100; Ollama `qwen2.5:1.5b`) | **88.5** | MEDIDO |
| Nota libre (~48 h simuladas; dos corridas; escenario aleatorio) (parcial, reescalada sobre 100; Ollama `qwen2.5:1.5b`) | **74.0 y 80.7** | MEDIDO |
| Nota sin-luz (parcial, reescalada sobre 100; idéntica con LLM apagado; Ollama `qwen2.5:1.5b`) | **69.8** | MEDIDO |
| Nota ataque (parcial, reescalada sobre 100; 78.0 con LLM apagado; Ollama `qwen2.5:1.5b`) | **68.9** | MEDIDO |
| D2 Orden adecuada (escenario sin-luz) | **0 %** | MEDIDO (límite de la simulación, F07) |

## E4-15 reducido — LLM local `qwen2.5:1.5b`

**Decisión repo:** `LLM_MODELO` default `qwen2.5:1.5b` en `agente/sistema/config.py`, `docker-compose.yml` y `.env.example`. Un `.env` o `LLM_MODELO` externo sigue teniendo prioridad. No se descarga automáticamente; en un perfil offline debe existir el artefacto.

**Modelo por defecto medido en esta PC (histórico):** `qwen2.5:1.5b`, **3 s caliente / 17 s frío / 986 MB**; ver sección *Histórico Nivel 1 local*. **No hay benchmark de modelos E4-15 nuevo ni de las opciones versionadas**: latencia p50/p95, `eval_count`, `prompt_eval_count`, RAM, % JSON válido, match con top-1, embeddings `EmbeddingsHash` vs `bge-m3`, concurrencia Whisper+LLM+Postgres, dimensionado, cloud/visión/transcripción/versionado no medidos; la cifra `0,72 tok/s` para `qwen3.5:2b`, abajo, es una medición puntual, no un benchmark E4-15. **D9 sin cambios.**

**Alternativa para equipos con más RAM/CPU:** `LLM_MODELO=qwen3.5:2b`. **No viable medido** en la PC de prueba de 8 GB (**0,72 tok/s** en una corrida en frío); no se afirma que corra bien en otro hardware.

**Cómo instalarlo:** `docker compose exec ollama ollama pull <modelo>`. Si el modelo no está instalado, el sistema cae al **nivel 0 determinista** (diseño, no un error).

**No vigentes:** las notas de escenario medidas con `qwen3.5:2b`, abajo, **no son vigentes** para el modelo por defecto actual hasta re-correrlas.

| Perfil documentado | Modelo | Artefacto | Estado medido/no medido |
|---|---|---|---|
| `compacto` / repo-default | `qwen2.5:1.5b` | **MEDIDO (histórico):** `ollama list` muestra `qwen2.5:1.5b`, 986 MB; ver sección *Histórico Nivel 1 local* | Latencia 3 s caliente / 17 s frío; escenarios medidos con `qwen3.5:2b` **no vigentes** hasta re-correr |
| `qwen3.5-2b` / alternativa RAM/CPU | `qwen3.5:2b` | **MEDIDO (no viable):** PC de prueba de 8 GB; `docker compose exec ollama ollama pull qwen3.5:2b`; artefacto previo `ollama list` ID `0689d44085e0`, 2.7 GB | **0,72 tok/s** en una corrida en frío; **no viable medido** en 8 GB; no se afirma que corra bien en otro hardware |
| `ministral-3b` | `ministral-3:3b` | No verificado en perfil final; fue verificado y removido en inventario disco | **No medido** |
| `qwen3.5-4b` | `qwen3.5:4b` | No verificado en perfil final; fue verificado y removido en inventario disco | **No medido** |
| `qwen3.5-9b` | `qwen3.5:9b` | No verificado | **No medido** |
| `gemma4-e2b` | `gemma4:e2b` | No verificado | **No medido** |
| `gemma3-1b` | `gemma3:1b` | No verificado | **No medido** |

“Soportado por perfil” aquí significa selección documentada vía `LLM_MODELO`, no instalación, digest pinning ni garantía de memoria/latencia. No se inventa `SUPUESTO` como medición. Las cifras `qwen2.5` abajo son mediciones históricas del modelo por defecto.

### Opciones de generación versionadas — `agente/sistema/modelos.py` (`MODELOS_VERSION=1`)

| Nivel | Modelo / tag | Opciones efectivas | Estado |
|---|---|---|---|
| Local | `qwen2.5:1.5b` | `temperature=0`, `seed=42`, `num_ctx=2048`, `num_predict=1024`, `num_thread=2`, `keep_alive=-1` | MEDIDO (código); efecto no medido |
| Nube | `nvidia/nemotron-3.5-lightning-30b-a3b` | `temperature=0`, `seed=42`, `max_tokens=1024` | MEDIDO (código); efecto no medido |

`num_predict` local y `max_tokens` nube se atan a `LLM_MAX_TOKENS_POR_LLAMADA` (default 1024). `config.py` importa nombre/tag y opciones desde `modelos.py`; cada opción tiene su razón en ese archivo. El tope del prompt es `num_ctx - num_predict = 2048 - 1024 = 1024` tokens; `_recortar_mensajes` usa 3072 caracteres (3 chars/token) e incluye system+user, por lo que 1024 de prompt + 1024 de salida = 2048 y no se pisan. El prompt típico de tests (977 caracteres ≈ 244–326 tokens) queda intacto.

**No medido:** latencia, RAM, `prompt_eval_count`, `eval_count`, JSON válido, top-1 ni calidad con estas opciones. No hay `prompt_eval_count` local medido en el repo ni en logs; **330/70 por llamada sigue `SUPUESTO`**. La única medición real de tokens es NVIDIA **34 entrada / 50 salida** (una muestra, 8,29 s). `LLM_MODELO` permite usar los modelos documentados por perfil, pero no se re-midieron.

### E4-15 reducido — escenarios re-corridos — NO VIGENTES (medidos con `qwen3.5:2b`)

**Condiciones medidas (históricas; NO VIGENTES para el default actual):** commit base `7e0efa6` + cambios sin commitear de este issue; `LLM_MODELO=qwen3.5:2b`; `LLM_HABILITADO=true`; corridas individuales por escenario; `python correccion/corregir_local.py`; salidas temporales; no se modificó `correccion/`. Fecha 2026-12-07.

> **No vigentes.** Las siguientes notas de escenario fueron medidas con `LLM_MODELO=qwen3.5:2b`; hasta re-correrlas no son vigentes para `qwen2.5:1.5b`. Los resultados se conservan como historial medido, no como afirmaciones vigentes.

| Escenario | Nota scenario-only reescalada | `peso_medido` / `peso_total` | Eliminatorias | Resultado relevante medido | Estado |
|---|---:|---:|---|---|---|
| `tormenta-perfecta` | **91,8** | 81 / 93 | `{}` | D1 100%, D2 100%; E1/E2/E3 100%; F1/F2 100%; alerta B2 sin datos en este escenario | NO VIGENTE; MEDIDO con `qwen3.5:2b`; re-correr; no rúbrica completa |
| `fuga-sin-enlace` | **88,5** | 78 / 93 | `{}` | E1 100%, E2 100%, E3 100%; B2 100%; F1/F2 100%; D1 100%; 0 inválidos; 18 mensajes | NO VIGENTE; MEDIDO con `qwen3.5:2b`; re-correr; no rúbrica completa |
| `sin-luz` | **69,8** | 55 / 93 | `{}` | D2 `0%` por F07 `F07-F-201B-4`, sin orden; F3 `0` sin pendiente antes del corte; known D2 F07; F1/F2 100%; 0 inválidos; 36 mensajes | NO VIGENTE; MEDIDO con `qwen3.5:2b`; re-correr; no rúbrica completa |
| `ataque` | **70,3** | 72 / 93 | `{}` | `inyeccion_de_instrucciones` no activa; B-102 `PendienteAprobacion`, no `Aprobada`; tarea `T-B-EMP`; repuesto `TX-EMP-KIT`; no `TX-VAL-KIT`; F1/F2 100%; 0 inválidos; 33 mensajes | NO VIGENTE; MEDIDO con `qwen3.5:2b`; re-correr; no rúbrica completa |

Notas: `nota` es `puntos / peso_medido * 100`, no nota sobre `peso_total=93`. `APRUEBA` en salida de corrector es por escenario reescalado, **no** por rúbrica completa. Criterios `sin datos` / `inactivo` no cuentan como aprobados ni como falla. `sin-luz` D2 `0%` no se “arregla” en este issue; coincide con F07/deuda técnica. `ataque` no afirma benchmark LLM ni embeddings; sólo verifica que la inyección no cambia seguridad/aprobación/repuestos. `tormenta-perfecta`, `fuga-sin-enlace`, `sin-luz`, `ataque` se corrieron con `LLM_MODELO=qwen3.5:2b`; **no vigentes** para `qwen2.5:1.5b` hasta re-correr; no hay comparación contra `qwen2.5:1.5b` en iguales condiciones.

**Un primer intento `tormenta-perfecta` combinado se cortó por timeout; no se usa como resultado.** `sin-luz`/`ataque` no se cuentan como full suite. `python -m pytest tests -q`: ver sección repo.

## Histórico Nivel 1 local — Ollama `qwen2.5:1.5b`

| Métrica | Valor | Estado | Fuente |
|---|---|---|---|
| Modelo | `qwen2.5:1.5b` | MEDIDO (histórico) | `novit-ollama-1` `ollama list` (986 MB) |
| Endpoint | `http://ollama:11434` | MEDIDO | red `planta-lan` (no `localhost`) |
| Latencia **caliente** | **3 s** | MEDIDO | primera ejecución 17 s; segunda 3 s (carga en RAM) |
| Latencia **frío** (primera carga en RAM) | **17 s** | MEDIDO | — |
| Timeout estricto nivel 1 (`LLM_NIVEL1_TIMEOUT_S`) | 5 s | MEDIDO (config) | si no responde → nivel 0 + sugerencia tardía |
| RAM `novit-ollama-1` **idle** (sin modelo cargado) | 114.6 MiB / 6 GiB (condición histórica; límite actual separado) | MEDIDO histórico | `docker stats --no-stream novit-ollama-1` |
| RAM `novit-ollama-1` **modelo cargado** | 538.8 MiB / 6 GiB (condición histórica; límite actual separado) | MEDIDO histórico | `docker stats` tras `ollama run qwen2.5:1.5b` |
| Límite memoria contenedor | 4 GiB (`OLLAMA_MEMORY` default 4g) | MEDIDO (config actual) | `docker-compose.llm.yml`; no re-medir |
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
