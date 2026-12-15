"""Tests de la API HTTP y WebSocket (fase 8.6.5).

Usa TestClient de FastAPI con ScriptedProvider y ComponentClientRegistry simulado.
NOTA: Si FastAPI no está disponible, los tests se saltan.
"""
import json
import unittest
import sys
from unittest.mock import patch, MagicMock

# Intentar importar FastAPI; si no está disponible, saltar tests
try:
    from fastapi.testclient import TestClient
    FASTAPI_AVAILABLE = True
except ImportError:
    FASTAPI_AVAILABLE = False
    TestClient = None

from orchestrator.agents.providers.llm_provider import LLMReply, ScriptedProvider
from orchestrator.clients.component_registry import ComponentClientRegistry
from orchestrator.agents.supervisor import Supervisor
from orchestrator.engine.workflow import NodeState

# Import condicional de la app (requiere fastapi)
if FASTAPI_AVAILABLE:
    from orchestrator.api.app import app, get_registry, get_provider, get_supervisor, set_provider
else:
    app = None
    get_registry = get_provider = get_supervisor = set_provider = None


def make_test_client(provider=None, registry=None):
    """Crea TestClient con proveedor y registro de prueba."""
    if not FASTAPI_AVAILABLE:
        raise unittest.SkipTest("FastAPI no disponible")
    # Configurar estado global
    if registry is not None:
        import orchestrator.api.app as app_module
        app_module._app_state["registry"] = registry
    if provider is not None:
        set_provider(provider)
    else:
        set_provider(ScriptedProvider([]))
    return TestClient(app)


# ---- Dobles de prueba ---------------------------------------------------------


# ---- Dobles de prueba ---------------------------------------------------------


class _FakeComponentClient(object):
    """Agente mínimo para tests."""
    def __init__(self, component):
        self.name = component

    def explain(self, record):
        return "Resumen de %s: estado %s" % (self.name, record.get("status"))


class _FakeRegistry(object):
    """Registro mínimo para tests."""
    def __init__(self, components=("trainer",), tasks=None):
        self._components = tuple(components)
        self._tasks = list(tasks) if tasks is not None else ["%s.entrenar" % self._components[0]]
        self._calls = []
        self._fail_with = None
        self._urls = {c: "http://localhost:8000" for c in components}
        self._health = {c: {"status": "ok"} for c in components}

    def names(self):
        return sorted(self._components)

    def get(self, name):
        if name not in self._components:
            from orchestrator.clients.component import ComponentClientError
            raise ComponentClientError("unknown_component", "no hay agente para %r" % name)
        return _FakeComponentClient(name)

    def available(self):
        return dict(self._health)

    def tool_catalog(self):
        return [{"component": name, "tasks": self._tasks, "description": "Componente de prueba %s" % name}
                for name in self._components]

    def call(self, task, inputs=None, params=None, run_id=None, **kwargs):
        self._calls.append((task, inputs, params, run_id))
        if self._fail_with is not None:
            raise self._fail_with
        return {
            "status": "exitosa",
            "task_id": "task_20260101T000000Z_deadbeef",
            "run_id": run_id or "run_20260101T000000Z_deadbeef",
            "outputs": {"modelo": {"run_id": "run_20260101T000000Z_deadbeef", "artifact_id": "art_20260101T000000Z_deadbeef"}},
        }

    def tools(self):
        return {t: (lambda *a, **k: {}) for t in self._tasks}

    def get_calls(self):
        return list(self._calls)

    def fail_next_call_with(self, exc):
        self._fail_with = exc


def make_test_client(provider=None, registry=None):
    """Crea TestClient con proveedor y registro de prueba."""
    # Configurar estado global
    if registry is not None:
        import orchestrator.api.app as app_module
        app_module._app_state["registry"] = registry
    if provider is not None:
        set_provider(provider)
    else:
        set_provider(ScriptedProvider([]))
    return TestClient(app)


# ---- Tests --------------------------------------------------------------------


@unittest.skipIf(not FASTAPI_AVAILABLE, "FastAPI no disponible")
class APIHealthTests(unittest.TestCase):
    def setUp(self):
        self.client = make_test_client()

    def test_health_endpoint(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertIn("version", data)


@unittest.skipIf(not FASTAPI_AVAILABLE, "FastAPI no disponible")
class APIComponentsTests(unittest.TestCase):
    def setUp(self):
        self.registry = _FakeRegistry(("trainer", "predictor"))
        self.client = make_test_client(registry=self.registry)

    def test_components_endpoint(self):
        resp = self.client.get("/components")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("components", data)
        self.assertEqual(len(data["components"]), 2)
        names = [c["name"] for c in data["components"]]
        self.assertIn("trainer", names)
        self.assertIn("predictor", names)
        for c in data["components"]:
            self.assertIn("healthy", c)
            self.assertIn("url", c)
            self.assertIn("health_data", c)


@unittest.skipIf(not FASTAPI_AVAILABLE, "FastAPI no disponible")
class APIChatTests(unittest.TestCase):
    def setUp(self):
        self.registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        self.provider = ScriptedProvider([
            LLMReply(text="Hola, ¿en qué te ayudo?"),
        ])
        self.client = make_test_client(provider=self.provider, registry=self.registry)

    def test_chat_endpoint_respuesta_directa(self):
        resp = self.client.post("/chat", json={"message": "Hola", "max_turns": 5})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("response", data)
        self.assertIn("history", data)
        self.assertEqual(data["response"], "Hola, ¿en qué te ayudo?")

    def test_chat_endpoint_tool_calling(self):
        provider = ScriptedProvider([
            LLMReply(text="Voy a entrenar.", tool_calls=[
                {"id": "tc_1", "name": "trainer_entrenar",
                 "arguments": {"inputs": {"log": {"run_id": "r1", "artifact_id": "a1"}},
                               "params": {"max_eval": 1}}},
            ]),
            LLMReply(text="Modelo entrenado."),
        ])
        client = make_test_client(provider=provider, registry=self.registry)

        resp = client.post("/chat", json={"message": "Entrena el log", "max_turns": 5})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["response"], "Modelo entrenado.")


@unittest.skipIf(not FASTAPI_AVAILABLE, "FastAPI no disponible")
class APIRunsTests(unittest.TestCase):
    def setUp(self):
        self.registry = _FakeRegistry(
            ("trainer", "predictor", "simod", "merger", "prosimos", "bimp", "declarative"),
            ["trainer.entrenar", "predictor.generar_log", "simod.descubrir_asis",
             "simod.descubrir_tobe", "merger.fusionar", "prosimos.simular", "bimp.simular",
             "declarative.validar_regla"]
        )
        self.provider = ScriptedProvider([])
        self.client = make_test_client(provider=self.provider, registry=self.registry)

    def test_create_run_pausa_para_elegir_modelo(self):
        """El flujo espera la elección de modelo antes de iniciar tareas."""
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        resp = self.client.post("/runs", json={"external_refs": refs})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("run_id", data)
        self.assertIn("status", data)
        self.assertIn("resultados", data)
        self.assertEqual(data["status"], "en_decision")
        self.assertEqual(data["resultados"]["seleccionar_modelo"]["state"], "en_decision")
        self.assertEqual(self.registry.get_calls(), [])

    def test_create_run_con_run_id_propio(self):
        """Permite pasar run_id personalizado."""
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        resp = self.client.post("/runs", json={"external_refs": refs, "run_id": "run_mi_corrida"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["run_id"], "run_mi_corrida")

    def test_get_run_pausado(self):
        """Recupera estado de run en pausa."""
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        create_resp = self.client.post("/runs", json={"external_refs": refs, "run_id": "run_test_123"})
        self.assertEqual(create_resp.status_code, 200)

        get_resp = self.client.get("/runs/run_test_123")
        self.assertEqual(get_resp.status_code, 200)
        data = get_resp.json()
        self.assertEqual(data["run_id"], "run_test_123")
        self.assertEqual(data["status"], "en_decision")
        self.assertIn("resultados", data)

    def test_get_run_no_existente(self):
        """Run no en pausa devuelve 404."""
        resp = self.client.get("/runs/run_no_existe")
        self.assertEqual(resp.status_code, 404)


@unittest.skipIf(not FASTAPI_AVAILABLE, "FastAPI no disponible")
class APIDecidirSimuladorTests(unittest.TestCase):
    def setUp(self):
        self.registry = _FakeRegistry(
            ("trainer", "predictor", "simod", "merger", "prosimos", "bimp", "declarative"),
            ["trainer.entrenar", "predictor.generar_log", "simod.descubrir_asis",
             "simod.descubrir_tobe", "merger.fusionar", "prosimos.simular", "bimp.simular",
             "declarative.validar_regla"]
        )
        self.provider = ScriptedProvider([])
        self.client = make_test_client(provider=self.provider, registry=self.registry)

    def _create_run(self, run_id):
        response = self._create_model_paused_run(run_id)
        self.assertEqual(response.status_code, 200)
        model_response = self.client.post(
            "/runs/%s/decidir" % run_id,
            json={"decision": "entrenar", "run_id": run_id},
        )
        self.assertEqual(model_response.status_code, 200)
        self.assertEqual(model_response.json()["status"], "en_decision")

    def _create_model_paused_run(self, run_id):
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        return self.client.post(
            "/runs", json={"external_refs": refs, "run_id": run_id},
        )

    def test_decidir_modelo_preentrenado(self):
        run_id = "run_preentrenado_api"
        self._create_model_paused_run(run_id)
        model_ref = {
            "run_id": "run_20260101T000000Z_deadbeef",
            "artifact_id": "art_20260101T000000Z_deadbeef",
        }
        response = self.client.post(
            "/runs/%s/decidir" % run_id,
            json={
                "decision": "modelo_preentrenado",
                "run_id": run_id,
                "modelo": model_ref,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "en_decision")
        calls = self.registry.get_calls()
        self.assertNotIn("trainer.entrenar", [call[0] for call in calls])
        predictor_call = next(call for call in calls if call[0] == "predictor.generar_log")
        self.assertEqual(predictor_call[1]["modelo"], model_ref)

    def test_decidir_modelo_preentrenado_requiere_modelo(self):
        run_id = "run_preentrenado_sin_modelo"
        self._create_model_paused_run(run_id)
        response = self.client.post(
            "/runs/%s/decidir" % run_id,
            json={"decision": "modelo_preentrenado", "run_id": run_id},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("referencia válida", response.json()["detail"])

    def test_no_permite_decidir_simulador_antes_del_modelo(self):
        run_id = "run_simulador_antes_modelo"
        self._create_model_paused_run(run_id)
        response = self.client.post(
            "/runs/%s/decidir" % run_id,
            json={"decision": "prosimos", "run_id": run_id},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("decisión de simulador", response.json()["detail"])

    def test_decidir_prosimos(self):
        """Reanuda flujo con decisión Prosimos."""
        self._create_run("run_decidir_1")

        decide_resp = self.client.post("/runs/run_decidir_1/decidir", json={"decision": "prosimos", "run_id": "run_decidir_1"})
        self.assertEqual(decide_resp.status_code, 200)
        data = decide_resp.json()
        self.assertEqual(data["run_id"], "run_decidir_1")
        self.assertIn("resultados", data)
        # Verificar que prosimos se ejecutó y bimp se omitió
        self.assertEqual(data["resultados"]["prosimos"]["state"], "exitosa")
        self.assertEqual(data["resultados"]["bimp"]["state"], "omitida")

    def test_decidir_bimp(self):
        """Reanuda flujo con decisión BIMP."""
        self._create_run("run_decidir_2")

        decide_resp = self.client.post("/runs/run_decidir_2/decidir", json={"decision": "bimp", "run_id": "run_decidir_2"})
        self.assertEqual(decide_resp.status_code, 200)
        data = decide_resp.json()
        self.assertEqual(data["run_id"], "run_decidir_2")
        self.assertEqual(data["resultados"]["bimp"]["state"], "exitosa")
        self.assertEqual(data["resultados"]["prosimos"]["state"], "omitida")

    def test_decidir_invalido(self):
        """Decisión inválida devuelve 400."""
        self._create_run("run_decidir_3")

        decide_resp = self.client.post("/runs/run_decidir_3/decidir", json={"decision": "invalido", "run_id": "run_decidir_3"})
        self.assertEqual(decide_resp.status_code, 400)
        self.assertIn("decision debe ser", decide_resp.json()["detail"].lower())

    def test_decidir_run_no_pausado(self):
        """Reanudar run que no está en pausa devuelve error."""
        decide_resp = self.client.post("/runs/run_no_existe/decidir", json={"decision": "prosimos", "run_id": "run_no_existe"})
        self.assertEqual(decide_resp.status_code, 400)


@unittest.skipIf(not FASTAPI_AVAILABLE, "FastAPI no disponible")
class APIArtifactsTests(unittest.TestCase):
    def setUp(self):
        self.client = make_test_client()

    def test_get_artifact_not_implemented(self):
        """Endpoint de artefactos devuelve 501."""
        resp = self.client.get("/artifacts/run_123/art_456")
        self.assertEqual(resp.status_code, 501)
        self.assertIn("no implementada", resp.json()["detail"].lower())


@unittest.skipIf(not FASTAPI_AVAILABLE, "FastAPI no disponible")
class APITestingEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.client = make_test_client()

    def test_set_provider_endpoint(self):
        """Inyecta proveedor para tests."""
        resp = self.client.post("/_test/set_provider", json={"script": []})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "provider inyectado")

    def test_clear_supervisor_endpoint(self):
        """Limpia historial del supervisor."""
        resp = self.client.post("/_test/clear_supervisor")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "historial limpiado")


if __name__ == "__main__":
    unittest.main()