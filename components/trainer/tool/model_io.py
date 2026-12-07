"""Validación de cachés de embeddings y paquetes de modelo producidos por Trainer."""
import json
from pathlib import Path


class TrainerOutputError(Exception):
    """La salida de entrenamiento no está completa o no se puede reutilizar."""


def find_embeddings(folder):
    """Devuelve el par de matrices de embeddings, exigiendo que pertenezcan al mismo log."""
    base = Path(folder)
    activities = sorted(p for p in base.rglob("ac_*.emb") if p.is_file())
    roles = sorted(p for p in base.rglob("rl_*.emb") if p.is_file())
    if len(activities) != 1 or len(roles) != 1:
        raise TrainerOutputError(
            "la caché debe contener exactamente un archivo ac_*.emb y uno rl_*.emb"
        )
    activity_suffix = activities[0].name[len("ac_"):]
    role_suffix = roles[0].name[len("rl_"):]
    if activity_suffix != role_suffix:
        raise TrainerOutputError("las matrices de actividades y roles no corresponden al mismo log")
    if activities[0].stat().st_size == 0 or roles[0].stat().st_size == 0:
        raise TrainerOutputError("la caché contiene una matriz de embeddings vacía")
    return activities[0], roles[0]


def inspect_model_package(folder):
    """Verifica la estructura mínima que necesita Predictor y devuelve sus archivos clave."""
    base = Path(folder)
    models = sorted(p for p in base.glob("*.h5") if p.is_file())
    if len(models) != 1:
        raise TrainerOutputError("el resultado debe traer exactamente un archivo .h5 en su raíz")

    parameters_path = base / "parameters" / "model_parameters.json"
    test_log = base / "parameters" / "test_log.csv"
    asis_logs = sorted(p for p in (base / "parameters").glob("*_ASIS.csv") if p.is_file())
    if not parameters_path.is_file():
        raise TrainerOutputError("falta parameters/model_parameters.json")
    if not test_log.is_file():
        raise TrainerOutputError("falta parameters/test_log.csv")
    if len(asis_logs) != 1:
        raise TrainerOutputError("el resultado debe traer exactamente un parameters/*_ASIS.csv")

    try:
        parameters = json.loads(parameters_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TrainerOutputError("parameters/model_parameters.json no se puede leer: %s" % exc)
    required = ("index_ac", "index_rl", "max_trace_size", "scale_args", "model_type")
    missing = [key for key in required if key not in parameters]
    if missing:
        raise TrainerOutputError(
            "model_parameters.json está incompleto: falta %s" % ", ".join(missing)
        )
    return {"model_file": models[0], "parameters": parameters, "test_log": test_log, "asis_log": asis_logs[0]}


def normalize_asis_log_name(folder, log_name):
    """Alinea el nombre del log AS-IS con el `log_name` publicado en los metadatos."""
    if not isinstance(log_name, str) or not log_name.strip() or "/" in log_name or "\\" in log_name:
        raise TrainerOutputError("log_name no puede estar vacío ni contener separadores de ruta")
    info = inspect_model_package(folder)
    expected = info["asis_log"].with_name(log_name + "_ASIS.csv")
    if info["asis_log"] != expected:
        info["asis_log"].rename(expected)
        info["asis_log"] = expected
    return info
