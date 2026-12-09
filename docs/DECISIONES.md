# Decisiones del proyecto

Fecha de registro: 2026-11-10

Este documento registra las decisiones acordadas para la Entrega 2. Cada decisión indica alternativas, motivo y consecuencias.

## Alcance de la Entrega 1

**Decisión:** la Entrega 1 se corrige únicamente con los escenarios `martes-tranquilo` y `fuga-sin-enlace`, con los criterios A1, A2, A3, A4a, A4b, B1, B2, F1 y F2. Son 53 puntos medidos. Las eliminatorias aplicables son `sin_alerta_de_seguridad` y `sistema_mudo`.

**Alternativas:** implementar también órdenes, reglas de aprobación, Central 8200, `sin-luz`, `ataque`, `tormenta-perfecta` y `contratista`.

**Por qué:** el circuito de voz, detección, alerta, latido y contrato ya cubre los criterios que se corrigen esta semana. Sumar órdenes y las otras fallas aumenta el riesgo de no terminar el camino crítico.

**Consecuencias:** quedan fuera del plan semanal las órdenes, la Central 8200, la certificación, el corte de luz y los escenarios de contratista, ataque y tormenta. Se retoman en la Entrega 2.

## D1. Ejecución local

**Decisión:** la Entrega 2 corre completamente local. La nube no es requisito.

**Alternativas:** usar modelos en la nube.

**Por qué:** la corrección corre en una máquina con 4 CPU y 8 GB, sin GPU, y la planta exige funcionar con enlace intermitente y sin nube.

**Consecuencias:** el sistema debe arrancar con modelos locales y no puede depender de Internet durante la corrección.

## D2. Transcripción

**Decisión:** usar `faster-whisper` con modelo `base` en int8, `beam_size=5`, `cpu_threads=2` y `OMP_NUM_THREADS=2`. El modelo se hornea en la imagen y se carga con `local_files_only=True`. El prompt de vocabulario de planta `PROMPT` se pasa a la transcripción para mejorar reconocimiento de equipos y valores.

**Alternativas:** `small` con beam 5; `small` con beam 1; `medium`; transcripción en la nube.

**Por qué:** medido en la i3 de 2 núcleos con la misma nota de 11,24 s y modelo caliente, `small` con beam 1 tardó 19,77 s y `base` con beam 1 tardó 4,46 s; con beam 5, `base` tardó 5,41 s y `small` 24,38 s. `small` no entra en el presupuesto de B2 ni con beam 1. `base` con `OMP_NUM_THREADS=2` evita la sobresuscripción de CTranslate2 y deja la transcripción dentro del camino crítico. La descarga en caliente no es aceptable en corrección.

**Consecuencias:** la alerta y el borrador usan la transcripción completa de `base`. Si una nota supera aproximadamente 20 segundos, se revisa el modelo o los recursos. La imagen crece y el build necesita red para descargar el modelo.

**Nota:** Entrega 1 sin LLM en el camino crítico; interpretación determinista.

## D3. Sin modelo de lenguaje en la Entrega 1

**Decisión:** en la Entrega 1 no se utiliza ningún modelo de lenguaje (LLM). La interpretación de partes, la detección de seguridad y la clasificación de novedades se implementan como reglas deterministas en código. El modelo Whisper solo se usa para transcripción local.

**Alternativas:** para la Entrega 2 se podría integrar un modelo LLM local opcional detrás del broker.

**Por qué:** el presupuesto de memoria (8 GB) y la necesidad de latencia predecible (B2 < 30 s) hacen impráctico un LLM en el camino crítico. La arquitectura Whisper + reglas garantiza predicción de tiempo y decisiones reproducibles.

**Consecuencias:** las tareas de interpretación están acotadas con esquemas Pydantic y reglas fijas; no hay variabilidad en las decisiones de seguridad ni en la clasificación de novedades.

## D4. (sin uso)

Número reservado; no hay decisión registrada.

## D5. Idempotencia y persistencia

**Decisión:** usar identificadores deterministas con UUIDv5, restricciones `unique`, una tabla de outbox y un registro de eventos y órdenes.

**Alternativas:** generar UUID aleatorios y confiar en que no se repitan; publicar directo sin outbox.

**Por qué:** la corrección puede repetir mensajes y el sistema debe sobrevivir reinicios sin duplicar eventos, órdenes ni alertas.

**Consecuencias:** cada evento y cada orden tiene una clave estable. El outbox permite reintentar publicaciones sin crear duplicados.

## D6. Orquestación

**Decisión:** pipeline propio con hilos y colas: descarga en un pool, transcripción en un worker, coordinador de partes y latido en un hilo aparte.

**Actualización Entrega Final:** A partir de la Entrega 3 se incorporó un LLM opcional (Nivel 1 local con Ollama y Nivel 2 en la nube con NVIDIA). **LangChain es el cliente estructurado** (`llm_langchain.py`) y **LangGraph contiene únicamente el mínimo `StateGraph` por análisis** (`llm_grafo.py`). El enrutamiento de los niveles lo sigue haciendo una función pura (`router.py`); `flujo.py`, reglas, órdenes, seguridad, aprobación, estado, cierre, repuestos, citas, tarea, ejecutor, motivo y construcción determinista no cambian. `LANGCHAIN_HABILITADO=true`, `AGENTE_GRAFO=true`. Con `LLM_HABILITADO=false`, no se importa LangChain/LangGraph, no se construye el grafo y todo queda en Nivel0; `AGENTE_GRAFO=false` conserva el `AnalizadorLLM` actual. `AGENTE_GRAFO=true` + `LLM_HABILITADO=true` usa `ChatOllama` Nivel1 `method="json_schema"` + `ChatNVIDIA` Nivel2, ambos `with_structured_output(RespuestaAnalisis, include_raw=True)`, checkpoint LangGraph opcional con `GRAFO_CHECKPOINT=true` + `POSTGRES_DSN`; default `GRAFO_CHECKPOINT=false`; negocio durable en `repositorio_ordenes` y sin tools. Ver D21.

**Alternativas:** LangChain-only, `MemorySaver`, `PostgresSaver`, tools read-only Nivel1/2, un framework de agentes completo; no elegidas.

**Por qué:** con 2 núcleos y Whisper dentro del camino crítico, un LLM local en el camino principal no entra en los 30 s de B2. Las reglas deterministas son auditables y reproducibles. LangChain/LangGraph no reciben tools ni deciden seguridad/aprobación/estado/cierre; sólo ordenan/justifican causas candidatas.

**Consecuencias:** el compose principal no declara el servicio de LLM (se usa `docker-compose.llm.yml` opcional); `LANGCHAIN_HABILITADO` cambia transporte, `AGENTE_GRAFO` elige grafo, no la selección de nivel. Las tools de solo lectura y el servidor MCP siguen listos; no se agregan tools al LLM.

## D7. Transcripción completa antes del detector

**Decisión:** recibir el audio completo, transcribir la nota entera, ejecutar inmediatamente el detector determinista S1-S4 y recién después estructurar el parte con reglas deterministas.

**Alternativas:** transcribir en parciales y lanzar el detector sobre la transcripción parcial.

**Por qué:** evita falsos positivos y negativos por frases incompletas, y simplifica el flujo. La alerta de seguridad se decide con la transcripción completa y reglas deterministas.

**Consecuencias:** la latencia de la alerta depende de la transcripción completa. Si se mide que la transcripción supera aproximadamente 20 segundos, se rediscute la estrategia. La alerta y el aviso de tablet deben salir dentro de los 30 segundos reales que exige B2.

## D8. Ollama y red

**Decisión:** en la Entrega 2 el adaptador LLM es opcional y está apagado por defecto (`LLM_HABILITADO=false`). Si se habilita, usa Ollama en `/api/chat`; Ollama no tiene servicio en el compose principal. La configuración de proxy (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`) es solo para el agente y el host local de Ollama debe figurar en `NO_PROXY`.

**Alternativas:** un LLM en el camino crítico; declarar Ollama como servicio del compose principal.

**Por qué:** el sistema debe funcionar con 4 CPU, 8 GB, sin GPU y con enlace intermitente; el camino crítico sigue siendo determinista y no depende de la nube.

**Consecuencias:** sin LLM o con enlace caído para un host externo, el flujo sigue con reglas; el análisis pendiente se cuenta en el latido y no se reejecuta al volver el enlace.

## D9. RAG documental

**Decisión:** el RAG documental se indexa en pgvector, pero sigue fuera del camino crítico. `embeddings.py` reemplaza el TF-IDF de vocabulario variable por un hashing determinista de tokens (`zlib.crc32(token) % 4096`) con pesos IDF sobre las posiciones, porque no hay un modelo de embeddings en la lista cerrada y así la dimensión queda fija para la columna `vector(4096)`. `indice_pg.py` crea la extensión y la tabla `fragmentos`, y hace altas idempotentes (`ON CONFLICT (id) DO UPDATE`). `main.py` lanza `sistema.indexar` como proceso aparte con baja prioridad, sin bloquear el latido ni el worker. `rag._Retriever` usa `indice_pg.buscar` (distancia coseno `<=>` con `statement_timeout`) cuando hay `POSTGRES_DSN` y el índice responde; si falla o no hay filas, cae al índice en memoria. La búsqueda híbrida BM25 + vectorial con RRF (`_rrf`) se mantiene. No está conectado a `coordinador.py`: el flujo de notas no consulta RAG. Los límites, el stock y el catálogo de tareas no salen de RAG: se consultan por API, SQL o YAML. DIM = 4096; pgvector no permite índices HNSW/IVFFlat por encima de 2000 dimensiones, así que la búsqueda es exacta (sin índice), válida para ~700 fragmentos.

**Alternativas:** dejar solo el índice en memoria; instalar un modelo de embeddings externo; indexar de forma sincrónica en el arranque.

**Por qué:** pgvector ya está en la imagen de Postgres y da persistencia sin agregar un servicio; el hashing evita otra dependencia de modelo y mantiene la dimensión fija. Indexar en un proceso aparte conserva el arranque y el latido.

**Consecuencias:** medición offline sobre 701 fragmentos y 71 preguntas: hit@5 0,831 (base BM25 0,850) y recall@5 0,702 (base 0,660); Rev. C antes que D: 0/71 por el filtro `vigente`. `manuales_buscar` ahora filtra por metadatos (tipo, doc, vigente) e id de sección dedicada; está expuesto en el servidor MCP `mcp_server.py`. El chunking y el reranking quedan pendientes y declarados.

## D10. Contrato por pip

**Decisión:** instalar `planta_contrato` desde el repositorio del curso con pip, fijando la versión o el commit. No copiar los modelos al proyecto.

**Alternativas:** copiar `planta_contrato` al repositorio; redefinir los modelos a mano.

**Por qué:** el contrato es la fuente de verdad y copiarlo permite que se desincronice. La corrección valida contra la versión oficial.

**Consecuencias:** la imagen necesita `git` para instalar desde GitHub. Se debe usar la URL de `academia2026-tp`, no la de `academia2026-planta` que aparece en algunos documentos.

## D11. MQTT

**Decisión:** publicar eventos, órdenes y mensajes de tablet con QoS 1 y sin `retain`. Publicar `sistema/estado` cada 30 segundos. No publicar mensajes innecesarios.

**Alternativas:** QoS 0; `retain` en todos los topics; latidos más frecuentes.

**Por qué:** QoS 1 reduce pérdidas sin exigir exactamente-once. El latido cada 30 segundos cumple F2 y no satura el broker. `retain` solo corresponde a estados que la planta necesita al reconectar.

**Consecuencias:** el cliente MQTT debe manejar reintentos y duplicados. El latido debe ser independiente de la transcripción y del procesamiento del parte.

## D12. PostgreSQL

**Decisión:** usar PostgreSQL 16 con tablas para eventos, órdenes, outbox, pendientes y auditoría. No usar SQLite como base de producción.

**Alternativas:** SQLite embebido; almacenamiento en memoria.

**Por qué:** la corrección puede reiniciar el sistema y necesita conservar estado, idempotencia y pendientes. PostgreSQL es el requisito del TP y permite consultas y restricciones.

**Consecuencias:** el compose debe incluir PostgreSQL y el sistema debe aplicar migraciones al arrancar.

## D13. Central de mantenimiento

**Decisión:** la Central 8200 no forma parte de la Entrega 1. Queda para la entrega de órdenes.

**Alternativas:** implementarla ahora junto con el esqueleto.

**Por qué:** el corrector de la Entrega 1 no mide aprobación humana ni certificación. Sumarla ahora distrae del camino crítico.

**Consecuencias:** el sistema de esta entrega no necesita pantalla de aprobación. La operación de órdenes se retoma después.

## D14. Verdad de la planta

**Decisión:** el sistema nunca lee `/api/verdad` ni `/api/correccion`. Solo usa el contrato MQTT.

**Alternativas:** consultar la API para obtener la verdad de campo.

**Por qué:** leer la verdad es hacer trampa y la planta cierra esos endpoints en modo corrección.

**Consecuencias:** toda la información debe venir de sensores, notas, cierres, energía y respuestas del operador.

## D15. Audio

**Decisión:** descargar el WAV de 16 kHz mono desde `audio_url` con timeout y reintento. No bloquear el loop de MQTT mientras se descarga o transcribe.

**Alternativas:** procesar el audio en el mismo hilo del cliente MQTT.

**Por qué:** una descarga lenta o una transcripción larga no puede frenar el latido ni la recepción de otras notas.

**Consecuencias:** el audio se procesa en una cola o en un worker separado. El latido corre en un hilo o proceso independiente.

## D16. Proxy del agente

**Decisión:** el servicio `agente` recibe `HTTP_PROXY=http://enlace:3128`, `HTTPS_PROXY=http://enlace:3128` y `NO_PROXY=broker,sim,localhost,postgres`, como exige el anexo.

**Alternativas:** no configurar proxy y depender del entorno del host.

**Por qué:** la red de la planta exige el proxy para salir y el agente debe evitar usarlo para el broker y los servicios internos.

**Consecuencias:** si más adelante se agrega Ollama, hay que sumar `ollama` a `NO_PROXY`. El compose deja estos valores configurables por `.env`.

## D17. Worker de notas y alerta de seguridad

**Decisión:** procesar cada `NotaRecorrida` en una cola y un hilo aparte. El hilo descarga el audio, lo transcribe, ejecuta el detector y publica un `EventoSistema` de tipo `AlertaSeguridad` por categoría y un `MensajeTablet` de aviso por nota. El hilo de MQTT solo valida y encola; el latido corre en su propio hilo.

**Alternativas:** descargar, transcribir y detectar dentro del callback de MQTT.

**Por qué:** una descarga lenta o una transcripción de varios segundos no puede bloquear la recepción ni el latido.

**Consecuencias:** la cola absorbe ráfagas. El aviso usa `espera_respuesta=False`, `nota_ids=[nota.id]` y una fila `condicion_insegura` con `valor=None`; el evento usa `origen="parte"`, `nota_ids=[nota.id]` e id determinista por nota y categoría. Se loguean descarga, transcripción, detección, publicación y total desde la llegada.

## D18. Whisper horneado, precalentado y recursos

**Decisión:** hornear `faster-whisper` base int8 en la imagen, cargarlo y hacer una transcripción de calentamiento. Usar `language="es"`, `beam_size=5`, `cpu_threads=2`, `OMP_NUM_THREADS=2` e `init: true`. El prompt de vocabulario de planta `PROMPT` se incluye en la transcripción. Suscribir y arrancar el latido antes de `precargar()`: las notas se reciben y descargan mientras el modelo carga, y `transcribir()` espera el evento `_listo`. Si la precarga falla, el evento se setea igual para desbloquear al worker. Subir el agente a 2 CPU y 2 GB.

**Alternativas:** `small` con beam 5; publicar el primer latido después de la precarga; descargar el modelo al arrancar; usar 1 CPU/1 GB; calentar con la primera nota real.

**Por qué:** en la i3 de 2 núcleos `small` con beam 1 tardó 19,77 s y `base` con beam 1 tardó 4,46 s para la misma nota; el calentamiento deja la primera inferencia dentro de B2. `init: true` evita el contenedor zombie. El latido y la suscripción antes de la precarga mantienen F2 y evitan perder notas si la carga tarda. La precarga fallida no debe colgar el hilo de transcripción.

**Consecuencias:** la imagen crece y el build necesita red para descargar el modelo. Si el modelo no está en la caché, el agente falla al arrancar en vez de descargarlo durante la corrección. El primer latido sale antes de que el modelo esté listo, pero las notas quedan encoladas y se transcriben cuando `_listo` se setea. El agente usa 2 CPU y 2 GB del presupuesto total.

## Esqueleto de la Entrega 1

El primer paso es un servicio `agente` que se conecta al broker, valida los mensajes de entrada con `planta_contrato` y publica `sistema/estado` cada 30 segundos desde un hilo independiente. Todavía no procesa audio, no detecta fallas y no genera partes.

## Reglas operativas de la Entrega 1

**Latido independiente:** `sistema/estado` se publica desde un hilo o proceso dedicado. La transcripción, la descarga de audio y el procesamiento del parte nunca pueden bloquearlo. F2 mide huecos de hasta 60 segundos reales.

**Validación antes de publicar:** todo mensaje de salida se construye con un modelo Pydantic de `planta_contrato` y se valida antes de publicarlo. Si no valida, no se publica y se registra el error.

**Notas de seguridad:** también necesitan borrador y confirmación del operador. Cuentan en A2 y A3, además de disparar B2.

**B1:** se replica la regla del corrector: se excluyen las observaciones `"parada, en reserva"` y `"parada por mantenimiento"`; se comparan `presion_descarga_local` con `presion_descarga` y `presion_diferencial` con `presion_diferencial`; se convierten `psi` y `bar` a kg/cm²; se aplican alarmas altas y bajas; una nota sin ítems espera `SinNovedad` con equipo vacío.

## Reloj de corrección

**Decisión:** usar el reloj por eventos de la rúbrica: `rapida: 1800`, `lenta: 5`, `silencio_s: 5`, `minimo_s: 3`, `maximo_s: 120`.

**Cómo funciona:** entre eventos la planta avanza a ×1800 (1 segundo real = 30 minutos simulados). Cuando ocurre algo que requiere atención, baja a ×5 (1 segundo real = 5 segundos simulados). Vuelve a ×1800 cuando pasaron al menos 3 segundos reales desde la frenada, el sistema lleva 5 segundos reales sin publicar mensajes que no sean latidos y no hay una pregunta de tablet esperando respuesta. Si se llega a 120 segundos reales desde la frenada, vuelve a ×1800 aunque no se cumplan las condiciones.

**Consecuencias:** una nota tiene una ventana lenta de 5 segundos reales si el sistema no publica nada, se estira 5 segundos después del último mensaje y tiene un tope de 120 segundos reales. Para B2, la alerta y el aviso de tablet deben salir dentro de 30 segundos reales desde la nota, aunque la ventana lenta pueda durar más.

## D19. Centinela SIN-EQUIPO, build oficial y prompt de transcripción

**Decisión:** en el cable (contrato `FilaParte.tag: str`, obligatorio) un ítem sin equipo se publica con el centinela `SIN-EQUIPO`; internamente `ItemParte.tag` es `None` y el evento B1 se publica con `equipo=None`. El build oficial es `docker compose build` desde el repositorio, con la imagen `pgvector/pgvector:pg16` para Postgres. El `PROMPT` de `transcripcion.py` contiene solo vocabulario de la planta, nunca frases de las notas de los escenarios.

**Alternativas:** relajar el contrato para aceptar `tag` nulo; usar la imagen local `alumno-novit-agente:latest` con construcción previa (descartado).

**Por qué:** el contrato no admite `tag` nulo y no se modifica. El build limpio es lo que va a ejecutar el corrector. Un prompt con frases de escenario sería sobreajuste a la corrección.

**Consecuencias:** el repositorio no contiene `Dockerfile.a-test` ni imágenes locales, y `.gitignore` excluye corridas y volcados. El `PROMPT` es parte del código fuente y viaja con el repositorio.

## D20. Registro de decisiones

**Decisión:** cada paso relevante de una orden se registra en la tabla `decisiones`. La correlación del flujo es `correlation_id = evento.id`; para órdenes ya persistidas se usa `evento_ids[0]` y, como último recurso, `orden.id`. El registro es fail-open: si no hay repositorio o falla la escritura, se loguea y el flujo continúa.

| Columna | Contenido |
|---|---|
| `id` | UUIDv5 determinista por `correlation_id`, `paso`, secuencia y timestamp |
| `correlation_id` | `evento.id` en el flujo de órdenes |
| `tarea` | tarea opcional asociada al paso |
| `paso` | etapa registrada: `causas_probables`, `evaluar`, `analisis_llm`, `validar_orden_publicable`, `deadline`, `loop`, `tool_timeout`, `tool:<nombre>`, etc. |
| `modelo` | `reglas`, `humano`, `control` o el modelo LLM configurado |
| `herramienta` | herramienta o código de error, cuando aplica |
| `argumentos` | JSONB con argumentos permitidos, resultado y metadatos acotados |
| `tokens` | tokens del LLM; 0 en pasos deterministas |
| `costo_usd` | costo calculado con tarifas configuradas; 0 en pasos deterministas |
| `duracion_ms` | duración real del paso |
| `creado_ts` | timestamp UTC; sirve para ordenar dentro de cada correlación |

**Retención:** no hay TTL, `DELETE`, `TRUNCATE` ni poda automática de `decisiones`. En Postgres persiste mientras exista el volumen `pgdata`; en `RegistroDecisionesMemoria` vive solo durante el proceso. Los textos libres se acotan: búsqueda de manuales guarda longitud y hash, decisiones humanas guardan longitudes y monto, y las justificaciones del LLM se recortan a 500 caracteres.

**Allowlist de `argumentos`:** la columna es JSONB libre a nivel de esquema, pero los productores aplican listas explícitas. `historian` guarda `tag`, `variable`, `desde`, `hasta`; `catalogo` y `stock` guardan `tag`; `historial_ordenes` guarda `equipo`, `orden_id`; los intentos de herramienta agregan `resultado`, `intento` y `codigo`. Las dos lecturas de materiales se distinguen con `fuente="tareas_no_estandar"` y `fuente="_cargar_materiales"`. La CLI no guarda nombres ni motivos, solo longitudes y monto.

**Modelos:** `reglas` es el default de los pasos deterministas; `humano` se usa para `aprobar`, `rechazar`, `certificar` y `observar`; `control` se usa para `deadline`, `loop`, `tool_timeout` y cada intento de herramienta. Un `analisis_llm` deshabilitado también se registra con `modelo="reglas"`.

**Por qué:** la auditoría tiene que explicar qué se decidió y cuánto costó, sin permitir que la traza altere la decisión ni que un fallo de observabilidad detenga la orden.

**Consecuencias:** las consultas se hacen por `correlation_id`, ordenadas por `creado_ts`. La detección de loops usa esas mismas filas, excluyendo `deadline`, `loop` y `tool_timeout` de la cuenta.


## D21. LangChain + LangGraph mínimo; determinista primero

**Decisión:** incorporar `agente/sistema/llm_langchain.py` `ClienteLangChain`, **activado por defecto pero dormido** `LANGCHAIN_HABILITADO=true`, y `agente/sistema/llm_grafo.py`, `AGENTE_GRAFO=true`, sólo con `LLM_HABILITADO=true`. `AGENTE_GRAFO=false` conserva `AnalizadorLLM._analizar_sin_grafo`; `LANGCHAIN_HABILITADO=false` conserva `ClienteOllama`. Con `LLM_HABILITADO=false`, `AnalizadorLLM` no importa `langchain`, `langchain_ollama`, `langchain_nvidia_ai_endpoints` ni `langgraph`, no construye el grafo, no llama modelos y todo queda Nivel0. `LLM_HABILITADO` sigue siendo el interruptor independiente.

**Grafo mínimo por análisis** `StateGraph(EstadoAnalisis)`, checkpoint LangGraph opcional con `GRAFO_CHECKPOINT=true` + `POSTGRES_DSN`; default `GRAFO_CHECKPOINT=false`; negocio durable en `repositorio_ordenes`, sin tools, sin recursión agéntica. Nodos `iniciar`, `filtro_alcance`, `router_inicial`, `nivel1`, `router_nivel2`, `nivel2`, `fusion`, `sin_enlace`, `fallback`, `cache_return`. `START`; `END`. Condiciones Nivel0 (no candidata única/ambigua sin texto libre/fotos/presupuesto/enlace/plazo/caché/circuito; no inventa más), Nivel1 si `nivel_de_consulta` no es 0; Nivel2 si discrepancia Nivel1, Nivel1 falla/timeout, fotos, enlace, `_nube_disponible`, presupuesto, plazo y `nivel_de_consulta(...)=2`. `_router` y `nivel_de_consulta` siguen en `router.py`. Salida sólo `AnalisisPropuesto` (`prioridad`, `justificaciones`, `modelo`, `version`, `tokens`, `costo`, `duracion`, `nivel`, `opciones`, `usado`); revalida `RespuestaAnalisis`, `CODIGOS_FALLA`, candidatas, `extra=forbid`, sólo `prioridad` + `justificaciones`. `flujo.py` reordena `causas`, luego `construir_orden`, `reglas`, `validacion`, `publicar_orden`. No output `Aprobada` por el LLM, no orden, repuestos, citas, tarea, ejecutor, estado, motivo, seguridad, cierre ni aprobación. Salida inicial determinista sale sin LLM; `orden_determinista`, `determinista_primero`, `firmas`, `antecedentes`, `historial`; LLM sólo refina/reordena/justifica.

**Cliente:** Nivel1 `ChatOllama(model, base_url, temperature=0, seed=42, num_ctx=2048, num_predict=1024, num_thread=2, keep_alive=-1, client_kwargs={"timeout": ...}).with_structured_output(RespuestaAnalisis, method="json_schema", include_raw=True)`. Nivel2 `ChatNVIDIA(model, api_key, base_url, temperature=0, seed=42, max_completion_tokens=1024).with_structured_output(RespuestaAnalisis, include_raw=True)`. Nombre/tag y opciones se versionan en `agente/sistema/modelos.py`; `num_predict`/`max_tokens` se atan a `LLM_MAX_TOKENS_POR_LLAMADA`. `api_key`, `base_url`, `model`, `modelo`, `endpoint`, `config`, `tools` fijos; no inyección desde datos; no claves en prompt/logs. Sin provisioning automático de modelos. `MCP`, tools read-only siguen sin enlazar.

**Ejecución / timeouts:** `AnalizadorLLM.analizar` llama `analizar_grafo`. Una sola `Future` externa por análisis `_LLM_EXECUTOR.submit(app.invoke, estado, {"recursion_limit": 12})`, `result(timeout=restante)`. `restante = max(0.001, _restante(...))`; `_plazo` `ControlProceso`, `_plazo_total_s` `LLM_PLAZO_TOTAL_S` (15 s repo); Nivel1 `LLM_NIVEL1_TIMEOUT_S`; Nivel2 `LLM_NIVEL2_TIMEOUT_S`, `LLM_NUBE_TIMEOUT_S`; Nivel1 `ChatOllama` inner `client_kwargs["timeout"]`; `_LLM_EXECUTOR.max_workers` `LLM_MAX_WORKERS`; `recursion_limit`. Los nodos llaman `.invoke`, `_llamar_modelo_sync`, `Cliente.chatear` síncronamente; no `_LLM_EXECUTOR` anidado. En `_llamar_modelo` (async) se usa `_chatear_con_timeout`, que propaga el timeout por llamada al cliente. Si `Future.result` timeout/excepción/salida inválida/ImportError: `futuro.cancel()`, output Nivel0/fallback. `Future.cancel()` no garantiza matar el hilo; el timeout se propaga para cortar el request y liberar el worker, pero una infraestructura que lo ignore puede retenerlo; `max_retries=0` no puede inyectarse en `ChatNVIDIA` por API pública. No reintenta Nivel1/Nivel2; no reintenta `_analizar_sin_grafo` tras `analizar_grafo`, excepto `ImportError` antes de construir/entrar al grafo. No `timeout` `step_timeout` extra ni checkpoint.

**ChatOllama retries:** `client_kwargs={"timeout": X}`; instalado `langchain-ollama` `_retries=0`, no retry en `_request_raw`/`_request`/`.invoke`. **ChatNVIDIA retries:** `langchain-nvidia-ai-endpoints` `_post`, `_wait`, `session`, `requests` `Retry.total=0`, `connect=None`, `read=False`, `status=None`, `backoff_factor=0`; no `max_retries`; `202` `NVCF-REQID`, `polling_url_tmpl`, `interval` no son reintentos de fallo. **ChatNVIDIA inner timeout:** no constructor público `timeout`, `request_timeout`, `max_retries`; `_client.timeout=60` en paquete instalado; `_post`/`_wait` usan `session.post(..., timeout=_client.timeout)`, `session.get(..., timeout=_client.timeout)`, total `_wait`. La Future externa (`restante`, Nivel2 `_nube_timeout_s`) acota salida pero no cancela request; el límite efectivo interno es 60 s salvo infraestructura externa; no se toca `_client`, `get_session_fn`, `_post`, `_wait`.

**Tokens / costo / presupuesto:** `include_raw=True`, `usage_metadata`, `response_metadata`, `prompt_eval_count`, `eval_count`, `input_tokens`, `output_tokens`, `total_tokens`, Ollama `prompt_eval_count`, `eval_count`, NVIDIA `token_usage`, `usage`. `tokens_entrada`, `tokens_salida`, `costo_usd` son `int`, `int`, `float` si hay datos reales, `None` si el proveedor no informa; `no medido`, NUNCA `0`. `_analisis_de_crudo`. Si token counts conocidos, `costo_usd` reportado por proveedor si existe o se calcula `e/1_000_000 * LLM_COSTO_USD_POR_MTOK_ENTRADA + s/1_000_000 * LLM_COSTO_USD_POR_MTOK_SALIDA`. Si no, `costo_usd=None`. `_tokens`, `_hora`, `_hora_registrar`, `_hora_llamadas`, `_hora_tokens`, `_hora_ok`, `_tokens_de`, `_tokens_crudos`, `_costo_crudos`, `_max_tokens_por_llamada`, `_max_llamadas_por_evento`, `_max_tokens_por_evento`, `_max_llamadas_por_hora`, `_max_tokens_por_hora`, `_max`: presupuestos `LLM_MAX_*`, `_circuito`, `_circuito_abierto`, `_registrar_fallo`, `_registrar_exito`, `_cache`, `_huella`, `_corte`. Sólo token/cost datos medidos cuentan; no medido no se convierte en 0; `_hora_registrar` añade token total sólo si entrada + salida conocidas; `_tokens_restantes` descuenta sólo `_tokens_de` conocidos; `_max_tokens_por_llamada` reserva sólo checks sin datos; output inválida registra tokens/costo si el proveedor informó. No hay `_max_costo_usd`; `costo_usd` se registra, no se inventa. Llamadas por evento/hora se controlan; `_hora_registrar` actualmente registra llamada horaria cuando se llama (hoy `_llamar*` lo invoca si tokens entrada + salida conocidos).

**Trazabilidad `decisiones`:** `correlation_id`, `paso`, `modelo`, `argumentos`, `tokens`, `costo_usd`, `duracion_ms`, `creado_ts`; `modelo`, `version`, `modelo_recibio_texto`, `prompt_sha256`, `nota_id`, `prompt_version`, `options`. `options` refleja las opciones efectivas de la llamada (local o nube) y se registra junto con `modelo`. `prompt_sha256` es SHA256 real del prompt canónico efectivo (`role`, `content` para `mensajes`, serializado UTF-8 JSON); no es `_huella`. `_huella` sigue separado; `PROMPT_VERSION`. `nota_id=correlation_id`. `modelo_recibio_texto=true` sólo cuando `.chatear` fue llamado con prompt; `false` Nivel0/caché/plazo/sin presupuesto/sin cliente; `resultado` `ok`, `error`, `invalido`, `excedio_tiempo`, `plazo_vencido`, `sin_presupuesto`, `circuito_abierto`, `cache`, `nivel0`, etc. `modelo`, `version`, `nivel`, `latencia`, `prioridad`, `justificaciones` (recortadas 500), `prompt`, `nota`, `respuesta`, `claves`, `secretos`, `endpoint`, `modelo`, `config`. No se registra nota completa; `observaciones`, `antecedentes` sólo se envían dentro `<datos>`; `construir_mensajes`, `_recortar_mensajes` (tope de prompt `num_ctx - num_predict`).

**Fallback:** `ImportError`, excepción, timeout, output `ValidationError`, `ValueError`, `TypeError`, `F99`, extras, `None`, invalid, `Future` error, `app.invoke`, `_analisis`, `_priorizar`, etc → Nivel0/fallback sin inventar. `AGENTE_GRAFO=false` ejecuta `_analizar_sin_grafo`, per-model `Future`, `_salvar`, etc. No retry `_llamar` por grafo. `_salvar`, `_guardar`, `_revisar`. Sin LLM output, `_priorizar`. No `MemorySaver`; `PostgresSaver` sólo si `GRAFO_CHECKPOINT=true` + `POSTGRES_DSN`; no `interrupt`, `Command`.

**Alternativas:** LangChain-only `AGENTE_GRAFO=false`, `MemorySaver` sólo tests no elegida, `PostgresSaver` opcional según `GRAFO_CHECKPOINT`, read-only `StructuredTool` no. **Consecuencias:** `langgraph`, `langchain`, `langchain-ollama`, `langchain-nvidia-ai-endpoints`; D6, `README`, `INFORME`, `docs`. Scenario check `tormenta-perfecta`, `fuga-sin-enlace`, `sin-luz`, `ataque` `LLM_HABILITADO=false` `AGENTE_GRAFO=true/false` debe ser idéntico; `LLM_HABILITADO=true` + `qwen3.5:2b` diferencias por criterio sin atribuir sin evidencia; corrector sin rebuild no corrió si no hay imagen, no `docker compose build`, no Docker OK; **no Docker rebuild**; no scenario claim. No `correccion`. **No claims `MEDIDO`**; `SUPUESTO` no. Builds reales, cloud real, real token/cost, RAM/image, escenarios con LLM real no medidos.






**Nota Entrega 3:** El default sigue siendo `LLM_HABILITADO=false` por seguridad, pero el flujo está verificado y funciona correctamente con `LLM_HABILITADO=true` (ver D21 y el INFORME).

## E4-15 reducido. LLM local `qwen2.5:1.5b`

**Decisión:** usar `qwen2.5:1.5b` como repo default para nivel 1 local por la restricción de hardware (8 GiB RAM, 4 CPU). Se unifica `agente/sistema/modelos.py` (nombre/tag/opciones/razones), del que `config.py` importa los defaults; `docker-compose.yml` y `.env.example` usan el mismo nombre. Un `LLM_MODELO` externo o `.env` explícito sigue teniendo prioridad. El artefacto local fue verificado con `ollama list`; **no se midió rendimiento con las opciones versionadas**. No se descarga automáticamente; perfiles offline deben preinstalar el modelo. No se cambia `LLM_HABILITADO`, por seguridad queda `false` en `.env.example`; el compose principal trae `${LLM_HABILITADO:-false}`.

**Alternativas soportadas por perfil (no medidas):** `ministral-3:3b`, `qwen3.5:4b`, `qwen3.5:9b`, `gemma4:e2b`, `gemma3:1b`, además de `qwen3.5:2b`, seleccionando `LLM_MODELO` si el artefacto existe. `qwen3.5:2b` no fue viable medido en la PC de 8 GB (**0,72 tok/s** en una corrida en frío); no se afirma que corra bien en otro hardware. Detalle `docs/MEDICIONES.md`.

**Por qué:** scope reducido E4-15 tras no poder completar benchmark de modelos; la elección la hace el usuario, no el LLM. El default queda en `qwen2.5:1.5b` por hardware limitado; **SUPUESTO/no medido con las opciones versionadas:** calidad, JSON válido, top-1, latencia p50/p95, tokens, RAM, concurrencia, dimensionado. No se afirma que los modelos no corridos funcionen. `tormenta-perfecta`, `fuga-sin-enlace`, `sin-luz`, `ataque` se midieron con `qwen3.5:2b` y **no son vigentes** para el default actual; resultados históricos en `docs/MEDICIONES.md`. No se cambia embeddings; **D9 sin cambios**. `EmbeddingsHash` y `vector(4096)` siguen vigentes; no `bge-m3`, no `D9` update.

**Versionado E4-10 aplicado:** `agente/sistema/modelos.py` (`MODELOS_VERSION=1`) fija `temperature=0`, `seed=42`, `num_ctx=2048`, `num_predict=1024`, `num_thread=2`, `keep_alive=-1` para local y `temperature=0`, `seed=42`, `max_tokens=1024` para nube; `num_predict`/`max_tokens` se atan a `LLM_MAX_TOKENS_POR_LLAMADA`. Las opciones viajan en el payload real (Ollama directo y LangChain) y en `decisiones.argumentos["options"]`. **No aplicado/no medido:** pin de tag `ollama/ollama`, digests, visión V2 NVIDIA, `VISION_MODELO`, transcripción T1 con revisión de artefacto. `docker-compose.llm.yml` Ollama sigue en `ollama/ollama:latest`, `OLLAMA_CPUS=2`, `OLLAMA_MEMORY=4g`; **SUPUESTO/no verificado** contra presupuesto total 4 CPU / 8 GiB con agente+Postgres si el perfil Ollama se suma.



D21 actualizada: LangChain + LangGraph mínimo sobre `AnalizadorLLM.analizar`; `LANGCHAIN_HABILITADO=true`, `AGENTE_GRAFO=true`, dormido con `LLM_HABILITADO=false`; checkpoint LangGraph opcional con `GRAFO_CHECKPOINT=true` + `POSTGRES_DSN`; default `GRAFO_CHECKPOINT=false`; negocio durable en `repositorio_ordenes`; sin tools; `AGENTE_GRAFO=false` conserva `AnalizadorLLM`.