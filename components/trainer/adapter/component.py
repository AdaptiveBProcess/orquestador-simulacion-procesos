"""Traduce el contrato de entrenamiento a las llamadas del código original."""
import csv
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

from shared.runtime import ComponentSpec, InputSpec, OutputSpec, ParamSpec, TaskFailure, TaskSpec
from shared.runtime.process import log_tail, run_process

from components.trainer.tool import event_log
from shared.contracts import model_io

DEFAULT_LEGACY = "/opt/legacy"
TRAINING_FILENAME = "event_log.csv"
RUN_SCRIPT = Path(__file__).resolve().parents[1] / "tool" / "run_training.py"
EMBEDDING_EVENT_COUNT = 1024
MODEL_FAMILIES = ("lstm", "gru", "lstm_cx", "gru_cx")


def _legacy_root():
    return Path(os.environ.get("ORQ_TRAINER_LEGACY") or DEFAULT_LEGACY)


def _python():
    return os.environ.get("ORQ_TRAINER_PYTHON") or sys.executable


def _resolve_log(ctx):
    path = event_log.find_log(ctx.inputs["log"]["path"])
    rows, cases, schema = event_log.inspect_log(path)
    return path, rows, cases, schema


def _resolve_embeddings(ctx):
    if "embeddings" not in ctx.inputs:
        return None
    return model_io.find_embeddings(ctx.inputs["embeddings"]["path"])


def _preconditions(ctx):
    problems = []
    legacy = _legacy_root()
    if not (legacy / "GenerativeLSTM" / "models_spec.ini").is_file():
        problems.append("el código del entrenamiento no está montado (falta GenerativeLSTM/models_spec.ini en %s)" % legacy)
    if _python() == sys.executable and importlib.util.find_spec("tensorflow") is None:
        problems.append("este entorno no tiene TensorFlow")
    if ctx.params["model_family"] not in MODEL_FAMILIES:
        problems.append("model_family debe ser uno de %s" % ", ".join(MODEL_FAMILIES))
    if ctx.params["opt_method"] != "bayesian":
        problems.append("solo se admite opt_method='bayesian'; rand_hpc requiere SLURM")
    if ctx.params["max_eval"] < 1:
        problems.append("max_eval debe ser al menos 1")
    if ctx.params["batch_size"] < 1 or ctx.params["epochs"] < 1:
        problems.append("batch_size y epochs deben ser al menos 1")
    if not 0 <= ctx.params["rp_sim"] <= 1:
        problems.append("rp_sim debe estar entre 0 y 1")
    if ctx.params["timeout_segundos"] <= 0:
        problems.append("timeout_segundos debe ser mayor que 0")
    list_choices = {
        "norm_method": ({"max", "lognorm", "normal", "standard"}, str),
        "n_size": (None, int),
        "l_size": (None, int),
        "lstm_act": ({"selu", "tanh", "relu", "sigmoid"}, str),
        "dense_act": ({"linear", "relu", "sigmoid", "tanh"}, str),
        "optim": ({"Nadam", "Adam", "RMSprop", "SGD"}, str),
    }
    for name, (allowed, item_type) in list_choices.items():
        values = ctx.params[name]
        if not isinstance(values, list) or not values:
            problems.append("%s debe ser una lista no vacía" % name)
        elif any(
            not isinstance(value, item_type)
            or (item_type is int and isinstance(value, bool))
            or (allowed is not None and value not in allowed)
            or (item_type is int and value < 1)
            for value in values
        ):
            problems.append("%s contiene valores no admitidos" % name)
    if not isinstance(ctx.params["imp"], int) or isinstance(ctx.params["imp"], bool) or ctx.params["imp"] < 1:
        problems.append("imp debe ser un entero positivo")
    try:
        log_path, rows, cases, schema = _resolve_log(ctx)
        if cases < 2:
            problems.append("el log debe contener al menos 2 casos para separar entrenamiento y validación")
        if not ctx.inputs["log"]["metadata"].get("log_name"):
            problems.append("el artefacto `log` no tiene metadato log_name")
        problems.extend(event_log.check_timestamps(log_path, schema, ctx.params["timeformat"]))
    except (event_log.EventLogError, OSError, UnicodeDecodeError, csv.Error) as exc:
        problems.append("log: %s" % exc)
        rows = 0
    embeddings = None
    if "embeddings" in ctx.inputs:
        if ctx.inputs["embeddings"]["metadata"].get("log_name") != ctx.inputs["log"]["metadata"].get("log_name"):
            problems.append("la caché de embeddings debe pertenecer al mismo log que la entrada `log`")
        try:
            embeddings = _resolve_embeddings(ctx)
        except (model_io.TrainerOutputError, OSError) as exc:
            problems.append("embeddings: %s" % exc)
    if rows and embeddings is None and rows < EMBEDDING_EVENT_COUNT:
        problems.append(
            "el entrenamiento de embeddings original requiere al menos %d eventos; "
            "entrega una caché `declarative.embeddings` compatible" % EMBEDDING_EVENT_COUNT
        )
    return problems


def _copy_embeddings(source_pair, target_dir, stem):
    target_dir.mkdir(parents=True, exist_ok=True)
    for source, prefix in zip(source_pair, ("ac_", "rl_")):
        shutil.copyfile(str(source), str(target_dir / (prefix + stem + ".emb")))


def _find_model_output(folder):
    candidates = sorted(p for p in Path(folder).iterdir() if p.is_dir())
    if len(candidates) != 1:
        raise model_io.TrainerOutputError(
            "el entrenamiento debía producir una carpeta de modelo y produjo %d" % len(candidates)
        )
    return candidates[0]


def _partial_model(output_dir, log_name, reason):
    """Evidencia de un entrenamiento fallido: el runtime la registra como `parcial` (o `fallido` si no hay archivos)."""
    root = Path(output_dir)
    try:
        folders = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return {}
    source = folders[0] if len(folders) == 1 else root
    if not any(p.is_file() for p in source.rglob("*")):
        return {}
    return {"modelo": {"log_name": log_name, "source_dir": str(source),
                       "status": "parcial", "status_reason": str(reason)[:300]}}


def _train(ctx):
    log_path, rows, cases, schema = _resolve_log(ctx)
    log_name = ctx.inputs["log"]["metadata"].get("log_name")
    if not log_name:
        raise TaskFailure("invalid_input", "el artefacto `log` no tiene metadato log_name")

    work = Path(ctx.work_dir)
    input_dir = work / "training_input"
    embedded_dir = input_dir / "embedded_matix"
    output_dir = work / "training_output"
    input_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    event_log.prepare_for_legacy(log_path, input_dir / TRAINING_FILENAME, schema)

    cached_embeddings = None
    if "embeddings" in ctx.inputs:
        try:
            cached_embeddings = _resolve_embeddings(ctx)
        except (model_io.TrainerOutputError, OSError) as exc:
            raise TaskFailure("invalid_embeddings", str(exc))
        _copy_embeddings(cached_embeddings, embedded_dir, Path(TRAINING_FILENAME).stem)

    spec = {
        "legacy_root": str(_legacy_root()),
        "input_dir": str(input_dir),
        "output_dir": str(output_dir),
        "file_name": TRAINING_FILENAME,
        "timeformat": ctx.params["timeformat"],
        "model_family": ctx.params["model_family"],
        "max_eval": int(ctx.params["max_eval"]),
        "rp_sim": float(ctx.params["rp_sim"]),
        "batch_size": int(ctx.params["batch_size"]),
        "norm_method": ctx.params["norm_method"],
        "imp": int(ctx.params["imp"]),
        "epochs": int(ctx.params["epochs"]),
        "n_size": ctx.params["n_size"],
        "l_size": ctx.params["l_size"],
        "lstm_act": ctx.params["lstm_act"],
        "dense_act": ctx.params["dense_act"],
        "optim": ctx.params["optim"],
    }
    spec_path = work / "training_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    log_path = work / "training.log"
    argv = [_python(), str(RUN_SCRIPT), str(spec_path)]
    ctx.report("entrenando %s con %d casos y %d evaluaciones" % (log_name, cases, ctx.params["max_eval"]))
    result = run_process(
        argv,
        str(_legacy_root()),
        log_path,
        ctx.params["timeout_segundos"],
        on_tick=lambda seconds: ctx.report("el entrenamiento sigue en ejecución (%d s)" % seconds),
    )
    if result.interrupted:
        raise TaskFailure("interrupted", "el servicio se detuvo mientras la tarea se ejecutaba", retryable=True)
    if result.timed_out:
        raise TaskFailure(
            "timeout",
            "el entrenamiento superó el límite de %s s y fue detenido" % ctx.params["timeout_segundos"],
            outputs=_partial_model(output_dir, log_name, "el entrenamiento superó el límite de tiempo"),
        )
    rc = result.returncode
    if rc is not None and rc < 0:
        raise TaskFailure(
            "killed",
            "el proceso de entrenamiento fue terminado por la señal %d: %s"
            % (-rc, log_tail(log_path)),
            retryable=True,
            outputs=_partial_model(output_dir, log_name, "el proceso de entrenamiento fue terminado por una señal"),
        )
    if rc != 0:
        raise TaskFailure(
            "trainer_failed",
            "el entrenamiento terminó con código %s: %s" % (rc, log_tail(log_path)),
            outputs=_partial_model(output_dir, log_name, "el entrenamiento terminó con error"),
        )

    try:
        package = _find_model_output(output_dir)
        info = model_io.normalize_asis_log_name(package, log_name)
        result_files = sorted(p for p in package.glob("OP_*.csv") if p.is_file())
        if not result_files:
            raise model_io.TrainerOutputError("falta el archivo de resultados OP_*.csv")
        activity_embedding, role_embedding = model_io.find_embeddings(embedded_dir)
    except (model_io.TrainerOutputError, OSError) as exc:
        raise TaskFailure(
            "invalid_output",
            "la salida de entrenamiento está incompleta: %s" % exc,
            outputs=_partial_model(output_dir, log_name, "la salida de entrenamiento está incompleta"),
        )

    package_out = Path(ctx.output_dir("modelo"))
    shutil.copytree(
        str(package),
        str(package_out),
        ignore=shutil.ignore_patterns("OP_*.csv"),
        dirs_exist_ok=True,
    )
    embeddings_out = Path(ctx.output_dir("embeddings"))
    shutil.copyfile(str(activity_embedding), str(embeddings_out / activity_embedding.name))
    shutil.copyfile(str(role_embedding), str(embeddings_out / role_embedding.name))
    optimization_out = Path(ctx.output_dir("optimizacion"))
    for result_file in result_files:
        shutil.copyfile(str(result_file), str(optimization_out / result_file.name))

    attributes = {
        "model_family": ctx.params["model_family"],
        "model_type": info["parameters"]["model_type"],
        "max_eval": ctx.params["max_eval"],
        "casos": cases,
        "eventos": rows,
        "embeddings_reutilizados": cached_embeddings is not None,
    }
    common = {"log_name": log_name, "attributes": attributes}
    ctx.report("modelo entrenado; se generaron el paquete, los embeddings y los resultados de optimización")
    return {
        "modelo": dict(common),
        "embeddings": dict(common),
        "optimizacion": dict(common),
    }


component = ComponentSpec(
    name="trainer",
    max_concurrent=1,
    tasks={
        "entrenar": TaskSpec(
            name="entrenar",
            description="Entrena un modelo de generación de trazas y entrega el modelo, sus embeddings y resultados.",
            execute=_train,
            preconditions=_preconditions,
            inputs={
                "log": InputSpec("declarative.event_log"),
                "embeddings": InputSpec("declarative.embeddings", required=False),
            },
            params={
                "model_family": ParamSpec(
                    str, "lstm", choices=list(MODEL_FAMILIES), description="Familia de modelos legacy"
                ),
                "opt_method": ParamSpec(
                    str, "bayesian", choices=["bayesian"], description="Método de optimización; SLURM no está disponible"
                ),
                "max_eval": ParamSpec(int, 10, description="Número máximo de evaluaciones bayesianas"),
                "rp_sim": ParamSpec(float, 0.85, description="Umbral de similitud para agrupar recursos"),
                "batch_size": ParamSpec(int, 32, description="Tamaño de lote"),
                "norm_method": ParamSpec(list, ["max", "lognorm"], description="Métodos de normalización"),
                "imp": ParamSpec(int, 1, description="Parámetro de importancia del modelo legacy"),
                "epochs": ParamSpec(int, 200, description="Épocas de entrenamiento por evaluación"),
                "n_size": ParamSpec(list, [5, 10, 15], description="Tamaños de capa de entrada"),
                "l_size": ParamSpec(list, [50, 100], description="Tamaños de capas LSTM"),
                "lstm_act": ParamSpec(list, ["selu", "tanh"], description="Activaciones LSTM"),
                "dense_act": ParamSpec(list, ["linear"], description="Activaciones densas"),
                "optim": ParamSpec(list, ["Nadam"], description="Optimizadores Keras"),
                "timeformat": ParamSpec(
                    str, "%Y-%m-%dT%H:%M:%S.%f", description="Formato de timestamps del log"
                ),
                "timeout_segundos": ParamSpec(
                    (int, float), 21600, description="Tiempo máximo del entrenamiento"
                ),
            },
            outputs={
                "modelo": OutputSpec(
                    "declarative.model_package",
                    required_files=[
                        "*.h5", "parameters/model_parameters.json", "parameters/test_log.csv",
                        "parameters/*_ASIS.csv",
                    ],
                ),
                "embeddings": OutputSpec(
                    "declarative.embeddings", required_files=["ac_*.emb", "rl_*.emb"]
                ),
                "optimizacion": OutputSpec(
                    "declarative.optimization_results", required_files=["OP_*.csv"]
                ),
            },
        )
    },
)
