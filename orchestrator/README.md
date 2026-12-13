# Orquestador (`orchestrator/`)

Subsistema de orquestación y capa conversacional del proyecto `orquestador-simulacion-procesos` (Paso 8).

## Arquitectura interna

- **`orchestrator/agents/`** (Fases 8.1–8.4):
  - `base.py`: SDK base de agentes (`ComponentAgent`) con gestión de contrato de tarea, IDs y capacidades.
  - `trainer.py`, `predictor.py`, `simod.py`, `merger.py`, `bimp.py`, `prosimos.py`, `declarative.py`: 7 agentes especializados.
  - `registry.py`: manejador de servicios y catálogo (`AgentRegistry`).
  - `llm_provider.py`: proveedor LLM intercambiable (`ScriptedProvider`, `ClaudeProvider`).
  - `supervisor.py`: agente supervisor conversacional con bucle de tool calling.
- **`orchestrator/engine/`** (Fase 8.5):
  - `workflow.py`: motor de flujos DAG genérico (`Workflow`, `FlowNode`, `NodeState`), con validación de grafo (ciclos, duplicados, entradas sin cubrir) y ejecución por rondas.
  - `flows.py`: receta `FLOW_REFERENCE` con el flujo de referencia completo del contrato (§ "Flujo de referencia del primer caso").
- **`orchestrator/tests/`** y **`orchestrator/engine/tests/`**: suite de 90 tests unitarios y de integración (todos verdes, sin red ni dependencias pesadas).
