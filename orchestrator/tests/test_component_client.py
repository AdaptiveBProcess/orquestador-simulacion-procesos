"""Tests del cliente HTTP base para servicios de componentes.

Simulan el servicio del runtime con un servidor HTTP local (ThreadingHTTPServer)
que responde como shared/runtime/http_service.py: POST /tasks (202), GET /tasks/...
y GET /capabilities. No se levanta ningún componente real.
"""
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from orchestrator.clients.component import ComponentClientError, ComponentClient

FICHA_PATH = Path("components/trainer/agent/capabilities.md")


class _FakeService(BaseHTTPRequestHandler):
    """Servicio falso: obece comportamiento clave del runtime (HTTP.md)."""

    protocol_version = "HTTP/1.0"

    # estado mutable de clase, lo ajustan los tests
    tasks = {}
    capabilities = {"component": "trainer", "tasks": ["trainer.entrenar"]}
    reject_submit = None      # (estado, payload) para forzar rechazo del submit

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
        if self.path == "/capabilities":
            self._send(200, self.capabilities)
        elif self.path == "/health":
            self._send(200, {"status": "ok"})
        elif self.path.startswith("/tasks/"):
            task_id = self.path.split("/tasks/")[1].split("?")[0]
            record = self.tasks.get(task_id)
            if record is None:
                self._send(404, {"error": {"code": "task_not_found", "message": task_id}})
            else:
                self._send(200, record)
        else:
            self._send(404, {"error": {"code": "not_found", "message": self.path}})

    def do_POST(self):
        if self.path != "/tasks":
            self._send(404, {"error": {"code": "not_found", "message": self.path}})
            return
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        if self.reject_submit:
            status, payload = self.reject_submit
            self._send(status, payload)
            return
        record = {
            "status": "en_cola",
            "run_id": body["run_id"],
            "task_id": body["task_id"],
            "task": body["task"],
        }
        self.tasks[body["task_id"]] = record
        # Simula el avance: en_ejecucion -> exitosa tras la primera consulta.
        threading.Timer(0.1, self._advance, args=(body["task_id"],)).start()
        self._send(202, record)

    @classmethod
    def _advance(cls, task_id):
        record = cls.tasks.get(task_id)
        if record is None:
            return
        record["status"] = "en_ejecucion"
        record["progress"] = ["el entrenamiento sigue en ejecución (10 s)"]
        time.sleep(0.2)
        record["status"] = "exitosa"
        record["outputs"] = {"modelo": {"run_id": record["run_id"],
                                        "artifact_id": "art_20261211T000000Z_01234567"}}


class _TrainerClient(ComponentClient):
    name = "trainer"
    capabilities_path = FICHA_PATH


class ComponentClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeService)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _FakeService.tasks = {}
        _FakeService.reject_submit = None
        self.client = _TrainerClient("http://127.0.0.1:%d" % self.port, poll=0.05)

    def test_capabilities_from_service(self):
        ficha = self.client.capabilities()
        self.assertEqual(ficha["tasks"], ["trainer.entrenar"])
        self.assertTrue(self.client.has_task("trainer.entrenar"))
        self.assertFalse(self.client.has_task("predictor.generar_log"))

    def test_capabilities_fallback_to_markdown(self):
        # Servicio caído: la ficha se toma del .md local del componente.
        caido = _TrainerClient("http://127.0.0.1:1")
        ficha = caido.capabilities()
        self.assertEqual(ficha["source"], "markdown")
        self.assertIn("trainer.entrenar", ficha["tasks"])

    def test_submit_and_run_success(self):
        record = self.client.run("trainer.entrenar",
                                inputs={"log": {"run_id": "run_20261211T000000Z_01234567",
                                                "artifact_id": "art_20261211T000000Z_01234567"}},
                                params={"max_eval": 1}, timeout=5)
        self.assertEqual(record["status"], "exitosa")
        self.assertIn("modelo", record["outputs"])

    def test_run_reports_progress(self):
        seen = []
        self.client.run("trainer.entrenar", timeout=5, on_progress=seen.append)
        self.assertTrue(any("en ejecución" in m for m in seen), seen)

    def test_submit_rejected_raises(self):
        _FakeService.reject_submit = (400, {"error": {"code": "invalid_request",
                                                      "message": "campo desconocido"}})
        with self.assertRaises(ComponentClientError) as caught:
            self.client.run("trainer.entrenar", timeout=5)
        self.assertEqual(caught.exception.code, "submit_rejected")

    def test_invalid_ids_rejected_locally(self):
        with self.assertRaises(ComponentClientError) as caught:
            self.client.submit("trainer.entrenar", run_id="run_malo", task_id=None)
        self.assertEqual(caught.exception.code, "invalid_id")

    def test_wait_timeout_keeps_task_running(self):
        _FakeService.tasks["task_20261211T000000Z_01234567"] = {
            "status": "en_ejecucion", "run_id": "run_20261211T000000Z_01234567",
        }
        with self.assertRaises(ComponentClientError) as caught:
            self.client.wait_task("task_20261211T000000Z_01234567", timeout=0.2)
        self.assertEqual(caught.exception.code, "wait_timeout")
        # La tarea sigue registrada en el servicio (no se cancela desde el agente).
        record = self.client.get_task("task_20261211T000000Z_01234567")
        self.assertEqual(record["status"], "en_ejecucion")

    def test_task_not_found(self):
        with self.assertRaises(ComponentClientError) as caught:
            self.client.get_task("task_20261211T000000Z_ffffffff")
        self.assertEqual(caught.exception.code, "task_not_found")

    def test_tools_generated_from_capabilities(self):
        tools = self.client.tools()
        self.assertIn("trainer.entrenar", tools)
        self.assertEqual(tools["trainer.entrenar"].__name__, "trainer_entrenar")
        record = tools["trainer.entrenar"](timeout=5)
        self.assertEqual(record["status"], "exitosa")

    def test_unreachable_service(self):
        caido = _TrainerClient("http://127.0.0.1:1")
        with self.assertRaises(ComponentClientError) as caught:
            caido.run("trainer.entrenar", timeout=1)
        self.assertEqual(caught.exception.code, "service_unreachable")

    def test_subclass_must_define_name(self):
        class SinNombre(ComponentClient):
            capabilities_path = FICHA_PATH
        with self.assertRaises(ComponentClientError):
            SinNombre("http://127.0.0.1:%d" % self.port)

    def test_health(self):
        self.assertEqual(self.client.health()["status"], "ok")


if __name__ == "__main__":
    unittest.main()
