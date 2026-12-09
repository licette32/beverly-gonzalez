from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from sistema.llm import PASO_ANALISIS_LLM, AnalizadorLLM, RESULTADO_LLM_PRECALENTANDO
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from test_llm_grafo import ClienteFalso


class _ServidorOllamaFalso(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *, status: int = 200, delay: float = 0.0) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.status = status
        self.delay = delay
        self.requests: list[dict[str, Any]] = []
        self.hilo = threading.Thread(target=self.serve_forever, daemon=True)
        self.hilo.start()

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://127.0.0.1:{port}"

    def cerrar(self) -> None:
        self.shutdown()
        self.server_close()
        self.hilo.join(timeout=2)


class _Handler(BaseHTTPRequestHandler):
    server: _ServidorOllamaFalso

    def do_POST(self) -> None:  # noqa: N802
        longitud = int(self.headers.get("Content-Length") or 0)
        crudo = self.rfile.read(longitud)
        try:
            cuerpo = json.loads(crudo.decode("utf-8")) if crudo else {}
        except ValueError:
            cuerpo = {"_invalido": crudo.decode("utf-8", "replace")}
        self.server.requests.append(
            {
                "path": self.path,
                "body": cuerpo,
                "content_type": self.headers.get("Content-Type"),
            }
        )
        if self.server.delay:
            time.sleep(self.server.delay)
        payload = b"{}" if self.server.status == 200 else b'{"error":"falla"}'
        try:
            self.send_response(self.server.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _analizador(url: str, registro: RegistroDecisionesMemoria, *, habilitado: bool = True) -> AnalizadorLLM:
    return AnalizadorLLM(
        habilitado=habilitado,
        agrafo=False,
        base_url=url,
        api_key="",
        modelo="modelo-test",
        cliente=ClienteFalso(),
        nube_base_url="",
        registro=registro,
    )


def _filas_precalentando(registro: RegistroDecisionesMemoria) -> list[Any]:
    return [
        fila
        for fila in registro.listar("startup")
        if fila.paso == PASO_ANALISIS_LLM
        and fila.argumentos.get("resultado") == RESULTADO_LLM_PRECALENTANDO
    ]


def test_precalentamiento_ok_espera_respuesta_post_correcto_y_registra_una_vez() -> None:
    servidor = _ServidorOllamaFalso(status=200)
    try:
        registro = RegistroDecisionesMemoria()
        a = _analizador(servidor.url, registro)
        assert a._llm_listo is True

        hilo = a_precalentar(a, registro, servidor.url)
        assert hilo is not None
        assert hilo.daemon is True
        assert a._llm_listo is False  # hasta que termine: nivel 1 no disponible
        hilo.join(timeout=3)
        assert not hilo.is_alive()
        assert a._llm_listo is True

        assert len(servidor.requests) == 1
        peticion = servidor.requests[0]
        assert peticion["path"] == "/api/generate"
        assert peticion["body"] == {
            "model": "modelo-test",
            "prompt": "",
            "keep_alive": -1,
            "stream": False,
        }
        assert peticion["content_type"] == "application/json"
        assert len(_filas_precalentando(registro)) == 1
        fila = _filas_precalentando(registro)[0]
        assert fila.modelo == "modelo-test"
        assert fila.argumentos["modelo_efectivo"] == "modelo-test"
        assert fila.argumentos["options"] == {"keep_alive": -1}
    finally:
        servidor.cerrar()


def a_precalentar(a: AnalizadorLLM, registro: RegistroDecisionesMemoria, url: str) -> threading.Thread | None:
    from sistema.llm import precalentar_ollama

    return precalentar_ollama(a, base_url=url, modelo="modelo-test", timeout_s=2.0, registro=registro)


@pytest.mark.parametrize("status", [500, 503])
def test_precalentamiento_http_500_queda_no_listo_y_log_warning(status: int, caplog: pytest.LogCaptureFixture) -> None:
    servidor = _ServidorOllamaFalso(status=status)
    try:
        registro = RegistroDecisionesMemoria()
        a = _analizador(servidor.url, registro)
        with caplog.at_level("WARNING", logger="sistema.llm"):
            hilo = a_precalentar(a, registro, servidor.url)
            assert hilo is not None
            hilo.join(timeout=3)
            assert not hilo.is_alive()
        assert a._llm_listo is False
        assert any(record.levelname == "WARNING" for record in caplog.records)
    finally:
        servidor.cerrar()


def test_precalentamiento_timeout_queda_no_listo_y_log_warning(caplog: pytest.LogCaptureFixture) -> None:
    servidor = _ServidorOllamaFalso(status=200, delay=0.3)
    try:
        registro = RegistroDecisionesMemoria()
        a = _analizador(servidor.url, registro)
        from sistema.llm import precalentar_ollama

        with caplog.at_level("WARNING", logger="sistema.llm"):
            hilo = precalentar_ollama(
                a,
                base_url=servidor.url,
                modelo="modelo-test",
                timeout_s=0.05,
                registro=registro,
            )
            assert hilo is not None
            hilo.join(timeout=3)
            assert not hilo.is_alive()
        assert a._llm_listo is False
        assert any(record.levelname == "WARNING" for record in caplog.records)
    finally:
        servidor.cerrar()


def test_precalentamiento_no_bloquea_mientras_el_servidor_tarda() -> None:
    servidor = _ServidorOllamaFalso(status=200, delay=0.5)
    try:
        a = _analizador(servidor.url, RegistroDecisionesMemoria())
        inicio = time.monotonic()
        hilo = a_precalentar(a, RegistroDecisionesMemoria(), servidor.url)
        assert hilo is not None
        assert time.monotonic() - inicio < 0.1
        hilo.join(timeout=3)
    finally:
        servidor.cerrar()


def test_precalentamiento_no_corre_si_llm_deshabilitado_o_no_local() -> None:
    from sistema.llm import precalentar_ollama

    registro = RegistroDecisionesMemoria()
    a = _analizador("http://localhost:11434", registro, habilitado=False)
    assert precalentar_ollama(a, registro=registro) is None
    a._habilitado = True
    a._base_url = "https://api.externa.invalid"
    a._local = False
    assert precalentar_ollama(a, registro=registro) is None
    assert _filas_precalentando(registro) == []


def test_llm_listo_false_router_nivel0_sin_llamar() -> None:
    registro = RegistroDecisionesMemoria()
    cliente = ClienteFalso()
    a = AnalizadorLLM(
        habilitado=True,
        agrafo=False,
        base_url="http://localhost:11434",
        cliente=cliente,
        nube_base_url="",
        registro=registro,
    )
    a._llm_listo = False
    # Evento que de otro modo sería nivel 1 (ambigüedad + texto libre).
    from test_llm_grafo import CAUSAS, EVIDENCIA, EVENTO
    from test_llm_niveles import ANTECEDENTE

    resultado = a.analizar(
        evento=EVENTO,
        evidencia=EVIDENCIA,
        historial=[ANTECEDENTE],
        causas=CAUSAS,
        registro=registro,
    )
    assert resultado is None
    assert cliente.llamadas == []
    router = [fila for fila in registro.listar("E-1") if fila.paso == "router"]
    assert any(
        fila.argumentos.get("resultado") == "nivel_0" and fila.argumentos.get("nivel") == 0
        for fila in router
    )


def test_config_llm_precalentamiento_timeout_s_default_900() -> None:
    from sistema.config import LLM_PRECALENTAMIENTO_TIMEOUT_S

    assert LLM_PRECALENTAMIENTO_TIMEOUT_S == 900.0
