# Auditoría: límite de ciclo de BIMP y comparación con Prosimos

**Fecha de las pruebas:** 2026-12-16 (UTC)  
**Alcance:** comparar BIMP y Prosimos sobre los mismos artefactos TO-BE y modelo fusionado, y distinguir el límite de ciclo observado de la incidencia histórica de recursos/roles.

## Resumen ejecutivo

El BPMN TO-BE contiene un bucle que se repite en ejecución. En el modelo fusionado, el gateway `node_18bedaf7-161c-4665-ae93-ec06509d2dde` tiene dos salidas: `node_d8f060b0-dbed-4eca-8666-014a4ea71d61` con probabilidad `0` y `node_614c8f4e-856f-4cc0-8fd7-4fb4a13b9d1f` con probabilidad `1.0`.

Con los mismos artefactos y 20 casos, Prosimos detectó y terminó tres casos con bucle infinito, generó sus archivos de salida y emitió avisos. BIMP no terminó esos recorridos: procesó millones de elementos hasta superar su límite interno de 1095 días y no produjo el CSV.

Por tanto, el estado `exitosa` de Prosimos no significa que los 20 casos hayan completado normalmente. La evidencia apunta al bucle y a la diferencia en cómo los motores lo manejan. La incidencia histórica de recursos/roles puede afectar la fidelidad de la simulación, pero no explica directamente este error de ciclo.

## Artefactos y metodología

Ambas pruebas usaron el mismo modelo TO-BE y el mismo modelo fusionado:

- Corrida de entrada: `run_20261216T030208Z_a07f1891`
- BPMN TO-BE: `art_20261216T030559Z_0ef77ab5`
- Modelo fusionado: `art_20261216T030600Z_7da16ce2`
- `total_cases`: 20 en ambos motores.
- `timeout_segundos`: 90 en ambos componentes.

Se enviaron las entradas mediante las APIs locales de los componentes. Las pruebas no modificaron el BPMN ni el JSON fusionado.

## Resultados observados

| Componente | Ejecución | Resultado | Evidencia |
|---|---|---|---|
| BIMP | Corrida `run_20261216T032600Z_87e6f4a1`, tarea `task_20261216T032600Z_91cfe120` | `fallida`, código `cycle_time_exceeded` | El motor devolvió código 0, pero no creó el CSV. El log reporta `Maximum allowed cycle time exceeded, maximum is 1095 days` y `Processed 5485ms elements: 3698209`. |
| Prosimos | Corrida `run_20261216T033000Z_c9d1a2e3`, tarea `task_20261216T033000Z_d44f6f12` | `exitosa`, con avisos | Produjo log y estadísticas, pero `simulation_warnings.txt` dice que detectó bucles infinitos y terminó los casos 8, 15 y 16 en `node_18bedaf7-161c-4665-ae93-ec06509d2dde`. |

Avisos adicionales de Prosimos en esta ejecución:

- `Settle Dispute With Supplier` aparece 3003 veces frente a 20 casos esperados (15015 %).
- El gateway `node_18bedaf7-161c-4665-ae93-ec06509d2dde` y la salida `node_614c8f4e-856f-4cc0-8fd7-4fb4a13b9d1f` aparecen 3000 veces frente a 20 casos (15000 %).
- Prosimos también advierte que varios gateways usan condiciones incompletas. Esos avisos deben revisarse por separado; por sí solos no identifican la causa del límite de BIMP.

## Interpretación

### Diferencia principal: manejo del bucle

En esta prueba, Prosimos detecta el bucle y termina los casos afectados, dejando un aviso y generando los archivos requeridos. BIMP continúa procesando el modelo hasta que el tiempo de ciclo supera su límite interno. Por eso Prosimos puede terminar mientras BIMP falla con `Maximum allowed cycle time exceeded`.

La probabilidad 0/1 del gateway, junto con los avisos y recuentos de Prosimos, es evidencia directa de que la ruta de salida no se está recorriendo como una salida efectiva en esta ejecución. Antes de cambiar probabilidades, hay que confirmar en el BPMN cuál es la semántica prevista de ambas rutas.

### Los motores no ejecutan una representación idéntica

Prosimos recibe el BPMN y el JSON fusionado directamente ([adaptador de Prosimos](../prosimos/adapter/component.py)). BIMP convierte datos del modelo fusionado a anotaciones QBP ([adaptador de BIMP](adapter/component.py), [traductor QBP](tool/bimp_model.py)). En esta traducción:

- Las duraciones de tarea se fijan en 60 segundos por defecto.
- Los parámetros de distribución se copian al formato BIMP; su equivalencia numérica con Prosimos no está verificada.
- Con `exclusive=true`, se conserva un solo recurso asignado por tarea.

Estas diferencias pueden cambiar los tiempos y la utilización de recursos; por eso los resultados de ambos motores no son directamente comparables aunque compartan las entradas.

### Relación con el issue histórico de recursos/roles

El [README del proyecto legacy](../../legacy/DeclarativeProcessSimulation/README.md) menciona que la versión BIMP no se creaba por la diferencia entre logs por recurso de Prosimos y roles esperados por BIMP. Es una incompatibilidad relacionada en términos generales, pero no es el error observado aquí:

- En las pruebas actuales, BIMP sí creó el BPMN preparado `PurchasingExample_bimp_version.bpmn`.
- El artefacto que faltó fue el CSV final, después de que el simulador superara el límite de ciclo.
- El mapeo de recursos puede influir en esperas o tiempos, pero no hay evidencia en esta corrida de que origine el bucle del gateway.

## Conclusiones y acciones recomendadas

1. Corregir en el origen del modelo la probabilidad/ruta del gateway `node_18bedaf7-161c-4665-ae93-ec06509d2dde`, comprobando que exista una salida alcanzable del bucle y que sus probabilidades reflejen la lógica pretendida.
2. Revisar también los avisos de condiciones incompletas de Prosimos y validar que las probabilidades del modelo fusionado sean coherentes con el log y el proceso esperado.
3. Auditar por separado la traducción de recursos/roles y las distribuciones temporales de BIMP; no asumir que sus resultados temporales equivalen a los de Prosimos.
4. Al validar una corrida Prosimos, revisar `simulation_warnings.txt`. Un archivo de salida y estado `exitosa` pueden coexistir con casos terminados por bucle infinito.
5. Repetir ambos motores con el modelo corregido y comparar avisos, casos terminados, eventos por gateway y tiempos. No reintentar sin cambios ni aplicar recortes automáticos, pues podrían alterar el comportamiento medido.

El adaptador BIMP clasifica actualmente esta excepción como `cycle_time_exceeded` y conserva el log y el BPMN preparado como salidas parciales; ver [controles de BIMP](deploy/Controls.md).
