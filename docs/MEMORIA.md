# Política de memoria

Qué recuerda el agente, dónde, por cuánto tiempo y qué no guarda.

## Qué se guarda por nota

Tabla `estado_nota` (Postgres, una fila por nota, clave `nota_id`):

| Campo | Contenido |
|---|---|
| `mensaje` | último mensaje publicado a la tablet |
| `nota` | la `NotaRecorrida` original (ids, ts, audio_url) |
| `borrador` | filas del parte que ve el operador |
| `items` | ítems extraídos (tag, variable, valor, unidad, observación, `foto`) |
| `texto` | transcripción de la nota |
| `intento` | cantidad de correcciones aplicadas |
| `estado` | etapa del flujo de la nota |
| `pregunta` | pregunta de desambiguación pendiente, si la hay |
| `actualizado_ts` | última actualización |

Tabla `respuestas` (una fila por respuesta del operador): `id`, `mensaje_id`, `nota_id`, `ts`, `payload`.

La conversación de una nota se recuerda como ese estado, no como una historia libre: cada corrección se aplica sobre `items` e `intento`, y la pregunta pendiente se conserva hasta que llega la respuesta o vence `PREGUNTA_TIMEOUT_S`. No hay resumen generado por LLM ni memoria vectorial por conversación.

## Órdenes, cierres y decisiones

| Tabla | Contenido |
|---|---|
| `ordenes` | orden con `id`, `correlation_id`, `estado`, `payload` y `actualizado_ts`; `cargar_pendientes()` devuelve `pendiente` y `borrador` |
| `cierres` | cierre por voz persistido y comparado con la orden |
| `decisiones` | traza de pasos con `correlation_id = evento.id`, columnas y retención detalladas en [`DECISIONES.md`](DECISIONES.md) |

### Checkpoint de órdenes pendientes

Al arrancar, `CoordinadorPartes.reanudar_pendientes()` consulta `cargar_pendientes()`. Las órdenes `Pendiente` se vuelven a publicar con `publicar_orden`; las `Borrador` solo se loguean, porque todavía no fueron evaluadas por `reglas.evaluar`. El deduplicador usa `ordenes_abiertas(equipo)` y el id determinista de la orden, así que recuperar pendientes no crea duplicados.

Cuando se alcanza el deadline después de construir la orden, `WorkerOrdenes` ya guarda esa orden como **Pendiente** con `LIMITE_TIEMPO` en el motivo y avisa a la tablet, pero **no la publica** en `Topicos.ORDENES`. Queda disponible para el planificador/reanudación. Si el deadline se alcanza antes de construir, no hay orden que guardar.

## Dónde

Postgres 16 con pgvector, en el servicio `postgres` del compose, con el volumen `pgdata`. Los ids de mensajes, eventos y órdenes son UUIDv5 deterministas, así que repetir una publicación no crea duplicados.

## Si Postgres no responde

El agente sigue trabajando con el estado en memoria. Las escrituras que no se pudieron completar quedan pendientes y se reintentan (ver `_sincronizar_pendientes` en `repositorio.py`; el intervalo es `POSTGRES_REINTENTO_S`). El latido de `sistema/estado` informa la cantidad en `pendientes_sincronizar` y el estado del enlace.

## Cola de salida persistida (`cola_salida`)

`ColaPendientes` (`agente/sistema/heartbeat.py`) es una **cola de salida persistida con drenaje en orden**, respaldada por SQLite en `agente/datos/cola_salida.sqlite3`, tabla `cola_salida` (`id` determinista, `tipo`, `payload`, `creado_ts`, `estado` `pendiente`/`procesado`). Mientras `enlace_ok` es `false`, lo que sale al exterior se encola; `pendientes_sincronizar` es la cantidad de filas `pendiente`, que sube durante el corte y vuelve a 0 después. Al volver el enlace se drena **en orden** (`creado_ts`, inserción) y **con idempotencia**: cada fila se procesa una sola vez, un `id` no duplica eventos ni órdenes, y si el drenaje de una fila falla queda `pendiente` sin saltar el orden. **Sobrevive a un reinicio**: una instancia nueva recupera lo pendiente y lo drena al confirmar el enlace.

Cuando el enlace externo está caído y el LLM está habilitado con host externo, el análisis no se llama: `llm.py` agrega `analisis:<correlation_id>` a `ColaPendientes`. Con visión, `foto:<nota_id>` se agrega a `ColaPendientes` y `ColaFotosPersistida` si no hay enlace/modelo/análisis. `ColaFotosPersistida` guarda `nota_id`, `foto_url` y `NotaRecorrida` en `agente/datos/fotos_pendientes.sqlite3`, no se vacía al volver el enlace y no reemplaza `ColaPendientes`. Las órdenes `FOTOS_PENDIENTES` sí quedan guardadas en `ordenes`.

**Rutas persistentes.** Las bases SQLite se ubican por variable de entorno, sin cambiar los defaults: `COLA_SALIDA_DB` (default `agente/datos/cola_salida.sqlite3`) y `FOTOS_COLA_DB` (default `agente/datos/fotos_pendientes.sqlite3`); se crea el directorio al abrir la base. En `docker-compose.yml` el servicio `agente` monta un volumen nombrado `agente_estado` en `/var/lib/agente-estado` con `COLA_SALIDA_DB=/var/lib/agente-estado/cola_salida.sqlite3` y `FOTOS_COLA_DB=/var/lib/agente-estado/fotos_pendientes.sqlite3`, de modo que las filas pendientes sobreviven `docker compose restart agente` y `docker compose up -d --force-recreate agente`. No se monta nada sobre `agente/datos` (ahí viven `materiales.yaml` y `precios_contrato.yaml`).

**Drenado real.** `main.py` conecta `drenar=` a `DespachadorDrenaje` (`agente/sistema/drenaje.py`). Los `evento` y `orden` ya se publicaron al broker local: al drenar **no se reemiten, no se vuelven a publicar, no se modifica una orden ya publicada**; solo se confirman para avanzar en orden. Lo que depende del enlace se re-ejecuta una vez, con idempotencia y orden:

- `analisis`: se re-ejecuta `AnalizadorLLM.analizar` con el contexto guardado en el `payload` (`correlation_id`, `equipo`, `candidatas`, `evidencia`, `antecedentes`, `evento`, `causas`, `historial`). El resultado (`AnalisisPropuesto`) se guarda como **sugerencia consultable** en la tabla `sugerencias`; **nunca modifica una orden ya publicada**. Si `LLM_HABILITADO=false`, se marca procesado con resultado `llm_deshabilitado` sin llamar a nada. Consulta: `python -m sistema.cli sugerencias`.
- `foto`/`fotos`: se re-analiza la foto con `AnalizadorVisionOllama`; si tiene éxito se retira de `ColaFotosPersistida`. El daño estructural sigue forzando una orden `Pendiente` por revisión humana y **nunca** crea `AlertaSeguridad`. `ColaFotosPersistida` se conecta al mismo evento de enlace: al volver el enlace se reintentan sus pendientes por el mismo despachador.
- `evento`/`orden`: solo confirmar (no reemitir, no publicar).

El despacho corre en un hilo aparte (`drenaje-cola`), no en el hilo de `SondaEnlace`, con `deadline` (`control_flujo.ControlProceso`, `FLUJO_LIMITE_S`) y se detiene al cerrar. Si un ítem falla, queda `pendiente` y el drenado se detiene respetando el orden; no se pierde nada. Cada reintento se registra en `decisiones` (paso `drenaje_reintento` / `drenaje_reintento_foto`, `resultado`, `duracion_ms`).

## Qué no se guarda

- El audio: se descarga a un archivo temporal y se borra al terminar la transcripción.
- Las fotos de las notas: se descargan a archivos temporales y se borran tras procesar; no se guarda el binario. La URL y `foto_pendiente`/resultado de visión se incluyen en `observacion`, y `ItemParte.foto` conserva la URL. La pendencia de orden `FOTOS_PENDIENTES` puede persistir en `ordenes`.
- La verdad ni la corrección de la planta: el agente no las lee en ejecución (D14).
- Textos libres de búsqueda de manuales ni nombres/motivos de decisiones humanas: se guardan longitudes y hashes acotados. Las justificaciones del LLM se recortan a 500 caracteres. No se registran argumentos completos de visión ni binarios.

## Cuánto tiempo

No hay expiración automática: el estado de la nota, las órdenes, los cierres y las decisiones persisten mientras exista el volumen `pgdata`. Borrar el volumen reinicia la memoria. `RegistroDecisionesMemoria` es una variante en memoria que vive solo durante el proceso.

## Privacidad

Las transcripciones contienen lo que dijo el operario. El camino crítico y el almacenamiento esencial son locales. Nivel 1 puede usar Ollama local. El Nivel 2 puede usar NVIDIA si `LLM_NUBE_*` está configurado; en ese caso se envían los datos mínimos permitidos (`candidatas`, `firmas`, `antecedentes` resumidos, nunca audio) según `README.md`, con enlace y presupuesto. Sin Nivel 2, el análisis local o sin enlace no envía audio ni fotos a servicios externos. Cuando se usa un host externo, respeta el proxy de planta y `NO_PROXY` para el host local.
