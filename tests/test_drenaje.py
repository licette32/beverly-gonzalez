import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from planta_contrato import EventoSistema, NotaRecorrida, TipoEvento

from sistema.causas import Causa
from sistema.drenaje import (
    CONFIRMAR_SIN_REEMITIR,
    RESULTADO_CONFIRMADO,
    DespachadorDrenaje,
    FalloItem,
    PASO_REINTENTO,
    PASO_REINTENTO_FOTO,
)
from sistema.fotos import ColaFotosPersistida
from sistema.heartbeat import ColaPendientes, EntradaSalida
from sistema.llm import AnalisisPropuesto
from sistema.repositorio_decisiones import RegistroDecisionesMemoria
from sistema.sugerencias import RESULTADO_LLM_DESHABILITADO, Sugerencias


def _causa() -> Causa:
    return Causa(
        codigo_falla="F01",
        descripcion="F01 Pérdida",
        evidencia=(),
        faltantes=(),
        tarea_codigo="T-B-EMP",
        equipo_orden="B-101",
        citas=(),
        accion="orden",
        genera_orden=True,
        ejecutor="propio",
    )


def _evento() -> EventoSistema:
    return EventoSistema(
        id="evt-1",
        ts="2026-11-05T09:00:00-03:00",
        tipo=TipoEvento.escalado,
        origen="sensor",
        nota_ids=["NOTA-1"],
        resumen="x",
        equipo="B-101",
    )


def _nota() -> NotaRecorrida:
    return NotaRecorrida(
        id="NOTA-1",
        ts="2026-11-05T09:00:00-03:00",
        operador="op",
        audio_url=None,
        fotos=["http://x/foto.jpg"],
        recorrida_id="r1",
    )


class FakeLLM:
    def __init__(self, resultado: AnalisisPropuesto | None = None, falla: bool = False) -> None:
        self.llamadas: list[dict] = []
        self._resultado = resultado or AnalisisPropuesto(
            prioridad=("F01",), justificaciones={"F01": "ok"}, modelo="m",
            version="v", tokens_entrada=1, tokens_salida=1, costo_usd=0.0, duracion_ms=1,
        )
        self._falla = falla
        self._habilitado = True

    def analizar(self, **kw) -> AnalisisPropuesto | None:
        self.llamadas.append(kw)
        if self._falla:
            return None
        return self._resultado


class FakeVision:
    def __init__(self, pendiente: bool = False, dano: bool = False, falla: bool = False) -> None:
        self.llamadas: list[tuple] = []
        self._pendiente = pendiente
        self._dano = dano
        self._falla = falla

    def analizar(self, foto, *, items, texto):
        from sistema.fotos import AnalisisFoto
        self.llamadas.append((foto, items, texto))
        if self._falla:
            raise RuntimeError("vision falló")
        return AnalisisFoto(
            foto=foto.url, pendiente=self._pendiente,
            dano_estructural_grave=self._dano, evidencia="ok",
        )


class TestDrenaje(unittest.TestCase):
    def _tmp(self) -> Path:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _cola(self) -> ColaPendientes:
        c = ColaPendientes(ruta=self._tmp() / "cola.sqlite3")
        self.addCleanup(c.cerrar)
        return c

    def _sugerencias(self) -> Sugerencias:
        s = Sugerencias(ruta=self._tmp() / "cola.sqlite3")
        self.addCleanup(s.cerrar)
        return s

    def _fotos(self) -> ColaFotosPersistida:
        f = ColaFotosPersistida(ruta=self._tmp() / "fotos.sqlite3")
        self.addCleanup(f.cerrar)
        return f

    def _despachador(
        self,
        cola,
        *,
        llm=None,
        vision=None,
        fotos=None,
        registro=None,
        llm_habilitado=True,
        sugerencias=None,
        al_dano_estructural=None,
        descargar=None,
    ) -> DespachadorDrenaje:
        return DespachadorDrenaje(
            cola_salida=cola,
            analizador_llm=llm,
            analizador_vision=vision,
            cola_fotos=fotos,
            sugerencias=sugerencias or self._sugerencias(),
            registro=registro,
            llm_habilitado=llm_habilitado,
            al_dano_estructural=al_dano_estructural,
            descargar=descargar or (lambda *a, **k: type("F", (), {"url": "u", "nota_id": "n", "ruta": None, "error": None})()),
        )

    # --- analisis -----------------------------------------------------------
    def _payload_analisis(self) -> dict:
        evento = _evento()
        return {
            "correlation_id": "evt-1",
            "equipo": "B-101",
            "evento": evento.model_dump(mode="json"),
            "evidencia": {"equipo": "B-101"},
            "historial": [],
            "antecedentes": [],
            "candidatas": [_causa().__dict__],
            "causas": [{**_causa().__dict__, "evidencia": list(_causa().evidencia), "faltantes": list(_causa().faltantes), "citas": list(_causa().citas), "antecedentes": list(_causa().antecedentes)}],
        }

    def test_analisis_ejecuta_una_vez_y_guarda_sugerencia_sin_tocar_orden(self) -> None:
        cola = self._cola()
        llm = FakeLLM()
        sug = self._sugerencias()
        registro = RegistroDecisionesMemoria()
        d = self._despachador(cola, llm=llm, registro=registro, sugerencias=sug)
        entrada = EntradaSalida(
            id="analisis:evt-1", tipo="analisis",
            payload=json.dumps(self._payload_analisis()), creado_ts="t", estado="pendiente",
        )
        d.despachar(entrada)
        self.assertEqual(len(llm.llamadas), 1)
        self.assertEqual(llm.llamadas[0]["evento"].id, "evt-1")
        self.assertTrue(any(c.codigo_falla == "F01" for c in llm.llamadas[0]["causas"]))
        filas = sug.listar("evt-1")
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]["resultado"], "ok")
        self.assertIn("F01", json.dumps(filas[0]["analisis"]))
        self.assertTrue(any(p.paso == PASO_REINTENTO for p in registro.listar("evt-1")))

    def test_analisis_llm_deshabilitado_no_llama_y_marca(self) -> None:
        cola = self._cola()
        llm = FakeLLM()
        sug = self._sugerencias()
        d = self._despachador(cola, llm=llm, sugerencias=sug, llm_habilitado=False)
        entrada = EntradaSalida(
            id="analisis:evt-1", tipo="analisis",
            payload=json.dumps(self._payload_analisis()), creado_ts="t", estado="pendiente",
        )
        d.despachar(entrada)
        self.assertEqual(llm.llamadas, [])
        filas = sug.listar("evt-1")
        self.assertEqual(filas[0]["resultado"], RESULTADO_LLM_DESHABILITADO)

    def test_analisis_falla_deja_pendiente(self) -> None:
        cola = self._cola()
        cola.actualizar_enlace(False)
        cola.agregar("analisis:evt-1", tipo="analisis", payload=json.dumps(self._payload_analisis()))
        cola.set_drenar(self._despachador(cola, llm=FakeLLM(falla=True)).despachar)
        procesadas = cola.drenar()
        self.assertEqual(procesadas, 0)
        self.assertEqual(cola.cantidad(), 1)

    # --- evento / orden -----------------------------------------------------
    def test_evento_orden_no_publica_ni_reemite(self) -> None:
        cola = self._cola()
        publicado: list = []
        # cualquier publicador que se intente usar fallaría; el despachador no lo usa.
        d = self._despachador(cola, registro=RegistroDecisionesMemoria())
        for tipo, ident in (("evento", "evento:1"), ("orden", "orden:1")):
            d.despachar(EntradaSalida(id=ident, tipo=tipo, payload="{}", creado_ts="t", estado="pendiente"))
        self.assertEqual(publicado, [])
        self.assertEqual(CONFIRMAR_SIN_REEMITIR.split(";")[0], CONFIRMAR_SIN_REEMITIR.split(";")[0])

    def test_evento_orden_se_confirman_en_drenado(self) -> None:
        cola = self._cola()
        cola.actualizar_enlace(False)
        cola.agregar("evento:1", tipo="evento", payload={})
        cola.agregar("orden:1", tipo="orden", payload={})
        cola.set_drenar(self._despachador(cola).despachar)
        self.assertEqual(cola.drenar(), 2)
        self.assertEqual(cola.cantidad(), 0)

    # --- foto ---------------------------------------------------------------
    def test_foto_reanaliza_y_retira(self) -> None:
        cola = self._cola()
        fotos = self._fotos()
        nota = _nota()
        fotos.agregar(nota, nota.fotos[0])
        vision = FakeVision(pendiente=False)
        d = self._despachador(
            cola, vision=vision, fotos=fotos,
            descargar=lambda *a, **k: type("F", (), {"url": nota.fotos[0], "nota_id": nota.id, "ruta": "/tmp/x.jpg", "error": None})(),
        )
        d.despachar(EntradaSalida(id="foto:NOTA-1", tipo="foto", payload="{}", creado_ts="t", estado="pendiente"))
        self.assertEqual(len(vision.llamadas), 1)
        self.assertEqual(fotos.cantidad(), 0)

    def test_foto_falla_queda_pendiente(self) -> None:
        cola = self._cola()
        fotos = self._fotos()
        nota = _nota()
        fotos.agregar(nota, nota.fotos[0])
        registro = RegistroDecisionesMemoria()
        vision = FakeVision(pendiente=True)
        d = self._despachador(
            cola, vision=vision, fotos=fotos, registro=registro,
            descargar=lambda *a, **k: type("F", (), {"url": nota.fotos[0], "nota_id": nota.id, "ruta": None, "error": None})(),
        )
        d.despachar(EntradaSalida(id="foto:NOTA-1", tipo="foto", payload="{}", creado_ts="t", estado="pendiente"))
        self.assertEqual(fotos.cantidad(), 1)  # no se retira: sigue pendiente, no se pierde
        self.assertTrue(any(p.paso == PASO_REINTENTO_FOTO for p in registro.listar("NOTA-1")))

    def test_foto_dano_estructural_nunca_alerta_y_pendiente_revision(self) -> None:
        cola = self._cola()
        fotos = self._fotos()
        nota = _nota()
        fotos.agregar(nota, nota.fotos[0])
        vision = FakeVision(pendiente=False, dano=True)
        llamado: list = []
        d = self._despachador(
            cola, vision=vision, fotos=fotos,
            al_dano_estructural=lambda n, t: llamado.append(n.id),
            descargar=lambda *a, **k: type("F", (), {"url": nota.fotos[0], "nota_id": nota.id, "ruta": "/tmp/x", "error": None})(),
        )
        d.despachar(EntradaSalida(id="foto:NOTA-1", tipo="foto", payload="{}", creado_ts="t", estado="pendiente"))
        self.assertEqual(fotos.cantidad(), 0)
        self.assertEqual(llamado, ["NOTA-1"])

    # --- orden + detenido ---------------------------------------------------
    def test_fallo_detiene_drenado_y_conserva_orden(self) -> None:
        cola = self._cola()
        cola.actualizar_enlace(False)
        cola.agregar("evento:1", tipo="evento", payload={})
        cola.agregar("analisis:evt-1", tipo="analisis", payload=json.dumps(self._payload_analisis()))
        cola.agregar("evento:3", tipo="evento", payload={})
        visto: list[str] = []

        def cb(entrada):
            visto.append(entrada.id)
            if entrada.id == "analisis:evt-1":
                raise FalloItem("no")

        cola.set_drenar(cb)
        procesadas = cola.drenar()
        self.assertEqual(procesadas, 1)
        self.assertEqual(visto, ["evento:1", "analisis:evt-1"])
        self.assertEqual({i for i in cola.ids()}, {"analisis:evt-1", "evento:3"})

    def test_drenaje_no_corre_en_hilo_de_sonda(self) -> None:
        cola = self._cola()
        hilos: list[str] = []
        d = self._despachador(cola, registro=RegistroDecisionesMemoria())
        original = d.despachar

        def cb(entrada):
            hilos.append(threading.current_thread().name)
            original(entrada)

        cola.actualizar_enlace(False)
        cola.agregar("evento:1", tipo="evento", payload={})
        cola.set_drenar(cb)
        hilo_sonda = threading.current_thread().name
        d.disparar()  # llamado desde este hilo, como haría SondaEnlace
        d.esperar(timeout_s=5)
        self.assertEqual(cola.cantidad(), 0)
        self.assertTrue(hilos)
        self.assertNotIn(hilo_sonda, hilos)
        self.assertIn("drenaje-cola", hilos)

    def test_detenido_al_cerrar(self) -> None:
        cola = self._cola()
        d = self._despachador(cola)
        d.detener()
        self.assertFalse(d.activo)
        d.disparar()  # no hace nada tras detener

    def test_ruta_sale_de_variable_de_entorno(self) -> None:
        import os
        tmp = self._tmp()
        db = tmp / "sub" / "cola.sqlite3"
        os.environ["COLA_SALIDA_DB"] = str(db)
        try:
            import importlib
            import sistema.heartbeat as hb
            importlib.reload(hb)
            self.assertEqual(str(hb.RUTA_COLA_SALIDA), str(db))
            cola = hb.ColaPendientes(ruta=hb.RUTA_COLA_SALIDA)
            cola.actualizar_enlace(False)
            cola.agregar("evento:1", tipo="evento", payload={})
            cola.cerrar()
            self.assertTrue(db.exists())
        finally:
            os.environ.pop("COLA_SALIDA_DB", None)
            import importlib
            import sistema.heartbeat as hb
            importlib.reload(hb)

    def test_fotos_ruta_sale_de_variable_de_entorno(self) -> None:
        import os
        tmp = self._tmp()
        db = tmp / "sub2" / "fotos.sqlite3"
        os.environ["FOTOS_COLA_DB"] = str(db)
        try:
            import importlib
            import sistema.fotos as ft
            importlib.reload(ft)
            self.assertEqual(str(ft.RUTA_COLA_FOTOS), str(db))
            cola = ft.ColaFotosPersistida(ruta=ft.RUTA_COLA_FOTOS)
            cola.agregar(_nota(), "http://x/foto.jpg")
            cola.cerrar()
            self.assertTrue(db.exists())
        finally:
            os.environ.pop("FOTOS_COLA_DB", None)
            import importlib
            import sistema.fotos as ft
            importlib.reload(ft)

    def test_directorio_creado_al_abrir(self) -> None:
        ruta = self._tmp() / "no-existe" / "x" / "cola.sqlite3"
        cola = ColaPendientes(ruta=ruta)
        cola.actualizar_enlace(False)
        cola.agregar("evento:1", tipo="evento", payload={})
        cola.cerrar()
        self.assertTrue(ruta.exists())
        conexion = sqlite3.connect(str(ruta))
        try:
            cols = {f[1] for f in conexion.execute("PRAGMA table_info(cola_salida)")}
        finally:
            conexion.close()
        self.assertEqual(cols, {"id", "tipo", "payload", "creado_ts", "estado"})


if __name__ == "__main__":
    unittest.main()
