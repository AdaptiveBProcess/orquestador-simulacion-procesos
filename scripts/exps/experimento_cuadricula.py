#!/usr/bin/env python3
"""Cuadrícula de max-eval x epochs con el tamaño del modelo fijo (por defecto 100).

Ejecuta experimento_factores.py una vez por cada celda de la cuadrícula, como proceso
separado, y reúne los resultados:

  * Cada celda corre aislada: si una falla o la interrumpes, las demás no se pierden.
  * Es reanudable: las celdas "completas" se saltan al volver a lanzar el script con la
    misma --carpeta (usa --rehacer para repetirlas, o --solo-resumen para no ejecutar
    nada y solo reconstruir el resumen, también de corridas anteriores).
  * Une todo en predicciones_todas.csv y resumen_cuadricula.json.

ANÁLISIS (con el modelo como unidad)
  Las predicciones de un mismo modelo no son independientes, así que la unidad de análisis
  es el MODELO: cada modelo aporta una sola tasa (predicciones sin bucle / intentadas).
  Para cada factor (max-eval, epochs) el resumen muestra:
    * las tasas de cada modelo por nivel y su media (además del % agrupando predicciones);
    * una prueba global de permutación entre todos los niveles;
    * comparaciones por pares (todos los pares de niveles) con p ajustado por Holm.
  Las pruebas son exactas cuando hay pocas asignaciones posibles y, si no, usan 20000
  permutaciones al azar. Con pocos modelos por nivel el p más bajo posible es alto (con 3
  modelos por nivel, 0.10 en un par): no es un defecto de la prueba, es la muestra. Para
  poder detectar algo hacen falta más modelos: usa --repeticiones.
  Se informa dos veces: sobre predicciones intentadas (las que no llegan a simular cuentan
  como no exitosas) y sobre las que llegaron a simular.

TAMAÑO DEL LOG GENERADO
  experimento_factores.py guarda casos_generados y eventos_generados de cada predicción.
  El resumen muestra la mediana por celda y cómo cambian los resultados según el tamaño del
  log (tres tramos de igual número de predicciones) y por tipo de resultado. Las corridas
  anteriores a este cambio no tienen esas columnas: aparecen como "-".

POR DEFECTO
  max-eval 1 5 10  x  epochs 20 50 100  = 9 celdas, tamaño 100 (la arquitectura del paper).
  "10 intentos" = 10 predicciones por modelo (--predicciones 10), con 1 modelo entrenado
  por celda (--repeticiones 1). Variante "Rules Based Random Choice" y regla 6.
  Los argumentos que este script no conoce se pasan a experimento_factores.py
  (por ejemplo --rp-sim 0.8 o --copiar bucles).

COSTO
  Las celdas se ejecutan de la más barata a la más cara. Cada celda repite el registro del
  log y el Simod AS-IS. --timeout-entrenamiento es un TECHO (por defecto 86400 s = 24 h).
  La grilla por defecto tardó unas 9.8 h en una corrida real; el entrenamiento no creció
  linealmente con las épocas, así que --seg-por-epoca-eval da solo una estimación gruesa.

USO (desde la raíz, con los servicios levantados)
  python scripts/exps/experimento_cuadricula.py
  # repetir solo las épocas con más modelos (max-eval 1 es lo más barato de entrenar)
  python scripts/exps/experimento_cuadricula.py --max-eval 1 --epochs 20 50 100 \\
      --repeticiones 6 --predicciones 5 --carpeta demo_resultados/cuadricula_epochs
  python scripts/exps/experimento_cuadricula.py --solo-resumen

SALIDA: demo_resultados/cuadricula/ (cambiable con --carpeta)
  cfg_m<max-eval>_e<epochs>_t<tamano>/<run_id>/   una carpeta por celda, con su CSV y su resumen
  estado.json                                     estado de cada celda (para reanudar)
  predicciones_todas.csv                          todas las predicciones de todas las celdas
  resumen_cuadricula.json                         celdas, modelos, pruebas por factor y tamaño del log
"""
import argparse
import csv
import itertools
import json
import random
import statistics
import subprocess
import sys
import time
from math import factorial
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import demo_full_pipeline as demo  # noqa: E402
from experimento_factores import CSV_FIELDS, REF_VARIANTE, VARIANTES, wilson  # noqa: E402

FACTORES_SCRIPT = SCRIPTS_DIR / "experimento_factores.py"
FACTOR_NAMES = ("max_eval", "epochs")
MAX_EXACT = 20000
SAMPLES = 20000
SEED = 12345


# ----------------------------------------------------------------------------
# Utilidades de celda
# ----------------------------------------------------------------------------
def cell_key(max_eval, epochs, tamano):
    return "m%d_e%d_t%d" % (max_eval, epochs, tamano)


def cell_dir_name(key):
    return "cfg_" + key


def expected_rows(args):
    n_rules = len(args.regla) if args.regla else len(args.reglas)
    per_model = sum(args.pred_argmax if "arg max" in v.lower() else args.predicciones for v in args.variantes)
    return args.repeticiones * per_model * n_rules


def build_command(args, extra, max_eval, epochs):
    key = cell_key(max_eval, epochs, args.tamano)
    cmd = [
        sys.executable, str(FACTORES_SCRIPT),
        "--tamanos", str(args.tamano), "--epochs", str(epochs), "--max-eval", str(max_eval),
        "--repeticiones", str(args.repeticiones), "--predicciones", str(args.predicciones),
        "--pred-argmax", str(args.pred_argmax), "--variantes",
    ] + list(args.variantes) + [
        "--timeout-entrenamiento", str(args.timeout_entrenamiento),
        "--salida", "%s/%s" % (args.carpeta.rstrip("/\\"), cell_dir_name(key)),
    ]
    if args.regla:
        for rule in args.regla:
            cmd += ["--regla", rule]
    else:
        cmd += ["--reglas"] + [str(i) for i in args.reglas]
    if args.sin_color:
        cmd.append("--sin-color")
    return cmd + list(extra)


def read_rows(csv_path):
    with open(str(csv_path), newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def refresh_entry(grid_dir, key, expected, rc=None, seconds=None):
    """Lee lo que dejó la última ejecución de la celda y decide su estado."""
    cell_dir = grid_dir / cell_dir_name(key)
    csvs = sorted(cell_dir.glob("*/predicciones.csv"), key=lambda p: p.stat().st_mtime) if cell_dir.is_dir() else []
    if not csvs:
        return {"estado": "fallida", "run_dir": None, "filas": 0, "esperadas": expected, "rc": rc, "segundos": seconds,
                "entrenamiento": "sin datos"}
    run_dir = csvs[-1].parent
    rows = read_rows(csvs[-1])
    training = "sin resumen"
    summary_path = run_dir / "resumen.json"
    if summary_path.is_file():
        try:
            with open(str(summary_path), encoding="utf-8") as handle:
                trained = json.load(handle).get("entrenamiento", {})
            training = "ok" if trained and all(v == "ok" for v in trained.values()) else "fallido"
        except (OSError, ValueError):
            training = "sin resumen"
    complete = training == "ok" and len(rows) == expected
    return {"estado": "completa" if complete else "parcial", "run_dir": "%s/%s" % (cell_dir.name, run_dir.name),
            "filas": len(rows), "esperadas": expected, "rc": rc, "segundos": seconds, "entrenamiento": training}


def load_state(path):
    if path.is_file():
        try:
            with open(str(path), encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}
    return {}


def save_state(path, state):
    with open(str(path), "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)


# ----------------------------------------------------------------------------
# Estadística
# ----------------------------------------------------------------------------
def _assignments(indices, sizes):
    """Todas las formas distintas de repartir los índices en grupos de tamaños dados."""
    if len(sizes) == 1:
        yield [list(indices)]
        return
    for chosen in itertools.combinations(indices, sizes[0]):
        rest = [i for i in indices if i not in chosen]
        for tail in _assignments(rest, sizes[1:]):
            yield [list(chosen)] + tail


def stat_omnibus(groups):
    values = [v for g in groups for v in g]
    grand = sum(values) / len(values)
    return sum(len(g) * (sum(g) / len(g) - grand) ** 2 for g in groups)


def stat_pair(groups):
    return abs(sum(groups[0]) / len(groups[0]) - sum(groups[1]) / len(groups[1]))


def perm_test(groups, stat):
    """Prueba de permutación. Devuelve (p, asignaciones posibles, ¿exacta?)."""
    sizes = [len(g) for g in groups]
    values = [v for g in groups for v in g]
    n = len(values)
    observed = stat(groups)
    total = factorial(n)
    for size in sizes:
        total //= factorial(size)

    def stat_of(assign):
        return stat([[values[i] for i in idx] for idx in assign])

    if total <= MAX_EXACT:
        count = sum(1 for a in _assignments(list(range(n)), sizes) if stat_of(a) >= observed - 1e-12)
        return count / total, total, True
    rng = random.Random(SEED)
    idx = list(range(n))
    count = 0
    for _ in range(SAMPLES):
        rng.shuffle(idx)
        pos, assign = 0, []
        for size in sizes:
            assign.append(idx[pos:pos + size])
            pos += size
        if stat_of(assign) >= observed - 1e-12:
            count += 1
    return (count + 1) / (SAMPLES + 1), total, False


def holm(pvalues):
    order = sorted(range(len(pvalues)), key=lambda i: pvalues[i])
    adjusted = [0.0] * len(pvalues)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(pvalues) - rank) * pvalues[i]))
        adjusted[i] = running
    return adjusted


def factor_tests(models, factor, rate_key):
    """Tasas por modelo para cada nivel del factor, prueba global y comparaciones por pares."""
    name = FACTOR_NAMES[factor]
    usable = [m for m in models if m.get(rate_key) is not None]
    levels = sorted({m[name] for m in usable})
    groups = {lv: [m[rate_key] for m in usable if m[name] == lv] for lv in levels}
    result = {"niveles": [{"nivel": lv, "modelos": [round(r, 3) for r in groups[lv]],
                           "media": round(sum(groups[lv]) / len(groups[lv]), 3)} for lv in levels],
              "global": None, "pares": []}
    if len(levels) < 2:
        return result
    p, total, exact = perm_test([groups[lv] for lv in levels], stat_omnibus)
    result["global"] = {"p": round(p, 3), "asignaciones": total, "exacta": exact}
    pairs = list(itertools.combinations(levels, 2))
    raw = []
    for a, b in pairs:
        p_pair, total_pair, exact_pair = perm_test([groups[a], groups[b]], stat_pair)
        raw.append((a, b, p_pair, total_pair, exact_pair))
    adjusted = holm([r[2] for r in raw])
    for (a, b, p_pair, total_pair, exact_pair), p_holm in zip(raw, adjusted):
        diff = 100.0 * (sum(groups[b]) / len(groups[b]) - sum(groups[a]) / len(groups[a]))
        result["pares"].append({"a": a, "b": b, "dif_pp": round(diff, 1), "p": round(p_pair, 3),
                                "p_holm": round(p_holm, 3), "asignaciones": total_pair, "exacta": exact_pair})
    return result


# ----------------------------------------------------------------------------
# Resumen
# ----------------------------------------------------------------------------
def is_ok(row):
    return row["prosimos"] == "exitosa" and row["bimp"] == "exitosa"


def to_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def model_records(rows, max_eval, epochs):
    by_model = {}
    for row in rows:
        by_model.setdefault(row.get("repeticion", "1"), []).append(row)
    records = []
    for rep, rs in sorted(by_model.items()):
        n = len(rs)
        ok = sum(1 for r in rs if is_ok(r))
        sim = sum(1 for r in rs if r["prosimos"] != "omitida")
        records.append({"max_eval": max_eval, "epochs": epochs, "repeticion": rep, "n": n, "ok": ok, "sim": sim,
                        "rate": ok / n if n else None, "rate_sim": ok / sim if sim else None})
    return records


def cell_stats(rows):
    sizes = [c for c in (to_int(r.get("casos_generados")) for r in rows) if c is not None]
    return {
        "n": len(rows),
        "sim": sum(1 for r in rows if r["prosimos"] != "omitida"),
        "ok": sum(1 for r in rows if is_ok(r)),
        "bucles_prosimos": sum(1 for r in rows if r["prosimos"] == "bucle"),
        "casos_mediana": statistics.median(sizes) if sizes else None,
    }


def level_pooled(cells, index):
    """% sin bucle de cada nivel agrupando las predicciones (descriptivo, no es una prueba)."""
    out = {}
    for level in sorted({key[index] for key in cells}):
        n = sum(c["n"] for key, c in cells.items() if key[index] == level)
        ok = sum(c["ok"] for key, c in cells.items() if key[index] == level)
        low, high = wilson(ok, n)
        out[level] = {"n": n, "ok": ok, "pct": round(100.0 * ok / n, 1) if n else 0.0,
                      "ic95": [round(low, 1), round(high, 1)]}
    return out


def size_report(rows):
    """Cómo cambian los resultados según el tamaño del log generado."""
    data = []
    for r in rows:
        cases = to_int(r.get("casos_generados"))
        if cases is None:
            continue
        outcome = "ok" if is_ok(r) else ("bucle" if "bucle" in (r["prosimos"], r["bimp"]) else "otro")
        data.append((cases, outcome))
    if len(data) < 9:
        return None
    by_outcome = {}
    for cases, outcome in data:
        by_outcome.setdefault(outcome, []).append(cases)
    outcomes = {k: {"n": len(v), "mediana": statistics.median(v), "min": min(v), "max": max(v)}
                for k, v in sorted(by_outcome.items())}
    data.sort(key=lambda x: x[0])
    third = len(data) // 3
    bounds = [(0, third), (third, 2 * third), (2 * third, len(data))]
    tramos = []
    for start, end in bounds:
        part = data[start:end]
        n = len(part)
        tramos.append({"casos_min": part[0][0], "casos_max": part[-1][0], "n": n,
                       "pct_ok": round(100.0 * sum(1 for _, o in part if o == "ok") / n, 1),
                       "pct_bucle": round(100.0 * sum(1 for _, o in part if o == "bucle") / n, 1),
                       "pct_otro": round(100.0 * sum(1 for _, o in part if o == "otro") / n, 1)})
    return {"n": len(data), "por_resultado": outcomes, "tramos": tramos}


def build_summary(grid_dir, configs, tamano, state):
    cells, models, merged = {}, [], []
    for max_eval, epochs in configs:
        key = cell_key(max_eval, epochs, tamano)
        entry = state.get(key)
        if not entry or not entry.get("run_dir"):
            continue
        csv_path = grid_dir / entry["run_dir"] / "predicciones.csv"
        if not csv_path.is_file():
            continue
        rows = read_rows(csv_path)
        merged.extend(rows)
        stats = cell_stats(rows)
        recs = model_records(rows, max_eval, epochs)
        stats["estado"] = entry["estado"]
        stats["segundos"] = entry.get("segundos")
        stats["por_modelo"] = ["%d/%d" % (m["ok"], m["n"]) for m in recs]
        cells[(max_eval, epochs)] = stats
        models.extend(recs)
    return cells, models, merged


def _pct_list(values):
    return " ".join("%.0f%%" % (100.0 * v) for v in values) if values else "-"


def print_factor(name, pooled, tests, tests_sim):
    print("\n  Efecto de %s (unidad = modelo)" % name)
    by_level = {lv["nivel"]: lv for lv in tests["niveles"]}
    for level in sorted(pooled):
        p = pooled[level]
        lv = by_level.get(level)
        print("    %-4s modelos: %-22s media %-5s  | predicciones %d/%d = %.1f%% (IC95 %d-%d%%)" % (
            level, _pct_list(lv["modelos"]) if lv else "-",
            "%.0f%%" % (100 * lv["media"]) if lv else "-", p["ok"], p["n"], p["pct"], p["ic95"][0], p["ic95"][1]))
    if tests["global"]:
        g = tests["global"]
        line = "    prueba global: p=%.3f (%d asignaciones, %s)" % (g["p"], g["asignaciones"],
                                                                  "exacta" if g["exacta"] else "muestreo")
        if tests_sim["global"]:
            line += " | solo simuladas: p=%.3f" % tests_sim["global"]["p"]
        print(line)
    small = False
    for pair in tests["pares"]:
        print("    %s vs %s: dif %+.0f pp  p=%.3f  p Holm=%.3f" % (
            pair["a"], pair["b"], pair["dif_pp"], pair["p"], pair["p_holm"]))
        small = small or (pair["exacta"] and pair["asignaciones"] < 100)
    if small:
        print("    (pocos modelos por nivel: en un par, el p más bajo posible es 2/asignaciones)")


def print_size_report(report):
    if not report:
        print("\n  Tamaño del log generado: sin datos suficientes (las corridas anteriores no guardaban casos_generados).")
        return
    print("\n  Tamaño del log generado (casos) y resultado, %d predicciones con dato" % report["n"])
    for outcome, s in report["por_resultado"].items():
        print("    %-6s n=%-3d mediana %.0f casos (rango %d-%d)" % (outcome, s["n"], s["mediana"], s["min"], s["max"]))
    print("    por tramos de tamaño:")
    for t in report["tramos"]:
        print("      %d-%d casos  n=%-3d  ok %.0f%%  bucle %.0f%%  otro %.0f%%" % (
            t["casos_min"], t["casos_max"], t["n"], t["pct_ok"], t["pct_bucle"], t["pct_otro"]))
    print("    (otro = no llegó a simular o falló por otra causa)")


def analyze(cells, models, merged):
    pooled = {name: level_pooled(cells, i) for i, name in enumerate(FACTOR_NAMES)}
    tests = {name: factor_tests(models, i, "rate") for i, name in enumerate(FACTOR_NAMES)}
    tests_sim = {name: factor_tests(models, i, "rate_sim") for i, name in enumerate(FACTOR_NAMES)}
    return pooled, tests, tests_sim, size_report(merged)


def print_report(cells, tamano, analysis, repeticiones):
    pooled, tests, tests_sim, size = analysis
    print("\n  Celdas (tamano %d)" % tamano)
    print("  %-9s %-7s %-5s %-5s %-5s %-6s %-9s %-11s %-9s %s" % (
        "max-eval", "epochs", "Pred", "Sim.", "OK", "%", "Bucles P.", "IC95", "Casos med", "OK por modelo / estado"))
    for (max_eval, epochs) in sorted(cells):
        c = cells[(max_eval, epochs)]
        low, high = wilson(c["ok"], c["n"])
        pct = 100.0 * c["ok"] / c["n"] if c["n"] else 0.0
        median = "-" if c["casos_mediana"] is None else "%.0f" % c["casos_mediana"]
        print("  %-9d %-7d %-5d %-5d %-5d %-6.1f %-9d %-11s %-9s %s [%s]" % (
            max_eval, epochs, c["n"], c["sim"], c["ok"], pct, c["bucles_prosimos"], "%d-%d%%" % (low, high),
            median, " ".join(c["por_modelo"]), c["estado"]))
    if not cells:
        return
    max_evals = sorted({k[0] for k in cells})
    epochs_list = sorted({k[1] for k in cells})
    print("\n  Matriz: sin bucle / predicciones (%). Filas = max-eval, columnas = epochs")
    print("  %-9s" % "" + "".join("%-18s" % ("e=%d" % e) for e in epochs_list))
    for m in max_evals:
        line = "  %-9s" % ("m=%d" % m)
        for e in epochs_list:
            c = cells.get((m, e))
            if c is None:
                line += "%-18s" % "-"
            else:
                mark = "" if c["estado"] == "completa" else "*"
                line += "%-18s" % ("%d/%d (%.0f%%)%s" % (c["ok"], c["n"], 100.0 * c["ok"] / c["n"] if c["n"] else 0, mark))
        print(line)
    print("  (* = celda incompleta)")
    for name in FACTOR_NAMES:
        print_factor(name, pooled[name], tests[name], tests_sim[name])
    print_size_report(size)
    if repeticiones == 1:
        print("\n  Nota: con 1 modelo por celda, cada nivel se apoya en pocos modelos; usa --repeticiones para separar factor de azar.")


def write_outputs(grid_dir, cells, models, merged, analysis, tamano, state):
    pooled, tests, tests_sim, size = analysis
    with open(str(grid_dir / "predicciones_todas.csv"), "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(merged)
    payload = {
        "tamano": tamano,
        "celdas": [dict(max_eval=m, epochs=e, **cells[(m, e)]) for (m, e) in sorted(cells)],
        "modelos": models,
        "efectos": {name: {"predicciones_agrupadas": {str(k): v for k, v in pooled[name].items()},
                           "por_modelo_intentadas": tests[name], "por_modelo_simuladas": tests_sim[name]}
                    for name in FACTOR_NAMES},
        "tamano_log_generado": size,
        "estado": state,
    }
    with open(str(grid_dir / "resumen_cuadricula.json"), "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


# ----------------------------------------------------------------------------
def parse_args():
    parser = argparse.ArgumentParser(
        description="Cuadrícula max-eval x epochs (tamaño fijo) sobre experimento_factores.py. "
                    "Los argumentos desconocidos se pasan a experimento_factores.py.")
    parser.add_argument("--max-eval", type=int, nargs="+", default=[1, 5, 10])
    parser.add_argument("--epochs", type=int, nargs="+", default=[20, 50, 100])
    parser.add_argument("--tamano", type=int, default=100, help="tamaño fijo de la capa LSTM")
    parser.add_argument("--predicciones", type=int, default=10, help="predicciones por modelo (los '10 intentos')")
    parser.add_argument("--repeticiones", type=int, default=1, help="modelos entrenados por celda")
    parser.add_argument("--pred-argmax", type=int, default=1, help="predicciones por modelo en variantes Arg Max")
    parser.add_argument("--variantes", nargs="+", default=[REF_VARIANTE], choices=VARIANTES)
    parser.add_argument("--reglas", type=int, nargs="+", default=[6])
    parser.add_argument("--regla", action="append", help="regla propia (repetible); reemplaza a --reglas")
    parser.add_argument("--timeout-entrenamiento", type=int, default=86400,
                        help="techo de tiempo de entrenamiento por modelo, en segundos")
    parser.add_argument("--seg-por-epoca-eval", type=float,
                        help="segundos por época y por evaluación, solo para una estimación gruesa del entrenamiento")
    parser.add_argument("--carpeta", default="demo_resultados/cuadricula")
    parser.add_argument("--rehacer", action="store_true", help="repetir también las celdas completas")
    parser.add_argument("--solo-resumen", action="store_true", help="no ejecuta nada; reconstruye el resumen")
    parser.add_argument("--sin-color", action="store_true")
    args, extra = parser.parse_known_args()
    args.max_eval = list(dict.fromkeys(args.max_eval))
    args.epochs = list(dict.fromkeys(args.epochs))
    args.variantes = list(dict.fromkeys(args.variantes))
    return args, extra


def main():
    args, extra = parse_args()
    ui = demo.Ui(color=not args.sin_color)
    numbers = args.max_eval + args.epochs + [args.tamano, args.predicciones, args.repeticiones,
                                              args.pred_argmax, args.timeout_entrenamiento]
    if any(value < 1 for value in numbers):
        ui.error("max-eval, epochs, tamaño, repeticiones, predicciones y timeout deben ser mayores que cero.")
        return 2
    if not FACTORES_SCRIPT.is_file():
        ui.error("no encuentro %s; debe estar en la misma carpeta." % FACTORES_SCRIPT.name)
        return 2

    grid_dir = demo.ROOT / args.carpeta
    grid_dir.mkdir(parents=True, exist_ok=True)
    state_path = grid_dir / "estado.json"
    state = load_state(state_path)
    configs = sorted(((m, e) for m in args.max_eval for e in args.epochs), key=lambda c: (c[0] * c[1], c[1], c[0]))
    expected = expected_rows(args)

    ui.title("Cuadrícula max-eval x epochs (tamano %d)" % args.tamano)
    costs = [m * e for m, e in configs]
    ui.detail("%d celdas x %d predicciones = %d predicciones (~%.1f h) y %d entrenamientos"
              % (len(configs), expected, len(configs) * expected,
                 len(configs) * expected * 215 / 3600.0, len(configs) * args.repeticiones))
    if len(costs) > 1:
        ui.detail("el entrenamiento crece con epochs x max-eval (de la celda más barata a la más cara, hasta ~%.0f veces "
                  "en teoría; en la práctica creció menos)" % (max(costs) / float(min(costs))))
    if args.seg_por_epoca_eval:
        hours = sum(costs) * args.repeticiones * args.seg_por_epoca_eval / 3600.0
        ui.detail("entrenamiento estimado (cota alta): ~%.1f h con %.1f s por época y evaluación"
                  % (hours, args.seg_por_epoca_eval))
    ui.detail("carpeta: %s" % grid_dir)

    if args.solo_resumen:
        for max_eval, epochs in configs:
            key = cell_key(max_eval, epochs, args.tamano)
            if (grid_dir / cell_dir_name(key)).is_dir():
                state[key] = refresh_entry(grid_dir, key, expected, rc=(state.get(key) or {}).get("rc"),
                                           seconds=(state.get(key) or {}).get("segundos"))
    else:
        for index, (max_eval, epochs) in enumerate(configs, start=1):
            key = cell_key(max_eval, epochs, args.tamano)
            previous = state.get(key)
            if previous and previous.get("estado") == "completa" and not args.rehacer:
                ui.ok("celda %d de %d (%s) ya completa; se salta" % (index, len(configs), key))
                continue
            ui.title("Celda %d de %d: max-eval=%d epochs=%d tamano=%d" % (index, len(configs), max_eval, epochs, args.tamano))
            command = build_command(args, extra, max_eval, epochs)
            started = time.monotonic()
            interrupted = False
            process = subprocess.Popen(command, cwd=str(demo.ROOT))
            try:
                rc = process.wait()
            except KeyboardInterrupt:
                interrupted = True
                ui.warning("interrumpido; esperando a que la celda guarde su resumen (máx. 60 s)...")
                try:
                    rc = process.wait(timeout=60)
                except (subprocess.TimeoutExpired, KeyboardInterrupt):
                    process.kill()
                    rc = 130
            seconds = int(time.monotonic() - started)
            state[key] = refresh_entry(grid_dir, key, expected, rc=rc, seconds=seconds)
            save_state(state_path, state)
            entry = state[key]
            (ui.ok if entry["estado"] == "completa" else ui.warning)(
                "celda %s: %s (%d de %d predicciones, entrenamiento %s, %.1f h)"
                % (key, entry["estado"], entry["filas"], entry["esperadas"], entry["entrenamiento"], seconds / 3600.0))
            if rc == 2:
                ui.error("experimento_factores.py rechazó los argumentos; se detiene la cuadrícula.")
                break
            if interrupted or rc == 130:
                ui.warning("cuadrícula interrumpida; vuelve a lanzar el mismo comando para reanudar.")
                break
    save_state(state_path, state)

    ui.title("Resumen de la cuadrícula")
    cells, models, merged = build_summary(grid_dir, configs, args.tamano, state)
    analysis = analyze(cells, models, merged) if cells else None
    if cells:
        print_report(cells, args.tamano, analysis, args.repeticiones)
        write_outputs(grid_dir, cells, models, merged, analysis, args.tamano, state)
        ui.detail("predicciones_todas.csv y resumen_cuadricula.json en %s" % grid_dir)
    else:
        ui.warning("todavía no hay resultados que resumir.")
    incomplete = [k for k, v in state.items() if v.get("estado") != "completa"]
    if incomplete:
        ui.warning("celdas sin completar: %s" % ", ".join(sorted(incomplete)))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())