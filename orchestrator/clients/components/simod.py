"""Cliente de Simod: integración con `simod.descubrir_asis` y
`simod.descubrir_tobe` (fase 8.2).

Cada tarea acepta un solo tipo de log (AS-IS: event_log; TO-BE: generated_log);
el cliente elige la tarea según la entrada y el escenario pedido.
"""
from pathlib import Path

from orchestrator.clients.component import ComponentClient

FICHA = Path(__file__).resolve().parents[3] / "components" / "simod" / "agent" / "capabilities.md"


class SimodClient(ComponentClient):
    name = "simod"
    capabilities_path = FICHA

    # ---- validación semántica -------------------------------------------------

    def check_params(self, params):
        problems = []
        if "min_casos" in params and int(params["min_casos"]) < 1:
            problems.append("min_casos debe ser al menos 1 (con menos, la validación 80/20 queda vacía)")
        if "timeout_segundos" in params and float(params["timeout_segundos"]) <= 0:
            problems.append("timeout_segundos debe ser mayor que 0")
        return problems

    def check_inputs(self, inputs, log_metadata=None):
        problems = []
        if "log" not in inputs:
            problems.append("Simod necesita la entrada `log`")
        if "config" not in inputs:
            problems.append("Simod necesita la entrada `config` (declarative.simod_config)")
        if (inputs.get("config") and log_metadata
                and inputs["config"].get("log_name") != log_metadata.get("log_name")):
            problems.append(
                "la configuración de Simod debe pertenecer al mismo log (%s vs %s)"
                % (inputs["config"].get("log_name"), log_metadata.get("log_name"))
            )
        return problems

    # ---- conversación ---------------------------------------------------------

    def descubrir(self, log, config, escenario="AS-IS", params=None, run_id=None,
                  timeout=3600, on_progress=None):
        """Descubre el modelo de simulación en el escenario dado.

        Elige la tarea según el escenario: `descubrir_asis` (AS-IS) o
        `descubrir_tobe` (TO-BE).
        """
        task = "simod.descubrir_asis" if escenario == "AS-IS" else "simod.descubrir_tobe"
        return self.run(
            task, inputs={"log": log, "config": config}, params=params,
            run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explain(self, record):
        if record.get("status") == "exitosa":
            attrs = record.get("attributes") or {}
            return "Modelo de simulación descubierto (%s): %s." % (
                record.get("scenario") or attrs.get("scenario", ""),
                attrs.get("model_name", "modelo"),
            )
        error = record.get("error") or {}
        return "El descubrimiento no terminó (%s): %s" % (
            record.get("status"), error.get("message", "sin detalle"),
        )
