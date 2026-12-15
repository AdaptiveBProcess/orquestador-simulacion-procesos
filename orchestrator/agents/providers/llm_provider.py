"""Proveedor LLM intercambiable (fase 8.4).

El supervisor no habla con ningún proveedor concreto: habla con `LLMProvider`.
Como con `ArtifactStore` (D42), cambiar de proveedor es escribir otra clase;
nada del supervisor cambia.

La interfaz es el mínimo común de los proveedores con tool calling:

    respuesta = proveedor.complete(mensajes, tools)

- `mensajes`: lista de {"role": "system"|"user"|"assistant"|"tool", ...}.
- `tools`: descripción de herramientas, cada una {"name", "description",
  "parameters" (JSON Schema)}.
- Devuelve un `LLMReply`: `text` (lo que diría al usuario), y
  `tool_calls`: lista de {"id", "name", "arguments" (dict)}.

Incluye `ScriptedProvider`: un proveedor simulado con respuestas programadas,
para probar el supervisor end-to-end sin red ni API keys.
"""
import json


class LLMReply(object):
    """Lo que un proveedor devuelve en una vuelta de conversación."""

    def __init__(self, text=None, tool_calls=None):
        self.text = text
        self.tool_calls = tool_calls or []

    def to_dict(self):
        return {"text": self.text, "tool_calls": self.tool_calls}


class LLMProvider(object):
    """Interfaz del proveedor. Las subclases implementan `complete`."""

    def complete(self, messages, tools):
        raise NotImplementedError("el proveedor debe implementar complete(messages, tools)")


class ScriptedProvider(LLMProvider):
    """Proveedor simulado: responde lo que tenga en su guion, en orden.

    Cada entrada del guion es un `LLMReply` o un dict equivalente. Cuando se
    agota, lanza error: los tests así detectan bucles inesperados.
    """

    def __init__(self, script):
        self._script = []
        for item in script:
            if isinstance(item, LLMReply):
                self._script.append(item)
            else:
                self._script.append(LLMReply(
                    text=item.get("text"),
                    tool_calls=[dict(tc, arguments=_as_dict(tc.get("arguments")))
                                for tc in item.get("tool_calls", [])],
                ))
        self._next = 0
        self.calls = []  # (mensajes, tools) de cada vuelta, para inspección

    def complete(self, messages, tools):
        self.calls.append({"messages": messages, "tools": tools})
        if self._next >= len(self._script):
            raise RuntimeError("el guion del proveedor simulado se agotó")
        reply = self._script[self._next]
        self._next += 1
        return reply


class ClaudeProvider(LLMProvider):
    """Plantilla del proveedor de Claude Messages API.

    NO conecta a la red todavía (fase de verificación): deja escrito el mapeo
    entre la interfaz del supervisor y la API, para que activarlo sea instalar
    `anthropic` y dar una API key. Los nombres de herramientas y el formato de
    respuesta siguen la convención de la interfaz `LLMProvider`.
    """

    def __init__(self, model="claude-sonnet-4-5", max_tokens=4096, api_key=None):
        self.model = model
        self.max_tokens = max_tokens
        self.api_key = api_key

    def complete(self, messages, tools):
        try:
            import anthropic  # se instala solo cuando se active este proveedor
        except ImportError as exc:
            raise LLMProviderError(
                "provider_unavailable",
                "el paquete `anthropic` no está instalado; instálalo para usar ClaudeProvider",
            ) from exc
        if not self.api_key:
            raise LLMProviderError("provider_unavailable", "falta la API key del proveedor")

        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        turns = [m for m in messages if m["role"] != "system"]
        client = anthropic.Anthropic(api_key=self.api_key)
        response = client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system or None,
            messages=turns,
            tools=[
                {"name": tool["name"], "description": tool.get("description", ""),
                 "input_schema": tool.get("parameters", {"type": "object"})}
                for tool in tools
            ],
        )
        text = "".join(block.text for block in response.content
                       if getattr(block, "type", "") == "text") or None
        tool_calls = [
            {"id": block.id, "name": block.name, "arguments": dict(block.input or {})}
            for block in response.content if getattr(block, "type", "") == "tool_use"
        ]
        return LLMReply(text=text, tool_calls=tool_calls)


class NvidiaProvider(LLMProvider):
    """Proveedor de NVIDIA NIM (build.nvidia.com).

    La API de NIM es compatible con la de OpenAI Chat Completions
    (https://integrate.api.nvidia.com/v1/chat/completions), así que este
    proveedor usa el paquete `openai` apuntando al endpoint de NVIDIA con
    una API key `nvapi-...` (https://build.nvidia.com/settings).

    Modelos con tool calling habilitado en el catálogo gratuito (verificado
    dic. 2026): `nvidia/nemotron-3.5-bolt-e4b` (recomendado para agentes),
    `nvidia/nemotron-3.5-super-vl-120b-a12b`, entre otros.

    La API key se resuelve en este orden (la primera que exista):
    1. El argumento `api_key` (útil para tests).
    2. La variable de entorno `NVIDIA_API_KEY`.
    3. El archivo `.env` del repositorio (clave `NVIDIA_API_KEY` en
       `infra/local/.env` o `.env` en la raíz).

    Uso recomendado: poner `NVIDIA_API_KEY=nvapi-...` en `infra/local/.env`
    (que está fuera de git) y luego:

        proveedor = NvidiaProvider()
        supervisor = Supervisor(registry, proveedor)
    """
    BASE_URL = "https://integrate.api.nvidia.com/v1"

    def __init__(self, model="nvidia/nemotron-3.5-bolt-e4b", max_tokens=4096,
                 api_key=None, temperature=0.2):
        import os
        from orchestrator.agents.providers.env_loader import get_env
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.api_key = api_key or get_env("NVIDIA_API_KEY")

    def complete(self, messages, tools):
        try:
            import openai  # se instala solo cuando se active este proveedor
        except ImportError as exc:
            raise LLMProviderError(
                "provider_unavailable",
                "el paquete `openai` no está instalado; instálalo para usar NvidiaProvider",
            ) from exc
        if not self.api_key:
            raise LLMProviderError("provider_unavailable", "falta la API key de NVIDIA (nvapi-...)")

        client = openai.OpenAI(base_url=self.BASE_URL, api_key=self.api_key)

        # Mapear mensajes: el historial del supervisor ya usa roles
        # system/user/assistant; los mensajes "tool" van como role=tool con
        # tool_call_id, igual que en la API de OpenAI.
        chat_messages = []
        for m in messages:
            role = m.get("role")
            if role == "system":
                chat_messages.append({"role": "system", "content": m["content"]})
            elif role == "user":
                chat_messages.append({"role": "user", "content": m["content"]})
            elif role == "assistant":
                entry = {"role": "assistant"}
                content = m.get("content")
                # El historial del supervisor guarda content como lista de
                # bloques (text + tool_use) cuando hubo tool calls.
                if isinstance(content, list):
                    text_parts = [b.get("text") for b in content if b.get("type") == "text"]
                    entry["content"] = "\n".join(t for t in text_parts if t) or None
                    entry["tool_calls"] = [
                        {
                            "id": b["id"],
                            "type": "function",
                            "function": {"name": b["name"],
                                         "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)},
                        }
                        for b in content if b.get("type") == "tool_use"
                    ]
                else:
                    entry["content"] = content
                chat_messages.append(entry)
            elif role == "tool":
                chat_messages.append({
                    "role": "tool",
                    "tool_call_id": m.get("tool_use_id"),
                    "content": m.get("content", ""),
                })

        # Mapear tools al formato OpenAI (JSON Schema directo)
        openai_tools = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters", {"type": "object"}),
                },
            }
            for tool in tools
        ] or None

        try:
            response = client.chat.completions.create(
                model=self.model,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                messages=chat_messages,
                tools=openai_tools,
            )
        except openai.APIError as exc:
            raise LLMProviderError(
                "provider_error",
                "error de la API de NVIDIA: %s" % exc,
            ) from exc

        choice = response.choices[0]
        text = choice.message.content or None
        tool_calls = []
        for tc in (choice.message.tool_calls or []):
            try:
                arguments = json.loads(tc.function.arguments)
            except (TypeError, ValueError):
                arguments = {}
            tool_calls.append({
                "id": tc.id,
                "name": tc.function.name,
                "arguments": arguments,
            })
        return LLMReply(text=text, tool_calls=tool_calls)


class LLMProviderError(Exception):
    """Error del proveedor LLM (no del componente ni del contrato)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _as_dict(arguments):
    if arguments is None:
        return {}
    if isinstance(arguments, str):
        return json.loads(arguments)
    return arguments
