from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from sistema.config import CUOTA_FANOUT, CUOTA_PROFUNDIDAD, CUOTA_TOTAL
from sistema.control_flujo import ControlProceso
from sistema.limites import Limite
from sistema.llm import AnalizadorLLM
from sistema.llm_grafo import analizar_grafo
from sistema.repositorio_decisiones import RegistroDecisionesMemoria


class TestCuotaControlProceso(unittest.TestCase):
    def test_profundidad_fanout_total_y_registro(self):
        self.assertEqual(CUOTA_PROFUNDIDAD, 3)
        self.assertEqual(CUOTA_FANOUT, 8)
        self.assertEqual(CUOTA_TOTAL, 32)
        registro = RegistroDecisionesMemoria()
        control = ControlProceso("CUOTA", registro, max_fanout=2, umbral=1)
        self.assertFalse(control.verificar_fanout("repuestos", 2))
        self.assertTrue(control.verificar_fanout("repuestos", 3))
        decisiones = registro.listar("CUOTA")
        self.assertEqual(decisiones[-1].paso, "fanout")
        self.assertEqual(decisiones[-1].argumentos["cantidad"], 3)
        self.assertEqual(decisiones[-1].argumentos["maximo"], 2)

    def test_total_per_task_agotado_registra_y_avisa_sin_llm(self):
        error_recursion = type("GraphRecursionError", (Exception,), {})

        class AppConRecursion:
            checkpointer = None

            def invoke(self, estado, config):
                raise error_recursion("recursion")

        registro = RegistroDecisionesMemoria()
        analizador = AnalizadorLLM(habilitado=False, registro=registro)
        avisos = []
        with patch("sistema.llm_grafo._obtener_grafo", return_value=AppConRecursion()):
            resultado = analizar_grafo(
                analizador,
                evento=SimpleNamespace(id="E-CUOTA"),
                evidencia={},
                historial=[],
                causas=[],
                registro=registro,
                notificar_tablet=avisos.append,
            )
        self.assertIsNone(resultado)
        self.assertTrue(any("CUOTA_TOTAL" in aviso for aviso in avisos))
        self.assertTrue(
            any(
                d.paso == "analisis_llm"
                and d.argumentos.get("resultado") == "sin_presupuesto"
                and d.argumentos.get("motivo") == "CUOTA_TOTAL"
                for d in registro.listar("E-CUOTA")
            )
        )

    def test_limite_tabla_reutilizable(self):
        limite = Limite("cuota", "agotada")
        self.assertEqual(limite.motivo, "cuota")
        self.assertEqual(limite.detalle, "agotada")


if __name__ == "__main__":
    unittest.main()
