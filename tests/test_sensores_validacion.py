import unittest
from datetime import datetime, timedelta, timezone

from planta_contrato import Calidad, LecturaSensor

from sistema.anomalias import ParametrosDeteccion
from sistema.catalogo import CatalogoPlanta
from sistema.eventos_sensores import WorkerSensores
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from sistema.sensores import VentanaSensores

BASE = datetime(2026, 11, 5, 9, 40, tzinfo=timezone.utc)
CLAVE = ("B-101", "presion_descarga")
PARAMETROS = ParametrosDeteccion(30, 6, 10)
UNIDADES = {CLAVE: "kg/cm2"}


class ClienteFalso:
    def __init__(self):
        self.publicados = []

    def publicar(self, topico, modelo):
        self.publicados.append((topico, modelo))


def lectura(**cambios):
    datos = {
        "tag": "B-101",
        "variable": "presion_descarga",
        "valor": 110.0,
        "unidad": "kg/cm2",
        "ts": BASE,
        "calidad": Calidad.buena,
    }
    datos.update(cambios)
    return LecturaSensor(**datos)


def worker(registro=None):
    ventana = VentanaSensores(6, 500)
    salida = WorkerSensores(
        ClienteFalso(),
        ventana,
        {},
        PARAMETROS,
        unidades=UNIDADES,
        registro=registro,
    )
    return salida, ventana


class TestValidacionSensores(unittest.TestCase):
    def test_valor_no_finito_se_descarta_sin_envenenar_ventana(self):
        for valor in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(valor=valor):
                salida, ventana = worker(RegistroDecisionesMemoria())
                salida.encolar(lectura(valor=valor))
                self.assertEqual(ventana.ventana(*CLAVE), ())
                salida.encolar(lectura(valor=100.0))
                self.assertEqual(len(ventana.ventana(*CLAVE)), 1)

    def test_unidad_inconsistente_se_descarta(self):
        salida, ventana = worker()
        salida.encolar(lectura(unidad="psi"))
        self.assertEqual(ventana.ventana(*CLAVE), ())

    def test_equipo_o_variable_desconocida_se_descarta(self):
        for cambio in ({"tag": "X-999"}, {"variable": "presion_magica"}):
            with self.subTest(cambio=cambio):
                salida, ventana = worker()
                salida.encolar(lectura(**cambio))
                self.assertEqual(ventana.ventana(*CLAVE), ())

    def test_timestamp_sin_zona_se_descarta(self):
        salida, ventana = worker()
        salida.encolar(lectura(ts=datetime(2026, 11, 5, 9, 40)))
        self.assertEqual(ventana.ventana(*CLAVE), ())

    def test_timestamp_duplicado_y_fuera_de_orden_se_descarta(self):
        salida, _ = worker()
        ventana = VentanaSensores(6, 500)
        t1 = BASE
        t2 = BASE + timedelta(minutes=1)
        ventana.registrar(lectura(ts=t2))
        ventana.registrar(lectura(ts=t2))
        ventana.registrar(lectura(ts=t1))
        ventana.registrar(lectura(ts=t2 + timedelta(minutes=1)))
        self.assertEqual(
            [item.ts for item in ventana.ventana(*CLAVE)],
            [t2, t2 + timedelta(minutes=1)],
        )

    def test_descarte_queda_registrado(self):
        registro = RegistroDecisionesMemoria()
        salida, _ = worker(registro)
        salida.encolar(lectura(unidad="psi"))
        decisiones = registro.listar("sensor:B-101:presion_descarga")
        self.assertEqual(len(decisiones), 1)
        self.assertEqual(decisiones[0].paso, "sensor_descartado")
        self.assertEqual(decisiones[0].argumentos["motivo"], "unidad_inconsistente")

    def test_catalogo_conserva_unidad_por_sensor(self):
        catalogo = CatalogoPlanta.desde_datos(
            {
                "equipos": [],
                "sensores": [
                    {
                        "tag": "B-101",
                        "variable": "presion_descarga",
                        "unidad": "kg/cm2",
                        "alarma_alta": 125,
                    }
                ],
            }
        )
        self.assertEqual(catalogo.unidades[CLAVE], "kg/cm2")


if __name__ == "__main__":
    unittest.main()
