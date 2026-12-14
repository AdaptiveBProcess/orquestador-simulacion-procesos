# Componente: Predictor

**Propósito:** generar un log de eventos nuevo con el modelo LSTM, guiado por una regla declarativa.
**Tarea:** `predictor.generar_log`
**Herramienta:** el código original de predicción (TensorFlow), en un proceso hijo del servicio.

## Entradas
- `modelo`: `declarative.model_package` (un `.h5` en la raíz y `parameters/` con `model_parameters.json` completo, `test_log.csv` y un `*_ASIS.csv`).
- `regla`: `declarative.rules` (un `.ini`); sus actividades deben existir en el modelo.

## Parámetros (defecto)
- `variante` (`Rules Based Random Choice`; también `Random Choice`, `Arg Max`, `Rules Based Arg Max`).
- `procesos` (4): cada uno carga el modelo; con 8 en 16 GB se agotó la memoria.
- `timeformat` (`%Y-%m-%d %H:%M:%S`) y `timeout_segundos` (7200).

## Salidas
- `generado`: `declarative.generated_log` con `<log>.csv` y `<log>.xes`. `attributes`: `variante`, `procesos`, `model_name`, `casos`, `casos_que_cumplen`, `proporcion`, `meta`, `casos_en_log_de_prueba`.
- `diagnostico` (opcional): `declarative.prediction_diagnostics` con `SE_*`, `tst_*` y `gen_*`.

## Comportamiento
- El número de casos es como máximo el del log de prueba: cada caso es un intento y solo se conserva si cumple la regla.
- Fallos: `killed` (señal; con SIGKILL, casi seguro memoria), `predictor_failed`, `missing_output`, `empty_output`, `timeout`.
- El paquete de modelo se copia a la carpeta de trabajo: el artefacto guardado no se modifica.
- Apagado del servicio (SIGTERM): el proceso hijo se termina de inmediato (3 s + 2 s), la tarea queda `fallida` con código `interrupted` y `retryable=True` (D39).
- **No acepta modelos `parcial`:** si la entrada `modelo` está en estado `parcial`, la validación de entradas la rechaza con `input_not_ready` («la entrada modelo está en estado parcial»), antes de ejecutar nada (D41).

## Despliegue
- **Versión del contrato:** v0.
- **Imagen:** `python:3.9-slim` con las versiones de `deploy/requirements.txt`; corre como root (volumen compartido).
- **Toma de `legacy/`:** `GenerativeLSTM` (sin `external_tools`, `input_files` ni `tests`) y `xes_writer.py`, con los parches P1' (procesos como parámetro) y P2 (criterio de parada con meta 100 %). `traces_evaluation` se sustituye por una capa sobre `shared/declarative_rules`.
- **Variables:** `ORQ_PREDICTOR_LEGACY` (`/opt/legacy`) y `ORQ_PREDICTOR_PYTHON` (el intérprete del hijo; por defecto el del servicio).
- **Recursos:** 1 tarea simultánea; memoria proporcional a `procesos`. Corre como root (volumen compartido, D38). Parada ordenada con D39; rechaza modelos `parcial` (D41).