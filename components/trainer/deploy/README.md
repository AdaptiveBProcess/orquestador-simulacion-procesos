# Despliegue de Trainer

La imagen se construye desde la raíz del repositorio con este directorio como
definición de despliegue. Usa Python 3.9.18, TensorFlow CPU 2.20.0 y las
dependencias fijadas en `requirements.txt`/`constraints.txt`. El paquete externo
`support_modules` se instala desde el commit fijado en el Dockerfile, sin
reinstalar sus dependencias transitivas.

Se copia únicamente `GenerativeLSTM`; `assemble_legacy.py` excluye `input_files`,
`external_tools`, `tests` y archivos generados. No se parchea el código legacy.
La imagen corre como el usuario sin privilegios `app` (UID 10001, como los
servicios de ejemplo), expone el servicio del componente en el puerto 8000 y usa
`/data/store` como almacén local compartido. También crea como escribible para
`app` `GenerativeLSTM/output_files`, que el callback original usa para guardar
los tiempos de entrenamiento.

Variables opcionales:

- `ORQ_TRAINER_LEGACY`: ubicación del código preparado (por defecto `/opt/legacy`).
- `ORQ_TRAINER_PYTHON`: intérprete del proceso de entrenamiento (por defecto el
  del servicio).
- `ORQ_STORE_PATH`: respaldo local de artefactos (por defecto `/data/store`).

## Permisos del almacén compartido

El Trainer corre como `app` (UID 10001); Simod, Prosimos, Merger, BIMP, Declarative y Predictor corren hoy como root. En un volumen compartido, las carpetas de una corrida creadas por un componente root no son escribibles por el Trainer. `scripts/demo_full_pipeline.py` lo resuelve con `chown -R 10001:10001 /data/store/<corrida>` desde el contenedor `declarative`, justo antes de lanzar la tarea de entrenamiento. Cualquier otro cliente que use el Trainer tiene que hacer lo mismo, o esperar a que se defina un usuario común en todas las imágenes (ver "Permisos en las imágenes Docker" en `docs/decisions.md`).
