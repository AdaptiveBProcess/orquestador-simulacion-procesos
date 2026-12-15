"""API unificada del orquestador (fase 8.6.3).

Expone endpoints HTTP y WebSocket para interactuar con el Supervisor
y el motor de flujos.
"""
try:
    from .app import app
except ImportError:
    app = None

__all__ = ["app"]