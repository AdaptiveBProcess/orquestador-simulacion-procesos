"""Invocación del motor de BIMP y lectura de su resultado.

El motor devuelve código 0 aunque falle (archivo inexistente, XML roto, modelo sin
información de simulación, NullPointerException) y puede escribir un CSV con solo la
cabecera. Por eso el éxito se decide inspeccionando el CSV, nunca el código de retorno.
"""
import csv
import os
import shlex

CASE_COLUMN = "caseid"  # columna de caso del CSV que escribe el motor


def build_argv(command, bpmn_path, csv_path):
    """`<command> <bpmn> -csv <csv>`: los mismos argumentos que usaba el código original."""
    return shlex.split(command) + [str(bpmn_path), "-csv", str(csv_path)]


def jar_path(command):
    """Ruta del .jar de un comando `java ... -jar <ruta>`; None si no tiene -jar."""
    parts = shlex.split(command)
    if "-jar" in parts and parts.index("-jar") + 1 < len(parts):
        return parts[parts.index("-jar") + 1]
    return None


def inspect_csv(path):
    """(existe, filas de datos, casos distintos) del CSV de resultado."""
    if not os.path.isfile(str(path)):
        return False, 0, 0
    rows, cases = 0, set()
    with open(str(path), "r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None:
            return True, 0, 0
        index = header.index(CASE_COLUMN) if CASE_COLUMN in header else None
        for row in reader:
            if not row:
                continue
            rows += 1
            if index is not None and index < len(row):
                cases.add(row[index])
    return True, rows, len(cases)
