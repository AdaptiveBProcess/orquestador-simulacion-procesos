# Componente: Trainer

**Propósito:** entrenar un modelo de generación de trazas a partir de un log de eventos.
**Tarea:** `trainer.entrenar`
**Herramienta:** `GenerativeLSTM.model_training.ModelTrainer`, aislado en un proceso hijo.
**Versión del contrato:** v0.

## Entradas
- `log`: `declarative.event_log` con exactamente un archivo `.csv` o `.csv.gz`.
- `embeddings` (opcional): `declarative.embeddings` del mismo `log_name`, con un
  archivo `ac_*.emb` y otro `rl_*.emb`.

Se admiten los encabezados legacy (`Case ID`, `Activity`, `Resource`,
`Start Timestamp`, `Complete Timestamp`) y los normalizados
(`caseid`, `task`, `user`, `start_timestamp`, `end_timestamp`). El adaptador
convierte los encabezados normalizados al formato legacy antes del entrenamiento.
Se usa el mapeo legacy `Case ID -> caseid`, `Activity -> task`,
`lifecycle:transition -> event_type`, `Resource -> user`. Un timestamp por
evento no está habilitado.

## Parámetros (defectos)
- `model_family`: `lstm` (también `gru`, `lstm_cx` y `gru_cx`).
- `opt_method`: `bayesian`; `rand_hpc` requiere SLURM y no se ofrece en esta imagen.
- `max_eval`: 10; `rp_sim`: 0.85; `batch_size`: 32; `norm_method`: `[max, lognorm]`;
  `imp`: 1; `epochs`: 200.
- `n_size`: `[5, 10, 15]`; `l_size`: `[50, 100]`;
  `lstm_act`: `[selu, tanh]`; `dense_act`: `[linear]`; `optim`: `[Nadam]`.
- `timeformat`: `%Y-%m-%dT%H:%M:%S.%f`; `timeout_segundos`: 21600.

## Salidas
- `modelo`: `declarative.model_package`, con un `.h5` y
  `parameters/model_parameters.json`, `parameters/test_log.csv` y
  `parameters/<log_name>_ASIS.csv` (por ejemplo, `PurchasingExample_ASIS.csv`).
- `embeddings`: `declarative.embeddings`, con las matrices `ac_*.emb` y `rl_*.emb`
  reutilizables para el mismo log.
- `optimizacion`: `declarative.optimization_results`, con `OP_*.csv`.

## Validación y comportamiento
- Se rechazan logs sin las columnas requeridas, vacíos, con menos de dos casos o cuyos timestamps no coincidan con el formato timeformat.
- Apagado del servicio (SIGTERM): el proceso hijo se termina de inmediato (3 s + 2 s), la tarea queda `fallida` con código `interrupted` y `retryable=True`; en este caso **no** registra modelo `parcial` (D39).
- El entrenamiento legacy de embeddings requiere al menos 1024 eventos. Para
  logs menores debe entregarse una caché del mismo log.
- El servicio comprueba TensorFlow y el montaje de `legacy/`, ejecuta el
  entrenamiento con límite de tiempo y valida las salidas requeridas. Los
  errores del proceso se devuelven como fallos de tarea, sin detener el servicio.
- Con embeddings compatibles se omite su recálculo; sin caché, el proceso legacy
  los entrena junto con el modelo.

## Despliegue
- Python 3.9.18 y TensorFlow CPU 2.20.0; las dependencias están declaradas en
  `deploy/requirements.txt` y `deploy/constraints.txt`.
- Se instala `support_modules` desde un commit fijo, sin sus dependencias
  transitivas.
- De `legacy/` se toma únicamente `GenerativeLSTM`, excluyendo
  `external_tools/`, `input_files/` y `tests/`. **Parches:** ninguno.
- Una tarea simultánea; CPU y memoria altas. El entrenamiento de línea base
  superó los 15 minutos, por lo que conviene solicitarlo de forma asíncrona.
