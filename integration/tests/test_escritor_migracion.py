"""Migración de claves: 1:1, separación y unión, sin ampliar nada, repetible y contra lo simulado."""
from __future__ import annotations

import json

import pytest

from s9k_contrato.publicacion import Destinatario

from escritor_fabrica import P1, V, Lote, elemento, revelacion
from s9k_integracion.escritor import migrar_claves as orden
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.estado import Borrador
from s9k_integracion.escritor.lectura import ver_afirmacion
from test_escritor import base_partida, corregir, esc, jugador, leer, nodo, nodos, publicar, ve  # noqa: F401


def envejecer(esc, cambios):  # noqa: F811
    """Deja el grafo como lo habría dejado una fórmula de clave anterior."""
    def trabajo(tx):
        b = Borrador(tx)
        for etiqueta, ident, props in cambios:
            b.cambiar(etiqueta, ident, **props)
        tx.ejecutar(b.plan())
    esc.almacen.en_transaccion(V, trabajo)


def migrar(esc):  # noqa: F811
    antes = esc.almacen.volcado(V)
    s = esc.migrar_claves(V, "", "")
    assert s.simulada and esc.almacen.volcado(V) == antes            # por defecto, solo simula
    r = esc.migrar_claves(V, "direccion", "fórmula nueva", simular=False, huella_simulada=s.huella)
    assert not r.simulada and r.manifiesto == s.manifiesto
    return r


@pytest.fixture
def tres(esc):  # noqa: F811
    """Tres hechos de Ana en P1: dos con fuente propia y uno secreto."""
    ana, bruno = base_partida(esc)
    c = {}
    for n, valor, nivel in (("a", "la llave", "grupo"), ("b", "el anillo", "grupo"), ("c", "la capa", "secreto")):
        l = Lote(n, ambito=P1, nivel=nivel, doc=n, sesion=3)
        c[n] = l.afirma(l.referir(ana), "guarda", valor, l.frase(f"Ana guarda {valor}"))
        publicar(esc, l)
    return ana, bruno, c


def test_uno_a_uno_y_segunda_ejecucion_sin_cambios(esc, tres):  # noqa: F811
    _, _, c = tres
    corregir(esc, "editar", [c["a"]], {"cambios": {"polarity": "negativa"}})
    nuevas = {i: nodo(esc, M.AFIRMACION, i)["clave_logica"] for i in c.values()}
    sustituida, = nodos(esc, M.CLAVE_HISTORICA)
    envejecer(esc, [*((M.AFIRMACION, i, {"clave_logica": f"v1-{i}", "clave_sin_tiempo": f"v1-{i}", "clave_logica_version": 1})
                      for i in c.values()), (M.CLAVE_HISTORICA, sustituida["id"], {"clave_logica_version": 1})])
    r = migrar(esc)
    assert (r.reescritas, r.separadas, r.unidas, r.apoyos, r.claves_historicas) == (3, 0, 0, 3, 1)
    for i in c.values():
        a = nodo(esc, M.AFIRMACION, i)
        assert (a["clave_logica"], a["clave_logica_version"]) == (nuevas[i], 2) and f"v1-{i}" in a["claves_anteriores"]
    assert nodo(esc, M.AFIRMACION, c["a"])["polaridad"] == "negativa"    # la edición humana se conserva
    traza, = nodos(esc, M.MIGRACION)
    assert (traza["autor"], traza["motivo_es"]) == ("direccion", "fórmula nueva")
    antes = esc.almacen.volcado(V)
    assert esc.migrar_claves(V, "direccion", "otra vez", simular=False, huella_simulada="x").vacia
    assert esc.almacen.volcado(V) == antes


def test_separacion_replica_solo_las_concesiones_efectivas(esc, tres):  # noqa: F811
    ana, bruno, c = tres
    # La fórmula anterior confundía «la llave» y «el anillo»: un solo registro con los dos apoyos.
    for quien in (ana, bruno):
        assert esc.apply_revelation(revelacion(P1, [elemento("afirmacion", c["a"])], Destinatario(tipo="personaje", id=quien),
                                               3)).concesiones_creadas == 1
    corregir(esc, "revocar_revelacion", [next(x["id"] for x in nodos(esc, M.CONCESION) if x["beneficiario_id"] == bruno)])
    apoyo_b, = nodos(esc, M.APOYO, afirmacion_id=c["b"])
    envejecer(esc, [(M.APOYO, apoyo_b["id"], {"afirmacion_id": c["a"], "afirmacion_origen_id": c["a"]}),
                    (M.AFIRMACION, c["b"], {"estado": "unida", "unida_a": c["a"], "clave_logica": None}),
                    (M.AFIRMACION, c["a"], {"clave_logica": "v1", "clave_sin_tiempo": "v1", "clave_logica_version": 1})])
    r = migrar(esc)
    assert (r.reescritas, r.separadas, r.concesiones_replicadas) == (0, 1, 1)
    parte, = nodos(esc, M.AFIRMACION, separada_de=c["a"])
    assert parte["nivel"] == "grupo" and parte["estado"] == "vigente" and "el anillo" in parte["contenido"]
    assert nodo(esc, M.APOYO, apoyo_b["id"])["afirmacion_id"] == parte["id"]
    assert "la llave" in nodo(esc, M.AFIRMACION, c["a"])["contenido"]     # el id queda con el apoyo más antiguo
    for i in (c["a"], parte["id"]):
        assert ve(esc, i, ana) and not ve(esc, i, bruno)


def test_union_no_amplia(esc, tres):  # noqa: F811
    ana, _, c = tres
    esc.apply_revelation(revelacion(P1, [elemento("afirmacion", c["a"])], Destinatario(tipo="personaje", id=ana), 3))
    assert ve(esc, c["a"], ana)
    # La fórmula nueva da la misma clave a dos hechos que la anterior distinguía.
    contenido = nodo(esc, M.APOYO, nodos(esc, M.APOYO, afirmacion_id=c["a"])[0]["id"])["contenido"]
    apoyo_c, = nodos(esc, M.APOYO, afirmacion_id=c["c"])
    envejecer(esc, [(M.APOYO, apoyo_c["id"], {"contenido": contenido}),
                    *((M.AFIRMACION, c[n], {"clave_logica": f"v1-{n}", "clave_logica_version": 1}) for n in "ac")])
    assert migrar(esc).unidas == 1
    assert nodo(esc, M.AFIRMACION, c["c"])["unida_a"] == c["a"] and \
        nodo(esc, M.AFIRMACION, c["a"])["nivel"] == "grupo"                       # cada fuente la sostiene por su lado
    citas = leer(esc, lambda b: ver_afirmacion(b, c["a"], jugador(b, P1, ana, 99)))
    assert citas.visible and apoyo_c["evidencia_id"] not in citas.evidencias_visibles
    assert [x["elemento_clave"] for x in nodos(esc, M.CONCESION)] == [f"afirmacion|{c['a']}|"]
    assert nodo(esc, M.EVIDENCIA, apoyo_c["evidencia_id"])["nivel"] == "secreto"


def test_lo_retirado_y_lo_corregido_siguen_sin_volver(esc, tres):  # noqa: F811
    ana, _, c = tres
    corregir(esc, "retractar", [c["b"]])
    corregir(esc, "editar", [c["a"]], {"cambios": {"polarity": "negativa"}})
    s, = nodos(esc, M.CLAVE_HISTORICA)
    # Clave sustituida con la fórmula anterior: otro id, el mismo contenido.
    def trabajo(tx):
        b = Borrador(tx)
        b.crear(M.CLAVE_HISTORICA, "v1-a", **{k: v for k, v in s.items() if k not in ("id", "vault_id")} | {"clave_logica_version": 1})
        b.cambiar(M.CLAVE_HISTORICA, s["id"], estado="retractada")
        for n in "ab":
            b.cambiar(M.AFIRMACION, c[n], clave_logica=f"v1-{n}", clave_logica_version=1)
        tx.ejecutar(b.plan())
    esc.almacen.en_transaccion(V, trabajo)
    migrar(esc)
    antes = {x["id"]: x["estado"] for x in nodos(esc, M.AFIRMACION)}
    for n, valor in (("a", "la llave"), ("b", "el anillo")):
        l = Lote(f"{n}2", ambito=P1, nivel="grupo", doc=f"{n}2")
        l.afirma(l.referir(ana), "guarda", valor, l.frase(f"Dicen que Ana guarda {valor}"))
        publicar(esc, l)
    assert {x["id"]: x["estado"] for x in nodos(esc, M.AFIRMACION)} == antes


def test_ejecutar_exige_lo_simulado_y_firma(esc, tres, capsys):  # noqa: F811
    _, _, c = tres
    envejecer(esc, [(M.AFIRMACION, c["a"], {"clave_logica": "v1", "clave_logica_version": 1})])
    huella = esc.migrar_claves(V, "", "").huella
    envejecer(esc, [(M.AFIRMACION, c["b"], {"clave_logica": "v1-b", "clave_logica_version": 1})])     # cambió después de simular
    antes = esc.almacen.volcado(V)
    for autor, h in (("direccion", huella), ("direccion", None), ("", esc.migrar_claves(V, "", "").huella)):
        with pytest.raises(NoAplicable, match="MIGRACION_NO_VERIFICADA"):
            esc.migrar_claves(V, autor, "motivo", simular=False, huella_simulada=h)
    assert orden.ejecutar(esc, orden.argumentos(["--boveda", V])) == 0                                 # la orden también simula
    assert json.loads(capsys.readouterr().out)["simulada"] is True and esc.almacen.volcado(V) == antes
    with pytest.raises(SystemExit):
        orden.argumentos(["--boveda", V, "--ejecutar"])
