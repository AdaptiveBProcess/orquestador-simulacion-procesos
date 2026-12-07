#!/usr/bin/env python3
"""Ejecuta el pipeline completo sin Trainer, usando un paquete de modelo existente.

Es importante haber corrido previamente el entrenamiento y tener disponible un paquete de modelo en
`demo_resultados/full_pipeline/<carpeta_corrida>/modelo` (cambiar por la carpeta de la última corrida entrenada). Este script
prepara `demo_resultados/model_demo` copiando el paquete de modelo de la última corrida entrenada. Si `demo_resultados/model_demo` ya existe, se conserva y se usa como está. 


Uso con los servicios activos (Trainer no es necesario):

    docker compose -f infra/local/docker-compose.yml up --build -d declarative predictor simod merger prosimos bimp
    python scripts/demo_full_pipeline_pretrained.py

Para parar los contendores:

    docker compose -f infra/local/docker-compose.yml down
    docker compose -f infra/local/docker-compose.yml down -v
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from demo_full_pipeline import main as run_pipeline  # noqa: E402

MODEL_DEMO = ROOT / "demo_resultados" / "model_demo"
MODEL_SOURCE = (
    ROOT
    / "demo_resultados"
    / "full_pipeline"
    / "run_20261207T022607Z_d951fd64"   #< Cambiar por la carpeta de la última corrida entrenada >
    / "modelo"
)
OUTPUT_DIRECTORY = "demo_resultados/full_pipeline_pretrained"


def prepare_model_demo():
    if MODEL_DEMO.exists():
        if not MODEL_DEMO.is_dir():
            raise OSError("model_demo existe pero no es una carpeta: %s" % MODEL_DEMO)
        return MODEL_DEMO
    if not MODEL_SOURCE.is_dir():
        raise OSError("no encuentro el modelo de origen: %s" % MODEL_SOURCE)
    MODEL_DEMO.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(str(MODEL_SOURCE), str(MODEL_DEMO))
    print("Modelo preparado en %s" % MODEL_DEMO)
    return MODEL_DEMO


def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        return run_pipeline(
            pretrained_model=str(MODEL_DEMO),
            default_output=OUTPUT_DIRECTORY,
        )
    try:
        model_folder = prepare_model_demo()
    except OSError as exc:
        print("[x] No se pudo preparar model_demo: %s" % exc)
        return 2
    return run_pipeline(
        pretrained_model=str(model_folder),
        default_output=OUTPUT_DIRECTORY,
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrumpido. Las tareas ya enviadas continúan en sus servicios.")
        sys.exit(130)
