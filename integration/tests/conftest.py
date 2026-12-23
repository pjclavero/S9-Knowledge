"""Dobles de prueba compartidos: sin red externa ni pesos de modelos."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.fixture(autouse=True)
def _proceso_con_reserva_de_pruebas(monkeypatch):
    """La suite corre como un proceso con la reserva `evaluacion` (cubre todas las familias de carga pesada, sin
    pesos reales). Las pruebas de `carga_pesada` la quitan para ejercitar el coordinador. Cada prueba empieza sin
    parada ni pausas acumuladas."""
    from s9k_integracion import recursos
    monkeypatch.setenv("S9K_RESERVA_TIPO", "evaluacion")
    monkeypatch.setenv("S9K_RESERVA_TICKET", "0")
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
        self.cabeceras: list[dict] = []
        padre = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silencio
                pass

            def do_GET(self):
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
