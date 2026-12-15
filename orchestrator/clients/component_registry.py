"""Registro de clientes HTTP para los servicios de componentes.

Localiza los agentes de componente por nombre, les asigna su URL y expone:

- `ComponentClientRegistry.get(nombre)` -> cliente listo para usar.
- `ComponentClientRegistry.available()` -> qué servicios responden `/health` ahora mismo.
- `ComponentClientRegistry.tools()` -> catálogo unificado de tareas disponibles
  vivos, en forma de herramientas ("tools") para el supervisor LLM (8.4).
- `ComponentClientRegistry.call(task, inputs=..., params=...)` -> despacha cualquier
  tarea `component.tarea` al cliente que le corresponda.

Las URLs por defecto son las de la composición local (`infra/local/
docker-compose.yml`): un servicio por componente en los puertos 8001-8009.
El registro no mantiene estado de las corridas: eso es del supervisor y del
motor de flujos (8.4/8.5).
"""
from orchestrator.clients.component import ComponentClientError
from orchestrator.clients.components.bimp import BimpClient
from orchestrator.clients.components.declarative import DeclarativeClient
from orchestrator.clients.components.merger import MergerClient
from orchestrator.clients.components.predictor import PredictorClient
from orchestrator.clients.components.prosimos import ProsimosClient
from orchestrator.clients.components.simod import SimodClient
from orchestrator.clients.components.trainer import TrainerClient

# Puertos de la composición local (infra/local/docker-compose.yml):
# 8001-8002 son los servicios de ejemplo (producer/consumer).
DEFAULT_URLS = {
    "simod": "http://127.0.0.1:8003",
    "prosimos": "http://127.0.0.1:8004",
    "merger": "http://127.0.0.1:8005",
    "bimp": "http://127.0.0.1:8006",
    "declarative": "http://127.0.0.1:8007",
    "predictor": "http://127.0.0.1:8008",
    "trainer": "http://127.0.0.1:8009",
}

COMPONENT_CLIENTS = {
    "simod": SimodClient,
    "prosimos": ProsimosClient,
    "merger": MergerClient,
    "bimp": BimpClient,
    "declarative": DeclarativeClient,
    "predictor": PredictorClient,
    "trainer": TrainerClient,
}


class ComponentClientRegistry(object):
    """Catálogo de clientes HTTP de componentes.

    Uso:

        registry = ComponentClientRegistry()            # URLs por defecto
        registry = ComponentClientRegistry({"trainer": "http://host:8009"})

        client = registry.get("trainer")                # TrainerClient
        registry.available()                            # {"trainer": {...}, ...}
        registro = registry.call("predictor.generar_log", inputs={...})
        tools = registry.tools()                        # para el supervisor LLM
    """

    def __init__(self, urls=None):
        self._urls = dict(DEFAULT_URLS)
        if urls:
            unknown = set(urls) - set(COMPONENT_CLIENTS)
            if unknown:
                raise ComponentClientError(
                    "unknown_component",
                    "no hay cliente para: %s (componentes conocidos: %s)"
                    % (", ".join(sorted(unknown)), ", ".join(sorted(COMPONENT_CLIENTS))),
                )
            self._urls.update(urls)
        self._clients = {}

    # ---- clientes -----------------------------------------------------------

    def get(self, name):
        """Cliente del componente `name`, cacheado."""
        if name in self._clients:
            return self._clients[name]
        cls = COMPONENT_CLIENTS.get(name)
        if cls is None:
            raise ComponentClientError(
                "unknown_component",
                "no hay cliente para %r (componentes conocidos: %s)"
                % (name, ", ".join(sorted(COMPONENT_CLIENTS))),
            )
        client = cls(self._urls[name])
        self._clients[name] = client
        return client

    def names(self):
        """Componentes que tiene el registro."""
        return sorted(COMPONENT_CLIENTS)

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
        client = self.get(name)
        if client.health() is None:
            raise ComponentClientError(
                "service_unreachable",
                "el servicio %s no responde en %s" % (name, self._urls[name]),
            )
        return client

    # ---- despacho ------------------------------------------------------------

    def call(self, task, inputs=None, params=None, run_id=None,
             timeout=3600, retry_of=None, on_progress=None):
        """Envía una tarea `component.tarea` al cliente correspondiente.

        Conveniencia para el supervisor: un solo punto que sabe a quién llamar.
        """
        component, _, task_name = task.partition(".")
        if not task_name:
            raise ComponentClientError("invalid_task", "la tarea debe ser `component.tarea`: %r" % task)
        client = self.get(component)
        if not client.has_task(task):
            raise ComponentClientError(
                "unknown_task",
                "el componente %s no declara la tarea %s" % (component, task),
            )
        return client.run(task, inputs=inputs, params=params, run_id=run_id,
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
            except ComponentClientError:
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
            except ComponentClientError:
                continue
            description = ""
            if isinstance(ficha, dict):
                tasks_info = ficha.get("tasks_info")
                if isinstance(tasks_info, dict):
                    description = tasks_info.get("description", "")
            catalog.append({"component": name, "tasks": ficha.get("tasks", []),
                            "description": description})
        return catalog
