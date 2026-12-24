#!/usr/bin/env python3
"""Ejecuta el pipeline completo sin Trainer, usando un paquete de modelo existente.

Es importante haber corrido previamente el entrenamiento y tener disponible un paquete de modelo en
`demo_resultados/full_pipeline/<carpeta_corrida>/modelo`. Este script toma automáticamente la corrida entrenada más reciente
de `demo_resultados/full_pipeline/` y prepara `demo_resultados/model_demo` copiando su paquete de modelo.
Si `demo_resultados/model_demo` ya existe, se conserva y se usa como está.

Antes de iniciar se puede configurar el servicios de almacenamiento:
    Local: cp infra/local/.env.local infra/local/.env

    S3/MinIO:
    cp infra/local/.env.s3 infra/local/.env   <- Aún está en desarrollo, no se recomienda usarlo.
    docker compose -f infra/local/docker-compose.yml --profile s3 up -d declarative predictor simod merger prosimos bimp  <- En local

Uso con los servicios activos (Trainer no es necesario):

    docker compose -f infra/local/docker-compose.yml up --build -d declarative predictor simod merger prosimos bimp
    python scripts/e2e/demo_full_pipeline_pretrained.py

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


def _latest_model_source():
    """Carpeta `modelo` de la corrida entrenada más reciente, o None si no hay ninguna."""
    base = ROOT / "demo_resultados" / "full_pipeline"
    candidates = [p for p in base.glob("run_*/modelo") if p.is_dir()]
    return max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None


MODEL_SOURCE = _latest_model_source()
OUTPUT_DIRECTORY = "demo_resultados/full_pipeline_pretrained"


def prepare_model_demo():
    if MODEL_DEMO.exists():
        if not MODEL_DEMO.is_dir():
            raise OSError("model_demo existe pero no es una carpeta: %s" % MODEL_DEMO)
        print("Se usa el modelo existente en %s (bórralo para regenerarlo desde la última corrida entrenada)" % MODEL_DEMO)
        return MODEL_DEMO
    if MODEL_SOURCE is None or not MODEL_SOURCE.is_dir():
        raise OSError("no hay ninguna corrida entrenada en demo_resultados/full_pipeline/<corrida>/modelo; "
                      "ejecuta antes scripts/demo_full_pipeline.py")
    MODEL_DEMO.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(str(MODEL_SOURCE), str(MODEL_DEMO))
    print("Modelo preparado en %s (copiado de %s)" % (MODEL_DEMO, MODEL_SOURCE))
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
