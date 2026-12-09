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

## Lo que NO está implementado

### Broker abierto del curso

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

### CLI sin auth por defecto / alcance de la auth opcional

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

### Medición `libre`

No hay `correccion/corridas/**/libre.json`, `registro`, timestamps ni pico
real `libre`. Sólo el banco `libre=45` y `escenario=libre` con
`fallas_aleatorias`, sin eventos propios; no se corre `libre`. Los números por
defecto no se presentan como medición `libre`. La elección del usuario usó
`tormenta-perfecta` peak=4 y marca `libre` como no medido.

### Build y red

- `Pillow>=11.0,<13` agregado a `agente/requirements.txt`; **no se reconstruyó**
  Docker. Comando para verificar: `docker compose build agente`; revisar
  resolución/instalación de Pillow y build exitoso.
- No se probó Docker, red real, broker real, modelo real, Ollama, NVIDIA,
  escenarios `tormenta-perfecta`, `libre`, audio real completo, ni publicación
  MQTT contra el broker del curso.
- No se agregó `ffmpeg`; no se convirtió arbitrariamente todo audio; soporte
  de formatos no-WAV sólo se preserva cuando el transporte lo permite, pero
  reconstrucción de truncado/trim garantizada sólo para WAV RIFF válido.
- No se probó `Pillow` contra imágenes `webp`/`gif`/`bmp` completas en la suite
  local; JPEG/PNG y corrupción/bomba sí. Si Pillow rechaza un formato, la foto
  queda pendiente sin bloquear.
- No se agregan presupuestos de costo extra; los presupuestos LLM existentes se
  conservan. `CUOTA_TOTAL`, `CUOTA_PROFUNDIDAD`, `CUOTA_FANOUT` están
  expuestos; el `fanout` registra exceso y no bloquea el camino determinista.
  `GRAFO_RECURSION_LIMIT` está acotado por `CUOTA_TOTAL`. No se afirma un
  fan-out interno adicional que `flujo` no crea.

## Relación con `docs/LIMITES.md`

`docs/LIMITES.md` describe controles anteriores. Este documento agrega y
corrige la cobertura de Fase 2; cuando habla de “cortar no se procesa”, aplica
al corte original indicado allí, no a los recortes de esta fase que **sí**
siguen procesando con lo disponible y sin bloquear seguridad/parte/cierre.
Ejemplos de CLI sin token funcionan cuando `CLI_AUTH_TOKEN` no está definido;
cuando está definido agregar `--token`.
