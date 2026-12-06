## Prueba de Control de Predictor en PowerShell

### Iniciar
```
$env:PYTHONPATH = (Get-Location).Path
function dc  { docker compose -f infra/local/docker-compose.yml @args }
function orq { python -m shared.runtime.examples.client @args }
function J   { $input | Out-String | ConvertFrom-Json }

$PP = "http://127.0.0.1:8008"
dc up --build -d predictor
dc ps predictor
orq salud $PP
orq capacidades $PP
```

Esperado: el build tarda varios minutos (descarga TensorFlow). ps muestra healthy. salud responde "component": "predictor", "status": "ok", "running": 0. capacidades lista predictor.generar_log, con diagnostico como salida no obligatoria.

Antes de ejecutar nada, comprueba que la imagen quedó bien armada:

```
dc exec predictor python -c "import tensorflow as tf, numpy, pandas; print(tf.__version__, numpy.__version__, pandas.__version__)"

dc exec predictor python -c "import readers.log_reader, utils.support, analyzers.sim_evaluator; print('support_modules OK')"

dc exec predictor ls /opt/legacy /opt/legacy/support_modules
dc exec predictor grep -c "parms.get('processes')" /opt/legacy/GenerativeLSTM/model_prediction/event_log_predictor.py
```

Esperado: 2.20.0 1.26.4 2.2.3, support_modules OK, en /opt/legacy están GenerativeLSTM y support_modules, y esta última trae __init__.py, traces_evaluation.py y xes_writer.py, el grep imprime 2.

Registra el modelo de la línea base, solo con los cuatro archivos necesarios:

```
$m = Get-ChildItem baseline_v0\data\1.predicton_models\PurchasingExample -Directory | Sort-Object Name | Select-Object -Last 1

dc exec predictor mkdir -p /tmp/in/modelo/parameters
dc cp "$($m.FullName)\PurchasingExample.h5" predictor:/tmp/in/modelo/
dc cp "$($m.FullName)\parameters\model_parameters.json" predictor:/tmp/in/modelo/parameters/
dc cp "$($m.FullName)\parameters\PurchasingExample_ASIS.csv" predictor:/tmp/in/modelo/parameters/
dc cp "$($m.FullName)\parameters\test_log.csv" predictor:/tmp/in/modelo/parameters/

$modelo = dc exec predictor python -m shared.data_access.ingest --type declarative.model_package --log-name PurchasingExample --source /tmp/in/modelo | J

$modelo
```

Validar la regla con Declarative (debe estar levantado en el 8007; si no, dc up -d declarative):

```
$rg = orq enviar http://127.0.0.1:8007 declarative.validar_regla --run $modelo.run_id --param "path=Send Request for Quotation to Supplier >> Analyze Request for Quotation" --param "variation==1" --param log_name=PurchasingExample | J

$rg.status
```

Y lanza la predicción:

```
$r = orq enviar $PP predictor.generar_log --run $modelo.run_id --input "modelo=$($modelo.run_id):$($modelo.artifact_id)" --input "regla=$($rg.outputs.regla.run_id):$($rg.outputs.regla.artifact_id)" --param procesos=2 --timeout 7200 | J

$r.status; $r.error
$r.progress | ForEach-Object { $_.message }
```

Esperado: exitosa, y el progreso con estas líneas:

```
generando con la variante «Rules Based Random Choice» y 2 proceso(s)
la generación sigue en ejecución (30 s)        <- se repite cada 30 s
se generaron N casos (el log de prueba tiene M); cumplen la regla N (100%)
```

Con los datos de PurchasingExample, N debería rondar los 76 que se obtuvieron en la línea base, nunca más que M, y la proporción que cumple la regla debe ser 100 %. Mientras corre, dc top predictor debe mostrar el proceso padre y 2 más del Pool.

Revisar las salidas:

```
$g = $r.outputs.generado
dc exec predictor ls "/data/store/$($g.run_id)/artifacts/$($g.artifact_id)/data"
dc exec predictor cat "/data/store/$($g.run_id)/artifacts/$($g.artifact_id)/metadata.json" | Select-String -Context 0,12 '"attributes"'

dc exec predictor ls -R "/data/store/$($modelo.run_id)/artifacts/$($modelo.artifact_id)/data"
```

Esperado:
- El primer ls muestra PurchasingExample.csv y PurchasingExample.xes.
- Los atributos muestran procesos: 2, proporcion: 1.0, meta: 1.0 y casos igual a casos_que_cumplen.
- El último ls muestra solo PurchasingExample.h5 y parameters/ con tres archivos, sin gen_*, SE_*, tst_* ni traces_generated. Eso confirma que el artefacto del modelo no se ensució.
- El artefacto diagnostico ($r.outputs.diagnostico) trae gen_PurchasingExample_1.csv, tst_PurchasingExample.csv y normalmente SE_*.csv. Este último puede faltar si el cálculo de similitud falla; el original lo silencia.

Una prueba rápida de que las precondiciones explican el error:

```
$x = orq enviar $PP predictor.generar_log --run $modelo.run_id --input "modelo=$($modelo.run_id):$($modelo.artifact_id)" --input "regla=$($rg.outputs.regla.run_id):$($rg.outputs.regla.artifact_id)" --param variante=Otra | J

$x.status; $x.error.code
```

Esperado: fallida y invalid_param, en la etapa validacion, sin ejecutar nada.

Si se quiere encadenar con el resto del flujo, $r.outputs.generado es exactamente la entrada log de simod.descubrir_tobe.

### Terminal
```
dc down
dc down -v
```
