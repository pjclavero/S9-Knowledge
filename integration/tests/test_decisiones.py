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
    _escribir(raiz / V / "a.md", "Ana vive en Roma.")
    _escribir(raiz / V / "b.md", "El puerto abre al alba.")
    cola = Cola(tmp_path / "estado" / "cola.db")
    lector = LectorBovedas(raiz, tmp_path / "estado" / "inventario.db", cola, estable_s=60)
    lector.pasada(), lector.pasada()
    guardado = (raiz / V / "a.md").read_bytes()
    (raiz / V / "a.md").unlink()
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
    _escribir(raiz / V / "a.md", guardado.decode())
    lector.pasada()
    (s,) = lector.pasada()
    assert (s.tipo, s.document_id) == ("alta", doc) and cola.trabajo(s.job_id)["document_id"] == doc
    assert s.revision == 2 and cola.trabajo(s.job_id)["revision"] == 2        # la baja invalida lo hecho antes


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
    cola.anotar(t["job_id"], t["bloqueado_por"], document_id=t["document_id"])
    cola.terminar(t["job_id"], t["bloqueado_por"], JobState.parcial, requiere_decision=True,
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



# ------------------------------------------------------------------ revisión de ad2066d9 (tanda 2)
def test_no_se_confirma_una_baja_con_el_documento_en_disco_o_el_montaje_caido(entorno):
    """(16) Antes de retirar nada se mira el disco."""
    raiz, cola, lector, doc, guardado = entorno
    esc = EscritorDoble()
    d = Decisiones(lector, cola, esc)
    (raiz / V / "a.md").write_bytes(guardado)                        # ha vuelto (aún no visto por el lector)
    with pytest.raises(ConfiguracionInvalida, match="sigue en su ruta"):
        d.confirmar_baja(V, doc, autor="ana", motivo="retirado")
    (raiz / V / "a.md").unlink()
    (raiz / V / "b.md").rename(raiz / "b.md")                        # bóveda vacía: ¿montaje caído?
    with pytest.raises(ConfiguracionInvalida, match="no está disponible"):
        d.confirmar_baja(V, doc, autor="ana", motivo="retirado")
    assert esc.retiradas == [] and lector.documentos(V)["a.md"]["estado"] == "desaparecido"


def test_decision_y_registro_son_atomicos(entorno, monkeypatch):
    """(20) Si el registro falla, la decisión no queda aplicada."""
    _, cola, lector, doc, _ = entorno
    d = Decisiones(lector, cola)
    real = d._anotar

    def falla(*a, c=None, **k):
        real(*a, c=c, **k)
        raise sqlite3.OperationalError("disco lleno")
    monkeypatch.setattr(d, "_anotar", falla)
    with pytest.raises(sqlite3.OperationalError):
        d.conservar(V, doc, autor="ana", motivo="se queda")
    assert lector.documentos(V)["a.md"]["estado"] == "desaparecido" and d.registro() == []


def test_reanudar_admite_fallidos_y_parciales_y_exige_autor_en_la_cola(entorno):
    """(5, 20) Un fallido sin `requiere_decision` también se reanuda; la cola exige autor y motivo."""
    _, cola, lector, _, _ = entorno
    d = Decisiones(lector, cola)
    t = cola.reclamar("w")
    cola.terminar(t["job_id"], t["bloqueado_por"], JobState.fallido,
                  incidencias=[{"code": "reintentos_agotados", "message_es": "escritor caído"}])
    with pytest.raises(ValueError, match="autor y motivo"):
        cola.reanudar(t["job_id"], autor="", motivo="x")
    assert all(x["continuacion_de"] != t["job_id"] for x in cola.trabajos())      # nada a medias
    r = d.reanudar(t["job_id"], autor="ana", motivo="escritor de vuelta")
    assert cola.trabajo(r["continuacion"])["estado"] == "pendiente"
    (x,) = cola.registro_decisiones()
    assert (x["autor"], x["accion"], x["objeto"]) == ("ana", "reanudar", t["job_id"])
    with pytest.raises(ValueError, match="autor y motivo"):
        cola.resolver_decision(t["job_id"], autor="ana", motivo=" ")


def test_la_baja_cancela_los_trabajos_del_documento_y_espera_al_que_esta_en_marcha(entorno):
    """Ningún trabajo publica el documento después de retirarlo. Con uno en marcha, la baja no toca NADA (ni lo
    pendiente: si el documento volviera igual, se quedaría sin procesar); sin ninguno en marcha, la retirada y la
    cancelación de lo pendiente van juntas, con la cola bloqueada."""
    _, cola, lector, doc, _ = entorno
    esc = EscritorDoble()
    d = Decisiones(lector, cola, esc)
    (job,) = [t["job_id"] for t in cola.trabajos() if t["document_id"] == doc]
    pendiente = cola.encolar(V, V, "a.md", "sha256:" + "3" * 64, document_id=doc, revision=7)
    t = cola.reclamar("w")
    assert t["job_id"] == job
    with pytest.raises(ConfiguracionInvalida, match="en marcha"):
        d.confirmar_baja(V, doc, autor="ana", motivo="retirado")
    assert esc.retiradas == [] and not cola.cancelacion_pedida(job)
    assert cola.trabajo(pendiente)["estado"] == "pendiente"
    cola.terminar(job, t["bloqueado_por"], JobState.cancelado)
    assert d.confirmar_baja(V, doc, autor="ana", motivo="retirado")["estado"] == "baja"
    assert esc.retiradas and cola.trabajo(pendiente)["estado"] == "cancelado"
    assert cola.progreso(pendiente).issues[-1].code == "cancelado_por_baja"


def test_un_documento_que_vuelve_durante_la_baja_se_trata_como_regreso(entorno):
    """El hueco entre la retirada y la marca de baja está cerrado: mientras se retira, el inventario está
    bloqueado; si el documento vuelve justo entonces, el lector lo ve después como regreso de una baja
    (`reponer_fuente`, revisión nueva y trabajo nuevo), nunca como un «reaparecido» retirado y sin procesar."""
    import threading
    raiz, cola, lector, doc, guardado = entorno
    hilos = []

    class Escritor(EscritorDoble):
        repuestas = []

        def retirar_fuente(self, vault_id, document_id, *, autor, motivo):
            (raiz / V / "a.md").write_bytes(guardado)
            os.utime(raiz / V / "a.md", (VIEJO, VIEJO))
            h = threading.Thread(target=lambda: (lector.pasada(), lector.pasada()))
            h.start()
            hilos.append(h)
            h.join(0.5)                  # sin bloqueo, el lector haría aquí sus dos pasadas
            return super().retirar_fuente(vault_id, document_id, autor=autor, motivo=motivo)

        def reponer_fuente(self, vault_id, document_id, *, autor, motivo):
            self.repuestas.append(document_id)
    esc = lector.escritor = Escritor()
    assert Decisiones(lector, cola, esc).confirmar_baja(V, doc, autor="ana", motivo="retirado")["estado"] == "baja"
    hilos[0].join(60)
    lector.pasada(), lector.pasada()
    f = lector.documentos(V)["a.md"]
    assert (f["estado"], f["revision"], Escritor.repuestas) == ("vigente", 2, [doc])
    assert any(t["document_id"] == doc and t["revision"] == 2 and t["estado"] == "pendiente" for t in cola.trabajos())
