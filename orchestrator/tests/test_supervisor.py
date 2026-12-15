"""Tests del Supervisor y del proveedor LLM (fase 8.4).

Todo corre sin red: el proveedor se simula con `ScriptedProvider` (guion de
respuestas) y el registro con un doble que imita la API de `ComponentClientRegistry`
(get/available/tool_catalog/call/names) sin levantar servicios.

Cubre:
- bucle de tool calling (1 y varias vueltas, varias tools por vuelta),
- errores de tarea y de herramienta desconocida como mensaje `tool`,
- system prompt y esquema de tools,
- historial y clear_history,
- límite de turnos,
- errores del proveedor envueltos en LLMProviderError,
- proveedor desconocido en el constructor,
- ScriptedProvider (guion, agotamiento, arguments en str/dict).
"""
import json
import unittest

from orchestrator.clients.component import ComponentClientError
from orchestrator.agents.providers.llm_provider import (
    LLMProviderError,
    LLMReply,
    ScriptedProvider,
)
from orchestrator.clients.component_registry import ComponentClientRegistry
from orchestrator.agents.supervisor import Supervisor


# ---------------------------------------------------------------------------
# Dobles de prueba
# ---------------------------------------------------------------------------

class _FakeComponentClient(object):
    """Agente mínimo: solo lo que el supervisor usa (explain, name)."""

    def __init__(self, component):
        self.name = component

    def explain(self, record):
        return "Resumen de %s: estado %s" % (self.name, record.get("status"))


class _FakeRegistry(object):
    """Registro mínimo con la API que el supervisor consume.

    A diferencia de ComponentClientRegistry, no habla HTTP: `call` responde al instante
    con un registro de tarea exitosa (o lo que le pongan las subclaves).
    """

    def __init__(self, components=("trainer",), tasks=None):
        self._components = tuple(components)
        self._tasks = (list(tasks) if tasks is not None
                       else ["%s.entrenar" % self._components[0]])
        self._calls = []          # (task, inputs, params, run_id)
        self._fail_with = None    # ComponentClientError | Exception | None

    # API del supervisor ------------------------------------------------------
    def names(self):
        return sorted(self._components)

    def get(self, name):
        if name not in self._components:
            raise ComponentClientError("unknown_component", "no hay agente para %r" % name)
        return _FakeComponentClient(name)

    def available(self):
        return {name: {"status": "ok"} for name in self._components}

    def tool_catalog(self):
        return [{"component": name, "tasks": self._tasks,
                 "description": "Componente de prueba %s" % name}
                for name in self._components]

    def call(self, task, inputs=None, params=None, run_id=None, **kwargs):
        self._calls.append((task, inputs, params, run_id))
        if self._fail_with is not None:
            raise self._fail_with
        return {
            "status": "exitosa",
            "task_id": "task_20260101T000000Z_deadbeef",
            "run_id": run_id or "run_20260101T000000Z_deadbeef",
            "outputs": {"modelo": {"run_id": "run_20260101T000000Z_deadbeef",
                                   "artifact_id": "art_20260101T000000Z_deadbeef"}},
        }

    def tools(self):
        return {t: (lambda *a, **k: {}) for t in self._tasks}

    # utilidades para los tests ------------------------------------------------
    def get_calls(self):
        return list(self._calls)

    def fail_next_call_with(self, exc):
        self._fail_with = exc


def make_supervisor(provider, registry=None):
    """Supervisor listo para pruebas con el provider (y registry) dados."""
    return Supervisor(registry or _FakeRegistry(), provider)


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------

class SupervisorConstructorTests(unittest.TestCase):
    def test_rechaza_proveedor_invalido(self):
        with self.assertRaises(TypeError):
            Supervisor(_FakeRegistry(), "no es un proveedor")

    def test_acepta_proveedor_llm(self):
        sup = make_supervisor(ScriptedProvider([]))
        self.assertIs(sup.provider.__class__, ScriptedProvider)


class SupervisorChatTests(unittest.TestCase):
    """Bucle conversacional con ScriptedProvider."""

    def test_respuesta_directa_sin_tool_calls(self):
        sup = make_supervisor(ScriptedProvider([LLMReply(text="Hola, ¿en qué te ayudo?")]))
        resp = sup.chat("Hola")
        self.assertEqual(resp, "Hola, ¿en qué te ayudo?")
        # el historial queda user + assistant
        self.assertEqual([m["role"] for m in sup.messages], ["user", "assistant"])

    def test_tool_calling_simple(self):
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        sup = make_supervisor(ScriptedProvider([
            LLMReply(text="Voy a entrenar.", tool_calls=[
                {"id": "tc_1", "name": "trainer_entrenar",
                 "arguments": {"inputs": {"log": {"run_id": "r1", "artifact_id": "a1"}},
                               "params": {"max_eval": 1}}},
            ]),
            LLMReply(text="Modelo entrenado."),
        ]), registry)
        resp = sup.chat("Entrena el log")
        self.assertEqual(resp, "Modelo entrenado.")

        # el despacho llegó al registro tal cual
        calls = registry.get_calls()
        self.assertEqual(len(calls), 1)
        task, inputs, params, run_id = calls[0]
        self.assertEqual(task, "trainer.entrenar")
        self.assertEqual(inputs, {"log": {"run_id": "r1", "artifact_id": "a1"}})
        self.assertEqual(params, {"max_eval": 1})
        self.assertIsNone(run_id)  # el LLM no dio run_id y no se inventa

        # el historial tiene user, assistant(tool_use), tool, assistant(final)
        roles = [m["role"] for m in sup.messages]
        self.assertEqual(roles, ["user", "assistant", "tool", "assistant"])
        # el mensaje tool lleva el payload serializado
        payload = json.loads(sup.messages[2]["content"])
        self.assertEqual(payload["status"], "exitosa")
        self.assertIn("Resumen de trainer", payload["explanation"])

    def test_run_id_del_llm_se_pasa_al_registro(self):
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        sup = make_supervisor(ScriptedProvider([
            LLMReply(tool_calls=[{"id": "tc_1", "name": "trainer_entrenar",
                                  "arguments": {"run_id": "run_1", "inputs": {},
                                                "params": {}}}]),
            LLMReply(text="Listo."),
        ]), registry)
        sup.chat("Entrena en run_1")
        self.assertEqual(registry.get_calls()[0][3], "run_1")

    def test_tool_calls_multiples_en_una_vuelta(self):
        """Dos tool_calls en la MISMA respuesta del LLM: se despachan ambas."""
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        sup = make_supervisor(ScriptedProvider([
            LLMReply(tool_calls=[
                {"id": "tc_1", "name": "trainer_entrenar",
                 "arguments": {"inputs": {"log": {"run_id": "r1", "artifact_id": "a1"}}}},
                {"id": "tc_2", "name": "trainer_entrenar",
                 "arguments": {"inputs": {"log": {"run_id": "r2", "artifact_id": "a2"}}}},
            ]),
            LLMReply(text="Ambas tareas terminadas."),
        ]), registry)
        resp = sup.chat("Entrena dos logs")
        self.assertEqual(resp, "Ambas tareas terminadas.")
        self.assertEqual(len(registry.get_calls()), 2)
        # y hay dos mensajes tool, uno por tool_use_id
        tool_msgs = [m for m in sup.messages if m["role"] == "tool"]
        self.assertEqual([m["tool_use_id"] for m in tool_msgs], ["tc_1", "tc_2"])

    def test_tool_calls_encadenados_en_varias_vueltas(self):
        """Trainer -> Predictor: el bucle repite hasta respuesta sin tools."""
        registry = _FakeRegistry(("trainer", "predictor"),
                                 ["trainer.entrenar", "predictor.generar_log"])
        sup = make_supervisor(ScriptedProvider([
            LLMReply(text="Entrenando...", tool_calls=[
                {"id": "tc1", "name": "trainer_entrenar",
                 "arguments": {"inputs": {"log": {"run_id": "r1", "artifact_id": "a1"}},
                               "params": {"max_eval": 2}}}],
            ),
            LLMReply(text="Generando log...", tool_calls=[
                {"id": "tc2", "name": "predictor_generar_log",
                 "arguments": {"inputs": {"modelo": {"run_id": "r1", "artifact_id": "m1"},
                                           "regla": {"run_id": "r1", "artifact_id": "rr"}},
                               "params": {"variante": "Arg Max"}}}],
            ),
            LLMReply(text="Entrené y generé el log."),
        ]), registry)
        resp = sup.chat("Entrena y genera un log")
        self.assertIn("Entrené", resp)
        self.assertEqual(len(sup.provider.calls), 3)  # 3 vueltas del bucle
        calls = registry.get_calls()
        self.assertEqual([c[0] for c in calls],
                         ["trainer.entrenar", "predictor.generar_log"])

    def test_error_de_tarea_llega_al_llm_como_mensaje_tool(self):
        """Un ComponentClientError del registro NO rompe el bucle: viaja como mensaje tool."""
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        registry.fail_next_call_with(
            ComponentClientError("unknown_task", "el componente no declara la tarea"))
        sup = make_supervisor(ScriptedProvider([
            LLMReply(tool_calls=[{"id": "tc1", "name": "trainer_entrenar",
                                  "arguments": {}}]),
            LLMReply(text="La tarea no existe; revisa el nombre."),
        ]), registry)
        resp = sup.chat("Entrena")
        self.assertIn("no existe", resp.lower())
        tool_msgs = [m for m in sup.messages if m["role"] == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        payload = json.loads(tool_msgs[0]["content"])
        self.assertEqual(payload["error"]["code"], "unknown_task")

    def test_error_inesperado_de_tarea_tambien_viaja_como_tool(self):
        """Cualquier excepción del despacho se reporta al LLM (execution_error)."""
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        registry.fail_next_call_with(RuntimeError("falló el servicio"))
        sup = make_supervisor(ScriptedProvider([
            LLMReply(tool_calls=[{"id": "tc1", "name": "trainer_entrenar",
                                  "arguments": {}}]),
            LLMReply(text="Hubo un fallo interno; lo siento."),
        ]), registry)
        resp = sup.chat("Entrena")
        self.assertIn("fallo", resp.lower())
        payload = json.loads(
            [m for m in sup.messages if m["role"] == "tool"][0]["content"])
        self.assertEqual(payload["error"]["code"], "execution_error")
        self.assertIn("falló el servicio", payload["error"]["message"])

    def test_herramienta_desconocida_no_rompe_el_bucle(self):
        """El LLM pide una tool que no existe: el error llega como mensaje tool."""
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        sup = make_supervisor(ScriptedProvider([
            LLMReply(tool_calls=[{"id": "tc1", "name": "hacer_cafe",
                                  "arguments": {}}]),
            LLMReply(text="No puedo hacer café; solo tareas de los componentes."),
        ]), registry)
        resp = sup.chat("Hazme un café")
        self.assertIn("café", resp.lower())
        payload = json.loads(
            [m for m in sup.messages if m["role"] == "tool"][0]["content"])
        self.assertIn("error", payload)
        self.assertNotIn("status", payload)

    def test_max_turns_corta_el_bucle(self):
        """Con max_turns=N el bucle llama al proveedor N veces y avisa."""
        script = [
            LLMReply(tool_calls=[{"id": "tc%d" % i, "name": "trainer_entrenar",
                                  "arguments": {}}])
            for i in range(10)
        ]
        sup = make_supervisor(ScriptedProvider(script))
        resp = sup.chat("hola", max_turns=3)
        self.assertIn("límite", resp.lower())
        self.assertEqual(len(sup.provider.calls), 3)
        # 3 herramientas despachadas (el guion tiene 10, se usaron 3)
        registry_calls = len([m for m in sup.messages if m["role"] == "tool"])
        self.assertEqual(registry_calls, 3)

    def test_error_del_proveedor_subre_como_provider_error(self):
        class _BadProvider(ScriptedProvider):
            def complete(self, messages, tools):
                raise RuntimeError("boom de red")

        sup = make_supervisor(_BadProvider([]))
        with self.assertRaises(LLMProviderError) as caught:
            sup.chat("hola")
        self.assertEqual(caught.exception.code, "provider_error")

    def test_respuesta_sin_texto_usa_fallback(self):
        """LLMReply sin texto ni tools -> texto por defecto, no None."""
        sup = make_supervisor(ScriptedProvider([LLMReply()]))
        resp = sup.chat("hola")
        self.assertEqual(resp, "Entendido.")

    def test_argumentos_en_str_json_se_convierten(self):
        """ScriptedProvider acepta arguments como cadena JSON (caso de LLMs reales)."""
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        sup = make_supervisor(ScriptedProvider([
            {"tool_calls": [{"id": "tc1", "name": "trainer_entrenar",
                             "arguments": '{"inputs": {"log": {"run_id": "r1", "artifact_id": "a1"}}}'}],
             "text": "ok"},
            {"text": "Listo."},
        ]), registry)
        sup.chat("entrena")
        _, inputs, _, _ = registry.get_calls()[0]
        self.assertEqual(inputs, {"log": {"run_id": "r1", "artifact_id": "a1"}})


class SupervisorInternalsTests(unittest.TestCase):
    def test_system_prompt_incluye_catalogo(self):
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        sup = make_supervisor(ScriptedProvider([]), registry)
        prompt = sup._build_system_prompt()
        self.assertIn("trainer", prompt)
        self.assertIn("trainer.entrenar", prompt)
        # las reglas operativas están (referencias, no rutas)
        self.assertIn("referencias", prompt.lower())

    def test_system_prompt_con_varios_componentes(self):
        registry = _FakeRegistry(("simod", "trainer"), ["simod.descubrir"])
        sup = make_supervisor(ScriptedProvider([]), registry)
        prompt = sup._build_system_prompt()
        self.assertIn("simod", prompt)
        self.assertIn("trainer", prompt)

    def test_tools_schema_formato(self):
        """Cada tarea -> una tool con nombre `componente_tarea` y esquema flexible."""
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar"])
        sup = make_supervisor(ScriptedProvider([]), registry)
        schema = sup._build_tools_schema()
        self.assertEqual(len(schema), 5)  # 1 tarea + 4 herramientas de flujo
        self.assertEqual(schema[0]["name"], "trainer_entrenar")
        self.assertIn("trainer.entrenar", schema[0]["description"])
        props = schema[0]["parameters"]["properties"]
        for key in ("inputs", "params", "run_id"):
            self.assertIn(key, props)
        self.assertEqual(schema[0]["parameters"]["type"], "object")
        # Verificar que la nueva herramienta decidir_simulador está presente
        nombres = [t["name"] for t in schema]
        self.assertIn("decidir_simulador", nombres)
        self.assertIn("decidir_modelo", nombres)

    def test_tools_schema_sin_puntos_en_nombres(self):
        """Ningún nombre de tool contiene puntos (los LLM los rechazan)."""
        registry = _FakeRegistry(("trainer", "predictor"),
                                 ["trainer.entrenar", "predictor.generar_log"])
        sup = make_supervisor(ScriptedProvider([]), registry)
        for tool in sup._build_tools_schema():
            self.assertNotIn(".", tool["name"])

    def test_historial_y_clear(self):
        sup = make_supervisor(ScriptedProvider([LLMReply(text="ok"), LLMReply(text="ok")]))
        sup.chat("hola")
        self.assertEqual([m["role"] for m in sup.messages], ["user", "assistant"])
        sup.chat("otra vez")
        self.assertEqual([m["role"] for m in sup.messages],
                         ["user", "assistant", "user", "assistant"])
        sup.clear_history()
        self.assertEqual(sup.messages, [])


# ---------------------------------------------------------------------------
# ScriptedProvider (proveedor simulado)
# ---------------------------------------------------------------------------

class ScriptedProviderTests(unittest.TestCase):
    def test_responde_en_orden_y_registra_llamadas(self):
        provider = ScriptedProvider([
            LLMReply(text="uno"),
            LLMReply(text="dos"),
        ])
        r1 = provider.complete([{"role": "user", "content": "hola"}], tools=[])
        r2 = provider.complete([{"role": "user", "content": "otra"}], tools=[])
        self.assertEqual((r1.text, r2.text), ("uno", "dos"))
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(provider.calls[0]["messages"][0]["content"], "hola")

    def test_guion_agotado_lanza_error(self):
        provider = ScriptedProvider([LLMReply(text="única")])
        provider.complete([], [])
        with self.assertRaises(RuntimeError):
            provider.complete([], [])

    def test_acepta_dicts_y_arguments_en_str(self):
        provider = ScriptedProvider([
            {"text": None, "tool_calls": [{"id": "tc1", "name": "t_x",
                                           "arguments": "{\"a\": 1}"}]},
        ])
        reply = provider.complete([], [])
        self.assertEqual(reply.tool_calls[0]["arguments"], {"a": 1})

    def test_tool_calls_por_defecto_vacia(self):
        provider = ScriptedProvider([{"text": "solo texto"}])
        reply = provider.complete([], [])
        self.assertEqual(reply.tool_calls, [])




class SupervisorFlujosTests(unittest.TestCase):
    def test_listar_flujos(self):
        sup = make_supervisor(ScriptedProvider([]))
        flujos = sup.listar_flujos()
        nombres = [f["name"] for f in flujos]
        self.assertTrue(nombres)
        self.assertNotIn("ejecutar_flujo", nombres)

    def test_ejecutar_flujo_pausa_antes_de_elegir_modelo(self):
        registry = _FakeRegistry(("trainer",), ["trainer.entrenar", "predictor.generar_log", "simod.descubrir_asis", "simod.descubrir_tobe", "merger.fusionar", "prosimos.simular", "bimp.simular", "declarative.validar_regla"])
        sup = make_supervisor(ScriptedProvider([]), registry)
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        resultados = sup.ejecutar_flujo(external_refs=refs, run_id="run_model_choice")
        self.assertTrue(resultados)
        self.assertEqual(resultados["seleccionar_modelo"]["state"], "en_decision")
        self.assertEqual(registry.get_calls(), [])

        resultados = sup.ejecutar_flujo(
            decision_result="entrenar", run_id="run_model_choice",
        )
        self.assertEqual(resultados["fusionar"]["state"], "en_decision")
        self.assertEqual(resultados["seleccionar_modelo"]["state"], "exitosa")
        self.assertNotIn("prosimos", resultados)
        self.assertNotIn("bimp", resultados)
        tareas = [call[0] for call in registry.get_calls()]
        self.assertIn("trainer.entrenar", tareas)
        self.assertNotIn("prosimos.simular", tareas)
        self.assertNotIn("bimp.simular", tareas)

    def test_elegir_modelo_preentrenado_omite_trainer_y_usa_referencia(self):
        registry = _FakeRegistry(
            ("trainer",),
            ["trainer.entrenar", "predictor.generar_log", "simod.descubrir_asis",
             "simod.descubrir_tobe", "merger.fusionar", "prosimos.simular",
             "bimp.simular", "declarative.validar_regla"],
        )
        sup = make_supervisor(ScriptedProvider([]), registry)
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        model_ref = {
            "run_id": "run_20260101T000000Z_deadbeef",
            "artifact_id": "art_20260101T000000Z_deadbeef",
        }
        sup.ejecutar_flujo(external_refs=refs, run_id="run_pretrained")
        resultados = sup.ejecutar_flujo(
            decision_result="modelo_preentrenado",
            model_ref=model_ref,
            run_id="run_pretrained",
        )

        self.assertEqual(resultados["fusionar"]["state"], "en_decision")
        self.assertEqual(
            resultados["seleccionar_modelo"]["record"]["outputs"]["modelo"],
            model_ref,
        )
        calls = registry.get_calls()
        self.assertNotIn("trainer.entrenar", [call[0] for call in calls])
        predictor_call = next(call for call in calls if call[0] == "predictor.generar_log")
        self.assertEqual(predictor_call[1]["modelo"], model_ref)

    def test_modelo_preentrenado_requiere_referencia_valida(self):
        sup = make_supervisor(ScriptedProvider([]))
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        sup.ejecutar_flujo(external_refs=refs, run_id="run_missing_model")
        with self.assertRaisesRegex(ValueError, "requiere una referencia válida"):
            sup.ejecutar_flujo(
                decision_result="modelo_preentrenado",
                run_id="run_missing_model",
            )

    def test_chat_decidir_modelo_con_modelo_subido(self):
        registry = _FakeRegistry(
            ("trainer",),
            ["trainer.entrenar", "predictor.generar_log", "simod.descubrir_asis",
             "simod.descubrir_tobe", "merger.fusionar", "prosimos.simular",
             "bimp.simular", "declarative.validar_regla"],
        )
        provider = ScriptedProvider([
            LLMReply(tool_calls=[{
                "id": "tc_model",
                "name": "decidir_modelo",
                "arguments": {
                    "decision": "modelo_preentrenado",
                    "run_id": "run_chat_model",
                    "modelo": {
                        "run_id": "run_20260101T000000Z_deadbeef",
                        "artifact_id": "art_20260101T000000Z_deadbeef",
                    },
                },
            }]),
            LLMReply(text="Continué el flujo con el modelo subido."),
        ])
        sup = make_supervisor(provider, registry)
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        sup.ejecutar_flujo(external_refs=refs, run_id="run_chat_model")

        response = sup.chat("Usa el paquete preentrenado ya subido.")

        self.assertIn("Continué el flujo", response)
        calls = registry.get_calls()
        self.assertNotIn("trainer.entrenar", [call[0] for call in calls])
        self.assertEqual(
            next(call for call in calls if call[0] == "predictor.generar_log")[1]["modelo"],
            {
                "run_id": "run_20260101T000000Z_deadbeef",
                "artifact_id": "art_20260101T000000Z_deadbeef",
            },
        )

    def test_decision_de_simulador_no_se_acepta_antes_de_fusionar(self):
        sup = make_supervisor(ScriptedProvider([]))
        refs = {
            "log": {"run_id": "run_20260101T000000Z", "artifact_id": "art_log"},
            "config_asis": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ca"},
            "config_tobe": {"run_id": "run_20260101T000000Z", "artifact_id": "art_ct"},
            "path": "A >> B",
            "variation": "=1",
        }
        sup.ejecutar_flujo(external_refs=refs, run_id="run_early_simulator")
        with self.assertRaisesRegex(ValueError, "decisión de simulador"):
            sup.ejecutar_flujo(
                decision_result="prosimos",
                run_id="run_early_simulator",
            )

if __name__ == "__main__":
    unittest.main()
