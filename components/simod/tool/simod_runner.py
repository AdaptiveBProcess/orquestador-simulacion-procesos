"""Ejecución de Simod y localización de sus resultados.

La ejecución del subproceso vive en shared.runtime.process (run_process), igual
que en BIMP y Prosimos; aquí solo queda lo específico de Simod: armar el comando
y localizar `best_result` dentro de la carpeta de salida.
"""
import shlex
from pathlib import Path

from shared.runtime.process import ProcessResult, run_process


def run_simod(command, home, config_path, output_dir, log_path, timeout,
              on_tick=None, tick_every=30.0, poll=0.5):
    """Ejecuta `<command> --configuration <config> --output <dir>` con `home` como cwd.

    Devuelve un ProcessResult. Si se supera `timeout` segundos, run_process
    termina el grupo de procesos y marca timed_out.
    """
    argv = shlex.split(command) + ["--configuration", str(config_path), "--output", str(output_dir)]
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    return run_process(argv, home, log_path, timeout, on_tick=on_tick, tick_every=tick_every, poll=poll)


def locate_results(output_dir):
    """(carpeta best_result o None, carpeta de la corrida de Simod o None)."""
    base = Path(output_dir)
    if (base / "best_result").is_dir():
        return base / "best_result", base
    runs = sorted(p for p in base.iterdir() if p.is_dir()) if base.is_dir() else []
    with_best = [p for p in runs if (p / "best_result").is_dir()]
    if with_best:
        return with_best[-1] / "best_result", with_best[-1]
    return None, (runs[-1] if runs else None)


def model_files(best_result):
    """(nombre del BPMN, nombre del JSON de recursos) si el resultado está completo; si no, None."""
    if best_result is None:
        return None
    bpmn = sorted(p for p in Path(best_result).glob("*.bpmn") if p.is_file())
    if len(bpmn) != 1:
        return None
    resources = Path(best_result) / (bpmn[0].stem + ".json")
    return (bpmn[0].name, resources.name) if resources.is_file() else None
