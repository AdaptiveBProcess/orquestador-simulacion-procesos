"""Modelo de I/O compartido: validación de paquetes de modelo y embeddings.

Usado por Trainer (escritura completa + embeddings) y Predictor (lectura ligera sin TF).
"""
import csv
import json
from pathlib import Path

REQUIRED_KEYS = ("index_ac", "index_rl", "max_trace_size", "scale_args", "model_type")


class ModelPackageError(Exception):
    """El paquete de modelo no está completo o no se puede usar."""

    pass


class TrainerOutputError(ModelPackageError):
    """La salida de entrenamiento no está completa o no se puede reutilizar.

    Subclase de ModelPackageError para que `except ModelPackageError` la capture.
    """

    pass


# ---------- Funciones comunes ----------


def count_cases(path, column="caseid"):
    """Cuenta casos únicos en un CSV (usado por Predictor)."""
    with open(str(path), "r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if column not in (reader.fieldnames or []):
            raise ModelPackageError("%s no tiene la columna %s" % (Path(path).name, column))
        return len(set(row[column] for row in reader))


# ---------- Funciones de Trainer (validación completa + embeddings) ----------


def find_embeddings(folder):
    """Devuelve el par de matrices de embeddings, exigiendo que pertenezcan al mismo log."""
    base = Path(folder)
    activities = sorted(p for p in base.rglob("ac_*.emb") if p.is_file())
    roles = sorted(p for p in base.rglob("rl_*.emb") if p.is_file())
    if len(activities) != 1 or len(roles) != 1:
        raise TrainerOutputError(
            "la caché debe contener exactamente un archivo ac_*.emb y uno rl_*.emb"
        )
    activity_suffix = activities[0].name[len("ac_") :]
    role_suffix = roles[0].name[len("rl_") :]
    if activity_suffix != role_suffix:
        raise TrainerOutputError("las matrices de actividades y roles no corresponden al mismo log")
    if activities[0].stat().st_size == 0 or roles[0].stat().st_size == 0:
        raise TrainerOutputError("la caché contiene una matriz de embeddings vacía")
    return activities[0], roles[0]


def inspect_model_package(folder):
    """Verifica la estructura mínima que necesita Predictor y devuelve sus archivos clave.

    Usado por Trainer al finalizar el entrenamiento.
    """
    base = Path(folder)
    models = sorted(p for p in base.glob("*.h5") if p.is_file())
    if len(models) != 1:
        raise TrainerOutputError("el resultado debe traer exactamente un archivo .h5 en su raíz (hay %d)" % len(models))

    parameters_path = base / "parameters" / "model_parameters.json"
    test_log = base / "parameters" / "test_log.csv"
    asis_logs = sorted(p for p in (base / "parameters").glob("*_ASIS.csv") if p.is_file())
    if not parameters_path.is_file():
        raise TrainerOutputError("falta parameters/model_parameters.json")
    if not test_log.is_file():
        raise TrainerOutputError("falta parameters/test_log.csv")
    if len(asis_logs) != 1:
        raise TrainerOutputError("el resultado debe traer exactamente un parameters/*_ASIS.csv (hay %d)" % len(asis_logs))

    try:
        parameters = json.loads(parameters_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TrainerOutputError("parameters/model_parameters.json no se puede leer: %s" % exc)
    missing = [key for key in REQUIRED_KEYS if key not in parameters]
    if missing:
        raise TrainerOutputError("model_parameters.json está incompleto: falta %s" % ", ".join(missing))
    return {
        "model_file": models[0],
        "parameters": parameters,
        "test_log": test_log,
        "asis_log": asis_logs[0],
    }


def normalize_asis_log_name(folder, log_name):
    """Alinea el nombre del log AS-IS con el `log_name` publicado en los metadatos.

    Usado por Trainer antes de publicar el artefacto `modelo`.
    """
    if not isinstance(log_name, str) or not log_name.strip() or "/" in log_name or "\\" in log_name:
        raise TrainerOutputError("log_name no puede estar vacío ni contener separadores de ruta")
    info = inspect_model_package(folder)
    expected = info["asis_log"].with_name(log_name + "_ASIS.csv")
    if info["asis_log"] != expected:
        info["asis_log"].rename(expected)
        info["asis_log"] = expected
    return info


# ---------- Funciones de Predictor (lectura ligera, sin validar embeddings) ----------


def inspect_model(folder):
    """Comprueba el paquete y devuelve {model_file, activities, test_cases}.

    Versión ligera para Predictor: no valida embeddings, solo lo necesario para generar.
    """
    base = Path(folder)
    h5 = sorted(p.name for p in base.glob("*.h5"))
    if len(h5) != 1:
        raise ModelPackageError("el paquete debe traer exactamente un archivo .h5 en su raíz (hay %d)" % len(h5))
    params_path = base / "parameters" / "model_parameters.json"
    if not params_path.is_file():
        raise ModelPackageError("falta parameters/model_parameters.json")
    try:
        params = json.loads(params_path.read_text(encoding="utf-8"))
    except ValueError:
        raise ModelPackageError("parameters/model_parameters.json no es un JSON válido")
    missing = [k for k in REQUIRED_KEYS if k not in params]
    if missing:
        raise ModelPackageError(
            "model_parameters.json no está completo: falta %s (un entrenamiento que no terminó bien deja el modelo así)"
            % ", ".join(missing)
        )
    if not (base / "parameters" / "test_log.csv").is_file():
        raise ModelPackageError("falta parameters/test_log.csv")
    if len(list((base / "parameters").glob("*_ASIS.csv"))) != 1:
        raise ModelPackageError("el paquete debe traer exactamente un parameters/*_ASIS.csv")
    activities = sorted(set(v for v in params["index_ac"].values() if v not in ("start", "end")))
    return {"model_file": h5[0], "activities": activities, "test_cases": count_cases(base / "parameters" / "test_log.csv")}