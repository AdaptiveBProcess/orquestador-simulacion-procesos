"""Núcleo del motor de flujos (fase 8.5 del paso 8).

Un flujo es un grafo aciclico de nodos con dependencias por artefacto. Cada
nodo ejecuta una tarea de un componente y pasa sus salidas (referencias a
artefactos) como entradas de los nodos que dependen de ellas.

El motor no conoce HTTP ni componentes concretos: recibe una función
ejecutora que despacha una tarea y devuelve su registro final.

Flujo de un nodo:

    pendiente -> lista (todas las entradas disponibles) -> en_curso ->
    exitosa | parcial | fallida | omitida | en_decision

Si un nodo falla o queda parcial, los nodos que dependen de sus salidas se
marcan como omitidas. Si un nodo se marca como `decision_point`, el motor se
detiene tras su ejecucion exitosa en estado `en_decision` para que el
Supervisor pregunte al usuario antes de continuar.
"""


class NodeState(object):
    """Estados de un nodo dentro de un flujo."""
    PENDIENTE = "pendiente"
    LISTA = "lista"
    EN_CURSO = "en_curso"
    EXITOSA = "exitosa"
    PARCIAL = "parcial"
    FALLIDA = "fallida"
    OMITIDA = "omitida"
    EN_DECISION = "en_decision"

    FINALES = (EXITOSA, PARCIAL, FALLIDA, OMITIDA, EN_DECISION)


class FlowNode(object):
    """Un nodo del grafo: una tarea de un componente con entradas y salidas."""

    def __init__(self, name, task, inputs=None, outputs=None, params=None,
                 wait_seconds=3600, decision_point=False):
        self.name = name
        self.task = task  # "componente.tarea"
        self.inputs = dict(inputs or {})  # {"log": "$log", ...}
        self.outputs = dict(outputs or {})  # {"modelo": "modelo", ...}
        self.params = dict(params or {})
        self.wait_seconds = wait_seconds
        self.state = NodeState.PENDIENTE
        self.record = None  # registro final de la tarea (o error)
        self.decision_point = decision_point  # ¿Es este nodo un punto de decisión?


class Workflow(object):
    """Ejecuta un grafo de nodos resolviendo dependencias por artefacto.

    `executor(task, inputs, params, run_id)` es la función que despacha una
    tarea y devuelve el registro final del componente.
    """

    def __init__(self, nodes, run_id=None, executor=None, external_refs=None):
        self.nodes = list(nodes)
        self.run_id = run_id
        self.executor = executor
        self.refs = {}  # clave -> {"run_id": ..., "artifact_id": ...}
        self.external_refs = external_refs or {}
        self.results = {}  # nombre de nodo -> {"state", "record", ...}

    # ---- construccion del grafo -------------------------------------------

    def validate(self, external_refs=None):
        """Valida el grafo antes de ejecutar.

        Devuelve una lista de problemas (vacia si todo va bien):

          - salida duplicada entre dos nodos,
          - entrada no cubierta por ninguna salida ni por entradas externas,
          - parámetro simbólico sin valor en las entradas externas,
          - ciclo en el grafo de dependencias.
        """
        problems = []
        entradas_externas = set((external_refs or {}).keys())

        # Productor de cada clave de salida.
        productor_por_clave = {}
        for node in self.nodes:
            for clave in node.outputs.values():
                if clave in productor_por_clave:
                    problems.append(
                        "la salida %r es producida por %s y por %s"
                        % (clave, productor_por_clave[clave], node.name)
                    )
                else:
                    productor_por_clave[clave] = node.name

        # Cada "$clave" que un nodo pide debe venir de una entrada externa o de
        # la salida de otro nodo.
        for node in self.nodes:
            for ref in node.inputs.values():
                clave = _desreferenciar(ref)
                if clave not in entradas_externas and clave not in productor_por_clave:
                    problems.append(
                        "el nodo %s pide la entrada %s, que nadie produce y no es entrada externa"
                        % (node.name, clave)
                    )
            for name, value in node.params.items():
                if isinstance(value, str) and value.startswith("$"):
                    clave = _desreferenciar(value)
                    if clave not in entradas_externas:
                        problems.append(
                            "el parámetro %s del nodo %s pide el valor externo %s"
                            % (name, node.name, clave)
                        )

        # Grafico de dependencias para detectar ciclos.
        grafo = {node.name: [] for node in self.nodes}
        for node in self.nodes:
            for ref in node.inputs.values():
                clave = _desreferenciar(ref)
                productor = productor_por_clave.get(clave)
                if productor:
                    if productor == node.name:
                        problems.append("ciclo detectado: %s -> %s" % (node.name, node.name))
                    else:
                        grafo[node.name].append(productor)

        _visitante = {}
        _pila = []

        def dfs(nodo):
            _visitante[nodo] = 1  # en pila
            _pila.append(nodo)
            for dep in grafo.get(nodo, []):
                if _visitante.get(dep) == 1:
                    ciclo = " -> ".join(_pila[_pila.index(dep):] + [dep])
                    problems.append("ciclo detectado: %s" % ciclo)
                elif _visitante.get(dep) is None:
                    dfs(dep)
            _pila.pop()
            _visitante[nodo] = 2  # visitado

        for nodo in grafo:
            if _visitante.get(nodo) is None:
                dfs(nodo)

        return problems

    # ---- ejecución ---------------------------------------------------------

    def run(self, external_refs=None, max_rondas=None):
        """Ejecuta el flujo nodo a nodo.

        `external_refs`: referencias de entrada del flujo (ej. {"log": ref}).
        Levanta `ValueError` si el grafo tiene problemas de validación
        (salidas duplicadas, entradas sin cubrir o ciclos).
        Devuelve `self.results` (nombre de nodo -> resultado).
        """
        effective_external_refs = external_refs if external_refs is not None else self.external_refs
        problemas = self.validate(effective_external_refs)
        if problemas:
            raise ValueError("grafo invalido: %s" % "; ".join(problemas))

        self.refs.update(effective_external_refs)

        if self.run_id is None:
            from shared.data_access.ids import new_id
            self.run_id = new_id("run")

        max_rondas = max_rondas or (len(self.nodes) + 1) * 2
        ronda = 0

        while ronda < max_rondas:
            ronda += 1
            listos = self._nodos_listos()
            if not listos:
                break

            _marcar_omitidos(self)

            listos = self._nodos_listos()
            if not listos:
                break

            for node in listos:
                self._ejecutar_nodo(node)

            if all(node.state in NodeState.FINALES for node in self.nodes):
                break

            # Pausa si hay un nodo en decisión esperando respuesta del usuario.
            if self._hay_decision_pendiente():
                return dict(self.results)

        # Cualquier nodo que quede pendiente sin entradas resueltas se omite.
        for node in self.nodes:
            if node.state == NodeState.PENDIENTE:
                node.state = NodeState.OMITIDA
                self._registrar_resultado(node)

        return dict(self.results)

    def reanudar(self, decision, max_rondas=None):
        """Continua el flujo tras una decision del usuario.

        `decision` debe ser "prosimos" o "bimp". Ejecuta el nodo seleccionado
        y omite el otro, luego continua la ejecucion hasta terminar o volver
        a detenerse en un punto de decision.
        """
        nodo_prosimos = None
        nodo_bimp = None
        nodo_fusionar = None
        for node in self.nodes:
            if node.name == "prosimos":
                nodo_prosimos = node
            elif node.name == "bimp":
                nodo_bimp = node
            elif node.name == "fusionar":
                nodo_fusionar = node

        if nodo_prosimos is None or nodo_bimp is None:
            raise ValueError("el flujo no contiene nodos prosimos y bimp")
        if nodo_fusionar is None or nodo_fusionar.state != NodeState.EN_DECISION:
            raise ValueError("el flujo no está esperando una decisión de simulador")

        # Marcar el nodo fusionar como EXITOSA (ya se ejecutó y estaba en EN_DECISION)
        if nodo_fusionar:
            nodo_fusionar.state = NodeState.EXITOSA
            self._registrar_resultado(nodo_fusionar)

        # Restaurar refs del nodo fusionar para que los simuladores las vean.
        if nodo_fusionar and nodo_fusionar.record:
            outputs = nodo_fusionar.record.get("outputs") or {}
            for clave_ref, valor in outputs.items():
                if valor:
                    self.refs[clave_ref] = valor

        if decision == "prosimos":
            # Ejecutar prosimos realmente
            self._ejecutar_nodo(nodo_prosimos)
            # Marcar bimp como omitido
            nodo_bimp.state = NodeState.OMITIDA
            self._registrar_resultado(nodo_bimp)
        elif decision == "bimp":
            # Ejecutar bimp realmente
            self._ejecutar_nodo(nodo_bimp)
            # Marcar prosimos como omitido
            nodo_prosimos.state = NodeState.OMITIDA
            self._registrar_resultado(nodo_prosimos)
        else:
            raise ValueError("decision invalida: %r (usa 'prosimos' o 'bimp')" % decision)

        return self.run(max_rondas=max_rondas)

    def _nodos_listos(self):
        """Nodos pendientes cuyas entradas ya están resueltas."""
        listos = []
        for node in self.nodes:
            if node.state != NodeState.PENDIENTE:
                continue
            if all(_desreferenciar(ref) in self.refs for ref in node.inputs.values()):
                listos.append(node)
        return listos

    def _ejecutar_nodo(self, node):
        node.state = NodeState.EN_CURSO
        inputs_resueltos = {}
        for nombre_param, ref in node.inputs.items():
            clave = _desreferenciar(ref)
            inputs_resueltos[nombre_param] = self.refs[clave]
        params_resueltos = {}
        for nombre_param, value in node.params.items():
            if isinstance(value, str) and value.startswith("$"):
                params_resueltos[nombre_param] = self.refs[_desreferenciar(value)]
            else:
                params_resueltos[nombre_param] = value

        try:
            record = self.executor(
                node.task, inputs=inputs_resueltos, params=params_resueltos,
                run_id=self.run_id,
            )
            node.record = record
            status = record.get("status") if isinstance(record, dict) else None

            if node.decision_point and status == NodeState.EXITOSA:
                # Punto de decisión: detenerse tras ejecucion exitosa.
                node.state = NodeState.EN_DECISION
                node.record["decision_point"] = True
                node.record["pendiente"] = ("prosimos", "bimp")
            elif status == NodeState.EXITOSA:
                node.state = NodeState.EXITOSA
                # Guardar las salidas declaradas para los dependientes.
                outputs = record.get("outputs") or {}
                for nombre_salida, clave_ref in node.outputs.items():
                    self.refs[clave_ref] = outputs.get(nombre_salida)
            elif status == NodeState.PARCIAL:
                node.state = NodeState.PARCIAL
            else:
                node.state = NodeState.FALLIDA
        except Exception as exc:  # error de transporte o contrato del nodo
            node.state = NodeState.FALLIDA
            node.record = {"error": {"code": "node_error", "message": str(exc)}}

        self._registrar_resultado(node)

    def _hay_decision_pendiente(self):
        """Devuelve True si hay un nodo en estado EN_DECISION."""
        return any(node.state == NodeState.EN_DECISION for node in self.nodes)

    def _registrar_resultado(self, node):
        self.results[node.name] = {
            "state": node.state,
            "task": node.task,
            "task_id": (node.record or {}).get("task_id"),
            "run_id": (node.record or {}).get("run_id"),
            "status": (node.record or {}).get("status"),
            "record": node.record,
        }


def _desreferenciar(ref):
    """Extrae la clave simbolica de una referencia "$clave" o devuelve la clave
    si ya es un string plano."""
    if isinstance(ref, str) and ref.startswith("$") and len(ref) > 1:
        return ref[1:]
    return ref


def _marcar_omitidos(workflow):
    """Marca como omitidos los nodos pendientes que dependen de un nodo
    no-exitoso ya finalizado."""
    no_exitosos = {
        node.name for node in workflow.nodes
        if node.state in (NodeState.FALLIDA, NodeState.PARCIAL, NodeState.OMITIDA)
    }
    if not no_exitosos:
        return
    productor_por_clave = {}
    for node in workflow.nodes:
        for clave in node.outputs.values():
            productor_por_clave[clave] = node.name
    for node in workflow.nodes:
        if node.state != NodeState.PENDIENTE:
            continue
        for ref in node.inputs.values():
            clave = _desreferenciar(ref)
            if productor_por_clave.get(clave) in no_exitosos:
                node.state = NodeState.OMITIDA
                workflow._registrar_resultado(node)
                break
