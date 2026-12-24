"""Incidencias y métricas agregadas para la web: estados, errores por código, duraciones, tokens y coste."""
from __future__ import annotations

import pytest

from s9k_contrato.ejecucion import JobState

from s9k_integracion.cola import Cola
from s9k_integracion.control_worker import ControlWorker
from s9k_integracion.uso import HistorialUso


def _uso(historial, vault, proveedor, local, tin, tout, coste, estado="enviada"):
    historial.anotar(momento="2026-12-24T10:00:00+00:00", quien="w1", vault_id=vault, job_id=None, funcion="entidades",
                     tarea="pasada_e", proveedor_id=proveedor, local=local, modelo="modelo-x", privacidad="publico",
                     estado=estado, codigo=None, tokens_entrada=tin, tokens_salida=tout, coste_eur=coste, pared_s=1.0)


def test_metricas_por_boveda_separan_errores_de_avisos_y_suman_el_uso(tmp_path):
    reloj = [990.0]
    cola = Cola(tmp_path / "cola.db", reloj=lambda: reloj[0])

    def encolar(*a, **kw):                                              # uno por segundo: el orden de la cola es el de alta
        reloj[0] += 1
        return cola.encolar(*a, **kw)
    j1 = encolar("boveda-a", "A", "uno.md", "sha256:" + "1" * 64, document_id="doc_1")
    j2 = encolar("boveda-a", "A", "dos.md", "sha256:" + "2" * 64, document_id="doc_2")
    encolar("boveda-a", "A", "tres.md", "sha256:" + "3" * 64, document_id="doc_3")
    jb = encolar("boveda-b", "B", "otro.md", "sha256:" + "4" * 64, document_id="doc_4")
    reloj[0] = 1000.0
    t = cola.reclamar("w1")                                             # j1, a las 1000
    assert t["job_id"] == j1
    cola.confirmar_fragmentos(j1, "boveda-a", "doc_1", t["source_hash"], "v", ["c1", "c2"])
    reloj[0] = 1010.0
    cola.terminar(j1, t["bloqueado_por"], JobState.completo,
                  incidencias=[{"code": "regiones_sin_leer", "severidad": "aviso", "message_es": "página 1: imagen"}])
    reloj[0] = 1020.0
    t = cola.reclamar("w1")                                             # j2, a las 1020
    reloj[0] = 1050.0
    cola.terminar(j2, t["bloqueado_por"], JobState.fallido, requiere_decision=True,
                  incidencias=[{"code": "documento_ilegible", "message_es": "documento ilegible (FuenteIlegible)"}])
    t = cola.reclamar("w1")                                             # tres (queda en marcha) y el de la otra bóveda
    t = cola.reclamar("w1")
    assert t["job_id"] == jb
    reloj[0] = 1060.0
    cola.terminar(jb, t["bloqueado_por"], JobState.fallido,
                  incidencias=[{"code": "documento_ilegible", "message_es": "documento ilegible (FuenteIlegible)"}])

    h = HistorialUso(tmp_path / "uso.db")
    _uso(h, "boveda-a", "ext", False, 100, 20, 0.001)
    _uso(h, "boveda-a", "loc", True, 50, 10, 0.0)
    _uso(h, "boveda-a", "ext", False, 0, 0, 0.0, estado="rechazada_por_politica")
    _uso(h, "boveda-b", "ext", False, 900, 90, 0.5)

    m = ControlWorker(None, cola, historial=h).metricas("boveda-a")
    assert m["por_estado"] == {"completo": 1, "fallido": 1, "ejecutando": 1} and m["requieren_decision"] == 1
    assert m["errores_por_codigo"] == {"documento_ilegible": 1} and m["avisos_por_codigo"] == {"regiones_sin_leer": 1}
    assert (m["duracion_s"]["terminados"], m["duracion_s"]["media"], m["duracion_s"]["max"]) == (2, 20.0, 30.0)
    assert m["fragmentos_confirmados"] == 2
    tot = m["uso"]["totales"]
    assert (tot["enviadas"], tot["no_enviadas"], tot["tokens_entrada"], tot["tokens_salida"]) == (2, 1, 150, 30)
    assert tot["coste_eur"] == pytest.approx(0.001) and set(m["uso"]["por_proveedor"]) == {"ext", "loc"}

    assert ControlWorker(None, cola).metricas()["errores_por_codigo"] == {"documento_ilegible": 2}
    inc = cola.incidencias(codigo="documento_ilegible")
    assert [(i["job_id"], i["requiere_decision"]) for i in inc] == [(jb, False), (j2, True)]   # la más reciente primero
    assert [i["code"] for i in cola.incidencias(vault_id="boveda-a")] == ["documento_ilegible", "regiones_sin_leer"]


def test_el_historial_de_uso_toma_los_valores_por_defecto_de_lo_que_no_llega(tmp_path):
    """Una fila sin tokens, coste ni duración (p. ej. una rechazada antes de enviar) vale 0 en esos campos."""
    h = HistorialUso(tmp_path / "uso.db")
    h.anotar(momento="2026-12-24T00:00:00+00:00", vault_id="boveda-a", funcion="entidades", tarea="entidades",
             proveedor_id="ext", local=False, modelo="m", privacidad="publico", estado="rechazada_por_politica",
             codigo="externos_no_habilitados_en_el_despliegue: sin habilitar")
    (f,) = h.consultar(vault_id="boveda-a")
    assert (f["tokens_entrada"], f["tokens_salida"], f["coste_eur"], f["pared_s"]) == (0, 0, 0, 0)
    assert f["codigo"] == "externos_no_habilitados_en_el_despliegue" and f["local"] is False
