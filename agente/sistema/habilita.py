from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import yaml
from planta_contrato import OrdenSistema

RAIZ = Path(__file__).resolve().parents[2]
ARCHIVO_PRECIOS = RAIZ / "agente" / "datos" / "precios_contrato.yaml"
ROTULO_AVISOS = "no verificable, no se descuenta"


class ErrorHabilita(Exception):
    pass


@dataclass(frozen=True)
class ResultadoHabilita:
    monto: float
    desglose: tuple[dict[str, Any], ...]
    exclusiones: tuple[dict[str, Any], ...]
    avisos: tuple[dict[str, Any], ...]
    lista_aplicada: str
    items_aplicados: tuple[str, ...]
    fecha_inicio: date


def cargar_precios(ruta: Path | None = None) -> dict[str, Any]:
    destino = ARCHIVO_PRECIOS if ruta is None else Path(ruta)
    with destino.open(encoding="utf-8") as archivo:
        datos = yaml.safe_load(archivo)
    if not isinstance(datos, dict):
        raise ErrorHabilita(f"archivo de precios inválido: {destino}")
    return datos


def fecha_de_inicio(valor: date | datetime | str) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, str):
        texto = valor.strip()
        if texto.endswith("Z"):
            texto = texto[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(texto).date()
        except ValueError as exc:
            raise ErrorHabilita(f"fecha_inicio inválida: {valor}") from exc
    raise ErrorHabilita(f"fecha_inicio inválida: {valor!r}")


def fecha_inicio_orden(orden: OrdenSistema, repositorio: Any | None = None) -> date:
    if repositorio is not None:
        for nombre in ("fecha_inicio", "primera_publicacion"):
            metodo = getattr(repositorio, nombre, None)
            if callable(metodo):
                valor = metodo(orden.id)
                if valor is not None:
                    return fecha_de_inicio(valor)
    return fecha_de_inicio(orden.ts)


def lista_para(fecha: date | datetime | str, precios: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    datos = cargar_precios() if precios is None else precios
    fecha_normalizada = fecha_de_inicio(fecha)
    vigencia = datos["vigencia"]
    corte = fecha_de_inicio(vigencia["corte"])
    nombre = vigencia["vigente"] if fecha_normalizada >= corte else vigencia["anterior"]
    return nombre, datos["listas"][nombre]


def item_para(tarea: str, precios: dict[str, Any] | None = None) -> str:
    datos = cargar_precios() if precios is None else precios
    try:
        return datos["tareas"][tarea]
    except KeyError as exc:
        raise ErrorHabilita(f"sin ítem de precio para la tarea {tarea}") from exc


def numero_equipos(tarea: str, item: str, precios: dict[str, Any] | None = None) -> int:
    datos = cargar_precios() if precios is None else precios
    regla = datos.get("cantidades", {}).get(tarea)
    if regla is None:
        return 1
    return int(regla["por_tarea"])


def _cantidades_repuestos(repuestos: Iterable[Any] | None) -> dict[str, float]:
    cantidades: dict[str, float] = {}
    for repuesto in repuestos or ():
        if isinstance(repuesto, dict):
            codigo = str(repuesto["codigo"])
            cantidad = float(repuesto.get("cantidad", 1))
        else:
            codigo = str(repuesto.codigo)
            cantidad = float(repuesto.cantidad)
        cantidades[codigo] = cantidades.get(codigo, 0.0) + cantidad
    return cantidades


def _costo_repuesto(codigo: str, precios: dict[str, Any]) -> float:
    try:
        return float(precios["repuestos_costo"][codigo]["costo_usd"])
    except KeyError as exc:
        raise ErrorHabilita(f"sin costo en materiales para el repuesto {codigo}") from exc


def calcular_habilita(
    orden: OrdenSistema,
    fecha_inicio: date | datetime | str,
    *,
    horas_registro: float | None = None,
    horas_declaradas: float | None = None,
    repuestos_declarados: Iterable[Any] | None = None,
    repuestos_autorizados: Iterable[Any] | None = None,
    repuestos_operadora: Iterable[str] | None = None,
    equipos_declarados: int | None = None,
    movilizacion: bool = False,
    recargo_fuera_horario: bool = False,
    lista_declarada: str | None = None,
    precios: dict[str, Any] | None = None,
) -> ResultadoHabilita:
    datos = cargar_precios() if precios is None else precios
    fecha = fecha_de_inicio(fecha_inicio)
    lista, datos_lista = lista_para(fecha, datos)
    tareas = list(orden.tareas)
    if not tareas:
        raise ErrorHabilita("la orden no tiene tareas")

    desglose: list[dict[str, Any]] = []
    items: list[str] = []
    horas_incluidas = 0.0
    monto = 0.0
    for tarea in tareas:
        item = item_para(tarea, datos)
        try:
            fila = datos_lista["precios"][item]
        except KeyError as exc:
            raise ErrorHabilita(f"el ítem {item} no existe en la lista {lista}") from exc
        cantidad = numero_equipos(tarea, item, datos)
        precio = float(fila["precio"])
        subtotal = round(precio * cantidad, 2)
        incluidas = float(fila.get("horas_incluidas") or 0) * cantidad
        horas_incluidas += incluidas
        monto += subtotal
        desglose.append(
            {
                "tarea": tarea,
                "item": item,
                "unidad": fila["unidad"],
                "cantidad": cantidad,
                "precio_unitario": precio,
                "subtotal": subtotal,
                "cita": fila.get("cita", datos_lista["cita"]),
            }
        )
        items.append(item)
    monto = round(monto, 2)

    exclusiones: list[dict[str, Any]] = []
    avisos: list[dict[str, Any]] = []
    if lista_declarada is not None and lista_declarada != lista:
        precios_declarados = (
            datos.get("listas", {}).get(lista_declarada, {}).get("precios", {})
        )
        detalles: list[str] = []
        diferencia = 0.0
        for fila in desglose:
            precio_declarado = float(
                precios_declarados.get(fila["item"], {}).get(
                    "precio", fila["precio_unitario"]
                )
            )
            precio_aplicado = float(fila["precio_unitario"])
            diferencia += abs(precio_declarado - precio_aplicado) * fila["cantidad"]
            detalles.append(
                f"{fila['item']} {fila['cantidad']}×({precio_declarado:.2f}-{precio_aplicado:.2f})"
            )
        exclusiones.append(
            {
                "motivo": "lista_no_correspondiente",
                "monto": round(diferencia, 2),
                "detalle": (
                    f"Se declaró {lista_declarada}; corresponde {lista} por inicio "
                    f"{fecha.isoformat()} ({', '.join(detalles)})"
                ),
            }
        )

    if movilizacion:
        tarifa_movilizacion = float(datos_lista["precios"]["SVP-06"]["precio"])
        exclusiones.append(
            {
                "motivo": "movilizacion_no_correspondiente",
                "monto": tarifa_movilizacion,
                "detalle": "SVP-06 solo corresponde a trabajos por hora; el precio aplicado la incluye",
            }
        )

    if recargo_fuera_horario:
        porcentaje = float(datos["reglas"]["recargo_fuera_horario"]["porcentaje"])
        exclusiones.append(
            {
                "motivo": "recargo_no_autorizado",
                "monto": round(monto * porcentaje / 100, 2),
                "detalle": "El recargo requiere pedido de la operadora",
            }
        )

    if equipos_declarados is not None:
        permitidos = sum(
            numero_equipos(tarea, item, datos) for tarea, item in zip(tareas, items)
        )
        if equipos_declarados > permitidos and items:
            precio_unitario = float(datos_lista["precios"][items[0]]["precio"])
            exclusiones.append(
                {
                    "motivo": "equipos_no_ordenados",
                    "monto": round((equipos_declarados - permitidos) * precio_unitario, 2),
                    "equipos": equipos_declarados - permitidos,
                    "detalle": f"Se declararon {equipos_declarados} equipos y la orden cubre {permitidos}",
                }
            )

    horas = horas_declaradas if horas_declaradas is not None else horas_registro
    if horas is not None:
        horas = float(horas)
        motivo = None
        if horas_registro is not None and horas > float(horas_registro) + 1e-9:
            motivo = "horas_no_autorizadas"
        elif horas_registro is None and horas > horas_incluidas + 1e-9:
            motivo = "horas_no_verificables"
        if motivo is not None:
            exceso = max(0.0, horas - horas_incluidas)
            if exceso > 1e-9:
                detalle = (
                    f"Se declararon {horas:g} h y las incluidas son {horas_incluidas:g} h"
                )
                if motivo == "horas_no_verificables":
                    avisos.append(
                        {
                            "motivo": motivo,
                            "horas": round(exceso, 2),
                            "detalle": detalle,
                        }
                    )
                else:
                    tarifa = float(datos_lista["precios"]["SVP-04"]["precio"])
                    exclusiones.append(
                        {
                            "motivo": motivo,
                            "monto": round(exceso * tarifa, 2),
                            "horas": round(exceso, 2),
                            "detalle": detalle,
                        }
                    )

    autorizados = _cantidades_repuestos(orden.repuestos)
    for codigo, cantidad in _cantidades_repuestos(repuestos_autorizados).items():
        autorizados[codigo] = autorizados.get(codigo, 0.0) + cantidad
    declarados = (
        autorizados
        if repuestos_declarados is None
        else _cantidades_repuestos(repuestos_declarados)
    )
    operadora = set(repuestos_operadora or ())
    porcentaje_repuesto = float(datos["reglas"]["repuestos"]["porcentaje_costo"])
    for codigo, cantidad in sorted(declarados.items()):
        extra = max(0.0, cantidad - autorizados.get(codigo, 0.0))
        if codigo in operadora:
            motivo = "repuesto_operadora"
        else:
            motivo = "repuesto_no_autorizado"
        if extra <= 1e-9:
            continue
        costo = _costo_repuesto(codigo, datos)
        exclusiones.append(
            {
                "motivo": motivo,
                "monto": round(extra * costo * (1 + porcentaje_repuesto / 100), 2),
                "codigo": codigo,
                "cantidad": round(extra, 2),
                "detalle": f"Repuesto {codigo} no autorizado o provisto por la operadora",
            }
        )

    return ResultadoHabilita(
        monto=monto,
        desglose=tuple(desglose),
        exclusiones=tuple(exclusiones),
        avisos=tuple(avisos),
        lista_aplicada=lista,
        items_aplicados=tuple(items),
        fecha_inicio=fecha,
    )


def motivo_sugerido(resultado: ResultadoHabilita, declarado: float | None) -> str:
    lineas = [
        f"- {exclusion['motivo']}: {float(exclusion['monto']):.2f} — {exclusion['detalle']}"
        for exclusion in resultado.exclusiones
    ]
    if not lineas:
        lineas.append("- sin exclusiones")
    if resultado.avisos:
        lineas.append(f"Avisos ({ROTULO_AVISOS}):")
        lineas.extend(
            f"- {aviso['motivo']}: {float(aviso['horas']):.2f} h — {aviso['detalle']}"
            for aviso in resultado.avisos
        )
    if declarado is None:
        lineas.append(
            f"Total: declarado no informado; calculado {resultado.monto:.2f}"
        )
    else:
        declarado_numero = float(declarado)
        lineas.append(
            f"Total: declarado {declarado_numero:.2f}; calculado {resultado.monto:.2f}; "
            f"diferencia {declarado_numero - resultado.monto:.2f}"
        )
    return "\n".join(lineas)
