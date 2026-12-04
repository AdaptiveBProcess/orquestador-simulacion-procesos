# Componente: Declarative

**Propósito:** recibir, validar y explicar reglas declarativas. Es la cara conversacional de `shared/declarative_rules`.

## Tarea `declarative.validar_regla`
- **Entradas:** `log` (`declarative.event_log`, opcional).
- **Parámetros:** `path` (obligatorio: `A >> B`, `A >> * >> B`, `A` o `^A`), `variation` (`=1`), `log_name` (si no se entrega el log), `columna_caso`, `columna_actividad`, `columna_inicio`.
- **Salida:** `regla` (`declarative.rules`): `rules.ini` y metadatos de regla. `attributes` lleva la descripción en español, las actividades y, si hay log, los casos originales que cumplen y la meta.
- **Precondiciones:** regla bien formada; variación válida; con log, las actividades existen (con sugerencia) y las columnas están; la variación `+x`/`-x` exige el log; la meta debe quedar entre 0 y 100 %.

## Tarea `declarative.explicar_resultado`
- **Entradas:** `regla` (`declarative.rules`), `generado` (`declarative.generated_log`), `log` (`declarative.event_log`, opcional).
- **Parámetros:** `tolerancia` (0.05, margen relativo sobre la meta), y las tres columnas.
- **Salida:** `informe` (`declarative.rule_report`): `rule_report.json` y `rule_report.txt`. `attributes`: `casos`, `casos_que_cumplen`, `proporcion`, `meta`, `meta_cumplida`.
- **No cumplir la meta no es un fallo:** la tarea termina `exitosa` con `meta_cumplida: false`.

## Despliegue
- **Versión del contrato:** v0.
- **Imagen:** `python:3.11-slim`, sin dependencias. Corre como root (volumen compartido).
- **Toma de `legacy/`:** nada en tiempo de ejecución; la lógica está reescrita y verificada contra el original.