# Composición local

Levanta los servicios como contenedores separados que comparten solo un volumen con el almacén de artefactos. Los componentes se comunican por el contrato.

| Servicio | Puerto en tu equipo | Comando dentro del contenedor |
|---|---|---|
| `producer` | `127.0.0.1:8001` | `python -m shared.runtime.examples.producer` |
| `consumer` | `127.0.0.1:8002` | `python -m shared.runtime.examples.consumer` |
| `trainer` | `127.0.0.1:8009` | `python -m components.trainer.adapter.service` |

Los puertos solo escuchan en `127.0.0.1`. Dentro del contenedor, el servicio escucha en `0.0.0.0:8000`.

## Requisitos

Docker con Compose y BuildKit (el valor por defecto en las versiones recientes de Docker Desktop).

## Uso, desde la raíz del repo

```
docker compose -f infra/local/docker-compose.yml up --build -d
docker compose -f infra/local/docker-compose.yml ps
```

`ps` debe mostrar los servicios levantados como `healthy` (la comprobación consulta `/health` cada 5 s). La primera construcción descarga las imágenes y dependencias requeridas.

El cliente se usa desde tu equipo, apuntando al puerto del servicio correspondiente. No hace falta `ORQ_STORE_PATH`: el almacén vive en el volumen. Solo necesita `PYTHONPATH` apuntando a la raíz del repo.

```
python -m shared.runtime.examples.client salud http://127.0.0.1:8001
python -m shared.runtime.examples.client enviar http://127.0.0.1:8001 producer.generar --param text="hola desde un contenedor"
```

Para parar y limpiar:

```
docker compose -f infra/local/docker-compose.yml down        # conserva el almacén
docker compose -f infra/local/docker-compose.yml down -v     # borra también el volumen
```

## Controles

Los controles del servicio Trainer están en
[`components/trainer/deploy/Controls.md`](../../components/trainer/deploy/Controls.md).
Los controles de los servicios de ejemplo siguen en
[`shared/runtime/examples/README.md`](../../shared/runtime/examples/README.md).

## Los siete controles, ahora con contenedores

Se repiten los de `shared/runtime/examples/README.md`, con estas diferencias.

1. **Intercambio por referencia.** Ahora son dos contenedores que solo comparten el volumen: el escenario real del paso 6.
2. **Fallo forzado, 3. salida ausente, 4. precondiciones y 5. límite 1.** Iguales.
6. **Reinicio.** Envía `producer.generar` con `--no-wait --param sleep=60` y mata el contenedor sin avisarle:

   ```
   docker compose -f infra/local/docker-compose.yml kill producer
   docker compose -f infra/local/docker-compose.yml up -d producer
   ```

   Consulta la tarea: `fallida` con `interrupted`. Las tareas anteriores siguen consultables porque el volumen conserva su estado.

   Para ver la parada ordenada, usa `docker compose -f infra/local/docker-compose.yml stop producer` mientras corre una tarea larga: espera a que termine, hasta `ORQ_STOP_GRACE` (30 s por defecto), y si se agota, el contenedor es terminado y la tarea queda `interrupted`.
7. **Sin rutas.** Filtra las respuestas por `/data/store`: no debe haber coincidencias. (Aquí no hay barras invertidas que se dupliquen.)

Para mirar el almacén por dentro:

```
docker compose -f infra/local/docker-compose.yml exec producer ls /data/store
```

## Variables

| Variable | Defecto | Efecto |
|---|---|---|
| `PYTHON_VERSION` | `3.9` | Versión de Python de la imagen. Prueba `3.11` (la de la imagen de Simod) para confirmar que `shared/` funciona en ambas |
| `ORQ_STOP_GRACE` | `30s` | Tiempo que Docker espera antes de terminar el contenedor a la fuerza |
| `ORQ_STORE_BACKEND` | `local` | Backend del almacén: `local` (volumen compartido) o `s3` (S3/MinIO). Requiere `ORQ_S3_BUCKET`, `ORQ_S3_ACCESS_KEY`, `ORQ_S3_SECRET_KEY`, `ORQ_S3_ENDPOINT_URL` (para MinIO), `ORQ_S3_REGION`, `ORQ_S3_PREFIX` |
| `ORQ_S3_ENDPOINT_URL` | *(requerido para s3)* | Endpoint S3/MinIO (p.ej. `http://minio:9000`) |
| `ORQ_S3_BUCKET` | *(requerido para s3)* | Nombre del bucket |
| `ORQ_S3_ACCESS_KEY` / `ORQ_S3_SECRET_KEY` | *(requerido para s3)* | Credenciales S3 |
| `ORQ_S3_REGION` | `us-east-1` | Región S3 |
| `ORQ_S3_PREFIX` | *(vacío)* | Prefijo opcional en las claves S3 |

Ejemplo: `$env:PYTHON_VERSION = "3.11"; docker compose -f infra/local/docker-compose.yml up --build -d`.

Para usar MinIO local en desarrollo:

```
$env:ORQ_STORE_BACKEND = "s3"
$env:ORQ_S3_ENDPOINT_URL = "http://host.docker.internal:9000"
$env:ORQ_S3_BUCKET = "orq-store"
$env:ORQ_S3_ACCESS_KEY = "minioadmin"
$env:ORQ_S3_SECRET_KEY = "minioadmin"
$env:ORQ_S3_REGION = "us-east-1"
docker compose -f infra/local/docker-compose.yml up --build -d
```

## Decisiones de esta composición

- **El almacén es un volumen con nombre, no una carpeta de Windows montada.** `crear_tarea` usa enlaces duros para la creación exclusiva, y un montaje de carpeta de Windows podría no soportarlos.
- **Las imágenes de ejemplo y Trainer corren sin privilegios** (usuario `app`). La carpeta del almacén se crea con ese dueño en la imagen para que el volumen herede los permisos.
- **Cada contexto de construcción se limita a los archivos que necesita la imagen**, mediante su `Dockerfile.dockerignore`: los ejemplos copian `shared/`, y Trainer también copia su componente y el código GenerativeLSTM declarado. Si al construir ves que se envían cientos de MB de contexto, BuildKit no está activo y ese archivo se está ignorando: actívalo con `$env:DOCKER_BUILDKIT = "1"`.
- **Python 3.9 ya no recibe actualizaciones de seguridad.** Aquí sirve para comprobar el mínimo declarado en D15; las imágenes de los componentes reales seguirán el entorno de cada herramienta.

## Parada del entrenamiento

Trainer no configura un `stop_grace_period` específico. Docker aplica su tiempo
de espera por defecto al detenerlo; una tarea que no alcance a terminar puede
quedar `interrupted` al reiniciar el servicio. La duración adecuada para la
parada ordenada del entrenamiento sigue pendiente de decisión.

Las composiciones para otros entornos, cuando haya componentes en máquinas
distintas, vivirán en `infra/`.
