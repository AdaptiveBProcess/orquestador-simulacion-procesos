"""Registro de agentes: el "manejador de servicios" del diagrama (fase 8.3).

Localiza los agentes de componente por nombre, les asigna su URL y expone:

- `AgentRegistry.get(nombre)` -> agente listo para usar.
- `AgentRegistry.available()` -> qué servicios responden `/health` ahora mismo.
- `AgentRegistry.tools()` -> catálogo unificado de tareas de todos los agentes
  vivos, en forma de herramientas ("tools") para el supervisor LLM (8.4).
- `AgentRegistry.call(task, inputs=..., params=...)` -> despacha cualquier
  tarea `component.tarea` al agente que le corresponda.

Las URLs por defecto son las de la composición local (`infra/local/
docker-compose.yml`): un servicio por componente en los puertos 8001-8009.
El registro no mantiene estado de las corridas: eso es del supervisor y del
motor de flujos (8.4/8.5).
"""
from pathlib import Path

from orchestrator.agents.base import AgentError
from orchestrator.agents.bimp import BimpAgent
from orchestrator.agents.declarative import DeclarativeAgent
from orchestrator.agents.merger import MergerAgent
from orchestrator.agents.predictor import PredictorAgent
from orchestrator.agents.prosimos import ProsimosAgent
from orchestrator.agents.simod import SimodAgent
from orchestrator.agents.trainer import TrainerAgent

# Puertos de la composición local (infra/local/docker-compose.yml):
# 8001-8002 son los servicios de ejemplo (producer/consumer), sin agente.
DEFAULT_URLS = {
    "simod": "http://127.0.0.1:8003",
    "prosimos": "http://127.0.0.1:8004",
    "merger": "http://127.0.0.1:8005",
    "bimp": "http://127.0.0.1:8006",
    "declarative": "http://127.0.0.1:8007",
    "predictor": "http://127.0.0.1:8008",
    "trainer": "http://127.0.0.1:8009",
}

AGENT_CLASSES = {
    "simod": SimodAgent,
    "prosimos": ProsimosAgent,
    "merger": MergerAgent,
    "bimp": BimpAgent,
    "declarative": DeclarativeAgent,
    "predictor": PredictorAgent,
    "trainer": TrainerAgent,
}


class AgentRegistry(object):
    """Catálogo de agentes de componente.

    Uso:

        registry = AgentRegistry()                      # URLs por defecto
        registry = AgentRegistry({"trainer": "http://host:8009"})

        agente = registry.get("trainer")                # TrainerAgent
        registry.available()                            # {"trainer": {...}, ...}
        registro = registry.call("predictor.generar_log", inputs={...})
        tools = registry.tools()                        # para el supervisor LLM
    """

    def __init__(self, urls=None):
        self._urls = dict(DEFAULT_URLS)
        if urls:
            unknown = set(urls) - set(AGENT_CLASSES)
            if unknown:
                raise AgentError(
                    "unknown_component",
                    "no hay agente para: %s (componentes conocidos: %s)"
                    % (", ".join(sorted(unknown)), ", ".join(sorted(AGENT_CLASSES))),
                )
            self._urls.update(urls)
        self._agents = {}

    # ---- agentes ------------------------------------------------------------

    def get(self, name):
        """Agente del componente `name`, cacheado."""
        if name in self._agents:
            return self._agents[name]
        cls = AGENT_CLASSES.get(name)
        if cls is None:
            raise AgentError(
                "unknown_component",
                "no hay agente para %r (componentes conocidos: %s)"
                % (name, ", ".join(sorted(AGENT_CLASSES))),
            )
        agent = cls(self._urls[name])
        self._agents[name] = agent
        return agent

    def names(self):
        """Componentes que tiene el registro."""
        return sorted(AGENT_CLASSES)

    # ---- salud --------------------------------------------------------------

    def available(self):
        """{nombre: registro de /health} de los servicios que responden ahora."""
        alive = {}
        for name in self.names():
            health = self.get(name).health()
            if health is not None:
                alive[name] = health
        return alive

    def require(self, name):
        """Como get(), pero falla si el servicio no responde /health."""
        agent = self.get(name)
        if agent.health() is None:
            raise AgentError(
                "service_unreachable",
                "el servicio %s no responde en %s" % (name, self._urls[name]),
            )
        return agent

    # ---- despacho ------------------------------------------------------------

    def call(self, task, inputs=None, params=None, run_id=None,
             timeout=3600, retry_of=None, on_progress=None):
        """Envía una tarea `component.tarea` al agente correspondiente.

        Conveniencia para el supervisor: un solo punto que sabe a quién llamar.
        """
        component, _, task_name = task.partition(".")
        if not task_name:
            raise AgentError("invalid_task", "la tarea debe ser `component.tarea`: %r" % task)
        agent = self.get(component)
        if not agent.has_task(task):
            raise AgentError(
                "unknown_task",
                "el componente %s no declara la tarea %s" % (component, task),
            )
        return agent.run(task, inputs=inputs, params=params, run_id=run_id,
                         timeout=timeout, retry_of=retry_of, on_progress=on_progress)

    # ---- catálogo de tools ----------------------------------------------------

    def tools(self, only=None):
        """Tareas disponibles como herramientas para el supervisor (8.4).

        Devuelve {nombre_tarea: func}; cada función acepta
        (inputs=None, params=None, run_id=None, timeout=..., retry_of=None,
        on_progress=None) y devuelve el registro final. Con `only` se limita a
        los componentes dados (p. ej. los vivos en `available()`).
        """
        tools = {}
        names = sorted(only) if only else self.names()
        for name in names:
            try:
                tools.update(self.get(name).tools())
            except AgentError:
                continue  # sin capacidades (ni servicio ni ficha): se omite
        return tools

    def tool_catalog(self, only=None):
        """Descripción del catálogo para el prompt del supervisor (8.4).

        Lista de {task, component, description} a partir de las fichas cargadas.
        """
        catalog = []
        names = sorted(only) if only else self.names()
        for name in names:
            try:
                ficha = self.get(name).capabilities()
            except AgentError:
                continue
            description = ""
            if isinstance(ficha, dict):
                tasks_info = ficha.get("tasks_info")
                if isinstance(tasks_info, dict):
                    description = tasks_info.get("description", "")
            catalog.append({"component": name, "tasks": ficha.get("tasks", []),
                            "description": description})
        return catalog
