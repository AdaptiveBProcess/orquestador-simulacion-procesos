# Herramienta Trainer

`run_training.py` es el único punto de entrada que importa `legacy/`. Recibe un
spec JSON interno, prepara los parámetros del flujo legacy y llama al constructor
`GenerativeLSTM.model_training.model_trainer.ModelTrainer`.

El adaptador deja el log como CSV sin comprimir en la carpeta de entrada y
convierte los encabezados normalizados del catálogo a los nombres que espera el
lector legacy. Si recibe una caché compatible, copia las dos matrices al directorio
`embedded_matix/` con los nombres que espera `ModelTrainer`; de lo contrario, el
entrenamiento original calcula los embeddings.

La herramienta produce una carpeta de modelo, los dos archivos `.emb` y el CSV
`OP_*.csv` de optimización. El adaptador valida y separa esas salidas antes de
registrarlas como artefactos.
