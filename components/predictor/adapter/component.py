"""Componente Predictor: genera un log de eventos nuevo con el modelo LSTM, guiado por una regla.

Tarea `predictor.generar_log`:
  entradas: modelo (declarative.model_package), regla (declarative.rules)
  salidas:  generado    (declarative.generated_log): <log>.csv y <log>.xes
            diagnostico (declarative.prediction_diagnostics, opcional): SE_*, tst_* y gen_*

La predicción la hace el código ORIGINAL (TensorFlow) en un proceso hijo (tool/run_prediction.py):
el servicio queda ligero y, si el sistema mata al hijo por falta de memoria, sigue respondiendo.
"""
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

import shared
from shared.declarative_rules import (
    RuleError, compliance_from_csv, load_rules_ini, problems, proportion, target_proportion,
)
from shared.runtime import ComponentSpec, InputSpec, OutputSpec, ParamSpec, TaskFailure, TaskSpec
from shared.runtime.process import log_tail, run_process

from components.predictor.tool import model_io

DEFAULT_LEGACY = "/opt/legacy"
VARIANTS = ["Random Choice", "Arg Max", "Rules Based Random Choice", "Rules Based Arg Max"]
RUN_SCRIPT = Path(__file__).resolve().parents[1] / "tool" / "run_prediction.py"
REPO_ROOT = Path(next(iter(shared.__path__))).resolve().parent
DIAGNOSTIC_PATTERNS = ("SE_*.csv", "tst_*.csv", "gen_*.csv")


def _legacy_root():
    return Path(os.environ.get("ORQ_PREDICTOR_LEGACY") or DEFAULT_LEGACY)


def _python():
    return os.environ.get("ORQ_PREDICTOR_PYTHON") or sys.executable


def _find_rule(ctx):
    found = sorted(Path(ctx.inputs["regla"]["path"]).rglob("*.ini"))
    if len(found) != 1:
        raise RuleError("la regla debe traer exactamente un archivo .ini (hay %d)" % len(found))
    return load_rules_ini(found[0])


def _preconditions(ctx):
    found = []
    legacy = _legacy_root()
    for needed in ("GenerativeLSTM/models_spec.ini", "support_modules/traces_evaluation.py", "support_modules/xes_writer.py"):
        if not (legacy / needed).is_file():
            found.append("el código de la predicción no está montado (falta %s en %s)" % (needed, legacy))
            break
    if _python() == sys.executable and importlib.util.find_spec("tensorflow") is None:
        found.append("este entorno no tiene TensorFlow")
    if ctx.params["procesos"] < 1:
        found.append("procesos debe ser al menos 1")
    activities = None
    try:
        activities = model_io.inspect_model(ctx.inputs["modelo"]["path"])["activities"]
    except model_io.ModelPackageError as exc:
        found.append("modelo: %s" % exc)
    try:
        found.extend(problems(_find_rule(ctx), activities))
    except RuleError as exc:
        found.append("regla: %s" % exc)
    return found


def _generate(ctx):
    model_dir = ctx.inputs["modelo"]["path"]
    info = model_io.inspect_model(model_dir)
    rule = _find_rule(ctx)
    legacy = _legacy_root()
    work = Path(ctx.work_dir)
    log_name = ctx.inputs["modelo"]["metadata"]["log_name"]
    variant = ctx.params["variante"]
    out = Path(ctx.output_dir("generado"))

    spec = {"legacy_root": str(legacy), "model_dir": model_dir, "model_file": info["model_file"],
            "rules_path": str(next(Path(ctx.inputs["regla"]["path"]).rglob("*.ini"))), "output_dir": str(out),
            "log_name": log_name, "variant": variant, "processes": int(ctx.params["procesos"]),
            "timeformat": ctx.params["timeformat"]}
    spec_path = work / "prediction_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    argv = ["env", "PYTHONPATH=%s" % os.pathsep.join([str(legacy), str(REPO_ROOT)]), "PYTHONUNBUFFERED=1",
            "TF_CPP_MIN_LOG_LEVEL=3", _python(), str(RUN_SCRIPT), str(spec_path)]
    log_path = work / "prediction.log"
    ctx.report("generando con la variante «%s» y %d proceso(s)" % (variant, ctx.params["procesos"]))
    result = run_process(argv, str(legacy), log_path, ctx.params["timeout_segundos"],
                         on_tick=lambda s: ctx.report("la generación sigue en ejecución (%d s)" % s))
    if result.interrupted:
        raise TaskFailure("interrupted", "el servicio se detuvo mientras la tarea se ejecutaba", retryable=True)
    if result.timed_out:
        raise TaskFailure("timeout", "la predicción superó el límite de %s s y fue detenida" % ctx.params["timeout_segundos"])
    rc = result.returncode
    if rc is not None and rc < 0:
        message = "el proceso de predicción fue terminado por la señal %d" % -rc
        if -rc == 9:
            message += " (casi seguro por falta de memoria: reduce `procesos`)"
        raise TaskFailure("killed", message + ": " + log_tail(log_path), retryable=True)
    if rc != 0:
        raise TaskFailure("predictor_failed", "la predicción terminó con código %s: %s" % (rc, log_tail(log_path)))

    # El código de retorno no basta: el éxito se decide por el log generado.
    csv_path = out / (log_name + ".csv")
    if not csv_path.is_file():
        raise TaskFailure("missing_output", "la predicción terminó sin error pero no produjo %s: %s" % (csv_path.name, log_tail(log_path)))
    try:
        stats = compliance_from_csv(csv_path, rule)
    except (ValueError, KeyError, OSError) as exc:
        raise TaskFailure("invalid_output", "el log generado no se puede leer: %s" % exc)
    if stats.total == 0:
        raise TaskFailure("empty_output", "la predicción terminó sin error pero no generó ningún caso: %s" % log_tail(log_path))

    original = None
    try:
        original = proportion(compliance_from_csv(next((Path(model_dir) / "parameters").glob("*_ASIS.csv")), rule))
    except (ValueError, KeyError, OSError, StopIteration):
        pass
    try:
        target = target_proportion(rule, original)
    except RuleError:
        target = None
    ctx.report("se generaron %d casos (el log de prueba tiene %d); cumplen la regla %d (%.0f%%)"
               % (stats.total, info["test_cases"], stats.compliant, proportion(stats) * 100))

    attributes = {"variante": variant, "procesos": int(ctx.params["procesos"]), "model_name": log_name,
                  "casos": stats.total, "casos_que_cumplen": stats.compliant,
                  "proporcion": round(proportion(stats), 6), "meta": None if target is None else round(target, 6),
                  "casos_en_log_de_prueba": info["test_cases"]}
    common = {"log_name": log_name, "rule": ctx.inputs["regla"]["metadata"]["rule"], "variant": variant}
    outputs = {"generado": dict(common, attributes=attributes)}

    diagnostics = [p for pattern in DIAGNOSTIC_PATTERNS for p in sorted(Path(model_dir).glob(pattern))]
    if diagnostics:
        target_dir = Path(ctx.output_dir("diagnostico"))
        for path in diagnostics:
            shutil.copyfile(str(path), str(target_dir / path.name))
        outputs["diagnostico"] = dict(common)
    return outputs


component = ComponentSpec(
    name="predictor",
    max_concurrent=1,
    tasks={
        "generar_log": TaskSpec(
            name="generar_log",
            description="Genera un log de eventos nuevo con el modelo LSTM, guiado por una regla declarativa.",
            execute=_generate,
            preconditions=_preconditions,
            inputs={"modelo": InputSpec("declarative.model_package"), "regla": InputSpec("declarative.rules")},
            params={
                "variante": ParamSpec(str, "Rules Based Random Choice", choices=VARIANTS, description="Variante de generación"),
                "procesos": ParamSpec(int, 4, description="Procesos en paralelo; cada uno carga el modelo (con 8 en 16 GB se agotó la memoria)"),
                "timeformat": ParamSpec(str, "%Y-%m-%d %H:%M:%S", description="Formato de fecha del log generado"),
                "timeout_segundos": ParamSpec((int, float), 7200, description="Tiempo máximo de la predicción"),
            },
            outputs={
                "generado": OutputSpec("declarative.generated_log", required_files=["*.csv"]),
                "diagnostico": OutputSpec("declarative.prediction_diagnostics", required=False),
            },
        )
    },
)
