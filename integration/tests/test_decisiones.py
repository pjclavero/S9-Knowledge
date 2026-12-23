"""Decisiones humanas (desaparecidos y trabajos detenidos) con un doble del escritor, sobre árboles temporales."""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest

from s9k_contrato.ejecucion import JobState
from s9k_integracion.cola import Cola
from s9k_integracion.decisiones import Decisiones
from s9k_integracion.errores import ConfiguracionInvalida
from s9k_integracion.lector_bovedas import LectorBovedas

VIEJO = time.time() - 3600
V = "boveda"


class EscritorDoble:
    def __init__(self, falla=False):
        self.retiradas, self.falla = [], falla

    def retirar_fuente(self, vault_id, document_id, *, autor, motivo):
        if self.falla:
            raise ConnectionError("grafo inaccesible")
        self.retiradas.append((vault_id, document_id, autor, motivo))
        return "rcp-1"


def _escribir(p: Path, texto: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(texto, encoding="utf-8")
    os.utime(p, (VIEJO, VIEJO))


def _foto(raiz: Path) -> dict:
    return {str(p.relative_to(raiz)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in sorted(raiz.rglob("*"))}


@pytest.fixture
def entorno(tmp_path):
    raiz = tmp_path / "montaje"
    _escribir(raiz / "Boveda" / "a.md", "Ana vive en Roma.")
    _escribir(raiz / "Boveda" / "b.md", "El puerto abre al alba.")
    cola = Cola(tmp_path / "estado" / "cola.db")
    lector = LectorBovedas(raiz, tmp_path / "estado" / "inventario.db", cola, estable_s=60)
    lector.pasada(), lector.pasada()
    guardado = (raiz / "Boveda" / "a.md").read_bytes()
    (raiz / "Boveda" / "a.md").unlink()
    (s,) = lector.pasada()
    assert s.tipo == "desaparecido"
    return raiz, cola, lector, s.document_id, guardado


def test_confirmar_baja_retira_por_el_escritor_y_nunca_toca_el_origen(entorno):
    raiz, cola, lector, doc, guardado = entorno
    esc = EscritorDoble()
    d = Decisiones(lector, cola, esc)
    assert [x["document_id"] for x in d.pendientes()["desaparecidos"]] == [doc]
    with pytest.raises(ConfiguracionInvalida):
        d.confirmar_baja(V, doc, autor=" ", motivo="ya no vale")
    antes = _foto(raiz)
    assert d.confirmar_baja(V, doc, autor="ana", motivo="documento retirado por la editorial")["estado"] == "baja"
    assert _foto(raiz) == antes and esc.retiradas == [(V, doc, "ana", "documento retirado por la editorial")]
    assert d.pendientes()["desaparecidos"] == [] and lector.documentos(V)["a.md"]["estado"] == "baja"
    with pytest.raises(ConfiguracionInvalida):
        d.confirmar_baja(V, doc, autor="ana", motivo="otra vez")                # ya no está pendiente
    (r,) = d.registro()
    assert (r["autor"], r["accion"], r["objeto"], r["resultado"]) == ("ana", "confirmar_baja", doc, "hecho")
    with sqlite3.connect(lector.inventario) as c, pytest.raises(sqlite3.DatabaseError):
        c.execute("UPDATE decisiones SET autor='otro'")                        # registro de solo inserción
    # Si vuelve, su conocimiento se retiró: es un alta que se procesa otra vez, con el mismo id.
    _escribir(raiz / "Boveda" / "a.md", guardado.decode())
    lector.pasada()
    (s,) = lector.pasada()
    assert (s.tipo, s.document_id) == ("alta", doc) and cola.trabajo(s.job_id)["document_id"] == doc


def test_un_fallo_del_escritor_no_marca_la_baja(entorno):
    _, cola, lector, doc, _ = entorno
    d = Decisiones(lector, cola, EscritorDoble(falla=True))
    with pytest.raises(ConnectionError):
        d.confirmar_baja(V, doc, autor="ana", motivo="retirado")
    assert lector.documentos(V)["a.md"]["estado"] == "desaparecido"
    assert [x["resultado"] for x in d.registro()] == ["error"]


def test_conservar_deja_el_conocimiento_y_no_vuelve_a_señalarse(entorno):
    _, cola, lector, doc, _ = entorno
    esc = EscritorDoble()
    d = Decisiones(lector, cola, esc)
    d.conservar(V, doc, autor="ana", motivo="se movió a un archivo externo")
    assert esc.retiradas == [] and d.pendientes()["desaparecidos"] == []
    assert lector.pasada() == [] and lector.documentos(V)["a.md"]["estado"] == "conservado"


def test_reanudar_un_trabajo_detenido_solo_por_decision(entorno):
    _, cola, lector, _, _ = entorno
    d = Decisiones(lector, cola)
    t = cola.reclamar("w")
    cola.anotar(t["job_id"], "w", document_id=t["document_id"])
    cola.terminar(t["job_id"], "w", JobState.parcial, requiere_decision=True,
                  incidencias=[{"code": "parada_emergencia", "message_es": "guarda"}])
    (p,) = d.pendientes()["trabajos"]
    assert (p["job_id"], p["motivo"]) == (t["job_id"], "parada_emergencia")
    with pytest.raises(ConfiguracionInvalida):
        d.reanudar(t["job_id"], autor="ana", motivo="")
    r = d.reanudar(t["job_id"], autor="ana", motivo="memoria recuperada")
    assert cola.trabajo(r["continuacion"])["continuacion_de"] == t["job_id"]
    assert cola.trabajo(r["continuacion"])["document_id"] == t["document_id"]
    assert d.pendientes()["trabajos"] == []
    with pytest.raises(ConfiguracionInvalida):
        d.reanudar(t["job_id"], autor="ana", motivo="otra vez")
    assert [x["accion"] for x in d.registro()] == ["reanudar"]
