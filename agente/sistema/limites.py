from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from planta_contrato import (
    MensajeTablet,
    NotaCierre,
    NotaRecorrida,
    RespuestaOperador,
    Topicos,
)

from .config import (
    FOTOS_MAX_POR_NOTA,
    ID_MAX,
    ITEMS_MAX,
    OBSERVACION_MAX,
    OPERADOR_MAX,
    RESPUESTA_TEXTO_MAX,
    URL_MAX,
)
from .parte import ItemParte
from .repositorio_decisiones import MODELO_CONTROL, registrar_directo

log = logging.getLogger(__name__)

PASO_LIMITE = "limite_entrada"
NAMESPACE = uuid.NAMESPACE_URL


@dataclass(frozen=True)
class Limite:
    motivo: str
    detalle: str
    meta: dict[str, Any] = field(default_factory=dict)


def leer_limitado(
    respuesta: Any, max_bytes: int, tamano_bloque: int = 65536
) -> tuple[bytes, bool]:
    max_bytes = max(0, max_bytes)
    datos = bytearray()
    while len(datos) <= max_bytes:
        restante = max_bytes + 1 - len(datos)
        bloque = respuesta.read(min(max(1, tamano_bloque), restante))
        if not bloque:
            break
        datos.extend(bloque)
    if len(datos) > max_bytes:
        return bytes(datos[:max_bytes]), True
    return bytes(datos), False


def recortar_texto(texto: str, maximo: int) -> tuple[str, bool]:
    maximo = max(0, maximo)
    if len(texto) <= maximo:
        return texto, False
    return texto[:maximo], True


def limitar_identificador(valor: str, maximo: int = ID_MAX) -> str:
    if len(valor) <= maximo:
        return valor
    digest = hashlib.sha256(valor.encode("utf-8", "replace")).hexdigest()[:12]
    if maximo <= len(digest) + 1:
        return digest[:maximo]
    return f"{valor[: maximo - len(digest) - 1]}:{digest}"


def limitar_nota(nota: NotaRecorrida) -> tuple[NotaRecorrida, list[Limite]]:
    cambios: dict[str, Any] = {}
    limites: list[Limite] = []

    if len(nota.id) > ID_MAX:
        cambios["id"] = limitar_identificador(nota.id)
        limites.append(Limite("id_nota", f"{len(nota.id)}>{ID_MAX}"))

    recorrida_id = getattr(nota, "recorrida_id", None)
    if recorrida_id and len(recorrida_id) > ID_MAX:
        cambios["recorrida_id"] = limitar_identificador(recorrida_id)
        limites.append(Limite("id_recorrida", f"{len(recorrida_id)}>{ID_MAX}"))

    if len(nota.operador) > OPERADOR_MAX:
        cambios["operador"] = nota.operador[:OPERADOR_MAX]
        limites.append(Limite("operador", f"{len(nota.operador)}>{OPERADOR_MAX}"))

    if nota.audio_url:
        if len(nota.audio_url) > URL_MAX:
            cambios["audio_url"] = None
            limites.append(Limite("url_audio", f"{len(nota.audio_url)}>{URL_MAX}"))

    fotos: list[str] = []
    for url in nota.fotos:
        if len(url) > URL_MAX:
            limites.append(Limite("url_foto", f"{len(url)}>{URL_MAX}"))
            continue
        fotos.append(url)
    if len(fotos) > FOTOS_MAX_POR_NOTA:
        limites.append(
            Limite(
                "fotos_por_nota",
                f"{len(fotos)}>{FOTOS_MAX_POR_NOTA}",
                {"cantidad": len(fotos), "maximo": FOTOS_MAX_POR_NOTA},
            )
        )
        fotos = fotos[:FOTOS_MAX_POR_NOTA]
    if fotos != nota.fotos:
        cambios["fotos"] = fotos

    if not cambios:
        return nota, limites
    return nota.model_copy(update=cambios), limites


def limitar_cierre(nota: NotaCierre) -> tuple[NotaCierre, list[Limite]]:
    cambios: dict[str, Any] = {}
    limites: list[Limite] = []
    if len(nota.id) > ID_MAX:
        cambios["id"] = limitar_identificador(nota.id)
        limites.append(Limite("id_cierre", f"{len(nota.id)}>{ID_MAX}"))
    if len(nota.orden_id) > ID_MAX:
        cambios["orden_id"] = limitar_identificador(nota.orden_id)
        limites.append(Limite("id_orden", f"{len(nota.orden_id)}>{ID_MAX}"))
    if len(nota.tecnico) > OPERADOR_MAX:
        cambios["tecnico"] = nota.tecnico[:OPERADOR_MAX]
        limites.append(Limite("operador", f"{len(nota.tecnico)}>{OPERADOR_MAX}"))
    if nota.audio_url:
        if len(nota.audio_url) > URL_MAX:
            cambios["audio_url"] = None
            limites.append(Limite("url_cierre", f"{len(nota.audio_url)}>{URL_MAX}"))
    fotos: list[str] = []
    for url in nota.fotos:
        if len(url) > URL_MAX:
            limites.append(Limite("url_foto", f"{len(url)}>{URL_MAX}"))
            continue
        fotos.append(url)
    if len(fotos) > FOTOS_MAX_POR_NOTA:
        limites.append(Limite("fotos_cierre", f"{len(fotos)}>{FOTOS_MAX_POR_NOTA}"))
        fotos = fotos[:FOTOS_MAX_POR_NOTA]
    if fotos != nota.fotos:
        cambios["fotos"] = fotos
    if not cambios:
        return nota, limites
    return nota.model_copy(update=cambios), limites


def limitar_respuesta(
    respuesta: RespuestaOperador,
) -> tuple[RespuestaOperador, list[Limite]]:
    cambios: dict[str, Any] = {}
    limites: list[Limite] = []
    if len(respuesta.id) > ID_MAX:
        cambios["id"] = limitar_identificador(respuesta.id)
        limites.append(Limite("id_respuesta", f"{len(respuesta.id)}>{ID_MAX}"))
    if len(respuesta.mensaje_id) > ID_MAX:
        cambios["mensaje_id"] = limitar_identificador(respuesta.mensaje_id)
        limites.append(Limite("id_mensaje", f"{len(respuesta.mensaje_id)}>{ID_MAX}"))
    texto, recortado = recortar_texto(respuesta.texto, RESPUESTA_TEXTO_MAX)
    if recortado:
        cambios["texto"] = texto
        limites.append(
            Limite("texto_respuesta", f"{len(respuesta.texto)}>{RESPUESTA_TEXTO_MAX}")
        )
    if len(respuesta.operador) > OPERADOR_MAX:
        cambios["operador"] = respuesta.operador[:OPERADOR_MAX]
        limites.append(Limite("operador", f"{len(respuesta.operador)}>{OPERADOR_MAX}"))
    if respuesta.audio_url:
        if len(respuesta.audio_url) > URL_MAX:
            cambios["audio_url"] = None
            limites.append(Limite("url_respuesta", f"{len(respuesta.audio_url)}>{URL_MAX}"))
    if not cambios:
        return respuesta, limites
    return respuesta.model_copy(update=cambios), limites


def limitar_items(items: Sequence[ItemParte]) -> tuple[list[ItemParte], list[Limite]]:
    limites: list[Limite] = []
    salida: list[ItemParte] = []
    for indice, item in enumerate(items):
        if indice >= ITEMS_MAX:
            break
        for campo in ("tag", "variable", "unidad"):
            valor = getattr(item, campo)
            if valor is not None and len(valor) > ID_MAX:
                item = replace(item, **{campo: valor[:ID_MAX]})
                limites.append(
                    Limite(
                        f"id_item_{campo}",
                        f"item={indice}:{len(valor)}>{ID_MAX}",
                    )
                )
        if item.foto and len(item.foto) > URL_MAX:
            item = replace(item, foto=None)
            limites.append(
                Limite("url_foto_item", f"item={indice}:{len(item.foto or '')}>{URL_MAX}")
            )
        observacion = item.observacion
        if observacion is not None and len(observacion) > OBSERVACION_MAX:
            item = replace(item, observacion=observacion[:OBSERVACION_MAX])
            limites.append(
                Limite(
                    "observacion",
                    f"item={indice}:{len(observacion)}>{OBSERVACION_MAX}",
                )
            )
        salida.append(item)
    if len(items) > ITEMS_MAX:
        limites.append(
            Limite(
                "items_por_nota",
                f"{len(items)}>{ITEMS_MAX}",
                {"cantidad": len(items), "maximo": ITEMS_MAX},
            )
        )
    return salida, limites


def _texto_limite(limites: Iterable[Limite]) -> str:
    motivos = ", ".join(limite.motivo for limite in limites)
    return (
        f"Se aplicaron límites de entrada ({motivos}). "
        "La nota y la alerta de seguridad siguen procesándose."
    )


def avisar_limites(
    publicar: Callable[[str, Any], None] | None,
    registro: Any,
    *,
    nota_id: str,
    limites: Sequence[Limite],
    ts: datetime | None = None,
    publicar_tablet: bool = True,
) -> None:
    if not limites:
        return
    try:
        from .metricas import METRICAS

        cuotas = [
            limite
            for limite in limites
            if limite.motivo.startswith("cuota_")
            or limite.motivo in {"sin_presupuesto", "CUOTA_TOTAL", "CUOTA_FANOUT"}
        ]
        if cuotas:
            METRICAS.registrar_cuota_excedida(len(cuotas))
    except Exception:
        pass
    nota_id = limitar_identificador(nota_id)
    if publicar is not None and publicar_tablet:
        motivo = ":".join(sorted(limite.motivo for limite in limites))
        mensaje = MensajeTablet(
            id=str(
                uuid.uuid5(
                    NAMESPACE,
                    f"pia3:limite:{nota_id}:{motivo}",
                )
            ),
            ts=ts or datetime.now(timezone.utc),
            nota_ids=[nota_id],
            texto=_texto_limite(limites),
            pantalla=None,
            espera_respuesta=False,
        )
        try:
            publicar(Topicos.TABLET, mensaje)
        except Exception:
            log.exception("no se pudo avisar el límite de entrada de %s", nota_id)
    registrar_directo(
        registro,
        correlation_id=nota_id,
        paso=PASO_LIMITE,
        modelo=MODELO_CONTROL,
        argumentos={
            "motivos": [limite.motivo for limite in limites],
            "detalles": [limite.detalle for limite in limites],
            "meta": [limite.meta for limite in limites],
        },
    )


def avisar_limite(
    publicar: Callable[[str, Any], None] | None,
    registro: Any,
    *,
    nota_id: str,
    motivo: str,
    detalle: str,
    meta: dict[str, Any] | None = None,
    ts: datetime | None = None,
    publicar_tablet: bool = True,
) -> None:
    avisar_limites(
        publicar,
        registro,
        nota_id=nota_id,
        limites=[Limite(motivo, detalle, meta or {})],
        ts=ts,
        publicar_tablet=publicar_tablet,
    )
