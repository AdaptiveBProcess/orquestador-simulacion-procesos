"""Copia solo el código GenerativeLSTM necesario para entrenar modelos."""
import argparse
import shutil
import sys
from pathlib import Path


IGNORE = shutil.ignore_patterns(
    ".git", ".gitignore", "external_tools", "input_files", "tests", "__pycache__", "*.pyc"
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", required=True, help="raíz original con GenerativeLSTM/")
    parser.add_argument("--dest", required=True, help="destino de la copia preparada")
    args = parser.parse_args()
    legacy, dest = Path(args.legacy), Path(args.dest)
    source = legacy / "GenerativeLSTM"
    if not (source / "models_spec.ini").is_file() or not (source / "model_training" / "model_trainer.py").is_file():
        sys.exit("Falta GenerativeLSTM/models_spec.ini o model_training/model_trainer.py en %s" % source)
    if dest.exists():
        shutil.rmtree(str(dest))
    shutil.copytree(str(source), str(dest / "GenerativeLSTM"), ignore=IGNORE)
    print("Código original de entrenamiento ensamblado en %s" % dest)


if __name__ == "__main__":
    main()
