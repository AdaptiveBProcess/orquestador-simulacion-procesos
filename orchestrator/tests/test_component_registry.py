"""Tests del registro de clientes de componentes.

Un servidor HTTP local por componente, en puertos efímeros; el registro se
configura con esas URLs. Cada "servicio" responde /health, /capabilities y
(los que hacen falta) /tasks, como el runtime real.
"""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from orchestrator.clients.component import ComponentClientError
from orchestrator.clients.component_registry import ComponentClientRegistry, DEFAULT_URLS, COMPONENT_CLIENTS
from orchestrator.clients.components.trainer import TrainerClient

FICHAS = {
    "trainer": ["trainer.entrenar"],
    "predictor": ["predictor.generar_log"],
    "simod": ["simod.descubrir_asis", "simod.descubrir_tobe"],
    "merger": ["merger.fusionar"],
    "bimp": ["bimp.simular"],
    "prosimos": ["prosimos.simular"],
    "declarative": ["declarative.validar_regla", "declarative.explicar_resultado"],
}


class _Handler(BaseHTTPRequestHandler):
    """Servicio falso de un componente; el estado vive en self.server."""

    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if self.server.caido:
            self.close_connection = True
            return
        if path == "/health":
            self._send(200, {"status": "ok", "component": self.server.component})
        elif path == "/capabilities":
            self._send(200, {"component": self.server.component,
                             "tasks": FICHAS.get(self.server.component, [])})
        elif path.startswith("/tasks/"):
            record = self.server.tasks.get(path.split("/tasks/")[1])
            if record is None:
                self._send(404, {"error": {"code": "task_not_found", "message": path}})
            else:
                self._send(200, record)
        else:
            self._send(404, {"error": {"code": "not_found", "message": self.path}})

    def do_POST(self):
        if self.server.caido or self.path != "/tasks":
            self._send(404, {"error": {"code": "not_found", "message": self.path}})
            return
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        record = {"status": "exitosa", "run_id": body["run_id"],
                  "task_id": body["task_id"], "task": body["task"],
                  "attributes": {"log_name": "PurchasingExample"}}
        self.server.tasks[body["task_id"]] = record
        self._send(202, record)


class _FakeService(ThreadingHTTPServer):
    """Un componente simulado; caido=True cierra las conexiones (servicio muerto)."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.component = None
        self.caido = False
        self.tasks = {}


class RegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servers = {}
        cls.urls = {}
        for name in sorted(COMPONENT_CLIENTS):
            server = _FakeService()
            server.component = name
            cls.servers[name] = server
            cls.urls[name] = "http://127.0.0.1:%d" % server.server_address[1]
        cls.threads = [threading.Thread(target=s.serve_forever, daemon=True)
                       for s in cls.servers.values()]
        for thread in cls.threads:
            thread.start()

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers.values():
            server.shutdown()
            server.server_close()

    def setUp(self):
        for server in self.servers.values():
            server.caido = False
        self.registry = ComponentClientRegistry(urls=dict(self.urls))

    # ---- localización ---------------------------------------------------------

    def test_get_devuelve_cliente_del_componente(self):
        self.assertIsInstance(self.registry.get("trainer"), TrainerClient)

    def test_get_cachea(self):
        self.assertIs(self.registry.get("bimp"), self.registry.get("bimp"))

    def test_get_componente_desconocido(self):
        with self.assertRaises(ComponentClientError) as caught:
            self.registry.get("chatgpt")
        self.assertEqual(caught.exception.code, "unknown_component")

    def test_urls_desconocidas_rechazadas(self):
        with self.assertRaises(ComponentClientError):
            ComponentClientRegistry(urls={"no_existe": "http://x:1"})

    def test_default_urls_cubren_los_siete(self):
        self.assertEqual(set(DEFAULT_URLS), set(COMPONENT_CLIENTS))
        self.assertEqual(len(DEFAULT_URLS), 7)

    def test_names(self):
        self.assertEqual(set(self.registry.names()), set(COMPONENT_CLIENTS))

    # ---- salud ------------------------------------------------------------------

    def test_available_devuelve_los_vivos(self):
        alive = self.registry.available()
        self.assertEqual(set(alive), set(self.urls))
        self.assertEqual(alive["trainer"]["status"], "ok")

    def test_available_omite_caidos(self):
        self.servers["bimp"].caido = True
        alive = self.registry.available()
        self.assertNotIn("bimp", alive)
        self.assertIn("trainer", alive)

    def test_require_falla_si_caido(self):
        self.servers["trainer"].caido = True
        with self.assertRaises(ComponentClientError) as caught:
            self.registry.require("trainer")
        self.assertEqual(caught.exception.code, "service_unreachable")

    def test_require_ok_si_vivo(self):
        self.assertIs(self.registry.require("merger"), self.registry.get("merger"))

    # ---- despacho -----------------------------------------------------------------

    def test_call_despacha_al_agente_correcto(self):
        record = self.registry.call("trainer.entrenar", inputs={"log": {"run_id": "run_20261211T000000Z_01234567",
                                                                        "artifact_id": "art_20261211T000000Z_01234567"}},
                                    timeout=5)
        self.assertEqual(record["status"], "exitosa")
        self.assertEqual(record["task"], "trainer.entrenar")

    def test_call_rechaza_tarea_desconocida(self):
        with self.assertRaises(ComponentClientError) as caught:
            self.registry.call("trainer.no_existe")
        self.assertEqual(caught.exception.code, "unknown_task")

    def test_call_rechaza_tarea_sin_punto(self):
        with self.assertRaises(ComponentClientError) as caught:
            self.registry.call("entrenar")
        self.assertEqual(caught.exception.code, "invalid_task")

    def test_has_task_via_registry(self):
        client = self.registry.get("simod")
        self.assertTrue(client.has_task("simod.descubrir_asis"))
        self.assertFalse(client.has_task("simod.entrenar"))

    # ---- catálogo de tools -----------------------------------------------------------

    def test_tools_de_todos_los_componentes(self):
        tools = self.registry.tools()
        self.assertIn("trainer.entrenar", tools)
        self.assertIn("declarative.explicar_resultado", tools)
        self.assertEqual(len(tools), 9)  # 1+1+2+1+1+1+2

    def test_tools_limitadas_a_vivos(self):
        self.servers["predictor"].caido = True
        alive = self.registry.available()
        tools = self.registry.tools(only=alive)
        self.assertNotIn("predictor.generar_log", tools)
        self.assertIn("trainer.entrenar", tools)

    def test_tool_catalog(self):
        catalog = self.registry.tool_catalog()
        self.assertEqual(len(catalog), 7)
        simod = next(item for item in catalog if item["component"] == "simod")
        self.assertEqual(simod["tasks"], ["simod.descubrir_asis", "simod.descubrir_tobe"])


if __name__ == "__main__":
    unittest.main()
