"""Cliente HTTP base para los servicios de componentes.

Un cliente de componente adapta el contrato HTTP de una tarea para el
orquestador. Las implementaciones viven en `clients/components/` y declaran:

- `name`: nombre del componente (debe coincidir con `components/<name>/`).
- `capabilities_path`: ruta de su ficha `agent/capabilities.md`.

El SDK se encarga de lo común:

- cargar la ficha de capacidades (del disco o de `GET /capabilities`),
- hablar con el servicio por HTTP siguiendo el contrato de tarea
  (shared/contracts/task-contract.md y shared/runtime/HTTP.md),
- generar run_id/task_id (shared/contracts/identifiers.md; el orquestador
  es quien los genera, los componentes nunca),
- enviar tareas de forma asíncrona y consultar su estado hasta un estado final,
- exponer cada tarea del componente como una función llamable tipada
  (`agent.tools()`), lista para conectarla a tool calling en 8.3/8.4.

Solo biblioteca estándar, igual que el runtime.
"""
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from shared.data_access.ids import new_id

# Estados finales según el contrato de tarea (shared/runtime/HTTP.md).
FINAL_STATES = ("exitosa", "parcial", "fallida")


class ComponentClientError(Exception):
    """Error del cliente de componente (red, contrato o configuración)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class ComponentClient(object):
    """Base de todo cliente HTTP de componente.

    Uso típico (fase 8.2 definirá subclases concretas):

        client = TrainerClient("http://127.0.0.1:8009")
        tool = client.tools()["entrenar"]
        resultado = tool(inputs={"log": ref}, params={"max_eval": 1}, wait=True)
    """

    name = None              # los fijan las subclases: "trainer", "predictor", ...
    capabilities_path = None  # ruta del agent/capabilities.md del componente

    def __init__(self, base_url, timeout=30, poll=0.5):
        if not self.name:
            raise ComponentClientError("config_error", "la subclase debe definir `name`")
        if not self.capabilities_path:
            raise ComponentClientError("config_error", "la subclase debe definir `capabilities_path`")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.poll = poll
        self._capabilities = None

    # ---- capacidades ---------------------------------------------------------

    def capabilities(self, refresh=False):
        """Ficha de capacidades: primero `GET /capabilities`; si falla, el .md local.

        La ficha HTTP es la fuente (declara entradas, parámetros con defecto y
        salidas reales del servicio en marcha); el .md del componente es el
        respaldo cuando el servicio no está levantado.
        """
        if self._capabilities is not None and not refresh:
            return self._capabilities
        try:
            _, data = self.request("GET", "/capabilities")
            self._capabilities = data
        except ComponentClientError:
            self._capabilities = self._capabilities_from_md()
        return self._capabilities

    def _capabilities_from_md(self):
        """Parseo mínimo de la ficha .md: nombre y tareas declaradas."""
        path = Path(self.capabilities_path)
        if not path.is_file():
            raise ComponentClientError(
                "capabilities_missing",
                "el servicio no respondió /capabilities y no hay ficha local: %s" % path,
            )
        text = path.read_text(encoding="utf-8")
        # Solo las líneas que declaran tareas ("## Tarea `x.y`" o "**Tarea(s):** `x.y`");
        # evita capturar tipos del catálogo (declarative.event_log) u otros tokens.
        lines = [line for line in text.splitlines()
                 if "Tarea" in line or "tareas:" in line.lower()]
        tasks = sorted(set(
            match
            for line in lines
            for match in re.findall(r"`([a-z_]+\.[a-z_]+)`", line)
            if match.startswith(self.name + ".")
        ))
        return {"source": "markdown", "component": self.name, "tasks": tasks}

    def has_task(self, task_name):
        """True si el servicio declara la tarea `component.tarea`."""
        ficha = self.capabilities()
        tasks = ficha.get("tasks") or []
        return task_name in tasks

    # ---- HTTP (contrato de tarea) --------------------------------------------

    def request(self, method, path, body=None):
        """(estado HTTP, JSON). Los errores HTTP también devuelven su JSON."""
        url = self.base_url + path
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except (ValueError, OSError):
                payload = {"error": {"code": "http_%d" % exc.code, "message": exc.reason}}
            return exc.code, payload
        except urllib.error.URLError as exc:
            raise ComponentClientError(
                "service_unreachable",
                "no se pudo contactar el servicio %s en %s: %s" % (self.name, self.base_url, exc.reason),
            )
        except OSError as exc:
            raise ComponentClientError(
                "service_unreachable",
                "no se pudo contactar el servicio %s en %s: %s" % (self.name, self.base_url, exc),
            )

    def health(self):
        """Registro de `GET /health`, o None si el servicio no responde."""
        try:
            _, data = self.request("GET", "/health")
            return data
        except ComponentClientError:
            return None

    # ---- tareas --------------------------------------------------------------

    def _validate_ids(self, run_id, task_id):
        if not re.fullmatch(r"run_\d{8}T\d{6}Z_[0-9a-f]{8}", run_id):
            raise ComponentClientError("invalid_id", "run_id no sigue el formato del contrato: %s" % run_id)
        if not re.fullmatch(r"task_\d{8}T\d{6}Z_[0-9a-f]{8}", task_id):
            raise ComponentClientError("invalid_id", "task_id no sigue el formato del contrato: %s" % task_id)

    def submit(self, task, inputs=None, params=None, run_id=None, task_id=None, retry_of=None):
        """Envía una tarea (`POST /tasks`) y devuelve su registro inicial.

        - `task`: nombre completo, por ejemplo `trainer.entrenar`.
        - `inputs`: {nombre: {"run_id": ..., "artifact_id": ...}}; referencias,
          nunca rutas (regla 5 del contrato).
        - Si no se dan ids, el orquestador (este SDK) los genera con new_id().
        - `202` = registrada y en marcha; `200` = validación fallida al instante
          o solicitud idempotente repetida (HTTP.md).
        """
        run_id = run_id or new_id("run")
        task_id = task_id or new_id("task")
        self._validate_ids(run_id, task_id)
        body = {
            "run_id": run_id,
            "task_id": task_id,
            "task": task,
            "inputs": dict(inputs or {}),
            "params": dict(params or {}),
        }
        if retry_of:
            body["retry_of"] = retry_of
        status, record = self.request("POST", "/tasks", body)
        if status not in (200, 202):
            error = record.get("error") if isinstance(record, dict) else None
            raise ComponentClientError(
                "submit_rejected",
                "el servicio rechazó la tarea %s (HTTP %d): %s"
                % (task, status, error),
            )
        return record

    def get_task(self, task_id, run_id=None):
        """Registro de una tarea (`GET /tasks/{task_id}`)."""
        path = "/tasks/%s" % task_id
        if run_id:
            path += "?run_id=" + run_id
        status, record = self.request("GET", path)
        if status == 404:
            raise ComponentClientError("task_not_found", str(record.get("error", task_id)))
        if status != 200:
            raise ComponentClientError("query_failed", "HTTP %d al consultar %s" % (status, task_id))
        return record

    def wait_task(self, task_id, run_id=None, timeout=3600, on_progress=None):
        """Consulta hasta un estado final; llama `on_progress(mensaje)` con cada avance.

        Devuelve el registro final. Si supera `timeout`, lanza ComponentClientError
        (`wait_timeout`) sin detener la tarea: sigue corriendo en el servicio.
        """
        deadline = time.time() + timeout
        last_progress = None
        while True:
            record = self.get_task(task_id, run_id=run_id)
            state = record.get("status")
            progress = record.get("progress")
            if on_progress and progress and progress != last_progress:
                last_progress = progress
                message = progress[-1] if isinstance(progress, list) else progress
                on_progress(message)
            if state in FINAL_STATES:
                return record
            if time.time() > deadline:
                raise ComponentClientError(
                    "wait_timeout",
                    "la tarea %s sigue en %s tras %d s; sigue corriendo en el servicio"
                    % (task_id, state, timeout),
                )
            time.sleep(self.poll)

    def run(self, task, inputs=None, params=None, run_id=None, timeout=3600,
            retry_of=None, on_progress=None):
        """Conveniencia: envía la tarea y espera su estado final."""
        record = self.submit(task, inputs=inputs, params=params, run_id=run_id, retry_of=retry_of)
        if record.get("status") in FINAL_STATES:
            return record
        return self.wait_task(record["task_id"], run_id=record["run_id"],
                              timeout=timeout, on_progress=on_progress)

    # ---- tools (para el LLM en 8.3/8.4) --------------------------------------

    def tools(self):
        """Tareas del componente como funciones llamables.

        Cada tool es `func(inputs=None, params=None, run_id=None, timeout=...,
        retry_of=None, on_progress=None) -> registro final`, con `task` ya fijo.
        """
        ficha = self.capabilities()
        tools = {}
        for task in ficha.get("tasks") or []:
            def make(closure_task):
                def tool(inputs=None, params=None, run_id=None, timeout=3600,
                         retry_of=None, on_progress=None):
                    return self.run(closure_task, inputs=inputs, params=params,
                                    run_id=run_id, timeout=timeout, retry_of=retry_of,
                                    on_progress=on_progress)
                tool.__name__ = closure_task.replace(".", "_")
                tool.__doc__ = "Tarea %s del componente %s." % (closure_task, self.name)
                return tool
            tools[task] = make(task)
        return tools
