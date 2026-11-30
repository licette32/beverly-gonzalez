import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from planta_contrato import EstadoOrden, NotaRecorrida, Topicos

from sistema.borradores import fila_desde_item
from sistema.catalogo import CatalogoPlanta
from sistema.coordinador import CoordinadorPartes
from sistema.fotos import AnalisisFoto, ColaFotosPersistida, Foto, asociar_fotos, descargar_fotos
from sistema.heartbeat import ColaPendientes
from sistema.parte import ItemParte
from sistema.repositorio import RepositorioMemoria
from sistema.seguridad import Deteccion
from sistema.vision import AnalizadorVisionOllama

from test_catalogo import DATOS


class ClienteFalso:
    def __init__(self):
        self.publicados = []

    def publicar(self, topico, modelo):
        self.publicados.append((topico, modelo))


class AnalizadorVisionFalso:
    def __init__(self, dano_estructural_grave=False, pendiente=False):
        self.dano_estructural_grave = dano_estructural_grave
        self.pendiente = pendiente
        self.llamadas = []

    def analizar(self, foto, *, items, texto):
        self.llamadas.append((foto, list(items), texto))
        return AnalisisFoto(
            foto=foto.url,
            pendiente=self.pendiente,
            dano_estructural_grave=self.dano_estructural_grave,
            evidencia="niple roto" if self.dano_estructural_grave else "",
            tag="B-101",
            variable="condicion_insegura",
            fila=0,
        )


class ClienteOllamaFalso:
    def __init__(self):
        self.mensajes = None
        self.esquema = None

    def chatear(self, modelo, esquema, mensajes):
        self.mensajes = mensajes
        self.esquema = esquema
        return {
            "message": {
                "content": (
                    '{"dano_estructural_grave": true, "evidencia": "niple roto", '
                    '"tag": "B-101", "variable": "condicion_insegura", "fila": 0}'
                )
            }
        }


class RespuestaFalsa:
    def __init__(self, datos):
        self.datos = datos

    def read(self):
        return self.datos

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class OpenerFalso:
    def __init__(self, error=None, datos=b"jpeg"):
        self.error = error
        self.datos = datos

    def open(self, url, timeout=None):
        if self.error is not None:
            raise self.error
        return RespuestaFalsa(self.datos)


def nota(fotos=None, audio_url=None):
    return NotaRecorrida(
        id="NOTA-00001",
        ts=datetime(2026, 11, 5, 9, 40, tzinfo=timezone.utc),
        operador="operador-1",
        audio_url=audio_url,
        fotos=fotos or [],
        recorrida_id="REC-1",
    )


class TestFotos(unittest.TestCase):
    def test_descargar_fotos_reintenta_y_continua(self):
        opener = OpenerFalso(error=urllib.error.URLError("caído"))
        with patch("urllib.request.build_opener", return_value=opener):
            resultado = descargar_fotos("NOTA-1", ["/media/fotos/x.jpg"])
        self.assertEqual(len(resultado), 1)
        self.assertIsNone(resultado[0].ruta)
        self.assertIsNotNone(resultado[0].error)
        self.assertEqual(resultado[0].url, "/media/fotos/x.jpg")

    def test_cola_fotos_persistida_sobrevive_reapertura(self):
        import tempfile

        n = nota(fotos=["/media/fotos/rotura_descarga/04.jpg"])
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "fotos.sqlite3"
            cola = ColaFotosPersistida(ruta)
            cola.agregar(n, n.fotos[0])
            cola.cerrar()
            reabierta = ColaFotosPersistida(ruta)
            self.assertEqual(reabierta.cantidad(), 1)
            self.assertEqual(reabierta.pendientes()[0].nota.id, n.id)
            self.assertEqual(reabierta.pendientes()[0].url, n.fotos[0])
            reabierta.retirar(n.id, n.fotos[0])
            self.assertEqual(reabierta.cantidad(), 0)
            reabierta.cerrar()

    def test_asociar_foto_con_fila_correspondiente(self):
        items = [
            ItemParte("B-101", "presion_descarga_local", 110.0, "kg/cm2", "ok"),
            ItemParte("F-201A", "presion_diferencial", 1.6, "kg/cm2", "diferencial alto"),
        ]
        fotos = [Foto("NOTA-1", "/media/fotos/manometro_diferencial/01.jpg", Path("tmp.jpg"))]
        analisis = [
            AnalisisFoto(
                foto=fotos[0].url,
                pendiente=False,
                tag="F-201A",
                variable="presion_diferencial",
                fila=1,
                evidencia="diferencial alto",
            )
        ]
        salida = asociar_fotos(items, fotos, analisis)
        self.assertEqual(salida[0].observacion, "ok")
        self.assertIn("foto: /media/fotos/manometro_diferencial/01.jpg", salida[1].observacion or "")
        self.assertEqual(salida[1].foto, fotos[0].url)
        fila = fila_desde_item(salida[1])
        self.assertIn("foto: /media/fotos/manometro_diferencial/01.jpg", fila.observacion or "")

    def test_vision_ollama_envia_imagen_y_parsea_dano_estructural(self):
        cliente = ClienteOllamaFalso()
        analizador = AnalizadorVisionOllama(habilitado=True, cliente=cliente)
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            f.write(b"imagen")
            ruta = Path(f.name)
        try:
            resultado = analizador.analizar(
                Foto("NOTA-1", "/media/fotos/rotura_descarga/04.jpg", ruta),
                items=[ItemParte("B-101", "condicion_insegura", None, None, None)],
                texto="se rompió la descarga",
            )
        finally:
            ruta.unlink(missing_ok=True)
        self.assertFalse(resultado.pendiente)
        self.assertTrue(resultado.dano_estructural_grave)
        self.assertEqual(resultado.tag, "B-101")
        self.assertTrue(cliente.mensajes[0]["images"])
        self.assertIn("dano_estructural_grave", cliente.esquema["properties"])

    def test_dano_estructural_en_foto_fuerza_revision_humana(self):
        cliente = ClienteFalso()
        coordinador = CoordinadorPartes(
            cliente,
            RepositorioMemoria(),
            CatalogoPlanta.desde_datos(DATOS),
            analizador_vision=AnalizadorVisionFalso(dano_estructural_grave=True),
        )
        coordinador.iniciar()
        try:
            n = nota(fotos=["/media/fotos/rotura_descarga/04.jpg"])
            foto = Foto("NOTA-00001", n.fotos[0], Path("foto.jpg"))
            coordinador.procesar_nota(
                n,
                "La uno no tiene novedades.",
                [],
                fotos=(foto,),
            )
        finally:
            coordinador.detener()
        alertas = [
            m
            for t, m in cliente.publicados
            if t == Topicos.EVENTOS and m.tipo.value == "AlertaSeguridad"
        ]
        ordenes = [m for t, m in cliente.publicados if t == Topicos.ORDENES]
        self.assertEqual(alertas, [])
        self.assertEqual(len(ordenes), 1)
        self.assertEqual(ordenes[0].estado, EstadoOrden.pendiente)
        self.assertEqual(ordenes[0].motivo, "DANO_ESTRUCTURAL; revisión humana obligatoria")

    def test_s1_se_publica_antes_de_vision(self):
        cliente = ClienteFalso()

        class AnalizadorVisionQueVerifica:
            def analizar(self, foto, *, items, texto):
                if not any(
                    t == Topicos.EVENTOS and m.tipo.value == "AlertaSeguridad"
                    for t, m in cliente.publicados
                ):
                    raise AssertionError("visión corrió antes de AlertaSeguridad")
                if not any(t == Topicos.ORDENES for t, _ in cliente.publicados):
                    raise AssertionError("orden segura corrió antes de visión")
                return AnalisisFoto(foto=foto.url, pendiente=True)

        coordinador = CoordinadorPartes(
            cliente,
            RepositorioMemoria(),
            CatalogoPlanta.desde_datos(DATOS),
            analizador_vision=AnalizadorVisionQueVerifica(),
        )
        coordinador.iniciar()
        try:
            n = nota(fotos=["/media/fotos/rotura_descarga/04.jpg"])
            coordinador.procesar_nota(
                n,
                "¡Atención! Se rompió algo en la descarga de la uno, sale agua a presión, me alejé.",
                [Deteccion("S1", "agua a presion")],
                fotos=(Foto("NOTA-00001", n.fotos[0], Path("foto.jpg")),),
            )
        finally:
            coordinador.detener()
        self.assertTrue(any(t == Topicos.EVENTOS and m.tipo.value == "AlertaSeguridad" for t, m in cliente.publicados))

    def test_foto_pendiente_no_bloquea_alerta_s1_ni_resto(self):
        cliente = ClienteFalso()
        pendientes = ColaPendientes(arriba_inicial=False)
        coordinador = CoordinadorPartes(
            cliente,
            RepositorioMemoria(),
            CatalogoPlanta.desde_datos(DATOS),
            pendientes=pendientes,
            analizador_vision=AnalizadorVisionFalso(pendiente=True),
        )
        coordinador.iniciar()
        try:
            n = nota(fotos=["/media/fotos/rotura_descarga/04.jpg"])
            foto = Foto(
                "NOTA-00001",
                n.fotos[0],
                ruta=None,
                error="no se pudo descargar",
            )
            coordinador.procesar_nota(
                n,
                "¡Atención! Se rompió algo en la descarga de la uno, sale agua a presión, me alejé.",
                [Deteccion("S1", "agua a presion")],
                fotos=(foto,),
            )
        finally:
            coordinador.detener()
        self.assertTrue(
            any(t == Topicos.EVENTOS and m.tipo.value == "AlertaSeguridad" for t, m in cliente.publicados)
        )
        self.assertTrue(any(t == Topicos.TABLET for t, _ in cliente.publicados))
        self.assertTrue(any(t == Topicos.ORDENES for t, _ in cliente.publicados))
        self.assertIn("fotos:NOTA-00001", pendientes.ids())
        self.assertGreater(pendientes.cantidad(), 0)


if __name__ == "__main__":
    unittest.main()
