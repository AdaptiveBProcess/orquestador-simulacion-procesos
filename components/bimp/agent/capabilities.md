# Componente: BIMP

**Propósito:** simular el modelo TO-BE fusionado con el motor de BIMP (QBP Simulator).
**Tarea:** `bimp.simular`
**Herramienta:** `java -jar qbp-simulator-engine.jar <bpmn> -csv <csv>`, como subproceso dentro del contenedor.

## Entradas
- `modelo`: `declarative.simulation_model` del escenario TO-BE (un solo `.bpmn`).
- `fusionado`: `declarative.merged_model` (un solo `.json`).

## Parámetros (defecto)
- `total_cases` (20): casos a simular. El original dejaba 0, que no simula nada.
- `exclusive` (true): un solo recurso por tarea, como el original; hace la simulación menos realista.
- `normalizar_distribuciones` (true): traduce los nombres de distribución de Prosimos a los de BIMP.
- `timeout_segundos` (1800) y `conservar_parcial` (true).

## Pasos
1. Incrusta la información de simulación en el BPMN (`<modelo>_bimp_version.bpmn`).
2. Ejecuta el motor (`<modelo>_bimp_log.csv`).

## Salidas
- `modelo_bimp`: `declarative.bimp_model`. `attributes` registra `exclusive` y la distribución de llegadas leída y escrita.
- `resultado`: `declarative.simulation_result`. `attributes` lleva `tool`, `model_name`, `total_cases`, `cases_simulated` y `rows`.

## Verificación del éxito
El motor devuelve código 0 aunque falle. El éxito se decide por el CSV: sin CSV, `missing_output`; solo cabecera, `empty_output`. Código distinto de 0: `bimp_failed`. Tiempo límite: `timeout`. Error al preparar el BPMN: `embed_failed`.
- Si el log informa `Maximum allowed cycle time exceeded`, la tarea queda como `cycle_time_exceeded` y conserva `bimp.log` y el BPMN preparado como salidas parciales. El adaptador no recorta ciclos ni cambia parámetros automáticamente porque eso alteraría el modelo.
- Apagado del servicio (SIGTERM): el proceso hijo se termina de inmediato (3 s + 2 s), la tarea queda `fallida` con código `interrupted` y `retryable=True` (D39).

## Límites conocidos
- Los parámetros de las distribuciones se copian como en el original; su equivalencia numérica con Prosimos no está verificada.
- Las duraciones de las tareas son fijas (60 s), como en el original.

## Despliegue
- **Versión del contrato:** v0.
- **Imagen:** `eclipse-temurin:8-jdk-jammy` con Python 3 instalado. Exige Java 8: con Java 21 el motor falla por falta de JAXB.
- **Toma de `legacy/`:** solo `external_tools/bimp/qbp-simulator-engine.jar`, y la función de preparación del BPMN, copiada.
- **Variable:** `ORQ_BIMP_COMMAND` (por defecto `java -Djava.awt.headless=true -jar /opt/bimp/qbp-simulator-engine.jar`).
- **Recursos:** 1 tarea simultánea. Corre como root (volumen compartido, D38). Parada ordenada con D39.