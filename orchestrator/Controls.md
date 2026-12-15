# Control manual del flujo orquestado (PowerShell)

Esta guía permite cargar el log y las configuraciones, ejecutar el flujo,
elegir el simulador y copiar las salidas desde la consola. Ejecuta los comandos
desde la raíz `orquestador-simulacion-procesos`.

## Preparación

### 1. Preparar la terminal de control

Abre PowerShell, activa el entorno virtual y define estos ayudantes:

```powershell
$root = (Get-Location).Path
$compose = Join-Path $root "infra\local\docker-compose.yml"
$env:PYTHONPATH = $root
$api = "http://127.0.0.1:8000"

function dc { docker compose -f $compose @args }
function J { $input | Out-String | ConvertFrom-Json }
```

### 2. Iniciar los servicios

En la terminal de control:

```powershell
dc up --build -d declarative predictor simod merger prosimos bimp
dc ps
```

Espera a que esos seis componentes aparezcan como `healthy`. Trainer solo es
necesario si eliges entrenar; puedes iniciarlo entonces:

```powershell
dc up --build -d trainer
```

En otra terminal PowerShell, desde la raíz y con el mismo entorno virtual,
inicia el API:

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -m orchestrator.api.app
```

De vuelta en la terminal de control, comprueba el API:

```powershell
Invoke-RestMethod -Method Get -Uri "$api/health"
Invoke-RestMethod -Method Get -Uri "$api/components" | ConvertTo-Json -Depth 6
```

## Control 1: cargar los archivos de entrada

Los valores iniciales son los archivos de baseline:

```powershell
$logFile = Join-Path $root "baseline_v0\data\0.logs\PurchasingExample\PurchasingExample.csv"
$configAsisFile = Join-Path $root "baseline_v0\data\2.input_logs\PurchasingExample\configuration_original.yaml"
$configTobeFile = Join-Path $root "baseline_v0\data\2.hallucination_logs\PurchasingExample\configuration_generated.yaml"
```

Si usarás otros archivos, cambia esas tres variables. Comprueba que existen:

```powershell
@($logFile, $configAsisFile, $configTobeFile) |
    ForEach-Object { if (-not (Test-Path $_)) { throw "No existe el archivo: $_" } }
```

Copia los archivos al contenedor Declarative y regístralos en el almacén:

```powershell
dc exec -T declarative mkdir -p /tmp/orq_manual/log /tmp/orq_manual/config_asis /tmp/orq_manual/config_tobe
dc cp $logFile declarative:/tmp/orq_manual/log/
dc cp $configAsisFile declarative:/tmp/orq_manual/config_asis/
dc cp $configTobeFile declarative:/tmp/orq_manual/config_tobe/

$log = dc exec -T declarative python -m shared.data_access.ingest --type declarative.event_log --log-name PurchasingExample --source /tmp/orq_manual/log | J
$configAsis = dc exec -T declarative python -m shared.data_access.ingest --type declarative.simod_config --log-name PurchasingExample --scenario AS-IS --source /tmp/orq_manual/config_asis --run $log.run_id | J
$configTobe = dc exec -T declarative python -m shared.data_access.ingest --type declarative.simod_config --log-name PurchasingExample --scenario TO-BE --source /tmp/orq_manual/config_tobe --run $log.run_id | J

@($log, $configAsis, $configTobe) | ConvertTo-Json -Depth 5
```

El primer registro crea el `run_id` de las entradas; las dos configuraciones
quedan asociadas a esa misma corrida. Conserva las tres referencias para el
siguiente control.

## Control 2: enviar el flujo

Genera un `run_id` para esta ejecución y construye las referencias de entrada:

```powershell
$runId = python -c "from shared.data_access.ids import new_id; print(new_id('run'))"
$runId

$externalRefs = @{
    log = @{ run_id = $log.run_id; artifact_id = $log.artifact_id }
    config_asis = @{ run_id = $configAsis.run_id; artifact_id = $configAsis.artifact_id }
    config_tobe = @{ run_id = $configTobe.run_id; artifact_id = $configTobe.artifact_id }
    path = "Send Request for Quotation to Supplier >> Analyze Request for Quotation"
    variation = "=1"
}
$body = @{ run_id = $runId; external_refs = $externalRefs } | ConvertTo-Json -Depth 8
```

Envía el flujo. Esta primera petición valida la receta y debe devolver
inmediatamente el punto de decisión inicial:

```powershell
$run = Invoke-RestMethod -Method Post -Uri "$api/runs" -ContentType "application/json" -Body $body -TimeoutSec 43200
$run.status
$run | ConvertTo-Json -Depth 12
```

El estado esperado es `en_decision` y el nodo pendiente es `seleccionar_modelo`.
El API procesa la petición de forma síncrona hasta esta decisión; todavía no ha
iniciado tareas del flujo.

## Control 3: elegir entrenar o cargar un modelo

### Opción A: entrenar un modelo nuevo

```powershell
$modelDecision = @{
    decision = "entrenar"
    run_id = $runId
} | ConvertTo-Json

$run = Invoke-RestMethod -Method Post -Uri "$api/runs/$runId/decidir" -ContentType "application/json" -Body $modelDecision -TimeoutSec 43200
$run.status
$run | ConvertTo-Json -Depth 12
```

Trainer se ejecuta y, junto con las demás etapas, el flujo avanza hasta
`fusionar`. La respuesta vuelve a quedar en `en_decision` para seleccionar
Prosimos o BIMP.

### Opción B: subir y reutilizar un modelo preentrenado

Indica la carpeta local del paquete. Debe contener un único `.h5` en la raíz y
`parameters\model_parameters.json`, `parameters\test_log.csv` y exactamente un
`parameters\*_ASIS.csv`. El nombre del archivo AS-IS debe corresponder al log,
por ejemplo `PurchasingExample_ASIS.csv`.

```powershell
$modelFolder = (Resolve-Path "C:\ruta\al\paquete_modelo").Path
$modelName = Split-Path $modelFolder -Leaf
$modelStage = "/tmp/orq_manual/model_$runId"
dc exec -T declarative mkdir -p $modelStage
dc cp $modelFolder "declarative:$modelStage/"

$model = dc exec -T declarative python -m shared.data_access.ingest `
    --type declarative.model_package `
    --log-name PurchasingExample `
    --source "$modelStage/$modelName" `
    --run $log.run_id `
    --depends-on "$($log.run_id):$($log.artifact_id)" | J
$model
```

Pasa la referencia del modelo subido para continuar. Esta rama omite
`trainer.entrenar`; Predictor usará el paquete indicado:

```powershell
$modelDecision = @{
    decision = "modelo_preentrenado"
    run_id = $runId
    modelo = @{ run_id = $model.run_id; artifact_id = $model.artifact_id }
} | ConvertTo-Json -Depth 5

$run = Invoke-RestMethod -Method Post -Uri "$api/runs/$runId/decidir" -ContentType "application/json" -Body $modelDecision -TimeoutSec 43200
$run.status
$run | ConvertTo-Json -Depth 12
```

La respuesta debe quedar en `en_decision` en el nodo `fusionar`, lista para
elegir el simulador. Si la referencia no es válida o el artefacto no está
disponible en el almacén compartido, no se podrá usar como paquete de modelo.

## Control 4: consultar tareas activas (opcional)

En otra terminal, pega el mismo `run_id` que se imprimió antes de enviar el flujo
y ejecuta:

```powershell
$root = (Get-Location).Path
$compose = Join-Path $root "infra\local\docker-compose.yml"
$runId = "PEGA_AQUI_EL_RUN_ID"
function dc { docker compose -f $compose @args }
$component = "trainer"
$code = "import json,sys; from shared.data_access import create_store; rows=create_store().listar_tareas(sys.argv[1], component=sys.argv[2], states=['en_cola','en_ejecucion']); print(json.dumps([{'component':r.get('component'),'task':r.get('task'),'task_id':r.get('task_id'),'status':r.get('status')} for r in rows],ensure_ascii=False,indent=2))"
dc exec -T declarative python -c $code $runId $component
```

Usa `declarative`, `trainer`, `predictor`, `simod`, `merger`, `prosimos` o
`bimp` como `$component`. Repite el comando para refrescar el estado. Una lista
vacía indica que no hay tareas activas de ese componente para esta corrida.

## Control 5: elegir Prosimos o BIMP

Cuando `$run.status` sea `en_decision`, elige el simulador y reanuda el mismo
`run_id`:

```powershell
$decision = (Read-Host "Escribe prosimos o bimp").Trim().ToLowerInvariant()
if ($decision -notin @("prosimos", "bimp")) { throw "La decisión debe ser prosimos o bimp" }

$decisionBody = @{ decision = $decision; run_id = $runId } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post -Uri "$api/runs/$runId/decidir" -ContentType "application/json" -Body $decisionBody -TimeoutSec 43200
$run.status
$run | ConvertTo-Json -Depth 12
```

El flujo ejecuta solo el simulador elegido. Revisa el estado de cada nodo:

```powershell
$run.resultados.PSObject.Properties | ForEach-Object {
    "{0}: {1}" -f $_.Name, $_.Value.state
}
```

## Control 6: copiar y revisar los artefactos

Copia los datos de las salidas al equipo local, organizados por nodo y salida:

```powershell
$destination = Join-Path $root "demo_resultados\flujo_orq_trainer\$runId"
New-Item -ItemType Directory -Force -Path $destination | Out-Null
$copied = @()

foreach ($nodeProperty in $run.resultados.PSObject.Properties) {
    $record = $nodeProperty.Value.record
    if ($null -eq $record -or $null -eq $record.outputs) { continue }

    foreach ($outputProperty in $record.outputs.PSObject.Properties) {
        $ref = $outputProperty.Value
        if ($null -eq $ref.artifact_id) { continue }

        $name = ("{0}_{1}" -f $nodeProperty.Name, $outputProperty.Name) -replace '[^A-Za-z0-9_-]+', '_'
        $source = "declarative:/data/store/{0}/artifacts/{1}/data" -f $ref.run_id, $ref.artifact_id
        $target = Join-Path $destination $name
        dc cp $source $target
        if ($LASTEXITCODE -ne 0) { throw "No se pudo copiar $name desde Docker" }
        $copied += $name
    }
}

$copied
Get-ChildItem $destination -Recurse
```

La carpeta `demo_resultados\flujo_orq_trainer\<run_id>\` se crea automáticamente.
Cada subcarpeta contiene los datos de una salida del flujo.

## Atajo: ejecutar el script monitor

Para cargar baseline, ejecutar, preguntar la decisión y copiar los resultados
automáticamente, usa:

```powershell
python scripts/flujo_en_vivo.py
```

Opciones habituales:

```powershell
python scripts/flujo_en_vivo.py --help
python scripts/flujo_en_vivo.py --decision bimp
python scripts/flujo_en_vivo.py --modo-modelo entrenar
python scripts/flujo_en_vivo.py --modo-modelo modelo_preentrenado --modelo-preentrenado "C:\ruta\al\paquete_modelo"
python scripts/flujo_en_vivo.py --sin-color
python scripts/flujo_en_vivo.py --salida "C:\ruta\local"
```

El monitor actualiza el cronómetro en la misma línea y guarda los datos en
`demo_resultados\flujo_orq_trainer\<run_id>\` por defecto.

## Interpretar y cerrar

- `exitosa`: el flujo terminó correctamente y se ejecutó el simulador elegido.
- `fallida` o `parcial`: revisa `resultados` para localizar el nodo y el error.
- Las referencias `run_id:artifact_id` permanecen en el almacén compartido.
- No cierres el API ni los contenedores mientras la petición del flujo está en curso.
- Para detener los servicios usa `dc down`. Evita `dc down -v` si quieres conservar
  los artefactos del almacén compartido.
