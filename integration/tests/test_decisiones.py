"""Decisiones humanas (desaparecidos y trabajos detenidos) con un doble del escritor, sobre árboles temporales."""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from s9k_contrato.ejecucion import JobState
from s9k_integracion.cola import Cola
from s9k_integracion.decisiones import Decisiones
from s9k_integracion.errores import ConfiguracionInvalida, RegresoCambiado
from s9k_integracion.lector_bovedas import LectorBovedas

VIEJO = time.time() - 3600
V = "boveda"


class EscritorDoble:
    def __init__(self, falla=False, publicado=None):
        self.retiradas, self.vueltas, self.falla, self.publicado = [], [], falla, publicado

    def hash_publicado(self, vault_id, document_id):
        if self.falla:
            raise ConnectionError("grafo inaccesible")
        return self.publicado

    def retirar_fuente(self, vault_id, document_id, *, autor, motivo, **mas):
        if self.falla:
            raise ConnectionError("grafo inaccesible")
        self.retiradas.append((vault_id, document_id, autor, motivo))
        self.recibido = mas
        return SimpleNamespace(receipt_id="rcp-1", siguen_revelados={"S9KAfirmacion clm-1": ["ent-1"]})

    def reponer_fuente(self, vault_id, document_id, *, autor, motivo):
        if self.falla:
            raise ConnectionError("grafo inaccesible")
        self.vueltas.append(("igual", document_id))

    def admitir_version(self, vault_id, document_id, desde_revision, *, autor, motivo):
        self.vueltas.append((desde_revision, document_id))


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


@pytest.mark.parametrize("lectores, dice", [(None, {}), (("ana",), {"S9KAfirmacion clm-1": ["ent-1"]})])
def test_confirmar_baja_dice_a_quien_se_le_revelo_solo_si_se_sabe_quien_mira(entorno, lectores, dice):
    _, cola, lector, doc, _ = entorno
    esc = EscritorDoble()
    r = Decisiones(lector, cola, esc).confirmar_baja(V, doc, autor="ana", motivo="retirado", lectores=lectores)
    assert r["siguen_revelados"] == dice and esc.recibido == ({} if lectores is None else {"lectores": lectores})


@pytest.mark.parametrize("mismo", [True, False])
def test_readmitir_o_mantener_la_baja_lo_decide_una_persona(entorno, mismo):
    raiz, cola, lector, doc, guardado = entorno
    esc = EscritorDoble(publicado=lector.documentos(V)["a.md"]["source_hash"])
    d = Decisiones(lector, cola, esc)
    d.confirmar_baja(V, doc, autor="ana", motivo="retirado")
    with pytest.raises(ConfiguracionInvalida, match="ha vuelto"):
        d.readmitir(V, doc, autor="ana", motivo="no está", huella=esc.publicado)
    _escribir(raiz / V / "a.md", guardado.decode() if mismo else "Otra cosa.")
    trabajos = len(cola.trabajos())
    lector.pasada()
    (s,) = lector.pasada()
    assert (s.tipo, s.document_id, s.motivo) == ("regreso", doc, "mismo_contenido" if mismo else "otro_contenido")
    (r,) = d.pendientes()["regresos"]
    assert (r["document_id"], r["ruta"], r["mismo_contenido"]) == (doc, "a.md", mismo)
    assert lector.documentos(V)["a.md"]["estado"] == "baja" and len(cola.trabajos()) == trabajos and esc.vueltas == []
    for decidir in (d.readmitir, d.mantener_baja):                               # lo que miró ya no es lo que hay
        with pytest.raises(RegresoCambiado) as e:
            decidir(V, doc, autor="ana", motivo="x", huella="sha256:" + "0" * 64)
        assert e.value.codigo == "regreso_cambiado"
    huella = r["source_hash"]
    assert d.mantener_baja(V, doc, autor="ana", motivo="sigue sin valer", huella=huella)["estado"] == "baja"
    assert d.pendientes()["regresos"] == [] and lector.pasada() == []            # no se pregunta dos veces
    d.escritor = EscritorDoble(falla=True)
    if mismo:                                                                    # si el escritor falla, nada a medias
        with pytest.raises(ConnectionError):
            d.readmitir(V, doc, autor="ana", motivo="sí vale", huella=huella)
        assert lector.documentos(V)["a.md"]["estado"] == "baja" and len(cola.trabajos()) == trabajos
    d.escritor = esc
    leido = (raiz / V / "a.md").read_bytes()
    (raiz / V / "a.md").write_text("Cambiado otra vez.", encoding="utf-8")
    with pytest.raises(ConfiguracionInvalida, match="ha cambiado"):              # no es lo que se decidió
        d.readmitir(V, doc, autor="ana", motivo="sí vale", huella=huella)
    (raiz / V / "a.md").write_bytes(leido)
    hecho = d.readmitir(V, doc, autor="ana", motivo="sí vale", huella=huella)
    f, t = lector.documentos(V)["a.md"], cola.trabajo(hecho["job_id"])
    assert (f["estado"], f["revision"], f["source_hash"]) == ("vigente", 2, r["source_hash"])
    assert (t["document_id"], t["revision"], t["source_hash"], t["estado"]) == (doc, 2, r["source_hash"], "pendiente")
    assert esc.vueltas == [("igual" if mismo else 2, doc)]                       # con otro contenido, lo viejo no se repone
    assert [x["accion"] for x in d.registro() if x["resultado"] == "hecho"] == ["confirmar_baja", "mantener_baja", "readmitir"]


def test_el_mismo_contenido_es_el_publicado_no_el_ultimo_que_vio_el_inventario(entorno):
    """El inventario llegó a ver «Ana vive en Roma.», pero lo publicado era de una versión anterior: reponerlo la enseñaría."""
    raiz, cola, lector, doc, guardado = entorno
    esc = EscritorDoble(publicado="sha256:" + "1" * 64)
    d = Decisiones(lector, cola, esc)
    d.confirmar_baja(V, doc, autor="ana", motivo="retirado")
    _escribir(raiz / V / "a.md", guardado.decode())
    lector.pasada(), lector.pasada()
    (r,) = d.pendientes()["regresos"]
    assert not r["mismo_contenido"]
    assert not d.readmitir(V, doc, autor="ana", motivo="sí vale", huella=r["source_hash"])["mismo_contenido"]
    assert esc.vueltas == [(2, doc)]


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
    monkeypatch.undo()                                  # y sin fallo, decisión y registro van juntos y se aplican
    d.conservar(V, doc, autor="ana", motivo="se queda")
    assert lector.documentos(V)["a.md"]["estado"] == "conservado"
    assert [(x["autor"], x["accion"]) for x in d.registro()] == [("ana", "conservar")]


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
    bloqueado; si el documento vuelve justo entonces, el lector lo ve después como regreso de una baja, que alguien
    decide, nunca como un «reaparecido» retirado y sin procesar."""
    import threading
    raiz, cola, lector, doc, guardado = entorno
    hilos = []

    class Escritor(EscritorDoble):
        def retirar_fuente(self, vault_id, document_id, *, autor, motivo):
            (raiz / V / "a.md").write_bytes(guardado)
            os.utime(raiz / V / "a.md", (VIEJO, VIEJO))
            h = threading.Thread(target=lambda: (lector.pasada(), lector.pasada()))
            h.start()
            hilos.append(h)
            h.join(0.5)                  # sin bloqueo, el lector haría aquí sus dos pasadas
            return super().retirar_fuente(vault_id, document_id, autor=autor, motivo=motivo)
    esc = lector.escritor = Escritor(publicado=lector.documentos(V)["a.md"]["source_hash"])
    d = Decisiones(lector, cola, esc)
    assert d.confirmar_baja(V, doc, autor="ana", motivo="retirado")["estado"] == "baja"
    hilos[0].join(60)
    lector.pasada(), lector.pasada()
    assert lector.documentos(V)["a.md"]["estado"] == "baja"
    assert [(x["document_id"], x["mismo_contenido"]) for x in d.pendientes()["regresos"]] == [(doc, True)]
