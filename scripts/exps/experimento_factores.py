#!/usr/bin/env python3
"""Prueba qué factores cambian la frecuencia de bucles en Prosimos/BIMP.

Reutiliza las piezas de experimento_tamanos_modelo.py (ejecución de tareas y detección de
bucles) y añade: varios factores a la vez, modelos repetidos por configuración, error del
servicio en el CSV e intervalos de confianza.

FACTORES
  De entrenamiento (cada combinación es una "configuración"; exigen reentrenar):
      --tamanos      tamaño de la capa LSTM        (por defecto: 50)
      --epochs       épocas                        (por defecto: 20)
      --max-eval     evaluaciones del Trainer      (por defecto: 1)
      --familias     lstm | gru | lstm_cx | gru_cx (por defecto: lstm)
  De predicción (NO exigen reentrenar: todas las variantes se prueban sobre el MISMO modelo,
  así la comparación entre variantes es pareada):
      --variantes    Random Choice | Arg Max | Rules Based Random Choice | Rules Based Arg Max
                     (por defecto: las 4)

DISEÑO
  Por cada configuración se entrenan --repeticiones modelos (por defecto 2). Con cada
  modelo y cada variante se hacen --predicciones predicciones (por defecto 10) por regla.
  Las variantes "Arg Max" eligen siempre la opción más probable; ASUMO que generan casi
  lo mismo en cada predicción, por eso usan --pred-argmax predicciones (por defecto 1) y
  su muestra real es el número de modelos. Si tu Predictor las hace variar, sube
  --pred-argmax.
  Por defecto: 1 configuración x 2 modelos x (10+10+1+1 predicciones) x 1 regla = 44
  predicciones, unas 2.6 h a ~215 s cada una, más 2 entrenamientos. El script imprime
  la estimación antes de empezar.

QUÉ MIDE
  Por configuración y variante: predicciones, cuántas llegaron a simular, cuántas
  terminaron sin bucle en Prosimos Y BIMP ("Ambos OK"), el % con intervalo de confianza
  de Wilson al 95 % y el % de cada modelo por separado. Si los % por modelo de una misma
  configuración difieren mucho, la variación entre entrenamientos es grande y un factor
  tendría que superarla para ser creíble.
  Las comparaciones (prueba exacta de Fisher) son ORIENTATIVAS: las predicciones de un
  mismo modelo no son independientes, así que los p-valores son optimistas.

EJEMPLOS (desde la raíz, con los servicios levantados)
  # solo variantes de predicción, 2 modelos (por defecto)
  python scripts/exps/experimento_factores.py
  # épocas y max-eval sobre la variante de siempre
  python scripts/exps/experimento_factores.py --variantes "Rules Based Random Choice" \\
      --epochs 20 100 --max-eval 1 3 --repeticiones 3
  # familias y tamaños
  python scripts/exps/experimento_factores.py --familias lstm gru --tamanos 25 100 \\
      --variantes "Rules Based Random Choice"

SALIDA: demo_resultados/experimento_factores/<run_id>/
  predicciones.csv  una fila por predicción, en vivo, con error_generacion y, desde que se
                    genera el log, casos_generados y eventos_generados (tamaño del log
                    generado; quedan vacías si no se pudo contar)
  resumen.json      grupos, % por modelo, intervalos y comparaciones
"""
import argparse
import base64
import csv
import itertools
import json
import os
import re
import shutil
import sys
import time
from math import comb, sqrt
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import demo_full_pipeline as demo  # noqa: E402
from shared.data_access.ids import new_id  # noqa: E402
from experimento_paper_pe import PE_RULES, check_rules_in_log  # noqa: E402
from experimento_tamanos_modelo import (  # noqa: E402
    PRE_TASKS, SIM_TASKS, aggregate, make_ns, must, run_step, simulate, steps_by_task,
)

VARIANTES = ("Random Choice", "Arg Max", "Rules Based Random Choice", "Rules Based Arg Max")
FAMILIAS = ("lstm", "gru", "lstm_cx", "gru_cx")
REF_VARIANTE = "Rules Based Random Choice"
SECONDS_PER_PREDICTION = 215  # medido en las corridas anteriores
CSV_FIELDS = (
    "config_id", "config", "familia", "tamano", "epochs", "max_eval", "repeticion", "variante",
    "regla_idx", "regla", "prediccion", "estado_generacion", "error_generacion",
    "casos_generados", "eventos_generados",
    "prosimos", "prosimos_bucles", "bimp", "bimp_bucles", "segundos", "run_id",
)


# ----------------------------------------------------------------------------
# Estadística mínima
# ----------------------------------------------------------------------------
def wilson(k, n, z=1.96):
    """Intervalo de Wilson al 95 % (en %)."""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    a = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return 100 * (c - a) / d, 100 * (c + a) / d


def fisher_p(k1, n1, k2, n2):
    """Prueba exacta de Fisher de dos colas para k1/n1 vs k2/n2."""
    n, r = n1 + n2, k1 + k2
    if n == 0:
        return 1.0

    def prob(x):
        return comb(n1, x) * comb(n2, r - x) / comb(n, r)

    p0 = prob(k1)
    total = sum(prob(x) for x in range(max(0, r - n2), min(n1, r) + 1) if prob(x) <= p0 + 1e-12)
    return min(1.0, total)


def is_ok(row):
    return row["prosimos"] == "exitosa" and row["bimp"] == "exitosa"


# ----------------------------------------------------------------------------
# Configuraciones y resumen
# ----------------------------------------------------------------------------
def build_configs(args):
    configs = []
    grid = itertools.product(args.familias, args.tamanos, args.epochs, args.max_eval)
    for i, (family, size, epochs, max_eval) in enumerate(grid, start=1):
        configs.append({"id": "c%d" % i, "model_family": family, "l_size": size,
                        "epochs": epochs, "max_eval": max_eval})
    return configs


def config_label(cfg):
    return "%s e%d m%d t%d" % (cfg["model_family"], cfg["epochs"], cfg["max_eval"], cfg["l_size"])


def predictions_for(args, variante):
    return args.pred_argmax if "arg max" in variante.lower() else args.predicciones


def summarize(rows, configs, variantes):
    """Un registro por (configuración, variante) con conteos, intervalo y % por modelo."""
    groups = {}
    for row in rows:
        groups.setdefault((row["config_id"], row["variante"]), []).append(row)
    summary = []
    for cfg in configs:
        for variante in variantes:
            group = groups.get((cfg["id"], variante))
            if not group:
                continue
            agg = aggregate(group)
            low, high = wilson(agg["ambos_ok"], agg["predicciones"])
            by_model = {}
            for row in group:
                by_model.setdefault(row["repeticion"], []).append(row)
            models = [{"modelo": m, "ok": sum(1 for r in rs if is_ok(r)), "n": len(rs)}
                      for m, rs in sorted(by_model.items())]
            summary.append({
                "config_id": cfg["id"], "config": config_label(cfg), "variante": variante,
                "modelos": len(models), "agregado": agg,
                "ic95": [round(low, 1), round(high, 1)], "por_modelo": models,
            })
    return summary


def comparisons(summary, ref_variante):
    """Comparaciones orientativas: variantes contra la de referencia (mismo modelo) y
    configuraciones contra la primera (misma variante)."""
    by_key = {(s["config_id"], s["variante"]): s for s in summary}
    out = []
    for cfg_id in dict.fromkeys(s["config_id"] for s in summary):
        ref = by_key.get((cfg_id, ref_variante))
        if not ref:
            continue
        for s in summary:
            if s["config_id"] == cfg_id and s["variante"] != ref_variante:
                a, b = s["agregado"], ref["agregado"]
                out.append({
                    "tipo": "variante", "grupo": s["config"], "comparado": s["variante"],
                    "contra": ref_variante, "ok": a["ambos_ok"], "n": a["predicciones"],
                    "ok_ref": b["ambos_ok"], "n_ref": b["predicciones"],
                    "p": round(fisher_p(a["ambos_ok"], a["predicciones"], b["ambos_ok"], b["predicciones"]), 3),
                })
    first_cfg = summary[0]["config_id"] if summary else None
    for s in summary:
        base = by_key.get((first_cfg, s["variante"]))
        if s["config_id"] != first_cfg and base:
            a, b = s["agregado"], base["agregado"]
            out.append({
                "tipo": "configuracion", "grupo": s["variante"], "comparado": s["config"],
                "contra": base["config"], "ok": a["ambos_ok"], "n": a["predicciones"],
                "ok_ref": b["ambos_ok"], "n_ref": b["predicciones"],
                "p": round(fisher_p(a["ambos_ok"], a["predicciones"], b["ambos_ok"], b["predicciones"]), 3),
            })
    return out


def print_report(summary, comps, training):
    print("\n  %-18s %-27s %-4s %-5s %-5s %-5s %-6s %-11s %s" % (
        "Config", "Variante", "Mod.", "Pred", "Sim.", "OK", "%", "IC95", "OK por modelo"))
    for s in summary:
        agg = s["agregado"]
        per_model = " ".join("%d/%d" % (m["ok"], m["n"]) for m in s["por_modelo"])
        print("  %-18s %-27s %-4d %-5d %-5d %-5d %-6.1f %-11s %s" % (
            s["config"], s["variante"], s["modelos"], agg["predicciones"], agg["simuladas"],
            agg["ambos_ok"], agg["pct_ambos_ok"], "%d-%d%%" % tuple(s["ic95"]), per_model))
    print("  (OK = Prosimos y BIMP sin bucle ni fallo; % sobre predicciones intentadas)")
    failed = {k: v for k, v in training.items() if v != "ok"}
    for key, message in failed.items():
        print("  entrenamiento %s: %s" % (key, message))
    if comps:
        print("\n  Comparaciones orientativas (Fisher; las predicciones de un modelo no son independientes):")
        for c in comps:
            print("    %-13s [%s] %s: %d/%d vs %s: %d/%d  p=%.3f" % (
                c["tipo"], c["grupo"], c["comparado"], c["ok"], c["n"], c["contra"], c["ok_ref"], c["n_ref"], c["p"]))


# ----------------------------------------------------------------------------
# Una predicción (como en experimento_tamanos_modelo, pero guardando el error)
# ----------------------------------------------------------------------------
# Cuenta casos y eventos del log generado, dentro del contenedor del Predictor (solo lectura).
# Toma el primer .csv/.csv.gz del artefacto; la columna de caso es la primera que coincida con
# caseid / case_id / Case ID / case:concept:name y, si ninguna coincide, la primera columna.
_COUNT_CODE = r"""
import csv, gzip, json, os, sys
path = sys.argv[1]
files = []
if os.path.isdir(path):
    for root, _, names in os.walk(path):
        files += [os.path.join(root, n) for n in sorted(names) if n.endswith((".csv", ".csv.gz"))]
elif os.path.isfile(path):
    files = [path]
if not files:
    print(json.dumps({"error": "sin csv"}))
    sys.exit(0)
f = files[0]
opener = gzip.open if f.endswith(".gz") else open
with opener(f, "rt", encoding="utf-8", errors="replace", newline="") as h:
    header = h.readline()
    delim = max(",;\t", key=header.count)
    cols = next(csv.reader([header], delimiter=delim))
    names = ("caseid", "case_id", "Case ID", "case:concept:name", "case")
    col = next((c for c in names if c in cols), cols[0])
    i = cols.index(col)
    cases, events = set(), 0
    for row in csv.reader(h, delimiter=delim):
        if len(row) > i:
            cases.add(row[i])
            events += 1
print(json.dumps({"casos": len(cases), "eventos": events, "columna": col}))
"""
_COUNT_COMMAND = "import base64;exec(base64.b64decode('%s').decode())" % base64.b64encode(
    _COUNT_CODE.encode("utf-8")).decode("ascii")
_COUNT_WARNED = []


def count_generated(ui, ref):
    """Casos y eventos del log generado; si algo falla devuelve vacío y no detiene el experimento."""
    empty = {"casos_generados": "", "eventos_generados": ""}
    if not ref:
        return empty
    path = "/data/store/%s/artifacts/%s/data" % (ref["run_id"], ref["artifact_id"])
    result = demo.dc("exec", "-T", "predictor", "python", "-c", _COUNT_COMMAND, path)
    try:
        info = json.loads((result.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        info = None
    if result.returncode != 0 or not isinstance(info, dict) or "casos" not in info:
        if not _COUNT_WARNED:
            _COUNT_WARNED.append(True)
            detail = info.get("error") if isinstance(info, dict) else demo._command_error(result)
            ui.warning("no pude contar los casos del log generado (%s); la columna queda vacía." % detail)
        return empty
    return {"casos_generados": info["casos"], "eventos_generados": info["eventos"]}


def short(text):
    return " ".join(str(text).split())[-300:]


def run_prediction(ui, args, steps, run_id, rule_refs, label):
    local = dict(rule_refs)
    row = {"estado_generacion": "ok", "error_generacion": "", "casos_generados": "", "eventos_generados": "",
           "prosimos": "omitida",
           "prosimos_bucles": 0, "bimp": "omitida", "bimp_bucles": 0}
    for task in PRE_TASKS:
        record = run_step(ui, steps[task], run_id, local, "%s %s" % (label, task.split(".")[0]))
        if record.get("status") != "exitosa":
            row["estado_generacion"] = "%s:%s" % (task, record.get("status"))
            row["error_generacion"] = short((record.get("error") or {}).get("message", ""))
            ui.error("%s: %s terminó como %s" % (label, task, record.get("status")))
            return row, local
        if task == "predictor.generar_log":
            row.update(count_generated(ui, local.get("generado")))
    for task, name in SIM_TASKS:
        state, loops, _ = simulate(ui, steps[task], run_id, local, "%s %s" % (label, name), args)
        row[name] = state
        row[name + "_bucles"] = loops
        text = "%s %s: %s%s" % (label, name, state, " (%d bucles)" % loops if loops else "")
        (ui.ok if state == "exitosa" else ui.warning)(text)
    return row, local


# ----------------------------------------------------------------------------
def parse_args():
    parser = argparse.ArgumentParser(
        description="Prueba otros factores (variante, épocas, max-eval, familia, tamaño) sobre los bucles.")
    parser.add_argument("--log", default=str(demo.BASELINE_LOG), help="log de PurchasingExample")
    parser.add_argument("--config", default=str(demo.SIMOD_CONFIG), help="configuración de Simod")
    parser.add_argument("--log-name")
    parser.add_argument("--tamanos", type=int, nargs="+", default=[50])
    parser.add_argument("--epochs", type=int, nargs="+", default=[20])
    parser.add_argument("--max-eval", type=int, nargs="+", default=[1])
    parser.add_argument("--familias", nargs="+", default=["lstm"], choices=FAMILIAS)
    parser.add_argument("--variantes", nargs="+", default=list(VARIANTES), choices=VARIANTES)
    parser.add_argument("--repeticiones", type=int, default=2, help="modelos entrenados por configuración")
    parser.add_argument("--predicciones", type=int, default=10, help="predicciones por modelo, variante y regla")
    parser.add_argument("--pred-argmax", type=int, default=1,
                        help="predicciones para las variantes Arg Max (se asumen casi deterministas)")
    parser.add_argument("--reglas", type=int, nargs="+", default=[6],
                        help="números de regla de PurchasingExample (1-%d); por defecto la 6" % len(PE_RULES))
    parser.add_argument("--regla", action="append", help="regla propia (repetible); reemplaza a --reglas")
    parser.add_argument("--max-fallos-generacion", type=int, default=3,
                        help="si fallan tantas generaciones seguidas, se salta el resto de ese grupo")
    parser.add_argument("--variacion", default="=1")
    parser.add_argument("--rp-sim", type=float, default=0.85)
    parser.add_argument("--procesos", type=int, default=1)
    parser.add_argument("--casos", type=int, default=20)
    parser.add_argument("--timeout-entrenamiento", type=int, default=21600)
    parser.add_argument("--timeout-prediccion", type=int, default=7200)
    parser.add_argument("--timeout-simod", type=int, default=3600)
    parser.add_argument("--timeout-simulacion", type=int, default=1800)
    parser.add_argument("--patron-bucle", default="Infinite loop was detected")
    parser.add_argument("--sin-logs-docker", action="store_true")
    parser.add_argument("--copiar", choices=("nada", "bucles", "todo"), default="nada")
    parser.add_argument("--sin-color", action="store_true")
    parser.add_argument("--salida", default="demo_resultados/experimento_factores")
    args = parser.parse_args()
    for name in ("tamanos", "epochs", "max_eval", "familias", "variantes"):
        setattr(args, name, list(dict.fromkeys(getattr(args, name))))
    return args


def main():
    args = parse_args()
    if os.name == "nt" and hasattr(os, "system"):
        os.system("")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ui = demo.Ui(color=not args.sin_color and "NO_COLOR" not in os.environ)

    log_file = Path(args.log).expanduser().resolve()
    config_file = Path(args.config).expanduser().resolve()
    if not log_file.is_file():
        ui.error("no encuentro el log: %s" % log_file)
        return 2
    if not config_file.is_file():
        ui.error("no encuentro la configuración de Simod: %s" % config_file)
        return 2
    if args.regla:
        selected = [(i, "propia", rule) for i, rule in enumerate(args.regla, start=1)]
    else:
        if any(i < 1 or i > len(PE_RULES) for i in args.reglas):
            ui.error("--reglas debe estar entre 1 y %d" % len(PE_RULES))
            return 2
        selected = [(i, PE_RULES[i - 1][0], PE_RULES[i - 1][1]) for i in dict.fromkeys(args.reglas)]
    numbers = args.tamanos + args.epochs + args.max_eval + [
        args.repeticiones, args.predicciones, args.pred_argmax, args.max_fallos_generacion,
        args.procesos, args.casos, args.timeout_entrenamiento, args.timeout_prediccion,
        args.timeout_simod, args.timeout_simulacion]
    if any(value < 1 for value in numbers) or not 0 <= args.rp_sim <= 1:
        ui.error("los tamaños, épocas, repeticiones, predicciones y timeouts deben ser mayores que cero.")
        return 2
    try:
        re.compile(args.patron_bucle)
    except re.error as exc:
        ui.error("--patron-bucle no es una expresión regular válida: %s" % exc)
        return 2
    if shutil.which("docker") is None:
        ui.error("no encuentro el comando docker; levanta Docker Desktop y vuelve a intentar.")
        return 2

    configs = build_configs(args)
    log_name = args.log_name or demo._log_name(log_file)
    run_id = new_id("run")
    out_dir = demo.ROOT / args.salida / run_id
    per_model = sum(predictions_for(args, v) for v in args.variantes) * len(selected)
    total = len(configs) * args.repeticiones * per_model
    hours = total * SECONDS_PER_PREDICTION / 3600.0
    ui.title("Experimento de factores (corrida %s)" % run_id)
    ui.detail("%d configuración(es) x %d modelo(s) x %d variante(s) x %d regla(s) = %d predicciones"
              % (len(configs), args.repeticiones, len(args.variantes), len(selected), total))
    ui.detail("estimación: ~%.1f h de predicciones (a ~%d s cada una) más %d entrenamiento(s)"
              % (hours, SECONDS_PER_PREDICTION, len(configs) * args.repeticiones))
    for cfg in configs:
        ui.detail("%s: %s" % (cfg["id"], config_label(cfg)))
    check_rules_in_log(ui, log_file, [rule for _, _, rule in selected])
    out_dir.mkdir(parents=True, exist_ok=True)

    csv_handle = open(str(out_dir / "predicciones.csv"), "w", newline="", encoding="utf-8")
    writer = csv.DictWriter(csv_handle, fieldnames=CSV_FIELDS)
    writer.writeheader()
    csv_handle.flush()

    def ns_for(cfg, variante, regla):
        return make_ns(args, model_family=cfg["model_family"], l_size=[cfg["l_size"]], epochs=cfg["epochs"],
                       max_eval=cfg["max_eval"], variante=variante, regla=regla)

    rows, training, exit_code = [], {}, 0
    try:
        demo.check_services(ui)
        log_name, base = demo.register_inputs(run_id, log_file, config_file, log_name, ui)
        ui.ok("log de entrada: %s" % log_name)

        ui.title("Validar reglas")
        rule_refs = {}
        for index, _, regla in selected:
            local = dict(base)
            record = run_step(ui, steps_by_task(ns_for(configs[0], args.variantes[0], regla), log_name)[
                "declarative.validar_regla"], run_id, local, "regla %d" % index)
            if record.get("status") == "exitosa":
                rule_refs[index] = local["regla"]
                ui.ok("regla %d válida: %s" % (index, regla))
            else:
                ui.error("regla %d inválida (%s): %s" % (index, record.get("status"), regla))
        if not rule_refs:
            raise demo.FlowError("ninguna regla pasó la validación.")

        ui.title("Simod: descubrir modelo AS-IS")
        must(run_step(ui, steps_by_task(ns_for(configs[0], args.variantes[0], selected[0][2]), log_name)[
            "simod.descubrir_asis"], run_id, base, "AS-IS"), "simod.descubrir_asis")

        done = 0
        consecutive_down = 0
        for cfg in configs:
            for rep in range(1, args.repeticiones + 1):
                key = "%s#%d" % (cfg["id"], rep)
                ui.title("Entrenar %s (modelo %d de %d)" % (config_label(cfg), rep, args.repeticiones))
                model_refs = dict(base)
                steps = steps_by_task(ns_for(cfg, args.variantes[0], selected[0][2]), log_name)
                record = run_step(ui, steps["trainer.entrenar"], run_id, model_refs, "entrenar " + key)
                if record.get("status") != "exitosa":
                    error = record.get("error") or {}
                    training[key] = "%s: %s" % (record.get("status"), short(error.get("message", "sin detalle")))
                    ui.error("entrenamiento %s: %s" % (key, training[key]))
                    done += per_model
                    continue
                training[key] = "ok"

                for variante in args.variantes:
                    npred = predictions_for(args, variante)
                    for index, _, regla in selected:
                        if index not in rule_refs:
                            done += npred
                            continue
                        rule_local = dict(model_refs)
                        rule_local["regla"] = rule_refs[index]
                        steps = steps_by_task(ns_for(cfg, variante, regla), log_name)
                        streak = 0
                        for k in range(1, npred + 1):
                            done += 1
                            label = "[%s m%d %s r%d p%d]" % (cfg["id"], rep, variante, index, k)
                            ui.title("Predicción %d de %d %s" % (done, total, label))
                            started = time.monotonic()
                            row, local = run_prediction(ui, args, steps, run_id, rule_local, label)
                            row.update({
                                "config_id": cfg["id"], "config": config_label(cfg), "familia": cfg["model_family"],
                                "tamano": cfg["l_size"], "epochs": cfg["epochs"], "max_eval": cfg["max_eval"],
                                "repeticion": rep, "variante": variante, "regla_idx": index, "regla": regla,
                                "prediccion": k, "segundos": int(time.monotonic() - started), "run_id": run_id})
                            rows.append(row)
                            writer.writerow(row)
                            csv_handle.flush()

                            has_loop = row["prosimos"] == "bucle" or row["bimp"] == "bucle"
                            if args.copiar == "todo" or (args.copiar == "bucles" and has_loop):
                                keep = {name: local[name] for name in
                                        ("generado", "modelo_tobe", "fusionado", "resultado_prosimos", "resultado_bimp")
                                        if name in local}
                                demo.copy_outputs(ui, run_id, keep, os.path.join(
                                    args.salida, "artefactos", "%s_m%d_%s_r%d_p%d" % (
                                        cfg["id"], rep, variante.replace(" ", ""), index, k)))

                            gen_failed = row["estado_generacion"] != "ok"
                            streak = streak + 1 if gen_failed else 0
                            down = "sin_respuesta" in row["estado_generacion"] or "sin_respuesta" in (
                                row["prosimos"], row["bimp"])
                            consecutive_down = consecutive_down + 1 if down else 0
                            if consecutive_down >= 3:
                                raise demo.FlowError("3 predicciones seguidas sin respuesta de los servicios; se aborta.")
                            if streak >= args.max_fallos_generacion:
                                ui.warning("%d generaciones seguidas fallaron; se salta el resto de este grupo." % streak)
                                done += npred - k
                                break
    except demo.FlowError as exc:
        ui.error(str(exc))
        exit_code = 1
    except KeyboardInterrupt:
        ui.warning("interrumpido; se resume lo ejecutado hasta ahora.")
        exit_code = 130
    finally:
        csv_handle.close()

    ui.title("Resumen")
    summary = summarize(rows, configs, args.variantes)
    ref = REF_VARIANTE if REF_VARIANTE in args.variantes else args.variantes[0]
    comps = comparisons(summary, ref)
    print_report(summary, comps, training)
    with open(str(out_dir / "resumen.json"), "w", encoding="utf-8") as handle:
        json.dump({"run_id": run_id, "parametros": vars(args), "configuraciones": configs,
                   "entrenamiento": training, "grupos": summary, "comparaciones": comps},
                  handle, ensure_ascii=False, indent=2, default=str)
    ui.detail("detalle por predicción: %s" % (out_dir / "predicciones.csv"))
    ui.detail("resumen: %s" % (out_dir / "resumen.json"))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())