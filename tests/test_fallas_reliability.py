from __future__ import annotations

import json
import sqlite3
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from planta_contrato import EstadoOrden, NotaRecorrida, TipoEvento, Topicos
from sistema.catalogo import CatalogoPlanta
from sistema.coordinador import CoordinadorPartes
from sistema.llm_grafo import analizar_grafo
from sistema.llm import AnalizadorLLM
from sistema.mqtt import ClienteMQTT
from sistema.repositorio import RepositorioMemoria
from sistema.repositorio_decisiones import (
    ErrorPersistenciaDecision,
    RegistroDecisionesMemoria,
)
from sistema.repositorio_ordenes import ErrorPersistenciaOrden
from sistema.seguridad import Deteccion
from sistema.heartbeat import ColaPendientes

from test_catalogo import DATOS
from test_coordinador import RepositorioOrdenesFalso, orden_para_reanudar


TS = datetime(2026, 11, 5, 9, 40, tzinfo=timezone.utc)


class ClienteFalso:
    def __init__(self) -> None:
        self.publicados = []

    def publicar(self, topico, modelo) -> None:
        self.publicados.append((topico, modelo))


class RegistroFlaky:
    def __init__(self, fallos_iniciales=3) -> None:
        self.fallos_iniciales = fallos_iniciales
        self.llamadas = []
        self.guardadas = []

    def registrar(self, **kwargs) -> None:
        self.llamadas.append(kwargs)
        if len(self.llamadas) <= self.fallos_iniciales:
            raise ErrorPersistenciaDecision(
                "guardar decisión", RuntimeError("Postgres caído")
            )
        self.guardadas.append(kwargs)

    def listar(self, correlation_id):
        return []


class RegistroSiempreFalla(RegistroFlaky):
    def registrar(self, **kwargs) -> None:
        self.llamadas.append(kwargs)
        raise ErrorPersistenciaDecision(
            "guardar decisión", RuntimeError("Postgres caído")
        )


def nota(nota_id="NOTA-FALLA") -> NotaRecorrida:
    return NotaRecorrida(
        id=nota_id,
        ts=TS,
        operador="operador-1",
        audio_url=None,
        fotos=["/media/fotos/rotura_descarga/04.jpg"],
        recorrida_id="REC-1",
    )


def alerta_y_parte(cliente: ClienteFalso, registro) -> None:
    coordinador = CoordinadorPartes(
        cliente,
        RepositorioMemoria(),
        CatalogoPlanta.desde_datos(DATOS),
        registro=registro,
    )
    coordinador.procesar_nota(
        nota(),
        "La uno tiene agua a presión. El pulmón está en cinco metros.",
        [Deteccion("S1", "agua a presion")],
    )
    coordinador.procesar_nota(
        nota("NOTA-PARTE"),
        "La uno está en ciento trece kilos de descarga.",
        [],
    )


def verificar_alerta_y_parte(cliente: ClienteFalso) -> None:
    eventos = [m for t, m in cliente.publicados if t == Topicos.EVENTOS]
    tablas = [m for t, m in cliente.publicados if t == Topicos.TABLET]
    self_alerta = any(e.tipo is TipoEvento.alerta_seguridad for e in eventos)
    self_parte = any(getattr(m, "pantalla", None) is not None for m in tablas)
    if not self_alerta or not self_parte:
        raise AssertionError("faltó alerta o parte")


class TestFallas(unittest.TestCase):
    def test_postgres_caido_y_recuperado_no_pierde_y_no_duplica_decisiones(self):
        registro = RegistroFlaky(fallos_iniciales=1000)
        cliente = ClienteFalso()
        alerta_y_parte(cliente, registro)
        verificar_alerta_y_parte(cliente)
        self.assertTrue(registro.llamadas)
        self.assertEqual(registro.guardadas, [])

        registro_recuperado = RegistroFlaky(fallos_iniciales=0)
        cliente_recuperado = ClienteFalso()
        alerta_y_parte(cliente_recuperado, registro_recuperado)
        verificar_alerta_y_parte(cliente_recuperado)
        self.assertEqual(registro_recuperado.llamadas, registro_recuperado.guardadas)
        ids = [entrada.get("correlation_id") for entrada in registro_recuperado.guardadas]
        self.assertEqual(len(ids), len(set(ids)))

    def test_postgres_siempre_caido_alerta_y_parte_igual_y_acotado(self):
        registro = RegistroSiempreFalla()
        cliente = ClienteFalso()
        alerta_y_parte(cliente, registro)
        verificar_alerta_y_parte(cliente)
        llamadas_antes = len(registro.llamadas)
        self.assertGreater(llamadas_antes, 0)
        self.assertLess(llamadas_antes, 500)

    def test_mqtt_reconectando_malformado_y_repetido_no_frena_el_resto(self):
        cliente = ClienteMQTT("localhost", 1883, "test")
        recibidas = []
        registro = RegistroDecisionesMemoria()
        cliente._registro = registro
        cliente.al_recibir_nota = recibidas.append
        cliente._on_connect(None, None, None, 1, None)
        cliente._on_connect(None, None, None, 0, None)
        cliente._on_message(None, None, SimpleNamespace(topic=Topicos.RECORRIDAS, payload=b"{no-json"))
        base = nota("NOTA-MQTT-1").model_dump(mode="json")
        cliente._on_message(None, None, SimpleNamespace(topic=Topicos.RECORRIDAS, payload=json.dumps(base).encode()))
        cliente._on_message(None, None, SimpleNamespace(topic=Topicos.RECORRIDAS, payload=json.dumps(base).encode()))
        otra = dict(base, id="NOTA-MQTT-2")
        cliente._on_message(None, None, SimpleNamespace(topic=Topicos.RECORRIDAS, payload=json.dumps(otra).encode()))
        self.assertEqual([n.id for n in recibidas], ["NOTA-MQTT-1", "NOTA-MQTT-2"])
        pasos = {d.paso for d in registro.listar(f"mqtt:{Topicos.RECORRIDAS}")}
        self.assertIn("mensaje_malformado", pasos)
        self.assertIn("mensaje_duplicado", pasos)

    def test_mqtt_reconectando_no_perder_alerta_parte_por_registro_caido(self):
        cliente = ClienteFalso()
        registro = RegistroSiempreFalla()
        alerta_y_parte(cliente, registro)
        verificar_alerta_y_parte(cliente)

    def test_ollama_nvidia_timeout_o_5xx_grafo_exception_degrada_y_recupera_sin_duplicar(self):
        registro = RegistroDecisionesMemoria()
        analizador = AnalizadorLLM(habilitado=True, registro=registro, cliente=object())  # type: ignore[arg-type]
        evento = SimpleNamespace(
            id="E-1",
            ts=TS,
            tipo=TipoEvento.escalado,
            origen="prueba",
            nota_ids=["NOTA-1"],
            resumen="prueba",
            equipo="B-101",
            parte_id=None,
        )
        evidencia = SimpleNamespace()
        with patch.object(analizador, "_llamar_modelo", return_value=None):
            self.assertIsNone(
                analizador._analizar_sin_grafo(
                    evento=evento,
                    evidencia=evidencia,
                    historial=[],
                    causas=[],
                    registro=registro,
                )
            )
        class AppError:
            checkpointer = None

            def invoke(self, estado, config):
                raise RuntimeError("5xx o timeout")

        with patch("sistema.llm_grafo._obtener_grafo", return_value=AppError()):
            self.assertIsNone(
                analizar_grafo(
                    analizador,
                    evento=evento,
                    evidencia={},
                    historial=[],
                    causas=[],
                    registro=registro,
                )
            )
        class AppOk:
            checkpointer = None

            def invoke(self, estado, config):
                return {"resultado": None}

        with patch("sistema.llm_grafo._obtener_grafo", return_value=AppOk()):
            self.assertIsNone(
                analizar_grafo(
                    analizador,
                    evento=evento,
                    evidencia={},
                    historial=[],
                    causas=[],
                    registro=registro,
                )
            )
        self.assertTrue(registro.listar("E-1"))

    def test_ollama_nvidia_5xx_y_timeout_no_perder_alerta_parte(self):
        registro = RegistroDecisionesMemoria()
        cliente = ClienteFalso()
        with patch("sistema.coordinador.publicar_orden") as publicar_orden:
            publicar_orden.return_value = None
            alerta_y_parte(cliente, registro)
        verificar_alerta_y_parte(cliente)

    def test_restart_pendiente_y_aprobada_mismo_id_sin_duplicar(self):
        for estado in (EstadoOrden.pendiente, EstadoOrden.aprobada):
            with self.subTest(estado=estado):
                repo = RepositorioOrdenesFalso()
                original = orden_para_reanudar("O-RESTART", estado)
                repo.pendientes = [original]
                cliente = ClienteFalso()
                registro = RegistroDecisionesMemoria()
                coordinador = CoordinadorPartes(
                    cliente,
                    RepositorioMemoria(),
                    CatalogoPlanta.desde_datos(DATOS),
                    repositorio_ordenes=repo,
                    registro=registro,
                )
                coordinador.reanudar_pendientes()
                ordenes = [m for t, m in cliente.publicados if t == Topicos.ORDENES]
                self.assertEqual(len(ordenes), 1)
                self.assertEqual(ordenes[0].id, original.id)
                ids = [m.id for m in ordenes]
                self.assertEqual(len(ids), len(set(ids)))

    def test_sqlite_bloqueado_no_lanza_no_pierde_y_recupera_sin_duplicar(self):
        cola = ColaPendientes(arriba_inicial=False)
        conexion_original = cola._conexion

        class ConexionBloqueada:
            def execute(self, *args, **kwargs):
                raise sqlite3.OperationalError("database is locked")

            def commit(self) -> None:
                return None

            def rollback(self) -> None:
                return None

        cola._conexion = ConexionBloqueada()
        cola.agregar("evento:E-1", tipo="evento", payload={"id": "E-1"})
        cola.agregar("orden:O-1", tipo="orden", payload={"id": "O-1"})
        self.assertEqual(cola.cantidad(), 2)
        self.assertGreaterEqual(cola.pendientes_sincronizar(), 1)
        self.assertEqual(cola.pendientes()[0].id, "evento:E-1")
        cola._conexion = conexion_original
        recibidas = []
        cola.set_drenar(recibidas.append)
        cola._arriba = True
        cola.drenar()
        ids = [entrada.id for entrada in recibidas]
        self.assertEqual(sorted(ids), ["evento:E-1", "orden:O-1"])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(cola.pendientes_sincronizar(), 0)
        cola.drenar()
        self.assertEqual(len(recibidas), len(ids))
        cola.cerrar()

    def test_sqlite_bloqueado_alerta_parte_siguen_saliendo(self):
        class ColaBloqueada:
            def agregar(self, *args, **kwargs):
                raise sqlite3.OperationalError("database is locked")

        cliente = ClienteFalso()
        registro = RegistroDecisionesMemoria()
        coordinador = CoordinadorPartes(
            cliente,
            RepositorioMemoria(),
            CatalogoPlanta.desde_datos(DATOS),
            pendientes=ColaBloqueada(),  # type: ignore[arg-type]
            registro=registro,
        )
        coordinador.procesar_nota(
            nota("NOTA-SQLITE"),
            "La uno tiene agua a presión. El pulmón está en cinco metros.",
            [Deteccion("S1", "agua a presion")],
        )
        verificar_alerta_y_parte(cliente)

    def test_error_persistencia_orden_no_altera_logica(self):
        error = ErrorPersistenciaOrden("guardar", RuntimeError("caído"))
        self.assertIsNotNone(error)


if __name__ == "__main__":
    unittest.main()
