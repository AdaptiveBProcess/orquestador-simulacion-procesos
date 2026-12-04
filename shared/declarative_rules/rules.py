"""Reglas declarativas: lectura, validación y descripción.

Origen: legacy/DeclarativeProcessSimulation/support_modules/traces_evaluation.py
(`extract_rules`, commit 1090059e09cfd4ff1f5d1c8e4d4e84cde45b821b), reescrito en
Python puro: sin pandas ni networkx. La clasificación de las reglas es la misma.

Formato (`rules.ini`):

    [RULES]
    path = A >> B            sigue directamente      (kind "directly")
    path = A >> * >> B       sigue eventualmente     (kind "eventually")
    path = A                 tarea requerida         (kind "required")
    path = ^A                tarea no permitida      (kind "not_allowed")
    variation = =1           meta de cumplimiento    (=x: proporción x; +x / -x: la del log original más/menos x)
"""
import configparser
import difflib
from collections import namedtuple

KINDS = ("directly", "eventually", "required", "not_allowed")
OPERATORS = ("=", "+", "-")


class RuleError(ValueError):
    """La regla no se puede leer."""


class Rule(namedtuple("Rule", "kind activities variation")):
    """kind: tipo de regla; activities: nombres (sin '*' ni '^'); variation: texto como '=1', o None."""

    __slots__ = ()

    @property
    def text(self):
        """La regla escrita como en `rules.ini`."""
        names = list(self.activities)
        if self.kind == "eventually":
            return " >> * >> ".join(names)
        if self.kind == "not_allowed":
            return "^" + " >> ".join(names)
        return " >> ".join(names)

    @property
    def variation_op(self):
        return self.variation.strip()[0] if self.variation and self.variation.strip() else None

    @property
    def variation_value(self):
        if not self.variation or not self.variation.strip():
            return None
        try:
            return float(self.variation.strip()[1:])
        except ValueError:
            raise RuleError("la variación %r no termina en un número" % self.variation)

    def with_index(self, ac_index):
        """Los nombres de la regla reemplazados por sus índices (lo que usa el Predictor)."""
        return Rule(self.kind, tuple(ac_index[a] if a in ac_index else a for a in self.activities), self.variation)


def parse_rule(path_text, variation_text=None):
    """Interpreta el texto de una regla. Misma clasificación que `extract_rules` del repo original."""
    if not isinstance(path_text, str) or not path_text.strip():
        raise RuleError("la regla está vacía")
    path_text = path_text.strip()
    parts = [x.strip() for x in path_text.split(">>")]
    if "*" in parts:
        kind = "eventually"
    elif "^" in path_text:
        kind = "not_allowed"
    elif ">>" in path_text:
        kind = "directly"
    else:
        kind = "required"
    activities = tuple(x.replace("^", "") for x in parts if x != "*")
    variation = variation_text.strip() if isinstance(variation_text, str) else None
    rule = Rule(kind, activities, variation or None)
    if rule.variation:
        rule.variation_value  # falla aquí, y no más tarde, si la variación no es un número
    return rule


def load_rules_ini(path):
    """Lee un `rules.ini` (sección [RULES], claves `path` y `variation`)."""
    config = configparser.ConfigParser(interpolation=None)
    try:
        leido = config.read(str(path), encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError) as exc:
        raise RuleError("el archivo de reglas no es un .ini válido (%s)" % exc.__class__.__name__)
    if not leido:
        raise RuleError("no se pudo leer el archivo de reglas")
    if "RULES" not in config:
        raise RuleError("el archivo de reglas no tiene la sección [RULES]")
    section = config["RULES"]
    if "path" not in section:
        raise RuleError("el archivo de reglas no tiene la clave `path`")
    return parse_rule(section["path"], section["variation"] if "variation" in section else None)


def to_ini(rule):
    """El contenido de un `rules.ini` para esta regla."""
    lines = ["[RULES]", "path = %s" % rule.text]
    if rule.variation:
        lines.append("variation = %s" % rule.variation)
    return "\n".join(lines) + "\n"


def target_proportion(rule, original_proportion=None):
    """Proporción de casos que deben cumplir la regla, según la variación (None si no hay)."""
    op, value = rule.variation_op, rule.variation_value
    if op is None:
        return None
    if op == "=":
        return value
    if op not in OPERATORS:
        raise RuleError("el operador de variación %r no es válido (use =, + o -)" % op)
    if original_proportion is None:
        raise RuleError("la variación %r necesita la proporción del log original" % rule.variation)
    return original_proportion + value if op == "+" else original_proportion - value


def problems(rule, known_activities=None, original_proportion=None):
    """Lista de problemas (en español) que impiden usar la regla; vacía si es válida."""
    found = []
    names = list(rule.activities)
    if not names or any(not n for n in names):
        found.append("la regla tiene una actividad sin nombre")
    count = len(names)
    if rule.kind == "eventually" and count != 2:
        found.append("una regla `A >> * >> B` necesita exactamente dos actividades (tiene %d)" % count)
    elif rule.kind == "directly" and count < 2:
        found.append("una regla `A >> B` necesita al menos dos actividades")
    elif rule.kind in ("required", "not_allowed") and count != 1:
        found.append("una regla de tarea requerida o no permitida necesita exactamente una actividad (tiene %d)" % count)
    if rule.kind == "directly" and len(set(names)) != count:
        found.append("una actividad repetida en `A >> B` nunca puede cumplirse (no forma un camino simple)")

    if rule.variation:
        if rule.variation_op not in OPERATORS:
            found.append("la variación debe empezar por =, + o - (recibí %r)" % rule.variation_op)
        else:
            try:
                value = rule.variation_value
                if value < 0 or (rule.variation_op == "=" and value > 1):
                    found.append("el valor de la variación %r está fuera de rango (=x pide 0 <= x <= 1; +x y -x, x >= 0)" % rule.variation)
            except RuleError as exc:
                found.append(str(exc))

    if known_activities is not None:
        known = sorted(known_activities)
        for name in names:
            if name and name not in known_activities:
                close = difflib.get_close_matches(name, known, n=1, cutoff=0.6)
                found.append("la actividad %r no existe en el log%s" % (name, " (¿quisiste decir %r?)" % close[0] if close else ""))

    if original_proportion is not None and not found:
        target = target_proportion(rule, original_proportion)
        if target is not None and not 0 <= target <= 1:
            found.append("con esa variación la meta sería %.0f%% de los casos, fuera de 0-100%% (en el log original cumple el %.0f%%)"
                         % (target * 100, original_proportion * 100))
    return found


def _percent(value):
    return ("%.1f" % (value * 100)).rstrip("0").rstrip(".") + "%"


def describe(rule):
    """Explica la regla en lenguaje natural."""
    n = ["«%s»" % a for a in rule.activities]
    if rule.kind == "directly":
        text = "%s debe ir inmediatamente seguida de %s" % (n[0], n[1]) if len(n) == 2 else \
            "las actividades deben ocurrir en este orden, cada una inmediatamente después de la anterior: " + ", ".join(n)
    elif rule.kind == "eventually":
        text = "%s debe ocurrir en algún momento después de %s (no necesariamente de inmediato)" % (n[1], n[0])
    elif rule.kind == "required":
        text = "%s debe aparecer en el caso" % n[0]
    else:
        text = "%s no puede aparecer en el caso" % n[0]
    text = text[0].upper() + text[1:] + "."
    op, value = rule.variation_op, None
    if op in OPERATORS:
        value = rule.variation_value
        if op == "=":
            text += " Se busca que el %s de los casos generados cumpla la regla." % _percent(value)
        elif op == "+":
            text += " Se busca que cumpla la regla %s puntos más de casos que en el log original." % _percent(value)
        else:
            text += " Se busca que cumpla la regla %s puntos menos de casos que en el log original." % _percent(value)
    return text
