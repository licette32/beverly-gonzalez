import sqlite3
import tempfile
import unittest
from pathlib import Path

from sistema.heartbeat import ColaPendientes


class TestColaSalidaPersistida(unittest.TestCase):
    def _ruta(self) -> Path:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name) / "cola_salida.sqlite3"

    def test_corte_reinicio_y_vuelta(self) -> None:
        ruta = self._ruta()

        # --- Corte: el enlace cae y se encola lo que sale al exterior.
        cola = ColaPendientes(ruta=ruta)
        cola.actualizar_enlace(False)
        cola.agregar("evento:E-1", tipo="evento", payload={"id": "E-1"})
        cola.agregar("orden:O-1", tipo="orden", payload={"id": "O-1"})
        cola.agregar("evento:E-2", tipo="evento", payload={"id": "E-2"})
        self.assertEqual(cola.pendientes_sincronizar(), 3)
        self.assertEqual(cola.cantidad(), 3)
        cola.cerrar()

        # --- Reinicio: una instancia nueva recupera la cola persistida.
        cola = ColaPendientes(ruta=ruta)
        self.assertEqual(cola.pendientes_sincronizar(), 3)
        self.assertEqual(set(cola.ids()), {"evento:E-1", "evento:E-2", "orden:O-1"})

        # --- Vuelta del enlace: se drena en orden y vuelve a 0.
        drenadas: list[str] = []
        cola._drenar_cb = lambda entrada: drenadas.append(entrada.id)
        cola.actualizar_enlace(True)
        self.assertEqual(drenadas, ["evento:E-1", "orden:O-1", "evento:E-2"])
        self.assertEqual(cola.pendientes_sincronizar(), 0)
        cola.cerrar()

        # --- Reinicio tras el drenaje: sigue en 0.
        cola = ColaPendientes(ruta=ruta)
        self.assertEqual(cola.pendientes_sincronizar(), 0)
        cola.cerrar()

    def test_reinicio_con_enlace_caido_no_drena(self) -> None:
        ruta = self._ruta()
        cola = ColaPendientes(ruta=ruta)
        cola.actualizar_enlace(False)
        cola.agregar("evento:E-1", tipo="evento", payload={"id": "E-1"})
        cola.agregar("orden:O-1", tipo="orden", payload={"id": "O-1"})
        cola.cerrar()

        # Reinicio con el enlace todavía caído: nada se drena, nada se pierde.
        cola = ColaPendientes(ruta=ruta)
        cola.actualizar_enlace(False)
        self.assertEqual(cola.pendientes_sincronizar(), 2)

        # Al volver el enlace se drena en orden y vuelve a 0.
        drenadas: list[str] = []
        cola._drenar_cb = lambda entrada: drenadas.append(entrada.id)
        cola.actualizar_enlace(True)
        self.assertEqual(drenadas, ["evento:E-1", "orden:O-1"])
        self.assertEqual(cola.pendientes_sincronizar(), 0)
        cola.cerrar()

    def test_tabla_cola_salida_persistida(self) -> None:
        ruta = self._ruta()
        cola = ColaPendientes(ruta=ruta)
        cola.actualizar_enlace(False)
        cola.agregar("evento:E-9", tipo="evento", payload={"k": 1})
        cola.cerrar()

        conexion = sqlite3.connect(str(ruta))
        try:
            cols = {f[1] for f in conexion.execute("PRAGMA table_info(cola_salida)")}
            self.assertEqual(cols, {"id", "tipo", "payload", "creado_ts", "estado"})
            fila = conexion.execute(
                "SELECT id, tipo, payload, estado FROM cola_salida"
            ).fetchone()
        finally:
            conexion.close()
        self.assertEqual(fila[0], "evento:E-9")
        self.assertEqual(fila[1], "evento")
        self.assertIn("k", fila[2])
        self.assertEqual(fila[3], "pendiente")

    def test_solo_encola_con_enlace_caido(self) -> None:
        cola = ColaPendientes(ruta=self._ruta())
        cola.agregar("evento:1")
        self.assertEqual(cola.cantidad(), 0)
        cola.actualizar_enlace(False)
        cola.agregar("evento:1")
        self.assertEqual(cola.cantidad(), 1)

    def test_id_determinista_sin_duplicar_eventos_ni_ordenes(self) -> None:
        cola = ColaPendientes(ruta=self._ruta())
        cola.actualizar_enlace(False)
        for _ in range(5):
            cola.agregar("evento:E-1", tipo="evento", payload={"id": "E-1"})
            cola.agregar("orden:O-1", tipo="orden", payload={"id": "O-1"})
        self.assertEqual(cola.cantidad(), 2)

        drenadas: list[str] = []
        cola._drenar_cb = lambda entrada: drenadas.append(entrada.id)
        cola.actualizar_enlace(True)
        self.assertEqual(sorted(drenadas), ["evento:E-1", "orden:O-1"])
        self.assertEqual(len(drenadas), 2)
        self.assertEqual(cola.cantidad(), 0)
        # Drenar de nuevo no reemite nada.
        self.assertEqual(cola.drenar(), 0)
        self.assertEqual(len(drenadas), 2)

    def test_drenaje_en_orden(self) -> None:
        cola = ColaPendientes(ruta=self._ruta())
        cola.actualizar_enlace(False)
        for i in range(10):
            cola.agregar(f"evento:E-{i:02d}", tipo="evento")
        orden: list[str] = []
        cola._drenar_cb = lambda entrada: orden.append(entrada.id)
        cola.drenar()
        self.assertEqual(orden, sorted(orden))
        self.assertEqual(orden, [f"evento:E-{i:02d}" for i in range(10)])
        self.assertEqual(cola.cantidad(), 0)

    def test_fallo_deja_pendiente_y_detiene_el_drenaje_en_orden(self) -> None:
        cola = ColaPendientes(ruta=self._ruta())
        cola.actualizar_enlace(False)
        cola.agregar("evento:1")
        cola.agregar("evento:2")
        cola.agregar("evento:3")

        def callback(entrada):
            if entrada.id == "evento:2":
                raise RuntimeError("no se pudo entregar")

        cola._drenar_cb = callback
        procesadas = cola.drenar()
        self.assertEqual(procesadas, 1)  # evento:1 ok; evento:2 falla
        self.assertEqual(set(cola.ids()), {"evento:2", "evento:3"})
        # Reintentar drena desde la falla en orden.
        cola._drenar_cb = lambda entrada: None
        self.assertEqual(cola.drenar(), 2)
        self.assertEqual(cola.cantidad(), 0)

    def test_pendientes_sincronizar_es_filas_pendientes(self) -> None:
        cola = ColaPendientes(ruta=self._ruta())
        self.assertEqual(cola.pendientes_sincronizar(), 0)
        cola.actualizar_enlace(False)
        cola.agregar("a")
        cola.agregar("b")
        self.assertEqual(cola.pendientes_sincronizar(), 2)
        cola.actualizar_enlace(True)
        self.assertEqual(cola.pendientes_sincronizar(), 0)


if __name__ == "__main__":
    unittest.main()
