## Prueba de Control de Merger en PowerShell

### Iniciar
```
$env:PYTHONPATH = (Get-Location).Path
function dc  { docker compose -f infra/local/docker-compose.yml @args }
function orq { python -m shared.runtime.examples.client @args }
function J   { $input | Out-String | ConvertFrom-Json }

$PB = "http://127.0.0.1:8006"
dc up --build -d bimp
dc ps bimp
orq salud $PB
orq capacidades $PB
```

Si dc up --build falla al copiar el .jar, es el .dockerignore. Importante ejecutar el merger antes y después:

```
$rb = orq enviar $PB bimp.simular --run $asis.run_id --input "modelo=$($tobe.run_id):$($tobe.artifact_id)" --input "fusionado=$($m.run_id):$($m.artifact_id)" --timeout 900 | J

$rb.status; $rb.error
$rb.progress | ForEach-Object { $_.message }
$res = $rb.outputs.resultado

dc exec bimp ls "/data/store/$($res.run_id)/artifacts/$($res.artifact_id)/data"
dc exec bimp head -5 "/data/store/$($res.run_id)/artifacts/$($res.artifact_id)/data/PurchasingExample_bimp_log.csv"
```

Esperado: exitosa, el progreso con "simulación terminada: 20 casos", y un CSV con la cabecera caseid,task,start_timestamp,end_timestamp,resource. Para ver qué distribución de llegadas se tradujo en tu modelo real:

```
dc exec bimp cat "/data/store/$($rb.outputs.modelo_bimp.run_id)/artifacts/$($rb.outputs.modelo_bimp.artifact_id)/metadata.json" | Select-String -Context 0,4 "arrival_distribution"
```

Y la prueba que reproduce el defecto del original, para comprobar que ahora se detecta:

```
$rx = orq enviar $PB bimp.simular --run $asis.run_id --input "modelo=$($tobe.run_id):$($tobe.artifact_id)" --input "fusionado=$($m.run_id):$($m.artifact_id)" --param normalizar_distribuciones=false | J

$rx.status; $rx.error.code; $rx.error.message
```

Si el modelo real usa gamma o uniform, esa prueba saldrá exitosa también (el original no fallaba con ellos). Si usa expon o norm, saldrá fallida con missing_output y la causa. Eso mismo dice qué distribución tiene el modelo.