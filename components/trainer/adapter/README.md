# Adaptador Trainer

Traduce `trainer.entrenar` a los parámetros del entrenamiento original y declara
sus entradas, precondiciones y salidas al runtime compartido.

Recibe un `declarative.event_log` y opcionalmente una caché
`declarative.embeddings`. Ejecuta el entrenamiento en un proceso hijo con límite
de tiempo, valida el paquete antes de publicarlo y devuelve:

- `modelo`: `declarative.model_package`.
- `embeddings`: `declarative.embeddings`.
- `optimizacion`: `declarative.optimization_results`.

Los errores del proceso se convierten en `TaskFailure`; el servicio no depende de
que el código legacy se recupere de sus llamadas a `exit`.
