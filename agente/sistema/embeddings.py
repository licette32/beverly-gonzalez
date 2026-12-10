from __future__ import annotations

import json
import math
import re
import unicodedata
import urllib.request
import zlib
from collections import Counter
from typing import Iterable

from .config import (
    EMBEDDING_DIM,
    EMBEDDINGS_BASE_URL,
    EMBEDDINGS_MODEL,
    EMBEDDINGS_PROVIDER,
    EMBEDDINGS_TIMEOUT_S,
)


def _tokens(texto: str) -> list[str]:
    texto = unicodedata.normalize("NFD", texto.lower())
    texto = "".join(c for c in texto if unicodedata.category(c) != "Mn")
    return re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", texto)


def _bucket(token: str, dim: int) -> int:
    """Posicion estable del token en el vector de dimension fija."""
    return zlib.crc32(token.encode("utf-8")) % dim


class EmbeddingsHash:
    def __init__(self, textos: Iterable[str], dim: int | None = None) -> None:
        self.dim = int(EMBEDDING_DIM if dim is None else dim)
        if self.dim <= 0:
            raise ValueError("EMBEDDING_DIM debe ser positivo")
        documentos = [{_bucket(t, self.dim) for t in _tokens(texto)} for texto in textos]
        n = len(documentos)
        df: Counter[int] = Counter(b for d in documentos for b in d)
        self._idf = {
            b: math.log((1 + n) / (1 + c)) + 1.0 for b, c in df.items()
        }

    def embed(self, texto: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in _tokens(texto):
            b = _bucket(token, self.dim)
            peso = self._idf.get(b)
            if peso is not None:
                vector[b] += peso
        norma = math.sqrt(sum(x * x for x in vector))
        if norma == 0.0:
            return vector
        return [x / norma for x in vector]


class EmbeddingsOllama:
    def __init__(
        self,
        dim: int | None = None,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self.dim = int(EMBEDDING_DIM if dim is None else dim)
        if self.dim <= 0:
            raise ValueError("EMBEDDING_DIM debe ser positivo")
        self._url = (base_url or EMBEDDINGS_BASE_URL or "").rstrip("/") + "/api/embed"
        self._model = model or EMBEDDINGS_MODEL
        self._timeout_s = max(
            0.001,
            float(EMBEDDINGS_TIMEOUT_S if timeout_s is None else timeout_s),
        )

    def embed(self, texto: str) -> list[float]:
        cuerpo = {"model": self._model, "input": texto}
        peticion = urllib.request.Request(
            self._url,
            data=json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(peticion, timeout=self._timeout_s) as respuesta:
            datos = json.load(respuesta)
        if not isinstance(datos, dict):
            raise ValueError("respuesta de Ollama /api/embed no es un objeto")
        embeddings = datos.get("embeddings")
        if not isinstance(embeddings, list) or not embeddings:
            raise ValueError("respuesta de Ollama /api/embed sin embeddings")
        primera = embeddings[0]
        if not isinstance(primera, list):
            raise ValueError("embedding de Ollama no es una lista")
        if len(primera) != self.dim:
            raise ValueError(
                f"dimensión de embedding {len(primera)} != configurada {self.dim}; "
                "reindexación y migración vector(N) requieren acción explícita"
            )
        vector: list[float] = []
        for valor in primera:
            if isinstance(valor, bool):
                raise ValueError("valor no numérico en embedding")
            numero = float(valor)
            if not math.isfinite(numero):
                raise ValueError("valor no finito en embedding")
            vector.append(numero)
        return vector


def obtener_modelo(
    textos: Iterable[str], dim: int | None = None
) -> EmbeddingsHash | EmbeddingsOllama:
    dimension = int(EMBEDDING_DIM if dim is None else dim)
    if dimension <= 0:
        raise ValueError("EMBEDDING_DIM debe ser positivo")
    proveedor = str(EMBEDDINGS_PROVIDER or "hash").strip().lower()
    if proveedor in {"hash", "actual", "hashing"}:
        return EmbeddingsHash(textos, dim=dimension)
    if proveedor in {"ollama", "ollama_embed", "ollama-embed"}:
        return EmbeddingsOllama(dim=dimension)
    raise ValueError(f"proveedor de embeddings no soportado: {proveedor}")
