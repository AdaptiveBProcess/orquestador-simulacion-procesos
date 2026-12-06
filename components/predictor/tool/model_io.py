"""Lectura del paquete de modelo que entrega el Trainer (sin TensorFlow)."""
import csv
import json
from pathlib import Path

REQUIRED_KEYS = ("index_ac", "index_rl", "max_trace_size", "scale_args", "model_type")


class ModelPackageError(Exception):
    """El paquete de modelo no está completo o no se puede usar."""


def count_cases(path, column="caseid"):
    with open(str(path), "r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if column not in (reader.fieldnames or []):
            raise ModelPackageError("%s no tiene la columna %s" % (Path(path).name, column))
        return len(set(row[column] for row in reader))


def inspect_model(folder):
    """Comprueba el paquete y devuelve {model_file, activities, test_cases}."""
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
            % ", ".join(missing))
    if not (base / "parameters" / "test_log.csv").is_file():
        raise ModelPackageError("falta parameters/test_log.csv")
    if len(list((base / "parameters").glob("*_ASIS.csv"))) != 1:
        raise ModelPackageError("el paquete debe traer exactamente un parameters/*_ASIS.csv")
    activities = sorted(set(v for v in params["index_ac"].values() if v not in ("start", "end")))
    return {"model_file": h5[0], "activities": activities,
            "test_cases": count_cases(base / "parameters" / "test_log.csv")}
