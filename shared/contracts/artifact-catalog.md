# Catálogo de artefactos

Todo lo que un componente consume o produce es un **artefacto** registrado, y se referencia por su identificador, nunca por una ruta. Este catálogo sale de los archivos reales de la línea base (`docs/baseline/BASELINE.md`).

## Vocabulario

- **Proyecto/log:** el proceso de negocio sobre el que se trabaja.
- **Corrida (`run_id`):** una ejecución completa e identificable. Reemplaza a "la última carpeta".
- **Tarea (`task_id`):** una unidad de trabajo de un componente dentro de una corrida. Una corrida tiene varias tareas.
- **Artefacto:** un archivo (o conjunto de archivos) con tipo, corrida, productor y estado.
- **Registro:** el índice que dice qué artefactos existen y dónde están sus bytes.

## Metadatos obligatorios
Los artefactos de tareas fallidas se registran con su estado; no se descartan.
La información a detalle del artefacto se puede encontrar en artifact-metadata.md

## Catálogo inicial

| Tipo | Archivos reales | Productor | Consumidores |
|---|---|---|---|
| `example.note` | `note.txt` | Productor de ejemplo | Consumidor de ejemplo |
| `example.report` | `report.txt` | Consumidor de ejemplo | Informativo |
| `declarative.event_log` | `<log>.csv` y `.csv.gz` | Usuario | Trainer, Simod |
| `declarative.rules` | `rules.ini` (regla y variación) | Usuario / Declarative | Predictor |
| `declarative.embeddings` | `ac_*.emb`, `rl_*.emb` | Trainer | Trainer (caché) |
| `declarative.model_package` | `.h5`, `model_parameters.json`, `<log>_ASIS.csv`, `test_log.csv` | Trainer (completo; **parcial** si timeout/señal/error: solo `event_log.h5` + `OP_*.csv` vacío, sin `parameters/`) | Predictor (rechaza `parcial` con `input_not_ready`, D41) |
| `declarative.optimization_results` | `OP_*.csv` | Trainer | Informativo |
| `declarative.generated_log` | `.csv`, `.csv.gz`, `.xes` | Predictor | Simod (TO-BE) |
| `declarative.prediction_diagnostics` | `SE_*.csv`, `tst_*.csv`, `gen_*_1.csv` | Predictor | Informativo |
| `declarative.simod_config` | `configuration_original.yaml`, `configuration_generated.yaml` | Usuario | Simod |
| `declarative.simulation_model` | `.bpmn`, `.json`, `canonical_model.json`, `configuration.yaml`, `runtimes.json`, `*_iterations_measures.csv` (en `best_result`) | Simod (escenario AS-IS o TO-BE) | Merger, Prosimos, BIMP |
| `declarative.merged_model` | `*_merged.json` | Merger | Prosimos, BIMP |
| `declarative.bimp_model` | `*_bimp_version.bpmn` | BIMP | BIMP |
| `declarative.simulation_result` | `*_prosimos_log.csv`, `*_prosimos_stats.csv`, `simulation_warnings.txt`; `*_bimp_log.csv` | Prosimos, BIMP | Analytics, Chat |
| `declarative.rule_report` | `rule_report.json`, `rule_report.txt` | Declarative | Chat, Analytics |

## Estados de los artefactos y casos parciales

- **`completo`**: todos los archivos requeridos presentes (según `artifact-types.json` + `required_files` de cada `OutputSpec`).
- **`parcial`**: hay archivos, pero faltan algunos requeridos. Casos conocidos:
  - `declarative.model_package` del Trainer: timeout, señal o error de salida → contiene `event_log.h5` (en subcarpeta) y `OP_*.csv` vacío; sin `parameters/` ni `.h5` en raíz (D41). El Predictor lo rechaza con `input_not_ready`.
  - `declarative.simulation_model` TO-BE de Simod: si `best_result` está vacío → se registra `parcial`/`fallido`.
- **`fallido`**: sin archivos o carpeta vacía.
- **Entradas**: el contrato de tarea exige `completo` salvo que `allow_partial=true` y el estado sea `parcial` (hoy solo `declarative.merged_model` en BIMP/Prosimos tiene `allow_partial`).

### Ajuste respecto al borrador del paso 3

`*_bimp_version.bpmn` lo produce el paso "embed simulation" (`bimp_parser.embed_qbp_simulation`), que toma el BPMN TO-BE y el modelo fusionado. Es un paso propio de BIMP, así que ese artefacto pertenece al componente BIMP y no al Merger. El Merger produce solo `declarative.merged_model`.

## Tipos y proyectos nuevos

Cada proyecto agrega sus tipos con su prefijo. Cuando dos proyectos compartan un tipo genérico (por ejemplo, el log de eventos), se promueve a un prefijo común (`core.*`) sin cambiar el contrato.

## Artefactos parciales y precondiciones que el catálogo debe cubrir

- **Parciales:** la carpeta TO-BE de la corrida 1 (con `best_result` vacío) se registra con estado `parcial` o `fallido`.
- **Precondición de Simod:** el log recibido debe tener suficientes casos para que la partición 80/20 deje casos de validación. Con 4 casos falló.
