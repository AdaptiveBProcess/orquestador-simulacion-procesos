"""WebSocket del orquestador (fase 8.6.4).

Canales:
- /ws/chat — avance en tiempo real del supervisor y preguntas al usuario (ej. Prosimos vs BIMP)
- /ws/runs/{run_id} — trazas de ejecución de tareas largas

Requiere: pip install fastapi uvicorn websockets
"""
import asyncio
import json
import logging
import sys
from typing import Any, Dict, List, Optional, Set

try:
    from fastapi import WebSocket, WebSocketDisconnect
    from pydantic import BaseModel, Field
    FASTAPI_AVAILABLE = True
except ImportError:
    FASTAPI_AVAILABLE = False
    WebSocket = WebSocketDisconnect = BaseModel = Field = None

from orchestrator.agents.providers.llm_provider import LLMProvider, ScriptedProvider
from orchestrator.clients.component_registry import ComponentClientRegistry
from orchestrator.agents.supervisor import Supervisor
from orchestrator.engine.workflow import NodeState

logger = logging.getLogger(__name__)

if not FASTAPI_AVAILABLE:
    # Stubs para type hints cuando FastAPI no está disponible
    class WSMessage: pass
    class WSChatUserMessage: pass
    class WSSupervisorResponse: pass
    class WSFlowProgress: pass
    class WSDecisionRequired: pass
    class WSRunComplete: pass
    class ConnectionManager: pass
    manager = None
    async def websocket_chat(websocket): pass
    async def websocket_run(websocket, run_id): pass
    async def notify_node_progress(run_id, node_name, state, status=None, message=""): pass
    async def notify_decision_required(run_id, node_name): pass
    async def notify_run_complete(run_id, status, resultados): pass
else:
# ---- Modelos de mensajes WebSocket --------------------------------------------

    class WSMessage(BaseModel):
        """Mensaje base WebSocket."""
        type: str
        payload: Dict[str, Any] = {}

    class WSChatUserMessage(BaseModel):
        """Mensaje de usuario en chat."""
        message: str
        max_turns: int = 5

    class WSSupervisorResponse(BaseModel):
        """Respuesta del supervisor."""
        text: str
        turn: int
        tool_calls: List[Dict] = []

    class WSFlowProgress(BaseModel):
        """Progreso de flujo."""
        run_id: str
        node: str
        state: str
        status: Optional[str] = None
        message: str = ""

    class WSDecisionRequired(BaseModel):
        """Decisión requerida del usuario (Prosimos vs BIMP)."""
        run_id: str
        node: str
        options: List[str] = ["prosimos", "bimp"]
        message: str = "El flujo se ha pausado tras la fusión. ¿Qué simulador desea ejecutar?"

    class WSRunComplete(BaseModel):
        """Flujo completado."""
        run_id: str
        status: str
        resultados: Dict[str, Dict]

    class WSError(BaseModel):
        """Error WebSocket."""
        code: str
        message: str


class ConnectionManager:
    """Gestiona conexiones WebSocket activas."""

    def __init__(self):
        # chat connections: websocket -> {run_id, ...}
        self._chat_connections: Dict[WebSocket, Dict] = {}
        # run connections: run_id -> Set[WebSocket]
        self._run_connections: Dict[str, Set[WebSocket]] = {}

    async def connect_chat(self, websocket: WebSocket):
        await websocket.accept()
        self._chat_connections[websocket] = {}
        logger.info(f"Chat WS conectado: {websocket.client}")

    def disconnect_chat(self, websocket: WebSocket):
        if websocket in self._chat_connections:
            del self._chat_connections[websocket]
        logger.info(f"Chat WS desconectado: {websocket.client}")

    async def connect_run(self, websocket: WebSocket, run_id: str):
        await websocket.accept()
        if run_id not in self._run_connections:
            self._run_connections[run_id] = set()
        self._run_connections[run_id].add(websocket)
        logger.info(f"Run WS conectado: {run_id} - {websocket.client}")

    def disconnect_run(self, websocket: WebSocket, run_id: str):
        if run_id in self._run_connections:
            self._run_connections[run_id].discard(websocket)
            if not self._run_connections[run_id]:
                del self._run_connections[run_id]
        logger.info(f"Run WS desconectado: {run_id} - {websocket.client}")

    async def send_chat(self, websocket: WebSocket, message: WSMessage):
        try:
            await websocket.send_text(message.model_dump_json())
        except Exception as exc:
            logger.warning(f"Error enviando a chat WS: {exc}")
            self.disconnect_chat(websocket)

    async def broadcast_run(self, run_id: str, message: WSMessage):
        """Envía mensaje a todas las conexiones suscritas a un run_id."""
        if run_id in self._run_connections:
            disconnected = []
            for ws in self._run_connections[run_id]:
                try:
                    await ws.send_text(message.model_dump_json())
                except Exception as exc:
                    logger.warning(f"Error broadcast run {run_id}: {exc}")
                    disconnected.append(ws)
            for ws in disconnected:
                self.disconnect_run(ws, run_id)

    async def broadcast_chat(self, message: WSMessage):
        """Envía mensaje a todas las conexiones de chat."""
        disconnected = []
        for ws in self._chat_connections:
            try:
                await ws.send_text(message.model_dump_json())
            except Exception as exc:
                logger.warning(f"Error broadcast chat: {exc}")
                disconnected.append(ws)
        for ws in disconnected:
            self.disconnect_chat(ws)


# Instancia global
manager = ConnectionManager()


# ---- Handlers de WebSocket ----------------------------------------------------

async def handle_chat_message(websocket: WebSocket, data: dict):
    """Procesa mensaje de chat del usuario."""
    try:
        msg = WSChatUserMessage(**data)
    except Exception as exc:
        await manager.send_chat(websocket, WSMessage(
            type="error",
            payload=WSError(code="invalid_message", message=str(exc)).model_dump()
        ))
        return

    # Obtener supervisor (se inyecta desde la app principal)
    from orchestrator.api.app import get_supervisor
    supervisor = get_supervisor()

    # Ejecutar chat en hilo separado para no bloquear
    def run_chat():
        return supervisor.chat(msg.message, max_turns=msg.max_turns)

    # Notificar inicio
    await manager.send_chat(websocket, WSMessage(
        type="supervisor_start",
        payload={"message": msg.message}
    ))

    try:
        # Ejecutar en executor para no bloquear el event loop
        loop = asyncio.get_event_loop()
        response_text = await loop.run_in_executor(None, run_chat)

        # Enviar respuesta final
        await manager.send_chat(websocket, WSMessage(
            type="supervisor_response",
            payload=WSSupervisorResponse(
                text=response_text,
                turn=len([m for m in supervisor.messages if m["role"] == "assistant"]),
                tool_calls=[]
            ).model_dump()
        ))

        # Verificar si hay decisión pendiente
        for nodo, res in supervisor.ejecutar_flujo.__self__._paused_workflows.items():
            if res.get("run_id") == getattr(supervisor, "_last_run_id", None):
                # Hay decisión pendiente
                await manager.send_chat(websocket, WSMessage(
                    type="decision_required",
                    payload=WSDecisionRequired(
                        run_id=res.get("run_id", ""),
                        nodo=nodo,
                    ).model_dump()
                ))
                break

    except Exception as exc:
        logger.exception("Error en chat WS")
        await manager.send_chat(websocket, WSMessage(
            type="error",
            payload=WSError(code="execution_error", message=str(exc)).model.dump()
        ))


async def handle_run_decision(websocket: WebSocket, run_id: str, data: dict):
    """Procesa decisión del usuario para un run en pausa."""
    decision = data.get("decision")
    if decision not in ("entrenar", "modelo_preentrenado", "prosimos", "bimp"):
        await manager.broadcast_run(run_id, WSMessage(
            type="error",
            payload=WSError(
                code="invalid_decision",
                message=(
                    "decision debe ser 'entrenar', 'modelo_preentrenado', "
                    "'prosimos' o 'bimp'"
                ),
            ).model.dump()
        ))
        return

    from orchestrator.api.app import get_supervisor
    supervisor = get_supervisor()

    try:
        resultados = supervisor.ejecutar_flujo(
            decision_result=decision,
            run_id=run_id,
            model_ref=data.get("modelo"),
        )

        states = [r["state"] for r in resultados.values()]
        if any(s == NodeState.EN_DECISION for s in states):
            run_status = "en_decision"
        elif any(s == NodeState.FALLIDA for s in states):
            run_status = "fallida"
        elif any(s == NodeState.PARCIAL for s in states):
            run_status = "parcial"
        elif all(s in (NodeState.EXITOSA, NodeState.OMITIDA) for s in states):
            run_status = "exitosa"
        else:
            run_status = "en_curso"

        await manager.broadcast_run(run_id, WSMessage(
            type="run_complete",
            payload=WSRunComplete(
                run_id=run_id,
                status=run_status,
                resultados=resultados,
            ).model_dump()
        ))

    except Exception as exc:
        logger.exception(f"Error reanudando run {run_id}")
        await manager.broadcast_run(run_id, WSMessage(
            type="error",
            payload=WSError(code="execution_error", message=str(exc)).model.dump()
        ))


# ---- Endpoints WebSocket ------------------------------------------------------

async def websocket_chat(websocket: WebSocket):
    """WebSocket para chat en tiempo real con el Supervisor."""
    await manager.connect_chat(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
            except json.JSONDecodeError:
                await manager.send_chat(websocket, WSMessage(
                    type="error",
                    payload=WSError(code="invalid_json", message="JSON inválido").model.dump()
                ))
                continue

            msg_type = msg.get("type")
            if msg_type == "chat":
                await handle_chat_message(websocket, msg.get("payload", {}))
            elif msg_type == "ping":
                await manager.send_chat(websocket, WSMessage(type="pong", payload={}))
            else:
                await manager.send_chat(websocket, WSMessage(
                    type="error",
                    payload=WSError(code="unknown_type", message=f"Tipo de mensaje desconocido: {msg_type}").model.dump()
                ))
    except WebSocketDisconnect:
        manager.disconnect_chat(websocket)
    except Exception as exc:
        logger.exception("Error en websocket_chat")
        manager.disconnect_chat(websocket)


async def websocket_run(websocket: WebSocket, run_id: str):
    """WebSocket para trazas de ejecución de un run específico."""
    await manager.connect_run(websocket, run_id)
    try:
        # Enviar estado inicial si existe
        from orchestrator.api.app import get_supervisor
        supervisor = get_supervisor()
        paused_wf = supervisor._paused_workflows.get(run_id)
        if paused_wf:
            resultados = {}
            for node in paused_wf.nodes:
                resultados[node.name] = {
                    "state": node.state,
                    "task": node.task,
                    "task_id": (node.record or {}).get("task_id"),
                    "run_id": (node.record or {}).get("run_id"),
                    "status": (node.record or {}).get("status"),
                    "record": node.record,
                }
            await websocket.send_text(WSMessage(
                type="run_state",
                payload={"run_id": run_id, "resultados": resultados}
            ).model.dump_json())

        while True:
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
            except json.JSONDecodeError:
                continue

            msg_type = msg.get("type")
            if msg_type == "decision":
                await handle_run_decision(websocket, run_id, msg.get("payload", {}))
            elif msg_type == "ping":
                await websocket.send_text(WSMessage(type="pong", payload={}).model.dump_json())
    except WebSocketDisconnect:
        manager.disconnect_run(websocket, run_id)
    except Exception as exc:
        logger.exception(f"Error en websocket_run {run_id}")
        manager.disconnect_run(websocket, run_id)


# ---- Función helper para notificar progreso desde el motor --------------------

async def notify_node_progress(run_id: str, node_name: str, state: str, status: str = None, message: str = ""):
    """Notifica progreso de nodo a suscriptores del run."""
    await manager.broadcast_run(run_id, WSMessage(
        type="node_progress",
        payload=WSFlowProgress(
            run_id=run_id,
            node=node_name,
            state=state,
            status=status,
            message=message,
        ).model_dump()
    ))


async def notify_decision_required(run_id: str, node_name: str):
    """Notifica que se requiere decisión del usuario."""
    await manager.broadcast_run(run_id, WSMessage(
        type="decision_required",
        payload=WSDecisionRequired(
            run_id=run_id,
            node=node_name,
        ).model_dump()
    ))


async def notify_run_complete(run_id: str, status: str, resultados: Dict):
    """Notifica que el run ha completado."""
    await manager.broadcast_run(run_id, WSMessage(
        type="run_complete",
        payload=WSRunComplete(
            run_id=run_id,
            status=status,
            resultados=resultados,
        ).model_dump()
    ))