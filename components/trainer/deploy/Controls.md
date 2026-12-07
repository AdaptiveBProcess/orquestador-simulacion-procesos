## Prueba de Control de Trainer en PowerShell

### Iniciar
```
$env:PYTHONPATH = (Get-Location).Path
function dc  { docker compose -f infra/local/docker-compose.yml @args }
function orq { python -m shared.runtime.examples.client @args }
function J   { $input | Out-String | ConvertFrom-Json }

$TP = "http://127.0.0.1:8009"
dc up --build -d trainer
dc ps trainer
orq salud $TP
orq capacidades $TP
```

Esperado: el build instala TensorFlow y las dependencias de entrenamiento. `ps`
muestra `healthy`; salud responde `"component": "trainer", "status": "ok"`, y
capacidades lista `trainer.entrenar` con `modelo`, `embeddings` y `optimizacion`
como salidas.

Antes de enviar una tarea, comprobar que la imagen quedó bien armada:

```
dc exec trainer python -c "import tensorflow as tf, numpy, pandas; print(tf.__version__, numpy.__version__, pandas.__version__)"

dc exec trainer python -c "import readers.log_reader, utils.support, analyzers.sim_evaluator; print('support_modules OK')"

dc exec trainer ls /opt/legacy/GenerativeLSTM

dc exec trainer python -c "import os; print(os.access('/opt/legacy/GenerativeLSTM/output_files', os.W_OK))"
```

Esperado: `2.20.0 1.26.4 2.2.3`, `support_modules OK` y los archivos del código
GenerativeLSTM, incluyendo `models_spec.ini` y `model_training/`. La última
comprobación imprime `True`.

Preparar el log y, opcionalmente, reutilizar las matrices de embeddings de la línea
base:

```
$logDir = Join-Path (Get-Location) "legacy\DeclarativeProcessSimulation\docs\example"
$embeddingDir = Join-Path (Get-Location) "baseline_v0\data\0.logs\PurchasingExample\embedded_matix"

dc exec trainer mkdir -p /tmp/in/log /tmp/in/embeddings
dc cp (Join-Path $logDir "PurchasingExample.csv") trainer:/tmp/in/log/
dc cp (Join-Path $embeddingDir "ac_PurchasingExample.emb") trainer:/tmp/in/embeddings/
dc cp (Join-Path $embeddingDir "rl_PurchasingExample.emb") trainer:/tmp/in/embeddings/

$log = dc exec trainer python -m shared.data_access.ingest --type declarative.event_log --log-name PurchasingExample --source /tmp/in/log | J

$embeddings = dc exec trainer python -m shared.data_access.ingest --type declarative.embeddings --log-name PurchasingExample --source /tmp/in/embeddings --run $log.run_id --depends-on "$($log.run_id):$($log.artifact_id)" | J
```

Sin caché, el log debe tener al menos 1024 eventos que no sean `Start` o `End`
para que el entrenamiento legacy de embeddings pueda ejecutarse.

Envíar el entrenamiento. Para un control inicial se usa una evaluación, el
parámetro por defecto de línea base es 10 y puede tardar más de 15 minutos.

```
$r = orq enviar $TP trainer.entrenar --run $log.run_id --input "log=$($log.run_id):$($log.artifact_id)" --input "embeddings=$($embeddings.run_id):$($embeddings.artifact_id)" --param max_eval=1 --timeout 21600 | J

$r.status; $r.error
$r.progress | ForEach-Object { $_.message }
```

Esperado: `exitosa`, con mensajes de inicio, progreso mientras se ejecuta y
confirmación de las tres salidas.

Revisar los artefactos:

```
$m = $r.outputs.modelo
$e = $r.outputs.embeddings
$o = $r.outputs.optimizacion

dc exec trainer ls -R "/data/store/$($m.run_id)/artifacts/$($m.artifact_id)/data"
dc exec trainer ls -R "/data/store/$($e.run_id)/artifacts/$($e.artifact_id)/data"
dc exec trainer ls -R "/data/store/$($o.run_id)/artifacts/$($o.artifact_id)/data"
```

Esperado:
- `modelo` contiene un `.h5` en la raíz y `parameters/` con
  `model_parameters.json`, `test_log.csv` y `PurchasingExample_ASIS.csv`, cuyo
  nombre coincide con el `log_name` del artefacto.
- `embeddings` contiene un `ac_*.emb` y un `rl_*.emb`.
- `optimizacion` contiene `OP_*.csv`; ese CSV no debe estar duplicado dentro del
  paquete de modelo.
- Los metadatos de los tres artefactos tienen `log_name: PurchasingExample`.

### Preparar `rules.ini` para los controles posteriores (opcional)

Merger utiliza una regla como entrada y su control la registra desde
`baseline_v0\data\0.logs\PurchasingExample\rules.ini`. Trainer no consume reglas;
este paso registra el mismo archivo como `declarative.rules` para poder
reutilizarlo después con Predictor o Merger.

```
$rulesDir = Join-Path (Get-Location) "baseline_v0\data\0.logs\PurchasingExample"

dc exec trainer mkdir -p /tmp/in/rules
dc cp (Join-Path $rulesDir "rules.ini") trainer:/tmp/in/rules/

$rule = dc exec trainer python -m shared.data_access.ingest --type declarative.rules --log-name PurchasingExample --rule-kind directly --rule-path "Send Request for Quotation to Supplier >> Analyze Request for Quotation" --rule-variation "=1" --source /tmp/in/rules --run $log.run_id --depends-on "$($log.run_id):$($log.artifact_id)" | J

$rule
```

Esperado: una referencia a un artefacto `declarative.rules` en la misma corrida
del log. Puede usarse como entrada `regla` de `predictor.generar_log` o
`merger.fusionar`; no debe añadirse a `trainer.entrenar`.

Comprobar que una familia inválida se rechaza en validación, antes de entrenar:

```
$x = orq enviar $TP trainer.entrenar --run $log.run_id --input "log=$($log.run_id):$($log.artifact_id)" --param model_family=otra | J

$x.status; $x.error.code
```

Esperado: `fallida` e `invalid_param`.

El paquete `$r.outputs.modelo` puede usarse como entrada `modelo` de
`predictor.generar_log`, junto con `$rule` como entrada `regla`. Trainer no define un periodo de parada propio en
Compose: detener el contenedor durante una corrida puede interrumpirla.

### Terminal
```
dc down
dc down -v
```
