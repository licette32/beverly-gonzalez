import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request

from planta_contrato import Topicos

from .anomalias import ParametrosDeteccion
from .anomalias_recientes import AlmacenAnomalias
from .catalogo import CatalogoPlanta
from .cierres import ManejadorCierres, WorkerCierres
from .config import (
    AGENTE_GRAFO,
    ENLACE_SONDA_INTERVALO_S,
    ENLACE_SONDA_TIMEOUT_S,
    ENLACE_SONDA_URL,
    HEARTBEAT_S,
    INDEXAR_PG_AL_ARRANCAR,
    METRICAS_RESUMEN_HABILITADO,
    METRICAS_RESUMEN_INTERVALO_S,
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_COSTO_USD_POR_MTOK_ENTRADA,
    LLM_COSTO_USD_POR_MTOK_SALIDA,
    LLM_HABILITADO,
    LLM_MODELO,
    LLM_TIMEOUT_S,
    LOG_LEVEL,
    MQTT_HOST,
    MQTT_PORT,
    PLANTA_BASE_URL,
    POSTGRES_DSN,
    SENSORES_ANOMALIA_MINIMO,
    SENSORES_ANOMALIA_SPAN_MIN,
    SENSORES_ANOMALIA_VENTANA_MIN,
    SENSORES_HORIZONTE_HORAS,
    SENSORES_MAX_LECTURAS,
    SISTEMA,
    VISION_API_KEY,
    VISION_BASE_URL,
    VISION_HABILITADO,
    VISION_MODELO,
    VISION_TIMEOUT_S,
)
from .coordinador import CoordinadorPartes
from .eventos_sensores import WorkerSensores
from .heartbeat import (
    RUTA_COLA_SALIDA,
    ColaPendientes,
    EntradaSalida,
    Latido,
    SondaEnlace,
)
from .drenaje import DespachadorDrenaje
from .sugerencias import Sugerencias
from .llm import AnalizadorLLM
from .mqtt import ClienteMQTT
from .ordenes_worker import WorkerOrdenes
from .repositorio import crear_repositorio
from .repositorio_cierres import RepositorioCierresPostgres
from .repositorio_decisiones import RepositorioDecisionesPostgres
from .repositorio_ordenes import RepositorioOrdenesPostgres
from .sensores import VentanaSensores
from .fotos import RUTA_COLA_FOTOS, ColaFotosPersistida
from .transcripcion import Transcriptor
from .vision import AnalizadorVisionOllama
from .worker import WorkerNotas

TOPICOS = [
    Topicos.RECORRIDAS,
    Topicos.CIERRES,
    Topicos.ENERGIA,
    Topicos.RESPUESTAS,
    "planta/sensores/+/+",
]


def _avisar_modelo_llm_disponible() -> bool:
    if not LLM_HABILITADO:
        return True
    modelo = LLM_MODELO
    url_tags = f"{LLM_BASE_URL.rstrip('/')}/api/tags"
    log = logging.getLogger(__name__)
    try:
        peticion = urllib.request.Request(url_tags, method="GET")
        with urllib.request.urlopen(peticion, timeout=2) as respuesta:
            datos = json.load(respuesta)
        modelos = datos.get("models") if isinstance(datos, dict) else None
        nombres: set[str] = set()
        for item in modelos or []:
            if not isinstance(item, dict):
                continue
            nombres.add(str(item.get("name") or ""))
            nombres.add(str(item.get("model") or ""))
        nombres.discard("")
        if modelo in nombres:
            return True
    except Exception as exc:
        log.warning(
            "no se pudo verificar LLM_MODELO=%s en GET %s (%s); "
            "revisar `docker compose exec ollama ollama list`. "
            "El modelo efectivo es el de `docker compose exec ollama ollama list`; "
            "LLM_MODELO debe coincidir con un modelo ya presente",
            modelo,
            url_tags,
            type(exc).__name__,
        )
        return False
    log.warning(
        "LLM_HABILITADO=true pero LLM_MODELO=%s no figura en GET %s; "
        "revisar `docker compose exec ollama ollama list`. "
        "El modelo efectivo es el de `docker compose exec ollama ollama list`; "
        "LLM_MODELO debe coincidir con un modelo ya presente",
        modelo,
        url_tags,
    )
    return False


def _lanzar_aviso_modelo_llm() -> None:
    if not LLM_HABILITADO:
        return
    hilo = threading.Thread(
        target=_avisar_modelo_llm_disponible,
        name="llm-model-check",
        daemon=True,
    )
    hilo.start()


def _lanzar_precalentamiento_ollama(analizador_llm: AnalizadorLLM) -> None:
    """Precalienta Ollama en segundo plano (nivel 1 local); nunca bloquea."""
    try:
        from .llm import precalentar_ollama

        precalentar_ollama(analizador_llm)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "no se pudo iniciar el precalentamiento de Ollama: %s",
            type(exc).__name__,
        )


def _precalentar_grafo(analizador_llm: AnalizadorLLM) -> None:
    if not (LLM_HABILITADO and AGENTE_GRAFO):
        return
    try:
        from .llm_grafo import precalentar_grafo

        precalentar_grafo(analizador_llm)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "no se pudo precalentar grafo LangGraph; se intentará sin checkpoint/cache: %s",
            type(exc).__name__,
        )


def _lanzar_indexado() -> None:
    """Lanza el indexado como proceso separado; si falla, loguea y sigue."""
    try:
        cmd = [sys.executable, "-m", "sistema.indexar"]
        log = logging.getLogger(__name__)
        log.info("Lanzando indexado pgvector: %s", " ".join(cmd))
        proc = subprocess.Popen(
            cmd,
            stdout=log.handlers[0].stream if log.handlers else sys.stdout,
            stderr=sys.stderr,
            preexec_fn=lambda: os.nice(19),
        )
        log.info("Indexado lanzado en PID %d (continuarÃ© sin esperar)", proc.pid)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "No se pudo lanzar el indexado: %s", exc
        )


def main() -> None:
    from .logs import configurar_logging

    from .config import LOG_FORMAT

    configurar_logging(LOG_LEVEL, LOG_FORMAT)

    transcriptor = Transcriptor()
    repositorio = crear_repositorio(POSTGRES_DSN)
    repositorio_ordenes = (
        RepositorioOrdenesPostgres(POSTGRES_DSN) if POSTGRES_DSN else None
    )
    repositorio_cierres = (
        RepositorioCierresPostgres(POSTGRES_DSN) if POSTGRES_DSN else None
    )
    registro_decisiones = (
        RepositorioDecisionesPostgres(POSTGRES_DSN) if POSTGRES_DSN else None
    )
    cliente = ClienteMQTT(
        MQTT_HOST,
        MQTT_PORT,
        SISTEMA,
        registro=registro_decisiones,
    )
    almacen_anomalias = AlmacenAnomalias()
    cola_fotos = ColaFotosPersistida(ruta=RUTA_COLA_FOTOS)

    def _drenar(entrada: EntradaSalida) -> None:
        # Despacho por tipo; el drenado corre en el hilo de drenaje aparte.
        despachador.despachar(entrada)

    def _al_cambio(arriba: bool) -> None:
        # No drenar en el hilo de SondaEnlace: disparar el hilo de drenaje aparte.
        cola_pendientes.actualizar_enlace(arriba, drenar=False)
        if arriba:
            despachador.recuperar()

    # `drenar=` conecta el despachador por tipo (analisis/foto/fotos/evento/orden);
    # `_drenar` resuelve `despachador` al llamarse, después de construirlo.
    cola_pendientes = ColaPendientes(ruta=RUTA_COLA_SALIDA, drenar=_drenar)

    sonda_enlace = SondaEnlace(
        url=ENLACE_SONDA_URL,
        timeout_s=ENLACE_SONDA_TIMEOUT_S,
        intervalo_s=ENLACE_SONDA_INTERVALO_S,
        al_cambio=_al_cambio,
        registro=registro_decisiones,
    )
    analizador_vision = AnalizadorVisionOllama(
        habilitado=VISION_HABILITADO,
        base_url=VISION_BASE_URL,
        api_key=VISION_API_KEY,
        modelo=VISION_MODELO,
        timeout_s=VISION_TIMEOUT_S,
        enlace_ok=lambda: sonda_enlace.arriba,
        pendientes=cola_pendientes,
        registro=registro_decisiones,
    )
    sugerencias = Sugerencias(ruta=RUTA_COLA_SALIDA)
    analizador = AnalizadorLLM(
        habilitado=LLM_HABILITADO,
        base_url=LLM_BASE_URL,
        api_key=LLM_API_KEY,
        modelo=LLM_MODELO,
        timeout_s=LLM_TIMEOUT_S,
        costo_entrada=LLM_COSTO_USD_POR_MTOK_ENTRADA,
        costo_salida=LLM_COSTO_USD_POR_MTOK_SALIDA,
        enlace_ok=lambda: sonda_enlace.arriba,
        pendientes=cola_pendientes,
        registro=registro_decisiones,
        sugerencias=sugerencias,
    )
    _lanzar_precalentamiento_ollama(analizador)

    def pendientes_totales() -> int:
        return repositorio.pendientes_sincronizar() + cola_pendientes.cantidad()

    worker_ordenes = (
        WorkerOrdenes(
            cliente.publicar,
            repositorio_ordenes,
            registro=registro_decisiones,
            analizador=analizador,
        )
        if repositorio_ordenes is not None
        else None
    )
    worker_cierres = (
        WorkerCierres(
            repositorio_cierres,
            repositorio_ordenes,
            transcriptor,
            publicador=cliente.publicar,
            registro=registro_decisiones,
        )
        if repositorio_cierres is not None and repositorio_ordenes is not None
        else None
    )
    encolar_orden = worker_ordenes.encolar if worker_ordenes is not None else None
    encolar_orden_sin_llm = (
        worker_ordenes.encolar_sin_llm if worker_ordenes is not None else None
    )
    if worker_ordenes is None:
        logging.getLogger(__name__).warning(
            "sin repositorio de órdenes: no se generan órdenes automáticas"
        )
    cierres_worker_no_arranco = False
    if worker_cierres is None:
        logging.getLogger(__name__).warning(
            "sin repositorio de cierres: los cierres no se procesan"
        )
    catalogo = CatalogoPlanta()
    coordinador = CoordinadorPartes(
        cliente,
        repositorio,
        catalogo,
        repositorio_ordenes=repositorio_ordenes,
        almacen_anomalias=almacen_anomalias,
        encolar_orden=encolar_orden,
        encolar_orden_sin_llm=encolar_orden_sin_llm,
        pendientes=cola_pendientes,
        registro=registro_decisiones,
        analizador_vision=analizador_vision,
        cola_fotos=cola_fotos,
    )
    despachador = DespachadorDrenaje(
        cola_salida=cola_pendientes,
        analizador_llm=analizador,
        analizador_vision=analizador_vision,
        cola_fotos=cola_fotos,
        sugerencias=sugerencias,
        registro=registro_decisiones,
        llm_habilitado=LLM_HABILITADO,
        al_dano_estructural=coordinador.publicar_revision_foto_pendiente,
    )
    worker = WorkerNotas(
        cliente,
        transcriptor,
        coordinador,
        registro=registro_decisiones,
    )
    ventana_sensores = VentanaSensores(
        SENSORES_HORIZONTE_HORAS, SENSORES_MAX_LECTURAS
    )
    worker_sensores = WorkerSensores(
        cliente,
        ventana_sensores,
        catalogo.limites,
        ParametrosDeteccion(
            SENSORES_ANOMALIA_VENTANA_MIN,
            SENSORES_ANOMALIA_MINIMO,
            SENSORES_ANOMALIA_SPAN_MIN,
        ),
        almacen_anomalias=almacen_anomalias,
        encolar_orden=encolar_orden,
        pendientes=cola_pendientes,
        unidades=catalogo.unidades,
        registro=registro_decisiones,
    )
    cliente.al_recibir_nota = worker.encolar
    cliente.al_recibir_respuesta = coordinador.encolar_respuesta
    cliente.al_recibir_sensor = worker_sensores.encolar

    # Primero se reciben y descargan las notas y el latido queda vivo; la
    # transcripción espera a que el modelo esté listo. Así no se pierde una nota
    # si la carga tarda. Postgres se conecta después, en segundo plano.
    cliente.conectar()
    if worker_cierres is not None:
        try:
            worker_cierres.start()
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "No se pudo iniciar el worker de cierres: %s", exc
            )
            cliente.al_recibir_cierre = None
            worker_cierres.detener()
            worker_cierres = None
            cierres_worker_no_arranco = True
        else:
            cliente.al_recibir_cierre = ManejadorCierres(
                repositorio_ordenes,
                cliente.publicar,
            repositorio_cierres,
            worker_cierres.encolar,
            registro=registro_decisiones,
        )

    if cierres_worker_no_arranco:
        logging.getLogger(__name__).warning(
            "los cierres no se procesan porque el worker no arrancó"
        )
    # Sondeo inicial síncrono: fija enlace_ok real antes de drenar y de procesar.
    sonda_enlace.probar()
    sonda_enlace.start()
    # Cola de salida persistida: tras un reinicio se drena en orden lo pendiente.
    if sonda_enlace.arriba:
        despachador.disparar()
    if worker_ordenes is not None:
        worker_ordenes.start()
    if repositorio_ordenes is None:
        logging.getLogger(__name__).warning(
            "sin repositorio de órdenes tras los reintentos: no se reanudan pendientes"
        )
    else:
        coordinador.reanudar_pendientes()
    worker.start()
    worker_sensores.start()
    coordinador.iniciar()
    cliente.suscribir(TOPICOS)
    latido = Latido(
        cliente,
        SISTEMA,
        HEARTBEAT_S,
        pendientes=pendientes_totales,
        enlace_ok=lambda: sonda_enlace.arriba,
        resumen_habilitado=METRICAS_RESUMEN_HABILITADO,
        resumen_intervalo_s=METRICAS_RESUMEN_INTERVALO_S,
    )
    latido.start()

    try:
        repositorio.iniciar()
        _lanzar_aviso_modelo_llm()
        _precalentar_grafo(analizador)
        _lanzar_indexado()
        catalogo.refrescar()
        transcriptor.precargar()
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        sonda_enlace.detener()
        sonda_enlace.join(timeout=2)
        latido.detener()
        latido.join(timeout=2)
        worker_sensores.detener()
        worker_sensores.join(timeout=2)
        coordinador.detener()
        repositorio.detener()
        worker.detener()
        worker.join(timeout=35)
        if worker_ordenes is not None:
            worker_ordenes.detener()
            worker_ordenes.join(timeout=2)
        if worker_cierres is not None:
            worker_cierres.detener()
            worker_cierres.join(timeout=2)
        cliente.cerrar()
        despachador.detener()
        despachador.esperar(timeout_s=2)
        cola_fotos.cerrar()
        sugerencias.cerrar()


if __name__ == "__main__":
    main()
