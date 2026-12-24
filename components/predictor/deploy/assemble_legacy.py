"""Arma la disposición del código original que necesita la predicción (se ejecuta al construir la imagen).

    python assemble_legacy.py --legacy <repo original> --dest /opt/legacy

Resultado:
    <dest>/GenerativeLSTM/            copia del submódulo, sin external_tools, input_files ni tests, con los parches
    <dest>/support_modules/xes_writer.py            copiado del repo original
    <dest>/support_modules/traces_evaluation.py     la capa de compatibilidad de este componente

Parches sobre model_prediction/event_log_predictor.py (reemplazo de texto EXACTO; si el código
original cambia, el ensamblado falla en lugar de aplicar algo distinto):
  P1'  el número de procesos del Pool sale del parámetro `processes` (el original usaba todos los núcleos;
       con 8 procesos en 16 GB se agotó la memoria).
  P2   con meta de cumplimiento del 100%, sigue agregando trazas que cumplen hasta el tamaño pedido
       (el original se detenía al llegar la proporción a 1 y dejaba el log casi vacío).
Parche sobre model_prediction/model_predictor.py (misma regla de texto EXACTO):
  P3   en export_predictions, pd.to_datetime recibe format='mixed' al convertir start_timestamp y
       end_timestamp. Con pandas 2.x, to_datetime infiere el formato de la primera fila y falla si otra
       fila no lo cumple (por ejemplo, con y sin fracción de segundo: ValueError "doesn't match format
       '%Y-%m-%d %H:%M:%S.%f'"). Cada una de las dos conversiones aparece 2 veces en el original.
Solo biblioteca estándar. --skip-patches existe únicamente para comparar con el comportamiento original.
"""
import argparse
import shutil
import sys
from pathlib import Path

IGNORE = shutil.ignore_patterns(".git", ".gitignore", "external_tools", "input_files", "tests", "__pycache__", "*.pyc")

P1_OLD = "        cpu_count = multiprocessing.cpu_count()\n"
P1_NEW = "        cpu_count = parms.get('processes') or multiprocessing.cpu_count()\n"
P2_OLD = "                    elif cond and current_prop < parms['new_prop_cases']:\n"
P2_NEW = (
    "                    # A 100% target still needs more compliant traces to reach the requested log size.\n"
    "                    elif cond and (\n"
    "                        current_prop < parms['new_prop_cases']\n"
    "                        or (\n"
    "                            parms['new_prop_cases'] == 1\n"
    "                            and len(files_gen) < parms['len_log']\n"
    "                        )\n"
    "                    ):\n"
)
# P3: se busca la llamada sin la indentación ni el resto de la línea, para no depender de ellos.
P3_START_OLD = "pd.to_datetime(final_log['start_timestamp'].str.replace('UTC', ''))"
P3_START_NEW = "pd.to_datetime(final_log['start_timestamp'].str.replace('UTC', ''), format='mixed')"
P3_END_OLD = "pd.to_datetime(final_log['end_timestamp'].str.replace('UTC', ''))"
P3_END_NEW = "pd.to_datetime(final_log['end_timestamp'].str.replace('UTC', ''), format='mixed')"


def apply_patches(path, patches):
    """Aplica reemplazos de texto exacto; cada uno debe aparecer exactamente `expected` veces."""
    text = Path(path).read_text(encoding="utf-8")
    for name, old, new, expected in patches:
        found = text.count(old)
        if found != expected:
            sys.exit("El parche %s no coincide con el código original: se esperaban %d aparición(es) y hay %d en %s. "
                     "El código de legacy/ cambió; hay que revisar el parche." % (name, expected, found, path))
        text = text.replace(old, new)
    with open(str(path), "w", encoding="utf-8", newline="\n") as patched:
        patched.write(text)


def patch_predictor(path):
    apply_patches(path, (("P1'", P1_OLD, P1_NEW, 2), ("P2", P2_OLD, P2_NEW, 1)))


def patch_model_predictor(path):
    apply_patches(path, (
        ("P3 (start_timestamp)", P3_START_OLD, P3_START_NEW, 2),
        ("P3 (end_timestamp)", P3_END_OLD, P3_END_NEW, 2),
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--legacy", required=True, help="carpeta del repo original (con GenerativeLSTM/ y support_modules/)")
    parser.add_argument("--dest", required=True)
    parser.add_argument("--skip-patches", action="store_true")
    args = parser.parse_args()
    legacy, dest = Path(args.legacy), Path(args.dest)
    shim = Path(__file__).resolve().parents[1] / "tool" / "legacy_shim" / "traces_evaluation.py"
    for required in (legacy / "GenerativeLSTM" / "models_spec.ini", legacy / "support_modules" / "xes_writer.py", shim):
        if not required.is_file():
            sys.exit("Falta %s" % required)

    if dest.exists():
        shutil.rmtree(str(dest))
    shutil.copytree(str(legacy / "GenerativeLSTM"), str(dest / "GenerativeLSTM"), ignore=IGNORE)
    (dest / "support_modules").mkdir(parents=True)
    (dest / "support_modules" / "__init__.py").write_text("", encoding="utf-8")
    shutil.copyfile(str(legacy / "support_modules" / "xes_writer.py"), str(dest / "support_modules" / "xes_writer.py"))
    shutil.copyfile(str(shim), str(dest / "support_modules" / "traces_evaluation.py"))
    if not args.skip_patches:
        patch_predictor(dest / "GenerativeLSTM" / "model_prediction" / "event_log_predictor.py")
        patch_model_predictor(dest / "GenerativeLSTM" / "model_prediction" / "model_predictor.py")
    print("Código original ensamblado en %s%s" % (dest, " (SIN parches)" if args.skip_patches else " (con parches P1', P2 y P3)"))


if __name__ == "__main__":
    main()