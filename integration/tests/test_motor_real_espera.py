"""M1 con el MOTOR REAL de A (código de `engine/`, analizador y proveedores simulados de sus propias fábricas; ni
modelos de Stanza ni descargas): el local cae a mitad del documento, el motor deja salir la excepción pasajera sin
envolver, el worker aplaza el trabajo y, al reiniciarse (otro proceso: la caché del motor se ha perdido), sigue sin
repetir lo confirmado. Se omite donde el motor no está instalado; en el trabajo «conjunta» no puede omitirse."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from s9k_integracion.generacion import ServidorLocalCaido

from test_cola_worker import EscritorDoble, _worker, entorno  # noqa: F401

FABRICAS = Path(__file__).resolve().parents[2] / "engine" / "tests" / "fabricas.py"


def _fabricas():
    pytest.importorskip("s9k_engine")
    sys.path.insert(0, str(FABRICAS.parent))       # sus propias importaciones (p. ej. `fabricas` de sí misma)
    try:
        espec = importlib.util.spec_from_file_location("fabricas_motor_a", FABRICAS)
        modulo = importlib.util.module_from_spec(espec)
        sys.modules[espec.name] = modulo           # antes de ejecutarlo: `dataclasses` busca su módulo ahí
        espec.loader.exec_module(modulo)
    finally:
        sys.path.remove(str(FABRICAS.parent))
    return modulo


def test_motor_real_local_caido_el_trabajo_espera_y_al_reiniciar_no_repite_lo_confirmado(entorno):  # noqa: F811
    fab = _fabricas()
    from s9k_engine import MotorIntegrado

    raiz, cola, job, reloj, _ = entorno

    class CaeTrasPublicar(fab.GeneradorFalso):
        """Responde (sin extracciones) hasta que se ha publicado el primer lote; entonces el servidor cae."""

        def __init__(self, escritor):
            super().__init__([], [])
            self.escritor, self.caidas = escritor, 0

        def generate(self, req):
            if self.escritor is not None and self.escritor.llamadas >= 1:
                self.caidas += 1
                raise ServidorLocalCaido("proveedor_no_disponible: tras 3 intento(s)")
            return super().generate(req)

    def worker(escritor, generador):
        return _worker(raiz, cola, MotorIntegrado(analizador=fab.AnalizadorFalso({})), escritor,
                       proveedores=fab.Proveedores(generador, fab.VerificadorFalso()), lookup=fab.BusquedaFalsa())

    esc1 = EscritorDoble()
    gen1 = CaeTrasPublicar(esc1)
    assert worker(esc1, gen1).una_vuelta() == "pendiente"
    t = cola.trabajo(job)
    assert gen1.caidas == 1 and (t["estado"], t["reintentos"], t["requiere_decision"]) == ("pendiente", 1, 0)
    assert json.loads(t["incidencias_json"])[-1]["code"] == "proveedor_no_disponible"
    p = cola.progreso(job)
    assert p.chunks_processed == len(esc1.publicados) == 1 and p.chunks_total >= 3

    reloj[0] += 3600                                   # pasada la espera; otro worker, otro motor (caché vacía)
    esc2, gen2 = EscritorDoble(), CaeTrasPublicar(None)
    worker(esc2, gen2).ejecutar(espera_s=0)
    p = cola.progreso(job)
    assert p.state.value == "completo_sin_hechos" and p.chunks_processed == p.chunks_total
    assert set(esc1.publicados).isdisjoint(esc2.publicados)                     # lo confirmado no se repite
    assert len(esc1.publicados) + len(esc2.publicados) == p.chunks_total
