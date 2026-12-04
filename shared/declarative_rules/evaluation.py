"""Evaluación de reglas declarativas sobre trazas y logs.

Origen: legacy/DeclarativeProcessSimulation/support_modules/traces_evaluation.py
(`evaluate_condition_list`, `evaluate_condition`, `GenerateStats`, commit
1090059e09cfd4ff1f5d1c8e4d4e84cde45b821b), reescrito en Python puro. Las
funciones originales construían un grafo dirigido (networkx) con los pares de
actividades consecutivas de la traza; aquí se usa un diccionario de adyacencia.
Se comprobó que dan el mismo resultado que las originales sobre miles de casos
aleatorios, incluidos los empates de marcas de tiempo.

Comportamiento heredado que se conserva a propósito:
- Con marcas de tiempo repetidas dentro de un caso, el original asigna a los
  eventos empatados el mismo rango (el promedio truncado a entero) y solo enlaza
  eventos de rangos consecutivos; el evento que sigue a un empate puede quedar
  sin enlazar. `case_complies` hace lo mismo.
- Las marcas de tiempo se comparan sin zona horaria (se ignora un sufijo `+hh:mm` o `Z`).
"""
import csv
import gzip
import itertools
import re
from collections import namedtuple

Compliance = namedtuple("Compliance", "compliant total")

_TIMESTAMP = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2})(?:[.,](\d+))?)?")


def proportion(compliance):
    """Proporción de casos que cumplen (0.0 si no hay casos)."""
    return compliance.compliant / float(compliance.total) if compliance.total else 0.0


def parse_timestamp(text):
    """Convierte 'AAAA-MM-DD[ T]HH:MM:SS[.ffffff]' en una clave comparable."""
    match = _TIMESTAMP.match(str(text).strip())
    if not match:
        raise ValueError("marca de tiempo no reconocida: %r" % (text,))
    y, mo, d, h, mi, s, frac = match.groups()
    return (int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(s or 0), int((frac or "0")[:6].ljust(6, "0")))


# ----------------------------------------------------------------- grafo mínimo

def _graph(trace):
    """(nodos, adyacencia) de una traza: una arista por cada par de actividades consecutivas."""
    nodes = set(trace)
    edges = dict((n, set()) for n in nodes)
    for a, b in zip(trace[:-1], trace[1:]):
        edges[a].add(b)
    return nodes, edges


def _graph_from_edges(nodes, pairs):
    edges = dict((n, set()) for n in nodes)
    for a, b in pairs:
        edges[a].add(b)
    return set(nodes), edges


def _reachable(edges, source, target):
    if source == target:
        return True
    seen, pending = {source}, [source]
    while pending:
        for nxt in edges[pending.pop()]:
            if nxt == target:
                return True
            if nxt not in seen:
                seen.add(nxt)
                pending.append(nxt)
    return False


def _is_simple_path(nodes, edges, path):
    if not path:
        return False
    if len(path) == 1:
        return path[0] in nodes
    if not all(p in nodes for p in path) or len(set(path)) != len(path):
        return False
    return all(b in edges[a] for a, b in zip(path[:-1], path[1:]))


def _check(kind, path, nodes, edges):
    if kind == "eventually":
        return path[0] in nodes and path[1] in nodes and _reachable(edges, path[0], path[1])
    if kind == "not_allowed":
        return path[0] not in nodes
    if kind == "directly":
        return _is_simple_path(nodes, edges, list(path))
    if kind == "required":
        return path[0] in nodes
    raise ValueError("tipo de regla desconocido: %r" % (kind,))


# ------------------------------------------------------------------ evaluación

def trace_complies(trace, rule, ac_index=None):
    """¿La traza cumple la regla? Equivale a `evaluate_condition_list` del repo original.

    `trace` es una lista de actividades (nombres, o índices si se pasa `ac_index`, que
    traduce los nombres de la regla a índices como hacía el original).
    """
    path = rule.with_index(ac_index).activities if ac_index else rule.activities
    nodes, edges = _graph(list(trace))
    return _check(rule.kind, path, nodes, edges)


def _ranks(keys):
    """Rango de cada evento por su marca de tiempo: promedio en los empates, truncado a entero."""
    order = sorted(range(len(keys)), key=lambda i: keys[i])
    ranks = [0] * len(keys)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and keys[order[j + 1]] == keys[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = int(((i + 1) + (j + 1)) / 2.0)
        i = j + 1
    return ranks


def case_complies(events, rule):
    """¿El caso cumple la regla? Equivale a `evaluate_condition` del repo original.

    `events` es una lista de (actividad, marca_de_tiempo_comparable).
    """
    events = list(events)
    ranks = _ranks([e[1] for e in events])
    order = sorted(range(len(events)), key=lambda i: ranks[i])
    tasks = [events[i][0] for i in order]
    sorted_ranks = [ranks[i] for i in order]
    if len(set(sorted_ranks)) == len(sorted_ranks):
        pairs = list(zip(tasks[:-1], tasks[1:]))
    else:
        pairs = []
        for r in range(1, len(sorted_ranks)):
            current = [t for t, k in zip(tasks, sorted_ranks) if k == r]
            following = [t for t, k in zip(tasks, sorted_ranks) if k == r + 1]
            pairs += list(itertools.product(current, following))
    nodes, edges = _graph_from_edges(set(tasks), pairs)
    return _check(rule.kind, rule.activities, nodes, edges)


def compliance(cases, rule):
    """Cuántos casos cumplen la regla. Equivale a `GenerateStats.get_stats` del repo original.

    `cases` es un diccionario {id_de_caso: [(actividad, marca_de_tiempo_comparable), ...]}.
    """
    compliant = sum(1 for events in cases.values() if case_complies(events, rule))
    return Compliance(compliant, len(cases))


def _open(path):
    if str(path).endswith(".gz"):
        return gzip.open(str(path), "rt", encoding="utf-8", newline="")
    return open(str(path), "r", encoding="utf-8", newline="")


def read_cases(path, case_column="caseid", task_column="task", start_column="start_timestamp"):
    """Lee un log CSV (o .csv.gz) y devuelve {caso: [(actividad, marca_de_tiempo), ...]}."""
    cases = {}
    with _open(path) as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in (case_column, task_column, start_column) if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError("al log le faltan las columnas: %s" % ", ".join(missing))
        for row in reader:
            cases.setdefault(row[case_column], []).append((row[task_column], parse_timestamp(row[start_column])))
    return cases


def activities_of(path, task_column="task"):
    """Conjunto de actividades de un log CSV."""
    with _open(path) as handle:
        reader = csv.DictReader(handle)
        if task_column not in (reader.fieldnames or []):
            raise ValueError("al log le falta la columna %s" % task_column)
        return set(row[task_column] for row in reader)


def compliance_from_csv(path, rule, case_column="caseid", task_column="task", start_column="start_timestamp"):
    return compliance(read_cases(path, case_column, task_column, start_column), rule)
