"""Worker en dos fases: el análisis de Stanza va en un proceso hijo (con su reserva) y el proceso del worker, que
hace la fase LLM, no carga Stanza nunca; el análisis guardado se reutiliza al reanudar (corrección del 28-12)."""
from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

import pytest

from s9k_contrato.ejecucion import JobState

from s9k_integracion import recursos
from s9k_integracion.administracion_proveedores import NO_ES_EVALUACION
from s9k_integracion.recursos import Coordinador
from s9k_integracion.worker import Worker

from test_cola_worker import EscritorDoble, MotorDoble, Muerte, entorno  # noqa: F401 - fixture

ESPEC = "test_worker_fases:crear_motor"


def _anotar(clave: str, valor) -> None:
    """Registro entre procesos (`S9K_DOBLE_REGISTRO`): lo que hizo cada motor y en qué proceso."""
    ruta = os.environ.get("S9K_DOBLE_REGISTRO")
    if not ruta:
        return
    p = Path(ruta)
    d = json.loads(p.read_text()) if p.exists() else {}
    d.setdefault(clave, []).append(valor)
    p.write_text(json.dumps(d))


class MotorConFases:
    """Doble con la API de fases de A: con `S9K_STANZA_DIR` construye su «Stanza» (y lo anota con su pid); `process`
    exige el análisis precalculado y no tener Stanza."""
    name, version = "doble-fases-worker", "0"

    def __init__(self, max_caracteres_ventana: int = 1200) -> None:
        self.config = types.SimpleNamespace(max_caracteres_ventana=max_caracteres_ventana, correferencia=True)
        self.analizador = object() if os.environ.get("S9K_STANZA_DIR") else None
        if self.analizador is not None:
            _anotar("pid_con_stanza", os.getpid())

    def analizar(self, chunks):
        assert self.analizador is not None
        _anotar("analizados", len(chunks))
        return {"fragmentos": {c.chunk_id: {} for c in chunks}}

    def process(self, chunks, ctx, analisis_precalculado=None):
        assert self.analizador is None and analisis_precalculado is not None
        assert {c.chunk_id for c in chunks} <= set(analisis_precalculado["fragmentos"])
        _anotar("lotes", [c.chunk_id for c in chunks])
        return MotorDoble().process(chunks, ctx)


def crear_motor(**opciones):
    return MotorConFases(**opciones)


def test_el_worker_no_carga_stanza_y_reanuda_sin_reanalizar(entorno, tmp_path, monkeypatch):
    raiz, cola, job, reloj, _ = entorno
    registro = tmp_path / "registro.json"
    monkeypatch.setenv("S9K_DOBLE_REGISTRO", str(registro))
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))            # para el hijo; el worker la retira al cargar
    # Como en producción: el worker NO va bajo `recursos ejecutar`; toma sus reservas por fase.
    for v in ("S9K_RESERVA_TIPO", "S9K_RESERVA_TICKET"):
        monkeypatch.delenv(v, raising=False)
    coord = Coordinador(tmp_path / "recursos", capacidad_mib=10**6, memoria=lambda: 10**6, rss=lambda pids: 0)
    monkeypatch.setenv("S9K_RECURSOS_DIR", str(coord.directorio))
    recursos.usar_coordinador(coord)
    pruebas = Path(__file__).parent
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(pruebas), str(pruebas.parent),
                                                      os.environ.get("PYTHONPATH", "")]))

    def worker(escritor, wid):
        return Worker(cola=cola, raiz=raiz, escritor=escritor, crear_lookup=escritor.crear_lookup, latido_s=3600,
                      max_caracteres=60, lote_fragmentos=10, evaluacion=NO_ES_EVALUACION, motor_spec=ESPEC, worker_id=wid,
                      coordinador=coord, dir_reanudacion=tmp_path / "estado" / "reanudacion", python=sys.executable)

    escritor = EscritorDoble(morir=(1, "antes"))
    with pytest.raises(Muerte):                                    # muere tras el análisis, al publicar
        worker(escritor, "w1").una_vuelta()
    reg = json.loads(registro.read_text())
    assert reg["pid_con_stanza"] and os.getpid() not in reg["pid_con_stanza"]     # Stanza solo en el hijo
    assert os.environ["S9K_STANZA_DIR"] == str(tmp_path)
    n_analizados = sum(reg["analizados"])
    assert n_analizados >= 3 and len(reg["lotes"]) == 1            # lotes de ventanas completas, no uno por fragmento

    reloj[0] += 10_000                                             # huérfano: otro worker lo retoma
    escritor.morir = None
    assert worker(escritor, "w2").ejecutar(espera_s=0) == 0
    reg = json.loads(registro.read_text())
    assert len(reg["pid_con_stanza"]) == 1 and sum(reg["analizados"]) == n_analizados   # no se reanaliza
    assert cola.progreso(job).state == JobState.completo_sin_hechos
    assert sorted(reg["lotes"][-1]) == sorted(escritor.publicados)  # todo el documento, publicado y confirmado
