## Prueba de Control de Merger en PowerShell

### Iniciar
```
$env:PYTHONPATH = (Get-Location).Path
function dc  { docker compose -f infra/local/docker-compose.yml @args }
function orq { python -m shared.runtime.examples.client @args }
function J   { $input | Out-String | ConvertFrom-Json }

$PD = "http://127.0.0.1:8007"
dc up --build -d declarative
dc ps declarative
orq salud $PD
orq capacidades $PD
```

Registrar el log original y validar la regla de la línea base, sin escribir ningún --rule-kind:

```
dc exec declarative mkdir -p /tmp/in/log /tmp/in/gen
dc cp "baseline_v0\data\0.logs\PurchasingExample\PurchasingExample.csv" declarative:/tmp/in/log/
dc cp "baseline_v0\data\2.hallucination_logs\PurchasingExample\PurchasingExample.csv" declarative:/tmp/in/gen/

$log = dc exec declarative python -m shared.data_access.ingest --type declarative.event_log --log-name PurchasingExample --source /tmp/in/log | J

$v = orq enviar $PD declarative.validar_regla --run $log.run_id --input "log=$($log.run_id):$($log.artifact_id)" --param "path=Send Request for Quotation to Supplier >> Analyze Request for Quotation" --param "variation==1" | J

$v.status; $v.error
$v.progress | ForEach-Object { $_.message }
```

Esperado: exitosa y los mensajes "en el log original cumplen la regla 0 de 608 casos (0%)" y "meta: … 100%". Mirar también el caso de error con una actividad mal escrita:

```
$e = orq enviar $PD declarative.validar_regla --run $log.run_id --input "log=$($log.run_id):$($log.artifact_id)" --param "path=Send Request for Quotation to Supplie >> Analyze Request for Quotation" | J

$e.status; $e.error.message
```

Y el informe sobre el log generado de la línea base (el esperado es 76 de 76):

```
$g = dc exec declarative python -m shared.data_access.ingest --run $log.run_id --type declarative.generated_log --log-name PurchasingExample --variant "Rules Based Random Choice" --rule-kind directly --rule-path "Send Request for Quotation to Supplier >> Analyze Request for Quotation" --rule-variation "=1" --source /tmp/in/gen | J

$x = orq enviar $PD declarative.explicar_resultado --run $log.run_id --input "regla=$($v.outputs.regla.run_id):$($v.outputs.regla.artifact_id)" --input "generado=$($g.run_id):$($g.artifact_id)" --input "log=$($log.run_id):$($log.artifact_id)" | J

$x.status
$inf = $x.outputs.informe
dc exec declarative cat "/data/store/$($inf.run_id)/artifacts/$($inf.artifact_id)/data/rule_report.txt"
```

### Terminal
```
dc down
dc down -v
```
