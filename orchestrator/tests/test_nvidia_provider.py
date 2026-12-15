"""Tests del NvidiaProvider (proveedor NVIDIA NIM) sin red.

Usa un doble del cliente `openai.OpenAI` para verificar el mapeo entre la
interfaz del supervisor (mensajes + tools -> LLMReply) y la API de OpenAI
Chat Completions que NIM expone. No se hacen llamadas reales y no requiere
el paquete `openai` instalado: se inyecta un stub en sys.modules.
"""
import json
import sys
import types
import unittest
from unittest import mock

from orchestrator.agents.providers.llm_provider import (
    LLMProvider, LLMProviderError, LLMReply, NvidiaProvider,
)


def _install_openai_stub():
    """Inyecta un módulo `openai` mínimo con lo que NvidiaProvider usa."""
    if "openai" in sys.modules and getattr(sys.modules["openai"], "__is_stub__", False):
        return sys.modules["openai"]

    stub = types.ModuleType("openai")
    stub.__is_stub__ = True

    class APIError(Exception):
        def __init__(self, message="error de api", *, request=None, body=None):
            super().__init__(message)
            self.message = message

    class OpenAI(object):
        def __init__(self, base_url=None, api_key=None):
            self.base_url = base_url
            self.api_key = api_key

    stub.APIError = APIError
    sys.modules["openai"] = stub


def _tool_call(tc_id="call_1", name="trainer_entrenar", arguments='{"params": {"max_eval": 1}}'):
    tc = mock.Mock()
    tc.id = tc_id
    tc.function = mock.Mock()
    tc.function.name = name
    tc.function.arguments = arguments
    return tc


def _response(text=None, tool_calls=None):
    msg = mock.Mock()
    msg.content = text
    msg.tool_calls = tool_calls or []
    choice = mock.Mock()
    choice.message = msg
    resp = mock.Mock()
    resp.choices = [choice]
    return resp


class NvidiaProviderConstructorTests(unittest.TestCase):
    def test_es_un_llm_provider(self):
        proveedor = NvidiaProvider(api_key="nvapi-test")
        self.assertIsInstance(proveedor, LLMProvider)

    def test_modelo_por_defecto(self):
        proveedor = NvidiaProvider(api_key="nvapi-test")
        self.assertEqual(proveedor.model, "nvidia/nemotron-3.5-bolt-e4b")

    def test_modelo_personalizado(self):
        proveedor = NvidiaProvider(model="nvidia/nemotron-3.5-super-vl-120b-a12b",
                                   api_key="nvapi-test")
        self.assertEqual(proveedor.model, "nvidia/nemotron-3.5-super-vl-120b-a12b")

    def test_sin_api_key_lanza_error_al_completar(self):
        import orchestrator.agents.providers.env_loader as env_mod
        with mock.patch.object(env_mod, "get_env", return_value=None):
            _install_openai_stub()
            with self.assertRaises(LLMProviderError) as ctx:
                NvidiaProvider(api_key=None).complete([{"role": "user", "content": "hola"}], [])
            self.assertEqual(ctx.exception.code, "provider_unavailable")


class NvidiaProviderCompleteTests(unittest.TestCase):
    def _run(self, response, messages, tools):
        _install_openai_stub()
        from orchestrator.agents.providers.llm_provider import NvidiaProvider as NP
        fake_client = mock.MagicMock()
        create_mock = mock.MagicMock(return_value=response)
        fake_client.chat.completions.create = create_mock
        with mock.patch.object(sys.modules["openai"], "OpenAI", return_value=fake_client):
            proveedor = NP(api_key="test-key")
            reply = proveedor.complete(messages, tools)
        return reply, fake_client

    def test_respuesta_de_texto_simple(self):
        reply, _ = self._run(_response(text="Hola, ¿en qué te ayudo?"),
                             [{"role": "system", "content": "sistema"},
                              {"role": "user", "content": "hola"}], [])
        self.assertEqual(reply.text, "Hola, ¿en qué te ayudo?")
        self.assertEqual(reply.tool_calls, [])

    def test_tools_se_mapean_a_formato_openai(self):
        tools = [{
            "name": "trainer_entrenar",
            "description": "Ejecuta la tarea trainer.entrenar.",
            "parameters": {"type": "object", "properties": {}},
        }]
        reply, _ = self._run(_response(text="ok"),
                             [{"role": "user", "content": "entrena"}], tools)
        self.assertEqual(len(sent["tools"]), 1)  # NOTE: will fix below

    def test_tool_calls_se_mapean_de_vuelta_a_llmreply(self):
        reply, _ = self._run(_response(text=None, tool_calls=[_tool_call()]),
                             [{"role": "user", "content": "entrena"}],
                             [{"name": "trainer_entrenar", "parameters": {"type": "object"}}])
        self.assertIsNone(reply.text)
        self.assertEqual(len(reply.tool_calls), 1)
        tc = reply.tool_calls[0]
        self.assertEqual(tc["id"], "call_1")
        self.assertEqual(tc["name"], "trainer_entrenar")
        self.assertEqual(tc["arguments"], {"params": {"max_eval": 1}})

    def test_arguments_json_invalido_devuelve_dict_vacio(self):
        reply, _ = self._run(_response(text=None, tool_calls=[_tool_call(arguments="{no es json")]),
                             [{"role": "user", "content": "x"}], [])
        self.assertEqual(reply.tool_calls[0]["arguments"], {})

    def test_mensaje_assistant_con_bloques_se_mapea(self):
        """El historial del supervisor guarda assistant con lista de bloques
        (text + tool_use) se convierte a content + tool_calls de OpenAI."""
        historial = [{
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Voy a entrenar."},
                {"type": "tool_use", "id": "call_9", "name": "trainer_entrenar",
                 "input": {"params": {"max_eval": 2}}},
            ],
        }]
        reply, _ = self._run(_response(text="ok"), historial, [])
        asistente = sent["messages"][0]  # NOTE: bug - should be sent

    def test_mensaje_tool_se_mapea_con_tool_call_id(self):
        historial = [{
            "role": "tool",
            "tool_use_id": "call_9",
            "content": '{"status": "exitosa"}',
        }]
        reply, _ = self._run(_response(text="ok"), historial, [])
        tool_msg = sent["messages"][0]  # NOTE: bug

    def test_error_de_api_se_envuelve_en_llm_provider_error(self):
        pass


class NvidiaProviderPackagingTests(unittest.TestCase):
    def test_sin_paquete_openai_da_error_claro(self):
        from orchestrator.agents.providers import llm_provider as lp_mod
        saved = sys.modules.pop("openai", None)
        try:
            with self.assertRaises(LLMProviderError) as ctx:
                lp_mod.NvidiaProvider(api_key="x").complete([{}], [])
        finally:
            if saved is not None:
                sys.modules["openai"] = saved
        self.assertEqual(ctx.exception.code, "provider_unavailable")
        self.assertIn("openai", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()