# Producción

Auditoría final; no se realizó commit, release, backup, rollback, Docker build/up, escenarios ni verificación contra infraestructura real.

## Release plan

1. **Corte de código**
   - Confirmar working tree, diff, `HEAD`, tests y cambios pendientes.
   - `python -m pytest tests -q`.
   - `python -m evaluacion --reducida`.
   - CI GitHub Actions `.github/workflows/ci.yml` verde.
   - Para release final, no sustituir por `--reducida`: correr evaluación completa `python -m evaluacion`, evaluación `retrieval`, `historial_verdad`, `cierres_ejemplo`, `CERT-EJ`, costos, latencia y aciertos.
   - Correr los 7 escenarios + `libre` durante 48 h, sin eliminatorias y con nota ≥60, en hardware 4 CPU + 8 GiB, con condiciones documentadas.
2. **Versionado**
   - Tag SemVer `vMAJOR.MINOR.PATCH`; no mover tag ya publicado; no reutilizar tag.
   - `docs/VERSIONES.md`: prompts, modelos, `MODELOS_VERSION`, `options`, `razones`, embeddings, `PROMPT_VERSION`, `PROMPT_SHA256`, `prompt_version`, `prompt_sha256`.
   - `agente/prompts/manifest.json`; contenido sha256; subir versión + hash + changelog.
   - Fijar digest de imágenes (`pgvector/pgvector`, `ollama/ollama`, imágenes propias) y no usar `latest`.
   - `GRAFO_CHECKPOINT`, `POSTGRES_DSN`, `EMBEDDING_DIM`, `EMBEDDINGS_PROVIDER`, `EMBEDDINGS_MODEL`, `LOG_FORMAT`, `METRICAS_*`, `CLI_AUTH_TOKEN`, `LLM_*`, `VISION_*`, `MQTT_*`, `NO_PROXY`, `HTTPS_PROXY`, `HTTP_PROXY`.
   - No incluir `.env`, `CLI_AUTH_TOKEN`, `LLM_API_KEY`, `LLM_NUBE_API_KEY`, `VISION_API_KEY`, `NUBE_API_KEY`, `MQTT`, `POSTGRES_PASSWORD`, claves ni secretos.
3. **Migración + persistencia**
   - Backup `pgdata`, `agente_estado`, `COLA_SALIDA_DB`, `FOTOS_COLA_DB`, `checkpoint*`, `fragmentos`, `ordenes`, `cierres`, `decisiones`, `repositorio`, `sugerencias`, `habilitas`, `cierres`, volumen `ollama` si corresponde.
   - `repositorio` + `migrations`; no asumir `CREATE TABLE IF NOT EXISTS` migra.
   - `PendienteAprobacion`, `Aprobada`, `Ejecutada`, `Cerrada`, `Certificada`, `Observada`, `Rechazada`; órdenes `Borrador`, `PendienteAprobacion`, `Aprobada`; colas `pendiente`/`procesado`.
   - `EMBEDDING_DIM` `vector(N)`: si N cambia a M, migración autorizada `ALTER TABLE fragmentos ALTER COLUMN embedding TYPE vector(M);`, después `python -m sistema.cli reindexar`. No migra solo. Cambiar `EMBEDDINGS_PROVIDER`, `EMBEDDINGS_MODEL`, `EMBEDDING_DIM`, `vector(N)`, re-embed requiere reindexación; cambiar dimensión requiere migración + reindexación.
   - `GRAFO_CHECKPOINT=true` requiere `POSTGRES_DSN`, `PostgresSaver.setup()`, `checkpoint*`, backup; default `GRAFO_CHECKPOINT=false`. Negocio durable está en `repositorio_ordenes`, no depende de checkpoint LangGraph.
4. **Deploy**
   - `docker compose -p alumno-novit ...` sólo con OK; no `docker compose up` como smoke sin plan.
   - Requiere `planta-lan`; `academia.planta=pc`; `planta-*`; `agente`, `postgres`, `ollama`; `4 CPU + 8 GiB`; `OLLAMA_MEMORY=4g`; `OLLAMA_CPUS=2`; `OLLAMA_NUM_PARALLEL=1`; `OLLAMA_MAX_LOADED_MODELS=1`.
   - Smoke read-only `python -m sistema.cli metricas`, `python -m sistema.cli traza CORRELATION_ID`, `python -m sistema.cli modelos probar`, `python -m sistema.cli sugerencias`, `GET /api/tags`, `GET /api/planta`, `mosquitto_sub`, `docker ps -a`. `modelos probar` sólo si no se prohíbe modelo real.
   - Heartbeat `sistema/estado`, `HEARTBEAT_S=30`, `enlace_ok`, `pendientes_sincronizar`.
   - Logs `LOG_FORMAT=text|json`, `LOG_LEVEL`, `resumen_metricas`, `correlation_id`, `nota_id`, `paso`, `prompt_version`, `prompt_sha256`, `modelo`, `tokens`, `costo_usd`, `duracion_ms`.
   - No logs con nota cruda, `payload`, `authorization`, `token`, `clave`, `LLM_API_KEY`, `NUBE_API_KEY`, `VISION_API_KEY`, `CLI_AUTH_TOKEN`, `nvapi-`, `sk-`, `Bearer`.
5. **Checklist**
   - [ ] Release notes y diff revisados.
   - [ ] CI `tests` + `evaluacion reducida`.
   - [ ] Evaluación completa y `evaluacion/resultados/evaluacion_final.json`.
   - [ ] `aciertos`, `costo`, `latencia`, condiciones `MEDIDO` / `SUPUESTO` / no medido.
   - [ ] SLO numérico fijado con baseline real, no inventado.
   - [ ] Backup `pgdata` + `agente_estado` verificado.
   - [ ] Migración + restauración probada en entorno no productivo.
   - [ ] `EMBEDDING_DIM` + `vector(N)` + reindex plan.
   - [ ] `PendienteAprobacion` + colas pendientes + restart.
   - [ ] Rollback tag + volúmenes + app-only o restauración.
   - [ ] Monitor SLI-1, SLI-2, B2; alertas.
   - [ ] CLI auth si `CLI_AUTH_TOKEN`, permisos, `docs/SEGURIDAD`.

## SLO / SLI

### SLO-ALERTA · alerta en menos de 30 s

`SLI-1`, `SLI-2`, `SLO`. Ejemplo cátedra: **`SLO-ALERTA = alerta <30s`.** En este repo hay `docs/SPEC_PARTE.md::B2`, que exige `AlertaSeguridad` `mensaje_seguridad` + `_procesar_seguridad` + `Topicos.TABLET` + `Topicos.ORDENES` publicar `AlertaSeguridad`, `mensaje_seguridad`, `_publicar_orden`, `_publicar_orden_seguridad`, `_publicar_orden_revision_foto`, `_encolar_orden`, `_encolar_orden_sin_llm`, `_encolar_orden_determinista`, `publicar_orden`, `_publish`, `_marcar`, `Sonda`, `SondaEnlace`, `Latido`, `_procesar`, `_procesar_parte`, `_procesar_seguridad`, `_procesar_respuesta`, `ManejadorCierres`, `aplicar_cierre`. Criterio:

- `inicio`: `NotaRecorrida.ts`.
- `fin`: primer `MensajeTablet` en `Topicos.TABLET` con `AlertaSeguridad` + `mensaje_seguridad`, `nota_ids`/`correlation_id`, válido.
- `latencia_ms = fin - inicio`.
- `SLO-ALERTA = porcentaje de alertas con latencia < 30s`.
- `SLO-ALERTA target`: fijar `X` antes de release con baseline real; **no se afirma 99.9, 99.99 ni un valor medido**.

### SLI-1 · `% de notas con parte o alerta válidos dentro de su plazo`

- `SLI-1 = numerador / denominador * 100`.
- `numerador = notas_validas con output válido dentro_de_plazo`.
- `denominador = notas_validas en ventana`.
- `denominador=0 => None`, no `0%`.
- `numerador` no medible => `None`.
- Condición válida `MensajeTablet` `Borrador`, `Pregunta`, `Borrador` resuelto, `SinNovedad`, `Escalado`, `Confirmado`, `Corregida`, `CORTADO`, `AlertaSeguridad` + `mensaje_seguridad`, `partes`. `FOTOS_PENDIENTES`, `foto_pendiente` pueden acompañar pero no sustituyen output válido.
- Condiciones con degradación sólo omiten opcional; `FOTOS_PENDIENTES`, `foto_pendiente`, `CUOTA_*`, `LIMITE_TIEMPO`, `LOOP`, `sin_entender`, `SIN-EQUIPO`, `mensaje_corte`, `CIERRE_SIN_TRANSCRIPCION`, `mensajes no válidos` no producen output válido si no hay output válido; `FOTOS_PENDIENTES` puede acompañar output válido.
- Fuentes `METRICAS`, `notas_procesadas`, `eventos_por_tipo`, `ordenes_por_estado`, `latencia_por_paso`, `errores`, `mensajes_descartados`, `fallos_enlace`, `pendientes_sincronizar`, `cuotas_excedidas`, `llm_*`, `RegistroDecisiones`, `traza`, `EstadoSistema`, `Topicos`, `MensajeTablet`, `EstadoOrden`, `TipoEvento`, `correlation_id`, `nota_id`, `evento_ids`, `orden_id`, `orden_ids`, `evento`, `orden`, `cierre`, `creado_ts`, `ts`.
- `SLO1`: `SLI1 >= X`, con `X` fijado antes de medir.
- Plazo aplicable por nota; no inventar número; `latencia_por_paso.p50`, `latencia_por_paso.p95`, `MensajeTablet`, `NotaRecorrida`.
- No medido: persistencia histórica, dashboards, `SLO` numérico sin baseline, `libre`, `tormenta-perfecta`, metering externo, ack tablet.

### SLI-2 · `continuidad del latido`

- `Latido._publicar`, `EstadoSistema`, `Topicos.ESTADO`, `sistema`, `enlace_ok`, `pendientes_sincronizar`, `ts`.
- `intervalo_s` o `HEARTBEAT_S`; `k` fijado antes de medir.
- `intervalos_esperados = floor(ventana / intervalo)`.
- `intervalos_sin_hueco = intervalos_esperados - huecos`.
- `SLI2 = intervalos_sin_hueco / intervalos_esperados * 100`.
- `SLI2 denominador=0 => None`, no `0%`.
- Gap `> k * HEARTBEAT_S`; o `k * intervalo_s`.
- `enlace_ok=false` no es `Latido` no emitido.
- `SLO2`: `SLI2 >= Y`, `Y` fijado antes de medir.
- Fallo `SondaEnlace._arriba`, `record_failure`, `record_success`, `_al_cambio`, `_marcar`, `Sonda`; `fallos`, `errores`, `breaker`, `traza`.
- No `99.9`, `99.99`, uptime, `SLO numérico` sin datos reales.
- No persistencia latidos automática; `METRICAS` no sobrevive reinicio; `_ultimo_resumen` memoria; `METRICAS.snapshot()` de proceso; CLI `metricas` en proceso separado no mide `agente` vivo; periódico `resumen_metricas`.

**Alerta mínima:** alertar si `SLI-1` baja de `X`, `SLI-2` baja de `Y`, `SLO-ALERTA` tiene p99 o p95 sobre `k`, `alerta<30s` no se cumple, `enlace_ok=false`, `pendientes_sincronizar` no vuelve a `0`, `errores` aumenta, `mensajes_descartados`, `cuotas_excedidas`, `breaker_estado=abierto`, `SondaEnlace`, `Postgres`, `MQTT`, `SQLite`, `LLM`, `NVIDIA`, `Ollama`, `nivel0`. No paging externo implementado.

## Rollback

### Volver al tag anterior

1. Congelar release; `MensajeTablet` `sistema/estado`, `resumen_metricas`, logs `correlation_id`.
2. Identificar tag anterior `vPREV`, digest anterior, commit anterior, `docs/VERSIONES`, `agente/prompts/manifest.json`, `MODELOS`, `options`.
3. Checkout / redeploy `vPREV`, no mover tag `vPREV`, no reusar tag `vBAD`.
   ```bash
   git checkout vPREV
   docker compose -p alumno-novit pull
   docker compose -p alumno-novit up -d
   ```
   Comandos sólo referencia; no ejecutados.
4. Si CI ya publicó imágenes, redeploy digest anterior, no rebuild si no hace falta. Si se rebuild, `docker compose -p alumno-novit build agente`, no scenario.
5. Rollback app-only permitido si migración `N`/`M`, `vector(N)`, `EMBEDDING_DIM`, `EMBEDDINGS_PROVIDER`, `EMBEDDINGS_MODEL`, `PROMPT_VERSION`, `MODELOS`, `options`, `GRAFO_CHECKPOINT`, `CACHE`, `SQL`, schema son backward-compatible.
6. Si no es backward-compatible, restaurar backup antes del release + reaplicar migración inversa; no `DROP` sin confirmar.

### Restaurar volúmenes

1. Parar `agente`, `ordenes_worker`, `cierres`, `drenaje`, `latido`, `MCP`, `indexar`, `reindexar`, `llm`, `mqtt`.
2. Backup previo al release; restaurar volumen `pgdata`; `pg_dump` / `pg_restore`, `pgvector`, `fragmentos`, `ordenes`, `cierres`, `decisiones`, `repositorio`, `checkpoint*`, `habilitas`, `sugerencias`, `estado_nota`, `respuestas`, `cola`.
3. Restaurar `agente_estado`: `cola_salida.sqlite3`, `fotos_pendientes.sqlite3`, `COLA_SALIDA_DB`, `FOTOS_COLA_DB`, `_pendientes`, `_fotos`, `pendientes`; `ColaPendientes`, `ColaFotosPersistida`, `SQLite`, `SQL`, `ON CONFLICT`, `creado_ts`, `id`, `payload`, `estado`. Revisar `pendientes_sincronizar`.
4. `fragmentos`: restaurar volumen o reindexar desde fuente; si `EMBEDDING_DIM`, `vector(N)`, `EMBEDDINGS_PROVIDER`, `EMBEDDINGS_MODEL`, `MODEL` cambiaron, volver valores `vPREV`, migrar `vector(N)`, `python -m sistema.cli reindexar`. No `DROP`.
5. `ollama`: restaurar volumen `/root/.ollama`, no `ollama pull`, no descargas automáticas; `modelos probar` no descarga.
6. Reiniciar `vPREV`, verificar `PendienteAprobacion`, `Aprobada`, `Ejecutada`, `Cerrada`, `Certificada`, `Observada`, `Rechazada`, `Republicada`, `republicar_aprobada`, `reanudar_pendientes`, `mismo id`, `evento`, `orden`, `cierre`, `correlation_id`.
7. Reabrir tráfico; confirmar `sistema/estado`, `pendientes_sincronizar=0`, `enlace_ok`, SLI-1, SLI-2, SLO-ALERTA, `errores`, `mensajes_descartados`, `fallos`, `reinicio`.

**Reversibilidad honesta:** `pg_dump`, snapshots `pgdata`, `agente_estado`, `volumen`, `tag`, `digest`, migración `vector(N)`, reindexación y restauración `PendienteAprobacion` / `Aprobada` no se verificaron contra infraestructura real. Sin backup verificado, no hay rollback seguro.
