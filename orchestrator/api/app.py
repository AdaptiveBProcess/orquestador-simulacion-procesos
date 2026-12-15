"""API HTTP del orquestador (fase 8.6.3).

Endpoints:
- GET /health — salud del servicio
- GET /components — componentes disponibles y su estado
- POST /chat — interacción conversacional síncrona con el Supervisor
- POST /runs — ejecutar un flujo completo
- GET /runs/{run_id} — estado de una corrida
- GET /artifacts/{run_id}/{artifact_id} — descargar artefacto

Usa FastAPI + Uvicorn. Requiere: pip install fastapi uvicorn
"""
import json
import logging
import sys
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

try:
    from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
    from fastapi.responses import JSONResponse, StreamingResponse
    from pydantic import BaseModel, Field
    FASTAPI_AVAILABLE = True
except ImportError:
    FASTAPI_AVAILABLE = False
    FastAPI = HTTPException = Request = WebSocket = WebSocketDisconnect = None
    JSONResponse = StreamingResponse = BaseModel = Field = None
    asynccontextmanager = None

from orchestrator.agents.providers.llm_provider import LLMProvider, ScriptedProvider, NvidiaProvider
from orchestrator.agents.providers.env_loader import get_env
from orchestrator.clients.component_registry import ComponentClientRegistry
from orchestrator.agents.supervisor import Supervisor
from orchestrator.engine.workflow import NodeState

if FASTAPI_AVAILABLE:
    from orchestrator.api.websocket import (
        manager,
        websocket_chat,
        websocket_run,
        notify_node_progress,
        notify_decision_required,
        notify_run_complete,
    )
else:
    manager = websocket_chat = websocket_run = None
    notify_node_progress = notify_decision_required = notify_run_complete = None

# Configuración de logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Estado global de la aplicación
_app_state: Dict[str, Any] = {}


# ---- Modelos Pydantic ---------------------------------------------------------

if FASTAPI_AVAILABLE:

    class HealthResponse(BaseModel):
        status: str = "ok"
        version: str = "0.1.0"


    class ComponentInfo(BaseModel):
        name: str
        url: str
        healthy: bool
        health_data: Optional[Dict] = None


    class ComponentsResponse(BaseModel):
        components: List[ComponentInfo]


    class ChatRequest(BaseModel):
        message: str = Field(..., description="Mensaje del usuario al Supervisor")
        max_turns: int = Field(5, ge=1, le=20, description="Máximo de vueltas de tool calling")


    class ChatResponse(BaseModel):
        response: str
        history: List[Dict]


    class RunRequest(BaseModel):
        external_refs: Optional[Dict] = Field(None, description="Entradas externas (ej: {'log': {...}})")
        run_id: Optional[str] = Field(None, description="ID de corrida (opcional, se genera si no se da)")
        max_rondas: Optional[int] = Field(None, description="Máximo de rondas del motor DAG")


    class RunResponse(BaseModel):
        run_id: str
        status: str  # "en_curso", "exitosa", "en_decision", "fallida", "parcial"
        resultados: Dict[str, Dict]  # nodo -> {state, status, task_id, run_id, record}


    class ArtifactRef(BaseModel):
        run_id: str
        artifact_id: str


    class RunDecisionRequest(BaseModel):
        decision: str = Field(..., description="entrenar, modelo_preentrenado, prosimos o bimp")
        run_id: str
        modelo: Optional[Dict[str, str]] = Field(
            None, description="Referencia a un artefacto declarative.model_package subido"
        )

else:
    # Stubs para type hints cuando FastAPI no está disponible
    class HealthResponse: pass
    class ComponentInfo: pass
    class ComponentsResponse: pass
    class ChatRequest: pass
    class ChatResponse: pass
    class RunRequest: pass
    class RunResponse: pass
    class ArtifactRef: pass
    class RunDecisionRequest: pass


# ---- Utilidades ---------------------------------------------------------------


def get_registry() -> ComponentClientRegistry:
    """Obtiene o crea el registro de agentes."""
    if "registry" not in _app_state:
        _app_state["registry"] = ComponentClientRegistry()
    return _app_state["registry"]


def get_provider() -> LLMProvider:
    """Obtiene o crea el proveedor LLM.

    Si existe NVIDIA_API_KEY (en el entorno o en el .env del repositorio),
    se usa NvidiaProvider (modelo real). Si no, ScriptedProvider (respuestas
    de prueba sin red).
    """
    if "provider" not in _app_state:
        api_key = get_env("NVIDIA_API_KEY")
        if api_key:
            logger.info("NVIDIA_API_KEY encontrada: usando NvidiaProvider (%s)",
                        get_env("ORQ_LLM_MODEL") or "nvidia/nemotron-3.5-bolt-e4b")
            _app_state["provider"] = NvidiaProvider(
                api_key=api_key,
                model=get_env("ORQ_LLM_MODEL") or "nvidia/nemotron-3.5-bolt-e4b",
            )
        else:
            logger.warning("NVIDIA_API_KEY no configurada: usando ScriptedProvider "
                           "(respuestas de prueba). Pon tu key en infra/local/.env")
            _app_state["provider"] = ScriptedProvider([])
    return _app_state["provider"]


def get_supervisor() -> Supervisor:
    """Obtiene o crea el Supervisor."""
    if "supervisor" not in _app_state:
        _app_state["supervisor"] = Supervisor(get_registry(), get_provider())
    return _app_state["supervisor"]


def set_provider(provider: LLMProvider):
    """Permite inyectar un proveedor (útil para tests)."""
    _app_state["provider"] = provider
    # Recrear supervisor con el nuevo proveedor
    _app_state["supervisor"] = Supervisor(get_registry(), provider)


# ---- Lifespan -----------------------------------------------------------------

if FASTAPI_AVAILABLE:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Startup
        logger.info("Iniciando API del orquestador...")
        # Pre-calentar registro
        get_registry()
        yield
        # Shutdown
        logger.info("Cerrando API del orquestador...")
else:
    lifespan = None


# ---- App FastAPI --------------------------------------------------------------


if FASTAPI_AVAILABLE:
    app = FastAPI(
        title="Orquestador Prosimos/BIMP",
        description="API unificada para orquestación de flujos de simulación de procesos",
        version="0.1.0",
        lifespan=lifespan,
    )
else:
    app = None


# ---- Endpoints ----------------------------------------------------------------

if FASTAPI_AVAILABLE:

    @app.get("/health", response_model=HealthResponse, tags=["sistema"])
    async def health():
        """Verificación de salud del servicio."""
        return HealthResponse()


    @app.get("/components", response_model=ComponentsResponse, tags=["sistema"])
    async def components():
        """Lista componentes disponibles y su estado de salud."""
        registry = get_registry()
        alive = registry.available()
        all_names = registry.names()
        components_list = []
        for name in all_names:
            health_data = alive.get(name)
            components_list.append(ComponentInfo(
                name=name,
                url=registry._urls.get(name, "desconocido"),
                healthy=health_data is not None,
                health_data=health_data,
            ))
        return ComponentsResponse(components=components_list)


    @app.post("/chat", response_model=ChatResponse, tags=["supervisor"])
    async def chat(request: ChatRequest):
        """Interacción conversacional síncrona con el Supervisor."""
        supervisor = get_supervisor()
        try:
            response_text = supervisor.chat(request.message, max_turns=request.max_turns)
            return ChatResponse(
                response=response_text,
                history=supervisor.messages,
            )
        except Exception as exc:
            logger.exception("Error en chat")
            raise HTTPException(status_code=500, detail=str(exc))


    @app.post("/runs", response_model=RunResponse, tags=["flujos"])
    async def create_run(request: RunRequest):
        """Ejecuta el flujo de referencia completo."""
        supervisor = get_supervisor()
        try:
            # Ejecutar flujo (puede pausarse en EN_DECISION)
            def on_decision(nodo):
                logger.info(f"Flujo pausado en decisión en nodo: {nodo}")

            resultados = supervisor.ejecutar_flujo(
                external_refs=request.external_refs,
                run_id=request.run_id,
                max_rondas=request.max_rondas,
                on_decision=on_decision,
            )

            # Determinar estado general del run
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

            run_id = request.run_id or list(resultados.values())[0].get("run_id", "desconocido")

            return RunResponse(
                run_id=run_id,
                status=run_status,
                resultados=resultados,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            logger.exception("Error ejecutando flujo")
            raise HTTPException(status_code=500, detail=str(exc))


    @app.get("/runs/{run_id}", response_model=RunResponse, tags=["flujos"])
    async def get_run(run_id: str):
        """Obtiene el estado de una corrida (si está en pausa, devuelve el estado actual)."""
        supervisor = get_supervisor()
        # Verificar si hay un flujo en pausa con este run_id
        paused_wf = supervisor._paused_workflows.get(run_id)
        if paused_wf:
            # Reconstruir resultados desde el workflow pausado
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
            return RunResponse(
                run_id=run_id,
                status="en_decision",
                resultados=resultados,
            )

        # Si no está en pausa, no podemos recuperar el estado histórico sin almacén
        raise HTTPException(status_code=404, detail=f"Run {run_id} no encontrado o no está en pausa")


    @app.post("/runs/{run_id}/decidir", response_model=RunResponse, tags=["flujos"])
    async def decidir_flujo(run_id: str, request: RunDecisionRequest):
        """Resuelve una decisión pendiente de modelo o simulador."""
        supervisor = get_supervisor()
        try:
            resultados = supervisor.ejecutar_flujo(
                decision_result=request.decision,
                run_id=run_id,
                model_ref=request.modelo,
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

            return RunResponse(
                run_id=run_id,
                status=run_status,
                resultados=resultados,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            logger.exception("Error reanudando flujo")
            raise HTTPException(status_code=500, detail=str(exc))


    @app.get("/artifacts/{run_id}/{artifact_id}", tags=["artefactos"])
    async def get_artifact(run_id: str, artifact_id: str):
        """Descarga un artefacto por referencia (requiere almacén de datos configurado)."""
        # NOTA: requiere implementación del almacén (LocalDiskStore o S3ArtifactStore)
        # Por ahora devuelve 501
        raise HTTPException(
            status_code=501,
            detail="Descarga de artefactos no implementada: requiere configurar ORQ_STORE_BACKEND",
        )


    # ---- Endpoint para inyectar proveedor (solo tests) -----------------------------


    @app.post("/_test/set_provider", tags=["testing"])
    async def set_test_provider(request: Request):
        """Inyecta un ScriptedProvider con guion para tests (SOLO TESTING)."""
        body = await request.json()
        script = body.get("script", [])
        provider = ScriptedProvider(script)
        set_provider(provider)
        return {"status": "provider inyectado", "script_len": len(script)}


    @app.post("/_test/clear_supervisor", tags=["testing"])
    async def clear_supervisor():
        """Limpia historial del Supervisor (SOLO TESTING)."""
        supervisor = get_supervisor()
        supervisor.clear_history()
        supervisor._paused_workflows.clear()
        return {"status": "historial limpiado"}


    # ---- WebSocket Endpoints ------------------------------------------------------


    @app.websocket("/ws/chat")
    async def ws_chat(websocket: WebSocket):
        """WebSocket para chat en tiempo real con el Supervisor."""
        await websocket_chat(websocket)


    @app.websocket("/ws/runs/{run_id}")
    async def ws_run(websocket: WebSocket, run_id: str):
        """WebSocket para trazas de ejecución de un run específico."""
        await websocket_run(websocket, run_id)


if __name__ == "__main__":
    if FASTAPI_AVAILABLE:
        import uvicorn
        uvicorn.run("orchestrator.api.app:app", host="0.0.0.0", port=8000, reload=True)
    else:
        print("FastAPI no disponible. Instala con: pip install fastapi uvicorn")