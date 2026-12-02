"""Matriz de tareas contra nivel/modelo. Solo números medidos; resto `no medido`.

Tareas: transcripción, extracción del parte, respuestas del operador,
alerta de seguridad, análisis de causas, visión, cierre.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, Literal

Nivel = Literal[0, 1, 2]
Estado = Literal["MEDIDO", "SUPUESTO", "no medido", "implementado, pendiente de medición real"]

# Números ya medidos (no inventar).
NIVEL1_MODELO = "qwen2.5:1.5b"
NIVEL1_LATENCIA_CALIENTE_S = 3.0   # MEDIDO.
NIVEL1_LATENCIA_FRIO_S = 17.0      # MEDIDO (primera carga en RAM).
NIVEL1_RSS_CARGADO_MIB = 538.8     # MEDIDO `docker stats novit-ollama-1` tras `ollama run`.
NIVEL1_RSS_IDLE_MIB = 114.6        # MEDIDO `docker stats novit-ollama-1` sin modelo cargado.
WHISPER_MODELO = "faster-whisper base int8"
WHISPER_LATENCIA_S = 5.41          # MEDIDO entrega 2: `base` + beam_size=5, nota 11,24 s, i3 2 núcleos, caliente.
WHISPER_NOTA_S = 11.24             # MEDIDO entrega 2 (nota usada en la medición).
WHISPER_LATENCIA_BEAM1_S = 4.46    # MEDIDO entrega 2 `base` beam_size=1 (referencia; config usa beam5).
AGENTE_RSS_MIB = 298.1             # MEDIDO `docker stats novit-agente-1`.
POSTGRES_RSS_MIB = 57.3            # MEDIDO `docker stats novit-postgres-1`.
NIVEL2_ESTADO = "MEDIDO"           # API real medida a mano.
NIVEL2_MODELO = "nemotron-3.5-lightning-30b-a3b"  # NVIDIA; config `LLM_NUBE_MODELO`.
NIVEL2_LATENCIA_S = 8.29           # MEDIDO contra la API real de NVIDIA.
NIVEL2_TOKENS_ENTRADA = 34         # MEDIDO.
NIVEL2_TOKENS_SALIDA = 50          # MEDIDO.

TAREAS = (
    "transcripción",
    "extracción del parte",
    "respuestas del operador",
    "alerta de seguridad",
    "análisis de causas",
    "visión",
    "cierre",
)


@dataclass(frozen=True)
class FilaMatriz:
    tarea: str
    nivel: Nivel
    modelo: str
    acierto: float | None
    latencia_s: float | None
    costo_usd: float | None
    memoria_rss_mib: float | None
    estado: Estado
    motivo: str = ""
    notas: str = ""

    def json(self) -> dict[str, Any]:
        return asdict(self)


def _no_llm(tarea: str, modelo: str, *, estado: Estado = "MEDIDO", motivo: str, notas: str = "", latencia: float = 0.0, memoria: float | None = None, acierto: float = 0.0) -> FilaMatriz:
    """Tarea sin LLM: acierto, latencia y costo 0 (determinista)."""
    return FilaMatriz(
        tarea=tarea, nivel=0, modelo=modelo,
        acierto=acierto, latencia_s=latencia, costo_usd=0.0, memoria_rss_mib=memoria,
        estado=estado, motivo=motivo, notas=notas,
    )


def matriz_tareas() -> list[FilaMatriz]:
    """Matriz completa. `acierto` solo si hay dataset real; `latencia/costo` solo si medido."""
    return [
        # --- sin LLM (determinista): acierto, latencia y costo 0 ---------------
        FilaMatriz(
            tarea="alerta de seguridad", nivel=0, modelo="reglas (seguridad S1-S4)",
            acierto=0.0, latencia_s=0.0, costo_usd=0.0, memoria_rss_mib=AGENTE_RSS_MIB,
            estado="MEDIDO", motivo="sin LLM; reglas deterministas en código; no se mide acierto por LLM.",
            notas="latencia/costo del LLM = 0; acierto=0 por requisito 'tarea sin LLM' (no se reporta acierto de reglas salvo dataset; corrector B2 medido aparte).",
        ),
        # --- transcripción (Whisper, no LLM) ---------------------------------
        FilaMatriz(
            tarea="transcripción", nivel=0, modelo=WHISPER_MODELO,
            acierto=None, latencia_s=WHISPER_LATENCIA_S, costo_usd=0.0, memoria_rss_mib=AGENTE_RSS_MIB,
            estado="MEDIDO",
            motivo="latencia medida en entrega 2; acierto de transcripción no re-medido aquí.",
            notas=f"`base` int8 beam5, nota {WHISPER_NOTA_S} s, i3 2 núcleos, caliente; `base` beam1={WHISPER_LATENCIA_BEAM1_S}s ref; sin LLM; costo 0.",
        ),
        # --- extracción del parte (determinista + ... ) -----------------------
        _no_llm(
            "extracción del parte", "reglas + interpretación determinista",
            motivo="sin LLM en camino crítico; acierto no medido en esta corrida (dataset propio no etiquetado).",
            notas="nivel 0; costo LLM=0; latencia no re-medida.",
        ),
        _no_llm(
            "respuestas del operador", "reglas + interpretación determinista",
            motivo="sin LLM; resolución de ambigüedad determinista; acierto no medido en esta corrida.",
            notas="nivel 0; costo LLM=0.",
        ),
        _no_llm(
            "cierre", "reglas (cierres, comparación con orden)",
            motivo="sin LLM; cierre determinista; acierto no medido en esta corrida.",
            notas="nivel 0; costo LLM=0.",
        ),
        # --- análisis de causas: NIVEL 1 -------------------------------------
        FilaMatriz(
            tarea="análisis de causas", nivel=1, modelo=NIVEL1_MODELO,
            acierto=None,
            latencia_s=NIVEL1_LATENCIA_CALIENTE_S,
            costo_usd=0.0, memoria_rss_mib=NIVEL1_RSS_CARGADO_MIB,
            estado="MEDIDO",
            motivo="nivel 1 local Ollama; acierto no medido contra dataset etiquetado de causas; costo por token no medido (0 en Ollama local).",
            notas=f"qwen2.5:1.5b; latencia {NIVEL1_LATENCIA_CALIENTE_S}s caliente / {NIVEL1_LATENCIA_FRIO_S}s frío; RSS {NIVEL1_RSS_CARGADO_MIB} MiB cargado / {NIVEL1_RSS_IDLE_MIB} MiB idle; nivel 0 si no responde en 5s.",
        ),
        # --- visión -----------------------------------------------------------
        FilaMatriz(
            tarea="visión", nivel=1, modelo="qwen3.5:4b",
            acierto=None, latencia_s=None, costo_usd=None, memoria_rss_mib=None,
            estado="no medido",
            motivo="VISION_HABILITADO=false; modelo no descargado en novit-ollama; sin dataset/medición.",
            notas="`_analizador_vision` implementado; no es nivel de `nivel_de_consulta` para causas; no medido.",
        ),
        # --- Nivel 2 NVIDIA ---------------------------------------------------
        FilaMatriz(
            tarea="análisis de causas", nivel=2, modelo=NIVEL2_MODELO,
            acierto=None, latencia_s=NIVEL2_LATENCIA_S, costo_usd=None, memoria_rss_mib=None,
            estado=NIVEL2_ESTADO,
            motivo="nivel 2 nube NVIDIA; latencia y tokens medidos a mano contra la API real; acierto no medido; costo requiere precio.",
            notas=f"`{NIVEL2_MODELO}`; {NIVEL2_LATENCIA_S}s; tokens {NIVEL2_TOKENS_ENTRADA} entrada / {NIVEL2_TOKENS_SALIDA} salida (MEDIDO); `LLM_NUBE_*`; escala solo con discrepancia/fallo/timeout/fotos + enlace_ok + presupuesto; no se inventan números.",
        ),
    ]


def matriz_tareas_con_nivel2(tarea: str = "análisis de causas") -> list[FilaMatriz]:
    return [f for f in matriz_tareas() if f.tarea == tarea or f.nivel != 2]


def json_matriz(filas: list[FilaMatriz] | None = None) -> str:
    filas = filas if filas is not None else matriz_tareas()
    return json.dumps([f.json() for f in filas], ensure_ascii=False, indent=2, sort_keys=True)


def markdown_matriz(filas: list[FilaMatriz] | None = None) -> str:
    filas = filas if filas is not None else matriz_tareas()
    enc = ["tarea", "nivel", "modelo", "acierto", "latencia_s", "costo_usd", "memoria_RSS_MiB", "estado", "motivo"]
    lineas = ["| " + " | ".join(enc) + " |", "|" + "|".join(["---"] * len(enc)) + "|"]
    for f in filas:
        lineas.append(
            "| " + " | ".join(
                str(x) for x in [
                    f.tarea, f.nivel, f.modelo,
                    (f.acierto if f.acierto is not None else "no medido"),
                    (f.latencia_s if f.latencia_s is not None else "no medido"),
                    (f.costo_usd if f.costo_usd is not None else "no medido"),
                    (f.memoria_rss_mib if f.memoria_rss_mib is not None else "no medido"),
                    f.estado, f.motivo,
                ]
            ) + " |"
        )
    return "\n".join(lineas)
