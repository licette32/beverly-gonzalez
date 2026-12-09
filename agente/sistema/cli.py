from __future__ import annotations

import argparse
import json
import logging
import os
import secrets
import sys
import time
from typing import Any

from planta_contrato import EstadoOrden

from sistema.config import (
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_MODELO,
    MQTT_HOST,
    MQTT_PORT,
    OPERADOR_MAX,
    POSTGRES_DSN,
    SISTEMA,
)
from sistema.control_flujo import ControlProceso
from sistema.habilita import (
    ErrorHabilita,
    ROTULO_AVISOS,
    calcular_habilita,
    fecha_de_inicio,
    fecha_inicio_orden,
    motivo_sugerido,
)
from sistema.heartbeat import RUTA_COLA_SALIDA
from sistema.llm import AnalizadorLLM
from sistema.mqtt import ClienteMQTT
from sistema.ordenes import ErrorEstadoEsperado, publicar_orden
from sistema.repositorio_cierres import RepositorioCierresPostgres
from sistema.repositorio_decisiones import (
    MODELO_HUMANO,
    RegistroDecisiones,
    RepositorioDecisionesPostgres,
    correlation_de_orden,
    registrar_directo,
)
from sistema.repositorio_habilitas import (
    ErrorHabilitaNumero,
    RepositorioHabilitasPostgres,
    numero_habilita,
)
from sistema.repositorio_ordenes import (
    ErrorPersistenciaOrden,
    RepositorioOrdenesPostgres,
)
from sistema.sugerencias import Sugerencias
from sistema.transiciones import Accion, ErrorTransicion, transicionar, validar_accion

log = logging.getLogger(__name__)

ACCIONES = {
    "aprobar": Accion.aprobar,
    "rechazar": Accion.rechazar,
    "cerrar": Accion.cerrar,
    "certificar": Accion.certificar,
    "observar": Accion.observar,
}

COMANDOS_AUTH = {"aprobar", "rechazar", "cerrar", "certificar"}


def _banderas_de_cierres(
    orden_id: str, repositorio_cierres: Any | None
) -> tuple[dict[str, object], str, dict[str, object]]:
    banderas: dict[str, object] = {}
    fuente = "sin cierre procesado"
    datos: dict[str, object] = {}
    if repositorio_cierres is None:
        return banderas, fuente, datos
    try:
        filas = repositorio_cierres.listar_por_orden(orden_id)
    except Exception as exc:
        print(f"no se pudieron leer los cierres: {exc}", file=sys.stderr)
        return banderas, fuente, datos
    parte = next(
        (fila.parte for fila in reversed(filas) if getattr(fila, "parte", None)),
        None,
    )
    if not parte:
        return banderas, fuente, datos
    repuestos = parte.get("repuestos") or []
    horas = parte.get("horas")
    banderas["repuestos_declarados"] = repuestos
    if horas is not None:
        banderas["horas_declaradas"] = horas
    return banderas, "cierres.parte", {"horas": horas, "repuestos": repuestos}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sistema.cli")
    comun = argparse.ArgumentParser(add_help=False)
    comun.add_argument("--por", help="nombre del operador")
    comun.add_argument("--token", help="token de autorización")
    subcomandos = parser.add_subparsers(dest="comando", required=True)

    subcomandos.add_parser("aprobar", parents=[comun]).add_argument("orden_id")
    rechazar = subcomandos.add_parser("rechazar", parents=[comun])
    rechazar.add_argument("orden_id")
    rechazar.add_argument("--motivo", required=True)
    subcomandos.add_parser("cerrar", parents=[comun]).add_argument("orden_id")
    certificar = subcomandos.add_parser("certificar", parents=[comun])
    certificar.add_argument("orden_id")
    certificar.add_argument("--habilita")
    certificar.add_argument("--monto", type=float)
    certificar.add_argument("--inicio")
    observar = subcomandos.add_parser("observar", parents=[comun])
    observar.add_argument("orden_id")
    observar.add_argument("--motivo")
    observar.add_argument("--desde-habilita", action="store_true")
    subcomandos.add_parser("metricas")
    traza = subcomandos.add_parser("traza")
    traza.add_argument("correlation_id")
    modelos = subcomandos.add_parser("modelos")
    modelos_subcomandos = modelos.add_subparsers(dest="modelos_comando", required=True)
    modelos_subcomandos.add_parser("probar")
    subcomandos.add_parser("reindexar")
    subcomandos.add_parser("cierre").add_argument("orden_id")
    habilita = subcomandos.add_parser("habilita")
    habilita.add_argument("orden_id")
    habilita.add_argument("--declarado", type=float)
    habilita.add_argument("--inicio")
    sugerencias = subcomandos.add_parser("sugerencias")
    sugerencias.add_argument("--correlation-id", dest="correlation_id")
    return parser


def main(
    argv=None,
    repositorio=None,
    cliente=None,
    repositorio_cierres=None,
    registro: RegistroDecisiones | None = None,
    repositorio_habilitas=None,
) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.comando == "modelos":
        if args.modelos_comando == "probar":
            analizador = AnalizadorLLM(
                habilitado=True,
                base_url=LLM_BASE_URL,
                api_key=LLM_API_KEY,
                modelo=LLM_MODELO,
                agrafo=False,
                nube_base_url="",
                registro=registro,
            )
            resultado = analizador.probar_contrato()
            print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
            if not resultado["apto"]:
                print(resultado["aviso"], file=sys.stderr)
            return 0
        parser.error(f"comando modelos desconocido: {args.modelos_comando}")
    if args.comando == "reindexar":
        if not POSTGRES_DSN:
            print("POSTGRES_DSN no configurado", file=sys.stderr)
            return 1
        from sistema.indexar import reindexar

        try:
            total = reindexar()
        except Exception as exc:
            print(f"error durante reindexación: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"reindexados": total}, ensure_ascii=False))
        return 0
    if registro is None and POSTGRES_DSN:
        registro = RepositorioDecisionesPostgres(POSTGRES_DSN)
    if args.comando == "metricas":
        from sistema.metricas import METRICAS

        print(json.dumps(METRICAS.snapshot(), ensure_ascii=False, indent=2, default=str))
        return 0
    if args.comando == "traza":
        from sistema.traza import reconstruir_traza

        print(
            json.dumps(
                reconstruir_traza(args.correlation_id, registro),
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return 0
    if args.comando == "sugerencias":
        sugerencias = Sugerencias(ruta=RUTA_COLA_SALIDA)
        try:
            filas = sugerencias.listar(getattr(args, "correlation_id", None))
        finally:
            sugerencias.cerrar()
        print(json.dumps(filas, ensure_ascii=False, indent=2))
        return 0
    if args.comando not in {"cierre", "habilita", "sugerencias"} and not args.por:
        parser.error("--por es obligatorio")
    if args.comando not in {"cierre", "habilita", "sugerencias"} and len(
        args.por or ""
    ) > OPERADOR_MAX:
        parser.error(f"--por no puede exceder {OPERADOR_MAX} caracteres")
    log.info(
        "cli comando=%s orden=%s por=%s",
        args.comando,
        args.orden_id,
        getattr(args, "por", None),
    )
    token_esperado = os.environ.get("CLI_AUTH_TOKEN", "").strip()
    auth_requerida = bool(token_esperado)
    if args.comando in COMANDOS_AUTH:
        if auth_requerida:
            if not getattr(args, "token", None):
                parser.error("--token es obligatorio porque CLI_AUTH_TOKEN está definido")
            if not secrets.compare_digest(args.token, token_esperado):
                print("token de autorización inválido", file=sys.stderr)
                return 1
        else:
            log.warning(
                "CLI_AUTH_TOKEN no definido; comando %s sin autenticación",
                args.comando,
            )
    if args.comando == "observar" and not (
        getattr(args, "motivo", None) or getattr(args, "desde_habilita", False)
    ):
        print("observar requiere --motivo o --desde-habilita", file=sys.stderr)
        return 1

    if args.comando == "cierre":
        if repositorio_cierres is None:
            if not POSTGRES_DSN:
                print("POSTGRES_DSN no configurado", file=sys.stderr)
                return 1
            repositorio_cierres = RepositorioCierresPostgres(POSTGRES_DSN)
        filas = repositorio_cierres.listar_por_orden(args.orden_id)
        if not filas:
            print(f"sin cierres para la orden {args.orden_id}", file=sys.stderr)
            return 1
        for fila in filas:
            print(
                json.dumps(
                    {
                        "nota_id": fila.nota.id,
                        "estado": fila.estado,
                        "parte": fila.parte,
                        "diferencias": fila.diferencias,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0

    if repositorio is None:
        if not POSTGRES_DSN:
            print("POSTGRES_DSN no configurado", file=sys.stderr)
            return 1
        repositorio = RepositorioOrdenesPostgres(POSTGRES_DSN)
    if (
        args.comando in {"habilita", "observar"}
        and repositorio_cierres is None
        and POSTGRES_DSN
    ):
        repositorio_cierres = RepositorioCierresPostgres(POSTGRES_DSN)

    if args.comando == "habilita":
        leida = repositorio.obtener(args.orden_id)
        if leida is None:
            print(f"orden {args.orden_id} no encontrada", file=sys.stderr)
            return 1
        banderas, fuente_exclusiones, datos_declarados = _banderas_de_cierres(
            args.orden_id, repositorio_cierres
        )
        try:
            inicio = (
                fecha_de_inicio(args.inicio)
                if args.inicio
                else fecha_inicio_orden(leida, repositorio)
            )
            resultado = calcular_habilita(leida, inicio, **banderas)
        except ErrorHabilita as exc:
            print(str(exc), file=sys.stderr)
            return 1
        declarado = args.declarado
        print(
            json.dumps(
                {
                    "orden_id": leida.id,
                    "estado": leida.estado.value,
                    "fecha_inicio": inicio.isoformat(),
                    "lista_aplicada": resultado.lista_aplicada,
                    "items_aplicados": list(resultado.items_aplicados),
                    "monto": resultado.monto,
                    "desglose": list(resultado.desglose),
                    "exclusiones": list(resultado.exclusiones),
                    "avisos": list(resultado.avisos),
                    "rotulo_avisos": ROTULO_AVISOS,
                    "fuente_exclusiones": fuente_exclusiones,
                    "datos_declarados": datos_declarados,
                    "declarado": declarado,
                    "motivo_sugerido": motivo_sugerido(resultado, declarado),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    inicio = time.perf_counter()
    propio = cliente is None
    if propio:
        cliente = ClienteMQTT(MQTT_HOST, MQTT_PORT, f"{SISTEMA}-cli")
        try:
            cliente.conectar()
        except (OSError, RuntimeError) as exc:
            print(f"no se pudo conectar a MQTT: {exc}", file=sys.stderr)
            return 1

    try:
        leida = repositorio.obtener(args.orden_id)
        if leida is None:
            print(f"orden {args.orden_id} no encontrada", file=sys.stderr)
            return 1
        correlation_id = correlation_de_orden(leida)
        control = ControlProceso(correlation_id, registro)
        habilita = getattr(args, "habilita", None)
        monto = getattr(args, "monto", None)
        motivo = getattr(args, "motivo", None)

        if args.comando == "observar" and not motivo and args.desde_habilita:
            banderas, _, _ = _banderas_de_cierres(args.orden_id, repositorio_cierres)
            try:
                fecha_inicio = fecha_inicio_orden(leida, repositorio)
                resultado = calcular_habilita(leida, fecha_inicio, **banderas)
            except ErrorHabilita as exc:
                print(str(exc), file=sys.stderr)
                return 1
            motivo = motivo_sugerido(resultado, None)

        if args.comando == "certificar":
            try:
                validar_accion(leida, Accion.certificar, EstadoOrden.certificada)
                fecha_inicio = (
                    fecha_de_inicio(args.inicio)
                    if args.inicio
                    else fecha_inicio_orden(leida, repositorio)
                )
                resultado = calcular_habilita(leida, fecha_inicio)
                if monto is not None and abs(monto - resultado.monto) > 0.005:
                    print(
                        f"monto declarado {monto:.2f} difiere del calculado "
                        f"{resultado.monto:.2f}; se usa el calculado",
                        file=sys.stderr,
                    )
                    return 1
                if repositorio_habilitas is None:
                    if not POSTGRES_DSN:
                        print("POSTGRES_DSN no configurado", file=sys.stderr)
                        return 1
                    repositorio_habilitas = RepositorioHabilitasPostgres(POSTGRES_DSN)
                numero = repositorio_habilitas.asignar(leida.id, leida.ts.year)
                asignado = numero_habilita(numero, leida.ts.year)
                if habilita is not None and habilita != asignado:
                    print(
                        f"el número de habilita lo asigna el sistema: {asignado}",
                        file=sys.stderr,
                    )
                    return 1
                habilita = asignado
                monto = resultado.monto
            except (ErrorTransicion, ErrorHabilita, ErrorHabilitaNumero) as exc:
                print(str(exc), file=sys.stderr)
                return 1

        try:
            nueva = transicionar(
                leida,
                ACCIONES[args.comando],
                motivo=motivo,
                habilita=habilita,
                monto_habilita_usd=monto,
            )
            if control.verificar("cli:publicar"):
                print("se agotó el tiempo antes de publicar", file=sys.stderr)
                return 1
            publicada = publicar_orden(
                nueva,
                None,
                cliente.publicar,
                repositorio=repositorio,
                estado_esperado=leida.estado,
            )
        except ErrorTransicion as exc:
            print(str(exc), file=sys.stderr)
            return 1
        except (ErrorEstadoEsperado, ErrorPersistenciaOrden) as exc:
            print(str(exc), file=sys.stderr)
            return 1

        estado = publicada.estado if publicada is not None else nueva.estado
        argumentos: dict[str, object] = {"len_por": len(args.por)}
        if auth_requerida and args.comando in COMANDOS_AUTH:
            argumentos["operador"] = args.por
            argumentos["autenticado"] = True
        if motivo is not None:
            argumentos["len_motivo"] = len(motivo)
        if habilita is not None:
            argumentos["len_habilita"] = len(habilita)
        if monto is not None:
            argumentos["monto"] = monto
        registrar_directo(
            registro,
            correlation_id=correlation_id,
            paso=args.comando,
            modelo=MODELO_HUMANO,
            argumentos=argumentos,
            duracion_ms=max(0, int((time.perf_counter() - inicio) * 1000)),
        )
        log.info("cli aplicada orden=%s estado=%s", args.orden_id, estado.value)
        print(f"{args.orden_id}: {estado.value}")
        return 0
    finally:
        if propio:
            cliente.cerrar()


if __name__ == "__main__":
    raise SystemExit(main())
