# Orquestador (`orchestrator/`)

Subsistema de orquestación y capa conversacional del proyecto `orquestador-simulacion-procesos` (Paso 8).

## Arquitectura interna

- **`orchestrator/agents/`**: lógica de aplicación conversacional:
  - `supervisor.py`: agente Supervisor con bucle de tool calling y coordinación
    de flujos.
  - `providers/`: interfaz y adaptadores intercambiables para proveedores LLM.
- **`orchestrator/clients/`**: adaptadores de integración hacia los servicios:
  - `component.py`: cliente HTTP base (`ComponentClient`) y su error de
    integración.
  - `components/`: clientes especializados por servicio, sin lógica de
    ejecución propia de los componentes.
  - `component_registry.py`: resolución de URL, capacidades y despacho
    (`ComponentClientRegistry`).
- **`components/<nombre>/`**: implementación del servicio, runtime adapter y
  ficha de capacidades propia (`agent/capabilities.md`).
- **`orchestrator/engine/`**:
  - `workflow.py`: motor de flujos DAG genérico (`Workflow`, `FlowNode`, `NodeState`), con validación de grafo (ciclos, duplicados, entradas sin cubrir) y ejecución por rondas.
  - `flows.py`: receta `FLOW_REFERENCE` con el flujo de referencia completo del contrato (§ "Flujo de referencia del primer caso").
- **`orchestrator/tests/`** y **`orchestrator/engine/tests/`**: pruebas
  unitarias y de integración de las capas de aplicación, clientes y flujos.
