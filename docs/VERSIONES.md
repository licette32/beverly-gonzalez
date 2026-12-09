# Versiones

## Prompts

Fuente única: `agente/prompts/`. Un archivo por prompt. `agente/prompts/manifest.json`
registra `file`, `version` (semver `MAJOR.MINOR.PATCH`) y `sha256` del contenido
UTF-8 completo, sin alterar el texto del prompt. `agente/sistema/prompts.py`
carga el contenido y verifica `version` + `sha256`. `PROMPT_VERSION` en
`agente/sistema/llm.py` sale de `analisis_llm`; `PROMPT_VISION_VERSION` y
`PROMPT_VISION` en `agente/sistema/vision.py` salen de `vision`.

Para cambiar un prompt: editar sólo ese archivo, subir `version`, actualizar
`sha256`, y agregar una entrada en este changelog. No cambiar contenido sin
subir versión. Pruebas: `tests/test_versionado_contratos.py`
(`test_prompt_content_hash_matches_versioned_manifest`,
`test_prompt_content_change_requires_version_bump`,
`test_prompt_content_changes_require_version_bump_against_repo_base`).

Cada registro `PASO_ANALISIS_LLM` lleva `prompt_version`; las llamadas con
prompt registran `prompt_sha256` SHA256 real del prompt renderizado canónico
(`role`, `content`, serialización UTF-8 JSON; `images` no entra en ese hash de
texto) y `prompt_content_sha256` SHA256 del archivo de prompt versionado. Las
decisiones sin llamada registran `prompt_sha256=null`, `modelo_recibio_texto=false`,
`prompt_version`, `prompt_content_sha256`. Los registros `vision_llm` llevan
`prompt_version`, `prompt_sha256`, `prompt_content_sha256`; `prompt_sha256` es
SHA256 del `content` renderizado enviado en `/api/chat`, no del binario de la
imagen. Rechazos `vision_respuesta_rechazada`, `schema_invalido` y `falla_vision`
de visión llevan `prompt_version`, `prompt_sha256`, `prompt_content_sha256`.
No se registra texto crudo de notas, secretos ni claves por este versionado.

### analisis_llm

- **1.0.0** — `agente/prompts/analisis_llm.txt`;
  sha256 `ce5d403e0349d370717b6365a352511558fd79fa571fde993be0ae9e54911c12`.
  Versión inicial; contenido movido sin cambios.

### vision

- **1.0.0** — `agente/prompts/vision.txt`;
  sha256 `e3790d35aa099a3381ddf25782942b44014f67f85f77a9a9da00b56f0612a10a`.
  Versión inicial; contenido movido sin cambios.

### modelos_probar_system

- **1.0.0** — `agente/prompts/modelos_probar_system.txt`;
  sha256 `98ff42408066417792516372c7f3c59cc55e16af26446e29e8cf7e3a82431f72`.
  Versión inicial para `modelos probar`.

### modelos_probar_user

- **1.0.0** — `agente/prompts/modelos_probar_user.txt`;
  sha256 `aaff5dd207edef0cf0b184ec42fb09988a9c36bfa24e96d28140f7331128a0f1`.
  Versión inicial para `modelos probar`.

## Modelos

`agente/sistema/modelos.py` es la fuente versionada. `MODELOS_VERSION` versiona
`MODELOS`; `MODELOS["local"]` / `MODELOS["nube"]` fijan nombre/tag/nivel,
`options` y `razones` por cada opción. Los cambios de modelo u opciones se
registran aquí y se sube `MODELOS_VERSION`; la configuración de entorno no
inventa opciones no medidas.

`PERFILES_MODELOS` agrega perfiles contractuales **no medidos** para
`ministral-3:3b`, `qwen3.5:2b`, `qwen3.5:4b`, `qwen3.5:9b`, `gemma4:e2b`,
`gemma3:1b`, `qwen2.5:1.5b`. Campos: `timeout_s`, `nivel1_timeout_s`,
`num_ctx`, `soporta_json_schema` (`None` = no medido; no se afirma soporte),
`json_schema_medido=false`, `medido=false`. Valores de timeout/contexto son
puntos de partida versionados, no resultados medidos. `modelo` / `tag` indican
identidad; el artefacto debe existir en Ollama; no se descarga.

### Comando

```bash
python -m sistema.cli modelos probar
```

Dentro de Docker sería `docker compose exec agente python -m sistema.cli modelos probar`,
pero esta tarea no ejecuta Docker. El comando usa `LLM_MODELO`, `LLM_BASE_URL`,
el perfil de `PERFILES_MODELOS`, `/api/tags`, `/api/chat`, `format=JSON Schema`,
`options.num_ctx`, `options.num_predict`, `options.temperature`, `options.seed`.
Verifica: modelo existente; respuesta `message.content` JSON válido; campo
`respuesta` string en español; límite de salida (`MAX_RESPUESTA_BYTES`,
`MAX_RESPUESTA_CARACTERES`); latencia `latencia_ms`; timeout; caída; modelo
inexistente. Un modelo no apto imprime `AVISO`, `deshabilitado=true`,
`nivel=0`, `sistema_sigue=nivel_0`, `motivo(s)`; `AnalizadorLLM.probar_contrato`
apaga `_habilitado`; el sistema sigue en nivel 0; no se silencia el aviso; no
se cae a otro modelo; no se ejecuta contra Ollama real en tests; no se descarga
nada. `modelos probar` no persiste `medido=true`; hay que registrar resultados
medidos por separado antes de afirmarlos. Pruebas `tests/test_modelos_probar.py`
con servidor HTTP falso: válido, lento, JSON inválido, otro idioma, salida
enorme, caída, modelo inexistente, CLI, nivel 0. `modelos probar` separado no
mide el proceso `agente` vivo; `modelos` no expone HTTP.

## Embeddings

`agente/sistema/embeddings.py`: `EmbeddingsHash` (proveedor `hash`, actual,
IDF + hashing + normalización L2; sólo medido hoy); `EmbeddingsOllama`
(proveedor `ollama`, `POST /api/embed`, `model`, `input`, respuesta
`embeddings[0]`, ninguna descarga `ollama pull`, no `/api/embeddings`).
`obtener_modelo(textos, dim=None)`. 

Configuración: `EMBEDDINGS_PROVIDER=hash|ollama` (alias `EMBEDDING_PROVIDER`;
default `hash`); `EMBEDDINGS_MODEL` (alias `EMBEDDING_MODEL`; default `bge-m3`
para Ollama, pero no se descarga; debe estar instalado); `EMBEDDINGS_BASE_URL`
(alias `EMBEDDING_BASE_URL`; default `LLM_BASE_URL`); `EMBEDDINGS_TIMEOUT_S`;
`EMBEDDING_DIM`. `dim` efectiva sale de `EMBEDDING_DIM` si no se pasa `dim`.
`vector(N)` en `agente/sistema/indice_pg.py` `SQL_TABLA` sale de
`EMBEDDING_DIM`. La respuesta `/api/embed` debe tener exactamente N dimensiones;
un mismatch falla. Cambiar `EMBEDDING_DIM`, proveedor, modelo o dimensión real
de embedding no migra `vector(N)`, no convierte vectores antiguos y no re-embed
solo. 

Reindexación explícita:

```bash
python -m sistema.cli reindexar
```

`sistema.indexar.reindexar`, CLI `reindexar`: carga fragmentos, construye el
modelo configurado, `crear_tabla`, re-embed + upsert `indexar`. Requiere
`POSTGRES_DSN`. `CREATE TABLE IF NOT EXISTS` no altera una tabla existente.
Si `EMBEDDING_DIM` cambia de N a M, primero una migración autorizada de esquema
explícita por operador, p. ej. `ALTER TABLE fragmentos ALTER COLUMN embedding
TYPE vector(M);`, luego `python -m sistema.cli reindexar`; el comando no ejecuta
`ALTER`, no borra tabla, no hace `DROP`, no migra automáticamente, no crea otro
vector(N). Reindexar sin migrar `vector(N)` falla; reindexar no cambia
`vector(N)`. Cambiar de `hash` a `ollama` o cambiar modelo con la misma
dimensión requiere reindexación; cambiar dimensión requiere migración +
reindexación. No se ejecuta reindexación contra Docker/Postgres real en esta
tarea. Tests `tests/test_embeddings_enchufables.py` con servidor falso, dims,
mismatch, proveedor, reindexación, `ALTER` no emitido.

**Pendiente medición real:** hit@5 / recall@5 con un modelo real
(p. ej. `bge-m3`) queda pendiente; no se afirma mejora ni resultado nuevo. Hoy
sólo está medido el proveedor `hash` (artifacts `evaluacion`, incluyendo
`evaluacion/resultados/retrieval.json`, sin prometer métricas vector-only
adicionales). No se descarga `bge-m3`; no se corre contra Ollama real. 
