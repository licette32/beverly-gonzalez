from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from sistema import cli
from sistema.llm import PASO_ANALISIS_LLM, PASO_ROUTER, AnalizadorLLM
from sistema.modelos import PERFILES_MODELOS
from sistema.modelos_probar import (
    MAX_RESPUESTA_CARACTERES,
    MAX_RESPUESTA_BYTES,
    probar_modelo,
)
from sistema.repositorio_decisiones import RegistroDecisionesMemoria

MODELO = "qwen2.5:1.5b"


@contextmanager
def servidor_falso(
    responder: Callable[[str, dict[str, Any] | None], tuple[int, Any]],
) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    peticiones: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, metodo: str) -> None:
            largo = int(self.headers.get("Content-Length") or 0)
            crudo = self.rfile.read(largo) if largo else b""
            try:
                cuerpo = json.loads(crudo.decode("utf-8")) if crudo else None
            except Exception:
                cuerpo = None
            peticiones.append({"metodo": metodo, "ruta": self.path, "cuerpo": cuerpo})
            status, datos = responder(self.path, cuerpo if isinstance(cuerpo, dict) else None)
            payload = json.dumps(datos, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except BrokenPipeError:
                pass

        def do_GET(self) -> None:
            self._reply("GET")

        def do_POST(self) -> None:
            self._reply("POST")

        def log_message(self, format: str, *args: Any) -> None:
            return

    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    hilo = threading.Thread(target=servidor.serve_forever, daemon=True)
    hilo.start()
    try:
        host, port = servidor.server_address
        yield f"http://127.0.0.1:{port}", peticiones
    finally:
        servidor.shutdown()
        servidor.server_close()
        hilo.join(timeout=2)


def respuesta_chat(contenido: str) -> dict[str, Any]:
    return {"message": {"content": contenido}}


def test_modelos_perfiles_para_modelos_pedidos_no_medidos() -> None:
    pedidos = {
        "ministral-3:3b",
        "qwen3.5:2b",
        "qwen3.5:4b",
        "qwen3.5:9b",
        "gemma4:e2b",
        "gemma3:1b",
        "qwen2.5:1.5b",
    }
    assert pedidos <= set(PERFILES_MODELOS)
    for modelo in pedidos:
        perfil = PERFILES_MODELOS[modelo]
        assert perfil["timeout_s"] > 0
        assert perfil["nivel1_timeout_s"] > 0
        assert perfil["num_ctx"] > 0
        assert perfil["soporta_json_schema"] is None
        assert perfil["json_schema_medido"] is False
        assert perfil["medido"] is False


def test_modelos_probar_json_valido_espanol_latencia_y_contrato() -> None:
    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if ruta == "/api/tags":
            return 200, {"models": [{"name": MODELO}]}
        if ruta == "/api/chat":
            return 200, respuesta_chat(json.dumps({"respuesta": "Sistema operativo"}))
        return 404, {}

    with servidor_falso(responder) as (base_url, peticiones):
        resultado = probar_modelo(MODELO, base_url=base_url, timeout_s=2, num_ctx=4096)

    assert resultado["apto"] is True
    assert resultado["modelo_existe"] is True
    assert resultado["json_valido"] is True
    assert resultado["espanol"] is True
    assert resultado["motivos"] == []
    assert isinstance(resultado["latencia_ms"], int)
    assert resultado["latencia_ms"] >= 0
    assert resultado["nivel"] == 1
    chat = next(p for p in peticiones if p["ruta"] == "/api/chat")
    assert chat["cuerpo"]["format"]["type"] == "object"
    assert chat["cuerpo"]["format"]["properties"]["respuesta"]["type"] == "string"
    assert chat["cuerpo"]["options"]["num_ctx"] == 4096
    assert any(p["ruta"] == "/api/tags" and p["metodo"] == "GET" for p in peticiones)


def test_modelos_probar_modelo_lento_no_apto_nivel0() -> None:
    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if ruta == "/api/tags":
            return 200, {"models": [{"model": MODELO}]}
        if ruta == "/api/chat":
            time.sleep(0.3)
            return 200, respuesta_chat(json.dumps({"respuesta": "Sistema operativo"}))
        return 404, {}

    with servidor_falso(responder) as (base_url, _peticiones):
        resultado = probar_modelo(MODELO, base_url=base_url, timeout_s=0.03)

    assert resultado["apto"] is False
    assert resultado["deshabilitado"] is True
    assert resultado["nivel"] == 0
    assert resultado["sistema_sigue"] == "nivel_0"
    assert "timeout" in resultado["motivos"]
    assert resultado["aviso"]


def test_modelos_probar_json_invalido() -> None:
    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if ruta == "/api/tags":
            return 200, {"models": [{"name": MODELO}]}
        return 200, respuesta_chat("no es json")

    with servidor_falso(responder) as (base_url, _peticiones):
        resultado = probar_modelo(MODELO, base_url=base_url, timeout_s=2)

    assert resultado["apto"] is False
    assert resultado["json_valido"] is False
    assert "json_invalido" in resultado["motivos"]
    assert resultado["nivel"] == 0


def test_modelos_probar_otro_idioma() -> None:
    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if ruta == "/api/tags":
            return 200, {"models": [{"name": MODELO}]}
        return 200, respuesta_chat(json.dumps({"respuesta": "Everything is working correctly"}))

    with servidor_falso(responder) as (base_url, _peticiones):
        resultado = probar_modelo(MODELO, base_url=base_url, timeout_s=2)

    assert resultado["apto"] is False
    assert resultado["json_valido"] is True
    assert resultado["espanol"] is False
    assert "idioma_no_espanol" in resultado["motivos"]


def test_modelos_probar_salida_enorme() -> None:
    enorme = "x" * (MAX_RESPUESTA_CARACTERES + 1)

    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if ruta == "/api/tags":
            return 200, {"models": [{"name": MODELO}]}
        return 200, respuesta_chat(json.dumps({"respuesta": enorme}))

    with servidor_falso(responder) as (base_url, _peticiones):
        resultado = probar_modelo(MODELO, base_url=base_url, timeout_s=2)

    assert resultado["apto"] is False
    assert "salida_enorme" in resultado["motivos"]


def test_modelos_probar_salida_enorme_por_limite_http() -> None:
    enorme = "x" * (MAX_RESPUESTA_BYTES + 1)

    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if ruta == "/api/tags":
            return 200, {"models": [{"name": MODELO}]}
        return 200, respuesta_chat(json.dumps({"respuesta": enorme}))

    with servidor_falso(responder) as (base_url, _peticiones):
        resultado = probar_modelo(MODELO, base_url=base_url, timeout_s=2)

    assert resultado["apto"] is False
    assert "salida_enorme" in resultado["motivos"]


def test_modelos_probar_caida_y_modelo_inexistente() -> None:
    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        return 200, {"models": [{"name": "otro:1b"}]}

    with servidor_falso(responder) as (base_url, _peticiones):
        inexistente = probar_modelo(MODELO, base_url=base_url, timeout_s=2)

    assert inexistente["apto"] is False
    assert inexistente["modelo_existe"] is False
    assert "modelo_inexistente" in inexistente["motivos"]

    with servidor_falso(responder) as (base_url, _peticiones):
        base_caida = base_url
    caida = probar_modelo(MODELO, base_url=base_caida, timeout_s=0.1)
    assert caida["apto"] is False
    assert caida["motivos"]
    assert caida["motivos"][0] in {"timeout", "sin_conexion"}
    assert caida["nivel"] == 0


def test_modelos_probar_registra_prompt_version_y_hash_real() -> None:
    registro = RegistroDecisionesMemoria()

    def responder(ruta: str, cuerpo: dict[str, Any] | None) -> tuple[int, Any]:
        if ruta == "/api/tags":
            return 200, {"models": [{"name": MODELO}]}
        return 200, respuesta_chat(json.dumps({"respuesta": "Sistema operativo"}))

    with servidor_falso(responder) as (base_url, _peticiones):
        resultado = probar_modelo(MODELO, base_url=base_url, timeout_s=2, registro=registro)

    assert resultado["apto"] is True
    filas = [
        f
        for f in registro.listar(f"modelos-probar:{MODELO}")
        if f.paso == "modelos_probar"
    ]
    assert len(filas) == 1
    argumentos = filas[0].argumentos
    assert argumentos["prompt_version"]
    assert len(argumentos["prompt_sha256"]) == 64
    assert len(argumentos["prompt_content_sha256"]) == 64
    int(argumentos["prompt_sha256"], 16)
    int(argumentos["prompt_content_sha256"], 16)


def test_modelo_no_apto_desactiva_analizador_y_cae_a_nivel0(monkeypatch: Any) -> None:
    registro = RegistroDecisionesMemoria()
    analizador = AnalizadorLLM(
        habilitado=True,
        base_url="http://localhost:11434",
        modelo=MODELO,
        nube_base_url="",
        agrafo=False,
        registro=registro,
    )
    monkeypatch.setattr(analizador, "_habilitado", True)

    from sistema import modelos_probar

    monkeypatch.setattr(
        modelos_probar,
        "probar_modelo",
        lambda *args, **kwargs: {
            "apto": False,
            "motivos": ["json_invalido"],
            "motivo": "json_invalido",
            "nivel": 0,
            "sistema_sigue": "nivel_0",
        },
    )
    resultado = analizador.probar_contrato()
    assert resultado["apto"] is False
    assert analizador._habilitado is False


def test_cli_modelos_probar(monkeypatch: Any, capsys: Any) -> None:
    class AnalizadorFalso:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs
            self.apagado = False

        def probar_contrato(self) -> dict[str, Any]:
            return {
                "apto": False,
                "aviso": "AVISO: no apto; nivel 0",
                "motivos": ["json_invalido"],
                "nivel": 0,
            }

    monkeypatch.setattr(cli, "AnalizadorLLM", AnalizadorFalso)
    assert cli.main(["modelos", "probar"], registro=RegistroDecisionesMemoria()) == 0
    capturado = capsys.readouterr()
    datos = json.loads(capturado.out)
    assert datos["apto"] is False
    assert datos["nivel"] == 0
    assert "AVISO" in capturado.err


def test_disabled_modelo_flujo_nivel0() -> None:
    registro = RegistroDecisionesMemoria()
    analizador = AnalizadorLLM(
        habilitado=True,
        base_url="http://localhost:11434",
        modelo=MODELO,
        nube_base_url="",
        agrafo=False,
        registro=registro,
    )
    analizador._habilitado = False
    from test_llm_grafo import CAUSAS, EVIDENCIA, EVENTO

    assert (
        analizador._analizar_sin_grafo(
            evento=EVENTO,
            evidencia=EVIDENCIA,
            historial=[],
            causas=CAUSAS,
            registro=registro,
        )
        is None
    )
    filas = registro.listar("E-1")
    assert any(
        f.paso == PASO_ANALISIS_LLM and f.argumentos.get("resultado") == "deshabilitado"
        for f in filas
    )
    assert any(
        f.paso == PASO_ROUTER
        and f.argumentos.get("resultado") == "nivel_0"
        and f.argumentos.get("motivo") == "LLM_HABILITADO=false"
        for f in filas
    )
