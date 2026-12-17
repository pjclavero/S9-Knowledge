# -*- coding: utf-8 -*-
"""Encargo D — la ingesta REAL toma los proveedores del almacén (la web), no de `worker.env`.

Con `handle_ingest_v3` de verdad (proceso hijo incluido) y el almacén declarado
que fija la suite (`review.sqlite3` fresco por caso):

  1. la marca de RESERVADO viaja hasta el resolver: una fuente sin visibilidad
     declarada (`secret` por defecto) y SOLO un proveedor remoto falla con
     `IA_RESERVADO_SIN_PROVEEDOR_LOCAL`, y el remoto no recibe ni una petición;
  2. con un local caído y un remoto encendido, lo reservado tampoco sale: el
     acuse dice que el local no contestó y el remoto sigue sin peticiones;
  3. lo que la web eligió (proveedor, modelo) es lo que se llama, aunque el
     entorno diga otra cosa, y cada decisión de enrutado queda en el acuse
     (`enrutado_ia`) y en el almacén, con el id del trabajo.

El remoto es un `http.server` REAL en 127.0.0.1; el transporte de Ollama se
sustituye en su único punto (`ollama_client._urllib_transport`), y las llamadas
se apuntan en un fichero porque la corrida ocurre en un proceso hijo.
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from jobs.handlers import ingest_v3  # noqa: E402
from knowledge_v3 import proveedores_ia as pia  # noqa: E402
from knowledge_v3.extraction import ollama_client as oc  # noqa: E402

CLAVE_MAESTRA = "clave-maestra-de-laboratorio-" + "k" * 40
CLAVE = "nvapi-LABORATORIO-NO-ES-REAL-0123456789-3f7a"
MODELO_WEB = "elegido-en-la-web"


class _Sesion:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, *args, **kwargs):
        return []


class _GrafoVacio:
    def session(self, **kwargs):
        return _Sesion()

    def verify_connectivity(self):
        return None

    def close(self):
        return None


class _Remoto:
    """Un servicio «remoto» real que cuenta cada petición que le llega."""

    def __init__(self):
        self.peticiones: list = []
        servidor = self

        class _Manejador(BaseHTTPRequestHandler):
            def _responder(self):
                largo = int(self.headers.get("Content-Length") or 0)
                servidor.peticiones.append(
                    (self.path, self.rfile.read(largo).decode("utf-8") if largo else ""))
                crudo = json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(crudo)))
                self.end_headers()
                self.wfile.write(crudo)

            do_GET = _responder
            do_POST = _responder

            def log_message(self, *args):
                return None

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Manejador)
        self.url = "http://127.0.0.1:%d/v1" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def cerrar(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def remoto():
    r = _Remoto()
    yield r
    r.cerrar()


@pytest.fixture
def juego(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest_v3, "_driver_de_observacion", lambda: _GrafoVacio())
    for var in ("S9K_OLLAMA_URL", "S9K_OLLAMA_MODEL", "S9K_OLLAMA_TIMEOUT",
                "S9K_OLLAMA_RETRIES", "S9K_VAULT_ROOT", "S9K_INGEST_MAX_SECONDS",
                "S9K_NVIDIA_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(pia.ENV_CLAVE_MAESTRA, CLAVE_MAESTRA)
    carpeta = tmp_path / "ws-proveedores"
    carpeta.mkdir()
    perfil = carpeta / "perfil-operador.json"
    perfil.write_text(json.dumps(ingest_v3._perfil_por_defecto("ws-proveedores")),
                      encoding="utf-8")
    fuente = carpeta / "cronica.md"
    # Una seccion por frase: hacen falta VARIOS episodios, y los parrafos de una
    # misma seccion viajan juntos al modelo.
    fuente.write_text("# Cronica\n\n## La casa\n\n"
                      "Ilaria Vandreth dirigio la Casa del Ciervo.\n\n"
                      "## La noche\n\nLa lluvia cayo toda la noche.\n", encoding="utf-8")
    return {"source_path": str(fuente), "profile_path": str(perfil)}


def _configurar(proveedores: list, *, externos: bool) -> pia.AlmacenProveedores:
    """Lo que hace la pantalla: alta, función, política. Sin carga que espere."""
    alm = pia.AlmacenProveedores()
    ids = []
    for datos in proveedores:
        remoto = datos["tipo"] not in pia.TIPOS_LOCALES
        ids.append(alm.guardar_proveedor(dict(datos), credencial=CLAVE if remoto else None))
    alm.asignar_funcion("extraccion", [(pid, None) for pid in ids])
    # Umbrales que el sistema de la CI no puede superar: aquí se prueba la
    # privacidad y el cableado, no la carga (eso va en la suite de la cadena).
    alm.fijar_politica(externos, pia.validar_umbrales({
        "psi_memoria_some_avg60": 100, "psi_io_some_avg60": 100,
        "memoria_disponible_min_mb": 0, "latencia_max_s": 3600, "cola_max": 100000,
        "espera_reservado_s": 0, "paginas_local_max": 1000000,
        "paginas_rafaga_min": 1000000}))
    return alm


def _llamadas_ollama(monkeypatch, tmp_path, contesta: bool) -> Path:
    registro = tmp_path / "llamadas-ollama.jsonl"

    def transporte(url, payload, timeout):
        with open(registro, "a", encoding="utf-8") as f:
            f.write(json.dumps({"url": url, "modelo": payload.get("model"),
                                "options": payload.get("options"),
                                "keep_alive": payload.get("keep_alive")}) + "\n")
        if not contesta:
            raise TimeoutError("timed out")
        return {"response": json.dumps({"mentions": [], "claims": [], "abstentions": []}),
                "model": payload["model"]}

    monkeypatch.setattr(oc, "_urllib_transport", transporte)
    return registro


def _leer(registro: Path) -> list:
    if not registro.exists():
        return []
    return [json.loads(l) for l in registro.read_text(encoding="utf-8").splitlines() if l]


def _peticiones_de_contenido(remoto: _Remoto) -> list:
    return [p for p in remoto.peticiones if p[0].endswith("/chat/completions")]


# ===========================================================================
# 1. Reservado + solo remoto: falla con su código y no sale nada
# ===========================================================================

def test_reservado_con_solo_un_remoto_falla_con_su_codigo_y_no_sale_nada(
        juego, remoto, monkeypatch, tmp_path):
    _configurar([{"nombre": "Remoto", "tipo": pia.TIPO_NVIDIA, "endpoint": remoto.url,
                  "modelo": "m", "visibilidades": ["player", "reference"]}], externos=True)
    codigo = None
    try:
        ingest_v3.handle_ingest_v3(juego, job_id="job-d11-sin-local")
    except ingest_v3.IngestV3Error as exc:
        codigo = exc.code
    # Primero a quién llegó: un defecto que manda lo reservado fuera Y además
    # «funciona» tiene que ponerse rojo por lo que mandó.
    assert _peticiones_de_contenido(remoto) == [], (
        "CONTENIDO RESERVADO ENVIADO A UN REMOTO: %s" % remoto.peticiones)
    assert codigo == "IA_RESERVADO_SIN_PROVEEDOR_LOCAL", codigo
    assert "IA_RESERVADO_SIN_PROVEEDOR_LOCAL" in ingest_v3.PERMANENTES
    assert remoto.peticiones == [], remoto.peticiones


# ===========================================================================
# 2. Reservado + local caído + remoto encendido: no sale
# ===========================================================================

def test_reservado_con_el_local_caido_no_se_deriva_al_remoto(
        juego, remoto, monkeypatch, tmp_path):
    registro = _llamadas_ollama(monkeypatch, tmp_path, contesta=False)
    _configurar([
        {"nombre": "Local", "tipo": pia.TIPO_OLLAMA,
         "endpoint": "http://ollama.example.invalid:11434", "modelo": MODELO_WEB},
        {"nombre": "Remoto", "tipo": pia.TIPO_NVIDIA, "endpoint": remoto.url,
         "modelo": "m", "visibilidades": ["player", "reference"]},
    ], externos=True)
    r = ingest_v3.handle_ingest_v3(juego, job_id="job-d11-local-caido")
    assert _leer(registro), "el local no se llego a intentar"
    assert _peticiones_de_contenido(remoto) == [], (
        "CONTENIDO RESERVADO DERIVADO AL REMOTO TRAS CAER EL LOCAL: %s" % remoto.peticiones)
    assert "OLLAMA_NO_DISPONIBLE" in r["carencias"], r["carencias"]
    decl = r["resumen"]["extractor_semantico"]
    assert decl["reservado"] is True and decl["disponible"] is False, decl


# ===========================================================================
# 3. Manda la web, y cada decisión queda en el acuse y en el almacén
# ===========================================================================

def test_la_ingesta_usa_lo_elegido_en_la_web_y_registra_cada_decision(
        juego, monkeypatch, tmp_path):
    registro = _llamadas_ollama(monkeypatch, tmp_path, contesta=True)
    # El entorno dice OTRA cosa: no tiene que mandar.
    monkeypatch.setenv("S9K_OLLAMA_URL", "http://otro.example.invalid:11434")
    monkeypatch.setenv("S9K_OLLAMA_MODEL", "el-del-fichero")
    alm = _configurar([{"nombre": "Local", "tipo": pia.TIPO_OLLAMA,
                        "endpoint": "http://local.example.invalid:11434",
                        "modelo": MODELO_WEB, "num_ctx": "20480", "keep_alive": "10m"}],
                      externos=False)
    r = ingest_v3.handle_ingest_v3(juego, job_id="job-d-enrutado")

    hechas = _leer(registro)
    assert hechas, "la ingesta no llamo al proveedor elegido en la web"
    assert all(h["modelo"] == MODELO_WEB for h in hechas), hechas
    assert all(h["url"].startswith("http://local.example.invalid:11434") for h in hechas), (
        "SE SIGUIO USANDO worker.env: %s" % hechas)
    assert all(h["options"]["num_ctx"] == 20480 and h["keep_alive"] == "10m"
               for h in hechas), hechas
    enrutado = r["resumen"].get("enrutado_ia") or {}
    assert any(k.startswith("Local · ") for k in enrutado), enrutado
    decisiones = alm.decisiones()
    assert decisiones and all(d["trabajo"] == "job-d-enrutado" for d in decisiones), decisiones
    assert any(d["proveedor"] == "Local" for d in decisiones), decisiones
