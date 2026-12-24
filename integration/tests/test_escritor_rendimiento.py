"""Lo que cuesta cada lote no depende de lo grande que sea el libro. Se cuentan consultas y registros leídos, no segundos."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from escritor_almacen_memoria import AlmacenMemoria
from escritor_fabrica import CAMPANA, P1, RAIZ, V, Lote, Reloj
from s9k_contrato.ids import derive_id
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from test_escritor import corregir, esc, nodo, publicar  # noqa: F401
from test_escritor_quien import poblar

_GUION = Path(__file__).resolve().parents[1] / "herramientas" / "medir_escritor.py"


class AlmacenContado(AlmacenMemoria):
    def __init__(self) -> None:
        super().__init__()
        self.consultas = self.leidos = self.escritos = 0

    def en_transaccion(self, vault_id, trabajo):
        def contada(leer):
            def leida(*a):
                filas = list(leer(*a))
                self.consultas, self.leidos = self.consultas + 1, self.leidos + len(filas)
                return filas
            return leida

        def envuelto(tx):
            ejecutar = tx.ejecutar

            def escribir(plan):
                self.escritos += sum(map(len, plan.crear.values())) + sum(map(len, plan.cambiar.values()))
                ejecutar(plan)
            tx.leer, tx.buscar, tx.listar, tx.ejecutar = contada(tx.leer), contada(tx.buscar), contada(tx.listar), escribir
            return trabajo(tx)
        return super().en_transaccion(vault_id, envuelto)


def por_lote(citas, por_fragmento):
    """paso -> (consultas, registros leídos) de media por lote."""
    spec = importlib.util.spec_from_file_location("medir_escritor", _GUION)
    medir = importlib.util.module_from_spec(spec)            # type: ignore[arg-type]
    spec.loader.exec_module(medir)                           # type: ignore[union-attr]
    almacen, res = AlmacenContado(), {}
    e = EscritorCanonico(almacen, Reloj())
    for a in (RAIZ, CAMPANA, P1):
        assert e.registrar_ambito(a, "x", "d").state == "publicado"
    for paso, revision, lectura in (("publicar", 1, "a"), ("reingesta igual", 1, "b"), ("otra versión", 2, "c")):
        partes, chunks, _ = medir.libro(citas, por_fragmento, 1, revision=revision, lectura=lectura)
        almacen.consultas = almacen.leidos = almacen.escritos = 0
        for lote, suyos in partes:
            r = e.publish(lote, suyos, version=chunks)
            assert r.state != "rechazado" and not r.rejected, r
        res[paso] = almacen.consultas / len(partes), almacen.leidos / len(partes)
        assert paso != "reingesta igual" or almacen.escritos == 0
    d, = [r for (x, _), r in almacen.volcado(V).items() if x == M.DOCUMENTO]
    assert (d["confirmados"], d["repasado"], d["con_oculto"]) == (len(partes), True, False)
    return res


def test_lo_que_lee_cada_lote_no_depende_del_tamano_del_libro():
    pequeno, grande = por_lote(40, 5), por_lote(160, 5)
    for paso, (consultas, leidos) in pequeno.items():        # cuatro veces más libro: recorriéndolo, casi cuatro veces más
        assert grande[paso][0] <= 1.5 * consultas and grande[paso][1] <= 1.5 * leidos, (paso, pequeno, grande)


def test_las_consultas_de_un_lote_no_dependen_de_cuanto_trae():
    poco, mucho = por_lote(40, 5), por_lote(160, 20)         # los mismos lotes, con cuatro veces más en cada uno
    for paso, (consultas, _) in poco.items():
        assert mucho[paso][0] <= 1.5 * consultas, (paso, poco, mucho)


def test_lo_que_una_orden_deja_sin_sosten_lo_ve_el_siguiente_lote(esc):  # noqa: F811
    """El lote ya no recorre el documento: tiene que constarle lo que otra orden cambió en él."""
    doc, canta = poblar(esc)
    corregir(esc, "retractar", [canta])
    l = Lote("dos", ambito=P1, nivel="partida", doc="una", revision=2)
    l.afirma(l.entidad("Eva", e := l.frase("Eva rie mucho")), "rie", "mucho", e)
    publicar(esc, l)
    assert l.doc == doc and nodo(esc, M.DOCUMENTO, doc)["repasado"]
    corregir(esc, "deshacer", [canta], undo_of=derive_id("cor", V, "retractar", "1"))
    assert nodo(esc, M.AFIRMACION, canta)["estado"] == "vigente" and nodo(esc, M.DOCUMENTO, doc)["por_repasar"] == [canta]
    publicar(esc, l)
    assert nodo(esc, M.AFIRMACION, canta)["estado"] == "reemplazada" and "por_repasar" not in nodo(esc, M.DOCUMENTO, doc)
    antes = esc.almacen.volcado(V)
    publicar(esc, l)
    assert esc.almacen.volcado(V) == antes
