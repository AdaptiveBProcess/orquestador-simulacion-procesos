"""Componente BIMP: simula el modelo TO-BE fusionado con el motor de BIMP.

Tarea `bimp.simular`:
  entradas: modelo (declarative.simulation_model, TO-BE), fusionado (declarative.merged_model)
  salidas:  modelo_bimp (declarative.bimp_model): <modelo>_bimp_version.bpmn
            resultado   (declarative.simulation_result): <modelo>_bimp_log.csv
Pasos: 1) incrustar la información de simulación en el BPMN; 2) ejecutar el motor.
"""
import json
import os
import re
import shlex
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

from shared.runtime import ComponentSpec, InputSpec, OutputSpec, ParamSpec, TaskFailure, TaskSpec
from shared.runtime.process import command_available, log_tail, run_process

from components.bimp.tool import bimp_model, bimp_runner

DEFAULT_COMMAND = "java -Djava.awt.headless=true -jar /opt/bimp/qbp-simulator-engine.jar"


def _command():
    return os.environ.get("ORQ_BIMP_COMMAND") or DEFAULT_COMMAND


def _resolve(ctx):
    """Localiza el BPMN TO-BE y el JSON fusionado. Devuelve (bpmn, json, problemas)."""
    problems = []
    model = ctx.inputs["modelo"]
    meta = model["metadata"]
    if meta.get("scenario") != "TO-BE":
        problems.append("BIMP simula el modelo TO-BE y recibió el escenario %s" % meta.get("scenario"))
    base = Path(model["path"])
    bpmn = None
    wanted = (meta.get("attributes") or {}).get("bpmn_file")
    if wanted and (base / wanted).is_file():
        bpmn = base / wanted
    else:
        found = sorted(base.glob("*.bpmn"))
        if len(found) == 1:
            bpmn = found[0]
        else:
            problems.append("el modelo debe traer exactamente un archivo .bpmn (hay %d)" % len(found))
    if bpmn is not None:
        try:
            ET.parse(str(bpmn))
        except (ET.ParseError, OSError):
            problems.append("el BPMN no es un XML válido")

    merged = None
    found = sorted(Path(ctx.inputs["fusionado"]["path"]).glob("*.json"))
    if len(found) != 1:
        problems.append("el modelo fusionado debe traer exactamente un archivo .json (hay %d)" % len(found))
    else:
        try:
            if isinstance(json.loads(found[0].read_text(encoding="utf-8")), dict):
                merged = found[0]
            else:
                problems.append("el modelo fusionado no es un objeto JSON")
        except (OSError, ValueError):
            problems.append("el modelo fusionado no es un JSON válido")
    return bpmn, merged, problems


def _preconditions(ctx):
    problems = []
    command = _command()
    if not command_available(command):
        problems.append("no se encontró el comando de BIMP (Java)")
    jar = bimp_runner.jar_path(command)
    if jar is not None and not os.path.isfile(jar):
        problems.append("no se encontró el motor de BIMP (.jar)")
    if ctx.params["total_cases"] < 1:
        problems.append("total_cases debe ser al menos 1 (con 0, BIMP no simula ningún caso)")
    problems.extend(_resolve(ctx)[2])
    return problems


def _base_meta(ctx):
    meta = {"rule": ctx.inputs["fusionado"]["metadata"]["rule"]}
    if ctx.inputs["modelo"]["metadata"].get("log_name"):
        meta["log_name"] = ctx.inputs["modelo"]["metadata"]["log_name"]
    return meta


def _partial(ctx, result_dir, log_path):
    """Evidencia de una ejecución fallida: el BPMN preparado y la salida del motor."""
    if not ctx.params["conservar_parcial"]:
        return {}
    try:
        shutil.copyfile(str(log_path), str(Path(result_dir) / "bimp.log"))
    except OSError:
        pass
    outputs = {"resultado": _base_meta(ctx)}
    model_dir = Path(ctx.work_dir) / "out" / "modelo_bimp"
    if model_dir.is_dir() and any(model_dir.iterdir()):
        outputs["modelo_bimp"] = _base_meta(ctx)
    return outputs


def _simulate(ctx):
    bpmn, merged, problems = _resolve(ctx)
    if problems:
        raise TaskFailure("invalid_input", "; ".join(problems))
    stem = bpmn.stem
    total = int(ctx.params["total_cases"])
    model_dir = Path(ctx.output_dir("modelo_bimp"))
    result_dir = Path(ctx.output_dir("resultado"))
    bimp_bpmn = model_dir / (stem + "_bimp_version.bpmn")
    csv_path = result_dir / (stem + "_bimp_log.csv")
    engine_log = Path(ctx.work_dir) / "bimp.log"

    # 1. Incrustar la información de simulación (los errores aquí son fallos, no avisos)
    ctx.report("preparando el BPMN para BIMP (%d casos)" % total)
    try:
        distributions = bimp_model.embed_qbp_simulation(
            bpmn, merged, bimp_bpmn, exclusive=ctx.params["exclusive"], process_instances=total,
            normalize_distributions=ctx.params["normalizar_distribuciones"])
    except (KeyError, TypeError, ValueError, AttributeError, OSError, ET.ParseError) as exc:
        raise TaskFailure("embed_failed", "no se pudo preparar el BPMN para BIMP: %s: %s"
                          % (exc.__class__.__name__, exc))

    # 2. Ejecutar el motor
    ctx.report("ejecutando BIMP")
    result = run_process(bimp_runner.build_argv(_command(), bimp_bpmn, csv_path), ctx.work_dir, engine_log,
                         ctx.params["timeout_segundos"],
                         on_tick=lambda s: ctx.report("BIMP sigue en ejecución (%d s)" % s))
    if result.interrupted:
        raise TaskFailure("interrupted", "el servicio se detuvo mientras la tarea se ejecutaba", retryable=True)
    if result.timed_out:
        raise TaskFailure("timeout", "BIMP superó el límite de %s s y fue detenido" % ctx.params["timeout_segundos"],
                          outputs=_partial(ctx, result_dir, engine_log))
    if result.returncode != 0:
        raise TaskFailure("bimp_failed", "BIMP terminó con código %s: %s" % (result.returncode, log_tail(engine_log)),
                          outputs=_partial(ctx, result_dir, engine_log))

    # 3. El código 0 no prueba nada: el éxito se decide por el contenido del CSV
    exists, rows, cases = bimp_runner.inspect_csv(csv_path)
    if not exists:
        details = log_tail(engine_log)
        cycle_limit = re.search(
            r"maximum allowed cycle time exceeded,\s*maximum is\s*([0-9]+(?:\.[0-9]+)?)\s*days?",
            details,
            re.IGNORECASE,
        )
        partial = _partial(ctx, result_dir, engine_log)
        if cycle_limit:
            raise TaskFailure(
                "cycle_time_exceeded",
                "BIMP superó su límite interno de tiempo de ciclo (%s días) y no produjo el CSV. "
                "Revisa los ciclos y probabilidades del BPMN TO-BE, además de la distribución "
                "y el calendario de llegadas. El modelo no se modificó automáticamente. "
                "Log del motor: %s" % (cycle_limit.group(1), details),
                outputs=partial,
            )
        raise TaskFailure("missing_output", "BIMP terminó con código 0 pero no produjo el CSV de resultado: %s"
                          % details, outputs=partial)
    if rows == 0:
        raise TaskFailure("empty_output", "BIMP terminó con código 0 pero el CSV solo tiene la cabecera (ningún caso): %s"
                          % log_tail(engine_log), outputs=_partial(ctx, result_dir, engine_log))
    if cases != total:
        ctx.report("BIMP simuló %d casos de los %d pedidos" % (cases, total))
    ctx.report("simulación terminada: %d casos, %d filas" % (cases, rows))

    common = {"tool": "bimp", "model_name": stem, "total_cases": total}
    model_meta = _base_meta(ctx)
    model_meta["attributes"] = dict(common, exclusive=bool(ctx.params["exclusive"]),
                                    arrival_distribution=distributions)
    result_meta = _base_meta(ctx)
    result_meta["attributes"] = dict(common, cases_simulated=cases, rows=rows)
    return {"modelo_bimp": model_meta, "resultado": result_meta}


component = ComponentSpec(
    name="bimp",
    max_concurrent=1,
    tasks={
        "simular": TaskSpec(
            name="simular",
            description="Simula el modelo TO-BE fusionado con el motor de BIMP.",
            execute=_simulate,
            preconditions=_preconditions,
            inputs={
                "modelo": InputSpec("declarative.simulation_model"),
                "fusionado": InputSpec("declarative.merged_model"),
            },
            params={
                "total_cases": ParamSpec(int, 20, description="Casos a simular (el original dejaba 0, que no simula nada)"),
                "exclusive": ParamSpec(bool, True, description="Un solo recurso por tarea (como el original; hace la simulación menos realista)"),
                "normalizar_distribuciones": ParamSpec(bool, True, description="Traducir los nombres de distribución de Prosimos a los de BIMP"),
                "timeout_segundos": ParamSpec((int, float), 1800, description="Tiempo máximo del motor"),
                "conservar_parcial": ParamSpec(bool, True, description="Registrar como parcial lo producido si BIMP falla"),
            },
            outputs={
                "modelo_bimp": OutputSpec("declarative.bimp_model", required_files=["*_bimp_version.bpmn"]),
                "resultado": OutputSpec("declarative.simulation_result", required_files=["*_bimp_log.csv"]),
            },
        )
    },
)
