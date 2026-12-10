from __future__ import annotations

import io
import json
import logging
import threading
import unittest
from contextlib import redirect_stdout

from sistema import cli
from sistema.logs import CORRELATION_ID, NOTA_ID, PASO, JsonFormatter, TextoFormatter
from sistema.metricas import Metricas
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from sistema.traza import reconstruir_traza


class TestLogs(unittest.TestCase):
    def test_json_campos_contexto_y_redaccion(self):
        stream = io.StringIO()
        logger = logging.getLogger("test.observabilidad.json")
        logger.propagate = False
        manejador = logging.StreamHandler(stream)
        manejador.setFormatter(JsonFormatter())
        logger.addHandler(manejador)
        logger.setLevel(logging.INFO)
        correlation = CORRELATION_ID.set("C-1")
        nota = NOTA_ID.set("N-1")
        paso = PASO.set("prueba")
        try:
            logger.warning(
                "API_KEY=super-secreto token=abc Bearer abc123 "
                "postgresql://usuario:clave@host/db"
            )
        finally:
            CORRELATION_ID.reset(correlation)
            NOTA_ID.reset(nota)
            PASO.reset(paso)
            logger.removeHandler(manejador)
        salida = stream.getvalue()
        datos = json.loads(salida)
        self.assertEqual(datos["correlation_id"], "C-1")
        self.assertEqual(datos["nota_id"], "N-1")
        self.assertEqual(datos["paso"], "prueba")
        self.assertEqual(datos["level"], "WARNING")
        self.assertEqual(datos["logger"], "test.observabilidad.json")
        self.assertIn("ts", datos)
        self.assertIn("msg", datos)
        self.assertNotIn("super-secreto", salida)
        self.assertNotIn("abc123", salida)
        self.assertNotIn("usuario:clave", salida)
        self.assertNotIn("clave@host", salida)

    def test_texto_default_incluye_campos(self):
        stream = io.StringIO()
        logger = logging.getLogger("test.observabilidad.texto")
        logger.propagate = False
        manejador = logging.StreamHandler(stream)
        manejador.setFormatter(TextoFormatter())
        logger.addHandler(manejador)
        logger.setLevel(logging.INFO)
        correlation = CORRELATION_ID.set("C-TEXTO")
        try:
            logger.info("hola")
        finally:
            CORRELATION_ID.reset(correlation)
            logger.removeHandler(manejador)
        salida = stream.getvalue()
        self.assertIn("correlation_id=C-TEXTO", salida)
        self.assertIn("nota_id=-", salida)
        self.assertIn("paso=-", salida)

    def test_mensaje_malformado_no_rompe_logging(self):
        stream = io.StringIO()
        logger = logging.getLogger("test.observabilidad.malformado")
        logger.propagate = False
        manejador = logging.StreamHandler(stream)
        manejador.setFormatter(JsonFormatter())
        logger.addHandler(manejador)
        logger.setLevel(logging.INFO)
        try:
            logger.info("%s %s", "uno")
        finally:
            logger.removeHandler(manejador)
        datos = json.loads(stream.getvalue())
        self.assertIn("msg", datos)


class TestMetricas(unittest.TestCase):
    def test_snapshot_counters_latencias_p50_p95_y_null(self):
        metricas = Metricas()
        snapshot = metricas.snapshot()
        self.assertIsNone(snapshot["llm_llamadas"])
        self.assertIsNone(snapshot["llm_tokens_entrada"])
        self.assertIsNone(snapshot["llm_tokens_salida"])
        self.assertIsNone(snapshot["llm_costo_usd"])
        self.assertEqual(snapshot["notas_procesadas"], 0)
        metricas.registrar_nota_procesada(3)
        metricas.registrar_evento("SinNovedad", 2)
        metricas.registrar_evento("AlertaSeguridad")
        metricas.registrar_orden("PendienteAprobacion")
        metricas.registrar_orden("PendienteAprobacion", 2)
        for valor in (1.0, 2.0, 3.0, 4.0):
            metricas.registrar_latencia("procesar_nota", valor)
        metricas.registrar_error()
        metricas.registrar_fallo_enlace()
        metricas.set_breaker_estado("abierto")
        metricas.set_pendientes_sincronizar(4)
        metricas.registrar_llm(tokens_entrada=10, tokens_salida=5, costo_usd=0.25)
        metricas.registrar_llm(llamadas=1, tokens_entrada=None, tokens_salida=None)
        metricas.registrar_cuota_excedida()
        metricas.registrar_mensaje_descartado()
        snap = metricas.snapshot()
        self.assertEqual(snap["notas_procesadas"], 3)
        self.assertEqual(snap["eventos_por_tipo"], {"SinNovedad": 2, "AlertaSeguridad": 1})
        self.assertEqual(snap["ordenes_por_estado"], {"PendienteAprobacion": 3})
        latencia = snap["latencia_por_paso"]["procesar_nota"]
        self.assertEqual(latencia["count"], 4)
        self.assertAlmostEqual(latencia["p50"], 2.5)
        self.assertAlmostEqual(latencia["p95"], 3.85)
        self.assertEqual(snap["errores"], 1)
        self.assertEqual(snap["fallos_enlace"], 1)
        self.assertEqual(snap["breaker_estado"], "abierto")
        self.assertEqual(snap["pendientes_sincronizar"], 4)
        self.assertEqual(snap["llm_llamadas"], 2)
        self.assertEqual(snap["llm_tokens_entrada"], 10)
        self.assertEqual(snap["llm_tokens_salida"], 5)
        self.assertEqual(snap["llm_tokens"], 15)
        self.assertAlmostEqual(snap["llm_costo_usd"], 0.25)
        self.assertEqual(snap["cuotas_excedidas"], 1)
        self.assertEqual(snap["mensajes_descartados"], 1)

    def test_thread_safe_y_nunca_lanza(self):
        metricas = Metricas()
        hilos = [
            threading.Thread(target=metricas.registrar_nota_procesada) for _ in range(50)
        ]
        for hilo in hilos:
            hilo.start()
        for hilo in hilos:
            hilo.join(timeout=5)
            self.assertFalse(hilo.is_alive())
        self.assertEqual(metricas.snapshot()["notas_procesadas"], 50)
        metricas.registrar_latencia("x", float("nan"))
        metricas.registrar_latencia(None, 1)  # type: ignore[arg-type]
        metricas.registrar_evento(None)  # type: ignore[arg-type]
        metricas.registrar_orden(None)  # type: ignore[arg-type]
        metricas.set_pendientes_sincronizar(-1)
        metricas.snapshot()


class TestCliObservabilidad(unittest.TestCase):
    def test_metricas(self):
        salida = io.StringIO()
        with redirect_stdout(salida):
            codigo = cli.main(["metricas"])
        self.assertEqual(codigo, 0)
        datos = json.loads(salida.getvalue())
        self.assertIn("notas_procesadas", datos)
        self.assertIn("latencia_por_paso", datos)

    def test_traza_reconstruye_evento_orden_cierre(self):
        registro = RegistroDecisionesMemoria()
        pasos = [
            {"paso": "causas_probables", "modelo": "reglas", "argumentos": {}},
            {
                "paso": "publicar_orden",
                "modelo": "control",
                "argumentos": {
                    "orden_id": "O-1",
                    "evento_ids": ["E-1"],
                    "estado": "PendienteAprobacion",
                },
            },
            {
                "paso": "aprobar",
                "modelo": "humano",
                "argumentos": {"orden_id": "O-1", "operador": "LICETTE"},
            },
            {
                "paso": "registrar_cierre",
                "modelo": "control",
                "argumentos": {
                    "orden_id": "O-1",
                    "evento_ids": ["E-1"],
                    "cierre_id": "C-1",
                    "nota_id": "C-1",
                    "estado": "Ejecutada",
                },
            },
        ]
        for paso in pasos:
            registro.registrar(
                correlation_id="E-1",
                paso=paso["paso"],
                modelo=paso["modelo"],
                argumentos=paso["argumentos"],
            )
        traza = reconstruir_traza("E-1", registro)
        self.assertEqual(traza["evento"]["id"], "E-1")
        self.assertIn("O-1", traza["orden_ids"])
        self.assertEqual(traza["orden"]["id"], "O-1")
        self.assertIn("C-1", traza["cierre_ids"])
        self.assertEqual(traza["cierre"]["id"], "C-1")
        self.assertEqual([paso["paso"] for paso in traza["pasos"]][-1], "registrar_cierre")

        salida = io.StringIO()
        with redirect_stdout(salida):
            codigo = cli.main(["traza", "E-1"], registro=registro)
        self.assertEqual(codigo, 0)
        self.assertIn("O-1", salida.getvalue())

    def test_traza_salida_no_contiene_claves_sensibles(self):
        registro = RegistroDecisionesMemoria()
        registro.registrar(
            correlation_id="E-SECRETO",
            paso="prueba",
            argumentos={"token": "no-publicar", "password": "no-publicar", "orden_id": "O-1"},
        )
        salida = json.dumps(reconstruir_traza("E-SECRETO", registro), default=str)
        self.assertNotIn("no-publicar", salida)


if __name__ == "__main__":
    unittest.main()
