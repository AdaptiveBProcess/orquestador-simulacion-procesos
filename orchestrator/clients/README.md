# Clientes de componentes

Este paquete contiene los adaptadores HTTP del orquestador hacia los servicios
desplegados bajo `components/`. No contiene la implementación de sus tareas:
esa lógica permanece en cada componente.

- `component.py`: `ComponentClient` y `ComponentClientError`, que implementan
  el contrato HTTP de tareas, consulta de capacidades y seguimiento de progreso.
- `components/`: un cliente por componente; pueden añadir validación semántica
  y métodos de conveniencia, pero la validación técnica corresponde al servicio.
- `component_registry.py`: `ComponentClientRegistry`, que resuelve nombres de
  componentes, URLs y despacho de tareas.

Los clientes usan HTTP y referencias de artefactos; no importan la lógica
interna de los servicios. Las fichas de capacidades siguen siendo propiedad de
cada servicio y están en `components/<nombre>/agent/capabilities.md`.

Las pruebas unitarias relacionadas están en `orchestrator/tests/`:
`test_component_client.py`, `test_component_clients.py` y
`test_component_registry.py`.
