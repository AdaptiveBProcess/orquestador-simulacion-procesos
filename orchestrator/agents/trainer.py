"""Agente del Trainer: cara conversacional de `trainer.entrenar` (fase 8.2).

Aporta lo que la ficha `components/trainer/agent/capabilities.md` declara:
validación semántica de entradas y parámetros antes de hablar con el servicio,
y nombres legibles para el chat. La validación técnica (precondiciones) la hace
el servicio; el agente solo evita viajes inútiles y da mejores mensajes.
"""
from pathlib import Path

from orchestrator.agents.base import ComponentAgent

FICHA = Path(__file__).resolve().parents[2] / "components" / "trainer" / "agent" / "capabilities.md"

MODEL_FAMILIES = ("lstm", "gru", "lstm_cx", "gru_cx")
EMBEDDING_EVENT_COUNT = 1024


class TrainerAgent(ComponentAgent):
    name = "trainer"
    capabilities_path = FICHA

    # ---- validación semántica (antes de llamar al servicio) ------------------

    def check_params(self, params):
        """Lista de problemas legibles; vacía si los parámetros son válidos."""
        problems = []
        if "model_family" in params and params["model_family"] not in MODEL_FAMILIES:
            problems.append(
                "model_family debe ser uno de %s (pediste %r)"
                % (", ".join(MODEL_FAMILIES), params["model_family"])
            )
        if "opt_method" in params and params["opt_method"] != "bayesian":
            problems.append("solo se admite opt_method='bayesian'; rand_hpc requiere SLURM")
        if "max_eval" in params and int(params["max_eval"]) < 1:
            problems.append("max_eval debe ser al menos 1 (cada evaluación bayesiana es un intento)")
        for name in ("batch_size", "epochs", "imp"):
            if name in params and int(params[name]) < 1:
                problems.append("%s debe ser al menos 1" % name)
        if "rp_sim" in params and not 0 <= float(params["rp_sim"]) <= 1:
            problems.append("rp_sim debe estar entre 0 y 1 (umbral para agrupar recursos)")
        if "timeout_segundos" in params and float(params["timeout_segundos"]) <= 0:
            problems.append("timeout_segundos debe ser mayor que 0")
        return problems

    def check_inputs(self, inputs, log_eventos=None):
        """Valida las referencias. `log_eventos` son los metadatos del artefacto
        `log` si el agente los conoce (los aporta el registro en 8.3/8.4)."""
        problems = []
        if "log" not in inputs:
            problems.append("la tarea `trainer.entrenar` necesita la entrada `log` (declarative.event_log)")
        embeddings = inputs.get("embeddings")
        if embeddings and log_eventos and embeddings.get("log_name") != log_eventos.get("log_name"):
            problems.append(
                "la caché de embeddings debe pertenecer al mismo log que la entrada `log` "
                "(log %s vs embeddings %s)" % (log_eventos.get("log_name"), embeddings.get("log_name"))
            )
        if (not embeddings and log_eventos
                and isinstance(log_eventos.get("attributes"), dict)
                and log_eventos["attributes"].get("eventos", EMBEDDING_EVENT_COUNT + 1) < EMBEDDING_EVENT_COUNT):
            problems.append(
                "el log tiene %d eventos y el entrenamiento legacy de embeddings exige al menos %d; "
                "entrena primero una caché `declarative.embeddings` compatible"
                % (log_eventos["attributes"]["eventos"], EMBEDDING_EVENT_COUNT)
            )
        return problems

    # ---- conversación ---------------------------------------------------------

    def entrenar(self, log, embeddings=None, params=None, run_id=None,
                 timeout=21600, on_progress=None):
        """Tarea `trainer.entrenar` con la forma conversacional.

        `log` y `embeddings` son referencias ({run_id, artifact_id}).
        Devuelve el registro final; los artefactos quedan en
        `record["outputs"]`: modelo, embeddings y optimizacion.
        """
        inputs = {"log": log}
        if embeddings is not None:
            inputs["embeddings"] = embeddings
        return self.run(
            "trainer.entrenar", inputs=inputs, params=params,
            run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explain(self, record):
        """Resumen conversacional del registro de la tarea."""
        if record.get("status") == "exitosa":
            attrs = record.get("attributes") or {}
            parts = ["Modelo entrenado (%s)" % attrs.get("model_family", "lstm")]
            if "casos" in attrs:
                parts.append("%s casos y %s eventos del log %s" % (attrs.get("casos"), attrs.get("eventos"), attrs.get("log_name", "")))
            if attrs.get("embeddings_reutilizados"):
                parts.append("se reutilizaron los embeddings existentes")
            parts.append("salidas: modelo, embeddings y resultados de optimización")
            return ". ".join(parts) + "."
        error = record.get("error") or {}
        return "El entrenamiento no terminó (%s): %s" % (
            record.get("status"), error.get("message", "sin detalle"),
        )
