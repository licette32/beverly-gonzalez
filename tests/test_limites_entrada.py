import io
import struct
import tempfile
import time
import unittest
import urllib.request
import wave
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from planta_contrato import (
    EventoSistema,
    NotaRecorrida,
    RespuestaOperador,
    TipoEvento,
    Topicos,
)

from sistema import audio
from sistema.catalogo import CatalogoPlanta
from sistema.coordinador import CoordinadorPartes
from sistema.fotos import descargar_foto
from sistema.limites import (
    Limite,
    avisar_limites,
    limitar_items,
    limitar_nota,
    limitar_respuesta,
)
from sistema.mqtt import ClienteMQTT
from sistema.parte import ItemParte
from sistema.repositorio import RepositorioMemoria
from sistema.repositorio_decisiones import (
    MODELO_CONTROL,
    RegistroDecisionesMemoria,
)
from sistema.worker import TrabajoNota, WorkerNotas

from test_catalogo import DATOS


class ClienteFalso:
    def __init__(self):
        self.publicados = []

    def publicar(self, topico, modelo):
        self.publicados.append((topico, modelo))


class RespuestaBytes:
    def __init__(self, datos):
        self._datos = io.BytesIO(datos)

    def read(self, cantidad=-1):
        return self._datos.read(cantidad)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class OpenerBytes:
    def __init__(self, datos):
        self.datos = datos

    def open(self, url, timeout=None):
        return RespuestaBytes(self.datos)


class TranscriptorTexto:
    def __init__(self, texto):
        self.texto = texto

    def transcribir(self, ruta, **kwargs):
        return self.texto


class TranscriptorWav:
    def __init__(self):
        self.duracion = None

    def transcribir(self, ruta, **kwargs):
        with wave.open(str(ruta), "rb") as archivo:
            self.duracion = archivo.getnframes() / archivo.getframerate()
        return "texto transcrito"


def _wav(segundos=3, frecuencia=16000):
    salida = io.BytesIO()
    with wave.open(salida, "wb") as archivo:
        archivo.setnchannels(1)
        archivo.setsampwidth(2)
        archivo.setframerate(frecuencia)
        archivo.writeframes(b"\0\0" * int(frecuencia * segundos))
    return salida.getvalue()


def _jpeg(ancho=200, alto=100):
    salida = io.BytesIO()
    Image.new("RGB", (ancho, alto), "red").save(salida, "JPEG")
    return salida.getvalue()


def _png_bomba(ancho=20000, alto=20000):
    def bloque(tipo, datos):
        return (
            struct.pack(">I", len(datos))
            + tipo
            + datos
            + struct.pack(">I", zlib.crc32(tipo + datos) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", ancho, alto, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + bloque(b"IHDR", ihdr) + bloque(b"IEND", b"")


def _nota(nota_id="NOTA-LIMITES", fotos=None):
    return NotaRecorrida(
        id=nota_id,
        ts=datetime(2026, 11, 5, 9, 40, tzinfo=timezone.utc),
        operador="operador-1",
        audio_url=None,
        fotos=fotos or [],
        recorrida_id="REC-1",
    )


class TestLimitesAudio(unittest.TestCase):
    def test_wav_cortado_por_bytes_sigue_transcribiendose(self):
        datos = _wav(3)
        limite = 44 + 16000 * 2
        limites = []
        with patch(
            "urllib.request.build_opener",
            return_value=OpenerBytes(datos),
        ):
            ruta = audio.descargar_audio(
                "NOTA-AUDIO",
                "/media/audios/nota.wav",
                max_bytes=limite,
                al_limitar=limites.append,
            )
        self.assertEqual([limite.motivo for limite in limites], ["audio_bytes"])
        transcriptor = TranscriptorWav()
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                texto = audio.transcribir_con_limite(
                    executor,
                    transcriptor,
                    ruta,
                    5.0,
                    nota_id="NOTA-AUDIO",
                    conservar_archivo=True,
                )
            self.assertEqual(texto, "texto transcrito")
            self.assertAlmostEqual(transcriptor.duracion, 1.0, places=2)
        finally:
            ruta.unlink(missing_ok=True)

    def test_audio_duracion_excedida_se_recorta_y_avisa(self):
        datos = _wav(3)
        limites = []
        with patch(
            "urllib.request.build_opener",
            return_value=OpenerBytes(datos),
        ):
            ruta = audio.descargar_audio(
                "NOTA-AUDIO",
                "/media/audios/nota.wav",
                max_duracion_s=1.0,
                al_limitar=limites.append,
            )
        try:
            with wave.open(str(ruta), "rb") as archivo:
                duracion = archivo.getnframes() / archivo.getframerate()
        finally:
            ruta.unlink(missing_ok=True)
        self.assertAlmostEqual(duracion, 1.0, places=2)
        self.assertEqual([limite.motivo for limite in limites], ["audio_duracion"])


class TestLimitesTexto(unittest.TestCase):
    def test_alerta_s1_al_final_de_texto_largo_no_se_pierde(self):
        cliente = ClienteFalso()
        registro = RegistroDecisionesMemoria()
        coordinador = CoordinadorPartes(
            cliente,
            RepositorioMemoria(),
            CatalogoPlanta.desde_datos(DATOS),
            registro=registro,
        )
        texto = (
            "La uno tiene presion normal. "
            + ("relleno " * 400)
            + "hay agua con chorro."
        )
        worker = WorkerNotas(
            cliente,
            TranscriptorTexto(texto),
            coordinador,
            registro=registro,
        )
        archivo = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        archivo.close()
        ruta = Path(archivo.name)
        try:
            worker._procesar(
                TrabajoNota(_nota("NOTA-LARGA"), time.perf_counter(), ruta)
            )
        finally:
            worker.detener()
            ruta.unlink(missing_ok=True)

        alertas = [
            modelo
            for topico, modelo in cliente.publicados
            if topico == Topicos.EVENTOS
            and isinstance(modelo, EventoSistema)
            and modelo.tipo is TipoEvento.alerta_seguridad
        ]
        self.assertTrue(alertas)
        self.assertTrue(
            any(
                topico == Topicos.TABLET and "límites de entrada" in modelo.texto
                for topico, modelo in cliente.publicados
            )
        )
        decisiones = registro.listar("NOTA-LARGA")
        self.assertTrue(
            any(
                decision.paso == "limite_entrada"
                and decision.modelo == MODELO_CONTROL
                and "texto_nota" in decision.argumentos["motivos"]
                for decision in decisiones
            )
        )

    def test_respuesta_larga_se_recorta(self):
        respuesta = RespuestaOperador(
            id="RESP-1",
            ts=datetime(2026, 11, 5, 9, 41, tzinfo=timezone.utc),
            mensaje_id="MSG-1",
            operador="operador-1",
            texto="x" * 1500,
            audio_url=None,
        )
        limitada, limites = limitar_respuesta(respuesta)
        self.assertEqual(len(limitada.texto), 1000)
        self.assertEqual([limite.motivo for limite in limites], ["texto_respuesta"])

    def test_items_y_observaciones_se_recortan(self):
        items = [
            ItemParte("B-101", "presion_descarga", 1.0, "bar", "x" * 600)
            for _ in range(30)
        ]
        limitados, limites = limitar_items(items)
        self.assertEqual(len(limitados), 24)
        self.assertTrue(all(len(item.observacion or "") <= 500 for item in limitados))
        motivos = {limite.motivo for limite in limites}
        self.assertEqual(motivos, {"items_por_nota", "observacion"})


class TestLimitesFotos(unittest.TestCase):
    def _descargar(self, datos, **kwargs):
        limites = []
        with patch(
            "urllib.request.build_opener",
            return_value=OpenerBytes(datos),
        ):
            foto = descargar_foto(
                "NOTA-FOTO",
                "/media/fotos/x.jpg",
                al_limitar=limites.append,
                **kwargs,
            )
        return foto, limites

    def test_foto_valida_pasa(self):
        foto, limites = self._descargar(_jpeg())
        try:
            self.assertIsNotNone(foto.ruta)
            self.assertIsNone(foto.error)
            self.assertEqual(limites, [])
            with Image.open(foto.ruta) as imagen:
                self.assertEqual(imagen.size, (200, 100))
        finally:
            if foto.ruta is not None:
                foto.ruta.unlink(missing_ok=True)

    def test_foto_con_cuerpo_corrupto_queda_pendiente_sin_excepcion(self):
        foto, limites = self._descargar(b"\xff\xd8\xff\xe0" + b"basura" * 20)
        self.assertIsNone(foto.ruta)
        self.assertIsNotNone(foto.error)
        self.assertEqual(limites, [])

    def test_png_bomba_se_rechaza_sin_agotar_memoria(self):
        foto, limites = self._descargar(_png_bomba())
        self.assertIsNone(foto.ruta)
        self.assertIsNotNone(foto.error)
        self.assertEqual(limites, [])

    def test_foto_que_excede_bytes_queda_pendiente_y_avisa(self):
        foto, limites = self._descargar(_jpeg(), max_bytes=100)
        self.assertIsNone(foto.ruta)
        self.assertTrue(foto.limitada)
        self.assertEqual([limite.motivo for limite in limites], ["foto_bytes"])

    def test_foto_que_excede_dimensiones_se_reduce_y_avisa(self):
        foto, limites = self._descargar(_jpeg(5000, 1000))
        try:
            self.assertIsNotNone(foto.ruta)
            self.assertTrue(foto.limitada)
            self.assertEqual([limite.motivo for limite in limites], ["foto_dimensiones"])
            with Image.open(foto.ruta) as imagen:
                self.assertLessEqual(max(imagen.size), 1600)
        finally:
            if foto.ruta is not None:
                foto.ruta.unlink(missing_ok=True)

    def test_nota_con_mas_de_ocho_fotos_se_recorta_y_avisa(self):
        nota = _nota(fotos=[f"/media/fotos/x/{i}.jpg" for i in range(9)])
        limitada, limites = limitar_nota(nota)
        self.assertEqual(len(limitada.fotos), 8)
        self.assertIn("fotos_por_nota", {limite.motivo for limite in limites})
        cliente = ClienteFalso()
        registro = RegistroDecisionesMemoria()
        avisar_limites(
            cliente.publicar,
            registro,
            nota_id=nota.id,
            limites=limites,
            ts=nota.ts,
        )
        self.assertEqual(cliente.publicados[0][0], Topicos.TABLET)
        self.assertTrue(registro.listar(nota.id))


class TestLimitePayloadMQTT(unittest.TestCase):
    def test_payload_grande_se_descarta_antes_de_parsear(self):
        cliente = ClienteMQTT(
            "localhost",
            1883,
            "test",
            max_payload_bytes=1024,
            registro=RegistroDecisionesMemoria(),
        )
        recibidas = []
        cliente.al_recibir_nota = recibidas.append
        mensaje = SimpleNamespace(
            topic=Topicos.RECORRIDAS,
            payload=b"x" * 2048,
        )
        cliente._on_message(None, None, mensaje)
        self.assertEqual(cliente.descartes_payload, 1)
        self.assertEqual(recibidas, [])
        decisiones = cliente._registro.listar(f"mqtt:{Topicos.RECORRIDAS}")
        self.assertEqual(decisiones[0].paso, "limite_payload")
        self.assertEqual(decisiones[0].argumentos["bytes"], 2048)


if __name__ == "__main__":
    unittest.main()
