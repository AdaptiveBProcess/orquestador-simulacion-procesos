"""Respaldo S3/MinIO para la capa de acceso a datos.

Implementa la interfaz ArtifactStore usando boto3, compatible con:
- AWS S3
- MinIO (on-prem / self-hosted)
- Otros proveedores S3-compatibles (DigitalOcean Spaces, Wasabi, etc.)

Configuración mediante variables de entorno:
- ORQ_S3_ENDPOINT_URL: endpoint del servicio (para MinIO u otros); None para AWS
- ORQ_S3_ACCESS_KEY / ORQ_S3_SECRET_KEY: credenciales
- ORQ_S3_REGION: región (por defecto us-east-1)
- ORQ_S3_BUCKET: nombre del bucket (requerido)
- ORQ_S3_PREFIX: prefijo opcional para todas las claves (por defecto "")
- ORQ_S3_VERIFY_SSL: "false" para desactivar verificación SSL (útil en MinIO local con certificado autofirmado)
- ORQ_S3_ADDRESSING_STYLE: "virtual" o "path" (por defecto "virtual")
"""
import io
import json
import os
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import ClientError

from .errors import (
    ArtifactNotFound,
    BackendUnavailable,
    ConflictError,
    DataAccessError,
    IntegrityError,
    InvalidMetadata,
)
from .ids import is_valid_id, is_valid_ref, new_id, utc_now_iso
from .interface import ArtifactStore
from .inventory import build_inventory, compare_inventory
from .validation import ensure_valid, load_registry


# ---------------------------------------------------------------------------
# Utilidades internas
# ---------------------------------------------------------------------------

def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _env_str(name: str, default: Optional[str] = None) -> Optional[str]:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw


def _make_s3_client():
    """Crea y devuelve un cliente boto3 S3 configurado según variables de entorno."""
    endpoint_url = _env_str("ORQ_S3_ENDPOINT_URL")
    access_key = _env_str("ORQ_S3_ACCESS_KEY")
    secret_key = _env_str("ORQ_S3_SECRET_KEY")
    region = _env_str("ORQ_S3_REGION") or "us-east-1"
    verify_ssl = _env_bool("ORQ_S3_VERIFY_SSL", True)
    addressing_style = _env_str("ORQ_S3_ADDRESSING_STYLE") or "virtual"

    config = BotoConfig(
        s3={"addressing_style": addressing_style},
        retries={"max_attempts": 3, "mode": "standard"},
    )

    session = boto3.session.Session()
    return session.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=region,
        verify=verify_ssl,
        config=config,
    )


def _bucket_name() -> str:
    """Devuelve el nombre del bucket configurado; lanza si no está."""
    bucket = _env_str("ORQ_S3_BUCKET")
    if not bucket:
        raise BackendUnavailable("falta la variable de entorno ORQ_S3_BUCKET")
    return bucket


def _prefix() -> str:
    """Devuelve el prefijo configurado (puede ser vacío)."""
    p = _env_str("ORQ_S3_PREFIX") or ""
    return p.rstrip("/") + "/" if p else ""


def _key(run_id: str, *parts: str) -> str:
    """Construye una clave S3 con el prefijo y run_id."""
    return _prefix() + run_id + "/" + "/".join(parts)


def _artifact_data_prefix(ref: Dict[str, str]) -> str:
    """Prefijo para todos los objetos de un artefacto (data/ + metadata.json)."""
    return _key(ref["run_id"], "artifacts", ref["artifact_id"])


def _task_path(ref: Dict[str, str], task_id: str) -> str:
    """Clave para el registro de una tarea."""
    return _key(ref["run_id"], "tasks", task_id + ".json")


# ---------------------------------------------------------------------------
# Implementación
# ---------------------------------------------------------------------------

class S3ArtifactStore(ArtifactStore):
    """Implementación de ArtifactStore sobre S3/MinIO.

    Disposición en el bucket:
      <prefix><run_id>/artifacts/<artifact_id>/
        data/<...>           contenido del artefacto (mantiene nombres y subcarpetas)
        metadata.json        metadato (publicado al final con put_object)
      <prefix><run_id>/tasks/<task_id>.json
      <prefix><run_id>/work/<task_id>/
        in/<artifact_id>/    materialización de entradas
        out/<nombre>/        salidas preparadas para guardar
    """

    def __init__(self, client=None, registry_path=None):
        """
        Args:
            client: cliente boto3 S3 ya configurado (para tests/inyección).
                    Si es None, se crea uno con _make_s3_client().
            registry_path: ruta al registro de tipos (artifact-types.json).
        """
        self._client = client or _make_s3_client()
        self._bucket = _bucket_name()
        self._registry = load_registry(registry_path)

    # -----------------------------------------------------------------------
    # Métodos internos
    # -----------------------------------------------------------------------

    def _require_id(self, kind: str, value: str):
        if not is_valid_id(kind, value):
            raise InvalidMetadata(["identificador inválido (%s)" % kind])

    def _check_ref(self, ref: Dict[str, str]):
        if not is_valid_ref(ref):
            raise InvalidMetadata(
                ["referencia inválida: debe ser {run_id, artifact_id} con identificadores válidos"]
            )

    def _head_object(self, key: str) -> bool:
        """True si el objeto existe."""
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("404", "NoSuchKey"):
                return False
            raise BackendUnavailable("error comprobando existencia: %s" % exc.__class__.__name__) from exc

    def _get_object_json(self, key: str) -> Dict[str, Any]:
        """Descarga y parsea JSON; lanza ArtifactNotFound si no existe."""
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=key)
            body = resp["Body"].read().decode("utf-8")
            return json.loads(body)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("404", "NoSuchKey"):
                raise ArtifactNotFound("no existe el objeto %s" % key)
            raise BackendUnavailable("error leyendo objeto: %s" % exc.__class__.__name__) from exc
        except (ValueError, UnicodeDecodeError) as exc:
            raise IntegrityError("metadato ilegible en %s" % key, [key]) from exc

    def _put_object(self, key: str, data: bytes, content_type: str = "application/json"):
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
        except ClientError as exc:
            raise BackendUnavailable("error escribiendo objeto: %s" % exc.__class__.__name__) from exc

    def _put_object_atomic(self, key: str, data: Dict[str, Any]):
        """Escribe JSON atómicamente: put_object es atómico en S3 (sobrescribe)."""
        body = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        body += b"\n"
        self._put_object(key, body, "application/json")

    def _delete_prefix(self, prefix: str):
        """Borra todos los objetos bajo un prefijo (paginado)."""
        try:
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    self._client.delete_object(Bucket=self._bucket, Key=obj["Key"])
        except ClientError as exc:
            raise BackendUnavailable("error borrando prefijo: %s" % exc.__class__.__name__) from exc

    def _list_keys(self, prefix: str) -> List[str]:
        """Lista claves bajo un prefijo (paginado)."""
        keys = []
        try:
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    keys.append(obj["Key"])
        except ClientError as exc:
            raise BackendUnavailable("error listando: %s" % exc.__class__.__name__) from exc
        return keys

    def _download_tree(self, prefix: str, dest: Path):
        """Descarga todo el árbol bajo prefix a dest (crea estructura local)."""
        try:
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    key = obj["Key"]
                    if key == prefix:
                        continue  # el "directorio" en sí
                    rel = key[len(prefix):].lstrip("/")
                    if not rel:
                        continue
                    target = dest / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    self._client.download_file(self._bucket, key, str(target))
        except ClientError as exc:
            raise BackendUnavailable("error descargando árbol: %s" % exc.__class__.__name__) from exc

    def _upload_tree(self, src: Path, prefix: str):
        """Sube todo el árbol bajo src a prefix en S3."""
        try:
            for root, _dirs, files in os.walk(str(src)):
                for fname in files:
                    local = Path(root) / fname
                    rel = local.relative_to(src)
                    key = prefix + str(rel).replace("\\", "/")
                    self._client.upload_file(str(local), self._bucket, key)
        except ClientError as exc:
            raise BackendUnavailable("error subiendo árbol: %s" % exc.__class__.__name__) from exc

    def _read_artifact_metadata(self, ref: Dict[str, str]) -> Dict[str, Any]:
        self._check_ref(ref)
        key = _artifact_data_prefix(ref) + "metadata.json"
        return self._get_object_json(key)

    def _artifact_exists(self, ref: Dict[str, str]) -> bool:
        key = _artifact_data_prefix(ref) + "metadata.json"
        return self._head_object(key)

    # -----------------------------------------------------------------------
    # Operaciones de la interfaz
    # -----------------------------------------------------------------------

    def guardar(self, *, run_id, producer, type, status, source_dir=None,
                task_id=None, status_reason=None, log_name=None, scenario=None,
                rule=None, variant=None, depends_on=None, attributes=None):
        self._require_id("run", run_id)
        artifact_id = new_id("art")
        meta = {
            "schema_version": self._registry["schema_version"],
            "artifact_id": artifact_id,
            "run_id": run_id,
            "producer": producer,
            "type": type,
            "status": status,
            "created_at": utc_now_iso(),
            "depends_on": list(depends_on) if depends_on else [],
            "files": [],
        }
        optional = (
            ("task_id", task_id), ("status_reason", status_reason), ("log_name", log_name),
            ("scenario", scenario), ("rule", rule), ("variant", variant),
            ("attributes", attributes),
        )
        for key, value in optional:
            if value is not None:
                meta[key] = value

        # Validación previa (sin exigir archivos aún).
        ensure_valid(meta, self._registry, exists=lambda _: False, check_files=False)
        if source_dir is not None and not Path(source_dir).is_dir():
            raise InvalidMetadata(["la carpeta de origen no existe o no es una carpeta"])

        # Claves base
        prefix = _artifact_data_prefix({"run_id": run_id, "artifact_id": artifact_id})

        # Subir contenido si hay source_dir
        try:
            if source_dir is not None:
                self._upload_tree(Path(source_dir), prefix + "data/")
            else:
                # Crear "data/" vacío: ponemos un placeholder
                self._put_object(prefix + "data/.keep", b"")

            # Calcular inventario sobre lo subido
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_path = Path(tmpdir)
                self._download_tree(prefix + "data/", tmp_path)
                meta["files"] = build_inventory(tmp_path)

            ensure_valid(meta, self._registry)
            self._put_object_atomic(prefix + "metadata.json", meta)

        except Exception:
            # Limpieza en caso de error
            self._delete_prefix(prefix)
            raise

        return {"run_id": run_id, "artifact_id": artifact_id}

    def leer_metadatos(self, ref):
        return self._read_artifact_metadata(ref)

    def listar(self, run_id, *, type=None, status=None, scenario=None, producer=None):
        self._require_id("run", run_id)
        prefix = _key(run_id, "artifacts/")
        keys = self._list_keys(prefix)
        found = []
        for key in keys:
            if not key.endswith("metadata.json"):
                continue
            # extraer artifact_id de la clave
            # prefix = artifacts/<artifact_id>/metadata.json
            parts = key[len(prefix):].split("/")
            if len(parts) != 2 or not is_valid_id("art", parts[0]):
                continue
            artifact_id = parts[0]
            meta = self._get_object_json(key)
            if type is not None and meta.get("type") != type:
                continue
            if status is not None and meta.get("status") != status:
                continue
            if scenario is not None and meta.get("scenario") != scenario:
                continue
            if producer is not None and meta.get("producer") != producer:
                continue
            found.append(meta)
        found.sort(key=lambda m: (m.get("created_at", ""), m.get("artifact_id", "")))
        return found

    def obtener(self, ref, task_id, *, run_id=None, verificar=True):
        self._check_ref(ref)
        self._require_id("task", task_id)
        task_run = run_id or ref["run_id"]
        self._require_id("run", task_run)
        meta = self.leer_metadatos(ref)

        # Descargar a carpeta de trabajo local
        data_prefix = _artifact_data_prefix(ref) + "data/"
        dest = Path(tempfile.gettempdir()) / "orq_work" / task_run / "in" / ref["artifact_id"]
        if dest.exists():
            shutil.rmtree(str(dest))
        dest.parent.mkdir(parents=True, exist_ok=True)

        try:
            if meta.get("files"):
                self._download_tree(data_prefix, dest)
            else:
                dest.mkdir()
        except Exception as exc:
            raise BackendUnavailable("no se pudo materializar el artefacto: %s" % exc.__class__.__name__) from exc

        if verificar:
            problems = compare_inventory(meta.get("files", []), build_inventory(dest))
            if problems:
                shutil.rmtree(str(dest), ignore_errors=True)
                raise IntegrityError(
                    "el artefacto %s no coincide con su inventario" % ref["artifact_id"], problems
                )

        return {"path": str(dest), "metadata": meta}

    def cambiar_estado(self, ref, status, status_reason=None):
        meta = self.leer_metadatos(ref)
        meta["status"] = status
        if status_reason is None:
            meta.pop("status_reason", None)
        else:
            meta["status_reason"] = status_reason
        ensure_valid(meta, self._registry)
        prefix = _artifact_data_prefix(ref)
        self._put_object_atomic(prefix + "metadata.json", meta)
        return meta

    # -----------------------------------------------------------------------
    # Carpeta de trabajo (temporal local + sync opcional a S3)
    # -----------------------------------------------------------------------

    def _work_base(self, run_id, task_id) -> Path:
        """Carpeta de trabajo local persistente para la tarea."""
        return Path(tempfile.gettempdir()) / "orq_work" / run_id / "work" / task_id

    def carpeta_trabajo(self, run_id, task_id):
        self._require_id("run", run_id)
        self._require_id("task", task_id)
        work = self._work_base(run_id, task_id)
        try:
            (work / "in").mkdir(parents=True, exist_ok=True)
            (work / "out").mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BackendUnavailable("no se pudo crear la carpeta de trabajo: %s" % exc.__class__.__name__) from exc
        return str(work)

    def eliminar_trabajo(self, run_id, task_id):
        self._require_id("run", run_id)
        self._require_id("task", task_id)
        work = self._work_base(run_id, task_id)
        try:
            if work.exists():
                shutil.rmtree(str(work))
        except OSError as exc:
            raise BackendUnavailable("no se pudo borrar la carpeta de trabajo: %s" % exc.__class__.__name__) from exc

    # -----------------------------------------------------------------------
    # Registro de tareas (en S3)
    # -----------------------------------------------------------------------

    def _task_key(self, run_id: str, task_id: str) -> str:
        return _key(run_id, "tasks", task_id + ".json")

    def crear_tarea(self, run_id, task_id, record):
        self._require_id("run", run_id)
        self._require_id("task", task_id)
        key = self._task_key(run_id, task_id)
        # En S3 no hay creación exclusiva atómica nativa; usamos put_object con condición
        # If-None-Match: *  -> falla si ya existe
        try:
            body = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
            body += b"\n"
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=body,
                ContentType="application/json",
                IfNoneMatch="*",  # creación exclusiva
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "PreconditionFailed":
                raise ConflictError("la tarea %s ya existe" % task_id) from exc
            raise BackendUnavailable("no se pudo crear la tarea: %s" % exc.__class__.__name__) from exc

    def leer_tarea(self, task_id, run_id=None):
        self._require_id("task", task_id)
        if run_id is not None:
            self._require_id("run", run_id)
            key = self._task_key(run_id, task_id)
            try:
                return self._get_object_json(key)
            except ArtifactNotFound:
                return None
        else:
            # Buscar en todas las corridas
            runs_prefix = _prefix()
            run_ids = set()
            try:
                paginator = self._client.get_paginator("list_objects_v2")
                for page in paginator.paginate(Bucket=self._bucket, Prefix=runs_prefix, Delimiter="/"):
                    for prefix in page.get("CommonPrefixes", []):
                        run_id = prefix["Prefix"][len(runs_prefix):].rstrip("/")
                        if is_valid_id("run", run_id):
                            run_ids.add(run_id)
            except ClientError as exc:
                raise BackendUnavailable("no se pudo listar corridas: %s" % exc.__class__.__name__) from exc

            for run in sorted(run_ids):
                try:
                    return self._get_object_json(self._task_key(run, task_id))
                except ArtifactNotFound:
                    continue
            return None

    def actualizar_tarea(self, record):
        run_id, task_id = record.get("run_id"), record.get("task_id")
        self._require_id("run", run_id)
        self._require_id("task", task_id)
        key = self._task_key(run_id, task_id)
        try:
            self._get_object_json(key)  # verifica que existe
        except ArtifactNotFound:
            raise ArtifactNotFound("no existe la tarea %s" % task_id)
        body = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        body += b"\n"
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=body,
                ContentType="application/json",
            )
        except ClientError as exc:
            raise BackendUnavailable("no se pudo actualizar la tarea: %s" % exc.__class__.__name__) from exc

    def listar_tareas(self, run_id=None, *, component=None, states=None):
        if run_id is not None:
            self._require_id("run", run_id)
            runs = [run_id]
        else:
            runs_prefix = _prefix()
            runs = []
            try:
                paginator = self._client.get_paginator("list_objects_v2")
                for page in paginator.paginate(Bucket=self._bucket, Prefix=runs_prefix, Delimiter="/"):
                    for prefix in page.get("CommonPrefixes", []):
                        r = prefix["Prefix"][len(runs_prefix):].rstrip("/")
                        if is_valid_id("run", r):
                            runs.append(r)
            except ClientError as exc:
                raise BackendUnavailable("no se pudo listar corridas: %s" % exc.__class__.__name__) from exc
            runs.sort()

        found = []
        for run in runs:
            prefix = _key(run, "tasks/")
            keys = self._list_keys(prefix)
            for key in keys:
                if not key.endswith(".json"):
                    continue
                record = self._get_object_json(key)
                if component is not None and record.get("component") != component:
                    continue
                if states is not None and record.get("status") not in states:
                    continue
                found.append(record)
        found.sort(key=lambda r: (r.get("created_at", ""), r.get("task_id", "")))
        return found