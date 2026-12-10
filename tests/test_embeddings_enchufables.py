from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from sistema import cli, config, embeddings, indexar
from sistema.indexado import Fragmento
from sistema.indice_pg import crear_tabla


@contextmanager
def servidor_embed(
    embedding: list[float] | None = None,
    *,
    status: int = 200,
    dimension: int | None = None,
) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    peticiones: list[dict[str, Any]] = []
    vector = embedding if embedding is not None else [0.25, 0.5, 0.75]
    if dimension is not None:
        vector = [0.1] * dimension

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            largo = int(self.headers.get("Content-Length") or 0)
            crudo = self.rfile.read(largo)
            try:
                cuerpo = json.loads(crudo.decode("utf-8"))
            except Exception:
                cuerpo = None
            peticiones.append({"ruta": self.path, "cuerpo": cuerpo})
            if self.path != "/api/embed":
                payload = {"error": "no encontrado"}
                respuesta_status = 404
            elif status != 200:
                payload = {"error": "caída"}
                respuesta_status = status
            else:
                payload = {"embeddings": [vector], "model": (cuerpo or {}).get("model")}
                respuesta_status = 200
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(respuesta_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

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


def test_hash_provider_por_defecto_y_dim_configurada(monkeypatch: Any) -> None:
    monkeypatch.setattr(embeddings, "EMBEDDINGS_PROVIDER", "hash")
    monkeypatch.setattr(embeddings, "EMBEDDING_DIM", 32)
    modelo = embeddings.obtener_modelo(["Sistema operativo"])
    assert isinstance(modelo, embeddings.EmbeddingsHash)
    assert modelo.dim == 32
    assert len(modelo.embed("Sistema operativo")) == 32
    assert embeddings.obtener_modelo(["x"], dim=16).dim == 16


def test_ollama_embed_provider_configurable_api_embed_y_dim(monkeypatch: Any) -> None:
    monkeypatch.setattr(embeddings, "EMBEDDINGS_PROVIDER", "ollama")
    monkeypatch.setattr(embeddings, "EMBEDDING_DIM", 3)
    with servidor_embed() as (base_url, peticiones):
        monkeypatch.setattr(embeddings, "EMBEDDINGS_BASE_URL", base_url)
        monkeypatch.setattr(embeddings, "EMBEDDINGS_MODEL", "bge-m3-local-prueba")
        modelo = embeddings.obtener_modelo(["contenido no enviado por obtener_modelo"])
        vector = modelo.embed("Sistema operativo")

    assert isinstance(modelo, embeddings.EmbeddingsOllama)
    assert vector == [0.25, 0.5, 0.75]
    assert peticiones[0]["ruta"] == "/api/embed"
    assert peticiones[0]["cuerpo"] == {
        "model": "bge-m3-local-prueba",
        "input": "Sistema operativo",
    }


def test_ollama_embed_dimension_de_config_y_mismatch(monkeypatch: Any) -> None:
    monkeypatch.setattr(embeddings, "EMBEDDING_DIM", 3)
    with servidor_embed() as (base_url, _peticiones):
        modelo = embeddings.EmbeddingsOllama(dim=3, base_url=base_url, model="local")
        assert len(modelo.embed("hola")) == 3
    with servidor_embed() as (base_url, _peticiones):
        modelo = embeddings.EmbeddingsOllama(dim=4, base_url=base_url, model="local")
        with pytest.raises(ValueError, match="dimensión"):
            modelo.embed("hola")


def test_ollama_embed_servidor_falso_invalido_caida_y_no_download(monkeypatch: Any) -> None:
    monkeypatch.setattr(embeddings, "EMBEDDINGS_MODEL", "bge-m3")
    with servidor_embed(status=500) as (base_url, _peticiones):
        modelo = embeddings.EmbeddingsOllama(dim=3, base_url=base_url, model="bge-m3")
        with pytest.raises(Exception):
            modelo.embed("hola")
    with servidor_embed(embedding=[0.1, 0.2, 0.3]) as (base_url, _peticiones):
        modelo = embeddings.EmbeddingsOllama(dim=3, base_url=base_url, model="bge-m3")
    with pytest.raises(Exception):
        modelo.embed("hola")
    fuente = open(embeddings.__file__, encoding="utf-8").read()
    assert "ollama pull" not in fuente
    assert "bge-m3" not in fuente


def test_provider_desconocido(monkeypatch: Any) -> None:
    monkeypatch.setattr(embeddings, "EMBEDDINGS_PROVIDER", "no-existe")
    with pytest.raises(ValueError, match="no soportado"):
        embeddings.obtener_modelo(["x"])


def test_embeddings_dim_desde_config(monkeypatch: Any) -> None:
    monkeypatch.setattr(config, "EMBEDDING_DIM", 17)
    monkeypatch.setattr(embeddings, "EMBEDDING_DIM", 17)
    modelo = embeddings.obtener_modelo(["x"], dim=config.EMBEDDING_DIM)
    assert modelo.dim == 17


def test_reindexar_reembed_desde_fuente_sin_migracion(monkeypatch: Any) -> None:
    fragmentos = [
        Fragmento(
            id="1",
            doc="d",
            numero="1",
            titulo="t",
            texto="uno",
            vigente=True,
            pagina=None,
            tipo="manual",
            archivo=None,
        ),
        Fragmento(
            id="2",
            doc="d",
            numero="2",
            titulo="t",
            texto="dos",
            vigente=True,
            pagina=None,
            tipo="manual",
            archivo=None,
        ),
    ]
    modelo = embeddings.EmbeddingsHash(["uno", "dos"], dim=8)
    llamadas: dict[str, Any] = {}

    monkeypatch.setattr(indexar, "cargar_desde_api", lambda base_url: fragmentos)
    monkeypatch.setattr(indexar, "PLANTA_BASE_URL", "http://falso")

    def obtener(textos: list[str]) -> embeddings.EmbeddingsHash:
        llamadas["textos"] = textos
        return modelo

    monkeypatch.setattr(indexar, "obtener_modelo", obtener)
    monkeypatch.setattr(indexar, "crear_tabla", lambda: llamadas.setdefault("crear", True))
    monkeypatch.setattr(indexar, "indexar", lambda fs, m: len(fs))

    assert indexar.reindexar() == 2
    assert llamadas["textos"] == ["uno", "dos"]
    assert llamadas["crear"] is True


def test_cli_reindexar(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr(cli, "POSTGRES_DSN", "postgresql://fake")
    import sistema.indexar

    monkeypatch.setattr(sistema.indexar, "reindexar", lambda: 4)
    assert cli.main(["reindexar"], registro=None) == 0
    salida = capsys.readouterr().out
    assert json.loads(salida) == {"reindexados": 4}


def test_cli_reindexar_sin_postgres(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr(cli, "POSTGRES_DSN", "")
    assert cli.main(["reindexar"], registro=None) == 1
    assert "POSTGRES_DSN" in capsys.readouterr().err


class CursorFalso:
    def __init__(self) -> None:
        self.sentencias: list[str] = []

    def execute(self, sql: str, params: Any = None) -> None:
        self.sentencias.append(sql)

    def close(self) -> None:
        return


class ConexionFalsa:
    def __init__(self) -> None:
        self.cursor_falso = CursorFalso()

    def cursor(self) -> CursorFalso:
        return self.cursor_falso


def test_crear_tabla_no_migra_vector_n() -> None:
    conn = ConexionFalsa()
    crear_tabla(conn)
    sql = "\n".join(conn.cursor_falso.sentencias)
    assert "CREATE TABLE IF NOT EXISTS" in sql
    assert "vector(" in sql
    assert "ALTER TABLE" not in sql
    assert "ALTER COLUMN" not in sql
