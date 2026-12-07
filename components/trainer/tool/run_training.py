"""Proceso hijo: ejecuta el entrenamiento original de GenerativeLSTM."""
import json
import os
import sys
import traceback


MODEL_TYPES = {
    "lstm": ["shared_cat", "concatenated"],
    "gru": ["shared_cat_gru", "concatenated_gru"],
    "lstm_cx": ["shared_cat_cx", "concatenated_cx"],
    "gru_cx": ["shared_cat_gru_cx", "concatenated_gru_cx"],
}


def main(spec_path):
    with open(spec_path, encoding="utf-8") as handle:
        spec = json.load(handle)
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
    legacy = spec["legacy_root"]
    os.chdir(legacy)
    sys.path.insert(0, legacy)

    from GenerativeLSTM.model_training import model_trainer

    model_family = spec["model_family"]
    parameters = {
        "read_options": {
            "timeformat": spec["timeformat"],
            "column_names": {
                "Case ID": "caseid",
                "Activity": "task",
                "lifecycle:transition": "event_type",
                "Resource": "user",
            },
            "one_timestamp": False,
        },
        "file_name": spec["file_name"],
        "opt_method": "bayesian",
        "max_eval": spec["max_eval"],
        "rp_sim": spec["rp_sim"],
        "batch_size": spec["batch_size"],
        "norm_method": spec["norm_method"],
        "imp": spec["imp"],
        "epochs": spec["epochs"],
        "n_size": spec["n_size"],
        "l_size": spec["l_size"],
        "lstm_act": spec["lstm_act"],
        "dense_act": spec["dense_act"],
        "optim": spec["optim"],
        "model_type": MODEL_TYPES[model_family],
    }

    model_trainer.ModelTrainer(
        parameters,
        input_folder=spec["input_dir"],
        output_folder=spec["output_dir"],
    )
    print("ENTRENAMIENTO_TERMINADO")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(1)
