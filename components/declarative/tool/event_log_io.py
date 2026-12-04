"""Localización y comprobación de los logs CSV que recibe el componente Declarative."""
import csv
import gzip
from pathlib import Path


class LogError(Exception):
    """El log recibido no se puede usar."""


def find_log(folder):
    """El archivo de log de una carpeta: exactamente un `.csv`, o si no, exactamente un `.csv.gz`."""
    base = Path(folder)
    for suffix in (".csv", ".csv.gz"):
        found = sorted(p for p in base.rglob("*" + suffix) if p.is_file())
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise LogError("hay varios archivos %s: %s" % (suffix, ", ".join(p.name for p in found)))
    raise LogError("no contiene ningún archivo .csv ni .csv.gz")


def check_columns(path, columns):
    """Comprueba que el log tenga las columnas indicadas."""
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(str(path), "rt", encoding="utf-8", newline="") as handle:
        header = next(csv.reader(handle), [])
    missing = [c for c in columns if c not in header]
    if missing:
        raise LogError("le faltan las columnas %s (tiene: %s)" % (", ".join(missing), ", ".join(header) or "ninguna"))
