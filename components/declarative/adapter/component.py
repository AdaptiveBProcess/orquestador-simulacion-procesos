"""Componente Declarative: recibe, valida y explica reglas declarativas.

Tareas:
  declarative.validar_regla      -> convierte el texto de una regla en un artefacto `declarative.rules`
                                    (rules.ini + metadatos), comprobándola contra el log si se entrega.
  declarative.explicar_resultado -> mide cuántos casos de un log generado cumplen la regla y lo explica.
La evaluación vive en `shared/declarative_rules` (Python puro); este componente es su cara conversacional.
"""
import json
from pathlib import Path

from shared.declarative_rules import (
    RuleError, activities_of, compliance_from_csv, describe, load_rules_ini, parse_rule, problems,
    proportion, target_proportion, to_ini,
)
from shared.runtime import ComponentSpec, InputSpec, OutputSpec, ParamSpec, TaskFailure, TaskSpec

from components.declarative.tool import event_log_io as logio


def _columns(ctx):
    return ctx.params["columna_caso"], ctx.params["columna_actividad"], ctx.params["columna_inicio"]


def _pct(value):
    return "%s%%" % ("%.1f" % (value * 100)).rstrip("0").rstrip(".")


# ------------------------------------------------------------------ validar_regla

def _pre_validar(ctx):
    found = []
    rule = None
    variation = ctx.params["variation"]
    if not (variation or "").strip():
        found.append("la variación no puede estar vacía (por ejemplo =1)")
    else:
        try:
            rule = parse_rule(ctx.params["path"], variation)
        except RuleError as exc:
            found.append(str(exc))
    activities = None
    has_log = "log" in ctx.inputs
    if has_log:
        case, task, start = _columns(ctx)
        try:
            log_file = logio.find_log(ctx.inputs["log"]["path"])
            logio.check_columns(log_file, (case, task, start))
            activities = activities_of(log_file, task)
        except (logio.LogError, ValueError, OSError) as exc:
            found.append("log: %s" % exc)
    if rule is not None:
        found.extend(problems(rule, activities))
        if rule.variation_op in ("+", "-") and not has_log:
            found.append("la variación %r es relativa al log original: entrega el log (entrada `log`)" % rule.variation)
    if not (has_log and ctx.inputs["log"]["metadata"].get("log_name")) and not ctx.params["log_name"]:
        found.append("falta el nombre del log: entrega el log (entrada `log`) o el parámetro `log_name`")
    return found


def _validar(ctx):
    try:
        rule = parse_rule(ctx.params["path"], ctx.params["variation"])
    except RuleError as exc:
        raise TaskFailure("invalid_rule", str(exc))
    case, task, start = _columns(ctx)
    stats = original = activities = None
    attributes = {"descripcion": describe(rule), "actividades": list(rule.activities)}
    if "log" in ctx.inputs:
        log_file = logio.find_log(ctx.inputs["log"]["path"])
        stats = compliance_from_csv(log_file, rule, case, task, start)
        original = proportion(stats)
        activities = activities_of(log_file, task)
        ctx.report("en el log original cumplen la regla %d de %d casos (%s)" % (stats.compliant, stats.total, _pct(original)))
        attributes.update({"casos_originales": stats.total, "casos_originales_que_cumplen": stats.compliant,
                           "proporcion_original": round(original, 6)})
    found = problems(rule, activities, original)
    if found:
        raise TaskFailure("invalid_rule", "; ".join(found))
    target = target_proportion(rule, original)
    if target is not None:
        ctx.report("meta: que cumpla la regla el %s de los casos generados" % _pct(target))
        attributes["proporcion_meta"] = round(target, 6)

    out = Path(ctx.output_dir("regla"))
    (out / "rules.ini").write_text(to_ini(rule), encoding="utf-8")
    log_name = (ctx.inputs["log"]["metadata"].get("log_name") if "log" in ctx.inputs else None) or ctx.params["log_name"]
    return {"regla": {
        "log_name": log_name,
        "rule": {"kind": rule.kind, "path": rule.text, "variation": rule.variation},
        "attributes": attributes,
    }}


# ------------------------------------------------------------- explicar_resultado

def _find_rule(ctx):
    found = sorted(Path(ctx.inputs["regla"]["path"]).rglob("*.ini"))
    if len(found) != 1:
        raise RuleError("la regla debe traer exactamente un archivo .ini (hay %d)" % len(found))
    return load_rules_ini(found[0])


def _pre_explicar(ctx):
    found = []
    rule = None
    try:
        rule = _find_rule(ctx)
        found.extend(problems(rule))
    except RuleError as exc:
        found.append(str(exc))
    case, task, start = _columns(ctx)
    for name in ("generado", "log"):
        if name in ctx.inputs:
            try:
                logio.check_columns(logio.find_log(ctx.inputs[name]["path"]), (case, task, start))
            except (logio.LogError, OSError) as exc:
                found.append("%s: %s" % ("log generado" if name == "generado" else "log original", exc))
    if rule is not None and rule.variation_op in ("+", "-") and "log" not in ctx.inputs:
        found.append("la variación %r es relativa al log original: entrega el log (entrada `log`)" % rule.variation)
    if not 0 <= ctx.params["tolerancia"] <= 1:
        found.append("la tolerancia debe estar entre 0 y 1")
    return found


def _goal_met(value, target, tolerance):
    if target is None:
        return None
    return abs(value - target) <= tolerance * target if target > 0 else value == 0


def _explicar(ctx):
    try:
        rule = _find_rule(ctx)
    except RuleError as exc:
        raise TaskFailure("invalid_rule", str(exc))
    case, task, start = _columns(ctx)
    generated = compliance_from_csv(logio.find_log(ctx.inputs["generado"]["path"]), rule, case, task, start)
    original = None
    if "log" in ctx.inputs:
        original = compliance_from_csv(logio.find_log(ctx.inputs["log"]["path"]), rule, case, task, start)
    target = target_proportion(rule, proportion(original) if original else None)
    value = proportion(generated)
    met = _goal_met(value, target, ctx.params["tolerancia"])
    ctx.report("el log generado cumple la regla en %d de %d casos (%s)" % (generated.compliant, generated.total, _pct(value)))

    report = {
        "regla": {"tipo": rule.kind, "texto": rule.text, "variacion": rule.variation, "descripcion": describe(rule)},
        "generado": {"casos": generated.total, "cumplen": generated.compliant, "proporcion": round(value, 6)},
        "original": ({"casos": original.total, "cumplen": original.compliant, "proporcion": round(proportion(original), 6)}
                     if original else None),
        "meta": None if target is None else round(target, 6),
        "tolerancia": ctx.params["tolerancia"],
        "meta_cumplida": met,
    }
    lines = ["Informe de cumplimiento de la regla", "=" * 35, "",
             "Regla:      %s  (%s)" % (rule.text, rule.kind), "En palabras: " + report["regla"]["descripcion"], ""]
    if original:
        lines.append("Log original: %d de %d casos cumplen la regla (%s)" % (original.compliant, original.total, _pct(proportion(original))))
    lines.append("Log generado: %d de %d casos cumplen la regla (%s)" % (generated.compliant, generated.total, _pct(value)))
    if target is not None:
        lines.append("Meta:         %s de los casos (tolerancia del %s sobre la meta)" % (_pct(target), _pct(ctx.params["tolerancia"])))
        lines.append("Resultado:    " + ("la meta se cumple." if met else "la meta NO se cumple: el log generado queda en %s." % _pct(value)))
    else:
        lines.append("Meta:         la regla no define una variación; no hay meta que comprobar.")

    out = Path(ctx.output_dir("informe"))
    (out / "rule_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "rule_report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"informe": {
        "log_name": ctx.inputs["generado"]["metadata"].get("log_name"),
        "rule": ctx.inputs["regla"]["metadata"]["rule"],
        "attributes": {"casos": generated.total, "casos_que_cumplen": generated.compliant,
                       "proporcion": round(value, 6), "meta": report["meta"], "meta_cumplida": met},
    }}


_COLUMN_PARAMS = {
    "columna_caso": ParamSpec(str, "caseid", description="Columna del identificador de caso"),
    "columna_actividad": ParamSpec(str, "task", description="Columna de la actividad"),
    "columna_inicio": ParamSpec(str, "start_timestamp", description="Columna de la marca de tiempo de inicio"),
}

component = ComponentSpec(
    name="declarative",
    max_concurrent=2,
    tasks={
        "validar_regla": TaskSpec(
            name="validar_regla",
            description="Valida una regla declarativa y la entrega como artefacto (rules.ini con sus metadatos).",
            execute=_validar,
            preconditions=_pre_validar,
            inputs={"log": InputSpec("declarative.event_log", required=False)},
            params=dict(_COLUMN_PARAMS, **{
                "path": ParamSpec(str, required=True, description="La regla: `A >> B`, `A >> * >> B`, `A` o `^A`"),
                "variation": ParamSpec(str, "=1", description="Meta: =x (proporción), +x o -x (respecto al log original)"),
                "log_name": ParamSpec(str, None, description="Nombre del log, si no se entrega el log"),
            }),
            outputs={"regla": OutputSpec("declarative.rules", required_files=["rules.ini"])},
        ),
        "explicar_resultado": TaskSpec(
            name="explicar_resultado",
            description="Mide y explica cuántos casos de un log generado cumplen la regla.",
            execute=_explicar,
            preconditions=_pre_explicar,
            inputs={
                "regla": InputSpec("declarative.rules"),
                "generado": InputSpec("declarative.generated_log"),
                "log": InputSpec("declarative.event_log", required=False),
            },
            params=dict(_COLUMN_PARAMS, **{
                "tolerancia": ParamSpec((int, float), 0.05, description="Margen relativo sobre la meta para darla por cumplida"),
            }),
            outputs={"informe": OutputSpec("declarative.rule_report", required_files=["rule_report.json", "rule_report.txt"])},
        ),
    },
)
