from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from planta_contrato import EstadoOrden, OrdenSistema, Repuesto

from sistema import cli
from sistema.habilita import (
    ErrorHabilita,
    calcular_habilita,
    cargar_precios,
    lista_para,
    motivo_sugerido,
)
from sistema.repositorio_habilitas import (
    ErrorHabilitaNumero,
    RepositorioHabilitasMemoria,
    RepositorioHabilitasPostgres,
    numero_habilita,
)
from test_cli import ClienteFalso, RepositorioOrdenesFalso

RAIZ = Path(__file__).resolve().parents[1]
CURSO = RAIZ.parent / "novit-curso" / "academia2026-tp"
CIERRES = CURSO / "datos" / "documentos" / "contrato" / "cierres_ejemplo.json"
FRAGMENTOS = CURSO / "datos" / "documentos" / "fragmentos.jsonl"
ARCHIVO_PRECIOS = RAIZ / "agente" / "datos" / "precios_contrato.yaml"

SALTAR_CURSO = pytest.mark.skipif(
    not CIERRES.exists(), reason="cierres de ejemplo del curso no disponibles"
)
SALTAR_FRAGMENTOS = pytest.mark.skipif(
    not FRAGMENTOS.exists(), reason="fragmentos del curso no disponibles"
)

EJEMPLOS = json.loads(CIERRES.read_text(encoding="utf-8")) if CIERRES.exists() else []


class ErrorCuerpoFalso(Exception):
    pass


class CursorFalso:
    def __init__(self, fallar_insertar: bool) -> None:
        self.fallar_insertar = fallar_insertar
        self.ultimo_sql = ""

    def __enter__(self):
        return self

    def __exit__(self, tipo, valor, traza):
        return False

    def execute(self, sql, params=None):
        self.ultimo_sql = sql
        if self.fallar_insertar and "INSERT INTO habilitas" in sql:
            raise ErrorCuerpoFalso("falló insertar")

    def fetchone(self):
        if "nextval" in self.ultimo_sql:
            return (13,)
        return None

    def fetchall(self):
        return []


class ConexionFalsa:
    def __init__(self, fallar_insertar: bool = True) -> None:
        self.fallar_insertar = fallar_insertar

    def __enter__(self):
        return self

    def __exit__(self, tipo, valor, traza):
        return False

    def cursor(self):
        return CursorFalso(self.fallar_insertar)


class PsycopgFalso:
    def __init__(self, fallos_conexion: int = 0, fallar_insertar: bool = True) -> None:
        self.fallos_conexion = fallos_conexion
        self.fallar_insertar = fallar_insertar
        self.intentos = 0

    def connect(self, dsn, connect_timeout=2):
        self.intentos += 1
        if self.intentos <= self.fallos_conexion:
            raise OSError("sin enlace")
        return ConexionFalsa(self.fallar_insertar)


def orden_desde_ejemplo(ejemplo: dict) -> OrdenSistema:
    return OrdenSistema(
        id=ejemplo["orden_id"],
        ts=datetime.fromisoformat(ejemplo["fecha_inicio"]),
        estado=EstadoOrden.ejecutada,
        equipo=ejemplo["equipo"],
        evento_ids=[],
        tareas=list(ejemplo["tareas"]),
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="Servipat",
        repuestos=[Repuesto(**repuesto) for repuesto in ejemplo["repuestos_orden"]],
    )


def ejemplo_por_id(orden_id: str) -> dict:
    return next(ejemplo for ejemplo in EJEMPLOS if ejemplo["orden_id"] == orden_id)


def banderas_desde_ejemplo(ejemplo: dict) -> dict:
    precios = cargar_precios()
    banderas: dict = {
        "horas_declaradas": ejemplo["horas_declaradas"],
        "horas_registro": ejemplo["horas_registro_ingreso"],
        "repuestos_declarados": ejemplo["repuestos_declarados"],
    }
    correcta, _ = lista_para(ejemplo["fecha_inicio"], precios)
    if ejemplo["lista_aplicada"] != correcta:
        banderas["lista_declarada"] = ejemplo["lista_aplicada"]
    else:
        cantidad = 3 if ejemplo["tareas"] == ["I-VIB"] else 1
        for nombre, datos_lista in precios["listas"].items():
            precio = datos_lista["precios"][ejemplo["item_contrato"]]["precio"]
            if (
                nombre != correcta
                and abs(precio * cantidad - ejemplo["monto_declarado_usd"]) < 0.005
            ):
                banderas["lista_declarada"] = nombre
                break
    declarado = ejemplo["monto_declarado_usd"]
    habilita = ejemplo["monto_habilita_usd"]
    residual = declarado - habilita
    precio_movilizacion = precios["listas"][correcta]["precios"]["SVP-06"]["precio"]
    if abs(residual - precio_movilizacion) < 0.005:
        banderas["movilizacion"] = True
    porcentaje = precios["reglas"]["recargo_fuera_horario"]["porcentaje"] / 100
    if abs(residual - habilita * porcentaje) < 0.005:
        banderas["recargo_fuera_horario"] = True
    return banderas


@SALTAR_CURSO
@pytest.mark.parametrize("ejemplo", EJEMPLOS, ids=lambda ejemplo: ejemplo["orden_id"])
def test_montos_y_listas_de_los_12_cierres(ejemplo):
    resultado = calcular_habilita(
        orden_desde_ejemplo(ejemplo), ejemplo["fecha_inicio"]
    )
    assert resultado.monto == pytest.approx(ejemplo["monto_habilita_usd"])
    assert resultado.lista_aplicada == ejemplo["lista_aplicada"]
    assert resultado.exclusiones == ()


EJEMPLOS_CONCILIACION = [
    pytest.param(
        ejemplo,
        id=ejemplo["orden_id"],
        marks=pytest.mark.xfail(
            ejemplo["orden_id"] == "OT-24-0015",
            reason=(
                "el generador del curso usa SVP-04 de 2025 en una orden de 2024; "
                "714 = 10,5 h × 68"
            ),
            raises=AssertionError,
            strict=True,
        ),
    )
    for ejemplo in EJEMPLOS
]


@SALTAR_CURSO
@pytest.mark.parametrize("ejemplo", EJEMPLOS_CONCILIACION)
def test_conciliacion_con_datos_del_curso(ejemplo):
    banderas = banderas_desde_ejemplo(ejemplo)
    resultado = calcular_habilita(
        orden_desde_ejemplo(ejemplo), ejemplo["fecha_inicio"], **banderas
    )
    assert resultado.monto == pytest.approx(ejemplo["monto_habilita_usd"])
    assert resultado.lista_aplicada == ejemplo["lista_aplicada"]
    if ejemplo["orden_id"] == "OT-24-0015":
        horas = next(
            exclusion
            for exclusion in resultado.exclusiones
            if exclusion["motivo"] == "horas_no_autorizadas"
        )
        assert horas["monto"] == pytest.approx(577.5)
    total = sum(float(exclusion["monto"]) for exclusion in resultado.exclusiones)
    assert total == pytest.approx(
        ejemplo["monto_declarado_usd"] - ejemplo["monto_habilita_usd"]
    )


CASOS_EXCLUSION = (
    (
        "OT-24-0010",
        {"lista_declarada": "CT-SVP-2025"},
        "lista_no_correspondiente",
        120.0,
    ),
    (
        "OT-24-0015",
        {"horas_declaradas": 26.5, "horas_registro": 17.5},
        "horas_no_autorizadas",
        577.5,
    ),
    (
        "OT-25-0004",
        {"repuestos_declarados": [{"codigo": "TX-SELLO-CAR", "cantidad": 1}]},
        "repuesto_no_autorizado",
        341.0,
    ),
    (
        "OT-25-0026",
        {
            "repuestos_declarados": [{"codigo": "ACO-ELAST-90", "cantidad": 2}],
            "repuestos_operadora": ["ACO-ELAST-90"],
        },
        "repuesto_operadora",
        165.0,
    ),
    (
        "OT-25-0036",
        {"movilizacion": True},
        "movilizacion_no_correspondiente",
        180.0,
    ),
    (
        "OT-25-0110",
        {"recargo_fuera_horario": True},
        "recargo_no_autorizado",
        480.0,
    ),
    (
        "OT-26-0061",
        {"repuestos_declarados": [{"codigo": "TX-SELLO-CAR", "cantidad": 1}]},
        "repuesto_no_autorizado",
        341.0,
    ),
)


@SALTAR_CURSO
@pytest.mark.parametrize(
    ("orden_id", "banderas", "motivo", "monto"),
    CASOS_EXCLUSION,
    ids=[caso[0] for caso in CASOS_EXCLUSION],
)
def test_exclusiones_con_banderas_explicitas(orden_id, banderas, motivo, monto):
    ejemplo = ejemplo_por_id(orden_id)
    resultado = calcular_habilita(
        orden_desde_ejemplo(ejemplo), ejemplo["fecha_inicio"], **banderas
    )
    encontradas = [
        exclusion for exclusion in resultado.exclusiones if exclusion["motivo"] == motivo
    ]
    assert len(encontradas) == 1
    assert encontradas[0]["monto"] == pytest.approx(monto)


def test_exclusion_de_equipos_declarados_por_encima_de_la_orden():
    orden = OrdenSistema(
        id="O-EQUIPOS",
        ts=datetime(2026, 11, 19, tzinfo=timezone.utc),
        estado=EstadoOrden.ejecutada,
        equipo="PLANTA",
        tareas=["I-VIB"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="Servipat",
    )
    resultado = calcular_habilita(orden, orden.ts, equipos_declarados=4)
    encontradas = [
        exclusion
        for exclusion in resultado.exclusiones
        if exclusion["motivo"] == "equipos_no_ordenados"
    ]
    assert len(encontradas) == 1
    assert encontradas[0]["monto"] == 320


def orden_ivib() -> OrdenSistema:
    return OrdenSistema(
        id="O-IVIB",
        ts=datetime(2025, 5, 12, tzinfo=timezone.utc),
        estado=EstadoOrden.ejecutada,
        equipo="PLANTA",
        tareas=["I-VIB"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="Servipat",
    )


def test_ivib_horas_declaradas_sin_registro_es_aviso_sin_descuento():
    orden = orden_ivib()
    resultado = calcular_habilita(orden, orden.ts, horas_declaradas=3.5)
    assert resultado.exclusiones == ()
    assert resultado.avisos == (
        {
            "motivo": "horas_no_verificables",
            "horas": 0.5,
            "detalle": "Se declararon 3.5 h y las incluidas son 3 h",
        },
    )
    assert all("monto" not in aviso for aviso in resultado.avisos)


def test_ivib_registro_confirma_horas_sin_aviso_ni_exclusion():
    orden = orden_ivib()
    resultado = calcular_habilita(
        orden, orden.ts, horas_declaradas=3.5, horas_registro=3.5
    )
    assert resultado.exclusiones == ()
    assert resultado.avisos == ()


def test_ivib_registro_inferior_a_declaradas_descuenta_horas_no_autorizadas():
    orden = orden_ivib()
    resultado = calcular_habilita(
        orden, orden.ts, horas_declaradas=3.5, horas_registro=3.0
    )
    assert resultado.avisos == ()
    assert len(resultado.exclusiones) == 1
    exclusion = resultado.exclusiones[0]
    assert exclusion["motivo"] == "horas_no_autorizadas"
    assert exclusion["horas"] == 0.5
    assert exclusion["monto"] == 34.0


def test_habilita_toma_datos_declarados_del_cierre(capsys):
    orden = OrdenSistema(
        id="O-1",
        ts=datetime(2024, 12, 1, tzinfo=timezone.utc),
        estado=EstadoOrden.ejecutada,
        equipo="B-101",
        tareas=["T-B-ROD"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="Servipat",
    )
    parte = {
        "horas": 26.5,
        "repuestos": [{"codigo": "TX-SELLO-CAR", "cantidad": 1}],
    }
    cierres = SimpleNamespace(
        listar_por_orden=lambda orden_id: [SimpleNamespace(parte=parte)]
    )
    codigo = cli.main(
        ["habilita", "O-1"],
        repositorio=RepositorioOrdenesFalso(orden),
        repositorio_cierres=cierres,
    )
    salida = json.loads(capsys.readouterr().out)
    montos = {
        exclusion["motivo"]: exclusion["monto"] for exclusion in salida["exclusiones"]
    }
    assert codigo == 0
    assert salida["monto"] == 980
    assert salida["fuente_exclusiones"] == "cierres.parte"
    assert salida["datos_declarados"] == parte
    assert montos == {"repuesto_no_autorizado": 341.0}
    assert sum(montos.values()) == 341.0
    assert salida["avisos"] == [
        {
            "motivo": "horas_no_verificables",
            "horas": 10.5,
            "detalle": "Se declararon 26.5 h y las incluidas son 16 h",
        }
    ]
    assert salida["rotulo_avisos"] == "no verificable, no se descuenta"
    assert "Avisos (no verificable, no se descuenta):" in salida["motivo_sugerido"]


@SALTAR_CURSO
def test_motivo_sugerido_enumera_exclusiones_y_total():
    ejemplo = ejemplo_por_id("OT-24-0010")
    resultado = calcular_habilita(
        orden_desde_ejemplo(ejemplo),
        ejemplo["fecha_inicio"],
        **banderas_desde_ejemplo(ejemplo),
    )
    sugerido = motivo_sugerido(resultado, ejemplo["monto_declarado_usd"])
    assert "- lista_no_correspondiente: 120.00 —" in sugerido
    assert "Se declaró CT-SVP-2025; corresponde CT-SVP-2022" in sugerido
    assert "Total: declarado 960.00; calculado 840.00; diferencia 120.00" in sugerido


def test_observar_desde_habilita_y_prioridad_del_motivo_manual():
    orden = OrdenSistema(
        id="O-1",
        ts=datetime(2025, 5, 12, tzinfo=timezone.utc),
        estado=EstadoOrden.ejecutada,
        equipo="PLANTA",
        tareas=["I-VIB"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="Servipat",
    )
    parte = {"horas": 3.0, "repuestos": [{"codigo": "TX-SELLO-CAR", "cantidad": 1}]}
    cierres = SimpleNamespace(
        listar_por_orden=lambda orden_id: [SimpleNamespace(parte=parte)]
    )
    repositorio = RepositorioOrdenesFalso(orden)
    codigo = cli.main(
        ["observar", "O-1", "--por", "LICETTE", "--desde-habilita"],
        repositorio=repositorio,
        cliente=ClienteFalso(),
        repositorio_cierres=cierres,
    )
    assert codigo == 0
    assert repositorio.orden.estado is EstadoOrden.observada
    assert "- repuesto_no_autorizado: 341.00 —" in repositorio.orden.motivo
    assert "Total: declarado no informado; calculado 960.00" in repositorio.orden.motivo

    repositorio_manual = RepositorioOrdenesFalso(orden)
    codigo = cli.main(
        [
            "observar",
            "O-1",
            "--por",
            "LICETTE",
            "--motivo",
            "manual",
            "--desde-habilita",
        ],
        repositorio=repositorio_manual,
        cliente=ClienteFalso(),
        repositorio_cierres=cierres,
    )
    assert codigo == 0
    assert repositorio_manual.orden.motivo == "manual"


def test_observar_desde_habilita_muestra_avisos_en_seccion_aparte():
    parte = {"horas": 3.5, "repuestos": []}
    cierres = SimpleNamespace(
        listar_por_orden=lambda orden_id: [SimpleNamespace(parte=parte)]
    )
    repositorio = RepositorioOrdenesFalso(orden_ivib())
    codigo = cli.main(
        ["observar", "O-IVIB", "--por", "LICETTE", "--desde-habilita"],
        repositorio=repositorio,
        cliente=ClienteFalso(),
        repositorio_cierres=cierres,
    )
    motivo = repositorio.orden.motivo
    assert codigo == 0
    assert "- sin exclusiones" in motivo
    assert "Avisos (no verificable, no se descuenta):" in motivo
    assert "- horas_no_verificables: 0.50 h —" in motivo
    assert "horas_no_autorizadas" not in motivo


@SALTAR_CURSO
def test_la_cantidad_declarada_no_modifica_el_calculo(capsys):
    ejemplo = EJEMPLOS[0]
    esperado = calcular_habilita(
        orden_desde_ejemplo(ejemplo), ejemplo["fecha_inicio"]
    )
    alterado = dict(ejemplo, monto_declarado_usd=999999.0)
    recalculado = calcular_habilita(
        orden_desde_ejemplo(alterado), alterado["fecha_inicio"]
    )
    assert recalculado.monto == esperado.monto
    assert recalculado.lista_aplicada == esperado.lista_aplicada

    repositorio = RepositorioOrdenesFalso(orden_desde_ejemplo(ejemplo))
    codigo = cli.main(
        ["habilita", ejemplo["orden_id"], "--declarado", "999999"],
        repositorio=repositorio,
    )
    salida = json.loads(capsys.readouterr().out)
    assert codigo == 0
    assert salida["monto"] == pytest.approx(esperado.monto)
    assert salida["motivo_sugerido"] != "Sin diferencias"
    assert isinstance(salida["exclusiones"], list)


def test_certificar_rechaza_monto_declarado_distinto(capsys):
    repositorio = RepositorioOrdenesFalso(
        OrdenSistema(
            id="O-1",
            ts=datetime(2026, 11, 19, tzinfo=timezone.utc),
            estado=EstadoOrden.ejecutada,
            equipo="B-101",
            tareas=["T-B-ROD"],
            detiene_equipo=False,
            reduce_inyeccion=False,
            ejecutor="Servipat",
        )
    )
    habilitas = RepositorioHabilitasMemoria()
    comun = ["certificar", "O-1", "--por", "LICETTE"]

    codigo = cli.main(
        [*comun, "--monto", "999999"],
        repositorio=repositorio,
        cliente=ClienteFalso(),
        repositorio_habilitas=habilitas,
    )
    assert codigo == 1
    assert "difiere del calculado 1150.00" in capsys.readouterr().err
    assert habilitas.listar() == ()
    assert repositorio.orden.estado is EstadoOrden.ejecutada

    codigo = cli.main(
        [*comun, "--monto", "1150"],
        repositorio=repositorio,
        cliente=ClienteFalso(),
        repositorio_habilitas=habilitas,
    )
    assert codigo == 0
    assert repositorio.orden.monto_habilita_usd == 1150


def test_numeracion_idempotente_y_secuencia_desde_13():
    habilitas = RepositorioHabilitasMemoria()
    assert habilitas.asignar("O-1", 2026) == 13
    assert habilitas.asignar("O-1", 2026) == 13
    assert habilitas.asignar("O-2", 2026) == 14
    assert numero_habilita(13, 2026) == "HAB-2026-0013"
    assert [fila.numero for fila in habilitas.listar()] == [13, 14]


def test_error_del_cuerpo_no_se_reintenta(monkeypatch):
    falso = PsycopgFalso()
    monkeypatch.setattr(
        RepositorioHabilitasPostgres, "_psycopg", staticmethod(lambda: falso)
    )
    repositorio = RepositorioHabilitasPostgres("dsn-falso")

    with pytest.raises(ErrorHabilitaNumero) as error:
        repositorio.asignar("O-1", 2026)

    assert isinstance(error.value.causa, ErrorCuerpoFalso)
    assert falso.intentos == 1


def test_reintenta_solo_la_conexion(monkeypatch):
    falso = PsycopgFalso(fallos_conexion=1, fallar_insertar=False)
    monkeypatch.setattr(
        RepositorioHabilitasPostgres, "_psycopg", staticmethod(lambda: falso)
    )
    repositorio = RepositorioHabilitasPostgres("dsn-falso")

    assert repositorio.asignar("O-1", 2026) == 13
    assert falso.intentos == 2


def test_certificar_no_asigna_numero_fuera_de_ejecutada_o_de_contratista():
    ordenes = (
        OrdenSistema(
            id="O-PROPIA",
            ts=datetime(2026, 11, 19, tzinfo=timezone.utc),
            estado=EstadoOrden.ejecutada,
            equipo="B-101",
            tareas=["T-B-ROD"],
            detiene_equipo=False,
            reduce_inyeccion=False,
            ejecutor="propio",
        ),
        OrdenSistema(
            id="O-APROBADA",
            ts=datetime(2026, 11, 19, tzinfo=timezone.utc),
            estado=EstadoOrden.aprobada,
            equipo="B-101",
            tareas=["T-B-ROD"],
            detiene_equipo=False,
            reduce_inyeccion=False,
            ejecutor="Servipat",
        ),
    )
    for orden in ordenes:
        repositorio = RepositorioOrdenesFalso(orden)
        habilitas = RepositorioHabilitasMemoria()
        codigo = cli.main(
            ["certificar", orden.id, "--por", "LICETTE"],
            repositorio=repositorio,
            cliente=ClienteFalso(),
            repositorio_habilitas=habilitas,
        )
        assert codigo == 1
        assert habilitas.listar() == ()
        assert repositorio.guardados == []


def test_observar_sin_motivo_falla_en_la_cli():
    repositorio = RepositorioOrdenesFalso(
        OrdenSistema(
            id="O-1",
            ts=datetime(2026, 11, 19, tzinfo=timezone.utc),
            estado=EstadoOrden.ejecutada,
            equipo="B-101",
            tareas=["T-B-ROD"],
            detiene_equipo=False,
            reduce_inyeccion=False,
            ejecutor="Servipat",
        )
    )
    codigo = cli.main(
        ["observar", "O-1", "--por", "LICETTE", "--motivo", ""],
        repositorio=repositorio,
        cliente=ClienteFalso(),
    )
    assert codigo == 1
    assert repositorio.guardados == []


def test_tarea_sin_item_de_precio_falla():
    orden = OrdenSistema(
        id="O-1",
        ts=datetime(2026, 11, 19, tzinfo=timezone.utc),
        estado=EstadoOrden.ejecutada,
        equipo="B-101",
        tareas=["I-VAL"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="Servipat",
    )
    with pytest.raises(ErrorHabilita, match="sin ítem de precio"):
        calcular_habilita(orden, orden.ts)


def test_listas_2022_y_2025_por_fecha_inicio():
    base = dict(
        id="O-1",
        estado=EstadoOrden.ejecutada,
        equipo="PLANTA",
        tareas=["I-VIB"],
        detiene_equipo=False,
        reduce_inyeccion=False,
        ejecutor="Servipat",
    )
    anterior = OrdenSistema(
        **base, ts=datetime(2024, 12, 31, tzinfo=timezone.utc)
    )
    vigente = OrdenSistema(
        **base, ts=datetime(2025, 1, 1, tzinfo=timezone.utc)
    )
    resultado_anterior = calcular_habilita(anterior, anterior.ts)
    resultado_vigente = calcular_habilita(vigente, vigente.ts)
    assert resultado_anterior.lista_aplicada == "CT-SVP-2022"
    assert resultado_anterior.monto == 840
    assert resultado_vigente.lista_aplicada == "CT-SVP-2025"
    assert resultado_vigente.monto == 960


@SALTAR_FRAGMENTOS
def test_precios_y_cantidad_citados_en_fragmentos():
    fragmentos = {}
    for linea in FRAGMENTOS.read_text(encoding="utf-8").splitlines():
        if not linea.strip():
            continue
        fragmento = json.loads(linea)
        fragmentos[fragmento["id"]] = fragmento["texto"]
    datos = cargar_precios(ARCHIVO_PRECIOS)

    for lista in datos["listas"].values():
        for codigo, fila in lista["precios"].items():
            cita = fila["cita"]
            assert cita in fragmentos
            precio_formateado = f"USD {fila['precio']:,}".replace(",", ".")
            assert precio_formateado in fragmentos[cita], (codigo, cita)
            assert codigo in fragmentos[cita]

    cita_cantidad = datos["cantidades"]["I-VIB"]["cita"]
    assert "tres bombas" in fragmentos[cita_cantidad]
