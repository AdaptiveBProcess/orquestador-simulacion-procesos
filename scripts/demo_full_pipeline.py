#!/usr/bin/env python3
"""Ejecuta el flujo Declarative completo usando artefactos nuevos por componente.

El único dato que se toma de baseline_v0 es PurchasingExample.csv. La regla la
produce Declarative; Trainer crea el modelo y los embeddings; Predictor genera el
log; Simod, Merger, Prosimos y BIMP producen sus propios resultados. Simod necesita
una configuración de usuario: por defecto se usa la plantilla de legacy/docs/example,
no una configuración ni un resultado de baseline.

Las entradas se registran desde Declarative (root) para evitar permisos de escritura
en el volumen compartido. Antes de entrenar, se asigna solo la carpeta de esa corrida
al UID no-root de Trainer.

Antes de iniciar se puede configurar el servicios de almacenamiento:
    Local: cp infra/local/.env.local infra/local/.env

    S3/MinIO:
    cp infra/local/.env.s3 infra/local/.env   <- Aún está en desarrollo, no se recomienda usarlo.
    docker compose -f infra/local/docker-compose.yml --profile s3 up -d declarative trainer predictor simod merger prosimos bimp

Uso desde la raíz, con Docker Compose disponible:

    docker compose -f infra/local/docker-compose.yml up --build -d declarative trainer predictor simod merger prosimos bimp <- En local
    python scripts/demo_full_pipeline.py

Para parar los contendores:

    docker compose -f infra/local/docker-compose.yml down
    docker compose -f infra/local/docker-compose.yml down -v

Para una corrida corta de entrenamiento: `--max-eval 1`. Opciones adicionales:
`--pausa`, `--log`, `--config`, `--regla`, `--variacion`, `--casos`,
`--procesos`, `--salida` y `--no-copiar`.
"""
import argparse
import itertools
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.data_access.ids import new_id  # noqa: E402
from shared.runtime.examples import client as api  # noqa: E402

COMPOSE_FILE = ROOT / "infra" / "local" / "docker-compose.yml"
BASELINE_LOG = ROOT / "baseline_v0" / "data" / "0.logs" / "PurchasingExample" / "PurchasingExample.csv"
SIMOD_CONFIG = ROOT / "legacy" / "DeclarativeProcessSimulation" / "docs" / "example" / "configuration.yaml"
PORTS = {
    "declarative": 8007,
    "trainer": 8009,
    "predictor": 8008,
    "simod": 8003,
    "merger": 8005,
    "prosimos": 8004,
    "bimp": 8006,
}
FINAL_STATES = ("exitosa", "parcial", "fallida")
TRAINER_UID = 10001
OUTPUT_SERVICES = {
    "regla": "declarative",
    "modelo": "declarative",
    "embeddings": "trainer",
    "optimizacion": "trainer",
    "generado": "predictor",
    "diagnostico": "predictor",
    "informe": "declarative",
    "modelo_asis": "simod",
    "modelo_tobe": "simod",
    "fusionado": "merger",
    "resultado_prosimos": "prosimos",
    "modelo_bimp": "bimp",
    "resultado_bimp": "bimp",
}


class FlowError(Exception):
    """Un servicio o paso no pudo completar el flujo."""


class Ui(object):
    def __init__(self, color):
        self.color = color
        self.tty = sys.stdout.isatty()
        self.width = max(1, shutil.get_terminal_size((90, 20)).columns - 1)
        self._last = None

    def _c(self, code, text):
        return "\033[%sm%s\033[0m" % (code, text) if self.color else text

    def title(self, text):
        print("\n" + self._c("1;36", text))

    def ok(self, text):
        print("  " + self._c("32", "[ok]") + " " + text)

    def warning(self, text):
        print("  " + self._c("33", "[!]") + "  " + text)

    def error(self, text):
        print("  " + self._c("31", "[x]") + " " + text)

    def detail(self, text):
        print("       " + self._c("2", text))

    def progress(self, text, key):
        if self.tty:
            sys.stdout.write("\r" + text[:self.width].ljust(self.width))
            sys.stdout.flush()
        elif key != self._last:
            print("  . " + key)
        self._last = key

    def clear_progress(self):
        if self.tty:
            sys.stdout.write("\r" + " " * self.width + "\r")
            sys.stdout.flush()
        self._last = None


def dc(*args):
    """Ejecuta un comando no interactivo de Docker Compose desde la raíz."""
    try:
        return subprocess.run(
            ["docker", "compose", "-f", str(COMPOSE_FILE)] + list(args),
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise FlowError("no se pudo ejecutar Docker Compose: %s" % exc)


def _last_json(text):
    lines = [line for line in text.strip().splitlines() if line.strip()]
    if not lines:
        raise ValueError("la salida no contiene JSON")
    return json.loads(lines[-1])


def _command_error(result):
    text = (result.stderr or result.stdout or "").strip()
    return text.splitlines()[-1] if text else "sin detalle"


def _log_name(path):
    name = path.name
    if name.endswith(".csv.gz"):
        return name[:-7]
    if name.endswith(".csv"):
        return name[:-4]
    raise FlowError("el log debe terminar en .csv o .csv.gz: %s" % path.name)


def _stage_file(service, source, remote_dir):
    result = dc("exec", "-T", service, "mkdir", "-p", remote_dir)
    if result.returncode != 0:
        raise FlowError("no se pudo preparar la entrada en %s: %s" % (service, _command_error(result)))
    result = dc("cp", str(source), "%s:%s/" % (service, remote_dir))
    if result.returncode != 0:
        raise FlowError("no se pudo copiar %s al contenedor %s: %s"
                        % (source.name, service, _command_error(result)))


def _stage_directory(service, source, remote_parent):
    if not source.is_dir():
        raise FlowError("no existe la carpeta del modelo: %s" % source)
    result = dc("exec", "-T", service, "mkdir", "-p", remote_parent)
    if result.returncode != 0:
        raise FlowError("no se pudo preparar la entrada en %s: %s" % (service, _command_error(result)))
    result = dc("cp", str(source), "%s:%s/" % (service, remote_parent))
    if result.returncode != 0:
        raise FlowError("no se pudo copiar la carpeta del modelo al contenedor %s: %s"
                        % (service, _command_error(result)))
    return remote_parent + "/" + source.name


def _register_input(service, run_id, log_name, artifact_type, source_dir, scenario=None, depends_on=None):
    command = [
        "exec", "-T", service, "python", "-m", "shared.data_access.ingest",
        "--type", artifact_type, "--source", source_dir, "--log-name", log_name, "--run", run_id,
    ]
    if scenario:
        command.extend(["--scenario", scenario])
    if depends_on:
        command.extend(["--depends-on", "%s:%s" % (depends_on["run_id"], depends_on["artifact_id"])])
    result = dc(*command)
    try:
        ref = _last_json(result.stdout)
    except ValueError:
        ref = None
    if result.returncode != 0 or not isinstance(ref, dict) or "artifact_id" not in ref:
        detail = json.dumps(ref, ensure_ascii=False) if ref else _command_error(result)
        raise FlowError("no se pudo registrar %s: %s" % (artifact_type, detail))
    return ref


def register_inputs(run_id, log_file, config_file, log_name, ui, model_folder=None):
    """Registra entradas de usuario: el log, las configuraciones y, opcionalmente, un modelo."""
    stage = "/tmp/orq_full_" + run_id
    log_dir = stage + "/log"
    config_dir = stage + "/config"
    try:
        _stage_file("declarative", log_file, log_dir)
        _stage_file("declarative", config_file, config_dir)
        log_ref = _register_input(
            "declarative", run_id, log_name, "declarative.event_log", log_dir
        )
        asis_config = _register_input(
            "declarative", run_id, log_name, "declarative.simod_config", config_dir,
            scenario="AS-IS", depends_on=log_ref,
        )
        tobe_config = _register_input(
            "declarative", run_id, log_name, "declarative.simod_config", config_dir,
            scenario="TO-BE", depends_on=log_ref,
        )
        model_ref = None
        if model_folder is not None:
            model_remote = _stage_directory("declarative", model_folder, stage + "/model")
            model_ref = _register_input(
                "declarative", run_id, log_name, "declarative.model_package", model_remote,
                depends_on=log_ref,
            )
    finally:
        result = dc("exec", "-T", "declarative", "rm", "-rf", stage)
        if result.returncode != 0:
            ui.warning("no pude limpiar los archivos temporales de declarative: %s"
                       % _command_error(result))

    refs = {
        "log": log_ref,
        "config_asis": asis_config,
        "config_tobe": tobe_config,
    }
    if model_ref is not None:
        refs["modelo"] = model_ref
    return log_name, refs


def check_services(ui, required_services=None):
    required_services = required_services or list(PORTS)
    down = []
    for service in required_services:
        port = PORTS[service]
        try:
            status, health = api.request("GET", "http://127.0.0.1:%d/health" % port)
        except (OSError, ValueError):
            down.append(service)
            continue
        if status != 200 or health.get("status") != "ok" or health.get("component") != service:
            down.append(service)
    if down:
        raise FlowError(
            "servicios sin respuesta correcta: %s. Levántalos con: "
            "docker compose -f infra/local/docker-compose.yml up --build -d %s"
            % (", ".join(down), " ".join(required_services))
        )
    ui.ok("servicios activos: " + ", ".join(required_services))


def prepare_trainer_store(ui, run_id):
    """Da al UID no-root de Trainer acceso a esta corrida del volumen compartido."""
    store_run = "/data/store/" + run_id
    result = dc(
        "exec", "-T", "declarative", "chown", "-R",
        "%d:%d" % (TRAINER_UID, TRAINER_UID), store_run,
    )
    if result.returncode != 0:
        raise FlowError("no pude preparar los permisos del almacén para Trainer: %s"
                        % _command_error(result))
    ui.ok("permisos preparados para Trainer en esta corrida")


def run_task(ui, index, total, step, run_id, refs, pause):
    ui.title("Paso %d de %d - %s" % (index, total, step["name"]))
    if pause:
        input("  [Enter para ejecutar] ")
    if step["service"] == "trainer":
        prepare_trainer_store(ui, run_id)
    inputs = {name: refs[key] for name, key in step["inputs"].items()}
    body = {
        "run_id": run_id,
        "task_id": new_id("task"),
        "task": step["task"],
        "inputs": inputs,
        "params": step["params"],
    }
    base = "http://127.0.0.1:%d" % PORTS[step["service"]]
    try:
        status, record = api.submit(base, body)
    except (OSError, ValueError) as exc:
        raise FlowError("el servicio %s no respondió al enviar la tarea: %s" % (step["service"], exc))
    if status not in (200, 202):
        raise FlowError("el servicio %s rechazó la tarea: %s" % (step["service"], record))

    started = time.monotonic()
    deadline = started + step["wait_seconds"]
    spinner = itertools.cycle("|/-\\")
    while record.get("status") not in FINAL_STATES:
        progress = record.get("progress") or []
        message = progress[-1].get("message") if progress else "en cola"
        ui.progress("  %s %s  [%d s]" % (next(spinner), message, time.monotonic() - started), message)
        if time.monotonic() >= deadline:
            ui.clear_progress()
            raise FlowError(
                "se agotó la espera local para %s; la tarea %s puede seguir ejecutándose"
                % (step["task"], record.get("task_id"))
            )
        time.sleep(0.5)
        try:
            status, record = api.request(
                "GET", "%s/tasks/%s?run_id=%s" % (base, record["task_id"], run_id)
            )
        except (OSError, ValueError) as exc:
            ui.clear_progress()
            raise FlowError("se perdió la conexión con %s: %s" % (step["service"], exc))
        if status != 200:
            ui.clear_progress()
            raise FlowError("no se pudo consultar la tarea %s: %s" % (step["task"], record))
    ui.clear_progress()

    if record.get("status") != "exitosa":
        error = record.get("error") or {}
        raise FlowError(
            "%s terminó como %s (%s): %s"
            % (step["task"], record.get("status"), error.get("code", "?"), error.get("message", "sin detalle"))
        )
    outputs = record.get("outputs") or {}
    missing = [name for name in step["outputs"] if name not in outputs]
    if missing:
        raise FlowError("%s terminó sin las salidas requeridas: %s" % (step["task"], ", ".join(missing)))
    for output_name, ref_name in step["outputs"].items():
        refs[ref_name] = outputs[output_name]
    if "diagnostico" in outputs:
        refs["diagnostico"] = outputs["diagnostico"]
    ui.ok("terminó en %d s" % record.get("duration_seconds", 0))
    for output_name in step["outputs"]:
        ref = outputs[output_name]
        ui.detail("%s: %s:%s" % (output_name, ref["run_id"], ref["artifact_id"]))
    return record


def build_steps(args, log_name, include_training=True):
    steps = [
        {
            "name": "Declarative: validar y crear la regla",
            "service": "declarative",
            "task": "declarative.validar_regla",
            "inputs": {"log": "log"},
            "params": {"path": args.regla, "variation": args.variacion, "log_name": log_name},
            "outputs": {"regla": "regla"},
            "wait_seconds": 300,
        },
        {
            "name": "Trainer: entrenar desde el log",
            "service": "trainer",
            "task": "trainer.entrenar",
            "inputs": {"log": "log"},
            "params": {
                "model_family": args.model_family,
                "max_eval": args.max_eval,
                "timeout_segundos": args.timeout_entrenamiento,
            },
            "outputs": {
                "modelo": "modelo",
                "embeddings": "embeddings",
                "optimizacion": "optimizacion",
            },
            "wait_seconds": args.timeout_entrenamiento + 120,
        },
        {
            "name": "Predictor: generar un log nuevo",
            "service": "predictor",
            "task": "predictor.generar_log",
            "inputs": {"modelo": "modelo", "regla": "regla"},
            "params": {
                "variante": args.variante,
                "procesos": args.procesos,
                "timeout_segundos": args.timeout_prediccion,
            },
            "outputs": {"generado": "generado"},
            "wait_seconds": args.timeout_prediccion + 120,
        },
        {
            "name": "Declarative: explicar el resultado",
            "service": "declarative",
            "task": "declarative.explicar_resultado",
            "inputs": {"regla": "regla", "generado": "generado", "log": "log"},
            "params": {},
            "outputs": {"informe": "informe"},
            "wait_seconds": 300,
        },
        {
            "name": "Simod: descubrir modelo AS-IS",
            "service": "simod",
            "task": "simod.descubrir_asis",
            "inputs": {"log": "log", "config": "config_asis"},
            "params": {"timeout_segundos": args.timeout_simod},
            "outputs": {"modelo": "modelo_asis"},
            "wait_seconds": args.timeout_simod + 120,
        },
        {
            "name": "Simod: descubrir modelo TO-BE",
            "service": "simod",
            "task": "simod.descubrir_tobe",
            "inputs": {"log": "generado", "config": "config_tobe"},
            "params": {"timeout_segundos": args.timeout_simod},
            "outputs": {"modelo": "modelo_tobe"},
            "wait_seconds": args.timeout_simod + 120,
        },
        {
            "name": "Merger: fusionar AS-IS y TO-BE",
            "service": "merger",
            "task": "merger.fusionar",
            "inputs": {"asis": "modelo_asis", "tobe": "modelo_tobe", "regla": "regla"},
            "params": {},
            "outputs": {"fusionado": "fusionado"},
            "wait_seconds": 300,
        },
        {
            "name": "Prosimos: simular modelo fusionado",
            "service": "prosimos",
            "task": "prosimos.simular",
            "inputs": {"modelo": "modelo_tobe", "fusionado": "fusionado"},
            "params": {"total_cases": args.casos, "timeout_segundos": args.timeout_simulacion},
            "outputs": {"resultado": "resultado_prosimos"},
            "wait_seconds": args.timeout_simulacion + 120,
        },
        {
            "name": "BIMP: simular modelo fusionado",
            "service": "bimp",
            "task": "bimp.simular",
            "inputs": {"modelo": "modelo_tobe", "fusionado": "fusionado"},
            "params": {"total_cases": args.casos, "timeout_segundos": args.timeout_simulacion},
            "outputs": {"modelo_bimp": "modelo_bimp", "resultado": "resultado_bimp"},
            "wait_seconds": args.timeout_simulacion + 120,
        },
    ]
    if not include_training:
        steps = [step for step in steps if step["task"] != "trainer.entrenar"]
    return steps


def copy_outputs(ui, run_id, refs, destination):
    root = (ROOT / destination / run_id).resolve()
    copied = []
    failures = []
    for key, service in OUTPUT_SERVICES.items():
        ref = refs.get(key)
        if not ref:
            continue
        target = root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        source = "/data/store/%s/artifacts/%s/data" % (ref["run_id"], ref["artifact_id"])
        result = dc("cp", "%s:%s" % (service, source), str(target))
        if result.returncode == 0:
            copied.append(key)
        else:
            failures.append((key, _command_error(result)))
    if copied:
        ui.ok("artefactos generados copiados a %s" % root)
        ui.detail(", ".join(copied))
    for key, message in failures:
        ui.warning("no pude copiar %s: %s" % (key, message[:160]))


def parse_args(default_output="demo_resultados/full_pipeline", description=None):
    parser = argparse.ArgumentParser(
        description=description or "Ejecuta el pipeline completo de Declarative Process Simulation."
    )
    parser.add_argument("--log", default=str(BASELINE_LOG), help="único dato tomado de baseline_v0 (.csv)")
    parser.add_argument("--config", default=str(SIMOD_CONFIG), help="plantilla de configuración para Simod")
    parser.add_argument("--log-name", help="nombre del log; por defecto se obtiene del nombre del CSV")
    parser.add_argument("--regla", default="Send Request for Quotation to Supplier >> Analyze Request for Quotation")
    parser.add_argument("--variacion", default="=1", help="meta de cumplimiento de Declarative, por ejemplo =1")
    parser.add_argument("--model-family", default="lstm", choices=("lstm", "gru", "lstm_cx", "gru_cx"))
    parser.add_argument("--max-eval", type=int, default=10, help="evaluaciones del Trainer; usa 1 para una prueba corta")
    parser.add_argument("--variante", default="Rules Based Random Choice",
                        choices=("Random Choice", "Arg Max", "Rules Based Random Choice", "Rules Based Arg Max"))
    parser.add_argument("--procesos", type=int, default=2, help="procesos de predicción")
    parser.add_argument("--casos", type=int, default=20, help="casos a simular en Prosimos y BIMP")
    parser.add_argument("--timeout-entrenamiento", type=int, default=21600)
    parser.add_argument("--timeout-prediccion", type=int, default=7200)
    parser.add_argument("--timeout-simod", type=int, default=3600)
    parser.add_argument("--timeout-simulacion", type=int, default=1800)
    parser.add_argument("--pausa", action="store_true", help="esperar Enter antes de cada tarea")
    parser.add_argument("--sin-color", action="store_true")
    parser.add_argument("--salida", default=default_output,
                        help="carpeta local donde copiar los artefactos nuevos")
    parser.add_argument("--no-copiar", action="store_true", help="dejar los artefactos solo en el almacén Docker")
    return parser.parse_args()


def _validate_model_folder(model_folder, log_name):
    parameters = model_folder / "parameters"
    models = sorted(model_folder.glob("*.h5"))
    asis_logs = sorted(parameters.glob("*_ASIS.csv"))
    expected_asis = parameters / (log_name + "_ASIS.csv")
    if len(models) != 1:
        raise FlowError("el modelo debe contener exactamente un archivo .h5 en la raíz")
    for required in (parameters / "model_parameters.json", parameters / "test_log.csv", expected_asis):
        if not required.is_file():
            raise FlowError("al modelo le falta el archivo requerido %s" % required.relative_to(model_folder))
    if len(asis_logs) != 1:
        raise FlowError("el modelo debe contener exactamente un archivo parameters/*_ASIS.csv")


def main(pretrained_model=None, default_output="demo_resultados/full_pipeline"):
    description = (
        "Ejecuta el pipeline sin entrenamiento usando un modelo ya entrenado."
        if pretrained_model else
        "Ejecuta el pipeline completo de Declarative Process Simulation."
    )
    args = parse_args(default_output=default_output, description=description)
    if os.name == "nt" and hasattr(os, "system"):
        os.system("")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ui = Ui(color=not args.sin_color and "NO_COLOR" not in os.environ)
    log_file = Path(args.log).expanduser().resolve()
    config_file = Path(args.config).expanduser().resolve()
    model_folder = Path(pretrained_model).expanduser().resolve() if pretrained_model else None
    run_id = new_id("run")
    refs = {}

    ui.title(
        "Pipeline completo de Declarative Process Simulation"
        + (" (modelo preentrenado)" if model_folder is not None else "")
    )
    if model_folder is None:
        ui.detail("baseline_v0 aporta solo el CSV; modelo, regla, log generado y simulaciones son nuevos.")
    else:
        ui.detail("se reutiliza el modelo indicado; regla, log generado y simulaciones se producen en esta corrida.")
    if not log_file.is_file():
        ui.error("no encuentro el log: %s" % log_file)
        return 2
    if not config_file.is_file():
        ui.error("no encuentro la configuración de Simod: %s" % config_file)
        return 2
    if model_folder is not None:
        try:
            _validate_model_folder(model_folder, args.log_name or _log_name(log_file))
        except FlowError as exc:
            ui.error(str(exc))
            return 2
    if (model_folder is None and args.max_eval < 1) or args.procesos < 1 or args.casos < 1:
        ui.error("--procesos y --casos deben ser mayores que cero; --max-eval también debe serlo al entrenar.")
        return 2
    timeouts = [args.timeout_prediccion, args.timeout_simod, args.timeout_simulacion]
    if model_folder is None:
        timeouts.append(args.timeout_entrenamiento)
    if any(value < 1 for value in timeouts):
        ui.error("los timeouts deben ser mayores que cero.")
        return 2
    if shutil.which("docker") is None:
        ui.error("no encuentro el comando docker; levanta Docker Desktop y vuelve a intentar.")
        return 2

    try:
        required_services = [service for service in PORTS if service != "trainer"] if model_folder else None
        check_services(ui, required_services)
        log_name = args.log_name or _log_name(log_file)
        log_name, refs = register_inputs(
            run_id, log_file, config_file, log_name, ui, model_folder=model_folder
        )
        ui.ok("log de entrada: %s (corrida %s)" % (log_name, run_id))
        ui.detail("configuración Simod: %s; se registran escenarios AS-IS y TO-BE" % config_file.name)
        if model_folder is not None:
            ui.detail("modelo preentrenado: %s" % model_folder)

        steps = build_steps(args, log_name, include_training=model_folder is None)
        for index, step in enumerate(steps, start=1):
            run_task(ui, index, len(steps), step, run_id, refs, args.pausa)
        ui.title("Flujo completo")
        ui.ok("todas las tareas terminaron exitosamente; corrida %s" % run_id)
    except FlowError as exc:
        ui.error(str(exc))
        ui.detail("corrida: %s" % run_id)
        ui.detail("los artefactos registrados hasta el fallo se conservan en el almacén.")
        if not args.no_copiar:
            copy_outputs(ui, run_id, refs, args.salida)
        return 1

    for key, ref in refs.items():
        if key in OUTPUT_SERVICES:
            ui.detail("%s: %s:%s" % (key, ref["run_id"], ref["artifact_id"]))
    if not args.no_copiar:
        copy_outputs(ui, run_id, refs, args.salida)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrumpido. Las tareas ya enviadas continúan en sus servicios.")
        sys.exit(130)
