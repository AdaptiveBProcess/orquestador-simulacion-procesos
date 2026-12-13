# Agentes de componente (fases 8.1–8.4 del paso 8)

`orchestrator/agents/base.py` define `ComponentAgent`: la clase base de los
agentes de componente. Un agente es la cara conversacional de un servicio del
runtime: entiende su dominio (sus fichas `capabilities.md`), habla el contrato
de tarea y expone cada tarea como una función llamable ("tool") lista para
conectarla a tool calling del LLM (fases 8.3/8.4).

## Qué resuelve la base

- **Contrato de tarea** (`shared/contracts/task-contract.md` + `HTTP.md`):
  `submit`, `get_task`, `wait_task`, `run`.
- **Identificadores** (`shared/contracts/identifiers.md`): el orquestador genera
  `run_id`/`task_id` con `shared.data_access.ids.new_id`; valida el formato
  antes de enviar.
- **Capacidades**: `GET /capabilities` del servicio; si está caído, parseo
  mínimo de la ficha `agent/capabilities.md` local (respaldo).
- **Progreso conversacional**: `on_progress(mensaje)` recibe los mensajes de
  avance del runtime (los mismos que muestra el chat).
- **Fallos como resultados**: los errores de tarea viajan dentro del registro
  (`status: fallida`); solo los errores de transporte/contrato suben como
  `AgentError` (con código: `service_unreachable`, `submit_rejected`,
  `wait_timeout`, `invalid_id`, `task_not_found`, `capabilities_missing`,
  `config_error`).
- **Sin dependencias**: solo biblioteca estándar, igual que el runtime.

## Uso previsto (fase 8.2 definirá las subclases)

```python
agent = TrainerAgent("http://127.0.0.1:8009")

# Llamada directa, esperando el resultado:
record = agent.run("trainer.entrenar", inputs={"log": ref}, params={"max_eval": 1})

# Con progreso conversacional:
record = agent.run("trainer.entrenar", inputs={"log": ref},
                   on_progress=lambda msg: chat.mostrar(msg))

# Como tool para el LLM:
tools = agent.tools()          # {"trainer.entrenar": func(inputs, params, ...)}
record = tools["trainer.entrenar"](inputs={"log": ref})
```

## Registro de agentes (fase 8.3)

`orchestrator/agents/registry.py` — el "manejador de servicios" del diagrama:

- `AgentRegistry()` localiza los 7 agentes con las URLs de la composición
  local (`infra/local/docker-compose.yml`: simod 8003, prosimos 8004, merger
  8005, bimp 8006, declarative 8007, predictor 8008, trainer 8009). Otra
  topología: `AgentRegistry({"trainer": "http://host:8009", ...})`.
- `get(nombre)` / `require(nombre)`: agente cacheado; `require` exige que
  responda `/health`.
- `available()`: qué servicios están vivos ahora mismo.
- `call("component.tarea", inputs=..., params=...)`: despacho unificado, sin
  saber a quién le toca.
- `tools(only=vivos)`: catálogo de herramientas para el supervisor LLM (8.4).
- `tool_catalog()`: descripción de tareas por componente, para el prompt.

## Supervisor LLM y proveedor intercambiable (fase 8.4)

Dos módulos nuevos:

### `orchestrator/agents/llm_provider.py`

La interfaz entre el supervisor y cualquier proveedor LLM, siguiendo el patrón
de D42 (`create_store`): cambiar de proveedor es escribir otra clase; el
supervisor no cambia.

- `LLMProvider.complete(messages, tools)` → `LLMReply(text, tool_calls)`.
  `messages` es la lista de turnos (`system`/`user`/`assistant`/`tool`);
  `tools`, cada una con `{"name", "description", "parameters"}` (JSON Schema).
- `ScriptedProvider`: proveedor simulado con un guion de respuestas, para
  probar el supervisor end-to-end sin red ni API keys (los tests lo usan).
  Si el guion se agota, lanza error: los tests así detectan bucles inesperados.
- `ClaudeProvider`: plantilla lista para Claude Messages API (import de
  `anthropic` diferido; no conecta todavía — se activa instalando el paquete
  y dando una API key). Mapea `parameters` → `input_schema` y los bloques
  `tool_use` → `tool_calls`.
- `LLMProviderError` con código (`provider_unavailable`, `provider_error`).

### `orchestrator/agents/supervisor.py`

`Supervisor(registry, provider)`: el orquestador conversacional.

- **Bucle de tool calling**: usuario escribe → `provider.complete` → si hay
  `tool_calls`, se despachan vía `registry.call("component.tarea", ...)` y el
  resultado (con `agent.explain(record)` incluido) vuelve como mensaje `tool`
  → se repite hasta respuesta de texto, o hasta `max_turns` (5 por defecto).
- **System prompt** con el catálogo del registro y las reglas operativas
  (referencias a artefactos, no rutas; estados `parcial`/`fallida`
  explicados con `error.message`).
- **Nombres de herramientas**: `trainer_entrenar` ↔ `trainer.entrenar` (los
  LLM rechazan puntos en los nombres de funciones).
- **Fallos que no rompen el bucle**: un `AgentError` del despacho (o cualquier
  excepción) viaja al LLM como mensaje `tool` con `{"error": {"code",
  "message"}}`; el proveedor puede explicar el fallo y proponer alternativas.
  Solo los errores del proveedor suben como `LLMProviderError`.
- `clear_history()` para empezar conversación nueva.
- El supervisor genera nada de ids: el `run_id` opcional que traiga el LLM se
  pasa tal cual al registro; si no viene, el SDK del agente genera uno.

## Tests

`orchestrator/tests/`: 74 tests que simulan los servicios con servidores HTTP
locales o dobles en memoria (sin levantar componentes, sin red):

- `test_base_agent.py` (12): SDK base (fase 8.1).
- `test_component_agents.py` (22): agentes por componente (fase 8.2).
- `test_registry.py` (17): registro, salud, despacho y catálogo (fase 8.3).
- `test_supervisor.py` (23): supervisor con `ScriptedProvider` (fase 8.4) —
  bucle de tool calling, errores como mensaje tool, límite de turnos,
  system prompt, esquema de tools, historial y el proveedor simulado.

```
PYTHONPATH=. python -m orchestrator.tests.test_base_agent
PYTHONPATH=. python -m orchestrator.tests.test_component_agents
PYTHONPATH=. python -m orchestrator.tests.test_registry
PYTHONPATH=. python -m orchestrator.tests.test_supervisor
```

## Agentes por componente (fase 8.2)

Cada agente hereda de `ComponentAgent` y añade lo que su ficha
`components/<nombre>/agent/capabilities.md` declara:

| Agente | Tareas | Aporta además de la base |
|--------|--------|--------------------------|
| `TrainerAgent` | `trainer.entrenar` | validación de `model_family`, `max_eval`, `rp_sim`...; aviso de embeddings obligatorios en logs < 1024 eventos; método `entrenar(log, embeddings=...)`; `explain()` |
| `PredictorAgent` | `predictor.generar_log` | variantes válidas; rechazo anticipado de modelos `parcial` (D41); método `generar_log(modelo, regla)`; `explain()` con casos/cumplimiento |
| `SimodAgent` | `descubrir_asis` / `descubrir_tobe` | elige la tarea según el escenario (`descubrir(log, config, escenario=...)`); valida que config y log sean del mismo log; `explain()` |
| `MergerAgent` | `merger.fusionar` | rechaza parámetros (no admite ninguno); valida escenarios AS-IS/TO-BE de cada entrada; `explain()` con tareas emparejadas |
| `BimpAgent` | `bimp.simular` | aviso de `total_cases=0` no simula nada; valida escenario TO-BE; `explain()` con casos simulados |
| `ProsimosAgent` | `prosimos.simular` | igual que BIMP; `explain()` incluye los `warnings` de la simulación |
| `DeclarativeAgent` | `validar_regla` / `explicar_resultado` | método `validar_regla(path, variation, log=...)` y `explicar_resultado(regla, generado, log=...)`; `explain()` distingue regla válida de veredicto de meta (`meta_cumplida: false` no es fallo) |

Convenios comunes:

- `check_params(params)` y `check_inputs(inputs, ...)` devuelven una lista de
  problemas legibles (vacía si todo va bien): validación semántica del lado del
  agente, para evitar viajes inútiles al servicio. La validación técnica
  (precondiciones) sigue siendo del servicio.
- Un método conversacional por tarea, con nombres de dominio (`entrenar`,
  `generar_log`, `descubrir`, `fusionar`, `simular`, `validar_regla`...), que
  arma las entradas con sus nombres correctos y llama a `self.run(...)`.
- `explain(record)` resume el registro final en una frase para el chat.
- Los métodos conversacionales NO llaman a check_* automáticamente: el
  supervisor (8.4) decide si los usa (p. ej. después de interpretar la
  intención del usuario).

## Estructura de carpetas (paso 8)

```
orchestrator/
├── README.md            # pendiente de ampliar en 8.2+
├── agents/
│   ├── __init__.py
│   ├── base.py          # fase 8.1: ComponentAgent (esta versión)
│   ├── registry.py      # fase 8.3: registro/descubrimiento de agentes
│   ├── llm_provider.py  # fase 8.4: interfaz de proveedor LLM (intercambiable)
│   ├── supervisor.py    # fase 8.4: agente supervisor (bucle conversacional)
│   └── trainer.py, predictor.py, ...   # fase 8.2: agentes por componente
└── tests/
    └── test_base_agent.py, ..., test_supervisor.py
```
