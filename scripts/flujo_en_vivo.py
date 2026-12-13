#!/usr/bin/env python3
"""Ejecuta el flujo orquestado con avances y cronómetros en vivo.

Desde la raíz del proyecto:
    python scripts/flujo_en_vivo.py

Usa por defecto los archivos de baseline, pregunta si ejecutar Prosimos o BIMP
y copia los artefactos generados a demo_resultados/flujo_orq_trainer/<run_id>.
Consulta --help para cambiar las entradas, la decisión o la carpeta de salida.
"""
import argparse
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SCRIPTS))

import flujo

FINAL = ("exitosa", "parcial", "fallida")
ACTIVE = ("en_cola", "en_ejecucion")


def tiempo(segundos):
    segundos = max(0, int(round(segundos)))
    horas, resto = divmod(segundos, 3600)
    minutos, segundos = divmod(resto, 60)
    if horas:
        return "%d h %02d min %02d s" % (horas, minutos, segundos)
    if minutos:
        return "%d min %02d s" % (minutos, segundos)
    return "%d s" % segundos


class Ui(object):
    def __init__(self, color=True):
        self.color = color
        self.tty = sys.stdout.isatty()
        self.width = max(1, shutil.get_terminal_size((100, 20)).columns - 1)
        self.started = time.monotonic()
        self.task_started = {}
        self.task_states = {}
        self.task_messages = {}
        self.last_live = None
        self.spinner = itertools.cycle("|/-\\")

    def c(self, code, text):
        return "\033[%sm%s\033[0m" % (code, text) if self.color else text

    def title(self, text):
        print("\n" + self.c("1;36", text), flush=True)

    def ok(self, text):
        print("  " + self.c("32", "[ok]") + " " + text, flush=True)

    def error(self, text):
        print("  " + self.c("31", "[x]") + " " + text, flush=True)

    def _clear_live(self):
        if self.tty and self.last_live is not None:
            sys.stdout.write("\r" + " " * self.width + "\r")
            sys.stdout.flush()
        self.last_live = None

    def event(self, text):
        self._clear_live()
        print("  " + text, flush=True)

    def detail(self, text):
        print("       " + self.c("2", text), flush=True)

    def live(self, text, key):
        if self.tty:
            line = text[:self.width].ljust(self.width)
            sys.stdout.write("\r" + self.c("36", line))
            sys.stdout.flush()
        elif key != self.last_live:
            print("  . " + text, flush=True)
        self.last_live = key

    def update(self, records):
        now = time.monotonic()
        for record in records:
            task_id = record.get("task_id")
            if not task_id:
                continue
            component = record.get("component", "?")
            task = record.get("task") or "?"
            status = record.get("status", "?")
            label = task if "." in task else "%s.%s" % (component, task)

            if task_id not in self.task_started:
                self.task_started[task_id] = now
                self.event("%s: %s (%s)" % (label, status, task_id))
            previous_status = self.task_states.get(task_id)
            if previous_status != status:
                if previous_status is not None:
                    self.event("%s: %s -> %s" % (label, previous_status, status))
                self.task_states[task_id] = status

            progress = record.get("progress") or []
            if progress:
                last = progress[-1]
                message = last.get("message", "") if isinstance(last, dict) else str(last)
                if message and self.task_messages.get(task_id) != message:
                    self.event("%s: %s" % (label, message))
                    self.task_messages[task_id] = message

            if status in FINAL and previous_status not in FINAL:
                duration = record.get("duration_seconds")
                if duration is None:
                    duration = now - self.task_started[task_id]
                self.event("%s: terminó %s en %s" % (label, status, tiempo(duration)))
                error = record.get("error") or {}
                if error:
                    message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
                    self.event("%s: %s" % (label, message))

        active = [record for record in records if record.get("status") in ACTIVE]
        if active:
            record = active[-1]
            task_id = record["task_id"]
            duration = now - self.task_started.get(task_id, now)
            progress = record.get("progress") or []
            last = progress[-1] if progress else {}
            message = last.get("message", "esperando turno") if isinstance(last, dict) else str(last)
            key = "%s:%s:%s:%s" % (
                task_id, record.get("status"), len(progress), message,
            )
            text = "%s Total %s | %s %s [%s] | %s" % (
                next(self.spinner),
                tiempo(now - self.started),
                record.get("component", "?"),
                record.get("task", "?"),
                tiempo(duration),
                message,
            )
        else:
            key = "waiting"
            text = "%s Total %s | esperando la siguiente tarea o respuesta del API" % (
                next(self.spinner), tiempo(now - self.started),
            )
        self.live(text, "live" if self.tty else key)

    def finish(self):
        self._clear_live()

    def warning(self, text):
        self._clear_live()
        print("  " + self.c("33", "[!]") + " " + text, flush=True)


def _read_tasks(compose_file, run_id):
    code = (
        "import json,sys; from shared.data_access import create_store; "
        "print(json.dumps(create_store().listar_tareas(sys.argv[1]), ensure_ascii=False))"
    )
    command = [
        "docker", "compose", "-f", str(compose_file),
        "exec", "-T", "declarative", "python", "-c", code, run_id,
    ]
    try:
        result = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except FileNotFoundError as exc:
        raise flujo.FlowError("no se pudo ejecutar Docker Compose: %s" % exc) from exc
    except subprocess.TimeoutExpired as exc:
        raise flujo.FlowError("se agotó el tiempo consultando el estado de las tareas") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()
        raise flujo.FlowError("no se pudo leer el estado de las tareas: %s" % detail)
    try:
        records = json.loads(result.stdout)
    except ValueError as exc:
        raise flujo.FlowError("el almacén devolvió una respuesta de tareas inválida") from exc
    if not isinstance(records, list):
        raise flujo.FlowError("el almacén no devolvió una lista de tareas")
    return records


def _call_with_progress(label, action, compose_file, run_id, ui, interval):
    results = queue.Queue()
    finished = threading.Event()

    def invoke():
        try:
            results.put((True, action()))
        except Exception as exc:
            results.put((False, exc))
        finally:
            finished.set()

    ui.title(label)
    threading.Thread(target=invoke, daemon=True).start()
    monitor = True
    while not finished.wait(interval):
        if monitor:
            try:
                ui.update(_read_tasks(compose_file, run_id))
            except flujo.FlowError as exc:
                ui.warning("%s; continúo esperando la respuesta del API" % exc)
                monitor = False
        else:
            ui.live(
                "Total %s | esperando la respuesta del API" % tiempo(time.monotonic() - ui.started),
                "api-wait",
            )
    ui.finish()
    if monitor:
        try:
            ui.update(_read_tasks(compose_file, run_id))
        except flujo.FlowError as exc:
            ui.warning("%s" % exc)
    succeeded, value = results.get()
    if not succeeded:
        raise value
    return value


def _artifact_outputs(result):
    """Devuelve las referencias de artefactos incluidas en la respuesta del flujo."""
    outputs = []
    resultados = result.get("resultados") or {}
    if not isinstance(resultados, dict):
        raise flujo.FlowError("la respuesta del flujo no contiene resultados válidos")
    for node, node_result in resultados.items():
        if not isinstance(node_result, dict):
            continue
        record = node_result.get("record") or {}
        if not isinstance(record, dict):
            continue
        record_outputs = record.get("outputs") or {}
        if not isinstance(record_outputs, dict):
            raise flujo.FlowError("salidas inválidas en el nodo %s" % node)
        for output_name, ref in record_outputs.items():
            if not isinstance(ref, dict) or not ref.get("run_id") or not ref.get("artifact_id"):
                continue
            if (not flujo.is_valid_id("run", ref["run_id"])
                    or not flujo.is_valid_id("art", ref["artifact_id"])):
                raise flujo.FlowError(
                    "referencia de artefacto inválida en %s.%s" % (node, output_name)
                )
            outputs.append((node, output_name, ref))
    return outputs


def _copy_artifacts(result, compose_file, run_id, destination):
    outputs = _artifact_outputs(result)
    if not outputs:
        return None, []

    destination = Path(destination).expanduser()
    if not destination.is_absolute():
        destination = ROOT / destination
    run_directory = (destination / run_id).resolve()
    run_directory.mkdir(parents=True, exist_ok=True)

    copied = []
    failures = []
    seen = set()
    for node, output_name, ref in outputs:
        ref_key = (ref["run_id"], ref["artifact_id"])
        if ref_key in seen:
            continue
        seen.add(ref_key)
        label = re.sub(r"[^A-Za-z0-9_-]+", "_", "%s_%s" % (node, output_name)).strip("_")
        target = run_directory / label
        source = "/data/store/%s/artifacts/%s/data" % ref_key
        command = [
            "docker", "compose", "-f", str(compose_file),
            "cp", "declarative:%s" % source, str(target),
        ]
        try:
            result_copy = subprocess.run(
                command,
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
        except FileNotFoundError as exc:
            raise flujo.FlowError("no se pudo ejecutar Docker Compose: %s" % exc) from exc
        except subprocess.TimeoutExpired as exc:
            raise flujo.FlowError("se agotó el tiempo copiando %s" % label) from exc
        if result_copy.returncode == 0:
            copied.append(label)
        else:
            detail = (result_copy.stderr or result_copy.stdout or "").strip()
            failures.append("%s: %s" % (label, detail.splitlines()[-1] if detail else "sin detalle"))

    if failures:
        raise flujo.FlowError("no se pudieron copiar algunos artefactos: %s" % "; ".join(failures))
    return run_directory, copied


def run(args):
    ui = Ui(color=not args.sin_color and "NO_COLOR" not in os.environ)
    log_name = flujo.check_inputs(args)
    compose_file = args.compose_file.resolve()
    if not compose_file.is_file():
        raise flujo.FlowError("no existe el archivo Compose: %s" % compose_file)
    if args.interval <= 0:
        raise flujo.FlowError("--interval debe ser mayor que cero")
    if args.timeout <= 0:
        raise flujo.FlowError("--timeout debe ser mayor que cero")

    run_id = args.run_id or flujo.new_id("run")
    if not flujo.is_valid_id("run", run_id):
        raise flujo.FlowError("run_id inválido: %s" % run_id)
    api = args.api.rstrip("/")
    health = flujo.api_request("GET", api + "/health")
    if health.get("status") != "ok":
        raise flujo.FlowError("el API no está saludable: %s" % health)
    components = flujo.api_request("GET", api + "/components", timeout=30)
    unavailable = [
        item["name"] for item in components.get("components", [])
        if not item.get("healthy")
    ]
    if unavailable:
        raise flujo.FlowError("componentes no disponibles: %s" % ", ".join(unavailable))
    if _read_tasks(compose_file, run_id):
        raise flujo.FlowError("el run_id ya tiene tareas registradas; usa uno nuevo")

    ui.title("Carga de entradas")
    ui.event("Registrando log y configuraciones de %s..." % log_name)
    registration_started = time.monotonic()
    external_refs = flujo.register_inputs(args, compose_file, log_name)
    ui.ok("Entradas registradas en %s" % tiempo(time.monotonic() - registration_started))
    for name in ("log", "config_asis", "config_tobe"):
        ref = external_refs[name]
        ui.detail("%s: %s:%s" % (name, ref["run_id"], ref["artifact_id"]))
    ui.detail("Run ID: %s" % run_id)

    result = _call_with_progress(
        "Ejecutando flujo",
        lambda: flujo.api_request(
            "POST",
            api + "/runs",
            {"external_refs": external_refs, "run_id": run_id},
            timeout=args.timeout,
        ),
        compose_file, run_id, ui, args.interval,
    )
    flujo.print_run(result)

    if result.get("status") == "en_decision":
        ui.title("Decisión del simulador")
        decision = args.decision or flujo.prompt_decision()
        result = _call_with_progress(
            "Reanudando con %s" % decision,
            lambda: flujo.api_request(
                "POST",
                "%s/runs/%s/decidir" % (api, run_id),
                {"decision": decision, "run_id": run_id},
                timeout=args.timeout,
            ),
            compose_file, run_id, ui, args.interval,
        )
        flujo.print_run(result)

    ui.title("Artefactos")
    output_directory, copied = _copy_artifacts(
        result, compose_file, run_id, args.salida,
    )
    if copied:
        ui.ok("%d artefactos copiados a %s" % (len(copied), output_directory))
        for name in copied:
            ui.detail(name)
    elif result.get("status") == "exitosa":
        raise flujo.FlowError("el flujo terminó sin referencias a artefactos para copiar")
    else:
        ui.warning("la respuesta no contiene referencias a artefactos generados")

    if result.get("status") != "exitosa":
        ui.error("El flujo no terminó exitosamente.")
        return 1
    ui.ok("Flujo completado en %s." % tiempo(time.monotonic() - ui.started))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--compose-file", type=Path, default=flujo.DEFAULT_COMPOSE)
    parser.add_argument("--run-id")
    parser.add_argument("--log", type=Path, default=flujo.DEFAULT_LOG)
    parser.add_argument("--config-asis", type=Path, default=flujo.DEFAULT_CONFIG_ASIS)
    parser.add_argument("--config-tobe", type=Path, default=flujo.DEFAULT_CONFIG_TOBE)
    parser.add_argument("--path", default=flujo.DEFAULT_RULE)
    parser.add_argument("--variation", default="=1")
    parser.add_argument("--decision", choices=("prosimos", "bimp"))
    parser.add_argument("--salida", type=Path, default=ROOT / "demo_resultados" / "flujo_orq_trainer",
                        help="carpeta local donde guardar los artefactos generados")
    parser.add_argument("--sin-color", action="store_true", help="desactiva los colores ANSI")
    parser.add_argument("--timeout", type=int, default=43200)
    parser.add_argument("--interval", type=float, default=1.0, help="frecuencia de consulta de avances en segundos")
    args = parser.parse_args(argv)
    if os.name == "nt":
        os.system("")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        return run(args)
    except flujo.FlowError as exc:
        color = not args.sin_color and "NO_COLOR" not in os.environ
        message = "Error: %s" % exc
        if color:
            message = "\033[31m%s\033[0m" % message
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
