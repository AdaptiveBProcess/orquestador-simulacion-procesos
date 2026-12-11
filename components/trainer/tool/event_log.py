"""Localización y validación del log de eventos que recibe Trainer."""
import csv
import gzip
from pathlib import Path


class EventLogError(Exception):
    """El log de eventos recibido no se puede usar."""


LEGACY_COLUMNS = {
    "Case ID": "caseid",
    "Activity": "task",
    "Resource": "user",
    "Start Timestamp": "start_timestamp",
    "Complete Timestamp": "end_timestamp",
}
NORMALIZED_TO_LEGACY = {normalized: legacy for legacy, normalized in LEGACY_COLUMNS.items()}
LEGACY_REQUIRED = tuple(LEGACY_COLUMNS)
NORMALIZED_REQUIRED = tuple(LEGACY_COLUMNS.values())


def find_log(folder):
    """Devuelve el único CSV o CSV comprimido que contiene la carpeta."""
    base = Path(folder)
    found = sorted(
        p for p in base.rglob("*")
        if p.is_file() and (p.name.endswith(".csv") or p.name.endswith(".csv.gz"))
    )
    if len(found) != 1:
        raise EventLogError("el log debe traer exactamente un archivo .csv o .csv.gz (hay %d)" % len(found))
    return found[0]


def inspect_log(path):
    """Comprueba uno de los formatos admitidos y devuelve (eventos, casos, formato)."""
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(str(path), "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = reader.fieldnames or []
        if all(column in headers for column in LEGACY_REQUIRED):
            schema = "legacy"
            columns = LEGACY_REQUIRED
            case_column, activity_column = "Case ID", "Activity"
        elif all(column in headers for column in NORMALIZED_REQUIRED):
            schema = "normalized"
            columns = NORMALIZED_REQUIRED
            case_column, activity_column = "caseid", "task"
        else:
            raise EventLogError(
                "%s no coincide con los encabezados legacy (%s) ni normalizados (%s); "
                "columnas detectadas: %s"
                % (
                    Path(path).name,
                    ", ".join(LEGACY_REQUIRED),
                    ", ".join(NORMALIZED_REQUIRED),
                    ", ".join(headers) or "ninguna",
                )
            )
        cases = set()
        rows = 0
        for line_number, row in enumerate(reader, start=2):
            if any(not (row.get(column) or "").strip() for column in columns):
                raise EventLogError("la fila %d tiene vacía una columna requerida" % line_number)
            if row[activity_column] not in ("Start", "End"):
                rows += 1
                cases.add(row[case_column].strip())
    if rows == 0:
        raise EventLogError("%s no contiene eventos" % Path(path).name)
    return rows, len(cases), schema


def copy_as_csv(source, destination):
    """Copia un CSV, descomprimiéndolo si es necesario."""
    opener = gzip.open if str(source).endswith(".gz") else open
    with opener(str(source), "rb") as src, open(str(destination), "wb") as dst:
        first_chunk = True
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            if first_chunk:
                first_chunk = False
                if chunk.startswith(b"\xef\xbb\xbf"):
                    chunk = chunk[3:]
            dst.write(chunk)


def prepare_for_legacy(source, destination, schema):
    """Descomprime el log y convierte encabezados normalizados al formato legacy."""
    if schema == "legacy":
        copy_as_csv(source, destination)
        return
    if schema != "normalized":
        raise EventLogError("formato de log no admitido: %s" % schema)

    opener = gzip.open if str(source).endswith(".gz") else open
    with opener(str(source), "rt", encoding="utf-8-sig", newline="") as src:
        reader = csv.DictReader(src)
        headers = reader.fieldnames or []
        renamed_headers = [NORMALIZED_TO_LEGACY.get(header, header) for header in headers]
        if len(renamed_headers) != len(set(renamed_headers)):
            raise EventLogError("los encabezados normalizados colisionan al convertir el log")
        with open(str(destination), "w", encoding="utf-8", newline="") as dst:
            writer = csv.DictWriter(dst, fieldnames=renamed_headers)
            writer.writeheader()
            for row in reader:
                renamed = {
                    NORMALIZED_TO_LEGACY.get(header, header): value
                    for header, value in row.items()
                    if header is not None
                }
                writer.writerow(renamed)


def check_timestamps(path, schema, timeformat, max_examples=3):
    """Comprueba que los timestamps del log se leen con `timeformat`, como lo hace el original.

    El original aplica pandas.to_datetime(columna, format=timeformat) a las columnas de
    inicio y fin, sin las filas Start/End. Si no coincide, el entrenamiento falla tarde.
    Devuelve una lista de problemas (vacía si todo coincide).
    """
    if not isinstance(timeformat, str) or not timeformat.strip():
        return ["timeformat debe ser un texto no vacío"]
    try:
        import pandas as pd
    except ImportError:
        return ["no se puede validar timeformat: pandas no está instalado"]
    wanted = ("Activity", "Start Timestamp", "Complete Timestamp")
    rename = {(name if schema == "legacy" else LEGACY_COLUMNS[name]): name for name in wanted}
    try:
        frame = pd.read_csv(str(path), usecols=list(rename), dtype=str, encoding="utf-8-sig")
    except (ValueError, OSError) as exc:
        return ["no se pudieron leer las columnas de tiempo del log: %s" % exc]
    frame = frame.rename(columns=rename)
    frame = frame[~frame["Activity"].isin(["Start", "End"])]
    problems = []
    for column in ("Start Timestamp", "Complete Timestamp"):
        values = frame[column]
        try:
            parsed = pd.to_datetime(values, format=timeformat, errors="coerce")
        except ValueError as exc:
            return ["timeformat no es válido (%s): %s" % (timeformat, exc)]
        bad = values[parsed.isna() & values.notna()]
        if len(bad):
            examples = ", ".join(repr(v) for v in bad.head(max_examples))
            problems.append(
                "%d valor(es) de «%s» no coinciden con timeformat %s (p. ej. %s)"
                % (len(bad), column, timeformat, examples)
            )
    return problems
