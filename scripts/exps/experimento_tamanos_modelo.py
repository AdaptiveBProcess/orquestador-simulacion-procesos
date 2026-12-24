#!/usr/bin/env python3
"""Entrena modelos de distintos tamaños y mide cuántas predicciones terminan sin bucle.

Para cada tamaño de capa LSTM (--tamanos) se entrena un modelo con PurchasingExample.
Con cada modelo y cada regla (por defecto las 6 de PurchasingExample, Tabla 4 del
paper) se hacen N predicciones (--predicciones). Cada predicción recorre:

    Predictor (log nuevo) -> Simod TO-BE -> Merger -> Prosimos y BIMP

y se clasifica, por simulador, como:

    exitosa         la tarea terminó bien y NO hubo bucle
    bucle           se detectó "Infinite loop was detected in case #N on element ...
                    Case has been terminated" (aunque la tarea figure como exitosa)
    fallida/parcial la tarea terminó mal por otra causa
    timeout_local   se agotó la espera de este script
    sin_respuesta   el servicio no respondió
    omitida         la predicción no llegó a simularse (falló Predictor, Simod o Merger)

Cómo se detecta el bucle (se busca el patrón --patron-bucle, por defecto
"Infinite loop was detected", y se toma el MAYOR conteo entre estas fuentes):
    1. El registro JSON de la tarea (error, progreso, salidas).
    2. Los logs del contenedor del simulador durante esa tarea (docker compose logs).
       Se desactiva con --sin-logs-docker.
    3. Los archivos del artefacto de resultado, con grep dentro del contenedor.
No sé en cuál de estas fuentes escribe el servicio ese mensaje: si el conteo de
bucles sale siempre 0 aunque los veas en consola, revisa dónde aparece y ajusta
--patron-bucle o dime dónde está.

Costo: cada predicción incluye un Simod TO-BE completo, que domina el tiempo (más en
CPU). Total de predicciones = tamaños x reglas x predicciones. Para una prueba corta:
    --tamanos 50 --reglas 6 --predicciones 2
Si Simod tarda demasiado, usa un YAML con menos evaluaciones (--config).

Valores por defecto para CPU (sin GPU): --max-eval 1, --epochs 20, --procesos 1.
Para el entrenamiento original: --max-eval 10 --epochs 200 --procesos 2.

Uso desde la raíz (servicios levantados como en demo_full_pipeline.py):

    python scripts/exps/experimento_tamanos_modelo.py
    python scripts/exps/experimento_tamanos_modelo.py --tamanos 25 50 100 --predicciones 5
    python scripts/exps/experimento_tamanos_modelo.py --reglas 1 2 --copiar bucles

Salida: demo_resultados/experimento_tamanos/<run_id>/
    predicciones.csv   una fila por predicción (se escribe en vivo)
    resumen.json       conteos por tamaño y por tamaño+regla
y una tabla final en consola. Con --copiar bucles|todo se copian al disco los
artefactos de las predicciones con bucle (o de todas) para inspeccionarlas.
"""
import argparse
import csv
import itertools
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import demo_full_pipeline as demo  # noqa: E402
from shared.data_access.ids import new_id  # noqa: E402
from experimento_paper_pe import PE_RULES, check_rules_in_log  # noqa: E402

PRE_TASKS = ("predictor.generar_log", "simod.descubrir_tobe", "merger.fusionar")
SIM_TASKS = (("prosimos.simular", "prosimos"), ("bimp.simular", "bimp"))
CSV_FIELDS = (
    "tamano", "regla_idx", "regla", "prediccion", "estado_generacion",
    "prosimos", "prosimos_bucles", "bimp", "bimp_bucles", "segundos", "run_id",
)
_WARNED = set()


# ----------------------------------------------------------------------------
# Ejecución de tareas (tolerante: un fallo no detiene el experimento)
# ----------------------------------------------------------------------------
def make_ns(base, **changes):
    namespace = argparse.Namespace(**vars(base))
    for key, value in changes.items():
        setattr(namespace, key, value)
    return namespace


def steps_by_task(args, log_name):
    return {step["task"]: step for step in demo.build_steps(args, log_name)}


def run_step(ui, step, run_id, refs, label):
    """Envía una tarea y espera su estado final.

    Devuelve siempre un registro con 'status'. Además de los estados del servicio
    (exitosa, parcial, fallida) puede devolver 'timeout_local' o 'sin_respuesta'.
    Si termina exitosa, copia sus salidas en refs.
    """
    body = {
        "run_id": run_id,
        "task_id": new_id("task"),
        "task": step["task"],
        "inputs": {name: refs[key] for name, key in step["inputs"].items()},
        "params": step["params"],
    }
    base = "http://127.0.0.1:%d" % demo.PORTS[step["service"]]
    try:
        status, record = demo.api.submit(base, body)
    except (OSError, ValueError) as exc:
        return {"status": "sin_respuesta", "error": {"code": "conexion", "message": str(exc)}}
    if status not in (200, 202):
        return {"status": "fallida", "error": {"code": "rechazada", "message": str(record)}}

    started = time.monotonic()
    deadline = started + step["wait_seconds"]
    spinner = itertools.cycle("|/-\\")
    while record.get("status") not in demo.FINAL_STATES:
        progress = record.get("progress") or []
        message = progress[-1].get("message") if progress else "en cola"
        ui.progress("  %s %s: %s  [%d s]" % (next(spinner), label, message, time.monotonic() - started),
                    label + message)
        if time.monotonic() >= deadline:
            ui.clear_progress()
            return {"status": "timeout_local", "task_id": record.get("task_id"),
                    "error": {"code": "timeout_local", "message": "se agotó la espera local"}}
        time.sleep(0.5)
        try:
            status, record = demo.api.request(
                "GET", "%s/tasks/%s?run_id=%s" % (base, record["task_id"], run_id))
        except (OSError, ValueError) as exc:
            ui.clear_progress()
            return {"status": "sin_respuesta", "error": {"code": "conexion", "message": str(exc)}}
        if status != 200:
            ui.clear_progress()
            return {"status": "sin_respuesta", "error": {"code": "consulta", "message": str(record)}}
    ui.clear_progress()

    if record.get("status") == "exitosa":
        outputs = record.get("outputs") or {}
        missing = [name for name in step["outputs"] if name not in outputs]
        if missing:
            return dict(record, status="fallida",
                        error={"code": "salidas", "message": "faltan salidas: " + ", ".join(missing)})
        for output_name, ref_name in step["outputs"].items():
            refs[ref_name] = outputs[output_name]
    return record


def must(record, name):
    if record.get("status") != "exitosa":
        error = record.get("error") or {}
        raise demo.FlowError("%s terminó como %s: %s" % (name, record.get("status"), error.get("message", "sin detalle")))


# ----------------------------------------------------------------------------
# Detección de bucles
# ----------------------------------------------------------------------------
def _warn_once(ui, key, message):
    if key not in _WARNED:
        _WARNED.add(key)
        ui.warning(message)


def loops_in_record(record, pattern):
    return len(re.findall(pattern, json.dumps(record, ensure_ascii=False, default=str)))


def loops_in_logs(ui, service, seconds, pattern):
    result = demo.dc("logs", "--no-color", "--since", "%ds" % seconds, service)
    if result.returncode != 0:
        _warn_once(ui, "logs", "no pude leer los logs de Docker: %s" % demo._command_error(result))
        return 0
    return len(re.findall(pattern, (result.stdout or "") + (result.stderr or "")))


def loops_in_artifact(ui, service, ref, pattern):
    path = "/data/store/%s/artifacts/%s/data" % (ref["run_id"], ref["artifact_id"])
    result = demo.dc("exec", "-T", service, "grep", "-rIcE", pattern, path)
    if result.returncode > 1:  # 1 = sin coincidencias; >1 = grep no disponible o error
        _warn_once(ui, "grep", "no pude buscar bucles en los artefactos de %s: %s"
                   % (service, demo._command_error(result)))
        return 0
    total = 0
    for line in (result.stdout or "").splitlines():
        count = line.rpartition(":")[2].strip()
        if count.isdigit():
            total += int(count)
    return total


def classify(record, loops):
    status = record.get("status")
    if loops > 0:
        return "bucle"
    return status if status in ("exitosa", "parcial", "fallida", "timeout_local", "sin_respuesta") else "fallida"


def simulate(ui, step, run_id, refs, label, args):
    started = time.monotonic()
    record = run_step(ui, step, run_id, refs, label)
    seconds = int(time.monotonic() - started) + 3
    sources = {"registro": loops_in_record(record, args.patron_bucle)}
    if not args.sin_logs_docker:
        sources["logs"] = loops_in_logs(ui, step["service"], seconds, args.patron_bucle)
    ref = (record.get("outputs") or {}).get("resultado") if record.get("status") == "exitosa" else None
    if ref:
        sources["artefacto"] = loops_in_artifact(ui, step["service"], ref, args.patron_bucle)
    loops = max(sources.values())
    return classify(record, loops), loops, record


# ----------------------------------------------------------------------------
# Una predicción completa
# ----------------------------------------------------------------------------
def run_prediction(ui, args, steps, run_id, rule_refs, label):
    local = dict(rule_refs)
    row = {"estado_generacion": "ok", "prosimos": "omitida", "prosimos_bucles": 0,
           "bimp": "omitida", "bimp_bucles": 0}
    for task in PRE_TASKS:
        record = run_step(ui, steps[task], run_id, local, "%s %s" % (label, task.split(".")[0]))
        if record.get("status") != "exitosa":
            row["estado_generacion"] = "%s:%s" % (task, record.get("status"))
            ui.error("%s: %s terminó como %s" % (label, task, record.get("status")))
            return row, local
    for task, name in SIM_TASKS:
        state, loops, _ = simulate(ui, steps[task], run_id, local, "%s %s" % (label, name), args)
        row[name] = state
        row[name + "_bucles"] = loops
        text = "%s %s: %s%s" % (label, name, state, " (%d bucles)" % loops if loops else "")
        (ui.ok if state == "exitosa" else ui.warning)(text)
    return row, local


# ----------------------------------------------------------------------------
# Agregación y reporte
# ----------------------------------------------------------------------------
def aggregate(rows):
    total = len(rows)

    def count(key, value):
        return sum(1 for r in rows if r[key] == value)

    both = sum(1 for r in rows if r["prosimos"] == "exitosa" and r["bimp"] == "exitosa")
    return {
        "predicciones": total,
        "simuladas": sum(1 for r in rows if r["prosimos"] != "omitida"),
        "prosimos_ok": count("prosimos", "exitosa"),
        "prosimos_bucle": count("prosimos", "bucle"),
        "bimp_ok": count("bimp", "exitosa"),
        "bimp_bucle": count("bimp", "bucle"),
        "ambos_ok": both,
        "pct_ambos_ok": round(100.0 * both / total, 1) if total else 0.0,
    }


def print_table(rows, sizes, training):
    print("\n  %-7s %-6s %-9s %-12s %-14s %-9s %-11s %-9s %s" % (
        "Tamano", "Pred.", "Simuladas", "Prosimos OK", "Prosimos bucle", "BIMP OK", "BIMP bucle", "Ambos OK", "% Ambos"))
    for size in sizes:
        if training.get(size, "ok") != "ok":
            print("  %-7d entrenamiento fallido: %s" % (size, training[size]))
            continue
        agg = aggregate([r for r in rows if r["tamano"] == size])
        print("  %-7d %-6d %-9d %-12d %-14d %-9d %-11d %-9d %.1f%%" % (
            size, agg["predicciones"], agg["simuladas"], agg["prosimos_ok"], agg["prosimos_bucle"],
            agg["bimp_ok"], agg["bimp_bucle"], agg["ambos_ok"], agg["pct_ambos_ok"]))
    print("  (% Ambos = predicciones donde Prosimos y BIMP terminaron sin bucle / predicciones intentadas)")


def build_summary(rows, sizes, training, args, run_id):
    by_size = {str(s): aggregate([r for r in rows if r["tamano"] == s]) for s in sizes}
    by_rule = {}
    for size in sizes:
        for idx in sorted({r["regla_idx"] for r in rows if r["tamano"] == size}):
            by_rule["%d|regla %d" % (size, idx)] = aggregate(
                [r for r in rows if r["tamano"] == size and r["regla_idx"] == idx])
    return {
        "run_id": run_id,
        "parametros": {k: v for k, v in vars(args).items() if k not in ("regla",)},
        "entrenamiento": {str(k): v for k, v in training.items()},
        "por_tamano": by_size,
        "por_tamano_regla": by_rule,
        "total": aggregate(rows),
    }


# ----------------------------------------------------------------------------
def parse_args():
    parser = argparse.ArgumentParser(
        description="Modelos de distintos tamaños: cuántas predicciones terminan sin bucle en Prosimos y BIMP.")
    parser.add_argument("--log", default=str(demo.BASELINE_LOG), help="log de PurchasingExample")
    parser.add_argument("--config", default=str(demo.SIMOD_CONFIG), help="configuración de Simod")
    parser.add_argument("--log-name")
    parser.add_argument("--tamanos", type=int, nargs="+", default=[25, 50, 100],
                        help="tamaños de capa LSTM; se entrena un modelo por cada uno")
    parser.add_argument("--predicciones", type=int, default=3, help="predicciones por tamaño y por regla")
    parser.add_argument("--reglas", type=int, nargs="+",
                        help="números de las reglas de PurchasingExample (1-%d); por defecto todas" % len(PE_RULES))
    parser.add_argument("--regla", action="append",
                        help="regla propia (repetible); si se usa, reemplaza a --reglas")
    parser.add_argument("--variacion", default="=1")
    parser.add_argument("--model-family", default="lstm", choices=("lstm", "gru", "lstm_cx", "gru_cx"))
    parser.add_argument("--max-eval", type=int, default=1, help="evaluaciones del Trainer por tamaño")
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--rp-sim", type=float, default=0.85)
    parser.add_argument("--variante", default="Rules Based Random Choice",
                        choices=("Random Choice", "Arg Max", "Rules Based Random Choice", "Rules Based Arg Max"))
    parser.add_argument("--procesos", type=int, default=1, help="procesos de predicción")
    parser.add_argument("--casos", type=int, default=20, help="casos a simular en Prosimos y BIMP")
    parser.add_argument("--timeout-entrenamiento", type=int, default=21600)
    parser.add_argument("--timeout-prediccion", type=int, default=7200)
    parser.add_argument("--timeout-simod", type=int, default=3600)
    parser.add_argument("--timeout-simulacion", type=int, default=1800)
    parser.add_argument("--patron-bucle", default="Infinite loop was detected",
                        help="expresión regular (compatible con grep -E) que identifica un bucle")
    parser.add_argument("--sin-logs-docker", action="store_true", help="no buscar bucles en docker compose logs")
    parser.add_argument("--copiar", choices=("nada", "bucles", "todo"), default="nada",
                        help="copiar al disco los artefactos de las predicciones (por defecto, ninguno)")
    parser.add_argument("--sin-color", action="store_true")
    parser.add_argument("--salida", default="demo_resultados/experimento_tamanos")
    args = parser.parse_args()
    args.l_size = [args.tamanos[0]]  # se reemplaza por tamaño en cada entrenamiento
    args.regla_actual = None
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
        indices = args.reglas or list(range(1, len(PE_RULES) + 1))
        if any(i < 1 or i > len(PE_RULES) for i in indices):
            ui.error("--reglas debe estar entre 1 y %d" % len(PE_RULES))
            return 2
        selected = [(i, PE_RULES[i - 1][0], PE_RULES[i - 1][1]) for i in indices]
    if (not args.tamanos or any(s < 1 for s in args.tamanos) or args.predicciones < 1 or args.max_eval < 1
            or args.epochs < 1 or args.procesos < 1 or args.casos < 1 or not 0 <= args.rp_sim <= 1):
        ui.error("--tamanos, --predicciones y los parámetros de entrenamiento deben ser válidos (> 0).")
        return 2
    if min(args.timeout_entrenamiento, args.timeout_prediccion, args.timeout_simod, args.timeout_simulacion) < 1:
        ui.error("los timeouts deben ser mayores que cero.")
        return 2
    try:
        re.compile(args.patron_bucle)
    except re.error as exc:
        ui.error("--patron-bucle no es una expresión regular válida: %s" % exc)
        return 2
    if shutil.which("docker") is None:
        ui.error("no encuentro el comando docker; levanta Docker Desktop y vuelve a intentar.")
        return 2

    log_name = args.log_name or demo._log_name(log_file)
    run_id = new_id("run")
    out_dir = demo.ROOT / args.salida / run_id
    sizes = list(dict.fromkeys(args.tamanos))
    rows = []
    training = {}
    exit_code = 0
    total = len(sizes) * len(selected) * args.predicciones

    ui.title("Experimento de tamaños de modelo (corrida %s)" % run_id)
    ui.detail("tamaños %s x %d reglas x %d predicciones = %d predicciones"
              % (sizes, len(selected), args.predicciones, total))
    check_rules_in_log(ui, log_file, [rule for _, _, rule in selected])
    out_dir.mkdir(parents=True, exist_ok=True)

    csv_handle = open(str(out_dir / "predicciones.csv"), "w", newline="", encoding="utf-8")
    writer = csv.DictWriter(csv_handle, fieldnames=CSV_FIELDS)
    writer.writeheader()
    csv_handle.flush()

    try:
        demo.check_services(ui)
        log_name, base = demo.register_inputs(run_id, log_file, config_file, log_name, ui)
        ui.ok("log de entrada: %s" % log_name)

        # Fase 0: validar reglas una sola vez.
        ui.title("Validar reglas")
        rule_refs = {}
        for index, _, regla in selected:
            ns = make_ns(args, regla=regla)
            local = dict(base)
            record = run_step(ui, steps_by_task(ns, log_name)["declarative.validar_regla"], run_id, local,
                              "regla %d" % index)
            if record.get("status") == "exitosa":
                rule_refs[index] = local["regla"]
                ui.ok("regla %d válida: %s" % (index, regla))
            else:
                ui.error("regla %d inválida (%s): %s" % (index, record.get("status"), regla))
        if not rule_refs:
            raise demo.FlowError("ninguna regla pasó la validación.")

        # Fase 1: un solo AS-IS para todo el experimento.
        ui.title("Simod: descubrir modelo AS-IS")
        ns = make_ns(args, regla=selected[0][2])
        must(run_step(ui, steps_by_task(ns, log_name)["simod.descubrir_asis"], run_id, base, "AS-IS"),
             "simod.descubrir_asis")

        # Fase 2: por tamaño de modelo.
        done = 0
        consecutive_down = 0
        for size in sizes:
            ui.title("Entrenar modelo de tamaño %d" % size)
            model_refs = dict(base)
            ns = make_ns(args, l_size=[size], regla=selected[0][2])
            record = run_step(ui, steps_by_task(ns, log_name)["trainer.entrenar"], run_id, model_refs,
                              "entrenar t=%d" % size)
            if record.get("status") != "exitosa":
                error = record.get("error") or {}
                training[size] = "%s: %s" % (record.get("status"), error.get("message", "sin detalle"))
                ui.error("entrenamiento de tamaño %d: %s" % (size, training[size]))
                continue
            training[size] = "ok"
            ui.ok("modelo de tamaño %d entrenado" % size)

            for index, _, regla in selected:
                if index not in rule_refs:
                    continue
                rule_local = dict(model_refs)
                rule_local["regla"] = rule_refs[index]
                steps = steps_by_task(make_ns(args, l_size=[size], regla=regla), log_name)
                for k in range(1, args.predicciones + 1):
                    done += 1
                    label = "[t=%d r=%d p=%d]" % (size, index, k)
                    ui.title("Predicción %d de %d %s" % (done, total, label))
                    started = time.monotonic()
                    row, local = run_prediction(ui, args, steps, run_id, rule_local, label)
                    row.update({"tamano": size, "regla_idx": index, "regla": regla, "prediccion": k,
                                "segundos": int(time.monotonic() - started), "run_id": run_id})
                    rows.append(row)
                    writer.writerow(row)
                    csv_handle.flush()

                    has_loop = row["prosimos"] == "bucle" or row["bimp"] == "bucle"
                    if args.copiar == "todo" or (args.copiar == "bucles" and has_loop):
                        keep = {key: local[key] for key in
                                ("generado", "modelo_tobe", "fusionado", "resultado_prosimos", "resultado_bimp")
                                if key in local}
                        demo.copy_outputs(ui, run_id, keep,
                                          os.path.join(args.salida, "artefactos", "t%d_r%d_p%d" % (size, index, k)))

                    down = "sin_respuesta" in row["estado_generacion"] or row["prosimos"] == "sin_respuesta" \
                        or row["bimp"] == "sin_respuesta"
                    consecutive_down = consecutive_down + 1 if down else 0
                    if consecutive_down >= 3:
                        raise demo.FlowError("3 predicciones seguidas sin respuesta de los servicios; se aborta.")
    except demo.FlowError as exc:
        ui.error(str(exc))
        exit_code = 1
    except KeyboardInterrupt:
        ui.warning("interrumpido; se resume lo ejecutado hasta ahora.")
        exit_code = 130
    finally:
        csv_handle.close()

    ui.title("Resumen")
    print_table(rows, sizes, training)
    summary = build_summary(rows, sizes, training, args, run_id)
    with open(str(out_dir / "resumen.json"), "w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2, default=str)
    ui.detail("detalle por predicción: %s" % (out_dir / "predicciones.csv"))
    ui.detail("resumen: %s" % (out_dir / "resumen.json"))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
