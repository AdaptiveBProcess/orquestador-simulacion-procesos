"""Tests de los agentes por componente (fase 8.2).

Reutilizan el patrón del test de la base: servidor HTTP local que simula el
runtime. Aquí se prueba lo que cada agente añade: validación semántica,
tarea conversacional y explain(). No se levantan componentes reales.
"""
import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from orchestrator.clients.component import ComponentClientError
from orchestrator.clients.components.bimp import BimpClient
from orchestrator.clients.components.declarative import DeclarativeClient
from orchestrator.clients.components.merger import MergerClient
from orchestrator.clients.components.predictor import PredictorClient
from orchestrator.clients.components.prosimos import ProsimosClient
from orchestrator.clients.components.simod import SimodClient
from orchestrator.clients.components.trainer import TrainerClient

ROOT = Path(__file__).resolve().parents[2]

REF_LOG = {"run_id": "run_20261211T000000Z_01234567", "artifact_id": "art_20261211T000000Z_01234567"}
REF_MODELO = {"run_id": "run_20261211T000000Z_01234567", "artifact_id": "art_20261211T000000Z_23456789"}
REF_REGLA = {"run_id": "run_20261211T000000Z_01234567", "artifact_id": "art_20261211T000000Z_34567890"}


class _FakeService(ThreadingHTTPServer):
    """Simula el runtime: guarda la última tarea enviada y responde exitosa."""

    tasks = {}
    server_ref = None

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _ServiceHandler)
        self.last_body = None


class _ServiceHandler(BaseHTTPRequestHandler):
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
        path = self.path.split("?")[0]  # ignora query (?run_id=...)
        if path == "/capabilities":
            self._send(200, {"component": "?", "tasks": ["trainer.entrenar", "predictor.generar_log",
                                                         "simod.descubrir_asis", "simod.descubrir_tobe",
                                                         "merger.fusionar", "bimp.simular",
                                                         "prosimos.simular",
                                                         "declarative.validar_regla",
                                                         "declarative.explicar_resultado"]})
        elif path.startswith("/tasks/"):
            task_id = path.split("/tasks/")[1]
            record = self.server.tasks.get(task_id)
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
        self.server.last_body = body
        record = {"status": "en_ejecucion", "run_id": body["run_id"],
                  "task_id": body["task_id"], "task": body["task"]}
        self.server.tasks[body["task_id"]] = record
        threading.Timer(0.05, self._finish, args=(body["task_id"],)).start()
        self._send(202, record)

    @classmethod
    def _finish(cls, task_id):
        record = cls.server_ref.tasks.get(task_id)
        if record is None:
            return
        record["status"] = "exitosa"
        record["attributes"] = {"log_name": "PurchasingExample"}


def make_server():
    return _FakeService()


class ComponentClientsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_server()
        _ServiceHandler.server_ref = cls.server  # para _finish
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.last_body = None
        self.server.tasks.clear()
        url = "http://127.0.0.1:%d" % self.port
        self.trainer = TrainerClient(url, poll=0.02)
        self.predictor = PredictorClient(url, poll=0.02)
        self.simod = SimodClient(url, poll=0.02)
        self.merger = MergerClient(url, poll=0.02)
        self.bimp = BimpClient(url, poll=0.02)
        self.prosimos = ProsimosClient(url, poll=0.02)
        self.declarative = DeclarativeClient(url, poll=0.02)

    def last_task(self):
        return self.server.last_body["task"]

    # ---- Trainer --------------------------------------------------------------

    def test_trainer_entrenar_envia_tarea_correcta(self):
        self.trainer.entrenar(REF_LOG, params={"max_eval": 1}, timeout=5)
        self.assertEqual(self.last_task(), "trainer.entrenar")
        self.assertEqual(self.server.last_body["inputs"], {"log": REF_LOG})
        self.assertEqual(self.server.last_body["params"], {"max_eval": 1})

    def test_trainer_con_embeddings(self):
        ref_emb = dict(REF_LOG, artifact_id="art_20261211T000000Z_99999999")
        self.trainer.entrenar(REF_LOG, embeddings=ref_emb, timeout=5)
        self.assertEqual(self.server.last_body["inputs"]["embeddings"], ref_emb)

    def test_trainer_check_params(self):
        self.assertEqual(self.trainer.check_params({"model_family": "lstm"}), [])
        problems = self.trainer.check_params({"model_family": "transformer", "max_eval": 0})
        self.assertEqual(len(problems), 2)

    def test_trainer_check_inputs_log_requerido(self):
        problems = self.trainer.check_inputs({})
        self.assertTrue(any("`log`" in p for p in problems))
        self.assertEqual(self.trainer.check_inputs({"log": REF_LOG}), [])

    def test_trainer_explain_exitosa(self):
        record = self.trainer.entrenar(REF_LOG, timeout=5)
        texto = self.trainer.explain(record)
        self.assertIn("Modelo entrenado", texto)

    # ---- Predictor ------------------------------------------------------------

    def test_predictor_generar_log_envia_tarea_correcta(self):
        self.predictor.generar_log(REF_MODELO, REF_REGLA, timeout=5)
        self.assertEqual(self.last_task(), "predictor.generar_log")
        self.assertEqual(self.server.last_body["inputs"]["modelo"], REF_MODELO)
        self.assertEqual(self.server.last_body["inputs"]["regla"], REF_REGLA)

    def test_predictor_check_inputs_requiere_modelo_y_regla(self):
        problems = self.predictor.check_inputs({"modelo": REF_MODELO})
        self.assertTrue(any("`regla`" in p for p in problems))

    def test_predictor_rechaza_modelo_parcial_antes_de_enviar(self):
        problems = self.predictor.check_inputs(
            {"modelo": REF_MODELO, "regla": REF_REGLA},
            model_metadata={"status": "parcial"},
        )
        self.assertTrue(any("parcial" in p for p in problems))

    def test_predictor_check_params_variante_invalida(self):
        problems = self.predictor.check_params({"variante": "GPT-5"})
        self.assertEqual(len(problems), 1)
        self.assertEqual(self.predictor.check_params({"variante": "Arg Max"}), [])

    # ---- Simod ------------------------------------------------------------------

    def test_simod_escenario_elige_tarea(self):
        ref_cfg = dict(REF_LOG, artifact_id="art_20261211T000000Z_44444444")
        self.simod.descubrir(REF_LOG, ref_cfg, escenario="AS-IS", timeout=5)
        self.assertEqual(self.last_task(), "simod.descubrir_asis")
        self.simod.descubrir(REF_LOG, ref_cfg, escenario="TO-BE", timeout=5)
        self.assertEqual(self.last_task(), "simod.descubrir_tobe")

    def test_simod_check_inputs_requiere_config(self):
        problems = self.simod.check_inputs({"log": REF_LOG})
        self.assertTrue(any("`config`" in p for p in problems))

    # ---- Merger -------------------------------------------------------------------

    def test_merger_fusionar_envia_tres_entradas(self):
        ref_asis = dict(REF_LOG, artifact_id="art_20261211T000000Z_55555555")
        ref_tobe = dict(REF_LOG, artifact_id="art_20261211T000000Z_66666666")
        self.merger.fusionar(ref_asis, ref_tobe, REF_REGLA, timeout=5)
        self.assertEqual(self.last_task(), "merger.fusionar")
        self.assertEqual(set(self.server.last_body["inputs"]), {"asis", "tobe", "regla"})

    def test_merger_sin_parametros(self):
        problems = self.merger.check_params({"total_cases": 5})
        self.assertTrue(any("no admite parámetros" in p for p in problems))

    def test_merger_valida_escenarios(self):
        problems = self.merger.check_inputs(
            {"asis": dict(REF_LOG), "tobe": dict(REF_LOG), "regla": dict(REF_LOG)},
            asis_metadata={"scenario": "TO-BE"},
        )
        self.assertTrue(any("AS-IS" in p for p in problems))

    # ---- BIMP / Prosimos ------------------------------------------------------------

    def test_bimp_y_prosimos_validan_total_cases(self):
        for agent in (self.bimp, self.prosimos):
            problems = agent.check_params({"total_cases": 0})
            self.assertEqual(len(problems), 1, agent.name)

    def test_bimp_simular_envia_tarea(self):
        ref_fus = dict(REF_LOG, artifact_id="art_20261211T000000Z_77777777")
        self.bimp.simular(REF_MODELO, ref_fus, timeout=5)
        self.assertEqual(self.last_task(), "bimp.simular")

    def test_prosimos_simular_envia_tarea(self):
        ref_fus = dict(REF_LOG, artifact_id="art_20261211T000000Z_77777777")
        self.prosimos.simular(REF_MODELO, ref_fus, timeout=5)
        self.assertEqual(self.last_task(), "prosimos.simular")

    def test_bimp_valida_escenario_tobe(self):
        problems = self.bimp.check_inputs(
            {"modelo": dict(REF_LOG), "fusionado": dict(REF_LOG)},
            tobe_metadata={"scenario": "AS-IS"},
        )
        self.assertTrue(any("TO-BE" in p for p in problems))

    # ---- Declarative -------------------------------------------------------------------

    def test_declarative_validar_regla(self):
        record = self.declarative.validar_regla("A >> B", log_name="PurchasingExample", timeout=5)
        self.assertEqual(self.last_task(), "declarative.validar_regla")
        self.assertEqual(self.server.last_body["params"]["path"], "A >> B")
        self.assertEqual(self.server.last_body["params"]["log_name"], "PurchasingExample")
        self.assertEqual(record["status"], "exitosa")

    def test_declarative_explicar_resultado(self):
        ref_gen = dict(REF_LOG, artifact_id="art_20261211T000000Z_88888888")
        self.declarative.explicar_resultado(REF_REGLA, ref_gen, timeout=5)
        self.assertEqual(self.last_task(), "declarative.explicar_resultado")
        self.assertEqual(set(self.server.last_body["inputs"]), {"regla", "generado"})

    def test_declarative_check_inputs_explicar_requiere_generado(self):
        problems = self.declarative.check_inputs({"regla": dict(REF_LOG)},
                                                 task="declarative.explicar_resultado")
        self.assertTrue(any("`generado`" in p for p in problems))

    # ---- todos los agentes ----------------------------------------------------------

    def test_siete_agentes_con_capacidades(self):
        for agent in (self.trainer, self.predictor, self.simod, self.merger,
                      self.bimp, self.prosimos, self.declarative):
            ficha = agent.capabilities()
            self.assertIn("tasks", ficha)
            self.assertTrue(agent.has_task("%s." % agent.name) or ficha["tasks"])


if __name__ == "__main__":
    unittest.main()
