"""Lo que el servicio necesita para funcionar, comprobado con su usuario y su entorno (lo lanzan `instalar.sh` y `comprobar.sh`).

    python -m comprobar_instalacion [--previa]

`--previa`: antes de arrancar por primera vez; lo que aún no puede existir no es un fallo. No cambia datos."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

FALLOS: list[str] = []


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
        faltan = [x for x in ("pdftotext", "pdftoppm", "tesseract") if shutil.which(x) is None]
        assert not faltan, f"falta {', '.join(faltan)}"
        idiomas = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=30).stdout.split()
        assert "spa" in idiomas, "tesseract no tiene el castellano"
        return "pdftotext, pdftoppm y tesseract"

    @mira("proveedores de IA")
    def _():
        from s9k_integracion.administracion_proveedores import AdministracionProveedores
        from s9k_integracion.credenciales import material_de_clave
        material_de_clave()
        if previa and not (Path(cfg["proveedores"]) / "proveedores.json").exists():
            return "la clave vale; se dará de alta el de Ollama"
        activos = [p for p in AdministracionProveedores(cfg["proveedores"]).listar() if p["enabled"]]
        assert any("generacion" in p["capabilities"] for p in activos), "ninguno activo que genere: actívalo en la web"
        return f"{len(activos)} activos"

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
            assert Cola(ruta).parada() is None, "detenida por una parada de emergencia: se decide en la web"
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
