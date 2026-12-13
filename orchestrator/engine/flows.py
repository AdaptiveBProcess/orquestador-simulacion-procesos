"""Receta de flujos de referencia (fase 8.5.2).

Representa el flujo de referencia del contrato como una lista de pasos
estructurados. Cada paso declara:

- service: nombre del componente (ej. "trainer", "predictor", "simod", ...)
- task: nombre de la tarea ("entrenar", "generar_log", "descubrir_asis", ...)
- inputs: diccionario de entradas (claves simbólicas "$clave" o refs directas)
- outputs: diccionario de salidas esperadas (claves simbólicas)
- wait_seconds: tiempo máximo de espera para el nodo
- params: parámetros opcionales de la tarea
- dependes_de: lista opcional de nombres de nodos que deben ejecutarse antes

Esta receta es reutilizable por el motor (8.5.1) y por el Supervisor (8.5.4).
Sigue el flujo de referencia del contrato (§ "Flujo de referencia del primer caso").
El Supervisor solicita antes del primer paso si debe ejecutar Trainer o consumir
un paquete `declarative.model_package` que ya se haya subido.
"""

FLOW_REFERENCE = [
    # 1. Validar y crear la regla declarativa (input externo: log)
    {
        "name": "validar_regla",
        "service": "declarative",
        "task": "declarative.validar_regla",
        "inputs": {"log": "$log"},
        "params": {"path": "$path", "variation": "$variation"},
        "outputs": {"regla": "regla"},
        "wait_seconds": 300,
        "dependes_de": [],
    },
    # 2. Entrenar modelo desde el log (input externo: log)
    {
        "name": "entrenar",
        "service": "trainer",
        "task": "trainer.entrenar",
        "inputs": {"log": "$log"},
        "outputs": {"modelo": "modelo", "embeddings": "embeddings",
                    "optimizacion": "optimizacion"},
        "wait_seconds": 21600 + 120,
        "dependes_de": [],
    },
    # 3. Generar un log nuevo (necesita modelo del Trainer + regla de Declarative)
    {
        "name": "generar",
        "service": "predictor",
        "task": "predictor.generar_log",
        "inputs": {"modelo": "$modelo", "regla": "$regla"},
        "params": {"variante": "Rules Based Random Choice", "procesos": 2},
        "outputs": {"generado": "generado"},
        "wait_seconds": 7200 + 120,
        "dependes_de": ["entrenar", "validar_regla"],
    },
    # 4. Simod: descubrir modelo AS-IS (input externo: log + config_asis)
    {
        "name": "simod_asis",
        "service": "simod",
        "task": "simod.descubrir_asis",
        "inputs": {"log": "$log", "config": "$config_asis"},
        "params": {"timeout_segundos": 3600},
        "outputs": {"modelo": "modelo_asis"},
        "wait_seconds": 3600 + 120,
        "dependes_de": [],
    },
    # 5. Simod: descubrir modelo TO-BE (input: log generado + config_tobe)
    {
        "name": "simod_tobe",
        "service": "simod",
        "task": "simod.descubrir_tobe",
        "inputs": {"log": "$generado", "config": "$config_tobe"},
        "params": {"timeout_segundos": 3600},
        "outputs": {"modelo": "modelo_tobe"},
        "wait_seconds": 3600 + 120,
        "dependes_de": ["generar", "simod_asis"],
    },
    # 6. Merger: fusionar AS-IS y TO-BE (necesita regla)
    {
        "name": "fusionar",
        "service": "merger",
        "task": "merger.fusionar",
        "inputs": {"asis": "$modelo_asis", "tobe": "$modelo_tobe", "regla": "$regla"},
        "outputs": {"fusionado": "fusionado"},
        "wait_seconds": 300,
        "dependes_de": ["simod_tobe", "validar_regla"],
        "decision_point": True,  # <--- 8.6: después de fusionar, preguntar al usuario Prosimos o BIMP
    },
    # 7. Prosimos: simular modelo fusionado (se ejecuta si el usuario elige Prosimos)
    {
        "name": "prosimos",
        "service": "prosimos",
        "task": "prosimos.simular",
        "inputs": {"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
        "params": {"total_cases": 20, "timeout_segundos": 1800},
        "outputs": {"resultado": "resultado_prosimos"},
        "wait_seconds": 1800 + 120,
        "dependes_de": ["fusionar"],
    },
    # 8. BIMP: simular modelo fusionado (se ejecuta si el usuario elige BIMP)
    {
        "name": "bimp",
        "service": "bimp",
        "task": "bimp.simular",
        "inputs": {"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
        "params": {"total_cases": 20, "timeout_segundos": 1800},
        "outputs": {"modelo_bimp": "modelo_bimp", "resultado": "resultado_bimp"},
        "wait_seconds": 1800 + 120,
        "dependes_de": ["fusionar"],
    },
]