"""Agente del Merger: cara conversacional de `merger.fusionar` (fase 8.2).

Fusiona el modelo AS-IS (llegadas, calendarios, recursos) con el TO-BE
(flujos de control). Sin parámetros; exige escenarios correctos.
"""
from pathlib import Path

from orchestrator.agents.base import ComponentAgent

FICHA = Path(__file__).resolve().parents[2] / "components" / "merger" / "agent" / "capabilities.md"


class MergerAgent(ComponentAgent):
    name = "merger"
    capabilities_path = FICHA

    # ---- validación semántica -------------------------------------------------

    def check_params(self, params):
        # El Merger no admite parámetros (ficha: "Parámetros: ninguno").
        return ["el Merger no admite parámetros"] if params else []

    def check_inputs(self, inputs, asis_metadata=None, tobe_metadata=None):
        problems = []
        for name in ("asis", "tobe", "regla"):
            if name not in inputs:
                problems.append("la tarea `merger.fusionar` necesita la entrada `%s`" % name)
        if asis_metadata and asis_metadata.get("scenario") not in (None, "AS-IS"):
            problems.append("la entrada `asis` debe ser un modelo del escenario AS-IS (es %s)"
                            % asis_metadata.get("scenario"))
        if tobe_metadata and tobe_metadata.get("scenario") not in (None, "TO-BE"):
            problems.append("la entrada `tobe` debe ser un modelo del escenario TO-BE (es %s)"
                            % tobe_metadata.get("scenario"))
        return problems

    # ---- conversación ---------------------------------------------------------

    def fusionar(self, asis, tobe, regla, run_id=None, timeout=1800, on_progress=None):
        """Tarea `merger.fusionar`. Devuelve el registro final; el modelo
        fusionado queda en `record["outputs"]["fusionado"]`."""
        return self.run(
            "merger.fusionar", inputs={"asis": asis, "tobe": tobe, "regla": regla},
            run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explain(self, record):
        if record.get("status") == "exitosa":
            attrs = record.get("attributes") or {}
            return "Modelo fusionado (%s): %d tareas emparejadas, %d solo en AS-IS, %d solo en TO-BE." % (
                attrs.get("model_name", "modelo"),
                attrs.get("matched_tasks", 0),
                attrs.get("only_asis_tasks", 0),
                attrs.get("only_tobe_tasks", 0),
            )
        error = record.get("error") or {}
        return "La fusión no terminó (%s): %s" % (
            record.get("status"), error.get("message", "sin detalle"),
        )
