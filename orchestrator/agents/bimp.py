"""Agente de BIMP: cara conversacional de `bimp.simular` (fase 8.2).

Simula el modelo TO-BE fusionado con el motor QBP Simulator. La ficha avisa:
`total_cases=0` no simula nada, y las duraciones de las tareas son fijas.
"""
from pathlib import Path

from orchestrator.agents.base import ComponentAgent

FICHA = Path(__file__).resolve().parents[2] / "components" / "bimp" / "agent" / "capabilities.md"


class BimpAgent(ComponentAgent):
    name = "bimp"
    capabilities_path = FICHA

    # ---- validación semántica -------------------------------------------------

    def check_params(self, params):
        problems = []
        if "total_cases" in params and int(params["total_cases"]) < 1:
            problems.append("total_cases debe ser al menos 1 (con 0, como el original, no simula nada)")
        if "timeout_segundos" in params and float(params["timeout_segundos"]) <= 0:
            problems.append("timeout_segundos debe ser mayor que 0")
        return problems

    def check_inputs(self, inputs, tobe_metadata=None):
        problems = []
        for name in ("modelo", "fusionado"):
            if name not in inputs:
                problems.append("la tarea `bimp.simular` necesita la entrada `%s`" % name)
        if tobe_metadata and tobe_metadata.get("scenario") not in (None, "TO-BE"):
            problems.append("BIMP simula el escenario TO-BE; la entrada `modelo` es %s"
                            % tobe_metadata.get("scenario"))
        return problems

    # ---- conversación ---------------------------------------------------------

    def simular(self, modelo, fusionado, params=None, run_id=None,
                timeout=1800, on_progress=None):
        """Tarea `bimp.simular`. Devuelve el registro final; el log simulado
        queda en `record["outputs"]["resultado"]`."""
        return self.run(
            "bimp.simular", inputs={"modelo": modelo, "fusionado": fusionado},
            params=params, run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explain(self, record):
        if record.get("status") == "exitosa":
            attrs = record.get("attributes") or {}
            return "Simulación BIMP: %s de %s casos (%s filas)." % (
                attrs.get("cases_simulated", "?"), attrs.get("total_cases", "?"),
                attrs.get("rows", "?"),
            )
        error = record.get("error") or {}
        return "La simulación BIMP no terminó (%s): %s" % (
            record.get("status"), error.get("message", "sin detalle"),
        )
