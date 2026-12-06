"""Sustituye a `support_modules/traces_evaluation.py` del repo original (decisión D1).

El código de predicción original llama a cinco funciones de ese módulo. Aquí tienen
la misma firma y los mismos efectos sobre los DataFrames que reciben (conversión de
marcas de tiempo y columna `rank`, que acaba guardada en los CSV de trazas), pero la
decisión de si un caso cumple la regla la toma `shared.declarative_rules`, en Python
puro y verificada contra el original (ver shared/declarative_rules/evaluation.py).
Este archivo se copia a <legacy>/support_modules/ al construir la imagen.
"""
import os
from glob import glob

import pandas as pd

from shared.declarative_rules import Rule, case_complies, compliance, load_rules_ini, trace_complies


def get_stats_log_traces(traces_gen_path):
    """Copiada sin cambios del original: lee las trazas ya generadas de una carpeta."""
    files_gen = glob(os.path.join(traces_gen_path, "*.csv"))
    if len(files_gen) > 0:
        df_traces_generated = pd.concat((pd.read_csv(f) for f in files_gen))
        return df_traces_generated, files_gen
    return pd.DataFrame(), []


def extract_rules(path="GenerativeLSTM/rules.ini", verbose=False):
    rule = load_rules_ini(path)
    return {"path": list(rule.activities), "rule": rule.kind,
            "variation": rule.variation_op, "prop_variation": rule.variation_value}


def evaluate_condition_list(list_case, ac_index, act_paths, rule):
    return trace_complies(list_case, Rule(rule, tuple(act_paths), None), ac_index)


def evaluate_condition(df_case, ac_index, act_paths, rule):
    # Efecto sobre el argumento, igual que el original: la columna `rank`.
    df_case["rank"] = df_case.groupby("caseid")["start_timestamp"].rank().astype(int)
    events = list(zip(df_case["task"], df_case["start_timestamp"]))
    return case_complies(events, Rule(rule, tuple(act_paths), None))


class GenerateStats:
    def __init__(self, log, ac_index, act_paths, rule) -> None:
        self.log = log
        self.log["start_timestamp"] = pd.to_datetime(self.log["start_timestamp"])
        self.log["end_timestamp"] = pd.to_datetime(self.log["end_timestamp"])
        self.log["rank"] = self.log.groupby("caseid")["start_timestamp"].rank().astype(int)
        self.ac_index = ac_index
        self.act_paths = act_paths
        self.rule = rule

    def get_stats(self):
        cases = {}
        for caseid, task, start in zip(self.log["caseid"], self.log["task"], self.log["start_timestamp"]):
            cases.setdefault(caseid, []).append((task, start))
        result = compliance(cases, Rule(self.rule, tuple(self.act_paths), None))
        return result.compliant, result.total
