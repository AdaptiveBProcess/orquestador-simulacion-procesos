"""Agente Supervisor: orquestador conversacional (fase 8.4 + flujos 8.5).

Recibe la intención del usuario, consulta el registro de agentes (8.3),
construye el system prompt con el catálogo de herramientas y ejecuta el
bucle de tool calling conversacional a través del proveedor LLM (8.4).
Además expone `listar_flujos()` / `ejecutar_flujo()` (8.5) para lanzar el
flujo de referencia completo vía el motor DAG.

Bucle de conversación:
1. Usuario envía un mensaje ("Entrena el log X con max_eval=1").
2. Supervisor añade el mensaje al historial y llama a `provider.complete(messages, tools)`.
3. Si el proveedor devuelve `tool_calls`, el supervisor los despacha usando
   `registry.call(task, inputs, params)`, añade el resultado como mensaje tipo
   `tool` y vuelve al paso 2.
4. Cuando el proveedor devuelve texto, se lo entrega al usuario como respuesta.
"""
import json

from orchestrator.clients.component import ComponentClientError
from orchestrator.agents.providers.llm_provider import LLMProvider, LLMProviderError
from orchestrator.engine.workflow import FlowNode, Workflow, NodeState
from orchestrator.engine.flows import FLOW_REFERENCE
from shared.data_access.ids import is_valid_ref

SYSTEM_PROMPT_TEMPLATE = """Eres el Agente Supervisor de un sistema multiagente desacoplado de simulación y descubrimiento de procesos (ProyectoOrquidIA).

Tu trabajo es ayudar al usuario a coordinar tareas de simulación, entrenamiento, predicción y validación de reglas de manera conversacional. No inventes herramientas: usa exclusivamente las funciones (tools) disponibles en el registro.

## Capacidades de los componentes conectados:
{catalog_description}

## Reglas operativas:
1. Las entradas a las tareas son **referencias a artefactos** (pares `{{"run_id": "...", "artifact_id": "..."}}`), nunca rutas en disco. Si el usuario te da una ruta, recuérdale que debe registrarla primero (p.ej. con el comando de ingesta).
2. Cada tarea se ejecuta dentro de una corrida (`run_id`). Si el usuario no indica un `run_id`, el sistema generará uno nuevo.
3. Si una tarea responde `fallida` o `parcial`, explica la causa de forma clara al usuario (usando `error.message` o el método `explain` del componente) y sugiere alternativas (como reintentar o ajustar parámetros).
4. Sé directo, amable y conciso en tus explicaciones.

## Punto de decisión: entrenar o reutilizar un modelo
Al iniciar el flujo se detiene antes de ejecutar tareas. Pregunta si se debe
entrenar un modelo con Trainer o reutilizar un paquete previamente subido como
`declarative.model_package`. Para reutilizarlo, pide una referencia de artefacto
válida y pásala como `modelo` a `decidir_modelo`.

## Punto de decisión: Prosimos vs BIMP
Tras ejecutar el nodo `fusionar` (Merger), el flujo se detiene en estado `en_decision`. El Supervisor DEBE preguntar al usuario qué simulador ejecutar:
- **A) Prosimos** — ejecuta `prosimos.simular`
- **B) BIMP** — ejecuta `bimp.simular`

Cuando el usuario responda, usa la herramienta `decidir_simulador` con `decision: "prosimos"` o `decision: "bimp"` y el `run_id` del flujo para reanudarlo.
"""


class Supervisor(object):
    """Supervisor conversacional con herramientas del registro."""

    def __init__(self, registry, provider, system_prompt=None):
        if not isinstance(provider, LLMProvider):
            raise TypeError("provider debe ser una instancia de LLMProvider")
        self.registry = registry
        self.provider = provider
        self._system_prompt_template = system_prompt or SYSTEM_PROMPT_TEMPLATE
        self.messages = []  # historial de la conversación (system no va aquí)
        self._paused_workflows = {}  # run_id -> Workflow en pausa en EN_DECISION

    def _build_system_prompt(self):
        catalog = self.registry.tool_catalog()
        lines = []
        for item in catalog:
            tasks_str = ", ".join(item["tasks"])
            desc = item["description"] or "Sin descripción"
            lines.append(f"- **{item['component']}** ({tasks_str}): {desc}")
        return self._system_prompt_template.format(catalog_description="\n".join(lines))

    def _build_tools_schema(self):
        """Esquemas de herramientas para el proveedor.

        Cada tarea se traduce al formato de herramientas de la API. Como los
        parámetros y entradas varían según la tarea, exponemos un esquema flexible
        que acepta `inputs` (dict de referencias) y `params` (dict de parámetros).
        """
        tools_schema = []
        for task_name in sorted(self.registry.tools()):
            component, _, action = task_name.partition(".")
            tools_schema.append({
                "name": task_name.replace(".", "_"),  # muchos LLM rechazan puntos en el nombre
                "description": f"Ejecuta la tarea {task_name} del componente {component}.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "inputs": {
                            "type": "object",
                            "description": "Referencias a artefactos de entrada (ej: {\"log\": {\"run_id\": \"...\", \"artifact_id\": \"...\"}}).",
                        },
                        "params": {
                            "type": "object",
                            "description": "Parámetros específicos de la tarea (ej: {\"max_eval\": 1}).",
                        },
                        "run_id": {
                            "type": "string",
                            "description": "ID de la corrida (opcional; si se omite, se crea uno nuevo).",
                        },
                    },
                    "required": [],
                },
            })
        # Herramientas de flujo
        tools_schema.append({
            "name": "listar_flujos",
            "description": "Lista los flujos de referencia disponibles para ejecutar.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        })
        tools_schema.append({
            "name": "ejecutar_flujo",
            "description": "Ejecuta un flujo de referencia completo.",
            "parameters": {
                "type": "object",
                "properties": {
                    "external_refs": {
                        "type": "object",
                        "description": "Entradas externas (ej: {\"log\": {...}}).",
                    },
                },
                "required": [],
            },
        })
        # Herramienta para decidir qué simulador ejecutar tras el Merger
        tools_schema.append({
            "name": "decidir_simulador",
            "description": "Reporta la elección del usuario entre Prosimos y BIMP tras la fusión (fusionar).",
            "parameters": {
                "type": "object",
                "properties": {
                    "decision": {
                        "type": "string",
                        "enum": ["prosimos", "bimp"],
                        "description": "Simulador elegido por el usuario: 'prosimos' o 'bimp'.",
                    },
                    "run_id": {
                        "type": "string",
                        "description": "ID de la corrida del flujo en pausa.",
                    },
                },
                "required": ["decision", "run_id"],
            },
        })
        tools_schema.append({
            "name": "decidir_modelo",
            "description": (
                "Elige entre entrenar un modelo con Trainer o continuar con un "
                "artefacto declarative.model_package previamente subido."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "decision": {
                        "type": "string",
                        "enum": ["entrenar", "modelo_preentrenado"],
                    },
                    "run_id": {
                        "type": "string",
                        "description": "ID de la corrida pausada en la decisión de modelo.",
                    },
                    "modelo": {
                        "type": "object",
                        "description": (
                            "Referencia del paquete previamente registrado: "
                            "{\"run_id\": \"...\", \"artifact_id\": \"...\"}. "
                            "Obligatoria con modelo_preentrenado."
                        ),
                        "properties": {
                            "run_id": {"type": "string"},
                            "artifact_id": {"type": "string"},
                        },
                    },
                },
                "required": ["decision", "run_id"],
            },
        })
        return tools_schema

    def chat(self, user_message, max_turns=5):
        """Envía un mensaje al supervisor y ejecuta el bucle de tool calling.

        Devuelve el texto final del asistente tras resolver todas las llamadas
        a herramientas que hiciera falta.
        """
        self.messages.append({"role": "user", "content": user_message})
        system_prompt = self._build_system_prompt()
        tools_schema = self._build_tools_schema()

        # Preparamos los mensajes con system al principio
        full_messages = [{"role": "system", "content": system_prompt}] + self.messages

        turn = 0
        while turn < max_turns:
            turn += 1
            try:
                reply = self.provider.complete(full_messages, tools_schema)
            except Exception as exc:
                raise LLMProviderError(
                    "provider_error",
                    f"error al invocar al proveedor LLM: {exc}",
                ) from exc

            # Si el proveedor responde con texto y sin tool calls, terminamos el turno
            if not reply.tool_calls:
                text = reply.text or "Entendido."
                self.messages.append({"role": "assistant", "content": text})
                return text

            # El proveedor pidió ejecutar una o más herramientas
            # Añadimos el turno del asistente al historial de mensajes
            # (con la estructura que espera la API: content con text + tool_use)
            assistant_content = []
            if reply.text:
                assistant_content.append({"type": "text", "text": reply.text})
            for tc in reply.tool_calls:
                assistant_content.append({
                    "type": "tool_use",
                    "id": tc["id"],
                    "name": tc["name"],
                    "input": tc["arguments"],
                })
            self.messages.append({"role": "assistant", "content": assistant_content})
            full_messages = [{"role": "system", "content": system_prompt}] + self.messages

            # Ejecutamos cada herramienta solicitada
            for tc in reply.tool_calls:
                tool_name = tc["name"]
                arguments = tc["arguments"]

                try:
                    if tool_name == "listar_flujos":
                        result_payload = {"flujos": self.listar_flujos()}
                    elif tool_name == "ejecutar_flujo":
                        external_refs = arguments.get("external_refs")
                        resultados = self.ejecutar_flujo(external_refs=external_refs)
                        pendiente = next(
                            (nodo for nodo, resultado in resultados.items()
                             if resultado["state"] == NodeState.EN_DECISION),
                            None,
                        )
                        result_payload = {
                            "status": self._estado_resultados(resultados),
                            "decision_pendiente": pendiente,
                            "run_id": next(
                                (r.get("run_id") for r in resultados.values() if r.get("run_id")),
                                None,
                            ),
                            "resultados": {
                                nodo: {"state": r["state"], "status": r["status"]}
                                for nodo, r in resultados.items()
                            }
                        }
                    elif tool_name == "decidir_simulador":
                        decision = arguments.get("decision")
                        run_id = arguments.get("run_id")
                        if decision not in ("prosimos", "bimp"):
                            result_payload = {"error": {"code": "invalid_decision", "message": "decision debe ser 'prosimos' o 'bimp'"}}
                        else:
                            # Reanudar el flujo pausado con la decisión del usuario
                            try:
                                resultados = self.ejecutar_flujo(decision_result=decision, run_id=run_id)
                                pendiente = next(
                                    (nodo for nodo, resultado in resultados.items()
                                     if resultado["state"] == NodeState.EN_DECISION),
                                    None,
                                )
                                result_payload = {
                                    "status": self._estado_resultados(resultados),
                                    "decision_pendiente": pendiente,
                                    "run_id": run_id,
                                    "resultados": {
                                        nodo: {"state": r["state"], "status": r["status"]}
                                        for nodo, r in resultados.items()
                                    }
                                }
                            except Exception as exc:
                                result_payload = {"error": {"code": "execution_error", "message": str(exc)}}
                    elif tool_name == "decidir_modelo":
                        decision = arguments.get("decision")
                        run_id = arguments.get("run_id")
                        model_ref = arguments.get("modelo")
                        try:
                            resultados = self.ejecutar_flujo(
                                decision_result=decision,
                                model_ref=model_ref,
                                run_id=run_id,
                            )
                            pendiente = next(
                                (nodo for nodo, resultado in resultados.items()
                                 if resultado["state"] == NodeState.EN_DECISION),
                                None,
                            )
                            result_payload = {
                                "status": self._estado_resultados(resultados),
                                "decision_pendiente": pendiente,
                                "run_id": run_id,
                                "resultados": {
                                    nodo: {"state": r["state"], "status": r["status"]}
                                    for nodo, r in resultados.items()
                                },
                            }
                        except Exception as exc:
                            result_payload = {"error": {"code": "execution_error", "message": str(exc)}}
                    else:
                        # Tarea de componente: mapear trainer_entrenar -> trainer.entrenar
                        tarea = tool_name.replace("_", ".", 1)
                        inputs = arguments.get("inputs")
                        params = arguments.get("params")
                        run_id = arguments.get("run_id")
                        record = self.registry.call(
                            tarea, inputs=inputs, params=params, run_id=run_id,
                        )
                        # Explicación conversacional usando el agente del componente
                        component_name, _, _ = tarea.partition(".")
                        agent = self.registry.get(component_name)
                        explanation = agent.explain(record)
                        result_payload = {
                            "status": record.get("status"),
                            "task_id": record.get("task_id"),
                            "run_id": record.get("run_id"),
                            "outputs": record.get("outputs"),
                            "error": record.get("error"),
                            "explanation": explanation,
                        }
                except ComponentClientError as exc:
                    result_payload = {"error": {"code": exc.code, "message": exc.message}}
                except Exception as exc:
                    result_payload = {"error": {"code": "execution_error", "message": str(exc)}}

                # Añadimos el resultado de la herramienta al historial
                self.messages.append({
                    "role": "tool",
                    "tool_use_id": tc["id"],
                    "content": json.dumps(result_payload, ensure_ascii=False),
                })
                full_messages = [{"role": "system", "content": system_prompt}] + self.messages

        return "Se superó el límite de turnos de tool calling sin respuesta final."

    def clear_history(self):
        self.messages.clear()

    # ---- flujos (fase 8.5) ---------------------------------------------------

    def _nodo_desde_receta(self, paso):
        """Crea un FlowNode desde un paso de la receta FLOW_REFERENCE."""
        return FlowNode(
            name=paso["name"],
            task=paso["task"],
            inputs=dict(paso.get("inputs") or {}),
            outputs=dict(paso.get("outputs") or {}),
            params=dict(paso.get("params") or {}),
            wait_seconds=paso.get("wait_seconds", 3600),
            decision_point=paso.get("decision_point", False),
        )

    def listar_flujos(self):
        """Nombres y tareas de los flujos disponibles (para el LLM)."""
        return [{"name": p["name"], "service": p["service"], "task": p["task"]}
                for p in FLOW_REFERENCE]

    @staticmethod
    def _estado_resultados(resultados):
        estados = [resultado["state"] for resultado in resultados.values()]
        if NodeState.EN_DECISION in estados:
            return NodeState.EN_DECISION
        if NodeState.FALLIDA in estados:
            return NodeState.FALLIDA
        if NodeState.PARCIAL in estados:
            return NodeState.PARCIAL
        if all(estado in (NodeState.EXITOSA, NodeState.OMITIDA) for estado in estados):
            return NodeState.EXITOSA
        return "en_curso"

    def ejecutar_flujo(self, flujo=None, external_refs=None, run_id=None, max_rondas=None,
                         on_decision=None, decision_result=None, model_ref=None):
        """Ejecuta el flujo de referencia completo (todos los pasos).

        - `external_refs`: referencias de entrada del flujo (ej. {"log": ref}).
        - `run_id`: corrida; si no se da, se genera uno nuevo.
        - `max_rondas`: máximo número de rondas del motor (opcional).
        - `on_decision`: callback `opcion -> None` invocada cuando el flujo
          se detiene en un punto de decisión (p. ej. tras `fusionar`).
        - `decision_result`: "entrenar", "modelo_preentrenado", "prosimos" o "bimp".
        - `model_ref`: referencia a un paquete de modelo previamente subido.
        Devuelve el dict de resultados por nodo.

        El parámetro `flujo` se mantiene por compatibilidad de firma; si se
        pasa, debe ser None (el flujo de referencia es el único disponible).
        """
        if flujo is not None:
            raise ValueError(
                "flujo desconocido: %r (solo disponible: el flujo de referencia)" % flujo)
        from shared.data_access.ids import new_id
        run_id = run_id or new_id("run")
        nodos = [self._nodo_desde_receta(p) for p in FLOW_REFERENCE]
        decision_modelo = FlowNode(
            name="seleccionar_modelo",
            task="supervisor.seleccionar_modelo",
            decision_point=True,
        )
        nodos.insert(0, decision_modelo)
        workflow = Workflow(nodos, run_id=run_id,
                            executor=lambda t, inputs=None, params=None, run_id=None: self.registry.call(
                                t, inputs=inputs, params=params, run_id=run_id),
                            external_refs=external_refs)

        # La primera llamada pausa antes de ejecutar tareas para elegir la fuente del modelo.
        if decision_result is None:
            problemas = workflow.validate(external_refs)
            if problemas:
                raise ValueError("grafo invalido: %s" % "; ".join(problemas))
            decision_modelo.state = NodeState.EN_DECISION
            decision_modelo.record = {
                "status": NodeState.EN_DECISION,
                "decision_point": True,
                "decision_kind": "modelo",
                "pendiente": ("entrenar", "modelo_preentrenado"),
                "run_id": run_id,
            }
            workflow._registrar_resultado(decision_modelo)
            self._paused_workflows[run_id] = workflow
            if on_decision and callable(on_decision):
                on_decision("seleccionar_modelo")
            return dict(workflow.results)

        # Reanuda el modo de modelo o la decisión de simulador en el workflow guardado.
        if decision_result in ("entrenar", "modelo_preentrenado"):
            workflow = self._paused_workflows.get(run_id)
            if workflow is None:
                raise ValueError("no hay flujo en pausa para run_id: %s" % run_id)
            decision_modelo = next(
                (node for node in workflow.nodes if node.name == "seleccionar_modelo"),
                None,
            )
            if decision_modelo is None or decision_modelo.state != NodeState.EN_DECISION:
                raise ValueError("el flujo no está esperando una decisión de modelo")
            if decision_result == "modelo_preentrenado":
                if not is_valid_ref(model_ref):
                    raise ValueError(
                        "modelo_preentrenado requiere una referencia válida "
                        "{run_id, artifact_id} de un modelo subido"
                    )
                workflow.external_refs["modelo"] = model_ref
                workflow.nodes = [node for node in workflow.nodes if node.name != "entrenar"]
            decision_modelo.state = NodeState.EXITOSA
            decision_modelo.record = {
                "status": NodeState.EXITOSA,
                "decision_kind": "modelo",
                "decision": decision_result,
                "run_id": run_id,
            }
            if model_ref is not None and decision_result == "modelo_preentrenado":
                decision_modelo.record["outputs"] = {"modelo": model_ref}
            workflow._registrar_resultado(decision_modelo)
            resultados = workflow.run(max_rondas=max_rondas)
        elif decision_result in ("prosimos", "bimp"):
            workflow = self._paused_workflows.get(run_id)
            if workflow is None:
                raise ValueError("no hay flujo en pausa para run_id: %s" % run_id)
            resultados = workflow.reanudar(decision_result, max_rondas=max_rondas)
        else:
            raise ValueError(
                "decision inválida: %r (usa entrenar, modelo_preentrenado, prosimos o bimp)"
                % decision_result
            )

        # Detectar nodos en decisión pendiente (p. ej. tras fusionar)
        for nodo, res in resultados.items():
            if res["state"] == NodeState.EN_DECISION:
                # Guardar el workflow en pausa para reanudarlo después
                self._paused_workflows[run_id] = workflow
                if on_decision and callable(on_decision):
                    on_decision(nodo)

        if not any(res["state"] == NodeState.EN_DECISION for res in resultados.values()):
            self._paused_workflows.pop(run_id, None)
        return resultados
