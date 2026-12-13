"""Agente de Prosimos: cara conversacional de `prosimos.simular` (fase 8.2).

Simula el modelo TO-BE fusionado y produce log y estadísticas.
"""
from pathlib import Path

from orchestrator.agents.base import ComponentAgent

FICHA = Path(__file__).resolve().parents[2] / "components" / "prosimos" / "agent" / "capabilities.md"


class ProsimosAgent(ComponentAgent):
    name = "prosimos"
    capabilities_path = FICHA

    # ---- validación semántica -------------------------------------------------

    def check_params(self, params):
        problems = []
        if "total_cases" in params and int(params["total_cases"]) < 1:
            problems.append("total_cases debe ser al menos 1")
        if "timeout_segundos" in params and float(params["timeout_segundos"]) <= 0:
            problems.append("timeout_segundos debe ser mayor que 0")
        return problems

    def check_inputs(self, inputs, tobe_metadata=None):
        problems = []
        for name in ("modelo", "fusionado"):
            if name not in inputs:
                problems.append("la tarea `prosimos.simular` necesita la entrada `%s`" % name)
        if tobe_metadata and tobe_metadata.get("scenario") not in (None, "TO-BE"):
            problems.append("Prosimos simula el escenario TO-BE; la entrada `modelo` es %s"
                            % tobe_metadata.get("scenario"))
        return problems

    # ---- conversación ---------------------------------------------------------

    def simular(self, modelo, fusionado, params=None, run_id=None,
                timeout=1800, on_progress=None):
        """Tarea `prosimos.simular`. Devuelve el registro final; log y
        estadísticas quedan en `record["outputs"]["resultado"]`."""
        return self.run(
            "prosimos.simular", inputs={"modelo": modelo, "fusionado": fusionado},
            params=params, run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explain(self, record):
        if record.get("status") == "exitosa":
            attrs = record.get("attributes") or {}
            avisos = record.get("warnings")
            resumen = "Simulación Prosimos con %s casos completada." % attrs.get("total_cases", "?")
            if avisos:
                resumen += " Avisos: %s" % "; ".join(str(a) for a in avisos)
            return resumen
        error = record.get("error") or {}
        return "La simulación Prosimos no terminó (%s): %s" % (
            record.get("status"), error.get("message", "sin detalle"),
        )
