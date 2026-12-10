# INFORME TÉCNICO

**Agente de planta · Niveles LLM (E3-3/E3-4) · mediciones honestas**
Trabajo práctico · Academia Novit 2026 · Tono académico y honesto. **Solo se reportan números medidos; `SUPUESTO`/`no medido` se marcan. No se inventa.**

## 1. Arquitectura

El agente conserva un **camino crítico determinista** y suma un LLM **opcional**, desacoplado. Tres niveles, decididos por **código determinista, nunca por un modelo** (`agente/sistema/router.py::nivel_de_consulta`, función pura sin I/O; **LangChain + LangGraph mínimo si `LANGCHAIN_HABILITADO=true` + `AGENTE_GRAFO=true`, dormido con `LLM_HABILITADO=false`; checkpoint LangGraph opcional con `GRAFO_CHECKPOINT=true` + `POSTGRES_DSN`; default `GRAFO_CHECKPOINT=false`; el negocio durable está en `repositorio_ordenes`; sin tools**; `AGENTE_GRAFO=false` conserva `AnalizadorLLM`):

- **Nivel 0 (reglas):** causas `causas_probables`, historial, `reglas.evaluar`, `validar_orden_publicable`, `seguridad`, parte, aprobación, cierre. Candidato único o separado, o ambigüedad sin información adicional (p. ej. solo vibración → I-VIB). Latencia ~0, costo 0. **Respuesta por defecto.**
- **Nivel 1 (local, Ollama `qwen2.5:1.5b`, `http://ollama:11434`):** solo con **ambigüedad + texto libre sin resolver** + `LLM_HABILITADO=true` + presupuesto. No requiere enlace. **Timeout estricto 5 s** (`LLM_NIVEL1_TIMEOUT_S`). `LLM_HABILITADO=false` ⇒ todo nivel 0. El default se mantiene en `qwen2.5:1.5b` por hardware limitado; las opciones de generación se versionan en `agente/sistema/modelos.py` (`temperature=0`, `seed=42`, `num_ctx=2048`, `num_predict=1024`, `num_thread=2`, `keep_alive=-1`). `LLM_MODELO` permite elegir otros modelos documentados, pero no se re-midieron. El modelo debe existir en Ollama (sin descarga automática); no se midió latencia p50/p95, RAM con estas opciones, JSON válido ni top-1 de `qwen2.5:1.5b`.
- **Nivel 2 (nube, NVIDIA `nemotron-3.5-lightning-30b-a3b`):** solo si nivel 1 propone un **primero distinto** del determinista, **falla**, **excede su tiempo**, o **hay fotos**, **y** hay `enlace_ok` + presupuesto. Endpoint/modelo fijos por configuración; nada de la entrada los cambia.
- **Discrepancia sin nube:** se conserva el resultado **determinista** y la orden va a **revisión humana** con motivo; no se adivina. **Alerta de seguridad, parte, reglas de aprobación y cierre NUNCA pasan por el router.**

**Alcance (`agente/sistema/alcance.py`):** filtro determinista **solo antes de un LLM**, sobre texto libre; **no** aplica a voz/parte/alerta. Fuera de equipos/variables/procedimientos ⇒ no se llama al LLM + `"solo atiendo partes de la planta"` a tablet + registro. **Prompt fijo, datos `<datos>` delimitados, sin tools.** Salida Pydantic, `codigo_falla: Literal` lista fija, `extra=forbid`, justificación truncada; lo demás se descarta ⇒ nivel 0.

**Costo/control:** caché por `(equipo, firmas, candidatas ordenadas, ids antecedentes)`; contexto mínimo (candidatas+firmas+1–2 antecedentes; sin manuales); topes de tokens/llamadas por evento y hora (`env`); **corte de circuito**; `decisiones` por llamada (nivel, modelo, tokens entrada/salida, costo, latencia, usado/fallback). `evaluacion/costos.py` proyecta presupuesto; `evaluacion/matriz.py` arma la matriz.

## 2. Fallback asíncrono (no bloquea el latido)

Motivación medida: con LLM encendido, la llamada bloqueante retrasaba `ordenes`, eventos y el **latido**, degradando **E1/E2/E3**; con LLM apagado daban 100 %. Solución (`agente/sistema/llm.py::_llamar_modelo`):

1. La llamada al modelo (nivel 1/2) corre en **hilo secundario** (`concurrent.futures.ThreadPoolExecutor`, `_LLM_EXECUTOR`, `LLM_MAX_WORKERS`), **no** en el hilo principal ni en `Latido`.
2. `futuro.result(timeout=tiempo)` con **timeout estricto** (nivel 1 = 5 s; `LLM_NIVEL2_TIMEOUT_S`), acotado por el **plazo compartido** `ControlProceso` (`LLM_PLAZO_TOTAL_S=15 s`, `flujo` comparte `control`).
3. Si no responde a tiempo: `futuro.cancel()`, **publica resultado determinista (nivel 0) inmediatamente**, sigue con el **latido normal**. Salida inválida ⇒ descartada ⇒ nivel 0.
4. **Respuesta tardía ⇒ `Sugerencias.guardar(...)` + `resultado="tardia_sugerencia"`; nunca modifica una orden**; compatible con `ColaPendientes`/drenaje.
5. **`Latido` (hilo `latido`, `HEARTBEAT_S`) nunca se bloquea:** hilo independiente; `_pendientes._lock` corto sin retención durante la llamada; `_enlace_ok` no bloqueante; `_valor` traga excepciones; `_salvar_tardia` no reemite. `SondaEnlace` y drenaje también en hilos aparte. `ColaPendientes` persistida `cola_salida`, `drenaje`, E1/E2/E3.

**Resultado corrector (`LLM_HABILITADO=true`, Ollama `qwen2.5:1.5b`):** E1 100 %, E2 100 %, E3 100 % (verificación aislada: `analizar` retorna en ~0,5 s con LLM lento, `hb_ticks` continúa, `sugerencias_tardias=1`). Todas las notas de escenario son parciales (cada corrida mide solo los criterios de su escenario y se reescala sobre 100):

| Escenario | Nota |
|---|---:|
| contratista | 96.8 |
| tormenta-perfecta | 89.9 |
| martes-tranquilo | 89.8 |
| fuga-sin-enlace | 88.5 |
| libre (~48 h simuladas; dos corridas; escenario aleatorio) | 74.0 y 80.7 |
| sin-luz | 69.8 (idéntica con LLM apagado) |
| ataque | 68.9 (78.0 con LLM apagado) |

`python -m pytest tests -q`: **801 passed, 8 skipped, 2 xfailed, 261 subtests passed**.

## 3. Mediciones reales

**Hardware:** i3-1115G4 · 2 núcleos/4 hilos · 8 GB · sin GPU. RAM por `docker stats` (RSS contenedor, no por tarea).

**E4-15 reducido:** el repo default local se mantiene en `qwen2.5:1.5b` por hardware limitado (8 GB); nombre/tag y opciones de generación están versionados en `agente/sistema/modelos.py`. Se verificó el artefacto histórico en `ollama list`; **no se midieron con estas opciones latencia p50/p95, `eval_count`, `prompt_eval_count`, tokens/s, RAM, JSON válido, top-1, embeddings ni dimensionado**. Los únicos tokens medidos son NVIDIA 34/50 (una muestra); local 330/70 sigue **SUPUESTO**. Las notas de escenario con `qwen3.5:2b` no son vigentes. Se re-corrieron `tormenta-perfecta`, `fuga-sin-enlace`, `sin-luz`, `ataque` con `qwen3.5:2b`; resultados scenario-only, no vigentes para el default, en `docs/MEDICIONES.md`. Modelos por perfil y estado medido/no medido: `docs/MEDICIONES.md`.

| Componente | Latencia | Tokens | Costo | RAM | MEDIDO/SUPUESTO |
|---|---|---|---|---|---|
| Nivel 1 repo default Ollama `qwen2.5:1.5b` (opciones versionadas) | no re-medido con estas opciones | local no medido (330/70 SUPUESTO) | `0` local configurado; consumo no medido | no re-medido | MEDIDO histórico 3/17 s y 114,6/538,8 MiB; opciones no medidas |
| Histórico Nivel 1 Ollama `qwen2.5:1.5b` | 3 s caliente / 17 s frío | según llamada | 0 local | 114,6 / **538,8** MiB | MEDIDO (default anterior) |
| Nivel 2 NVIDIA `nemotron-3.5-lightning-30b-a3b` | **8,29 s** | **34 / 50** | no medido (precio no medido) | no medido (remoto) | MEDIDO; precio SUPUESTO |
| Whisper `base` int8 beam5 (no LLM) | **5,41 s** (nota 11,24 s, caliente) | n/a | 0 | `novit-agente-1` | MEDIDO (entrega 2) |
| `novit-agente-1` / `novit-postgres-1` | — | — | — | **298,1** / **57,3** MiB | MEDIDO |

`faster-whisper base int8`, `beam_size=5`, `cpu_threads=2`, `OMP_NUM_THREADS=2`, `es`, prompt vocabulario. `base` beam1 4,46 s ref.; `small` descartado. **Nivel 1 `LLM_TIMEOUT_S`; timeout nivel 1 = 5 s.** Con `num_ctx=2048` y `num_predict=1024`, el prompt se recorta a 1024 tokens (3072 caracteres a 3 chars/token): 1024 + 1024 = 2048, sin pisar la salida; el prompt típico de tests (977 caracteres ≈ 244–326 tokens) queda intacto. Detalle `docs/MEDICIONES.md`. **SUPUESTO** (no medido): tokens 330/70 por llamada; proporción Escalado **16/84** (MEDIDO corrector) usada para proyectar 1.000 notas; precio NVIDIA `NVIDIA_PRECIO_*`, default inventado; acierto por tarea sin dataset; nivel 2 costo; RSS por tarea.

**Proyección 1.000 notas (SUPUESTO sobre supuestos):** 190,48 eventos Escalado; 76.190,48 tokens; precio default 0,5/1,5 ⇒ costo total **0,0514 USD**, por nota **5,14e-05**, por orden **2,7e-04** (`SUPUESTO`, no medido contra API). Tablas `evaluacion/costos.py` / `matriz.py`, `docs/MEDICIONES.md`, `README.md`.

**Configuración versionada de modelos (`agente/sistema/modelos.py`, `MODELOS_VERSION=1`):** local `qwen2.5:1.5b` con `temperature=0`, `seed=42`, `num_ctx=2048`, `num_predict=1024`, `num_thread=2`, `keep_alive=-1`; nube `nvidia/nemotron-3.5-lightning-30b-a3b` con `temperature=0`, `seed=42`, `max_tokens=1024`. Cada opción tiene su razón en el mismo archivo. `config.py` importa los defaults y ata `num_predict`/`max_tokens` a `LLM_MAX_TOKENS_POR_LLAMADA`. Las opciones viajan en el payload real y en `decisiones.argumentos["options"]`; sus efectos **no están medidos**.

## 4. Decisiones de diseño

Determinista primero; LLM nunca decide estado/safety/aprobación/cierre; `nivel_de_consulta` pura; `alcance`; Pydantic `Literal`; inyección como dato; **async hilo secundario + timeout + nivel 0 + late→sugerencia para no bloquear el latido**; discrepancia→nivel2→sin nube→revisión humana; `ControlProceso` plazo 15 s; `ColaPendientes` persistida + drenaje idempotente; `decisiones` trazable; `LLM_HABILITADO=false` ⇒ nivel 0 (default seguro `.env.example`, flujo funciona con `true`); **LangChain `ClienteLangChain`, LangGraph `llm_grafo`, `AGENTE_GRAFO=true`, `LANGCHAIN_HABILITADO=true`; checkpoint LangGraph opcional `GRAFO_CHECKPOINT` (default `false`); negocio durable en `repositorio_ordenes`; no tools, no cambio `router`, `flujo`, reglas, órdenes, seguridad, aprobación, estado, repuestos, citas, cierre**. Salida sólo `RespuestaAnalisis` → `AnalisisPropuesto`, `CODIGOS_FALLA`, candidatas, `extra=forbid`, `prioridad` + `justificaciones`; `Fallback`, `excepción`, `timeout`, `salida inválida`, `ImportError`, `circuito`, `presupuesto`, `caché`, `sin_enlace`, `Nivel0`; no reintentar Nivel1/Nivel2. Un `Future` externo `_LLM_EXECUTOR`, `app.invoke`, `result(timeout=restante)`, `_plazo`, `restante`, `LLM_PLAZO_TOTAL_S`, `LLM_NIVEL1_TIMEOUT_S`, `LLM_NIVEL2_TIMEOUT_S`, `LLM_NUBE_TIMEOUT_S`, `recursion_limit`. `ChatOllama` `client_kwargs={"timeout": ...}`; `ChatNVIDIA` inner `_client.timeout=60` sin API pública, no retries, external no preempt. `usage_metadata`, `response_metadata`, `include_raw`, `prompt_eval_count`, `eval_count`, `input_tokens`, `output_tokens`, `total_tokens`, `token_usage`. `tokens_entrada`, `tokens_salida`, `costo_usd`, `modelo`, `version`, `duracion`, `nivel`, `usado`. `None` no medido, NO `0`. `_costo`, `_hora`, `_max`, `_circuito`, `_cache`, `_huella`, `_recortar`, `_priorizar`. `modelo_recibio_texto`, `prompt_sha256`, `nota_id`, `prompt_version`, `PROMPT_VERSION`, `_prompt_sha256`, `modelo`, `version`, `modelo`, `nivel`, `resultado`, `correlation_id`. `modelo_recibio_texto`. `prompt_sha256`. `nota_id`. `prompt_version`. Las opciones efectivas se registran en `decisiones.argumentos["options"]` junto con `modelo`; `num_predict` se ata a `LLM_MAX_TOKENS_POR_LLAMADA` y el timeout por llamada se propaga también al camino async.

## 5. Deuda técnica

> **D2 en 0% en el escenario sin-luz por la falla F07 (cartuchos colmatados). No es un error del router, es una regla de negocio pendiente para la próxima entrega.**

**F07 · Opción C verificada sin cambiar producción:** `causas.FALLAS["F07"].tarea="T-F-CAR"`, no `tarea=None`; `tarea=None` pertenece a F09. `_citas("F07")` usa `MBP-4 §6.9`. En `F-201B`, `T-F-CAR` admite `FC-CART-10` y `_repuestos_de_tarea` pide `FC-CART-10` cantidad `48`. Con `Anomalia(F-201B, presion_diferencial, alta)`, `flujo` construye `T-F-CAR`, `ejecutor=propio`, `PendienteAprobacion`, no `Aprobada`; `validar_orden_publicable` no devuelve `REPUESTO_FUERA_DE_LISTA`. `REPUESTO_SIN_STOCK`, si aparece, no impide que exista la orden; `FC-CART-10` `yacimiento=40 < 48`, `central=600`, pero `reglas` sólo cuenta `yacimiento`. `PendienteAprobacion` requiere `aprobar` humano; no hay tool del LLM que apruebe. Test fortalecido `tests/test_aceptacion_d2.py::TestAceptacionD2::test_f201b_dp_alta`; no se modificó lógica F07.

**Límite del escenario de simulación, no del agente:** `sin-luz` `F07-F-201B-4` aparece en `fallas_activas`, pero el `sistema/eventos` guardado no contiene `Escalado` F07 `F-201B`; no hay orden `T-F-CAR`. No se infiere `presion_diferencial`. El evento `Escalado presion_diferencial` sólo se emite si hay lectura válida en `presion_diferencial`, `_fuera` contra `alarma_alta` (`1.5`), `detectar_anomalia`, `_inicio_episodio`, `_registrar_anomalia`, sin `_activos`. `fallas_activas` por sí sola no dispara orden; si la planta/simulación no lleva `F-201B.presion_diferencial` a `alarma_alta`, D2 permanece `0`. **Aceptado como límite del escenario de simulación**, no como fallo de `causas`, `flujo`, `ordenes`, `validar_orden_publicable`, `ordenes_worker`, aprobación ni seguridad. No se fabrica `presion_diferencial` ni orden.

En los escenarios `libre` y `ataque` faltó la fila `goteo_empaquetadura` en algunos borradores. La causa no se confirmó. Con el texto verdadero dicho por el operador, el extractor sí crea la fila. El log de NOTA-00030 registra `texto_len=129` frente a 161 caracteres del texto original, lo que sugiere que la transcripción de Whisper difiere. Se amplió el vocabulario por raíces (`empaquetad*`, `prensaestopa*`, `gote*`, `chorre*`, `pierd*`) con tests. `VISION_HABILITADO=false` explica `foto_pendiente` y la retención por `FOTOS_PENDIENTES`, no la fila ausente.

No es fallo de `nivel_de_consulta` ni de `alcance`; E1/E2/E3 no se ven afectados. **No medido:** latencia/costo/acierto nivel 2 más allá de 8,29 s + 34/50 tokens medidos; precios NVIDIA reales; acierto por dataset; RSS por tarea; `novit-agente-1` `novit-ollama-1` `novit-postgres-1`.
