Librería de reglas declarativas sobre trazas de eventos, en Python puro (sin pandas, networkx ni TensorFlow). Decisión D1.

- `rules.py`: `parse_rule`, `load_rules_ini`, `to_ini`, `problems` (validación con mensajes en español), `describe`, `target_proportion`.
- `evaluation.py`: `trace_complies` (equivale a `evaluate_condition_list`), `case_complies` (`evaluate_condition`), `compliance` y `compliance_from_csv` (`GenerateStats`).

Origen: `legacy/.../support_modules/traces_evaluation.py` (commit 1090059). Resultado idéntico al original sobre miles de casos aleatorios, incluidos los empates de marcas de tiempo; unas 4-5 veces más rápida.
Tipos de regla: `directly` (`A >> B`), `eventually` (`A >> * >> B`), `required` (`A`), `not_allowed` (`^A`). Variación: `=x` (proporción x), `+x` / `-x` (la del log original más o menos x).
La usan el Predictor (en el mismo proceso) y el componente Declarative.