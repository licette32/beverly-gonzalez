import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from paho.mqtt import client as mqtt
from paho.mqtt.enums import CallbackAPIVersion
from planta_contrato import (
    EstadoEnergia,
    LecturaSensor,
    NotaCierre,
    NotaRecorrida,
    RespuestaOperador,
    Topicos,
)
from pydantic import BaseModel, ValidationError

from .config import MQTT_MAX_PAYLOAD_BYTES
from .repositorio_decisiones import (
    MODELO_CONTROL,
    RegistroDecisiones,
    registrar_directo,
)

log = logging.getLogger(__name__)

MODELOS = {
    Topicos.RECORRIDAS: NotaRecorrida,
    Topicos.CIERRES: NotaCierre,
    Topicos.ENERGIA: EstadoEnergia,
    Topicos.RESPUESTAS: RespuestaOperador,
}


class ClienteMQTT:
    def __init__(
        self,
        host: str,
        port: int,
        sistema: str,
        *,
        max_payload_bytes: int = MQTT_MAX_PAYLOAD_BYTES,
        registro: RegistroDecisiones | None = None,
    ):
        self._host = host
        self._port = port
        self._max_payload_bytes = max_payload_bytes
        self._registro = registro
        self.descartes_payload = 0
        self._mensajes_vistos: set[str] = set()
        self._mensajes_vistos_orden: list[str] = []
        self._mensajes_lock = threading.RLock()
        self._max_mensajes_vistos = 10000
        self._client = mqtt.Client(
            CallbackAPIVersion.VERSION2,
            client_id=f"{sistema}-{uuid.uuid4().hex[:8]}",
        )
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message
        self.al_recibir_nota: Callable[[NotaRecorrida], None] | None = None
        self.al_recibir_cierre: Callable[[NotaCierre], None] | None = None
        self.al_recibir_respuesta: Callable[[RespuestaOperador], None] | None = None
        self.al_recibir_sensor: Callable[[LecturaSensor], None] | None = None

    def conectar(self, intentos: int = 30, espera_s: float = 2.0) -> None:
        for intento in range(1, intentos + 1):
            try:
                self._client.connect(self._host, self._port, keepalive=60)
                self._client.loop_start()
                log.info("conectado a MQTT %s:%s", self._host, self._port)
                return
            except OSError:
                log.warning("MQTT no disponible (%s/%s)", intento, intentos)
                time.sleep(espera_s)
        raise RuntimeError(f"No se pudo conectar a MQTT {self._host}:{self._port}")

    def suscribir(self, topicos: list[str]) -> None:
        for topico in topicos:
            self._client.subscribe(topico, qos=1)
            log.info("suscrito a %s", topico)

    def publicar(self, topico: str, modelo: BaseModel) -> None:
        valido = type(modelo).model_validate(modelo.model_dump(mode="json"))
        payload = json.dumps(valido.model_dump(mode="json"), ensure_ascii=False)
        info = self._client.publish(topico, payload, qos=1, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"falló la publicación en {topico}: {info.rc}")

    def cerrar(self) -> None:
        self._client.loop_stop()
        self._client.disconnect()

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code != 0:
            log.error("conexión MQTT rechazada: %s", reason_code)
            return
        log.info("conexión MQTT establecida")

    def _descartar(
        self,
        topico: str,
        paso: str,
        motivo: str,
        *,
        identificador: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        try:
            from .metricas import METRICAS

            METRICAS.registrar_mensaje_descartado()
            if paso in {"limite_payload", "cuota_payload"}:
                METRICAS.registrar_cuota_excedida()
            METRICAS.registrar_error() if paso == "mensaje_malformado" else None
        except Exception:
            pass
        try:
            registrar_directo(
                self._registro,
                correlation_id=f"mqtt:{topico}",
                paso=paso,
                modelo=MODELO_CONTROL,
                argumentos={
                    "topico": topico,
                    "motivo": motivo[:200],
                    "id": identificador[:128],
                    **(extra or {}),
                },
            )
        except Exception:
            pass
        if paso == "mensaje_malformado":
            log.error("mensaje inválido en %s paso=%s motivo=%s", topico, paso, motivo[:200])
        else:
            log.warning("mensaje descartado en %s paso=%s motivo=%s", topico, paso, motivo[:200])

    @staticmethod
    def _clave_mensaje(topico: str, datos: Any) -> str | None:
        try:
            if topico == Topicos.RECORRIDAS and isinstance(datos, NotaRecorrida):
                return f"recorrida:{datos.id}"
            if topico == Topicos.CIERRES and isinstance(datos, NotaCierre):
                return f"cierre:{datos.id}"
            if topico == Topicos.RESPUESTAS and isinstance(datos, RespuestaOperador):
                return f"respuesta:{datos.id}"
            if topico == Topicos.ENERGIA and isinstance(datos, EstadoEnergia):
                return None
            if isinstance(datos, LecturaSensor):
                return (
                    f"sensor:{datos.tag}:{datos.variable}:"
                    f"{datos.ts.isoformat()}"
                )
        except Exception:
            return None
        return None

    def _repetido(self, clave: str | None) -> bool:
        if not clave:
            return False
        with self._mensajes_lock:
            return clave in self._mensajes_vistos

    def _marcar_visto(self, clave: str | None) -> None:
        if not clave:
            return
        with self._mensajes_lock:
            if clave in self._mensajes_vistos:
                return
            self._mensajes_vistos.add(clave)
            self._mensajes_vistos_orden.append(clave)
            while len(self._mensajes_vistos_orden) > self._max_mensajes_vistos:
                viejo = self._mensajes_vistos_orden.pop(0)
                self._mensajes_vistos.discard(viejo)

    def _on_message(self, client, userdata, msg) -> None:
        if len(msg.payload) > self._max_payload_bytes:
            self.descartes_payload += 1
            self._descartar(
                msg.topic,
                "limite_payload",
                f"{len(msg.payload)}>{self._max_payload_bytes}",
                extra={
                    "bytes": len(msg.payload),
                    "maximo": self._max_payload_bytes,
                },
            )
            return
        if msg.topic.startswith("planta/sensores/"):
            modelo = LecturaSensor
        else:
            modelo = MODELOS.get(msg.topic)
        if modelo is None:
            return
        clave_mensaje = self._clave_mensaje(msg.topic, None)
        try:
            datos = modelo.model_validate_json(msg.payload)
        except (ValidationError, ValueError, TypeError) as exc:
            self._descartar(
                msg.topic,
                "mensaje_malformado",
                type(exc).__name__,
            )
            return
        clave_mensaje = self._clave_mensaje(msg.topic, datos)
        if self._repetido(clave_mensaje):
            self._descartar(
                msg.topic,
                "mensaje_duplicado",
                clave_mensaje or "",
                identificador=clave_mensaje or "",
            )
            return
        if msg.topic.startswith("planta/sensores/"):
            if self.al_recibir_sensor is not None:
                try:
                    self.al_recibir_sensor(datos)
                except Exception:
                    log.exception("no se pudo registrar la lectura de sensor")
                    return
            self._marcar_visto(clave_mensaje)
            return
        log.info("mensaje válido en %s", msg.topic)
        if msg.topic == Topicos.RECORRIDAS:
            if self.al_recibir_nota is not None:
                try:
                    self.al_recibir_nota(datos)
                except Exception:
                    log.exception("no se pudo encolar la nota")
                    return
            self._marcar_visto(clave_mensaje)
        elif msg.topic == Topicos.CIERRES:
            if self.al_recibir_cierre is not None:
                try:
                    self.al_recibir_cierre(datos)
                except Exception:
                    log.exception("no se pudo encolar el cierre")
                    return
            self._marcar_visto(clave_mensaje)
        elif msg.topic == Topicos.RESPUESTAS:
            if self.al_recibir_respuesta is not None:
                try:
                    self.al_recibir_respuesta(datos)
                except Exception:
                    log.exception("no se pudo encolar la respuesta")
                    return
            self._marcar_visto(clave_mensaje)
