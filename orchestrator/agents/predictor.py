"""Agente del Predictor: cara conversacional de `predictor.generar_log` (fase 8.2).

Aporta lo que la ficha `components/predictor/agent/capabilities.md` declara:
variantes válidas, límite de procesos por memoria, rechazo de modelos `parcial`
(D41) y explicación del resultado conversacional.
"""
from pathlib import Path

from orchestrator.agents.base import ComponentAgent

FICHA = Path(__file__).resolve().parents[2] / "components" / "predictor" / "agent" / "capabilities.md"

VARIANTS = [
    "Random Choice", "Arg Max", "Rules Based Random Choice", "Rules Based Arg Max",
]


class PredictorAgent(ComponentAgent):
    name = "predictor"
    capabilities_path = FICHA

    # ---- validación semántica -------------------------------------------------

    def check_params(self, params):
        problems = []
        if "variante" in params and params["variante"] not in VARIANTS:
            problems.append(
                "variante debe ser una de %s" % ", ".join('"%s"' % v for v in VARIANTS)
            )
        if "procesos" in params and int(params["procesos"]) < 1:
            problems.append("procesos debe ser al menos 1")
        if "timeout_segundos" in params and float(params["timeout_segundos"]) <= 0:
            problems.append("timeout_segundos debe ser mayor que 0")
        return problems

    def check_inputs(self, inputs, model_metadata=None):
        """El Predictor rechaza modelos `parcial` (D41); avisarlo antes ahorra
        una validación fallida en el servicio."""
        problems = []
        if "modelo" not in inputs:
            problems.append("la tarea `predictor.generar_log` necesita la entrada `modelo` (declarative.model_package)")
        if "regla" not in inputs:
            problems.append("la tarea `predictor.generar_log` necesita la entrada `regla` (declarative.rules)")
        if model_metadata and model_metadata.get("status") == "parcial":
            problems.append(
                "el modelo está en estado `parcial` y el Predictor no lo acepta (D41): "
                "vuelve a entrenar con más timeout_segundos"
            )
        return problems

    # ---- conversación ---------------------------------------------------------

    def generar_log(self, modelo, regla, params=None, run_id=None,
                    timeout=7200, on_progress=None):
        """Tarea `predictor.generar_log` con la forma conversacional.

        `modelo` y `regla` son referencias. Devuelve el registro final; el log
        generado queda en `record["outputs"]["generado"]`.
        """
        inputs = {"modelo": modelo, "regla": regla}
        return self.run(
            "predictor.generar_log", inputs=inputs, params=params,
            run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explain(self, record):
        if record.get("status") == "exitosa":
            attrs = record.get("attributes") or {}
            if attrs:
                return "Se generaron %s casos con la variante «%s»; cumplen la regla %s (%s%%)." % (
                    attrs.get("casos", "?"), attrs.get("variante", "?"),
                    attrs.get("casos_que_cumplen", "?"),
                    round((attrs.get("proporcion") or 0) * 100),
                )
            return "Log generado."
        error = record.get("error") or {}
        return "La generación no terminó (%s): %s" % (
            record.get("status"), error.get("message", "sin detalle"),
        )
