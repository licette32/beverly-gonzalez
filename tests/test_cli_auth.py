from __future__ import annotations

import os
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from io import StringIO
from unittest.mock import patch

from planta_contrato import EstadoOrden, OrdenSistema

from sistema import cli
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from sistema.repositorio_habilitas import RepositorioHabilitasMemoria


TS = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)
SECRETO = "secreto-de-prueba-no-publicar"


def orden(estado: EstadoOrden, *, ejecutor="propio", tareas=None) -> OrdenSistema:
    return OrdenSistema(
        id="O-1",
        ts=TS,
        estado=estado,
        equipo="B-101",
        evento_ids=["E-1"],
        tareas=tareas or ["T-B-ACE"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor=ejecutor,
    )


class RepositorioFalso:
    def __init__(self, actual: OrdenSistema) -> None:
        self.orden = actual
        self.guardados = []

    def obtener(self, orden_id):
        return self.orden if self.orden.id == orden_id else None

    def guardar_si_estado(self, actualizada, estado_esperado):
        if self.orden.estado is not estado_esperado:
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


class ClienteFalso:
    def __init__(self):
        self.publicados = []

    def publicar(self, topico, modelo):
        self.publicados.append((topico, modelo))


class TestCliAuthOpcional(unittest.TestCase):
    def _limpiar(self):
        os.environ.pop("CLI_AUTH_TOKEN", None)

    def setUp(self):
        self._limpiar()

    def tearDown(self):
        self._limpiar()

    def test_sin_env_mantiene_flujo_actual_y_avisa_log(self):
        repo = RepositorioFalso(orden(EstadoOrden.pendiente))
        with self.assertLogs("sistema.cli", level="WARNING") as logs:
            codigo = cli.main(
                ["aprobar", "O-1", "--por", "LICETTE"],
                repositorio=repo,
                cliente=ClienteFalso(),
            )
        self.assertEqual(codigo, 0)
        self.assertIs(repo.orden.estado, EstadoOrden.aprobada)
        self.assertIn("CLI_AUTH_TOKEN no definido", "\n".join(logs.output))

    def test_aprobar_con_token_valido(self):
        with patch.dict(os.environ, {"CLI_AUTH_TOKEN": SECRETO}):
            repo = RepositorioFalso(orden(EstadoOrden.pendiente))
            registro = RegistroDecisionesMemoria()
            with self.assertLogs("sistema.cli", level="INFO") as logs:
                codigo = cli.main(
                    ["aprobar", "O-1", "--por", "LICETTE", "--token", SECRETO],
                    repositorio=repo,
                    cliente=ClienteFalso(),
                    registro=registro,
                )
        self.assertEqual(codigo, 0)
        self.assertIs(repo.orden.estado, EstadoOrden.aprobada)
        decision = next(d for d in registro.listar("E-1") if d.paso == "aprobar")
        self.assertEqual(decision.argumentos["operador"], "LICETTE")
        self.assertTrue(decision.argumentos["autenticado"])
        self.assertNotIn("token", decision.argumentos)
        self.assertNotIn(SECRETO, "\n".join(logs.output))
        self.assertNotIn(SECRETO, repr(decision.argumentos))

    def test_rechazar_cerrar_certificar_con_token_valido(self):
        with patch.dict(os.environ, {"CLI_AUTH_TOKEN": SECRETO}):
            repo_rechazar = RepositorioFalso(orden(EstadoOrden.pendiente))
            codigo_rechazar = cli.main(
                [
                    "rechazar",
                    "O-1",
                    "--por",
                    "LICETTE",
                    "--token",
                    SECRETO,
                    "--motivo",
                    "prueba",
                ],
                repositorio=repo_rechazar,
                cliente=ClienteFalso(),
            )
            repo_cerrar = RepositorioFalso(orden(EstadoOrden.ejecutada))
            codigo_cerrar = cli.main(
                ["cerrar", "O-1", "--por", "LICETTE", "--token", SECRETO],
                repositorio=repo_cerrar,
                cliente=ClienteFalso(),
            )
            repo_certificar = RepositorioFalso(
                orden(
                    EstadoOrden.ejecutada,
                    ejecutor="contratista",
                    tareas=["T-B-ROD"],
                )
            )
            codigo_certificar = cli.main(
                ["certificar", "O-1", "--por", "LICETTE", "--token", SECRETO],
                repositorio=repo_certificar,
                cliente=ClienteFalso(),
                repositorio_habilitas=RepositorioHabilitasMemoria(),
            )
        self.assertEqual(codigo_rechazar, 0)
        self.assertIs(repo_rechazar.orden.estado, EstadoOrden.rechazada)
        self.assertEqual(codigo_cerrar, 0)
        self.assertIs(repo_cerrar.orden.estado, EstadoOrden.cerrada)
        self.assertEqual(codigo_certificar, 0)
        self.assertIs(repo_certificar.orden.estado, EstadoOrden.certificada)

    def test_token_faltante_o_invalido(self):
        with patch.dict(os.environ, {"CLI_AUTH_TOKEN": SECRETO}):
            repo = RepositorioFalso(orden(EstadoOrden.pendiente))
            stderr = StringIO()
            with self.assertRaises(SystemExit), redirect_stderr(stderr):
                cli.main(
                    ["aprobar", "O-1", "--por", "LICETTE"],
                    repositorio=repo,
                    cliente=ClienteFalso(),
                )
            self.assertIn("--token es obligatorio", stderr.getvalue())
            self.assertIs(repo.orden.estado, EstadoOrden.pendiente)

            repo_invalido = RepositorioFalso(orden(EstadoOrden.pendiente))
            stderr_invalido = StringIO()
            with redirect_stderr(stderr_invalido):
                codigo = cli.main(
                    ["aprobar", "O-1", "--por", "LICETTE", "--token", "malo"],
                    repositorio=repo_invalido,
                    cliente=ClienteFalso(),
                )
            self.assertEqual(codigo, 1)
            self.assertIn("token de autorización inválido", stderr_invalido.getvalue())
            self.assertIs(repo_invalido.orden.estado, EstadoOrden.pendiente)
            self.assertNotIn(SECRETO, stderr_invalido.getvalue())


if __name__ == "__main__":
    unittest.main()
