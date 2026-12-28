"""Lo que el servicio necesita para funcionar, comprobado con su usuario y su entorno (lo lanzan `instalar.sh` y `comprobar.sh`).

    python -m comprobar_instalacion [--previa]

`--previa`: antes de arrancar por primera vez; lo que aún no puede existir no es un fallo. No cambia datos."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

FALLOS: list[str] = []
#: El contexto con el que trabaja el motor (`comprobacion.NUM_CTX`): Ollama tiene que cargar el modelo con el mismo.
NUM_CTX = 8192


def mira(nombre):
    """Ejecuta la comprobación y dice cómo ha ido. De un error que no sea nuestro, solo el tipo: su texto podría llevar algo privado."""
    def con(f):
        try:
            print(f"bien   {nombre}: {f()}")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            FALLOS.append(nombre)
            propio = isinstance(e, (AssertionError, SystemExit)) or type(e).__module__.startswith("s9k_")
            print(f"FALLA  {nombre}: {e if propio else type(e).__name__}")
    return con


def abrir(url: str):
    from s9k_integracion import http_seguro
    return http_seguro.abrir_local(urllib.request.Request(url), timeout=10)


def proveedor_en_uso(adm, env) -> tuple[str, list[str]]:
    """Con qué se genera (qué, dónde y con qué ajustes) y lo que no cuadra con la instalación: el reparto de recursos vigila
    S9K_OLLAMA_URL y S9K_MODELOS_PRODUCTO para que Stanza no empiece con el modelo cargado; si se usa otro, vigila el que no es."""
    generan = {p["provider_id"]: p for p in adm.listar() if p["enabled"] and "generacion" in p["capabilities"]}
    elegidos = adm.ajustes()["seleccion"].get("entidades")
    if not elegidos:                                          # sin elección expresa, los locales por prioridad
        elegidos = sorted((i for i, p in generan.items() if p["local"]), key=lambda i: (generan[i]["priority"], i))
    p = next((generan[i] for i in elegidos if i in generan), None)
    assert p is not None, "ninguno activo que genere: actívalo en la web"
    params, ollama = p["params"], p["kind"] == "ollama"
    concurrencia, plazo = params.get("concurrency", 1), params.get("timeout_s", 600 if ollama else 180)
    dice = f"{p['provider_id']}: {p['model']} en {p['base_url']}"
    if not ollama:
        return f"{dice}; timeout_s {plazo}; no es Ollama: S9K_OLLAMA_URL no se usa para generar", []
    ajustes = (f"num_ctx {params['num_ctx']}, keep_alive {params.get('keep_alive', 'el del servidor')}, timeout_s {plazo}, "
               f"concurrencia {concurrencia}")
    mal = []
    if p["base_url"].rstrip("/") != env["S9K_OLLAMA_URL"].rstrip("/"):
        mal.append(f"no coincide con S9K_OLLAMA_URL ({env['S9K_OLLAMA_URL']})")
    if p["model"] not in env["S9K_MODELOS_PRODUCTO"].split(","):
        mal.append(f"no coincide con el modelo de la instalación ({env['S9K_MODELOS_PRODUCTO']})")
    raros = [t for t, si in ((f"num_ctx distinto de {NUM_CTX}", params["num_ctx"] != NUM_CTX), ("timeout_s menor de 900", plazo < 900),
                             ("concurrencia distinta de 1", concurrencia != 1), ("keep_alive distinto de 5m", params.get("keep_alive") != "5m")) if si]
    aviso = f"; AVISO, no son los ajustes medidos: {', '.join(raros)}" if raros else ""
    return f"{dice}{'' if mal else ' (el de la instalación)'}; {ajustes}{aviso}", mal


def locales_sin_guarda(adm) -> list[str]:
    """Los proveedores locales activos que no son Ollama ni van en proceso: el producto les pide sin consultar la guarda ni reservar."""
    return [p["provider_id"] for p in adm.listar() if p["enabled"] and p["local"] and p["kind"] == "openai_compatible"]


def estado_guarda(orden: str | None, plazo_s: float) -> str:
    """Salida 0: permite. Si deniega, tiene que decirlo («DENEGADO motivos=…»). Al producto le basta con que la salida no sea 0, así que una
    guarda rota le parece una que deniega: la ingesta esperaría para siempre sin que nadie supiera por qué."""
    if not orden:
        return "no hay ninguna configurada"
    try:
        r = subprocess.run(shlex.split(orden), stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=plazo_s)
    except subprocess.TimeoutExpired:
        raise AssertionError(f"no contesta en {plazo_s:g} s") from None
    except (OSError, ValueError, IndexError) as e:
        raise AssertionError(f"el servicio no puede ejecutar S9K_IA_GUARDA_CMD ({type(e).__name__})") from None
    if r.returncode == 0:
        return "permite usar la IA ahora"
    motivos = re.search(r"^DENEGADO motivos=(\S.*)$", r.stdout, re.M)
    assert motivos, f"sale con {r.returncode} sin decir «DENEGADO motivos=…»: no se sabe si deniega o está rota"
    assert "sin_respuesta" not in motivos[1], "se ejecuta, pero quien tiene que responderle no contesta (motivos=sin_respuesta)"
    return f"AVISO: funciona, y ahora no deja usar la IA ({motivos[1][:200]}). Los documentos esperan en la cola"


def main() -> int:
    previa = "--previa" in sys.argv[1:]
    env = os.environ
    cfg: dict = {}

    @mira("configuración")
    def _():
        from s9k_integracion.orden_worker import leer_config
        import s9k_web.http.arranque  # noqa: F401 - que la web y sus dependencias se puedan cargar
        cfg.update(leer_config(Path(env["S9K_CONFIG_WORKER"])))
        for d in (cfg["estado"], cfg["proveedores"], env["S9K_RECURSOS_DIR"], env["S9K_WEB_CONEXIONES"], str(Path(env["S9K_WEB_CUENTAS"]).parent)):
            assert os.access(d, os.W_OK | os.X_OK), f"el servicio no puede escribir en {d}"
        return "la misma para la ingesta y la web"

    @mira("bóvedas")
    def _():
        from s9k_integracion.bovedas import detectar_bovedas, documentos_de
        validas, descartadas = detectar_bovedas(Path(cfg["raiz"]))
        con_docs = 0
        for b in validas:
            for d in documentos_de(b)[:1]:
                with open(b.carpeta / d, "rb") as f:
                    f.read(1)
                con_docs += 1
        assert validas, "no hay ninguna carpeta válida en la raíz (¿está montada?)"
        malas = f"; {len(descartadas)} carpetas descartadas por su nombre o por ser enlaces" if descartadas else ""
        return f"{len(validas)}, {con_docs} con documentos legibles{malas}"

    @mira("Neo4j")
    def _():
        from neo4j import GraphDatabase

        from s9k_integracion.escritor.conexion import _credenciales
        with GraphDatabase.driver(env["S9K_NEO4J_URL"], auth=_credenciales(), connection_timeout=10) as d:
            with d.session(database=(cfg.get("escritor_opciones") or {}).get("base")) as s:
                v = s.run("CALL dbms.components() YIELD name, versions WHERE name = 'Neo4j Kernel' RETURN versions[0] AS v").single()["v"]
                n = s.run("MATCH (n) RETURN count(n) AS n").single()["n"]
        assert v.startswith("5."), f"versión {v}: hace falta la serie 5"
        return f"versión {v}, {n} nodos"

    @mira("Ollama")
    def _():
        with abrir(env["S9K_OLLAMA_URL"].rstrip("/") + "/api/tags") as r:
            hay = {m.get("name") for m in json.loads(r.read(4 << 20)).get("models", [])}
        assert env["S9K_MODELOS_PRODUCTO"] in hay, f"no tiene el modelo {env['S9K_MODELOS_PRODUCTO']}"
        return f"responde y tiene {env['S9K_MODELOS_PRODUCTO']}"

    @mira("Stanza")
    def _():
        d = Path(env["S9K_STANZA_DIR"])
        assert os.access(d / "resources.json", os.R_OK), "falta resources.json en S9K_STANZA_DIR, o el servicio no puede leerlo"
        idiomas = sorted(p.name for p in d.iterdir() if (p / "coref").is_dir() and all(os.access(f, os.R_OK) for f in p.rglob("*.pt")))
        assert "es" in idiomas, "faltan los modelos de castellano, o el servicio no puede leerlos"
        base = Path(env["HF_HOME"]) / "hub" / "models--FacebookAI--xlm-roberta-large"
        pesos = [f for x in ("model.safetensors", "pytorch_model.bin") for f in base.glob(f"snapshots/*/{x}")]
        assert any(os.access(f, os.R_OK) for f in pesos), "falta el modelo base de la correferencia en HF_HOME, o el servicio no puede leerlo"
        return f"{', '.join(idiomas)}, con correferencia"

    @mira("modelo de embeddings")
    def _():
        d = Path(env["S9K_E5_DIR"])
        assert all(os.access(d / f, os.R_OK) for f in ("modules.json", "model.safetensors")), "no está en S9K_E5_DIR, o el servicio no puede leerlo"
        return "en su sitio"

    @mira("herramientas del sistema")
    def _():
        faltan = [x for x in ("pdftotext", "pdftoppm", "prlimit", "tesseract") if shutil.which(x) is None]
        assert not faltan, f"falta {', '.join(faltan)}"
        idiomas = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=30).stdout.split()
        assert "spa" in idiomas, "tesseract no tiene el castellano"
        return "pdftotext, pdftoppm, prlimit y tesseract"

    @mira("proveedores de IA")
    def _():
        from s9k_integracion.administracion_proveedores import AdministracionProveedores
        from s9k_integracion.credenciales import material_de_clave
        material_de_clave()
        if previa and not (Path(cfg["proveedores"]) / "proveedores.json").exists():
            return "la clave vale; se dará de alta el de Ollama"
        dice, mal = proveedor_en_uso(AdministracionProveedores(cfg["proveedores"]), env)
        # Antes de instalar no impide seguir: el proveedor se cambia en la web, y puede que haga falta esta versión para eso.
        arreglo = "cambia el proveedor en la web, o instalacion.env y vuelve a instalar"
        if not mal:
            return dice
        dice = f"{dice}. {'; '.join(mal)}: {arreglo}"
        assert previa, dice
        return f"AVISO, {dice}"

    if (Path(cfg.get("proveedores", "/nada")) / "proveedores.json").exists():
        @mira("proveedores locales sin guarda")
        def _():
            from s9k_integracion.administracion_proveedores import AdministracionProveedores
            ids = locales_sin_guarda(AdministracionProveedores(cfg["proveedores"]))
            if not ids:
                return "ninguno"
            return (f"AVISO: {', '.join(ids)} (compatible con OpenAI) usa su modelo sin consultar la guarda ni reservar memoria. Si está en esta "
                    "máquina o en la que protege la guarda, desactívalo en la web")

    @mira("guarda de IA")
    def _():
        from s9k_integracion import vigilancia
        return estado_guarda(env.get(vigilancia.VARIABLE_GUARDA), vigilancia._plazo())

    @mira("recursos")
    def _():
        from s9k_integracion import recursos
        c = recursos.desde_entorno()
        mib = recursos.TIPOS["stanza_coref"].reserva_mib
        assert mib <= c.capacidad_mib, f"Stanza reserva {mib} MiB y solo hay {c.capacidad_mib} para repartir"
        e = c.estado()
        if any(b.startswith("sin_vigilancia") for b in e["vigilancia"]["bloqueos"]):
            return "AVISO: no se procesará nada: no hay vigilante y la guarda falta o no lo permite ahora (SIN_VIGILANCIA=suspender)"
        esperan = f"; esperando: {'; '.join(e['vigilancia']['bloqueos']) or 'memoria libre o turno'}" if e["cola"] else ""
        return f"{e['memoria_disponible_mib']} MiB libres, {len(e['reservas'])} tareas pesadas en marcha{esperan}"

    if not previa:
        @mira("cola")
        def _():
            from s9k_integracion.cola import Cola
            ruta = Path(cfg["estado"]) / "cola.db"
            assert ruta.exists(), "todavía no se ha creado (¿ha arrancado la ingesta?)"
            assert Cola(ruta).parada() is None, ("detenida por una parada de emergencia, no está rota: se levanta en la web («Procesamiento») y la ingesta "
                                                "vuelve sola en un minuto o dos")
            return "sin paradas"

        @mira("web")
        def _():
            host = env["S9K_WEB_ESCUCHA"]
            host = "127.0.0.1" if host == "0.0.0.0" else f"[{host}]" if ":" in host else host
            with abrir(f"http://{host}:{env['S9K_WEB_PUERTO']}/entrar") as r:
                assert r.status == 200, f"responde {r.status}"
            return "responde"

    return 1 if FALLOS else 0


if __name__ == "__main__":
    sys.exit(main())
