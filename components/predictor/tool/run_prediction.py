"""Proceso hijo: ejecuta la predicción ORIGINAL (TensorFlow) y deja el log generado en disco.

    python run_prediction.py <spec.json>

Corre aparte del servicio para que el servicio siga ligero y vivo aunque la predicción
agote la memoria. Reproduce lo que hacía `hallucinate` del repo original (predictor_adapter.py):
construye los parámetros, llama a ModelPredictor y quita las filas de las tareas Start/End.
"""
import json
import os
import sys
import traceback


def main(spec_path):
    with open(spec_path, encoding="utf-8") as handle:
        spec = json.load(handle)
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
    legacy = spec["legacy_root"]
    os.chdir(legacy)               # el original lee GenerativeLSTM/models_spec.ini relativo al directorio actual
    sys.path.insert(0, legacy)

    import pandas as pd
    from GenerativeLSTM.model_prediction import model_predictor as pr

    model_dir = spec["model_dir"].rstrip("/\\")
    log_name = spec["log_name"]
    parameters = {
        "filename": log_name + ".csv", "log_name": log_name, "activity": "pred_log",
        "variant": spec["variant"], "rep": 1, "is_single_exec": False, "one_timestamp": False,
        "include_org_log": False, "model_file": spec["model_file"], "folder": os.path.basename(model_dir),
        "processes": spec["processes"],
        "read_options": {
            "timeformat": spec["timeformat"], "one_timestamp": False, "filter_d_attrib": False,
            "column_names": {"Case ID": "caseid", "Activity": "task",
                             "lifecycle:transition": "event_type", "Resource": "user"},
        },
    }
    output = spec["output_dir"]
    os.makedirs(output, exist_ok=True)
    pr.ModelPredictor(parameters, input_folder=os.path.dirname(model_dir), output_folder=output,
                      rules_path=spec["rules_path"])

    # Posprocesado de `hallucinate`: quitar las filas de las tareas Start/End.
    path = os.path.join(output, parameters["filename"])
    log = pd.read_csv(path)
    log = log[~log["task"].isin(["Start", "End", "start", "end"])]
    log.to_csv(path, index=False)
    print("PREDICCION_TERMINADA")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except SystemExit:
        raise
    except BaseException:
        traceback.print_exc()
        sys.exit(1)
