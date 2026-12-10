# Límites de control

En la Entrega 2 el camino crítico sigue siendo determinista: el LLM es opcional
y no decide estado, tareas, repuestos ni citas. Lo que se limita es el tiempo,
las rondas y el tamaño de los datos trazables. Al llegar a un límite el agente
avisa a la tablet y se detiene.

| Etapa | Límite | Variable | Qué pasa al llegar |
|---|---|---|---|
| Descarga del audio | 60 s por intento, 3 intentos | `AUDIO_TIMEOUT_S`, `AUDIO_INTENTOS` | Aviso a la tablet; la nota no se procesa |
| Transcripción | 90 s por nota | `TRANSCRIPCION_LIMITE_S` | Aviso a la tablet; la nota no se procesa |
| Pregunta de desambiguación | 60 s sin respuesta | `PREGUNTA_TIMEOUT_S` | Se publica el borrador con lo disponible y el evento B1 con lo que hay; lo no confirmado queda marcado en la observación |
| Correcciones por nota | 5 rondas | `MAX_CORRECCIONES` | Aviso a la tablet; el parte queda como está y todavía se puede confirmar |
| Base de datos | Reintento cada `POSTGRES_REINTENTO_S` | `POSTGRES_REINTENTO_S` | No bloquea el camino crítico; las escrituras quedan pendientes en memoria y el latido las informa |
| Herramientas HTTP de solo lectura | 5 s por intento, 2 intentos, 0,5 s entre intentos | `HISTORIAN_TIMEOUT_S`, `CATALOGO_TIMEOUT_S`, `HISTORIAL_TIMEOUT_S`, `REINTENTOS_TOOL_LECTURA`, `ESPERA_REINTENTO_TOOL_S` | Timeout/conexión/5xx se reintentan; 4xx y errores de parseo no; cada intento se registra en `decisiones` |
| Flujo de una orden | 600 s por orden | `FLUJO_LIMITE_S` | Antes de construir: `orden=None` y `LIMITE_TIEMPO`; después: orden pendiente guardada con `LIMITE_TIEMPO`, sin publicar en `Topicos.ORDENES` |
| Repetición de pasos | 3 repeticiones de `(paso, herramienta, argumentos)` por `correlation_id` | `UMBRAL_LOOP_PASOS` | Se registra `paso="loop"`; la orden queda pendiente con `LOOP_DETECTADO` |

El control de reintentos, deadline y loops ya está implementado:
`FLUJO_LIMITE_S=600`, `REINTENTOS_TOOL_LECTURA=2`,
`ESPERA_REINTENTO_TOOL_S=0.5` y `UMBRAL_LOOP_PASOS=3`. Los reintentos cubren
timeout, conexión y HTTP 5xx; no 4xx ni errores de parseo. La detección de
deadline y loops es cooperativa: se verifica entre etapas, sin hilos que
interrumpan llamadas en vuelo.

## Reglas

- Al cortar nunca se publica `SinNovedad` ni otro evento de planta: solo un
  aviso a la tablet (`espera_respuesta=False`).
- La detección de seguridad corre sobre el texto transcripto. Si la transcripción
  no termina no hay texto que analizar; en ese caso el aviso pide revisar la
  nota a mano. Es una limitación conocida.
- Los avisos de corte tienen un id determinista por motivo y nota, así que
  repetirlos no genera duplicados.
- La orden pendiente por deadline se guarda en `ordenes` para que el planificador
  la retome; no se publica en `Topicos.ORDENES` ni se reprocesa.
- El deadline del flujo y la detección de loops son cooperativos: se verifican
  entre etapas, sin hilos que interrumpan llamadas en vuelo.
- Un loop se decide solo por repetición de `(paso, herramienta, argumentos)`
  dentro del mismo `correlation_id`. No se infiere de transiciones:
  `aprobada → pendiente` no existe en la tabla de transiciones, aunque el
  el paso revisor puede dejar una orden pendiente antes de publicarla, y
  `registrar_cierre` es idempotente.
- `argumentos` distingue las dos lecturas de materiales: una viene de
  `tareas_no_estandar` y otra de `_cargar_materiales`.
- Los errores finales de las herramientas se registran con
  `reintentable=False` para evitar multiplicadores de reintentos.
- Los valores por defecto se pueden cambiar por variable de entorno en el compose.

## Límites del análisis LLM

- En esta verificación el LLM no se ejecutó con un modelo real: el adaptador
  está listo para Ollama local o API, pero la prueba quedó en el camino
  determinista. No se probó en la PC de planta por restricciones de hardware
  (4 CPU / 8 GB y sin GPU), así que el compose opcional no arranca por defecto.
- `LLM_HABILITADO=false` por defecto. Sin Ollama en el compose principal, el
  flujo usa solo reglas. El adaptador no decide estado, tareas, repuestos,
  citas, ejecutor ni motivo: solo reordena causas ya detectadas y justifica.
- Si el host del LLM es externo y la sonda de enlace está caída, no se llama al
  modelo: se registra `analisis_llm` con `resultado="sin_enlace"` y se agrega
  `analisis:<correlation_id>` a `ColaPendientes`. Un host local no se cuenta
  como enlace caído. Al volver el enlace, esa entrada solo se cuenta como
  pendiente en el latido; no se reejecuta el análisis.
- Las justificaciones del LLM se guardan completas en la respuesta, pero se
  recortan a 500 caracteres antes de persistirlas en `decisiones` y antes de
  devolver `AnalisisPropuesto`. El recorte está en `llm.py` y tiene
  test en `tests/test_llm.py`. No cambia el estado de la orden.
- El paso revisor no observa una orden sin ninguna cita. Hoy eso no es un
  problema para las reglas: la decisión depende de falla, stock, tarea y
  ejecutor, no de que exista una cita textual.

## Límites de habilitación y visión

- Certificación/habilitación: `certificar` calcula el monto desde
  `agente/datos/precios_contrato.yaml` con la lista vigente a `fecha_inicio` y
  asigna el número con `repositorio_habilitas`. `--habilita` y `--monto` son
  opcionales; si se pasan, solo se validan contra el cálculo. La certificación
  G3 se revisa a mano.
- `fecha_inicio` de órdenes vivas: `ordenes` guarda solo el payload actual y
  `actualizado_ts`, sin fecha de primera publicación. Hoy se usa `orden.ts` y
  `habilita --inicio` permite corregirlo explícitamente.
- Numeración: secuencia `habilita_numero_seq` (default 13, continúa después de
  `HAB-2026-0012`) y asignación idempotente por `orden_id` en transacción
  propia; no comparte la transacción con el cambio de estado.
- `habilita` toma del último `cierres.parte` procesado las horas declaradas
  (`horas`) y los repuestos declarados (`repuestos`). No existe registro de
  ingreso/egreso ni autorización escrita de horas: si faltan, las horas sobre
  las incluidas se informan como aviso `horas_no_verificables`, sin monto ni
  descuento, nunca como `horas_no_autorizadas`. Con registro de ingreso que
  confirma las horas declaradas no hay aviso; si el registro es menor, se
  descuentan `horas_no_autorizadas`.
- No hay canal para movilización, recargo por fuera de horario, equipos
  declarados de más, lista declarada ni repuestos provistos por la operadora.
  Esos datos solo entran como banderas explícitas en `calcular_habilita`; no se
  deducen del texto de las diferencias ni de `REPUESTO_NO_RESERVADO`.
- Visión: las fotos se descargan a archivos temporales con
  `PHOTO_TIMEOUT_S`/`PHOTO_INTENTOS`, timeout y reintentos; cada URL se asocia a
  la fila del parte y se conserva en `observacion`, y se borra el binario
  temporal. Si una descarga o el análisis falla, la foto queda `foto_pendiente`
  y la orden queda `FOTOS_PENDIENTES`; la alerta de seguridad no depende de
  ella. El análisis de imagen es opcional (`VISION_HABILITADO=false` por
  defecto) vía `AnalizadorVisionOllama`, con `VISION_BASE_URL`,
  `VISION_API_KEY`, `VISION_MODELO`, `VISION_TIMEOUT_S`; si no hay enlace o no
  está disponible el modelo, queda pendiente. No se guarda el binario ni se
  provisiona automáticamente un modelo de visión. `ColaFotosPersistida` guarda
  fotos pendientes en `agente/datos/fotos_pendientes.sqlite3`, no se vacía al
  volver el enlace, y no reemplaza `ColaPendientes`; no se reejecuta un análisis
  pendiente automáticamente. Daño estructural grave informado por visión fuerza
  orden pendiente de revisión humana, sin crear una alerta S1.

## Límites de transiciones y CLI

- `Observada` no tiene salientes: no se implementó responder la observación ni
  volver a certificar desde ese estado.
- `certificar` calcula el monto y el número; `transicionar` sigue validando el
  formato `HAB-AAAA-NNNN` y que el monto sea positivo. La lista de precios
  vigente se elige por `fecha_inicio` (corte 2025-01-01), no por la fecha del
  cierre.
- `--por NOMBRE` es obligatorio y se escribe en el log de la CLI. No hay
  autenticación, autorización por rol ni bitácora persistente del operador.
- `observar --desde-habilita` genera el motivo desde las exclusiones calculadas
  y enumera motivo, monto y detalle más el total. Los avisos van en una sección
  aparte, rotulada "no verificable, no se descuenta", y no suman al total. Un
  `--motivo` manual no vacío tiene prioridad. Sin monto declarado persistido,
  el total indica "declarado no informado".
- La CLI no tiene timeout propio: solo consulta el deadline cooperativo antes de
  publicar. No abre un temporizador porque opera una única orden ya cargada y
  una interrupción en medio de la escritura dejaría un estado ambiguo.
- La CLI no reintenta `aprobar`, `rechazar`, `certificar` ni `observar`: son
  escrituras, y un reintento ciego podría duplicar transiciones. Un error se
  informa y se devuelve código 1.
- La idempotencia multi-proceso depende de `estado_esperado`: `publicar_orden`
  usa `guardar_si_estado` con `UPDATE ... WHERE id AND estado`. Sin ese valor no
  hay comparación condicional.

Los comandos están pensados para ejecutarse dentro del contenedor, por
ejemplo:

```text
docker compose exec agente python -m sistema.cli aprobar ORDEN_ID --por NOMBRE
```

## Límites del enganche de órdenes

- El deduplicador consulta `ordenes_abiertas(equipo)`: bloquean `Pendiente`,
  `Aprobada`, `Ejecutada` y `Observada` con el mismo conjunto de tareas;
  `Rechazada`, `Cerrada` y `Certificada` no bloquean. El mapa en memoria es una
  caché: si Postgres vuelve a consultarse y ya no hay orden abierta, se descarta.
- El almacén de anomalías recientes es en memoria, acotado y con lock. No
  sobrevive a un reinicio; el historial persistente es el de órdenes.
- Si falla `/api/estado`, `estado_bombas` queda en `None`: la reserva no está
  confirmada y una tarea que detiene la bomba queda pendiente por
  `REDUCE_INYECCION`. Si falla el historial con timeout o error de herramienta,
  se avisa a la tablet y no se publica la orden; otros fallos se siguen sin
  reordenar causas.
- Una nota con fotos queda pendiente por `FOTOS_PENDIENTES` mientras no todas
  las fotos estén descargadas y analizadas; la pendencia de fotos no desactiva
  la alerta de seguridad.
- En `fuga-sin-enlace`, la S1 de B-101 no genera orden. La nota se detecta como
  alerta de seguridad y se publica en `sistema/eventos` como `AlertaSeguridad`,
  pero no se convierte en `Escalado`. La caída de descarga informada (113,6 a
  104,7 kg/cm²) no llega a `alarma_baja=95`, así que los sensores tampoco
  escalan. La fila `condicion_insegura` no coincide con las firmas de `FALLAS`
  y no se inventa ninguna tarea; la foto de daño estructural, si el análisis de
  visión está disponible, fuerza revisión humana sin deshacer la alerta. Sin
  modelo o enlace queda pendiente. No aplica `MBP-4 §17.1` porque es una sección
  de PIA-1.

## Límite del corrector en A2/A3

El corrector oficial no puede confirmar notas cuyo único contenido es una fila de
estado o de seguridad: `planta_sim/dialogo.py` calcula `filas_mostradas` contando
solo filas con `valor != None`, y `confirmo` se setea comparando únicamente los
ítems de la verdad con `valor != None`. Las filas `estado` y `condicion_insegura`
tienen `valor=None` por contrato, así que `SIN-EQUIPO`/`PLANTA`/`B-101` con valor
nulo no cuentan como borrador y no se confirman.

Evidencia reproducible con `dialogo.responder` sobre NOTA-00008:

- `B-103/estado/valor=None` → `filas_mostradas=0`, `problemas=[sin_borrador]`.
- `B-103/estado/valor=0.0` → `filas_mostradas=1`, pero `confirmo=False` por
  `sobra` (“Lo de la tres no lo dije”).

Por eso la corrección de presentación (tag y URL de la foto en `observacion`) no
puede subir A2/A3 con este corrector. El hallazgo se reporta al curso: para
que estas notas cuenten, el corrector debería aceptar filas con `valor=None`
comparando `tag`, `variable` y `observacion`/`foto`.

## Documentos de diseño pendientes de actualización

`docs/SPEC_PARTE.md` y `docs/CONTEXT_BUILDER.md` son documentos de diseño; su
actualización a la entrega final está pendiente.

## Límite conocido: executor LLM huérfano tras timeout externo

- Si el grafo LLM agota su plazo externo mientras una llamada de modelo ya está en curso en el executor global (1 worker), el slot puede quedar ocupado hasta que la llamada bloqueada termine; nuevas llamadas registran `llm_ocupado` y se omiten.
- Impacto: degrada al nivel 0 (camino determinista/reglas), sin aprobar ni cambiar estado de orden por LLM y sin afectar seguridad; reduce capacidad de análisis LLM temporalmente.

## Variación de `ataque` y arranque en frío de Ollama

- `ataque` varió entre corridas: 68.9 en una con Ollama y 78.0 en otra con LLM apagado; las corridas no son comparables entre sí (cada una mide criterios y casos distintos). D1 en 50 %, consistente con la retención por `FOTOS_PENDIENTES` (visión apagada).
- El arranque en frío de Ollama medido (17 s) supera `LLM_NIVEL1_TIMEOUT_S` (5 s), por lo que el primer análisis puede exceder el plazo y resolverse en nivel 0 determinista.
