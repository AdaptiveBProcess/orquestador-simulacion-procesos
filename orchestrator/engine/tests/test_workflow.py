"""Tests del motor de flujos (8.5.1) y de la receta (8.5.2).

Cubre:
- validación de grafo (salidas duplicadas, entradas sin cubrir, ciclos),
- ejecución secuencial y manejo de estados,
- omisión de dependientes por fallos,
- run_id (generado o respetado),
- la receta FLOW_REFERENCE tiene pasos válidos.
"""
import unittest

from orchestrator.engine.workflow import FlowNode, Workflow, NodeState
from orchestrator.engine.flows import FLOW_REFERENCE


def _ref(artifact_id):
    return {"run_id": "run_20260101T000000Z", "artifact_id": artifact_id}


def _record(status="exitosa", outputs=None):
    return {"status": status, "task_id": "task_1", "run_id": "run_1",
            "outputs": outputs or {}}


class _FakeExecutor(object):
    """Executor simulado: devuelve registros fijos por tarea."""

    def __init__(self, tasks):
        self.calls = []  # (task, inputs, params, run_id)
        self.tasks = tasks

    def __call__(self, task, inputs=None, params=None, run_id=None):
        self.calls.append((task, inputs, params, run_id))
        if task not in self.tasks:
            raise Exception("tarea desconocida: %s" % task)
        return self.tasks[task]


class TestWorkflowValidation(unittest.TestCase):
    def test_salida_duplicada(self):
        a = FlowNode("a", "t1", outputs={"out": "x"})
        b = FlowNode("b", "t2", outputs={"out": "x"})
        wf = Workflow([a, b])
        self.assertTrue(any("producida por" in p for p in wf.validate()))

    def test_entrada_no_cubierta(self):
        a = FlowNode("a", "t1", outputs={"out": "x"})
        b = FlowNode("b", "t2", inputs={"param": "$x"}, outputs={})
        wf = Workflow([a, b])
        problemas = wf.validate(external_refs={"x": _ref("x")})
        self.assertEqual(problemas, [])

    def test_entrada_no_encontrada(self):
        a = FlowNode("a", "t1", inputs={"param": "$y"}, outputs={})
        wf = Workflow([a])
        problemas = wf.validate()
        self.assertTrue(any("nadie produce" in p for p in problemas))

    def test_parametro_externo_no_encontrado(self):
        a = FlowNode("a", "t1", params={"path": "$path"})
        wf = Workflow([a])
        problemas = wf.validate()
        self.assertTrue(any("valor externo path" in p for p in problemas))

    def test_ciclo_auto(self):
        a = FlowNode("a", "t1", inputs={"param": "$x"}, outputs={"out": "x"})
        wf = Workflow([a])
        problemas = wf.validate()
        self.assertTrue(any("ciclo" in p for p in problemas))


class TestWorkflowExecution(unittest.TestCase):
    def test_ejecucion_secuencial(self):
        tareas = {
            "t1": _record("exitosa", {"x": _ref("x")}),
            "t2": _record("exitosa", {"y": _ref("y")}),
        }
        executor = _FakeExecutor(tareas)
        a = FlowNode("a", "t1", inputs={}, outputs={"x": "x"})
        b = FlowNode("b", "t2", inputs={"param": "$x"}, outputs={"y": "y"})
        wf = Workflow([a, b], executor=executor)
        resultados = wf.run()
        self.assertEqual(a.state, NodeState.EXITOSA)
        self.assertEqual(b.state, NodeState.EXITOSA)
        self.assertIn("y", b.record["outputs"])

    def test_entrada_externa(self):
        executor = _FakeExecutor({"t1": _record("exitosa", {"x": _ref("x")})})
        a = FlowNode("a", "t1", inputs={}, outputs={"x": "x"})
        wf = Workflow([a], executor=executor, external_refs={"log": _ref("log")})
        wf.run()
        self.assertEqual(a.state, NodeState.EXITOSA)
        self.assertEqual(a.record["outputs"]["x"], _ref("x"))

    def test_resuelve_parametros_externos(self):
        executor = _FakeExecutor({"t1": _record("exitosa")})
        a = FlowNode("a", "t1", inputs={"log": "$log"},
                     params={"path": "$path", "variation": "$variation"})
        external_refs = {
            "log": _ref("log"),
            "path": "A >> B",
            "variation": "=1",
        }
        wf = Workflow([a], executor=executor, external_refs=external_refs)
        wf.run()
        self.assertEqual(executor.calls[0][2], {
            "path": "A >> B",
            "variation": "=1",
        })

    def test_omitido_por_fallo(self):
        executor = _FakeExecutor({"t1": _record("fallida", {"x": _ref("x")})})
        a = FlowNode("a", "t1", inputs={}, outputs={"x": "x"})
        b = FlowNode("b", "t2", inputs={"param": "$x"}, outputs={"y": "y"})
        wf = Workflow([a, b], executor=executor)
        wf.run()
        self.assertEqual(a.state, NodeState.FALLIDA)
        self.assertEqual(b.state, NodeState.OMITIDA)

    def test_run_error_si_grafo_invalido(self):
        a = FlowNode("a", "t1", outputs={"out": "x"})
        b = FlowNode("b", "t2", outputs={"out": "x"})
        wf = Workflow([a, b])
        with self.assertRaises(ValueError):
            wf.run()


class TestWorkflowRunId(unittest.TestCase):
    def test_genera_run_id_si_no_uno(self):
        executor = _FakeExecutor({"t1": _record("exitosa", {"x": _ref("x")})})
        a = FlowNode("a", "t1", inputs={}, outputs={"x": "x"})
        wf = Workflow([a], executor=executor)
        wf.run()
        self.assertIsNotNone(wf.run_id)
        self.assertTrue(wf.run_id.startswith("run_"))

    def test_respeta_run_id(self):
        executor = _FakeExecutor({"t1": _record("exitosa", {"x": _ref("x")})})
        a = FlowNode("a", "t1", inputs={}, outputs={"x": "x"})
        wf = Workflow([a], executor=executor, run_id="run_manual")
        wf.run()
        self.assertEqual(wf.run_id, "run_manual")


class TestFlowReceta(unittest.TestCase):
    def test_receta_no_vacia(self):
        self.assertGreater(len(FLOW_REFERENCE), 0)

    def test_receta_pasos_tienen_name_task(self):
        for paso in FLOW_REFERENCE:
            self.assertIn("name", paso)
            self.assertIn("task", paso)

    def test_receta_respeta_contrato(self):
        nombres = {p["name"] for p in FLOW_REFERENCE}
        # pasos clave del flujo de referencia del contrato
        for esperado in ("validar_regla", "entrenar", "generar", "simod_asis",
                         "simod_tobe", "fusionar", "prosimos", "bimp"):
            self.assertIn(esperado, nombres)

    def test_receta_sin_ciclos(self):
        nodos = []
        for paso in FLOW_REFERENCE:
            nodos.append(FlowNode(
                name=paso["name"], task=paso["task"],
                inputs=dict(paso.get("inputs") or {}),
                outputs=dict(paso.get("outputs") or {}),
            ))
        wf = Workflow(nodos)
        external_refs = {
            "log": _ref("log"),
            "config_asis": _ref("config_asis"),
            "config_tobe": _ref("config_tobe"),
            "path": "A >> B",
            "variation": "=1",
        }
        problemas = wf.validate(external_refs=external_refs)
        self.assertEqual(problemas, [], "grafo invalido: %s" % "; ".join(problemas))


class TestWorkflowDecisionPoint(unittest.TestCase):
    """Tests para el punto de decisión (8.6): EN_DECISION y reanudar()."""

    def test_decision_point_detiene_flujo_en_en_decision(self):
        """Un nodo con decision_point=True se detiene en EN_DECISION tras ejecutarse."""
        # fusionar es decision_point, prosimos y bimp dependen de fusionar
        tareas = {
            "merger.fusionar": _record("exitosa", {"fusionado": _ref("fusionado")}),
            "prosimos.simular": _record("exitosa", {"resultado": _ref("resultado_prosimos")}),
            "bimp.simular": _record("exitosa", {"resultado": _ref("resultado_bimp")}),
        }
        executor = _FakeExecutor(tareas)
        fusionar = FlowNode("fusionar", "merger.fusionar",
                           inputs={"asis": "$asis", "tobe": "$tobe", "regla": "$regla"},
                           outputs={"fusionado": "fusionado"},
                           decision_point=True)
        prosimos = FlowNode("prosimos", "prosimos.simular",
                           inputs={"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
                           outputs={"resultado": "resultado_prosimos"})
        bimp = FlowNode("bimp", "bimp.simular",
                       inputs={"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
                       outputs={"resultado": "resultado_bimp"})
        wf = Workflow([fusionar, prosimos, bimp], executor=executor,
                     external_refs={"asis": _ref("asis"), "tobe": _ref("tobe"),
                                   "regla": _ref("regla"), "modelo_tobe": _ref("modelo_tobe")})

        # Ejecutar - debería detenerse en EN_DECISION
        resultados = wf.run()
        self.assertEqual(resultados["fusionar"]["state"], NodeState.EN_DECISION)
        self.assertEqual(fusionar.state, NodeState.EN_DECISION)
        self.assertEqual(prosimos.state, NodeState.PENDIENTE)
        self.assertEqual(bimp.state, NodeState.PENDIENTE)
        self.assertTrue(fusionar.record.get("decision_point"))

    def test_reanudar_prosimos_continua_flujo(self):
        """reanudar('prosimos') ejecuta prosimos y omite bimp."""
        tareas = {
            "merger.fusionar": _record("exitosa", {"fusionado": _ref("fusionado")}),
            "prosimos.simular": _record("exitosa", {"resultado": _ref("resultado_prosimos")}),
            "bimp.simular": _record("exitosa", {"resultado": _ref("resultado_bimp")}),
        }
        executor = _FakeExecutor(tareas)
        fusionar = FlowNode("fusionar", "merger.fusionar",
                           inputs={"asis": "$asis", "tobe": "$tobe", "regla": "$regla"},
                           outputs={"fusionado": "fusionado"},
                           decision_point=True)
        prosimos = FlowNode("prosimos", "prosimos.simular",
                           inputs={"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
                           outputs={"resultado": "resultado_prosimos"})
        bimp = FlowNode("bimp", "bimp.simular",
                       inputs={"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
                       outputs={"resultado": "resultado_bimp"})
        wf = Workflow([fusionar, prosimos, bimp], executor=executor,
                     external_refs={"asis": _ref("asis"), "tobe": _ref("tobe"),
                                   "regla": _ref("regla"), "modelo_tobe": _ref("modelo_tobe")})

        # Ejecutar hasta el punto de decisión
        wf.run()
        self.assertEqual(fusionar.state, NodeState.EN_DECISION)

        # Reanudar con prosimos
        resultados = wf.reanudar("prosimos")
        self.assertEqual(fusionar.state, NodeState.EXITOSA)
        self.assertEqual(prosimos.state, NodeState.EXITOSA)
        self.assertEqual(bimp.state, NodeState.OMITIDA)
        self.assertIn("resultado", resultados["prosimos"]["record"]["outputs"])

    def test_reanudar_bimp_continua_flujo(self):
        """reanudar('bimp') ejecuta bimp y omite prosimos."""
        tareas = {
            "merger.fusionar": _record("exitosa", {"fusionado": _ref("fusionado")}),
            "prosimos.simular": _record("exitosa", {"resultado": _ref("resultado_prosimos")}),
            "bimp.simular": _record("exitosa", {"resultado": _ref("resultado_bimp")}),
        }
        executor = _FakeExecutor(tareas)
        fusionar = FlowNode("fusionar", "merger.fusionar",
                           inputs={"asis": "$asis", "tobe": "$tobe", "regla": "$regla"},
                           outputs={"fusionado": "fusionado"},
                           decision_point=True)
        prosimos = FlowNode("prosimos", "prosimos.simular",
                           inputs={"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
                           outputs={"resultado": "resultado_prosimos"})
        bimp = FlowNode("bimp", "bimp.simular",
                       inputs={"modelo": "$modelo_tobe", "fusionado": "$fusionado"},
                       outputs={"resultado": "resultado_bimp"})
        wf = Workflow([fusionar, prosimos, bimp], executor=executor,
                     external_refs={"asis": _ref("asis"), "tobe": _ref("tobe"),
                                   "regla": _ref("regla"), "modelo_tobe": _ref("modelo_tobe")})

        # Ejecutar hasta el punto de decisión
        wf.run()
        self.assertEqual(fusionar.state, NodeState.EN_DECISION)

        # Reanudar con bimp
        resultados = wf.reanudar("bimp")
        self.assertEqual(fusionar.state, NodeState.EXITOSA)
        self.assertEqual(bimp.state, NodeState.EXITOSA)
        self.assertEqual(prosimos.state, NodeState.OMITIDA)
        self.assertIn("resultado", resultados["bimp"]["record"]["outputs"])

    def test_reanudar_decision_invalida_lanza_error(self):
        """reanudar() con decisión inválida lanza ValueError."""
        tareas = {
            "merger.fusionar": _record("exitosa", {"fusionado": _ref("fusionado")}),
        }
        executor = _FakeExecutor(tareas)
        fusionar = FlowNode("fusionar", "merger.fusionar",
                           inputs={},  # sin inputs para este test
                           outputs={"fusionado": "fusionado"},
                           decision_point=True)
        prosimos = FlowNode("prosimos", "prosimos.simular",
                           inputs={}, outputs={})
        bimp = FlowNode("bimp", "bimp.simular",
                       inputs={}, outputs={})
        wf = Workflow([fusionar, prosimos, bimp], executor=executor)
        wf.run()
        with self.assertRaises(ValueError) as ctx:
            wf.reanudar("invalido")
        self.assertIn("decision invalida", str(ctx.exception).lower())

    def test_reanudar_sin_nodos_prosimos_bimp_lanza_error(self):
        """reanudar() falla si el flujo no tiene nodos prosimos y bimp."""
        tareas = {
            "merger.fusionar": _record("exitosa", {"fusionado": _ref("fusionado")}),
        }
        executor = _FakeExecutor(tareas)
        fusionar = FlowNode("fusionar", "merger.fusionar",
                           inputs={},  # sin inputs para este test
                           outputs={"fusionado": "fusionado"},
                           decision_point=True)
        wf = Workflow([fusionar], executor=executor)
        wf.run()
        with self.assertRaises(ValueError) as ctx:
            wf.reanudar("prosimos")
        self.assertIn("no contiene nodos prosimos y bimp", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
