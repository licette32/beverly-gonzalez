from __future__ import annotations

import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from sistema.backoff import BackoffCircuitBreaker, EstadoBreaker
from sistema.drenaje import DespachadorDrenaje
from sistema.heartbeat import ColaPendientes, SondaEnlace
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from sistema.sugerencias import Sugerencias


class RelojFalso:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def avanzar(self, segundos: float) -> None:
        self.t += segundos


class AleatorioMedio:
    def uniform(self, a: float, b: float) -> float:
        return (a + b) / 2


class AleatorioMaximo:
    def uniform(self, a: float, b: float) -> float:
        return b


class RespuestaArriba(io.StringIO):
    def __init__(self) -> None:
        super().__init__('{"arriba": true}')


class TestBackoffCircuitBreaker(unittest.TestCase):
    def breaker(self, **cambios):
        datos = {
            "failure_threshold": 3,
            "reset_timeout_s": 5.0,
            "backoff_base_s": 0.5,
            "backoff_cap_s": 10.0,
            "jitter": True,
            "reloj": RelojFalso(),
            "aleatorio": AleatorioMaximo(),
            "registro": RegistroDecisionesMemoria(),
            "correlation_id": "backoff-test",
        }
        datos.update(cambios)
        return BackoffCircuitBreaker(**datos), datos["reloj"], datos["registro"]

    def test_estados_abierto_semiabierto_cerrado_y_half_open_una_prueba(self):
        breaker, reloj, _ = self.breaker()
        self.assertEqual(breaker.estado, EstadoBreaker.cerrado)
        self.assertTrue(breaker.allow())
        breaker.record_failure("1")
        self.assertEqual(breaker.estado, EstadoBreaker.cerrado)
        breaker.record_failure("2")
        self.assertEqual(breaker.estado, EstadoBreaker.cerrado)
        breaker.record_failure("3")
        self.assertEqual(breaker.estado, EstadoBreaker.abierto)
        self.assertFalse(breaker.allow())
        reloj.avanzar(4.99)
        self.assertFalse(breaker.allow())
        reloj.avanzar(0.01)
        self.assertTrue(breaker.allow())
        self.assertEqual(breaker.estado, EstadoBreaker.semiabierto)
        self.assertFalse(breaker.allow())
        breaker.record_success()
        self.assertEqual(breaker.estado, EstadoBreaker.cerrado)
        self.assertEqual(breaker.fallos, 0)
        self.assertTrue(breaker.allow())

    def test_semiabierto_fallo_reabre_sin_una_segunda_prueba(self):
        breaker, reloj, _ = self.breaker(failure_threshold=1)
        breaker.record_failure("fallo")
        reloj.avanzar(5)
        self.assertTrue(breaker.allow())
        self.assertFalse(breaker.allow())
        breaker.record_failure("half-open")
        self.assertEqual(breaker.estado, EstadoBreaker.abierto)
        self.assertFalse(breaker.allow())
        reloj.avanzar(4.99)
        self.assertFalse(breaker.allow())
        reloj.avanzar(0.01)
        self.assertTrue(breaker.allow())

    def test_backoff_exponencial_cap_jitter_y_no_jitter(self):
        breaker, _, _ = self.breaker(failure_threshold=99, jitter=True, aleatorio=AleatorioMaximo())
        retrasos = [breaker.record_failure(str(i)) for i in range(7)]
        self.assertEqual(retrasos[:5], [0.5, 1.0, 2.0, 4.0, 8.0])
        self.assertEqual(retrasos[5:], [10.0, 10.0])

        sin_jitter, _, _ = self.breaker(failure_threshold=99, jitter=False)
        self.assertEqual(
            [sin_jitter.record_failure(str(i)) for i in range(4)],
            [0.5, 1.0, 2.0, 4.0],
        )

        medio, _, _ = self.breaker(failure_threshold=99, jitter=True, aleatorio=AleatorioMedio())
        self.assertEqual(medio.record_failure("x"), 0.25)
        self.assertEqual(medio.record_failure("x"), 0.5)

    def test_reloj_y_aleatorio_inyectados_sin_sleep_y_eventos_registrados(self):
        breaker, reloj, registro = self.breaker(failure_threshold=3)
        for i in range(3):
            breaker.record_failure(str(i))
            reloj.avanzar(0.01)
        breaker._proximo_intento = reloj.t
        self.assertTrue(breaker.allow())
        breaker.record_success()
        pasos = {d.paso for d in registro.listar("backoff-test")}
        self.assertIn("backoff_reintento", pasos)
        self.assertIn("breaker_abierto", pasos)
        self.assertIn("breaker_semiabierto", pasos)
        self.assertIn("breaker_cerrado", pasos)

    def test_proximo_intento_permitido_en_tiempo_no_bloquea(self):
        breaker, reloj, _ = self.breaker(failure_threshold=1, reset_timeout_s=5, jitter=False)
        breaker.record_failure("x")
        self.assertGreaterEqual(breaker.retraso_proximo(1.0), 0.0)
        reloj.avanzar(1)
        self.assertGreater(breaker.retraso_proximo(1.0), 0.0)
        breaker._proximo_intento = reloj.t
        self.assertEqual(breaker.retraso_proximo(1.0), 0.0)


class TestSondaEnlaceConBreaker(unittest.TestCase):
    def test_corte_abre_no_martilla_recuperacion_cierra_y_drena_sin_espera(self):
        reloj = RelojFalso()
        breaker = BackoffCircuitBreaker(
            failure_threshold=3,
            reset_timeout_s=5.0,
            backoff_base_s=0.5,
            backoff_cap_s=10.0,
            jitter=False,
            reloj=reloj,
        )
        llamadas = []

        def urlopen(url, timeout):
            llamadas.append((url, timeout))
            if len(llamadas) < 4:
                raise OSError("caído")
            return RespuestaArriba()

        cambios = []
        sonda = SondaEnlace(
            url="http://enlace/estado",
            intervalo_s=0.1,
            urlopen=urlopen,
            al_cambio=cambios.append,
            arriba_inicial=True,
            breaker=breaker,
        )
        self.assertFalse(sonda.probar())
        self.assertFalse(sonda.arriba)
        self.assertFalse(sonda.probar())
        self.assertFalse(sonda.arriba)
        self.assertFalse(sonda.probar())
        self.assertEqual(len(llamadas), 3)
        self.assertEqual(breaker.estado, EstadoBreaker.abierto)
        self.assertFalse(sonda.probar())
        self.assertEqual(len(llamadas), 3)
        reloj.avanzar(5)
        self.assertTrue(sonda.probar())
        self.assertTrue(sonda.arriba)
        self.assertEqual(len(llamadas), 4)
        self.assertEqual(breaker.estado, EstadoBreaker.cerrado)
        self.assertEqual(cambios[-1], True)
        self.assertTrue(cambios.count(True) >= 1)
        self.assertEqual(sonda.espera_s(), 0.1)


class ColaSiemprePendiente:
    def __init__(self, cantidad_inicial=1) -> None:
        self._cantidad = cantidad_inicial
        self.drenar_llamadas = 0

    def drenar(self) -> int:
        self.drenar_llamadas += 1
        return 0

    def cantidad(self) -> int:
        return self._cantidad

    def agregar(self, *args, **kwargs) -> None:
        self._cantidad += 1


class ColaTresFallos:
    def __init__(self) -> None:
        self.drenar_llamadas = 0

    def drenar(self) -> int:
        self.drenar_llamadas += 1
        return 0

    def cantidad(self) -> int:
        return 0 if self.drenar_llamadas >= 3 else 1


def _despachador(cola, breaker, sugerencias):
    return DespachadorDrenaje(
        cola_salida=cola,
        analizador_llm=None,
        analizador_vision=None,
        cola_fotos=None,
        sugerencias=sugerencias,
        registro=None,
        llm_habilitado=False,
        breaker=breaker,
    )


class TestDrenajeConBreaker(unittest.TestCase):
    def test_breaker_abre_no_martilla_y_nada_se_descarta(self):
        reloj = RelojFalso()
        breaker = BackoffCircuitBreaker(
            failure_threshold=3,
            reset_timeout_s=5,
            backoff_base_s=0.5,
            backoff_cap_s=10,
            jitter=False,
            reloj=reloj,
        )
        cola = ColaSiemprePendiente()
        agendados = []
        with TemporaryDirectory() as directorio:
            sugerencias = Sugerencias(Path(directorio) / "s.sqlite3")
            try:
                despachador = _despachador(cola, breaker, sugerencias)
                despachador._agendar_reintento = agendados.append
                despachador._correr()
                despachador._correr()
                despachador._correr()
                self.assertEqual(cola.drenar_llamadas, 3)
                self.assertEqual(breaker.estado, EstadoBreaker.abierto)
                antes = cola.drenar_llamadas
                despachador._correr()
                self.assertEqual(cola.drenar_llamadas, antes)
                self.assertTrue(agendados)
                self.assertEqual(cola.cantidad(), 1)
                reloj.avanzar(5)
                despachador._correr()
                self.assertEqual(cola.drenar_llamadas, antes + 1)
            finally:
                sugerencias.cerrar()

    def test_reintento_eventual_no_pierde_item(self):
        breaker = BackoffCircuitBreaker(
            failure_threshold=3,
            reset_timeout_s=5,
            backoff_base_s=0.5,
            backoff_cap_s=10,
            jitter=False,
            reloj=RelojFalso(),
        )
        cola = ColaTresFallos()
        agendados = []
        with TemporaryDirectory() as directorio:
            sugerencias = Sugerencias(Path(directorio) / "s.sqlite3")
            try:
                despachador = _despachador(cola, breaker, sugerencias)
                despachador._agendar_reintento = agendados.append
                despachador._correr()
                despachador._correr()
                despachador._correr()
                self.assertEqual(cola.drenar_llamadas, 3)
                self.assertEqual(cola.cantidad(), 0)
                self.assertEqual(len(agendados), 2)
            finally:
                sugerencias.cerrar()

    def test_pendientes_sincronizar_sube_y_vuelve_a_cero(self):
        with TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "cola.sqlite3"
            cola = ColaPendientes(ruta, arriba_inicial=False)
            cola.agregar("evento:1", tipo="evento", payload={})
            self.assertEqual(cola.pendientes_sincronizar(), 1)
            sugerencias = Sugerencias(Path(directorio) / "s.sqlite3")
            breaker = BackoffCircuitBreaker(reloj=RelojFalso(), jitter=False)
            despachador = _despachador(cola, breaker, sugerencias)
            recibidas = []
            cola.set_drenar(recibidas.append)
            cola.actualizar_enlace(True, drenar=False)
            despachador.recuperar()
            despachador.esperar(timeout_s=5)
            despachador.detener()
            self.assertEqual(len(recibidas), 1)
            self.assertEqual(cola.pendientes_sincronizar(), 0)
            cola.cerrar()
            sugerencias.cerrar()


if __name__ == "__main__":
    unittest.main()
