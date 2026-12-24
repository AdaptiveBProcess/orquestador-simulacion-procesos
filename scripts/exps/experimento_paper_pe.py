#!/usr/bin/env python3
"""Reproduce el experimento 1 del paper (Barón-Espitia et al., 2024) con PurchasingExample.

Ejecuta las 6 reglas declarativas de PurchasingExample (Tabla 4 del paper):
2 de mejora (enhancing) y 4 restrictivas. Sigue el esquema del paper: el modelo
generativo (Trainer) y el modelo AS-IS (Simod) se crean UNA sola vez y cada regla
reutiliza ambos para: generar log -> explicar -> Simod TO-BE -> fusionar -> Prosimos
y BIMP. Usa los servicios de demo_full_pipeline.py (mismo Docker Compose, mismo
registro de entradas y mismos artefactos).

Flujo:
    0. Validar todas las reglas (barato; si una regla o actividad está mal escrita
       se detecta antes de gastar horas entrenando).
    1. Trainer: entrenar un solo modelo desde el log.
    2. Simod: descubrir el modelo AS-IS (una vez).
    3. Por cada regla: Predictor -> Declarative (informe) -> Simod TO-BE -> Merger
       -> Prosimos -> BIMP. Si una regla falla, se sigue con la siguiente. Prosimos y
       BIMP son independientes: si uno falla, el otro se ejecuta igual.

----------------------------------------------------------------------------------
MODIFICACIONES POR NO TENER GPU (perfil "cpu", el valor por defecto)
----------------------------------------------------------------------------------
Solo se reduce el costo del entrenamiento y de la predicción. No se cambia nada del
pipeline, de las reglas ni de la configuración de Simod.

    Parámetro            Perfil cpu (este script)   Perfil original
                                                    (= defaults de demo_full_pipeline.py)
    -------------------  -------------------------  --------------------------------
    --max-eval           1                          10
    --epochs             20                         200
    --l-size             50                         50 100
    --procesos           1                          2
    --casos              20                         20  (sin cambio)
    --timeout-*          iguales                    iguales

Qué significa cada uno:
    --max-eval   evaluaciones de la búsqueda de hiperparámetros del Trainer.
    --epochs     épocas de entrenamiento por evaluación.
    --l-size     tamaños candidatos de las capas LSTM. El paper describe 2 capas LSTM de
                 100 neuronas: para esa arquitectura exacta usa --l-size 100.
    --procesos   procesos de predicción en paralelo (1 reduce el uso de memoria en CPU).

Cómo ejecutar "tal cual el original":
    python scripts/experimento_paper_pe.py --perfil original
    # arquitectura exacta del paper (100 neuronas):
    python scripts/experimento_paper_pe.py --perfil original --l-size 100
    # o, sin perfil, cualquier valor se puede fijar a mano:
    python scripts/experimento_paper_pe.py --max-eval 10 --epochs 200 --l-size 50 100 --procesos 2

Notas:
    * El paper no publica las épocas de entrenamiento; "original" es lo que el
      repositorio usa por defecto, no un dato del paper.
    * Los parámetros de Simod de la Tabla 2 del paper (repetitions=10, epsilon=0.5,
      eta=0.7, etc.) viven en el YAML de configuración (--config). Este script no los
      modifica. Si Simod tarda demasiado en CPU, copia el YAML, reduce allí sus
      evaluaciones/repeticiones y pásalo con --config.
    * Este script no toca Docker. Si infra/local/docker-compose.yml reserva GPU para
      trainer o predictor, quita esa reserva para correr en CPU.
    * Sintaxis de reglas del paper: "A >> B" (sigue directamente), "A >> * >> B"
      (eventualmente sigue), "A" (requerida), "^A" (no permitida). Si Declarative usa
      otra sintaxis, ajusta PE_RULES.
    * El paper escribe "Ammend Request for Quotation"; la actividad del log de
      Fluxicon es "Amend Request for Quotation". El script avisa si una actividad de
      una regla no aparece en el log.

Uso desde la raíz (con los servicios levantados, igual que demo_full_pipeline.py):

    docker compose -f infra/local/docker-compose.yml up --build -d declarative trainer predictor simod merger prosimos bimp
    python scripts/exps/experimento_paper_pe.py                 # 6 reglas, perfil cpu
    python scripts/exps/experimento_paper_pe.py --reglas 3 6    # solo las reglas 3 y 6
    python scripts/exps/experimento_paper_pe.py --solo-validar  # solo valida las reglas

Salida: demo_resultados/paper_pe/<run_id>/ con resumen.json, una carpeta "compartido"
(modelo, embeddings, AS-IS) y una carpeta regla_NN por regla. Con --no-copiar los
artefactos quedan solo en el almacén Docker.
"""
import argparse
import gzip
import json
import os
import shutil
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import demo_full_pipeline as demo  # noqa: E402
from shared.data_access.ids import new_id  # noqa: E402

# Tabla 4 del paper, bloque PE (Purchasing Example): (tipo de cambio, regla).
PE_RULES = [
    ("mejora", "Choose best option >> Settle Conditions With Supplier"),
    ("mejora", "Settle Conditions With Supplier >> * >> Create Purchase Order"),
    ("restrictiva", "^Amend Request for Quotation"),
    ("restrictiva", "Create Request for Quotation >> * >> Create Purchase Requisition"),
    ("restrictiva", "Send Request for Quotation to Supplier >> Analyze Request for Quotation"),
    ("restrictiva", "Settle Dispute With Supplier"),
]

_TIMEOUTS = {
    "timeout_entrenamiento": 21600,
    "timeout_prediccion": 7200,
    "timeout_simod": 3600,
    "timeout_simulacion": 1800,
}
PERFILES = {
    "cpu": dict({"max_eval": 1, "epochs": 20, "l_size": [50], "procesos": 1, "casos": 20}, **_TIMEOUTS),
    "original": dict({"max_eval": 10, "epochs": 200, "l_size": [50, 100], "procesos": 2, "casos": 20}, **_TIMEOUTS),
}

VALIDATE_TASK = "declarative.validar_regla"
SETUP_TASKS = ("trainer.entrenar", "simod.descubrir_asis")
RULE_TASKS = (
    "predictor.generar_log",
    "declarative.explicar_resultado",
    "simod.descubrir_tobe",
    "merger.fusionar",
    "prosimos.simular",
    "bimp.simular",
)
# Sin estas tareas no se puede simular; las demás no bloquean la regla.
BLOCKING_TASKS = ("predictor.generar_log", "simod.descubrir_tobe", "merger.fusionar")
COLUMNS = (
    ("predictor.generar_log", "Pred"),
    ("simod.descubrir_tobe", "TO-BE"),
    ("merger.fusionar", "Merge"),
    ("prosimos.simular", "Prosimos"),
    ("bimp.simular", "BIMP"),
)


def rule_activities(rule):
    """Nombres de actividad que menciona una regla (sin operadores)."""
    parts = [part.strip() for part in rule.strip().lstrip("^").split(">>")]
    return [part for part in parts if part and part != "*"]


def read_log_text(path):
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def check_rules_in_log(ui, log_file, rules):
    """Avisa si alguna actividad de las reglas no aparece en el log (p. ej. 'Ammend')."""
    try:
        text = read_log_text(log_file)
    except OSError:
        return
    for rule in rules:
        for activity in rule_activities(rule):
            if activity not in text:
                ui.warning("la actividad '%s' no aparece en el log (regla: %s)" % (activity, rule))


def parse_args():
    parser = argparse.ArgumentParser(
        description="Experimento 1 del paper con PurchasingExample (todas las reglas), pensado para CPU."
    )
    parser.add_argument("--perfil", choices=tuple(PERFILES), default="cpu",
                        help="cpu (por defecto) reduce el entrenamiento; original usa los defaults de demo_full_pipeline.py")
    parser.add_argument("--log", default=str(demo.BASELINE_LOG), help="log de PurchasingExample (.csv o .csv.gz)")
    parser.add_argument("--config", default=str(demo.SIMOD_CONFIG), help="configuración de Simod")
    parser.add_argument("--log-name", help="nombre del log; por defecto el del archivo")
    parser.add_argument("--reglas", type=int, nargs="+", help="números de regla a ejecutar (1-%d); por defecto todas" % len(PE_RULES))
    parser.add_argument("--solo-validar", action="store_true", help="valida las reglas y termina")
    parser.add_argument("--variacion", default="=1", help="meta de cumplimiento de Declarative, por ejemplo =1")
    parser.add_argument("--model-family", default="lstm", choices=("lstm", "gru", "lstm_cx", "gru_cx"))
    parser.add_argument("--rp-sim", type=float, default=0.85, help="umbral de similitud de recursos")
    parser.add_argument("--variante", default="Rules Based Random Choice",
                        choices=("Random Choice", "Arg Max", "Rules Based Random Choice", "Rules Based Arg Max"))
    # Parámetros que fija el perfil; si se pasan explícitamente, mandan sobre el perfil.
    parser.add_argument("--max-eval", type=int)
    parser.add_argument("--epochs", type=int)
    parser.add_argument("--l-size", type=int, nargs="+")
    parser.add_argument("--procesos", type=int)
    parser.add_argument("--casos", type=int)
    parser.add_argument("--timeout-entrenamiento", type=int)
    parser.add_argument("--timeout-prediccion", type=int)
    parser.add_argument("--timeout-simod", type=int)
    parser.add_argument("--timeout-simulacion", type=int)
    parser.add_argument("--pausa", action="store_true", help="esperar Enter antes de cada tarea")
    parser.add_argument("--sin-color", action="store_true")
    parser.add_argument("--salida", default="demo_resultados/paper_pe", help="carpeta local de resultados")
    parser.add_argument("--no-copiar", action="store_true", help="dejar los artefactos solo en el almacén Docker")
    args = parser.parse_args()
    for key, value in PERFILES[args.perfil].items():
        if getattr(args, key) is None:
            setattr(args, key, list(value) if isinstance(value, list) else value)
    args.regla = ""  # se fija por regla antes de construir los pasos
    return args


def steps_by_task(args, log_name):
    return {step["task"]: step for step in demo.build_steps(args, log_name)}


def print_summary(resumen):
    print("\n  %-3s %-12s %-6s %-6s %-6s %-9s %-6s %s" % ("R", "Tipo", "Pred", "TO-BE", "Merge", "Prosimos", "BIMP", "Regla"))
    for item in resumen:
        marks = []
        for task, _ in COLUMNS:
            state = item["pasos"].get(task)
            marks.append("-" if state is None else ("ok" if state == "ok" else "x"))
        print("  %-3d %-12s %-6s %-6s %-6s %-9s %-6s %s" % tuple(
            [item["indice"], item["tipo"]] + marks + [item["regla"]]))
        if item["estado"] == "regla_invalida":
            print("      regla no válida: %s" % item.get("error", ""))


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
    indices = args.reglas or list(range(1, len(PE_RULES) + 1))
    if any(i < 1 or i > len(PE_RULES) for i in indices):
        ui.error("--reglas debe estar entre 1 y %d" % len(PE_RULES))
        return 2
    selected = [(i, PE_RULES[i - 1][0], PE_RULES[i - 1][1]) for i in indices]
    if (args.max_eval < 1 or args.epochs < 1 or not args.l_size or any(s < 1 for s in args.l_size)
            or args.procesos < 1 or args.casos < 1 or not 0 <= args.rp_sim <= 1):
        ui.error("los parámetros de entrenamiento, --procesos y --casos deben ser válidos (> 0).")
        return 2
    if any(getattr(args, key) < 1 for key in _TIMEOUTS):
        ui.error("los timeouts deben ser mayores que cero.")
        return 2
    if shutil.which("docker") is None:
        ui.error("no encuentro el comando docker; levanta Docker Desktop y vuelve a intentar.")
        return 2

    log_name = args.log_name or demo._log_name(log_file)
    run_id = new_id("run")
    out_root = (demo.ROOT / args.salida / run_id)
    refs = {}
    resumen = []

    ui.title("Experimento del paper con PurchasingExample - perfil %s" % args.perfil)
    for key, original in PERFILES["original"].items():
        value = getattr(args, key)
        if value != original:
            ui.detail("%s = %s (original: %s)" % (key, value, original))
    check_rules_in_log(ui, log_file, [rule for _, _, rule in selected])

    total = len(selected) + len(SETUP_TASKS) + len(selected) * len(RULE_TASKS)
    counter = {"i": 0}

    def execute(step, local_refs, prefix):
        counter["i"] += 1
        shown = dict(step, name=prefix + step["name"])
        return demo.run_task(ui, counter["i"], total, shown, run_id, local_refs, args.pausa)

    shared = {}
    try:
        demo.check_services(ui)
        log_name, refs = demo.register_inputs(run_id, log_file, config_file, log_name, ui)
        ui.ok("log de entrada: %s (corrida %s)" % (log_name, run_id))

        # Fase 0: validar todas las reglas antes de entrenar.
        valid = []
        for index, tipo, regla in selected:
            args.regla = regla
            local = dict(refs)
            item = {"indice": index, "tipo": tipo, "regla": regla, "estado": "pendiente", "pasos": {}}
            resumen.append(item)
            try:
                execute(steps_by_task(args, log_name)[VALIDATE_TASK], local, "[R%d] " % index)
                valid.append((item, local["regla"]))
            except demo.FlowError as exc:
                item["estado"] = "regla_invalida"
                item["error"] = str(exc)
                ui.error(str(exc))
        if not valid:
            raise demo.FlowError("ninguna regla pasó la validación.")
        if args.solo_validar:
            ui.title("Validación terminada")
            ui.ok("%d de %d reglas válidas" % (len(valid), len(selected)))
            print_summary(resumen)
            return 0 if len(valid) == len(selected) else 1

        # Fase 1: un solo modelo generativo y un solo AS-IS.
        for task in SETUP_TASKS:
            execute(steps_by_task(args, log_name)[task], refs, "")
        shared = dict(refs)
        if not args.no_copiar:
            demo.copy_outputs(ui, run_id, shared, os.path.join(args.salida, "compartido"))

        # Fase 2: cada regla reutiliza modelo y AS-IS.
        for item, regla_ref in valid:
            args.regla = item["regla"]
            steps = steps_by_task(args, log_name)
            local = dict(shared)
            local["regla"] = regla_ref
            prefix = "[R%d] " % item["indice"]
            started = time.monotonic()
            for task in RULE_TASKS:
                try:
                    execute(steps[task], local, prefix)
                    item["pasos"][task] = "ok"
                except demo.FlowError as exc:
                    item["pasos"][task] = "error: %s" % exc
                    ui.error(str(exc))
                    if task in BLOCKING_TASKS:
                        break
            item["segundos"] = int(time.monotonic() - started)
            states = [item["pasos"].get(task) for task in RULE_TASKS]
            item["estado"] = "completa" if all(s == "ok" for s in states) else "parcial"
            if not args.no_copiar:
                own = {k: v for k, v in local.items() if k not in shared}
                demo.copy_outputs(ui, run_id, own, os.path.join(args.salida, "regla_%02d" % item["indice"]))
    except demo.FlowError as exc:
        ui.error(str(exc))
        ui.detail("corrida: %s; los artefactos ya registrados se conservan en el almacén." % run_id)
        if not args.no_copiar and refs:
            demo.copy_outputs(ui, run_id, refs, os.path.join(args.salida, "compartido"))
        return 1
    finally:
        if resumen:
            out_root.mkdir(parents=True, exist_ok=True)
            with open(str(out_root / "resumen.json"), "w", encoding="utf-8") as handle:
                json.dump({"run_id": run_id, "perfil": args.perfil, "log": log_name, "reglas": resumen},
                          handle, ensure_ascii=False, indent=2)

    ui.title("Resumen por regla")
    print_summary(resumen)
    ui.detail("resumen guardado en %s" % (out_root / "resumen.json"))
    return 0 if all(item["estado"] == "completa" for item in resumen) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrumpido. Las tareas ya enviadas continúan en sus servicios.")
        sys.exit(130)
