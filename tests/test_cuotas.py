from __future__ import annotations

import unittest
from datetime import datetime, timezone

from planta_contrato import EstadoOrden, NotaRecorrida, OrdenSistema, TipoEvento, Topicos

from sistema import cli
from sistema.catalogo import CatalogoPlanta
from sistema.coordinador import CoordinadorPartes
from sistema.cuotas import CuotasOpcionales
from sistema.limites import Limite, avisar_limites
from sistema.repositorio import RepositorioMemoria
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from sistema.seguridad import Deteccion

from test_catalogo import DATOS


TS = datetime(2026, 11, 5, 9, 40, tzinfo=timezone.utc)


class ClienteFalso:
    def __init__(self):
        self.publicados = []

    def publicar(self, topico, modelo):
        self.publicados.append((topico, modelo))


def nota(**cambios):
    datos = {
        "id": "NOTA-CUOTA",
        "ts": TS,
        "operador": "operador-1",
        "audio_url": None,
        "fotos": [],
        "recorrida_id": "REC-1",
    }
    datos.update(cambios)
    return NotaRecorrida(**datos)


def cuotas_agotadas() -> CuotasOpcionales:
    return CuotasOpcionales(
        escenario="tormenta-perfecta",
        notas_hora_operador=0,
        notas_hora_escenario=0,
        notas_recorrida=0,
        fotos_recorrida=0,
        audio_recorrida_s=0,
        fotos_max_por_nota=0,
    )


class TestCuotasOpcionales(unittest.TestCase):
    def test_ventana_deslizante_de_una_hora_se_libera_sola(self):
        cuotas = CuotasOpcionales(
            escenario="libre",
            notas_hora_operador=1,
            notas_hora_escenario=1,
            notas_recorrida=1,
            fotos_recorrida=1,
            audio_recorrida_s=3600,
        )
        primera = cuotas.evaluar_nota(nota(), fotos=["f1"], ahora=0)
        self.assertTrue(primera.permitir_llm)
        segunda = cuotas.evaluar_nota(nota(), fotos=["f2"], ahora=1)
        self.assertFalse(segunda.permitir_llm)
        self.assertEqual(segunda.fotos_vision_permitidas, 0)
        self.assertTrue(segunda.motivos)
        tercera = cuotas.evaluar_nota(nota(), fotos=["f3"], ahora=3602)
        self.assertFalse(tercera.permitir_llm)
        self.assertNotIn(
            "cuota_notas_hora_operador",
            {limite.motivo for limite in tercera.motivos},
        )
        self.assertNotIn(
            "cuota_notas_hora_escenario",
            {limite.motivo for limite in tercera.motivos},
        )

    def test_scopes_operador_escenario_recorrida_fotos_audio_y_claves(self):
        cuotas = CuotasOpcionales(
            escenario="tormenta-perfecta",
            notas_hora_operador=1,
            notas_hora_escenario=2,
            notas_recorrida=1,
            fotos_recorrida=0,
            audio_recorrida_s=3600,
        )
        cuotas.evaluar_nota(nota(operador="A", recorrida_id="R1"), ahora=0)
        cuotas.evaluar_nota(nota(operador="B", recorrida_id="R2"), ahora=1)
        tercera = cuotas.evaluar_nota(nota(operador="A", recorrida_id="R1"), ahora=2)
        motivos = {limite.motivo for limite in tercera.motivos}
        self.assertIn("cuota_notas_hora_operador", motivos)
        self.assertIn("cuota_notas_hora_escenario", motivos)
        self.assertIn("cuota_notas_recorrida", motivos)
        foto = cuotas.evaluar_nota(
            nota(operador="C", recorrida_id="R1"), fotos=["x"], ahora=3
        )
        self.assertIn("cuota_fotos_recorrida", {limite.motivo for limite in foto.motivos})

    def test_audio_por_recorrida(self):
        cuotas = CuotasOpcionales(
            escenario="tormenta-perfecta",
            audio_recorrida_s=3600,
        )
        self.assertEqual(cuotas.registrar_audio("R1", 1800), [])
        limites = cuotas.registrar_audio("R1", 1801)
        self.assertEqual([limite.motivo for limite in limites], ["cuota_audio_recorrida"])
        self.assertEqual(cuotas.registrar_audio("R2", 1), [])

    def test_exceso_registrado_y_avisado_en_tablet(self):
        cliente = ClienteFalso()
        registro = RegistroDecisionesMemoria()
        avisar_limites(
            cliente.publicar,
            registro,
            nota_id="NOTA-CUOTA",
            limites=[Limite("cuota_llm", "agotada"), Limite("cuota_vision", "agotada")],
            ts=TS,
        )
        tablet = [modelo for topico, modelo in cliente.publicados if topico == Topicos.TABLET]
        self.assertEqual(len(tablet), 1)
        self.assertFalse(tablet[0].espera_respuesta)
        self.assertIn("cuota_llm", tablet[0].texto)
        self.assertIn("cuota_vision", tablet[0].texto)
        decisiones = registro.listar("NOTA-CUOTA")
        self.assertEqual(decisiones[0].paso, "limite_entrada")
        self.assertIn("cuota_llm", decisiones[0].argumentos["motivos"])
        self.assertIn("cuota_vision", decisiones[0].argumentos["motivos"])


class TestConTodasLasCuotasAgotadas(unittest.TestCase):
    def setUp(self):
        self.cliente = ClienteFalso()
        self.registro = RegistroDecisionesMemoria()
        self.repo = RepositorioMemoria()
        self.ordenes_encoladas = []
        self.coordinador = CoordinadorPartes(
            self.cliente,
            self.repo,
            CatalogoPlanta.desde_datos(DATOS),
            registro=self.registro,
            encolar_orden=lambda *args: self.ordenes_encoladas.append(args),
            encolar_orden_sin_llm=lambda *args: self.ordenes_encoladas.append(args),
        )

    def eventos(self):
        return [m for t, m in self.cliente.publicados if t == Topicos.EVENTOS]

    def test_alerta_s1_y_parte_completo_salen_igual(self):
        self.coordinador.procesar_nota(
            nota(fotos=["/media/fotos/rotura_descarga/04.jpg"]),
            "La uno tiene una fuga con agua a presión. El tanque está en cinco metros.",
            [Deteccion("S1", "agua a presion")],
            permitir_llm=False,
        )
        self.assertTrue(any(e.tipo is TipoEvento.alerta_seguridad for e in self.eventos()))
        self.assertTrue(any(t == Topicos.ORDENES for t, _ in self.cliente.publicados))
        tablet = [m for t, m in self.cliente.publicados if t == Topicos.TABLET]
        self.assertTrue(any(m.texto.startswith("Alerta de seguridad") for m in tablet))
        self.assertTrue(any(m.espera_respuesta for m in tablet))

    def test_parte_normal_completo_sale_con_orden_determinista_si_hay_escalado(self):
        self.coordinador.procesar_nota(
            nota(),
            "La uno está disparada, no arranca. El pulmón está en cinco metros.",
            [],
            permitir_llm=False,
        )
        self.assertTrue(any(e.tipo is TipoEvento.escalado for e in self.eventos()))
        self.assertTrue(self.ordenes_encoladas)
        self.assertTrue(any(t == Topicos.TABLET for t, _ in self.cliente.publicados))

    def test_parte_simple_completo_sale_sin_llm(self):
        self.coordinador.procesar_nota(
            nota(),
            "La uno está en ciento trece kilos de descarga.",
            [],
            permitir_llm=False,
        )
        self.assertTrue(any(e.tipo is TipoEvento.sin_novedad for e in self.eventos()))
        self.assertTrue(any(t == Topicos.TABLET for t, _ in self.cliente.publicados))


class RepositorioOrdenesFalso:
    def __init__(self, actual):
        self.orden = actual
        self.guardados = []

    def obtener(self, orden_id):
        return self.orden if self.orden and self.orden.id == orden_id else None

    def guardar_si_estado(self, actualizada, estado_esperado):
        if self.orden is None or self.orden.estado is not estado_esperado:
            return False
        self.orden = actualizada
        self.guardados.append(actualizada)
        return True

    def guardar(self, actualizada):
        self.orden = actualizada
        self.guardados.append(actualizada)

    def cargar_pendientes(self):
        return []

    def ordenes_abiertas(self, equipo):
        return []


def orden(estado):
    return OrdenSistema(
        id="O-1",
        ts=TS,
        estado=estado,
        equipo="B-101",
        evento_ids=["E-1"],
        tareas=["T-B-ACE"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="propio",
    )


class TestCierreNucleoIndependiente(unittest.TestCase):
    def test_aprobar_con_todas_las_cuotas_agotadas(self):
        _ = cuotas_agotadas()
        repo = RepositorioOrdenesFalso(orden(EstadoOrden.pendiente))
        cliente = ClienteFalso()
        codigo = cli.main(["aprobar", "O-1", "--por", "LICETTE"], repositorio=repo, cliente=cliente)
        self.assertEqual(codigo, 0)
        self.assertIs(repo.orden.estado, EstadoOrden.aprobada)
        self.assertTrue(any(t == Topicos.ORDENES for t, _ in cliente.publicados))

    def test_rechazar_con_todas_las_cuotas_agotadas(self):
        _ = cuotas_agotadas()
        repo = RepositorioOrdenesFalso(orden(EstadoOrden.pendiente))
        cliente = ClienteFalso()
        codigo = cli.main(
            ["rechazar", "O-1", "--por", "LICETTE", "--motivo", "fuera de cuota no bloquea"],
            repositorio=repo,
            cliente=cliente,
        )
        self.assertEqual(codigo, 0)
        self.assertIs(repo.orden.estado, EstadoOrden.rechazada)

    def test_cerrar_con_todas_las_cuotas_agotadas(self):
        _ = cuotas_agotadas()
        repo = RepositorioOrdenesFalso(orden(EstadoOrden.ejecutada))
        cliente = ClienteFalso()
        codigo = cli.main(["cerrar", "O-1", "--por", "LICETTE"], repositorio=repo, cliente=cliente)
        self.assertEqual(codigo, 0)
        self.assertIs(repo.orden.estado, EstadoOrden.cerrada)

    def test_certificar_con_todas_las_cuotas_agotadas(self):
        _ = cuotas_agotadas()
        repo = RepositorioOrdenesFalso(orden(EstadoOrden.ejecutada))
        repo.orden = repo.orden.model_copy(update={"ejecutor": "contratista", "tareas": ["T-B-ROD"]})
        cliente = ClienteFalso()
        from sistema.repositorio_habilitas import RepositorioHabilitasMemoria

        codigo = cli.main(
            ["certificar", "O-1", "--por", "LICETTE"],
            repositorio=repo,
            cliente=cliente,
            repositorio_habilitas=RepositorioHabilitasMemoria(),
        )
        self.assertEqual(codigo, 0)
        self.assertIs(repo.orden.estado, EstadoOrden.certificada)


if __name__ == "__main__":
    unittest.main()
