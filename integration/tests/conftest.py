"""Dobles de prueba compartidos: sin red externa ni pesos de modelos.

Punto único que desactiva por defecto el OCR real y los modelos reales en `pytest integration`:

- `ocr_real`: Tesseract y pdftoppm de verdad. Solo con `S9K_PRUEBAS_OCR_REAL=1`; si la variable está y faltan
  las herramientas, la prueba FALLA (no se omite en silencio). Sin la marca, `tesseract` y `pdftoppm` del PATH
  son sustitutos que fallan al instante, también en los procesos hijos: el OCR real no puede ejecutarse sin
  querer (p. ej. por `ocr="auto"`).
- `modelos_reales`: Stanza, E5, el motor de A o el servidor de modelos de verdad. Solo con
  `S9K_PRUEBAS_MODELOS_REALES=1`. Sin la marca se retiran `S9K_E5_DIR`, `S9K_ENGINE_SRC` y `S9K_OLLAMA_URL` del
  entorno heredado y no se pueden importar `stanza` ni `s9k_engine`, salvo en las pruebas cuyo nombre empieza por
  `test_motor_real_`: el código del motor de A con analizador y proveedores simulados (ni modelos ni descargas), que se omiten
  donde el motor no está instalado y se ejecutan en el trabajo «conjunta».
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

VARIABLE_OCR_REAL = "S9K_PRUEBAS_OCR_REAL"
VARIABLE_MODELOS_REALES = "S9K_PRUEBAS_MODELOS_REALES"
_HERRAMIENTAS_OCR = ("tesseract", "pdftoppm")


def pytest_configure(config):
    config.addinivalue_line("markers", f"ocr_real: usa Tesseract y pdftoppm reales (solo con {VARIABLE_OCR_REAL}=1)")
    config.addinivalue_line("markers", "modelos_reales: carga Stanza, E5, el motor de A o un modelo "
                                       f"(solo con {VARIABLE_MODELOS_REALES}=1)")


def pytest_collection_modifyitems(config, items):
    for item in items:
        for marca, variable in (("ocr_real", VARIABLE_OCR_REAL), ("modelos_reales", VARIABLE_MODELOS_REALES)):
            if item.get_closest_marker(marca) and os.environ.get(variable) != "1":
                item.add_marker(pytest.mark.skip(reason=f"{marca} desactivado por defecto: define {variable}=1"))


@pytest.fixture(scope="session")
def _sustitutos_ocr(tmp_path_factory):
    d = tmp_path_factory.mktemp("sin-ocr-real")
    for nombre in _HERRAMIENTAS_OCR:
        f = d / nombre
        f.write_text(f"#!/bin/sh\necho 'OCR real desactivado en las pruebas: marca ocr_real y {VARIABLE_OCR_REAL}=1' >&2\n"
                     "exit 97\n")
        f.chmod(0o755)
    return d


@pytest.fixture(autouse=True)
def _sin_ocr_ni_modelos_reales(request, monkeypatch, _sustitutos_ocr):
    if request.node.get_closest_marker("ocr_real"):
        faltan = [h for h in _HERRAMIENTAS_OCR if not shutil.which(h)]
        if faltan:
            pytest.fail(f"{VARIABLE_OCR_REAL}=1 pero faltan {faltan}: instala tesseract-ocr y poppler-utils")
    else:
        monkeypatch.setenv("PATH", f"{_sustitutos_ocr}{os.pathsep}{os.environ.get('PATH', '')}")
    if not request.node.get_closest_marker("modelos_reales"):
        for v in ("S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_OLLAMA_URL"):
            monkeypatch.delenv(v, raising=False)
        # `motor_real` en el nombre: el código del motor de A con analizador y proveedores simulados (sin modelos de
        # Stanza ni descargas). Solo se ejecutan donde el motor está instalado (trabajo «conjunta»).
        # Por prefijo, no por contener la palabra: `test_sin_marca_no_hay_…_motor_real` debe seguir sin poder importarlo.
        if not request.node.name.startswith("test_motor_real_"):
            for m in ("stanza", "s9k_engine"):
                monkeypatch.setitem(sys.modules, m, None)


@pytest.fixture(scope="session")
def _reserva_de_pruebas(tmp_path_factory):
    """Reserva `evaluacion` REAL en un coordinador temporal, sostenida por el proceso de pytest: la reserva
    heredada por entorno se comprueba contra el coordinador (un ticket inventado ya no vale)."""
    from s9k_integracion.recursos import Coordinador
    d = tmp_path_factory.mktemp("recursos")
    c = Coordinador(d, capacidad_mib=10**6, memoria=lambda: 10**6, rss=lambda pids: 0)
    t = c.solicitar("evaluacion", etiqueta="pytest")
    c.esperar(t, 5)
    return d, t


@pytest.fixture(autouse=True)
def _proceso_con_reserva_de_pruebas(monkeypatch, _reserva_de_pruebas):
    """La suite corre como un proceso con la reserva `evaluacion` (cubre todas las familias de carga pesada, sin
    pesos reales). Las pruebas de `carga_pesada` la quitan para ejercitar el coordinador. Cada prueba empieza sin
    parada ni pausas acumuladas."""
    from s9k_integracion import recursos
    d, t = _reserva_de_pruebas
    monkeypatch.setenv("S9K_RESERVA_TIPO", "evaluacion")
    monkeypatch.setenv("S9K_RESERVA_TICKET", str(t))
    monkeypatch.setenv("S9K_RECURSOS_DIR", str(d))
    recursos.reiniciar_proceso()
    recursos.usar_coordinador(None)
    yield
    recursos.reiniciar_proceso()
    recursos.usar_coordinador(None)


class ServidorOllamaSimulado:
    """Servidor HTTP local que responde lo que la prueba le programa."""

    def __init__(self) -> None:
        self.respuestas: list[tuple[int, dict | bytes, float, dict]] = []
        self.peticiones: list[dict] = []
        #: Respuesta de `GET /api/ps` (modelos residentes) y número de consultas recibidas.
        self.ps: dict = {"models": []}
        self.consultas_ps = 0
        #: Respuesta de `GET /api/tags` (modelos que tiene el servidor); no cuenta como consulta de residencia.
        self.tags: dict = {"models": [{"name": n} for n in ("qwen2.5:7b", "m:latest")]}
        #: Estados HTTP (o None = corte) de las próximas consultas a `/api/tags`, antes de responder bien.
        self.fallos_tags: list[int | None] = []
        self.consultas_tags = 0
        #: Estados HTTP de las próximas consultas GET a otras rutas (p. ej. `/v1/models`) y sus cabeceras.
        self.fallos_get: list[int] = []
        self.cabeceras_get: list[dict] = []
        self.cabeceras: list[dict] = []
        padre = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silencio
                pass

            def do_GET(self):
                if self.path == "/api/tags":
                    padre.consultas_tags += 1
                    fallo = padre.fallos_tags.pop(0) if padre.fallos_tags else 200
                    if fallo is None:
                        self.close_connection = True
                        return
                    if fallo != 200:
                        self.send_error(fallo)
                        return
                    datos = json.dumps(padre.tags).encode()
                else:
                    padre.cabeceras_get.append(dict(self.headers))
                    if self.path != "/api/ps" and padre.fallos_get:
                        self.send_error(padre.fallos_get.pop(0))
                        return
                    padre.consultas_ps += 1
                    datos = json.dumps(padre.ps).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(datos)))
                self.end_headers()
                self.wfile.write(datos)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                padre.peticiones.append({"ruta": self.path, "cuerpo": json.loads(self.rfile.read(n))})
                padre.cabeceras.append(dict(self.headers))
                estado, cuerpo, espera, cabeceras = (padre.respuestas.pop(0) if padre.respuestas
                                                     else (500, {"error": "sin respuesta programada"}, 0.0, {}))
                time.sleep(espera)
                if cuerpo is None:          # corte: Ollama parado a mitad de la petición, sin respuesta
                    self.close_connection = True
                    return
                datos = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()
                try:
                    self.send_response(estado)
                    for k, v in cabeceras.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(datos)))
                    self.end_headers()
                    self.wfile.write(datos)
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(("localhost", 0), H)
        self.url = f"http://localhost:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def programar(self, cuerpo, estado=200, espera=0.0, cabeceras=None):
        self.respuestas.append((estado, cuerpo, espera, cabeceras or {}))

    def cerrar(self):
        self.srv.shutdown()


@pytest.fixture
def ollama():
    s = ServidorOllamaSimulado()
    yield s
    s.cerrar()


class TokenizadorSimulado:
    def __call__(self, texto, add_special_tokens=True, truncation=False):
        ids = list(range(len(texto.split()) + (2 if add_special_tokens else 0)))
        return {"input_ids": ids}


class SentenceTransformerSimulado:
    """Vectores deterministas: bolsa de palabras con hash, normalizada. Registra lo codificado."""

    def __init__(self, dim: int = 64, max_seq_length: int = 128) -> None:
        self.dim = dim
        self.max_seq_length = max_seq_length
        self.tokenizer = TokenizadorSimulado()
        self.codificados: list[list[str]] = []

    def get_sentence_embedding_dimension(self):
        return self.dim

    def encode(self, textos, batch_size=16, normalize_embeddings=True, convert_to_tensor=True, show_progress_bar=False):
        import torch

        self.codificados.append(list(textos))
        filas = []
        for t in textos:
            v = torch.zeros(self.dim)
            for palabra in t.lower().replace(";", " ").replace(":", " ").replace(",", " ").split():
                v[int(hashlib.sha256(palabra.encode()).hexdigest(), 16) % self.dim] += 1.0
            filas.append(v / (v.norm() or 1.0))
        return torch.stack(filas)


@pytest.fixture(autouse=True)
def _sin_guarda_heredada(monkeypatch):
    """La guarda externa de IA de la máquina no se hereda en las pruebas: cada prueba la fija si la necesita."""
    monkeypatch.delenv("S9K_IA_GUARDA_CMD", raising=False)
    for v in ("_S9K_DOBLE_GRUPOS", "_S9K_DOBLE_ANALIZADOS"):    # contadores de los dobles que corren en proceso
        monkeypatch.delenv(v, raising=False)


@pytest.fixture(autouse=True)
def _externo_simulado(request, monkeypatch):
    """El servidor falso de `localhost` hace también de servicio externo: solo en las pruebas y solo él.
    Las que comprueban la red de verdad piden `red_estricta`."""
    if "red_estricta" in request.fixturenames:
        return
    from s9k_integracion import http_seguro

    comprobar, admitida = http_seguro.comprobar_destino, http_seguro.direccion_admitida
    monkeypatch.setattr(http_seguro, "comprobar_destino", lambda url, *, local: (
        None if url.startswith("http://localhost:") else comprobar(url, local=local)))
    monkeypatch.setattr(http_seguro, "direccion_admitida", lambda ip, *, local: (
        ip in ("127.0.0.1", "::1") or admitida(ip, local=local)))


@pytest.fixture
def red_estricta():
    """Las reglas de red del producto, sin la excepción de las pruebas."""


# ----------------------------------------------------------------- escritor canónico (B06)
@pytest.fixture(params=["memoria", "neo4j"])
def almacen(request):
    """Los mismos casos contra la planificación pura y contra Neo4j real (si hay servidor de pruebas)."""
    if request.param == "memoria":
        from escritor_almacen_memoria import AlmacenMemoria

        yield AlmacenMemoria()
        return
    from escritor_almacen_neo4j import almacen_neo4j

    yield from almacen_neo4j()
