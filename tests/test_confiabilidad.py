from __future__ import annotations

import tempfile
import threading
import time
import unittest
import unittest.mock
from datetime import datetime, timezone
from pathlib import Path

from planta_contrato import EventoSistema, MensajeTablet, NotaRecorrida, OrdenSistema, Topicos
from planta_contrato import EstadoOrden, TipoEvento

from sistema.catalogo import CatalogoPlanta
from sistema.coordinador import CoordinadorPartes
from sistema.drenaje import DespachadorDrenaje
from sistema.heartbeat import ColaPendientes, EntradaSalida
from sistema.repositorio import RepositorioMemoria
from sistema.repositorio_decisiones import (
    ErrorPersistenciaDecision,
    RegistroDecisionesMemoria,
    RepositorioDecisionesPostgres,
)
from sistema.seguridad import Deteccion
from sistema.sugerencias import Sugerencias

from test_catalogo import DATOS


REPETICIONES = 20
NOTAS = 32
TIMEOUT_S = 30.0
TS = datetime(2026, 11, 5, 9, 40, tzinfo=timezone.utc)


class ClienteConcurrente:
    def __init__(self) -> None:
        self.publicados = []
        self.lock = threading.RLock()

    def publicar(self, topico, modelo) -> None:
        with self.lock:
            self.publicados.append((topico, modelo))


class RegistroSiempreFalla(RegistroDecisionesMemoria):
    def __init__(self) -> None:
        super().__init__()
        self.llamadas = 0
        self.lock = threading.RLock()

    def registrar(self, **kwargs) -> None:
        with self.lock:
            self.llamadas += 1
        raise ErrorPersistenciaDecision(
            "guardar decisión", RuntimeError("postgres lento")
        )

    def listar(self, correlation_id):
        return []


def _nota(i: int, id_base="NOTA") -> NotaRecorrida:
    return NotaRecorrida(
        id=f"{id_base}-{i}",
        ts=TS,
        operador="operador-1",
        audio_url=None,
        fotos=[f"/media/fotos/rotura_descarga/{i}.jpg"],
        recorrida_id=f"REC-{i}",
    )


def _despachador(cola, recibidas, sugerencias, lock):
    def registrar(entrada: EntradaSalida) -> None:
        with lock:
            recibidas.append(entrada)

    cola.set_drenar(registrar)
    return DespachadorDrenaje(
        cola_salida=cola,
        analizador_llm=None,
        analizador_vision=None,
        cola_fotos=None,
        sugerencias=sugerencias,
        registro=None,
        llm_habilitado=False,
    )


class TestConfiabilidad(unittest.TestCase):
    def test_notas_simultaneas_sin_ids_duplicados_ni_deadlocks_20(self):
        for vuelta in range(REPETICIONES):
            with self.subTest(vuelta=vuelta):
                cliente = ClienteConcurrente()
                coordinador = CoordinadorPartes(
                    cliente,
                    RepositorioMemoria(),
                    CatalogoPlanta.desde_datos(DATOS),
                    registro=RegistroDecisionesMemoria(),
                )
                inicio = threading.Barrier(NOTAS)
                errores = []
                errores_lock = threading.RLock()

                def procesar(i: int) -> None:
                    try:
                        inicio.wait(timeout=TIMEOUT_S)
                        coordinador.procesar_nota(
                            _nota(i, f"V{vuelta}"),
                            "La uno tiene agua a presión. Revisar la uno.",
                            [Deteccion("S1", "agua a presion")],
                        )
                    except Exception as exc:
                        with errores_lock:
                            errores.append(exc)

                hilos = [threading.Thread(target=procesar, args=(i,)) for i in range(NOTAS)]
                for hilo in hilos:
                    hilo.start()
                for hilo in hilos:
                    hilo.join(timeout=TIMEOUT_S)
                    self.assertFalse(hilo.is_alive(), "deadlock en nota concurrente")
                self.assertEqual(errores, [])

                eventos = [m for t, m in cliente.publicados if t == Topicos.EVENTOS]
                ordenes = [m for t, m in cliente.publicados if t == Topicos.ORDENES]
                tablet = [m for t, m in cliente.publicados if t == Topicos.TABLET]
                eventos_seguridad = [
                    m for m in eventos if m.tipo is TipoEvento.alerta_seguridad
                ]
                self.assertEqual(len(eventos_seguridad), NOTAS)
                self.assertEqual(len({m.id for m in eventos_seguridad}), NOTAS)
                self.assertEqual(len({m.id for m in eventos}), len(eventos))
                self.assertEqual(len(ordenes), NOTAS)
                self.assertEqual(len({m.id for m in ordenes}), NOTAS)
                self.assertEqual(len({m.id for m in tablet}), len(tablet))
                self.assertTrue(all(isinstance(m, EventoSistema) for m in eventos))
                self.assertTrue(all(isinstance(m, OrdenSistema) for m in ordenes))
                self.assertTrue(all(isinstance(m, MensajeTablet) for m in tablet))

    def test_registro_decisiones_concurrente_sin_ids_duplicados_20(self):
        for vuelta in range(REPETICIONES):
            with self.subTest(vuelta=vuelta):
                registro = RegistroDecisionesMemoria()
                inicio = threading.Barrier(NOTAS)
                errores = []

                def registrar(i: int) -> None:
                    try:
                        inicio.wait(timeout=TIMEOUT_S)
                        registro.registrar(
                            correlation_id=f"C-{i}",
                            paso="prueba_concurrencia",
                            argumentos={"i": i},
                        )
                    except Exception as exc:
                        errores.append(exc)

                hilos = [threading.Thread(target=registrar, args=(i,)) for i in range(NOTAS)]
                for hilo in hilos:
                    hilo.start()
                for hilo in hilos:
                    hilo.join(timeout=TIMEOUT_S)
                    self.assertFalse(hilo.is_alive(), "deadlock en registro")
                self.assertEqual(errores, [])
                todas = [
                    decision
                    for i in range(NOTAS)
                    for decision in registro.listar(f"C-{i}")
                ]
                self.assertEqual(len(todas), NOTAS)
                self.assertEqual(len({d.id for d in todas}), NOTAS)

    def test_restart_cola_salida_no_duplica_eventos_ni_ordenes_20(self):
        for vuelta in range(REPETICIONES):
            with self.subTest(vuelta=vuelta):
                with tempfile.TemporaryDirectory() as directorio:
                    ruta = Path(directorio)
                    cola_db = ruta / "cola.sqlite3"
                    sugerencias_db = ruta / "sugerencias.sqlite3"
                    evento_id = f"evento:EVENTO-{vuelta}"
                    orden_id = f"orden:ORDEN-{vuelta}"
                    payload = {"id": f"ORDEN-{vuelta}", "equipo": "B-101"}
                    cola = ColaPendientes(cola_db, arriba_inicial=False)
                    cola.agregar(evento_id, tipo="evento", payload={"id": f"EVENTO-{vuelta}"})
                    cola.agregar(orden_id, tipo="orden", payload=payload)
                    self.assertEqual(cola.cantidad(), 2)
                    cola.cerrar()

                    recibidas1 = []
                    lock1 = threading.RLock()
                    cola1 = ColaPendientes(cola_db, arriba_inicial=True)
                    sugerencias1 = Sugerencias(sugerencias_db)
                    despachador1 = _despachador(cola1, recibidas1, sugerencias1, lock1)
                    despachador1.disparar()
                    despachador1.esperar(timeout_s=TIMEOUT_S)
                    despachador1.detener()
                    self.assertEqual(cola1.cantidad(), 0)
                    cola1.cerrar()
                    sugerencias1.cerrar()
                    self.assertEqual(len(recibidas1), 2)
                    self.assertEqual(
                        {recibida.id for recibida in recibidas1},
                        {evento_id, orden_id},
                    )

                    recibidas2 = []
                    lock2 = threading.RLock()
                    cola2 = ColaPendientes(cola_db, arriba_inicial=True)
                    sugerencias2 = Sugerencias(sugerencias_db)
                    despachador2 = _despachador(cola2, recibidas2, sugerencias2, lock2)
                    despachador2.disparar()
                    despachador2.esperar(timeout_s=TIMEOUT_S)
                    despachador2.detener()
                    cola2.cerrar()
                    sugerencias2.cerrar()
                    self.assertEqual(recibidas2, [])

                    reabierta = ColaPendientes(cola_db, arriba_inicial=True)
                    reabierta.cerrar()
                    self.assertEqual(len(recibidas1 + recibidas2), 2)
                    self.assertEqual(len({r.id for r in recibidas1 + recibidas2}), 2)

    def test_republicar_aprobada_restart_mismo_id_sin_retransicionar_20(self):
        from sistema.ordenes import publicar_orden
        from test_coordinador import RepositorioOrdenesFalso, orden_para_reanudar

        for vuelta in range(REPETICIONES):
            with self.subTest(vuelta=vuelta):
                repo = RepositorioOrdenesFalso()
                orden_pendiente = orden_para_reanudar(
                    f"ORDEN-APROBADA-{vuelta}", EstadoOrden.pendiente
                )
                orden_id = orden_pendiente.id
                correlation_id = orden_pendiente.evento_ids[0]
                orden_aprobada = orden_pendiente.model_copy(
                    update={"estado": EstadoOrden.aprobada}
                )
                persistencia = []
                guardar_si_estado_original = repo.guardar_si_estado

                def registrar_guardar(orden_actualizada, estado_esperado):
                    persistencia.append((orden_actualizada, estado_esperado))
                    return guardar_si_estado_original(orden_actualizada, estado_esperado)

                repo.guardar_si_estado = registrar_guardar

                def publicador_falla(topico, modelo):
                    raise RuntimeError("MQTT caído")

                with self.assertRaises(RuntimeError):
                    publicar_orden(
                        orden_aprobada,
                        None,
                        publicador_falla,
                        repositorio=repo,
                        estado_esperado=EstadoOrden.pendiente,
                    )
                self.assertEqual(len(persistencia), 1)
                persistencia.clear()
                repo.pendientes = [orden_aprobada]

                cliente = ClienteConcurrente()
                registro = RegistroDecisionesMemoria()
                coordinador = CoordinadorPartes(
                    cliente,
                    RepositorioMemoria(),
                    CatalogoPlanta.desde_datos(DATOS),
                    repositorio_ordenes=repo,
                    registro=registro,
                )
                coordinador.reanudar_pendientes()

                ordenes = [
                    modelo
                    for topico, modelo in cliente.publicados
                    if topico == Topicos.ORDENES
                ]
                self.assertEqual(len(ordenes), 1)
                self.assertEqual(ordenes[0].id, orden_id)
                self.assertEqual(ordenes[0].estado, EstadoOrden.aprobada)
                self.assertEqual(persistencia, [])
                republicadas = [
                    decision
                    for decision in registro.listar(correlation_id)
                    if decision.paso == "republicar_aprobada"
                ]
                self.assertEqual(len(republicadas), 1)
                self.assertEqual(republicadas[0].argumentos["orden_id"], orden_id)

    def test_postgres_lento_reintento_acotado_id_estable_20(self):
        for vuelta in range(REPETICIONES):
            with self.subTest(vuelta=vuelta):
                repo = RepositorioDecisionesPostgres("postgresql://unused")
                llamadas = []
                lock = threading.RLock()
                reintentos = 3

                def ejecutar(operacion, sql, params=None, **kwargs):
                    with lock:
                        llamadas.append((operacion, sql, params, kwargs))
                        numero = len(llamadas)
                    if numero < reintentos:
                        raise ErrorPersistenciaDecision(
                            "guardar decisión", RuntimeError("postgres lento")
                        )
                    return None

                repo._ejecutar = ejecutar
                with unittest.mock.patch(
                    "sistema.repositorio_decisiones.REGISTRO_DECISION_REINTENTOS",
                    reintentos,
                ):
                    repo.registrar(
                        correlation_id="C-POSTGRES",
                        paso="prueba_postgres_lento",
                        argumentos={"vuelta": vuelta},
                    )
                self.assertEqual(len(llamadas), reintentos)
                primero = llamadas[0][2]
                for _, _, params, _ in llamadas:
                    self.assertEqual(params, primero)
                self.assertEqual(llamadas[0][2][0], llamadas[-1][2][0])
                self.assertIn("ON CONFLICT (id) DO NOTHING", llamadas[0][1])

    def test_error_persistencia_decision_no_pierde_alerta_ni_parte_20(self):
        for vuelta in range(REPETICIONES):
            with self.subTest(vuelta=vuelta):
                cliente = ClienteConcurrente()
                registro = RegistroSiempreFalla()
                coordinador = CoordinadorPartes(
                    cliente,
                    RepositorioMemoria(),
                    CatalogoPlanta.desde_datos(DATOS),
                    registro=registro,
                )
                n = _nota(vuelta, "ERROR")
                coordinador.procesar_nota(
                    n,
                    "La uno tiene agua a presión. El pulmón está en cinco metros.",
                    [Deteccion("S1", "agua a presion")],
                )
                alertas = [
                    m
                    for t, m in cliente.publicados
                    if t == Topicos.EVENTOS and m.tipo is TipoEvento.alerta_seguridad
                ]
                tablas = [m for t, m in cliente.publicados if t == Topicos.TABLET]
                ordenes = [m for t, m in cliente.publicados if t == Topicos.ORDENES]
                self.assertTrue(alertas)
                self.assertTrue(any(m.id for m in tablas))
                self.assertTrue(any(getattr(m, "nota_ids", [n.id]) for m in tablas))
                self.assertTrue(any(m.espera_respuesta is False for m in tablas))
                self.assertTrue(any(m.espera_respuesta is True for m in tablas))
                self.assertTrue(ordenes)
                self.assertGreater(registro.llamadas, 0)
                self.assertLess(registro.llamadas, 1000)


if __name__ == "__main__":
    unittest.main()
