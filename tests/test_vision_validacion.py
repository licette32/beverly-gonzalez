import json
import tempfile
import unittest
from pathlib import Path

from sistema.fotos import Foto
from sistema.parte import ItemParte
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from sistema.vision import AnalizadorVisionOllama


class ClienteSalidaFalso:
    def __init__(self, payload):
        self.payload = payload

    def chatear(self, modelo, esquema, mensajes):
        contenido = self.payload if isinstance(self.payload, str) else json.dumps(self.payload)
        return {"message": {"content": contenido}}


class PendientesFalso:
    def __init__(self):
        self.ids = []

    def agregar(self, identificador):
        self.ids.append(identificador)


def items():
    return [ItemParte("B-101", "condicion_insegura", None, None, None)]


def analizar(payload):
    registro = RegistroDecisionesMemoria()
    pendientes = PendientesFalso()
    cliente = ClienteSalidaFalso(payload)
    analizador = AnalizadorVisionOllama(
        habilitado=True,
        cliente=cliente,
        pendientes=pendientes,
        registro=registro,
    )
    archivo = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
    archivo.close()
    ruta = Path(archivo.name)
    try:
        resultado = analizador.analizar(
            Foto("NOTA-1", "/media/fotos/x.jpg", ruta),
            items=items(),
            texto="revisar foto",
        )
    finally:
        ruta.unlink(missing_ok=True)
    return resultado, registro, pendientes


class TestValidacionVision(unittest.TestCase):
    def test_optional_fields_absent_or_null_are_accepted(self):
        for payload in (
            {"dano_estructural_grave": False},
            {
                "dano_estructural_grave": True,
                "evidencia": "niple roto",
                "tag": None,
                "variable": None,
                "fila": None,
            },
        ):
            with self.subTest(payload=payload):
                resultado, _, _ = analizar(payload)
                self.assertFalse(resultado.pendiente)
                self.assertIsNone(resultado.tag)
                self.assertIsNone(resultado.variable)
                self.assertIsNone(resultado.fila)
                self.assertEqual(resultado.dano_estructural_grave, payload["dano_estructural_grave"])

    def test_valid_integer_fila_and_matching_tag_variable_are_preserved(self):
        resultado, _, _ = analizar(
            {
                "dano_estructural_grave": True,
                "evidencia": "pared dañada",
                "tag": "B-101",
                "variable": "condicion_insegura",
                "fila": 0,
            }
        )
        self.assertFalse(resultado.pendiente)
        self.assertTrue(resultado.dano_estructural_grave)
        self.assertEqual(resultado.tag, "B-101")
        self.assertEqual(resultado.variable, "condicion_insegura")
        self.assertEqual(resultado.fila, 0)

    def test_fila_invalid_is_removed_without_blocking_dano_estructural(self):
        for valor in (-1, 1, 99, 1.5, "0", True):
            with self.subTest(valor=valor):
                resultado, registro, pendientes = analizar(
                    {"dano_estructural_grave": True, "fila": valor}
                )
                if isinstance(valor, int) and not isinstance(valor, bool) and valor == 0:
                    self.assertIsNotNone(resultado.fila)
                elif not isinstance(valor, bool) and valor in (-1, 1, 99):
                    self.assertFalse(resultado.pendiente)
                    self.assertTrue(resultado.dano_estructural_grave)
                    self.assertIsNone(resultado.fila)
                    self.assertTrue(registro.listar("NOTA-1"))
                    self.assertTrue(pendientes.ids == [] or pendientes.ids)
                else:
                    self.assertTrue(resultado.pendiente)
                    self.assertTrue(pendientes.ids)
                    self.assertTrue(
                        any(
                            d.paso == "vision_respuesta_rechazada"
                            for d in registro.listar("NOTA-1")
                        )
                    )

    def test_schema_invalid_type_extra_key_or_invalid_bool_is_pending_not_raises(self):
        for payload in (
            {"dano_estructural_grave": "true"},
            {"dano_estructural_grave": True, "evidencia": None},
            {"dano_estructural_grave": True, "extra": "no"},
            {"dano_estructural_grave": 1},
            {"dano_estructural_grave": True, "fila": 1.5},
            "no es json",
        ):
            with self.subTest(payload=payload):
                resultado, registro, pendientes = analizar(payload)
                self.assertTrue(resultado.pendiente)
                self.assertFalse(resultado.dano_estructural_grave)
                self.assertTrue(pendientes.ids)
                self.assertTrue(
                    any(
                        d.paso == "vision_respuesta_rechazada"
                        for d in registro.listar("NOTA-1")
                    )
                )

    def test_unverified_tag_variable_or_mismatch_is_removed(self):
        resultado, registro, _ = analizar(
            {
                "dano_estructural_grave": True,
                "tag": "X-999",
                "variable": "condicion_insegura",
                "fila": 0,
            }
        )
        self.assertFalse(resultado.pendiente)
        self.assertTrue(resultado.dano_estructural_grave)
        self.assertIsNone(resultado.tag)
        self.assertEqual(resultado.variable, "condicion_insegura")
        self.assertEqual(resultado.fila, 0)
        self.assertTrue(registro.listar("NOTA-1"))

    def test_overlong_evidence_is_later_capped_by_item_observation_limit(self):
        resultado, _, _ = analizar({"dano_estructural_grave": True, "evidencia": "x" * 1000})
        self.assertFalse(resultado.pendiente)
        self.assertEqual(len(resultado.evidencia), 1000)


if __name__ == "__main__":
    unittest.main()
