#!/usr/bin/env python3
"""Carga entradas de baseline, ejecuta /runs y resuelve la decisión de simulador."""
import argparse
import json
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared.data_access.ids import is_valid_id, is_valid_ref, new_id  # noqa: E402


DEFAULT_LOG = ROOT / "baseline_v0" / "data" / "0.logs" / "PurchasingExample" / "PurchasingExample.csv"
DEFAULT_CONFIG_ASIS = (
    ROOT / "baseline_v0" / "data" / "2.input_logs" / "PurchasingExample"
    / "configuration_original.yaml"
)
DEFAULT_CONFIG_TOBE = (
    ROOT / "baseline_v0" / "data" / "2.hallucination_logs" / "PurchasingExample"
    / "configuration_generated.yaml"
)
DEFAULT_COMPOSE = ROOT / "infra" / "local" / "docker-compose.yml"
DEFAULT_RULE = "Send Request for Quotation to Supplier >> Analyze Request for Quotation"


class FlowError(Exception):
    """Error esperado al preparar o ejecutar un flujo."""


def _run(command):
    try:
        result = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise FlowError("no se encontró el ejecutable %r" % command[0]) from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()
        raise FlowError("%s\n%s" % (" ".join(command), detail))
    return result.stdout.strip()


def _compose(compose_file, *args):
    return _run([
        "docker", "compose", "-f", str(compose_file),
    ] + list(args))


def api_request(method, url, payload=None, timeout=10):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise FlowError("HTTP %d en %s: %s" % (exc.code, url, detail)) from exc
    except (URLError, TimeoutError) as exc:
        raise FlowError("no se pudo acceder a %s: %s" % (url, exc)) from exc


def check_inputs(args):
    for label, path in (
        ("log", args.log),
        ("configuración AS-IS", args.config_asis),
        ("configuración TO-BE", args.config_tobe),
    ):
        if not path.is_file():
            raise FlowError("no existe el archivo de %s: %s" % (label, path))
    if args.log.name.endswith(".csv.gz"):
        return args.log.name[:-7]
    if args.log.name.endswith(".csv"):
        return args.log.name[:-4]
    raise FlowError("el log debe terminar en .csv o .csv.gz: %s" % args.log.name)


def _copy_file(compose_file, source, remote_dir):
    _compose(compose_file, "exec", "-T", "declarative", "mkdir", "-p", remote_dir)
    _compose(
        compose_file, "cp", str(source),
        "declarative:%s/" % remote_dir,
    )


def _parse_ingest_output(output, artifact_type):
    for line in reversed(output.splitlines()):
        try:
            ref = json.loads(line)
        except ValueError:
            continue
        if isinstance(ref, dict) and is_valid_ref(ref):
            return ref
        if isinstance(ref, dict) and ref.get("error"):
            raise FlowError(
                "no se pudo registrar %s: %s"
                % (artifact_type, ref["error"].get("message", ref["error"]))
            )
    raise FlowError("respuesta de ingesta inválida para %s: %s" % (artifact_type, output))


def _register(compose_file, run_id, log_name, artifact_type, source_dir,
              scenario=None, depends_on=None):
    command = [
        "exec", "-T", "declarative", "python", "-m",
        "shared.data_access.ingest",
        "--type", artifact_type,
        "--source", source_dir,
        "--log-name", log_name,
        "--run", run_id,
    ]
    if scenario:
        command.extend(["--scenario", scenario])
    if depends_on:
        command.extend([
            "--depends-on",
            "%s:%s" % (depends_on["run_id"], depends_on["artifact_id"]),
        ])
    output = _compose(compose_file, *command)
    return _parse_ingest_output(output, artifact_type)


def register_inputs(args, compose_file, log_name):
    run_id = new_id("run")
    stage = "/tmp/orq_flow_" + run_id
    log_dir = stage + "/log"
    asis_dir = stage + "/config_asis"
    tobe_dir = stage + "/config_tobe"

    try:
        _copy_file(compose_file, args.log, log_dir)
        _copy_file(compose_file, args.config_asis, asis_dir)
        _copy_file(compose_file, args.config_tobe, tobe_dir)

        log_ref = _register(
            compose_file, run_id, log_name,
            "declarative.event_log", log_dir,
        )
        asis_ref = _register(
            compose_file, run_id, log_name,
            "declarative.simod_config", asis_dir,
            scenario="AS-IS", depends_on=log_ref,
        )
        tobe_ref = _register(
            compose_file, run_id, log_name,
            "declarative.simod_config", tobe_dir,
            scenario="TO-BE", depends_on=log_ref,
        )
    finally:
        command = [
            "docker", "compose", "-f", str(compose_file),
            "exec", "-T", "declarative", "rm", "-rf", stage,
        ]
        try:
            cleanup = subprocess.run(
                command,
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as exc:
            print("Aviso: no pude limpiar los archivos temporales: %s" % exc, file=sys.stderr)
        else:
            if cleanup.returncode:
                detail = (cleanup.stderr or cleanup.stdout or "").strip()
                print("Aviso: no pude limpiar los archivos temporales: %s" % detail, file=sys.stderr)

    return {
        "log": log_ref,
        "config_asis": asis_ref,
        "config_tobe": tobe_ref,
        "path": args.path,
        "variation": args.variation,
    }


def prompt_decision():
    while True:
        try:
            answer = input("Elige simulador: [P]rosimos o [B]IMP: ").strip().lower()
        except EOFError as exc:
            raise FlowError("usa --decision prosimos o --decision bimp sin entrada interactiva") from exc
        if answer in ("p", "prosimos"):
            return "prosimos"
        if answer in ("b", "bimp"):
            return "bimp"
        print("Opción inválida. Escribe P/prosimos o B/bimp.")


def print_run(result):
    print("\nCorrida %s: %s" % (result.get("run_id"), result.get("status")))
    for name, node in (result.get("resultados") or {}).items():
        print("- %s: %s (%s)" % (name, node.get("state"), node.get("task")))
        record = node.get("record") or {}
        error = record.get("error")
        if error:
            if isinstance(error, dict):
                detail = error.get("message", error)
            else:
                detail = error
            print("  Error: %s" % detail)
        for output_name, ref in (record.get("outputs") or {}).items():
            if isinstance(ref, dict) and "run_id" in ref and "artifact_id" in ref:
                print("  %s: %s:%s" % (output_name, ref["run_id"], ref["artifact_id"]))


def run(args):
    log_name = check_inputs(args)
    compose_file = args.compose_file.resolve()
    if not compose_file.is_file():
        raise FlowError("no existe el archivo Compose: %s" % compose_file)
    flow_run_id = args.run_id or new_id("run")
    if not is_valid_id("run", flow_run_id):
        raise FlowError("run_id inválido: %s" % flow_run_id)

    api = args.api.rstrip("/")
    health = api_request("GET", api + "/health")
    if health.get("status") != "ok":
        raise FlowError("el API no está saludable: %s" % health)
    components = api_request("GET", api + "/components", timeout=30)
    unavailable = [
        item["name"] for item in components.get("components", [])
        if not item.get("healthy")
    ]
    if unavailable:
        raise FlowError("componentes no disponibles: %s" % ", ".join(unavailable))

    print("Registrando log y configuraciones de %s..." % log_name)
    external_refs = register_inputs(args, compose_file, log_name)
    print("Entradas registradas:")
    for name in ("log", "config_asis", "config_tobe"):
        ref = external_refs[name]
        print("  %s: %s:%s" % (name, ref["run_id"], ref["artifact_id"]))

    print("Run ID: %s" % flow_run_id, flush=True)
    result = api_request(
        "POST",
        api + "/runs",
        {"external_refs": external_refs, "run_id": flow_run_id},
        timeout=args.timeout,
    )
    print_run(result)

    if result.get("status") == "en_decision":
        decision = args.decision or prompt_decision()
        print("\nReanudando con %s..." % decision)
        result = api_request(
            "POST",
            "%s/runs/%s/decidir" % (api, result["run_id"]),
            {"decision": decision, "run_id": result["run_id"]},
            timeout=args.timeout,
        )
        print_run(result)

    if result.get("status") != "exitosa":
        print("El flujo no terminó exitosamente.", file=sys.stderr)
        return 1
    print("\nFlujo completado. Las referencias de salida anteriores están en el almacén compartido.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8000", help="URL del API del orquestador")
    parser.add_argument("--compose-file", type=Path, default=DEFAULT_COMPOSE)
    parser.add_argument("--run-id", help="ID de corrida opcional; se muestra antes de ejecutar")
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--config-asis", type=Path, default=DEFAULT_CONFIG_ASIS)
    parser.add_argument("--config-tobe", type=Path, default=DEFAULT_CONFIG_TOBE)
    parser.add_argument("--path", default=DEFAULT_RULE, help="ruta de actividades de la regla declarativa")
    parser.add_argument("--variation", default="=1", help="variación de la regla, por ejemplo =1")
    parser.add_argument("--decision", choices=("prosimos", "bimp"), help="elige sin prompt interactivo")
    parser.add_argument(
        "--timeout", type=int, default=43200,
        help="timeout HTTP en segundos para las etapas largas (predeterminado: 12 h)",
    )
    args = parser.parse_args(argv)
    try:
        return run(args)
    except FlowError as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
