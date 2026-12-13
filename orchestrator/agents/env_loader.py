"""Carga de variables de entorno desde archivos .env (fase 8.4 - proveedor LLM).

Solo biblioteca estándar. Busca archivos .env en ubicaciones conocidas del
repositorio (`infra/local/.env` y `.env` en la raíz del proyecto) y los carga
en `os.environ` **sin sobrescribir** variables que ya existan (las del entorno
siempre ganan sobre el archivo).

Formato soportado (el mismo de los .env de infra/local):
- Comentarios con `#`.
- Clave=Valor, con o sin comillas simples/dobles.
- Líneas en blanco ignoradas.
"""
import os
from pathlib import Path

# Rutas candidatas relativas a la raíz del repositorio (subiendo desde este
# archivo: orchestrator/agents/ -> raíz).
_RUTAS_ENV = ("infra/local/.env", ".env")


def find_env_file(start_dir=None):
    """Devuelve la ruta del primer .env encontrado, o None.

    Se busca desde la raíz del repositorio (detectada por la ubicación de
    este archivo). Si se da `start_dir`, también se busca allí.
    """
    raiz = Path(__file__).resolve().parents[2]  # orchestrator/agents/env_loader.py -> raíz
    candidates = []
    if start_dir:
        candidates.append(Path(start_dir) / ".env")
    for rel in _RUTAS_ENV:
        candidates.append(raiz / rel)
    for path in candidates:
        if path.is_file():
            return path
    return None


def parse_env_file(path):
    """Parsea un archivo .env y devuelve {clave: valor}.

    No lanza error si el archivo no existe (devuelve {}). Ignora líneas
    malformadas en lugar de fallar: un .env parcial no debe tumbar el proceso.
    """
    result = {}
    path = Path(path)
    if not path.is_file():
        return result
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return result
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        # Quitar comillas envolventes si las hay.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            result[key] = value
    return result


def load_env(start_dir=None, override=False):
    """Carga el primer .env encontrado en `os.environ`.

    - `override=False` (por defecto): las variables ya presentes en el
      entorno NO se sobrescriben.
    - Devuelve la ruta cargada (o None si no se encontró .env).
    """
    path = find_env_file(start_dir)
    if path is None:
        return None
    for key, value in parse_env_file(path).items():
        if override or key not in os.environ:
            os.environ[key] = value
    return path


def get_env(key, default=None, start_dir=None):
    """Conveniencia: garantiza la carga del .env y devuelve la variable.

    Úsalo en lugar de `os.environ.get(key)` para cualquier configuración que
    viva en el .env del repositorio (ej. NVIDIA_API_KEY, ORQ_S3_*).
    """
    load_env(start_dir)
    return os.environ.get(key, default)
