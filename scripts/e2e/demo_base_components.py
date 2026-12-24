#!/usr/bin/env python3
"""Demostración por consola del flujo de simulación con componentes desacoplados.

Ejecuta en orden los componentes ya extraídos, cada uno como un servicio
independiente que solo se comunica con los demás por el contrato:

    Simod (AS-IS) -> Simod (TO-BE) -> Merger -> Prosimos -> BIMP

Antes de iniciar se puede configurar el servicios de almacenamiento:
    Local: cp infra/local/.env.local infra/local/.env

    S3/MinIO:
    cp infra/local/.env.s3 infra/local/.env   <- Aún está en desarrollo, no se recomienda usarlo.
    docker compose -f infra/local/docker-compose.yml --profile s3 up -d simod prosimos merger bimp

Uso, desde la raíz del repo y con los servicios levantados:

    docker compose -f infra/local/docker-compose.yml up -d simod prosimos merger bimp   <- levanta los servicios para local
    docker compose -f infra/local/docker-compose.yml ps
    python scripts/e2e/demo_base_components.py

Para parar los contendores:

    docker compose -f infra/local/docker-compose.yml down
    docker compose -f infra/local/docker-compose.yml down -v

Opciones útiles: --pausa (espera Enter entre pasos), --casos N, --sin-color.
Solo usa la biblioteca estándar y el cliente HTTP del repo.
"""
import argparse
import configparser
import itertools
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from shared.data_access.ids import new_id  # noqa: E402
from shared.runtime.examples import client as api  # noqa: E402

COMPOSE_FILE = ROOT / "infra" / "local" / "docker-compose.yml"
PORTS = {"simod": 8003, "prosimos": 8004, "merger": 8005, "bimp": 8006}
FINAL = ("exitosa", "parcial", "fallida")
EJEMPLO = ROOT / "legacy" / "DeclarativeProcessSimulation" / "docs" / "example"
BASELINE = ROOT / "baseline_v0" / "data"
MAX_ESPERA = 3600  # segundos por paso
LEER_META = (
    "import json,sys;from shared.data_access import LocalDiskStore;"
    "print(json.dumps(LocalDiskStore().leer_metadatos({'run_id':sys.argv[1],'artifact_id':sys.argv[2]})))"
)


# ---------------------------------------------------------------- presentación

class Ui(object):
    def __init__(self, color):
        self.color = color
        self.tty = sys.stdout.isatty()
        self.ancho = shutil.get_terminal_size((90, 20)).columns - 1
        self._ultimo = None

    def c(self, codigo, texto):
        return "\033[%sm%s\033[0m" % (codigo, texto) if self.color else texto

    def titulo(self, texto):
        print("\n" + self.c("1;36", texto))

    def ok(self, texto):
        print("  " + self.c("32", "[ok]") + " " + texto)

    def aviso(self, texto):
        print("  " + self.c("33", "[!]") + "  " + texto)

    def error(self, texto):
        print("  " + self.c("31", "[x]") + " " + texto)

    def detalle(self, texto):
        print("       " + self.c("2", texto))

    def linea(self, texto=""):
        print(texto)

    def vivo(self, texto, clave):
        """Línea que se actualiza en el mismo sitio; sin terminal, una línea nueva solo si cambia `clave`."""
        if self.tty:
            sys.stdout.write("\r" + texto[: self.ancho].ljust(self.ancho))
            sys.stdout.flush()
        elif clave != self._ultimo:
            print("  . " + clave)
        self._ultimo = clave

    def borrar_vivo(self):
        if self.tty:
            sys.stdout.write("\r" + " " * self.ancho + "\r")
            sys.stdout.flush()
        self._ultimo = None


def tiempo(segundos):
    segundos = int(round(segundos))
    return "%d s" % segundos if segundos < 60 else "%d min %02d s" % (segundos // 60, segundos % 60)


def salir(ui, texto, codigo=2, ayuda=None):
    ui.error(texto)
    for linea in (ayuda or []):
        ui.detalle(linea)
    sys.exit(codigo)


# ---------------------------------------------------------------- docker y datos

def dc(*args):
    return subprocess.run(["docker", "compose", "-f", str(COMPOSE_FILE)] + list(args), cwd=str(ROOT),
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def ultima_linea_json(texto):
    lineas = [l for l in texto.strip().splitlines() if l.strip()]
    return json.loads(lineas[-1]) if lineas else None


def leer_regla(ruta):
    """Lee rules.ini igual que el repo original: ruta, variación y tipo de regla."""
    cfg = configparser.ConfigParser()
    cfg.read(str(ruta), encoding="utf-8")
    texto = cfg["RULES"]["path"].strip()
    partes = [p.strip() for p in texto.split(">>")]
    if "*" in partes:
        tipo = "eventually"
    elif "^" in texto:
        tipo = "not_allowed"
    elif ">>" in texto:
        tipo = "directly"
    else:
        tipo = "required"
    return {"kind": tipo, "path": texto, "variation": cfg["RULES"].get("variation", "=1").strip()}


def resolver_entradas(args, ui):
    log = Path(args.log) if args.log else EJEMPLO / "PurchasingExample.csv"
    config = Path(args.config) if args.config else EJEMPLO / "configuration.yaml"
    regla_ini = Path(args.regla) if args.regla else next(
        (p for p in (BASELINE / "0.logs" / "PurchasingExample" / "rules.ini", EJEMPLO / "rules.ini") if p.is_file()),
        EJEMPLO / "rules.ini")
    faltan = [str(p) for p in (log, config, regla_ini) if not p.is_file()]
    if faltan:
        salir(ui, "No encuentro estos archivos de entrada:", 2,
              faltan + ["Indícalos con --log, --config y --regla, o inicializa el submódulo legacy/."])
    generado = Path(args.generado) if args.generado else BASELINE / "2.hallucination_logs" / "PurchasingExample" / "PurchasingExample.csv"
    nota_generado = "de una corrida anterior (baseline_v0)"
    if not generado.is_file():
        generado, nota_generado = log, "se reutiliza el log original (no hay un log generado previo; para generarlo usa demo_full_pipeline.py)"
    return {"log": log, "config": config, "regla_ini": regla_ini, "regla": leer_regla(regla_ini),
            "generado": generado, "nota_generado": nota_generado}


def registrar_entradas(ui, datos, args):
    """Sube los archivos de entrada al almacén (como artefactos del usuario). Devuelve run_id y referencias."""
    stage = "/tmp/demo_" + time.strftime("%H%M%S")
    nombre = datos["log"].stem
    r = dc("exec", "-T", "simod", "mkdir", "-p", stage)
    if r.returncode != 0:
        salir(ui, "No pude hablar con los contenedores (docker compose).", 2,
              [(r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else "sin detalle",
               "Levántalos con: docker compose -f infra/local/docker-compose.yml up -d simod prosimos merger bimp"])
    run = {"id": None}

    def subir(carpeta, archivos):
        destino = "%s/%s" % (stage, carpeta)
        dc("exec", "-T", "simod", "mkdir", "-p", destino)
        for archivo in archivos:
            r = dc("cp", str(archivo), "simod:%s/" % destino)
            if r.returncode != 0:
                salir(ui, "No pude copiar %s al contenedor." % archivo.name, 2, [(r.stderr or "").strip()[:200]])
        return destino

    def registrar(tipo, carpeta, extra=()):
        cmd = ["exec", "-T", "simod", "python", "-m", "shared.data_access.ingest", "--type", tipo,
               "--source", carpeta, "--log-name", nombre] + (["--run", run["id"]] if run["id"] else []) + list(extra)
        r = dc(*cmd)
        try:
            ref = ultima_linea_json(r.stdout)
        except ValueError:
            ref = None
        if r.returncode != 0 or not ref or "artifact_id" not in ref:
            detalle = json.dumps(ref, ensure_ascii=False) if ref else (r.stderr or r.stdout).strip()[:200]
            salir(ui, "No pude registrar un archivo de entrada (%s)." % tipo, 2, [detalle])
        run["id"] = ref["run_id"]
        return ref

    regla = datos["regla"]
    flags_regla = ["--rule-kind", regla["kind"], "--rule-path", regla["path"], "--rule-variation", regla["variation"]]
    refs = {}
    d_log = subir("log", [datos["log"]])
    d_cfg = subir("config", [datos["config"]])
    d_gen = subir("generado", [datos["generado"]]) if datos["generado"] != datos["log"] else d_log
    d_regla = subir("regla", [datos["regla_ini"]])
    refs["log"] = registrar("declarative.event_log", d_log)
    refs["cfg_asis"] = registrar("declarative.simod_config", d_cfg, ["--scenario", "AS-IS"])
    refs["cfg_tobe"] = registrar("declarative.simod_config", d_cfg, ["--scenario", "TO-BE"])
    refs["glog"] = registrar("declarative.generated_log", d_gen, ["--variant", "Rules Based Random Choice"] + flags_regla)
    refs["regla"] = registrar("declarative.rules", d_regla, flags_regla)
    return run["id"], refs


def metadatos(ref):
    r = dc("exec", "-T", "simod", "python", "-c", LEER_META, ref["run_id"], ref["artifact_id"])
    try:
        return ultima_linea_json(r.stdout) or {}
    except ValueError:
        return {}


# ---------------------------------------------------------------- pasos

def det_simod(m, _args):
    meta = m.get("modelo", {})
    archivos = [f["path"] for f in meta.get("files", [])]
    if not archivos:
        return []
    principal = (meta.get("attributes") or {}).get("bpmn_file", archivos[0])
    return ["modelo: %s (+%d archivos de apoyo)" % (principal, len(archivos) - 1)]


def det_merger(m, _args):
    a = m.get("fusionado", {}).get("attributes") or {}
    if not a:
        return []
    return ["tareas emparejadas: %s  |  solo en AS-IS: %d  |  solo en TO-BE: %d"
            % (a.get("matched_tasks"), len(a.get("only_asis_tasks", [])), len(a.get("only_tobe_tasks", [])))]


def det_prosimos(m, _args):
    meta = m.get("resultado", {})
    archivos = [f["path"] for f in meta.get("files", [])]
    avisos = "con avisos de simulación" if "simulation_warnings.txt" in archivos else "sin avisos"
    return ["%s casos simulados, %s" % ((meta.get("attributes") or {}).get("total_cases", "?"), avisos)] if archivos else []


def det_bimp(m, _args):
    res = (m.get("resultado", {}).get("attributes") or {})
    dist = ((m.get("modelo_bimp", {}).get("attributes") or {}).get("arrival_distribution") or {})
    lineas = []
    if res:
        lineas.append("%s casos simulados (%s filas en el CSV)" % (res.get("cases_simulated"), res.get("rows")))
    if dist.get("prosimos"):
        lineas.append("distribución de llegadas: %s -> %s (nombre traducido para BIMP)" % (dist["prosimos"], dist["bimp"]))
    return lineas


PASOS = [
    dict(clave="asis", nombre="Simod: modelo AS-IS", svc="simod", tarea="simod.descubrir_asis",
         que="Descubre el proceso actual a partir del log original.",
         entradas={"log": "log", "config": "cfg_asis"}, params=lambda n: {}, salidas={"modelo": "asis"}, det=det_simod),
    dict(clave="tobe", nombre="Simod: modelo TO-BE", svc="simod", tarea="simod.descubrir_tobe",
         que="Descubre el proceso que se obtiene con el log generado con la regla.",
         entradas={"log": "glog", "config": "cfg_tobe"}, params=lambda n: {}, salidas={"modelo": "tobe"}, det=det_simod),
    dict(clave="merger", nombre="Merger: fusionar AS-IS y TO-BE", svc="merger", tarea="merger.fusionar",
         que="Toma el flujo del TO-BE y le pone las llegadas y los recursos del AS-IS.",
         entradas={"asis": "asis", "tobe": "tobe", "regla": "regla"}, params=lambda n: {},
         salidas={"fusionado": "fusionado"}, det=det_merger),
    dict(clave="prosimos", nombre="Prosimos: simular", svc="prosimos", tarea="prosimos.simular",
         que="Simula el modelo fusionado y produce un log y estadísticas.",
         entradas={"modelo": "tobe", "fusionado": "fusionado"}, params=lambda n: {"total_cases": n},
         salidas={"resultado": "res_prosimos"}, det=det_prosimos),
    dict(clave="bimp", nombre="BIMP: simular", svc="bimp", tarea="bimp.simular",
         que="Simula el mismo modelo con el motor de BIMP (se comprueba que de verdad produzca casos).",
         entradas={"modelo": "tobe", "fusionado": "fusionado"}, params=lambda n: {"total_cases": n},
         salidas={"modelo_bimp": "bimp_modelo", "resultado": "res_bimp"}, det=det_bimp),
]
COPIAR = [("tobe", "modelo_tobe"), ("fusionado", "modelo_fusionado"), ("res_prosimos", "resultado_prosimos"),
          ("res_bimp", "resultado_bimp")]


def esperar_tarea(ui, base, rec, run_id):
    cuadros = itertools.cycle("|/-\\")
    inicio = time.time()
    while rec["status"] not in FINAL:
        mensaje = rec["progress"][-1]["message"] if rec.get("progress") else "en cola, esperando turno"
        ui.vivo("  %s %s  [%s]" % (next(cuadros), mensaje, tiempo(time.time() - inicio)), mensaje)
        if time.time() - inicio > MAX_ESPERA:
            ui.borrar_vivo()
            return None
        time.sleep(0.5)
        estado, rec = api.request("GET", "%s/tasks/%s?run_id=%s" % (base, rec["task_id"], run_id))
        if estado != 200:
            ui.borrar_vivo()
            return None
    ui.borrar_vivo()
    return rec


def ejecutar_paso(ui, numero, total, paso, run_id, refs, args):
    ui.titulo("Paso %d de %d - %s" % (numero, total, paso["nombre"]))
    ui.detalle(paso["que"])
    if args.pausa:
        input("  [Enter para ejecutar] ")
    base = "http://127.0.0.1:%d" % PORTS[paso["svc"]]
    cuerpo = {"run_id": run_id, "task_id": new_id("task"), "task": paso["tarea"],
              "inputs": dict((n, refs[k]) for n, k in paso["entradas"].items()), "params": paso["params"](args.casos)}
    try:
        estado, rec = api.submit(base, cuerpo)
        if estado in (200, 202):
            rec = esperar_tarea(ui, base, rec, run_id)
        else:
            rec = None
    except OSError:
        rec = None
    if rec is None:
        ui.error("El servicio %s no respondió como se esperaba." % paso["svc"])
        ui.detalle("Revisa: docker compose -f infra/local/docker-compose.yml logs %s --tail 30" % paso["svc"])
        return None
    if rec["status"] == "fallida":
        err = rec.get("error") or {}
        ui.error("Falló en %s (%s)" % (err.get("stage", "?"), err.get("code", "?")))
        for linea in (err.get("message") or "").strip().splitlines()[:4]:
            ui.detalle(linea[:150])
        ui.detalle("Más detalle: docker compose -f infra/local/docker-compose.yml logs %s --tail 30" % paso["svc"])
        return rec
    for nombre_salida, clave in paso["salidas"].items():
        refs[clave] = rec["outputs"][nombre_salida]
    (ui.ok if rec["status"] == "exitosa" else ui.aviso)("terminó en %s" % tiempo(rec.get("duration_seconds") or 0)
                                                      + ("" if rec["status"] == "exitosa" else " (resultado parcial)"))
    metas = dict((n, metadatos(r)) for n, r in rec["outputs"].items())
    for linea in paso["det"](metas, args):
        ui.detalle(linea)
    return rec


def copiar_resultados(ui, run_id, refs, destino):
    """Copia los resultados a tu equipo. Devuelve (carpeta o None, nombres copiados, fallos)."""
    base = (ROOT / destino / run_id).resolve()
    base.mkdir(parents=True, exist_ok=True)  # docker cp exige que exista la carpeta que contendrá el destino
    copiados, fallos = [], []
    for clave, nombre in COPIAR:
        ref = refs.get(clave)
        if not ref:
            continue
        origen = "simod:/data/store/%s/artifacts/%s/data" % (ref["run_id"], ref["artifact_id"])
        r = dc("cp", origen, str(base / nombre))
        if r.returncode == 0:
            copiados.append(nombre)
        else:
            salida = (r.stderr or r.stdout).strip()
            fallos.append((nombre, salida.splitlines()[-1] if salida else "sin detalle"))
    return (base if copiados else None), copiados, fallos


def parse_args():
    p = argparse.ArgumentParser(description="Demostración por consola de los componentes de simulación.")
    p.add_argument("--casos", type=int, default=20, help="casos a simular en Prosimos y BIMP (defecto 20)")
    p.add_argument("--pausa", action="store_true", help="esperar Enter antes de cada paso")
    p.add_argument("--sin-color", action="store_true", help="sin colores")
    p.add_argument("--salida", default="demo_resultados", help="carpeta donde copiar los resultados")
    p.add_argument("--no-copiar", action="store_true", help="no copiar los resultados a tu equipo")
    p.add_argument("--log", help="log de eventos original (.csv)")
    p.add_argument("--generado", help="log generado con la regla (.csv)")
    p.add_argument("--config", help="configuración de Simod (.yaml)")
    p.add_argument("--regla", help="archivo rules.ini")
    return p.parse_args()


def main():
    args = parse_args()
    if os.name == "nt":
        os.system("")  # activa los colores ANSI en la consola de Windows
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    ui = Ui(color=not args.sin_color and "NO_COLOR" not in os.environ)
    inicio = time.time()

    ui.linea(ui.c("1", "=" * 70))
    ui.linea(ui.c("1", "  Simulación de procesos con componentes desacoplados"))
    ui.linea(ui.c("2", "  Cada paso es un servicio independiente; solo se hablan por el contrato."))
    ui.linea(ui.c("1", "=" * 70))

    if shutil.which("docker") is None:
        salir(ui, "No encuentro el comando `docker`.", 2, ["Instala Docker Desktop o ábrelo y vuelve a intentar."])
    caidos = []
    for nombre, puerto in PORTS.items():
        try:
            api.request("GET", "http://127.0.0.1:%d/health" % puerto)
        except OSError:
            caidos.append(nombre)
    if caidos:
        salir(ui, "Estos servicios no responden: %s" % ", ".join(caidos), 2,
              ["Levántalos con: docker compose -f infra/local/docker-compose.yml up -d simod prosimos merger bimp",
               "Y espera a que estén 'healthy' (docker compose -f infra/local/docker-compose.yml ps)."])
    ui.ok("servicios activos: " + ", ".join(PORTS))

    total = len(PASOS) + 1
    ui.titulo("Paso 1 de %d - Preparar los datos de entrada" % total)
    datos = resolver_entradas(args, ui)
    ui.detalle("Se registran como artefactos del usuario en el almacén compartido.")
    if args.pausa:
        input("  [Enter para ejecutar] ")
    run_id, refs = registrar_entradas(ui, datos, args)
    regla = datos["regla"]
    ui.ok("%-21s %s" % ("log de eventos", datos["log"].name))
    ui.ok("%-21s %s" % ("configuración Simod", datos["config"].name))
    ui.ok("%-21s %s - %s" % ("log generado", datos["generado"].name, datos["nota_generado"]))
    ui.ok("%-21s %s" % ("regla", regla["path"]))
    ui.detalle("%-21s tipo %s, variación %s" % ("", regla["kind"], regla["variation"]))
    ui.detalle("corrida: %s" % run_id)

    resumen = []
    for i, paso in enumerate(PASOS, 2):
        t0 = time.time()
        rec = ejecutar_paso(ui, i, total, paso, run_id, refs, args)
        estado = rec["status"] if rec else "sin respuesta"
        resumen.append((paso["nombre"], estado, time.time() - t0))
        if not rec or rec["status"] == "fallida":
            ui.linea("")
            ui.error("La demostración se detiene aquí.")
            return 1

    ui.titulo("Resumen")
    for nombre, estado, segundos in resumen:
        ui.linea("  %-34s %s  %s" % (nombre, ui.c("32" if estado == "exitosa" else "33", "%-9s" % estado), ui.c("2", tiempo(segundos))))
    ui.linea(ui.c("2", "  Tiempo total: %s" % tiempo(time.time() - inicio)))
    if not args.no_copiar:
        carpeta, copiados, fallos = copiar_resultados(ui, run_id, refs, args.salida)
        ui.linea("")
        if carpeta:
            ui.ok("resultados copiados en %s" % carpeta)
            ui.detalle(", ".join(copiados))
        for nombre, motivo in fallos:
            ui.aviso("no pude copiar %s: %s" % (nombre, motivo[:120]))
    ui.linea("")
    ui.linea(ui.c("2", "  Esta demostración no incluye Declarative, Trainer ni Predictor (el log generado se aporta como dato); para el flujo completo usa demo_full_pipeline.py."))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n  Interrumpido. Las tareas en curso siguen en los servicios.")
        sys.exit(130)