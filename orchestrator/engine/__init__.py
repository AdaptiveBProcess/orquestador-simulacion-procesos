"""Motor de flujos (fase 8.5 del paso 8).

Un flujo es un grafo aciclico de nodos con dependencias por artefacto. Cada
nodo ejecuta una tarea de un componente y pasa sus salidas (referencias a
artefactos) como entradas de los nodos que dependen de ellas.

El motor no conoce HTTP ni componentes concretos: recibe una función
ejecutora que despacha una tarea y devuelve su registro final.
"""
from .workflow import FlowNode, Workflow, NodeState

__all__ = ["FlowNode", "Workflow", "NodeState"]
