# Seguridad y límites de entrada

## Principio que no se negocia

Ninguna cuota o límite de tamaño puede impedir, descartar, retrasar ni degradar:

- una alerta de seguridad S1-S4;
- un parte completo por la vía determinista;
- una orden, en particular la orden de revisión por seguridad;
- `aprobar`, `rechazar`, `cerrar` o `certificar`;
- un cierre recibido;
- una alerta por audio/texto porque una foto o el LLM/visión fallen.

Las cuotas de esta fase sólo pueden omitir análisis opcional (LLM/visión) o
dejar trabajo opcional pendiente. Cuando se recorta, trunca, descarta por
tamaño o se omite una ruta opcional, se registra la razón y el límite en
`RegistroDecisiones` y se avisa a la tablet con `MensajeTablet` y
`espera_respuesta=False`. No se informa un límite aplicado en silencio. Una
foto inválida, ilegible, demasiado grande, excedente o sin análisis queda
`foto_pendiente`; no bloquea la alerta ni el resto del parte.

Todos los valores indicados son `int`/`float` leídos de variables de entorno y
tienen estos valores por defecto. No se inventan rangos físicos numéricos ni
se recortan silenciosamente valores de sensores.

## Controles implementados

| Control | Límite y variable de entorno | Dónde | Test / verificación |
|---|---|---|---|
| Paquete MQTT entrante | `MQTT_MAX_PAYLOAD_BYTES=65536`; payloads más grandes se descartan **antes** de `model_validate_json`, con log, `RegistroDecisiones` (`paso="limite_payload"`) y contador. No se puede impedir que paho reciba el paquete completo; no existe `message_size_limit` agregado al broker. | `agente/sistema/mqtt.py`, `_on_message` | `tests/test_limites_entrada.py::TestLimitePayloadMQTT` |
| Audio por nota | `AUDIO_MAX_BYTES=4194304`; lectura por chunks; si se corta un WAV válido, se reescribe un WAV válido con los frames completos recibidos. `AUDIO_MAX_DURACION_S=120`; WAV con más duración se recorta a 120 s. Si la truncación por bytes no permite reconstruir un WAV, queda pendiente/avisa; la alerta no queda bloqueada por un límite si hay otro camino. | `agente/sistema/audio.py`, `_normalizar_wav`, `descargar_audio`; `WorkerNotas` | `tests/test_limites_entrada.py`, test de WAV cortado por bytes que sigue transcribiéndose; test de duración; tests de alerta sin audio/foto válida; `tests/test_cuotas.py` |
| Fotos por nota | `FOTOS_MAX_POR_NOTA=8`. Las URLs excedentes no se descargan; quedan `foto_pendiente`. `FOTO_MAX_BYTES=4194304`. `FOTO_MAX_PX=4096`. `FOTO_MAX_PX_VISION=1600`. `FOTO_MAX_PIXELES=16777216`. | `agente/sistema/worker.py`, `agente/sistema/fotos.py` | `tests/test_limites_entrada.py`: imagen chica, cuerpo corrupto, “bomba”, > bytes, > dimensiones, >8; `tests/test_fotos.py` |
| Validación de imagen | Firma JPEG/PNG/WEBP/GIF/BMP; contenido real verificado con Pillow `Image.open`, `verify()`, reapertura y `convert()`; `Image.MAX_IMAGE_PIXELS`. JPEG usa `draft()`. `ImageOps.exif_transpose`; convertir a RGB; reducir a máximo 1600 px para visión; salida JPEG temporal; borrar originales. No se confía en extensión ni sólo en magic bytes. Imagen inválida queda pendiente, no lanza. | `agente/sistema/fotos.py`, `_preparar_imagen`, `_firma_imagen`; `requirements.txt` incluye `Pillow>=11.0,<13` | `tests/test_limites_entrada.py`, `tests/test_fotos.py` |
| Texto de nota | `NOTA_TEXTO_MAX=2000`. **Primero** se ejecuta `detectar()` sobre el texto transcripto completo; sólo después se recorta el texto que recibe interpretación/LLM. Si hay recorte, `motivo="texto_nota"`. | `agente/sistema/worker.py`, `_procesar`; `agente/sistema/seguridad.py` | `tests/test_limites_entrada.py`: frase S1 al final de un texto largo sin perderse; test `test_alerta_s1_y_parte_completo_salen_igual`; `tests/test_cuotas.py` |
| Texto de respuesta | `RESPUESTA_TEXTO_MAX=1000`. `ID_MAX`, `URL_MAX`, `OPERADOR_MAX`. | `agente/sistema/limites.py`, `limitar_respuesta`; `CoordinadorPartes._procesar_respuesta` | `tests/test_limites_entrada.py`, `tests/test_cuotas.py` |
| Ítems y observaciones | `ITEMS_MAX=24`. `OBSERVACION_MAX=500`. `tag`, `variable`, `unidad` ≤ `ID_MAX=128`. `foto` URL ≤ `URL_MAX=2048`. Los `ItemParte` excedentes se descartan **sólo después** de construir/ordenar los ítems, conservando los primeros `ITEMS_MAX`; toda truncación/recorte avisa; el resto del parte y la alerta no se bloquean. | `agente/sistema/limites.py`, `limitar_items`; `CoordinadorPartes._limitar_items` | `tests/test_limites_entrada.py`, `tests/test_cuotas.py` |
| IDs, URLs y operador | `ID_MAX=128`, `URL_MAX=2048`, `OPERADOR_MAX=64`. `NotaRecorrida`: `id`, `recorrida_id`, `operador`, `audio_url`, `fotos`, URLs de fotos. `RespuestaOperador`: `id`, `mensaje_id`, `operador`, `audio_url`. `NotaCierre`: `id`, `orden_id`, `tecnico`, `audio_url`, `fotos`. `fotos`. `Mensaje`/ítem URLs. CLI `--por` ≤ 64. | `agente/sistema/limites.py`, `limitar_nota`, `limitar_respuesta`, `limitar_cierre`; `agente/sistema/cli.py` | `tests/test_limites_entrada.py`, `tests/test_cuotas.py`, `tests/test_cli_auth.py` |
| Sensores | Descartar `NaN`, `+inf`, `-inf`; `valor=None` sigue permitido. Rechazar `tag`, `variable`, `unidad`, `ts`, longitudes inválidas; `ts` debe tener zona. `ts` duplicado o fuera de orden no se vuelve a evaluar. `unidad` debe coincidir con `/api/planta` cuando el catálogo conoce `(tag,variable)`. `tag,variable` desconocidos se rechazan cuando el catálogo está cargado. `SENSORES_MAX_LECTURAS`, `SENSORES_HORIZONTE_HORAS`, `SENSORES_ANOMALIA_*`. No hay rangos físicos inventados. | `agente/sistema/eventos_sensores.py`, `_valida_lectura`; `agente/sistema/sensores.py`; `agente/sistema/catalogo.py`, `unidades` | `tests/test_sensores_validacion.py`, `tests/test_eventos_sensores.py` |
| Salida de visión | `RespuestaVision` con `extra="forbid"`, `strict=True`; `dano_estructural_grave: bool`; `evidencia: str`; `tag`, `variable` opcionales verificadas contra ítems reales; `fila` `int` opcional; `0 <= fila < len(items)`; `fila`, `tag`, `variable` coherentes; `ID_MAX`. Schema inválida, contenido no verificable o falla ⇒ `AnalisisFoto.pendiente`, registro `paso="vision_respuesta_rechazada"`, cola `_marcar_pendiente`. `evidencia` termina acotada por `OBSERVACION_MAX` al construir el ítem, con aviso. No se inventan tags/variables ni evidencia. `VISION_HABILITADO=false` por defecto. | `agente/sistema/vision.py`, `RespuestaVision`, `_sanitizar_respuesta_vision`, `AnalizadorVisionOllama`; `agente/sistema/fotos.py`, `asociar_fotos`; `agente/sistema/coordinador.py`, `_analizar_fotos`, `_limitar_items` | `tests/test_vision_validacion.py`, `tests/test_fotos.py::test_foto_pendiente_no_bloquea_alerta_s1_ni_resto`, `tests/test_limites_entrada.py` |
| Cuotas por nota/recorrida/operador/escenario | `CUOTA_NOTAS_HORA_OPERADOR=30` notas/h/operador; `CUOTA_NOTAS_HORA_ESCENARIO=120` notas/h/escenario; `CUOTA_NOTAS_RECORRIDA=50`; `CUOTA_FOTOS_RECORRIDA=100`; `CUOTA_AUDIO_RECORRIDA_S=3600`. `ESCENARIO_NOMBRE` (o `PLANTA_ESCENARIO` fallback) identifica el escenario. Las ventanas horarias son **deslizantes de 1 h** y se liberan solas. Los topes por recorrida son totales. Los topes por nota ya aplicados (8 fotos, 120 s, 4 MiB, etc.) no se duplican. | `agente/sistema/cuotas.py`, `CuotasOpcionales`; `WorkerNotas`; `docker-compose.yml`, `.env.example` | `tests/test_cuotas.py`, test con todas las cuotas agotadas, test `tormenta-perfecta`, `libre`, operador cambiado, ráfaga, hora |
| Cuotas LLM por evento/hora/escenario | Existentes y se conservan: `LLM_MAX_TOKENS_POR_LLAMADA`, `LLM_MAX_LLAMADAS_POR_EVENTO=2`, `LLM_MAX_TOKENS_POR_EVENTO=4096`, `LLM_MAX_LLAMADAS_POR_HORA=60`, `LLM_MAX_TOKENS_POR_HORA=100000`. Agregados por escenario en ventana deslizante 1 h: `LLM_MAX_LLAMADAS_POR_ESCENARIO_HORA=240`, `LLM_MAX_TOKENS_POR_ESCENARIO_HORA=400000`. Si `_hora_ok` o `_max_llamadas_por_evento` rechaza, se registra `analisis_llm` `resultado="sin_presupuesto"` con `motivo`, se avisa tablet si el caller provee `notificar_tablet`, y se sigue el resultado determinista. | `agente/sistema/llm.py`, `_hora_ok`, `_hora_registrar`, `_analizar_sin_grafo`; `agente/sistema/llm_grafo.py`, `_router_inicial`; `agente/sistema/ordenes_worker.py`, `_avisar_tablet`; `agente/sistema/cuotas.py` | `tests/test_cuotas.py`, `tests/test_llm*.py`, `tests/test_cuota_control.py` |
| Profundidad, fan-out, recursión, total | `CUOTA_PROFUNDIDAD=3`. `CUOTA_FANOUT=8`. `CUOTA_TOTAL=32`. `UMBRAL_LOOP_PASOS` (default 3, `CUOTA_PROFUNDIDAD` fallback). `ControlProceso.detectar_loop`, `verificar_fanout`, `motivo_control`; `GRAFO_RECURSION_LIMIT=CUOTA_TOTAL`; LangGraph `recursion_limit`. `FLUJO_LIMITE_S`, `MAX_CORRECCIONES`, `TRANSCRIPCION_LIMITE_S`, `AUDIO_TIMEOUT_S`, `PHOTO_TIMEOUT_S`, `PHOTO_INTENTOS`, `AUDIO_INTENTOS`. | `agente/sistema/control_flujo.py`; `agente/sistema/flujo.py`; `agente/sistema/llm_grafo.py`; `agente/sistema/corte.py` | `tests/test_cuota_control.py`, `tests/test_llm_grafo*.py`, `tests/test_control_flujo*.py`, `tests/test_corte.py` |
| Registro | `registrar_directo`; `RegistroDecisiones`; `RegistroDecisionesMemoria`; `RepositorioDecisionesPostgres`; `MODELO_CONTROL`; `MODELO_HUMANO`. Los argumentos registran `motivo`, `detalle`, `meta`, `motivos`, `detalles`, `maximo`, `cantidad`, `bytes`, `maximo`, `operador`, `autenticado`; no se registra `CLI_AUTH_TOKEN` ni secretos. | `agente/sistema/repositorio_decisiones.py`; `agente/sistema/limites.py`, `avisar_limites`; `agente/sistema/cli.py` | `tests/test_limites_entrada.py`, `tests/test_cuotas.py`, `tests/test_decisiones.py`, `tests/test_cli_auth.py` |
| CLI opcional | `CLI_AUTH_TOKEN` vacío por defecto. Si está definida (non-empty), exige `--token` y comparación `secrets.compare_digest` para `aprobar`, `rechazar`, `cerrar`, `certificar`. `--por` sigue obligatorio y ≤ `OPERADOR_MAX`. El nombre real queda en `argumentos["operador"]`, `modelo=MODELO_HUMANO`, paso `aprobar`/`rechazar`/`cerrar`/`certificar`, `correlation_id`, con `autenticado=true`, además de `len_por`, sin registrar el token. Con `CLI_AUTH_TOKEN` no definida se conserva el flujo actual sin token y se emite `log.warning`. `CLI_AUTH_TOKEN` pasa al contenedor en compose. | `agente/sistema/cli.py`, `COMANDOS_AUTH`, `_parser`; `.env.example`, `docker-compose.yml` | `tests/test_cli_auth.py`; tests existentes de aprobar/rechazar/cerrar/certificar; `tests/test_cli.py` |
| Cierre sin depender de cuotas | `ManejadorCierres`, `aplicar_cierre`, `WorkerCierres`, `NotaCierre`, `ordenes`, `repositorio_cierres`, `registro_cierre`; `limitar_cierre` aplica tamaño pero no rechaza por cuota. La transición a `Cerrada`/`Certificada` y la aprobación no consultan `CuotasOpcionales`. `WorkerCierres` recorta `NOTA_TEXTO_MAX` y avisa, pero no bloquea por límite; audio/fotos no son condición de cierre. | `agente/sistema/cierres.py`; `agente/sistema/cli.py`; `agente/sistema/transiciones.py`; `agente/sistema/ordenes.py` | `tests/test_cierre_paso0.py`, `tests/test_cierre*.py`, `tests/test_cuotas.py`, `tests/test_cli_auth.py` |

## Registro y notificación

`avisar_limites` / `avisar_limite` construyen `MensajeTablet`, publican en
`Topicos.TABLET`, registran `paso="limite_entrada"`, `modelo=MODELO_CONTROL`,
`motivos`, `detalles`, `meta`, `correlation_id`. `mensaje_id`,
`nota_ids`, `ts`, `operador`. `ClienteMQTT._on_message` registra
`paso="limite_payload"`. `WorkerSensores._descartar` registra
`paso="sensor_descartado"`. `AnalizadorVisionOllama` registra
`paso="vision_respuesta_rechazada"`. `ControlProceso` registra `loop`,
`deadline`, `fanout`. `WorkerOrdenes` publica tablet. `CLI` registra acción
humana `MODELO_HUMANO`; `motivo`, `habilita`, `monto`, `len_motivo`, etc. no
forman parte de los topes de esta fase.

Un fallo de publicar la notificación se logea, pero no convierte una cuota en
bloqueo de la alerta/parte/orden/aprobación/cierre. Una alerta S1 no se marca
como “ya truncada por cuota”; si una foto queda pendiente, `_fotos_pendientes`
y `_marcar_fotos` la registran y reintentan/pendiente sin apagar la alerta.

## Quota scenario `tormenta-perfecta` y `libre`: evidencia disponible

Fuente revisada: `correccion/corridas/*/*.json`.

- `tormenta-perfecta`: 11 corridas. 146 notas; 13-16 notas/run; pico por
  corrida **4 notas/hora**; `libre` **0 corridas guardadas**.
- Máximos observados en `tormenta-perfecta`: `fotos=1`, `items=5`,
  `observacion=25`, `respuesta=156`, `id_nota=10`, `id_recorrida=9`,
  `id_mensaje=36`, `audio_url=28`, `foto_url=41`, `texto=272`.
  `observacion=25`. Los límites elegidos no se derivan inventando un pico
  `libre`.
- Banco de voces del curso, si está disponible:
  `C:\Users\bever\Desktop\novit-curso\academia2026-tp\datos\voces\indice.json`;
  `libre=45`, sin timestamps; texto máximo `libre=183`; `tormenta-perfecta`
  nota máxima `272`. No hay corrida `libre` guardada ni pico real medido;
  escenario `libre` no fue ejecutado.
- La medición de máximos de audio en `agente/datos` / curso no prueba un pico
  `libre`. La validación local no corre escenarios.

## Confiabilidad agregada

### Órdenes `Aprobada` y reinicio

`RepositorioOrdenesPostgres.SQL_PENDIENTES` incluye `PendienteAprobacion`,
`Borrador` y `Aprobada`. `CoordinadorPartes.reanudar_pendientes` re-publica
cada orden `Aprobada` abierta en `Topicos.ORDENES` con el **mismo `id`** y el
mismo payload persistido; **no re-transiciona** (`transicionar` no se llama) ni
re-guarda (`guardar`, `guardar_si_estado` no se llaman). La re-publicación es
idempotente por `id`; cubre el caso en que `publicar_orden` persistió `Aprobada`
con `guardar_si_estado` pero `publicador(Topicos.ORDENES, ...)` falló. Cada
re-publicación registra `paso="republicar_aprobada"`, `modelo=MODELO_CONTROL`,
`orden_id`, `estado`, `equipo`, `correlation_id`. La exactly-once de entrega no
se infiere sin ack del tablet; el consumidor debe deduplicar por `id`. Tests:
`tests/test_confiabilidad.py`, test de restart con `publicador` original que
falla, `guardar_si_estado` ya ejecutado, `id` estable, sin nueva transición ni
save, repetido 20 veces. `tests/test_repositorio_ordenes.py` verifica `SQL`;
`tests/test_confiabilidad.py` verifica `ColaPendientes` restart sin duplicar
eventos/órdenes.

### Backoff exponencial + jitter + breaker reutilizable

`agente/sistema/backoff.py`, `BackoffCircuitBreaker`, `EstadoBreaker`
(`cerrado`, `abierto`, `semiabierto`). `reloj`, `aleatorio`, `registro`,
`correlation_id`, `failure_threshold`, `reset_timeout_s`, `backoff_base_s`,
`backoff_cap_s`, `jitter`. `record_failure`, `record_success`, `allow`,
`retraso_proximo`, `retraso_actual`, `proximo_intento`. `reset_on_recovery`.

Cada fallo registra `paso="backoff_reintento"`, `intento`, `retraso_s`,
`estado`, `motivo`. `breaker_abierto`, `breaker_semiabierto`, `breaker_cerrado`.
Apertura registra `reset_timeout_s`. `MODELO_CONTROL`. No se bloquea el hilo:
se calcula `_proximo_intento`; no hay `sleep`. Reintentos no descartan ni
pierden items; los pendientes persisten. Condición `allow`; si no se permite
intento, no se llama al recurso, pero no se saca la fila. Estado `semiabierto`
reserva una sola prueba; `record_success` cierra; `record_failure` reabre;
`reset_on_recovery` cierra; en `_marcar`, recuperación `_al_cambio(true)`;
`DespachadorDrenaje.recuperar()`; `SondaEnlace.record_success()`; drenaje
`_correr`. `_agendar_reintento`. Cuando la sonda confirma recuperación, el
breaker de `SondaEnlace` y `DespachadorDrenaje` se resetea/cierra y se dispara
`_correr` inmediatamente, sin esperar `_retraso_actual` ni `_proximo_intento`.
El backoff regula sólo frecuencia de intentos. No cambia `_procesar_seguridad`
ni `Latido`; alerta S1 y latido nunca llaman `SondaEnlace.espera_s`, nunca
esperan backoff. `_al_cambio` en `main` llama `ColaPendientes.actualizar_enlace`
y `DespachadorDrenaje.recuperar`.

Backoff `full jitter`: techo exponencial `min(backoff_cap_s,
backoff_base_s * 2**(intento - 1))`; con `jitter=true`, retraso
`aleatorio.uniform(0, techo)`; sin jitter, `techo`. `reset_on_recovery`.
Env / `.env.example` / `docker-compose.yml`:
`BACKOFF_BASE_S=0.5`, `BACKOFF_CAP_S=10`, `BACKOFF_JITTER=true`,
`BREAKER_FAILURE_THRESHOLD=3`, `BREAKER_RESET_TIMEOUT_S=5`. Defaults
conservadores. `SondaEnlace._intervalo_s` sin fallos; con fallos usa
`_retraso_actual`; `SondaEnlace.espera_s`; `SondaEnlace.probar`;
`_detener.wait`, no `time.sleep`. `_urlopen`, `_detener`. `_arriba`;
`_arriba` refleja el estado real confirmado; no asume enlace sólo porque el
breaker esté `Semiabierto`. Corte real: `_urlopen` error o `arriba=false` ⇒
`_arriba=false`; recuperación real `arriba=true` ⇒ `_arriba=true`.

`SondaEnlace` `_breaker`; `_registro`. `DespachadorDrenaje._breaker`;
`_registro`. Reintentos de `ColaPendientes` conservan `id`, `payload`,
`creado_ts`, `ON CONFLICT`, `estado_esperado`; `ids()`, `cantidad`. Reintentos
de `ColaFotosPersistida`, `_fotos_intentadas`, `_reintentar_tarea_foto`,
`_fotos_pendientes`. Filas `pendiente` / `procesado`. `pendientes_sincronizar`
sube durante corte y vuelve a 0; ver `tests/test_backoff.py`, `test_drenaje`,
`test_cola_salida`, `test_confiabilidad`. `tests/test_backoff.py` prueba
`closed/open/half-open`, una sola prueba, exponential/cap, full jitter
`AleatorioMedio`/`AleatorioMaximo`, `jitter=false`, `no sleep`, reloj
inyectado, `Sonda`, `Despachador`, `_agendar_reintento`, `_correr`, N fallos
sin martillar, no descarte, recuperación, `pendientes_sincronizar`. `no real
sleep`. `tests/test_confiabilidad.py` reinicio + concurrencia repetidas 20.

### Concurrencia, reinicio y registro con Postgres

`tests/test_confiabilidad.py`, `REPETICIONES=20`, `NOTAS`, `Barrier`,
`timeout`, `RLock`, `Thread`, `join`. N notas concurrentes `_id_orden`,
`_id`, `id_tablet`, `_clave`, `correlation_id`, ids `uuid.uuid5`; no ids
duplicados, no deadlocks. `RegistroDecisionesMemoria`, `RegistroDecisiones`,
`RepositorioDecisionesPostgres`, `_clave`, `_secuencias`, `_ultimos`. Restart
`ColaPendientes`, `ColaSalida`, `DespachadorDrenaje`, `Sugerencias`,
`ON CONFLICT`, `marcado condicional`. `RepositorioOrdenesPostgres`,
`SQL_GUARDAR`, `SQL_GUARDAR_SI_ESTADO`, `SQL_PENDIENTES`, `ordenes_abiertas`,
`_ya_abierta`, `_cache`, `_registro_ordenes`. Restart `Aprobada`. `_registrar`,
`medir_y_registrar`, `registrar_directo`, `_log_error_decision`. 

`RepositorioDecisionesPostgres.registrar` retry acotado
`REGISTRO_DECISION_REINTENTOS=3`, `ErrorPersistenciaDecision`,
`_ejecutar`, `_abrir_conexion`, `REINTENTOS_CONEXION_REGISTRO=1`,
`TIMEOUT_CONEXION_REGISTRO_S`, `SQL_GUARDAR`, `id_decision`, `creado_ts`,
`params`, `_clave`, `_secuencias`, `_ultimos`. Retry reutiliza `id_decision`
y `params`; `ON CONFLICT (id) DO NOTHING`; retry acotado `max(1,int(...))`.
Fallos lentos (`ErrorPersistenciaDecision`, slow Postgres) siguen sin perder
alerta `AlertaSeguridad`, `mensaje_seguridad`, `MensajeTablet` `Borrador`,
`OrdenSistema`, `Topicos.ORDENES`, `_procesar_seguridad`, `_procesar_parte`;
`registrar_directo` captura; `_publicar_orden` / `medir_y_registrar` no vuelve
a lanzar si `RegistroDecisiones.registrar` falla; si `RegistroDecisiones` sí
lanza `ErrorPersistenciaDecision`, `registrar_directo` sigue no relanzar.
Bounded retry interno `RepositorioDecisionesPostgres`. Config `.env.example`,
`docker-compose.yml`. `docs/SEGURIDAD`.

## Observabilidad y disponibilidad

### Logs

`agente/sistema/logs.py`; `LOG_FORMAT=text|json` (default `text`; `LOG_LEVEL`;
`main` `configurar_logging`; JSON `ts`, `level`, `logger`, `msg`,
`correlation_id`, `nota_id`, `paso`. `contextvars` `CORRELATION_ID`, `NOTA_ID`,
`PASO`. `WorkerNotas`, `WorkerOrdenes`, `registrar_directo`, `medir_y_registrar`.
No `api_key`, `token`, `password`, `passwd`, `secret`, `authorization`,
`credential`, `clave`, `LLM_API_KEY`, `NUBE_API_KEY`, `VISION_API_KEY`,
`CLI_AUTH_TOKEN`, `MQTT`, payload ni datos sensibles; `_argumentos_seguros`;
`sanitizar`, `_RE_BEARER`, `_RE_CLAVE_VALOR`, `_RE_QUERY_SECRETA`, `_RE_USUARIO_URL`,
`_RE_SECRETOS_LITERALES`. CLI token no se loguea. Formato `text` preserva
mensajes ya existentes; JSON no rompe salida `metricas`, `traza`, `habilita`,
`cierre`, `sugerencias`. Logs y `RegistroDecisiones` son cosas distintas:
`RegistroDecisiones` guarda `DecisionRegistrada`, `correlation_id`, `paso`,
`modelo`, `herramienta`, `argumentos`, `tokens`, `costo_usd`, `duracion_ms`.

### Métricas en memoria

`agente/sistema/metricas.py`, `Metricas`, `METRICAS`, `RLock`, `Counter`,
`deque`, `maxlen=1000`, `snapshot`, `reset`. Nunca bloquea ni lanza; valores
no medidos son `None`. `p50`, `p95`, `count`. Las métricas son de un solo
proceso; no hay endpoint HTTP.
- `notas_procesadas`.
- `eventos_por_tipo` (`SinNovedad`, `Escalado`, `AlertaSeguridad`, `Observada`,
  `Cerrada`, `Certificada`, `Rechazada`, `Aprobada`, `Ejecutada`, etc. según
  eventos realmente emitidos; no se inventa valor).
- `ordenes_por_estado`; `publicar_orden`, `republicar_aprobada`, `_publish`.
- `latencia_por_paso`, `registrar_directo`, `medir_y_registrar`, `duracion_ms`;
  `p50`, `p95`. Se registra `procesar_nota`, `procesar_orden`, `publicar_orden`,
  `aplicar_cierre`, etc. según `paso` real.
- `errores`, `_log_error_decision`, logs de fallo, `Sonda`, `Latido`, `MQTT`.
- `fallos_enlace`, `SondaEnlace.record_failure`, `_fallos`.
- `breaker_estado` `cerrado`/`abierto`/`semiabierto`, `BackoffCircuitBreaker`.
- `pendientes_sincronizar`, `ColaPendientes`, `Latido`, `_publicar`,
  `_cola`, `_pendientes`, `ColaFotosPersistida` pendientes reportadas.
- `llm_llamadas`, `llm_tokens_entrada`, `llm_tokens_salida`, `llm_tokens`,
  `llm_costo_usd`, `_registrar_metrica_llm`, `AnalisisPropuesto.tokens_entrada`,
  `tokens_salida`, `costo_usd`, `_tokens_de`, `_costo_crudos`; `None` si no
  medido, nunca inferido.
- `cuotas_excedidas`, `avisar_limites`, `CuotasOpcionales`, `_hora_ok`,
  `ControlProceso`, `limite_entrada`, `limite_payload`, `sin_presupuesto`,
  `CUOTA_*`, `LLM_MAX_*`, `CUOTA_TOTAL`, `CUOTA_FANOUT`, `CUOTA_PROFUNDIDAD`.
- `mensajes_descartados`, `mensaje_malformado`, `mensaje_duplicado`,
  `limite_payload`, `mensaje`. 
- Exposición HTTP: **no implementada; elección del usuario `No HTTP`**. No se abre
  puerto ni se expone `/metricas`, `/metrics`, Prometheus, JSON HTTP, token HTTP
  ni endpoint admin. 
- Snapshot CLI: `python -m sistema.cli metricas`. Imprime JSON `METRICAS.snapshot()`.
  Si se ejecuta como proceso separado (`docker compose exec agente ...` sin
  exponer HTTP), muestra el snapshot de **ese** proceso, no la memoria del
  proceso `agente`. La lectura periódica del proceso vivo es el log
  `resumen_metricas`; `metricas` no abre puerto. 
- **No implementado:** HTTP nuevo, Prometheus, persistencia de métricas,
  histogramas persistentes, dashboards, autenticación de métricas, rate limit
  externo, claims SLO sin medición.

### Resumen periódico en latido

`Latido`, `_publicar`, `_resumen_metricas`, `METRICAS_RESUMEN_HABILITADO=true`,
`METRICAS_RESUMEN_INTERVALO_S=60`, `LOG_FORMAT`. `METRICAS_RESUMEN_INTERVALO_S=0`
o `METRICAS_RESUMEN_HABILITADO=false` apaga. `_resumen_metricas`. Summary log
`resumen_metricas`, `json.dumps`, `enlace_ok`, `pendientes_sincronizar`. Cada
`Latido._publicar` publica `EstadoSistema`, `ts`, `sistema`, `enlace_ok`,
`pendientes_sincronizar`. `Latido` y alerta de seguridad no esperan backoff;
`_procesar_seguridad` no llama `SondaEnlace.espera_s`; `SondaEnlace` no toca
`_publicar`. `Latido` no depende de `_detener` backoff. Config
`.env.example`, `docker-compose.yml`. 

### Traza

`python -m sistema.cli traza CORRELATION_ID`. `sistema.traza.reconstruir_traza`,
`RegistroDecisiones.listar`, `DecisionRegistrada`. Reconstruye `evento`,
`orden`, `cierre`, `evento_ids`, `orden_ids`, `cierre_ids`, `pasos`. Lee
`publicar_orden`, `orden_id`, `evento_ids`, `estado`, `equipo`, `aprobar`,
`rechazar`, `cerrar`, `certificar`, `observar`, `registrar_cierre` /
`aplicar_cierre`, `cierre_id`, `nota_id`, `orden_id`. `registrar_directo`,
`medir_y_registrar`, `MODELO_CONTROL`, `MODELO_HUMANO`, `correlation_de_orden`.
`_argumentos_seguros`, `sanitizar`. Sin `registro`, `POSTGRES_DSN`, lista
vacía; `RepositorioDecisionesPostgres`, `Postgres`. `correlation_id`, `id`,
`nota_id`, `mensaje_id`, `orden_id`, `evento_id`, `evento_ids`. Si falta el id
no se reconstruye; no se inventa. 
- `CORRELATION_ID` contextual; `nota.recorrida_id` + `nota.id`; event id;
  `evento_ids[0]`. `NOTA-`, `EVT-`. Ejemplo:
  `docker compose exec agente python -m sistema.cli traza EVENTO_ID`.
- `tests/test_observabilidad.py`, `tests/test_fallas_reliability.py`,
  `tests/test_confiabilidad.py`, `tests/test_decisiones.py`, `tests/test_cierre*`.
- **No implementado:** exportar `traza` a otro sistema, cierre persistente
  aparte de `RegistroDecisiones`, reconstrucción sin id, reconstrucción sin
  `argumentos`, cambios retroactivos en `RegistroDecisiones` antiguos.

### Pruebas de falla con fakes (sin Docker / escenarios)

`tests/test_fallas_reliability.py`, `tests/test_observabilidad.py`,
`tests/test_confiabilidad.py`, `tests/test_backoff.py`, `tests/test_drenaje.py`,
`tests/test_cola_salida.py`, `tests/test_llm_grafo*.py`, `tests/test_llm*.py`.
Fakes; no red real, no Postgres real, no MQTT broker, no Ollama, no NVIDIA, no
SQLite externo contenedor. Casos:
1. `RegistroFlaky`, `RegistroSiempreFalla`, `ErrorPersistenciaDecision`,
   `RepositorioDecisionesPostgres._ejecutar`, `_abrir_conexion`, `_ejecutar`,
   `_clave`, `_secuencias`, `_ultimos`, `REGISTRO_DECISION_REINTENTOS`;
   Postgres caído y recuperado; slow Postgres; sin pérdida; `id_decision`
   estable; `ON CONFLICT (id) DO NOTHING`; no duplicar `id`.
2. `ClienteMQTT`, `_on_connect`, `_on_message`, `_mensajes_vistos`,
   `_marcar_visto`, `_descartar`, `_clave_mensaje`, `mensaje_malformado`,
   `mensaje_duplicado`, `limite_payload`, `mensaje`, `ValidationError`;
   reconectando; malformado; repetido; sin frenar resto; sin duplicar.
3. `AnalizadorLLM`, `_llamar_modelo`, `_llamar_modelo_sync`, `_analizar_sin_grafo`,
   `analizar_grafo`, `_registrar_metrica_llm`, `_salvar_tardia`, `LLM_OCUPADO`,
   `FuturesTimeoutError`, `TimeoutError`, HTTP 5xx; timeout; excepción;
   `_registrar_fallo`, `_registrar_exito`, `_circuito`, `_hora_ok`; sin perder
   alerta/parte; recuperación sin duplicar. `Ollama`, `NVIDIA`, `nivel1`,
   `nivel2`, `nube`, `CLIENTE_NUBE`, `LLM_NUBE`, `nivel_1`, `nivel_2`.
4. `GrafoRecursion` / `AppError`, `app.invoke`, `_filtro_alcance`; excepción;
   `_registrar`, `_registrar_fallo`; fallback `_fusion`, `_sin_orden`,
   `_con_orden`, `_publicar_orden`, `_encolar_orden`, `_encolar_orden_sin_llm`,
   `_encolar_orden_determinista`, `publicar_orden`. No se pierde evento/orden.
5. `RepositorioOrdenesFalso`, `orden_para_reanudar`, `cargar_pendientes`,
   `SQL_PENDIENTES`, `reanudar_pendientes`; reinicio `PendienteAprobacion`;
   `Aprobada`; `republicar_aprobada`; mismo id; no re-transicionar; no
   re-guardar; `ordenes_abiertas`, `_ya_abierta`, `_cache`. `ColaPendientes`
   reinicio; `ON CONFLICT`; `id`, `payload`, `creado_ts`; `ColaFotosPersistida`.
6. `ColaPendientes` `_conexion`, `_insertar_db`, `_flush`, `_fallback`,
   `_procesados_memoria`, `sqlite3.OperationalError("database is locked")`;
   `_encolar_pendiente`; no salir sin output; no silently discard; recovered;
   `_cantidad`; `pendientes_sincronizar`. **SQLite locked**: outputs `_procesar`
   y `_procesar_seguridad`; `_publicar_eventos_parte`; `_marcar_fotos`;
   `_publicar_orden`; `mensaje_seguridad`; `Borrador`. 
7. Alerta S1 `eventos_seguridad`, `mensaje_seguridad`, `_procesar_seguridad`,
   `AlertaSeguridad`, `_publicar_orden_seguridad`, `_publicar_orden_revision_foto`,
   `_publicar_orden`, `_encolar_orden`, `_encolar_orden_sin_llm`, orden;
   parte `_procesar_parte`, `_procesar`, `mensaje`, `Borrador`, `SinNovedad`,
   `Escalado`, `_publicar_eventos_parte`, `_limitar_items`, `_fotos_pendientes`;
   `Deteccion`, `fotos`, `foto_pendiente`, `_analizar_fotos`. Con **todos los
   límites/cuotas agotados** `CuotasOpcionales`, `permitir_llm=false`,
   `_encolar_orden_sin_llm`, `_encolar_orden_determinista`, `_procesar_seguridad`,
   `_procesar_parte`, `_publicar_orden`, `_procesar_respuesta`, `ManejadorCierres`,
   `aplicar_cierre`, `cli`, `certificar`, `cerrar`, `aprobar`, `rechazar`.
   S1, parte, orden, aprobación, rechazo, cierre, certificación no se
   descartan ni se retrasan por cuota. La alerta y el parte salen si
   `registro`, `_pendientes`, `_cola`, `_cola_fotos`, `mqtt`, `visión`, `LLM`
   fallan, según lo que se pueda procesar. 

### SLI

#### SLI-1: `% de notas con parte o alerta válidos dentro de su plazo`

**Definición.** De las notas válidas recibidas dentro de una ventana, porcentaje
que recibe, dentro del plazo configurado, **uno** de:
- `MensajeTablet` `Borrador`, `Pregunta`, `Borrador` resuelto, `SinNovedad`,
  `Escalado`, `Confirmado`, `Corregida`, `CORTADO`, etc. `partes` válidos
  según `MensajeTablet.model_validate`, `borrador`, `_procesar`, `_procesar_parte`,
  `_procesar_seguridad`, `_publicar_borrador`, `_publicar_pregunta`; 
- `AlertaSeguridad` + `mensaje_seguridad` + `_procesar_seguridad`, con orden o
  alerta de seguridad, no esperar LLM/foto/`registro`;
- **No** `mensaje_corte`, `CIERRE_SIN_TRANSCRIPCION`, `FOTOS_PENDIENTES`,
  `foto_pendiente`, `sin_entender`, `SIN-EQUIPO`, `LIMITE_TIEMPO`, `LOOP`,
  `CUOTA_*`, mensajes no válidos. Las condiciones con degradación sólo omiten
  opcional, no cuentan como pérdida de alerta/parte. `FOTOS_PENDIENTES` puede
  acompañar, no sustituye parte. 
- **Plazo.** El plazo es el aplicable a la nota; no se inventa número. Referencias
  `TRANSCRIPCION_LIMITE_S`, `AUDIO_TIMEOUT_S`, `PHOTO_TIMEOUT_S`, `FLUJO_LIMITE_S`,
  `PREGUNTA_TIMEOUT_S`, `HEARTBEAT_S`, `LIMITE`, `LLM_PLAZO_TOTAL_S`, 
  `LLM_NIVEL1_TIMEOUT_S`, `LLM_NIVEL2_TIMEOUT_S`, `LLM_TIMEOUT_S`, `METRICAS`. 
  Para medir externamente fijar el plazo SLO por nota (p. ej. p95) antes de
  reportar; **ningún valor numérico se afirma medido.**
**Fuentes.** `METRICAS.notas_procesadas`, `eventos_por_tipo`, `ordenes_por_estado`,
`latencia_por_paso`, `errores`, `cuotas_excedidas`, `mensajes_descartados`,
`fallos_enlace`, `pendientes_sincronizar`, `llm_*`; `registrar_directo`,
`medir_y_registrar`, `registro.listar`, `traza CORRELATION_ID`, `traza evento`;
`EstadoSistema`, `Latido`, `Topicos.ESTADO`, `Topicos.TABLET`, `Topicos.EVENTOS`,
`Topicos.ORDENES`, `MensajeTablet`, `EstadoOrden`, `TipoEvento`. 
**Procedimiento.** 
1. Recoger `resumen_metricas`, `metricas`, `traza`, `RegistroDecisiones`.
2. Enumerar `nota_id`, `correlation_id`, `nota.recorrida_id`, `NotaRecorrida`,
   `NotaRecorrida.id`, `evento_ids`, `orden_id`. 
3. Marcar inicio `NotaRecorrida.ts` y fin `MensajeTablet.ts` / `EstadoSistema.ts`
   / `DecisionRegistrada.creado_ts`. No hay timestamp de receipt MQTT persistido
   salvo log `ts`. 
4. Validar `MensajeTablet.model_validate`, `EstadoOrden`, `TipoEvento`, `Pantalla`,
   `FilaParte`, `_procesar`, `_publicar`. 
5. `numerador = notas_validas con output válido dentro_de_plazo`.
   `denominador = notas_validas en ventana`. `SLI1 = numerador / denominador * 100`.
   Si `denominador=0`, `None`, no `0%`. Si `numerador` no puede medirse, `None`. 
6. Comparar `latencia_por_paso`, `p50`, `p95`, `creado_ts`, `ts`. 
**No implementado:** persistencia histórica automática, dashboards, `SLO` numérico
sin baseline, `libre` sin medir, `tormenta-perfecta` sin re-correr (no se corrió),
metering externo, consumer ack de tablet, verificar render en tablet, 
ack por `MensajeTablet`. `mqtt.publicar` sólo `MQTT_ERR_SUCCESS`, no tablet ack.
Cuotas sin calibrar con datos reales de `libre`; `tormenta-perfecta` peak=4 no
es calibración SLI.

#### SLI-2: `continuidad del latido`

**Definición.** Sobre una ventana, porcentaje de intervalos esperados entre
`Latido._publicar` / `EstadoSistema` sin huecos superiores a `k * HEARTBEAT_S`
(o `k * intervalo_s`), con `k` fijado antes de medir; `sistema`, `enlace_ok`,
`pendientes_sincronizar`, `ts`. `Latido._publicar`, `_resumen_metricas`,
`_detener`, `detener`, `run`, `_valor`. 
**Fuentes.** `Latido`, `EstadoSistema`, `Topicos.ESTADO`, `METRICAS`,
`RegistroDecisiones`, `metricas`, `resumen_metricas`, `enlace_ok`, `fallos`,
`errores`. `METRICAS.registrar_error`. `pendientes_sincronizar` durante corte
sube y vuelve a `0`, pero no es sustituto de continuidad. 
**Procedimiento.** 
1. Guardar serie `ts` de `EstadoSistema` (log `ts`, `Latido` `datetime.now`,
   `EstadoSistema.ts`, `METRICAS`, `RegistroDecisiones` si se agrega export; hoy
   no se persisten latidos automáticamente en `RegistroDecisiones`). 
2. `intervalos_esperados = floor(ventana / intervalo)`.
   `intervalos_sin_hueco = intervalos_esperados - huecos`. 
   `SLI2 = intervalos_sin_hueco / intervalos_esperados * 100`. 
3. Considerar `enlace_ok` real pero no confundir `enlace_ok=false` con
   `Latido` no emitido; SLI-2 mide heartbeat, no enlace externo. `Sonda`,
   `SondaEnlace._arriba`, `_al_cambio`, `_marcar`, `record_success`, `record_failure`.
4. Correlacionar `fallos_enlace`, `breaker`, `pendientes`, `errores`, `traza`. 
**No implementado:** registro persistente de latidos, alertas, paging, monitoreo
   externo, `SLO` numérico sin datos reales. `METRICAS` en memoria no sobrevive
   reinicio; `_ultimo_resumen` es memoria. No se afirma `99.9`, `99.99`, uptime
   ni valores no medidos. 
## No implementado / limitaciones conocidas

### Broker del curso abierto

El broker del curso no está cerrado por esta fase. En
`C:\Users\bever\Desktop\novit-curso\academia2026-tp\planta\broker\mosquitto.conf`:

- `listener 1883`
- `listener 9001` WebSockets
- `allow_anonymous true`
- no hay `password_file`, `acl_file`, `require_certificate`, TLS, ni
  `message_size_limit`
- `persistence false`

El compose propio no define broker. `MQTT_HOST`, `MQTT_PORT`,
`MQTT_MAX_PAYLOAD_BYTES` no agregan autenticación/autorización TLS. El tope
`MQTT_MAX_PAYLOAD_BYTES` descarta antes de parsear **después** de paho recibe
el paquete completo; no impide que el cliente/broker reciban o envíen bytes.
Para proteger el broker hay que configurar listeners, `password_file`, `acl_file`,
TLS, `message_size_limit` y red aparte fuera de esta fase.

### CLI sin autenticación por defecto / alcance de la auth opcional

Por defecto `CLI_AUTH_TOKEN=""`, `auth_requerida=false`: el comportamiento
actual no cambia; `--por` no es identidad autenticada, es texto auto-declarado.
No hay roles, usuarios, token por operador, permisos por comando, expiración,
rotación, TLS, hashing, lectura segura de secretos ni bitácora adicional.

Con `CLI_AUTH_TOKEN`, sólo `aprobar`, `rechazar`, `cerrar`, `certificar` exigen
un **token compartido** y `--token`; el operador registrado es el `--por`
autenticado con ese token compartido, no una identidad individual. No se
protege `observar`, `habilita`, `cierre`, `sugerencias`, ni `certificar`
campos `--habilita`/`--monto`/`--inicio`, ni otros comandos; `habilita`,
`cierre`, `sugerencias` no piden `--por`. `cli` `log.info` registra `por`
(no `token`). `registro` no recibe `token`. **No se rompe el README:** el
flujo actual `docker compose exec agente python -m sistema.cli aprobar
ORDEN_ID --por NOMBRE` sigue funcionando cuando `CLI_AUTH_TOKEN` no está
definido; con token definido hay que agregar `--token`. Cuando `CLI_AUTH_TOKEN`
está definido pero vacío se trata como no definido.

Con token definido el comando equivalente es:

```text
docker compose exec agente python -m sistema.cli aprobar ORDEN_ID --por NOMBRE --token TOKEN
```

### `libre` sin medir

No hay `correccion/corridas/**/libre.json`, `registro`, timestamps ni pico
real `libre`. Sólo el banco `libre=45` y `escenario=libre` con
`fallas_aleatorias`, sin eventos propios; no se corre `libre`. Los números por
defecto no se presentan como medición `libre`. La elección del usuario usó
`tormenta-perfecta` peak=4 y marca `libre` como no medido.

### Cuotas sin calibrar con datos reales de `libre`

Los umbrales `CUOTA_*`, `LLM_MAX_*`, `BACKOFF_*`, `BREAKER_*` son valores
configurables elegidos conservadores; no están calibrados contra una corrida
real `libre`. `tormenta-perfecta` pico medido=4 notas/h por corrida; `libre`
sin pico. No se corren escenarios `tormenta-perfecta`, `libre`, ni Docker. No
se afirma que `libre` esté dentro de cuota sin medición.

### Build y red

- No se probó Docker, red real, broker real, modelo real, Ollama, NVIDIA,
  escenarios `tormenta-perfecta`, `libre`, audio real completo, ni publicación
  MQTT contra el broker del curso.
- No se reconstruyó Docker. `Pillow` requirement; comando `docker compose
  build agente`.
- No se agrega `ffmpeg`. No se probó Postgres real sin Docker; retry testeado
  con `_ejecutar` inyectado. `tests/test_confiabilidad.py` no abre Postgres.

## Relación con `docs/LIMITES.md`

`docs/LIMITES.md` describe controles anteriores. Este documento agrega y
corrige la cobertura de Fase 2; cuando habla de “cortar no se procesa”, aplica
al corte original indicado allí, no a los recortes de esta fase que **sí**
siguen procesando con lo disponible y sin bloquear seguridad/parte/cierre.
Ejemplos de CLI sin token funcionan cuando `CLI_AUTH_TOKEN` no está definido;
cuando está definido agregar `--token`.
