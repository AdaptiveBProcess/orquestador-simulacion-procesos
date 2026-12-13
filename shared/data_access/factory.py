"""Factoría para crear la implementación de ArtifactStore según configuración."""
import os
from .interface import ArtifactStore
from .local_disk import LocalDiskStore


ENV_BACKEND = "ORQ_STORE_BACKEND"
ENV_ROOT = "ORQ_STORE_PATH"


def create_store(backend: str = None, **kwargs) -> ArtifactStore:
    """
    Crea una instancia de ArtifactStore según el backend solicitado.

    Backends soportados:
    - "local" (por defecto): LocalDiskStore, usa disco local / volumen compartido.
    - "s3": S3ArtifactStore, usa boto3 contra S3/MinIO (requiere ORQ_S3_BUCKET).

    El backend también se puede especificar con la variable de entorno ORQ_STORE_BACKEND.
    """
    chosen = (backend or os.environ.get(ENV_BACKEND) or "local").lower()
    if chosen == "local":
        root = kwargs.get("root") or os.environ.get(ENV_ROOT)
        return LocalDiskStore(root=root, registry_path=kwargs.get("registry_path"))
    if chosen == "s3":
        # Import condicional para no requerir boto3 si no se usa
        from .s3_store import S3ArtifactStore
        return S3ArtifactStore(
            client=kwargs.get("client"),
            registry_path=kwargs.get("registry_path"),
        )
    raise ValueError("backend de almacén no soportado: %s (use 'local' o 's3')" % chosen)