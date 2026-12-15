"""Cliente Declarative: integración con `declarative.validar_regla` y
`declarative.explicar_resultado` (fase 8.2).

Recibe, valida y explica reglas declarativas (`A >> B`, `^A`, ...). Su ficha
declara dos tareas, no una; `tools()` las expone ambas.
"""
from pathlib import Path

from orchestrator.clients.component import ComponentClient

FICHA = Path(__file__).resolve().parents[3] / "components" / "declarative" / "agent" / "capabilities.md"


class DeclarativeClient(ComponentClient):
    name = "declarative"
    capabilities_path = FICHA

    # ---- validación semántica -------------------------------------------------

    def check_params(self, params):
        """La sintaxis fina de la regla la valida el servicio; aquí solo lo básico."""
        problems = []
        if "path" in params and not str(params["path"]).strip():
            problems.append("la regla (path) no puede estar vacía")
        if "tolerancia" in params and not 0 <= float(params["tolerancia"]) <= 1:
            problems.append("tolerancia debe estar entre 0 y 1 (margen relativo sobre la meta)")
        return problems

    def check_inputs(self, inputs, task="declarative.validar_regla"):
        problems = []
        if task == "declarative.explicar_resultado":
            for name in ("regla", "generado"):
                if name not in inputs:
                    problems.append("la tarea `declarative.explicar_resultado` necesita la entrada `%s`" % name)
        return problems

    # ---- conversación ---------------------------------------------------------

    def validar_regla(self, path, variation="=1", log=None, log_name=None,
                      params=None, run_id=None, timeout=300, on_progress=None):
        """Tarea `declarative.validar_regla`.

        `path` es la regla (por ejemplo `A >> B` o `^A`). Con `log` (referencia)
        se comprueba contra el log; si no, hay que dar `log_name`.
        Devuelve el registro final; la regla publicada queda en
        `record["outputs"]["regla"]`.
        """
        all_params = {"path": path, "variation": variation}
        all_params.update(params or {})
        inputs = {"log": log} if log is not None else {}
        if log_name:
            all_params.setdefault("log_name", log_name)
        return self.run(
            "declarative.validar_regla", inputs=inputs, params=all_params,
            run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explicar_resultado(self, regla, generado, log=None, params=None,
                           run_id=None, timeout=300, on_progress=None):
        """Tarea `declarative.explicar_resultado`.

        No cumplir la meta no es un fallo: la tarea termina `exitosa` con
        `attributes.meta_cumplida: false`. El informe queda en
        `record["outputs"]["informe"]` (rule_report.json y .txt).
        """
        inputs = {"regla": regla, "generado": generado}
        if log is not None:
            inputs["log"] = log
        return self.run(
            "declarative.explicar_resultado", inputs=inputs, params=params,
            run_id=run_id, timeout=timeout, on_progress=on_progress,
        )

    def explain(self, record):
        if record.get("status") == "exitosa":
            attrs = record.get("attributes") or {}
            if "meta_cumplida" in attrs:
                veredicto = "cumple la meta" if attrs["meta_cumplida"] else "NO cumple la meta"
                return "El log generado %s: %s/%s casos (%s%%; meta %s%%)." % (
                    veredicto, attrs.get("casos_que_cumplen", "?"), attrs.get("casos", "?"),
                    round((attrs.get("proporcion") or 0) * 100),
                    round((attrs.get("meta") or 0) * 100),
                )
            if "descripcion" in attrs:
                return "Regla válida: %s" % attrs["descripcion"]
            return "Tarea completada."
        error = record.get("error") or {}
        return "La tarea declarative no terminó (%s): %s" % (
            record.get("status"), error.get("message", "sin detalle"),
        )
