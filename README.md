<div align="center">

# Agente de planta

![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker_Compose-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16_%2B_pgvector-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![MQTT](https://img.shields.io/badge/MQTT-Mosquitto-660066?style=for-the-badge&logo=eclipsemosquitto&logoColor=white)
![Whisper](https://img.shields.io/badge/faster--whisper-base_int8-444444?style=for-the-badge)
![Ollama nivel 1](https://img.shields.io/badge/Ollama-nivel_1_local-FFA116?style=for-the-badge)
![NVIDIA nivel 2](https://img.shields.io/badge/NVIDIA-nivel_2_opcional-76B900?style=for-the-badge&logo=nvidia&logoColor=white)

[Informe](INFORME.md) · [Decisiones](docs/DECISIONES.md) · [Mediciones](docs/MEDICIONES.md) · [Límites](docs/LIMITES.md) · [Seguridad](docs/SEGURIDAD.md) · [Producción](docs/PRODUCCION.md) (release, SLO, rollback) · [Configuración](docs/CONFIGURACION.md)

Trabajo práctico de la Academia Novit 2026 · Desarrollo de Agentes IA y Software Agéntico

</div>

---

## Resumen

Agente para una planta de inyección de agua de un yacimiento petrolero. El operador dicta por voz lo que ve en la recorrida (presiones, temperaturas, pérdidas) y el sistema arma el parte, avisa en el momento si hay una condición insegura, prepara la orden de trabajo cuando detecta una anomalía y registra el cierre del trabajo. Funciona aunque se corte el enlace de datos, algo que en esa planta pasa durante horas.

Para ser rápido, barato y predecible resuelve casi todo con reglas en código y recurre a un modelo de lenguaje, local o en la nube, solo cuando las reglas no alcanzan.

---

## Arquitectura

```mermaid
flowchart LR
    subgraph CURSO["Entorno del curso"]
        SIM[["sim<br/>API y audios"]]
        BROKER[["broker MQTT"]]
        ENLACE[["enlace<br/>proxy"]]
    end

    subgraph PC["PC de planta"]
        AGENTE[["agente<br/>Whisper, detección, parte, órdenes,<br/>router de tres niveles"]]
        PG[("postgres 16 + pgvector")]
        OLLAMA["Ollama (nivel 1, opcional)"]
    end

    NUBE["NVIDIA (nivel 2, opcional)"]

    BROKER -- "notas, respuestas, sensores y cierres" --> AGENTE
    SIM -- "audio y fotos" --> AGENTE
    AGENTE -- "eventos, órdenes, tablet y estado" --> BROKER
    AGENTE <--> PG
    AGENTE -. "ambigüedad con texto libre" .-> OLLAMA
    AGENTE -. "solo con enlace" .-> ENLACE --> NUBE
```

---

## Flujo

```mermaid
sequenceDiagram
    participant Op as Operador
    participant Ag as Agente
    participant Br as Broker (planta)
    participant L1 as Ollama (nivel 1)
    participant L2 as NVIDIA (nivel 2)

    Op->>Br: nota de voz
    Br->>Ag: nota
    Ag->>Ag: transcribe (Whisper local)
    Ag->>Ag: detecta S1-S4 (reglas)
    alt condición insegura
        Ag->>Br: alerta de seguridad + aviso a la tablet
    end
    Ag->>Op: borrador del parte, pregunta si hay ambigüedad
    Op->>Ag: confirma o corrige
    Ag->>Br: evento (Sin novedad o Escalado)

    opt evento Escalado
        Ag->>Ag: causas, manuales e historial (nivel 0)
        alt ambigüedad con texto libre
            Ag->>L1: consulta mínima (candidatas y firmas)
            opt el nivel 1 discrepa o falla, y hay enlace
                Ag->>L2: verificación
            end
        end
        Ag->>Ag: reglas de aprobación y revisor
        Ag->>Br: orden (aprobada o pendiente de aprobación)
    end

    Note over Ag: sin enlace: lo que debe salir queda en la cola persistida y se procesa en orden al volver
    Op->>Ag: cierre por voz
    Ag->>Br: orden Ejecutada, luego Cerrada o Certificada
```

---

## Qué corre en la planta y qué en la nube

Un LLM se llama solo si tiene información nueva que las reglas no pueden leer. El nivel de cada caso lo decide código determinista (`router.py`), nunca un modelo.

| Tarea | Dónde | Nivel |
|---|---|---|
| Transcripción | PC de planta, `faster-whisper base int8` | no LLM, siempre local |
| Extracción del parte, respuestas del operador, alerta de seguridad, reglas de aprobación y cierre | PC de planta | 0, sin modelo |
| Análisis de causas | Reglas; si hay ambigüedad con texto libre, Ollama local; si el nivel 1 discrepa o falla y hay enlace, NVIDIA | 0 → 1 → 2 |
| Visión de fotos | Opcional, apagada por defecto; sin enlace o sin modelo queda en cola persistida | opcional |

**Por qué así.** La seguridad, el parte y la aprobación tienen que funcionar sin enlace y con latencia predecible, por eso son código. El nivel 1 es local porque no cuesta, no depende del enlace y es el respaldo natural cuando se corta. La nube se reserva para verificar y para lo que el nivel local no resuelve, y solo se usa con enlace y presupuesto. Sin nube, un desacuerdo queda con el resultado determinista y la orden va a revisión humana con el motivo. Plazo duro de 15 s por evento, compartido entre niveles. La respuesta tardía nunca modifica una orden ya publicada: queda como sugerencia (`python -m sistema.cli sugerencias`).

**Sin enlace.** El parte, la detección y la alerta siguen funcionando. Lo que debe salir queda en una cola persistida (`cola_salida`, volumen `agente_estado`) y se procesa en orden al volver el enlace. `pendientes_sincronizar` sube durante el corte y vuelve a 0.

**Qué datos salen a la nube.** Solo en el nivel 2: candidatas, firmas y antecedentes resumidos, nunca el audio.

**Restricciones de alcance.** Prompt fijo, datos delimitados, sin herramientas, salida cerrada con códigos de lista fija, filtro de alcance previo y topes de llamadas y costo. El agente no sirve para otra cosa que partes de la planta.

---

## Cómo levantarlo

Requisitos: Docker con Compose y Python 3.11+.

```bash
# 1. Planta del curso (broker, enlace, sim, visor)
git clone https://github.com/NovitSoftware/academia2026-tp
docker compose -p planta -f academia2026-tp/docker-compose.yml up -d broker enlace sim visor

# 2. Agente + Postgres
docker compose -p alumno-novit up -d --build

# 3. Opcional: nivel 1 local
docker compose -f docker-compose.llm.yml --profile llm up -d ollama
```

## Configuración

- Variables en `.env.example` (sin valores reales).
- Mínimo para 8 GB: `LLM_HABILITADO=false`, sin Ollama y `VISION_HABILITADO=false`; todo corre en nivel 0.
- Con Ollama (modelo por defecto `qwen2.5:1.5b`): `docker compose -f docker-compose.llm.yml --profile llm up -d ollama` y para bajarlo `docker compose -f docker-compose.llm.yml --profile llm down`; para bajar el modelo `docker compose -f docker-compose.llm.yml exec ollama ollama pull qwen2.5:1.5b`; variables `LLM_HABILITADO=true`, `LLM_MAX_WORKERS=1`, `LLM_MODELO=qwen2.5:1.5b`.
- Detalle en [docs/CONFIGURACION.md](docs/CONFIGURACION.md): checkpoint, límites de recursos, parámetros de ChatOllama y alternativas de modelo.

### Cómo probarlo

```bash
python -m pytest tests -q
docker compose -p alumno-novit logs agente --tail 30
docker compose -p planta exec broker mosquitto_sub -t "sistema/#" -v
```

---

## Evaluación y CI

```bash
python -m evaluacion
```

Genera `evaluacion/resultados/evaluacion_final.json` con aciertos (parte por campo y retrieval hit@5/recall@5), costo y latencia. CI (`.github/workflows/ci.yml`) corre `pytest tests -q` y `python -m evaluacion --reducida` (con `LLM_HABILITADO=false`).

## Resultados

Corrector local de la cátedra, con Ollama `qwen2.5:1.5b`: los 7 escenarios aprueban (de 68.9 a 96.8 sobre 100, mínimo 60), sin eliminatorias. Las notas son parciales (cada corrida mide solo los criterios de su escenario y se reescala) y `libre` es aleatorio: dio 74.0 y 80.7 en dos corridas. Detalle por escenario en [INFORME.md](INFORME.md).

## Mediciones

Solo se reportan números medidos; lo demás figura como `SUPUESTO` o `no medido`. **Requisito de planta:** 4 CPU + 8 GiB. **Condiciones históricas de medición:** notebook de 2 núcleos / 4 hilos, 8 GB, sin GPU dedicada. Método y detalle en [docs/MEDICIONES.md](docs/MEDICIONES.md).

| Componente | Latencia | Tokens | RAM | Estado |
|---|---|---|---|---|
| Nivel 0 (reglas) | ≈0 | 0 | — | medido |
| Nivel 1, Ollama `qwen2.5:1.5b` | 3 s caliente / 17 s frío | según llamada | 114,6 MiB en reposo / 538,8 MiB cargado | medido |
| Nivel 2, NVIDIA `nemotron-3.5-lightning-30b-a3b` | 8,29 s (1 muestra) | 34 entrada / 50 salida | remoto | medido, 1 muestra |
| Whisper `base` int8, beam 5 | 5,41 s para una nota de 11,24 s | no aplica | — | medido |
| Contenedor `agente` / `postgres` | — | — | 298,1 / 57,3 MiB | medido |

Costos, matriz de capacidades y resultados del corregidor: ver [INFORME.md](INFORME.md).

---

## Límites conocidos

- `sin-luz`: D2 y F3 en 0 %. En D2, la simulación no lleva la presión diferencial de F-201B a la alarma, por lo que no se emite el evento de F07 (cartuchos colmatados) y no hay orden (ver INFORME.md); F3 sin diagnosticar. No dependen del LLM: la nota fue idéntica con y sin Ollama.
- `libre`: escenario de unas 48 h simuladas (velocidad 360x, unos 8 min reales), medido localmente: 74.0 y 80.7 en dos corridas. D2 varía entre 0 y 50 % según los casos generados.
- La visión está apagada por defecto (`VISION_HABILITADO=false`). Sin análisis de foto no se aprueba una orden sola: es una política de seguridad deliberada, porque aprobar sin ver la foto puede dar un falso positivo de daño estructural ([docs/LIMITES.md](docs/LIMITES.md)).
- Whisper `base` int8 puede omitir o alterar frases, y eso puede dejar fuera un ítem del parte.
- El executor LLM tiene un solo worker; tras un timeout externo degrada al nivel 0 determinista, sin afectar seguridad ([docs/LIMITES.md](docs/LIMITES.md)).

Checkpoint de LangGraph desactivado por defecto (`GRAFO_CHECKPOINT=false`); detalle y advertencias en [docs/CONFIGURACION.md](docs/CONFIGURACION.md).

---

<div align="center">

Desarrollado por **Beverly Gonzalez Casanova** ([@licette32](https://github.com/licette32)) · Academia Novit 2026

</div>
