"""Lo que cuesta cada lote no depende de lo grande que sea el libro. Se cuentan consultas y registros leídos, no segundos."""
from __future__ import annotations

import importlib.util
import random
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from escritor_almacen_memoria import AlmacenMemoria
from escritor_fabrica import CAMPANA, P1, RAIZ, V, Lote, Reloj
from s9k_contrato.ids import derive_id
from s9k_contrato.web import Permiso
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.alcance import _INTERNAS
from s9k_integracion.escritor.estado import Borrador, Enlace, _enlaces
from s9k_integracion.escritor.repaso import Repaso
from test_escritor import corregir, esc, nodo, nodos, publicar  # noqa: F401
from test_escritor_ambito import _escritor_en_memoria
from test_escritor_quien import orden, poblar, quien_dirige_sin_secretos

_GUION = Path(__file__).resolve().parents[1] / "herramientas" / "medir_escritor.py"


class AlmacenContado(AlmacenMemoria):
    def __init__(self) -> None:
        super().__init__()
        self.consultas = self.leidos = self.escritos = 0
        self.por_id: Counter[str] = Counter()                # cuántas veces se ha pedido algo por su id, por etiqueta

    def leer_con(self, vault_id, trabajo):
        return super().leer_con(vault_id, self._contando(trabajo))

    def en_transaccion(self, vault_id, trabajo):
        return super().en_transaccion(vault_id, self._contando(trabajo))

    def _contando(self, trabajo):
        def contada(leer):
            def leida(*a):
                filas = list(leer(*a))
                self.por_id.update([a[0]] if leer.__name__ == "leer" else [])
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
        return envuelto


def libro_de(citas, por_fragmento=5, revision=1, lectura="a"):
    spec = importlib.util.spec_from_file_location("medir_escritor", _GUION)
    medir = importlib.util.module_from_spec(spec)            # type: ignore[arg-type]
    spec.loader.exec_module(medir)                           # type: ignore[union-attr]
    return medir.libro(citas, por_fragmento, 1, revision=revision, lectura=lectura)


def por_lote(citas, por_fragmento):
    """paso -> (consultas, registros leídos) de media por lote."""
    almacen, res = AlmacenContado(), {}
    e = EscritorCanonico(almacen, Reloj())
    for a in (RAIZ, CAMPANA, P1):
        assert e.registrar_ambito(a, "x", "d").state == "publicado"
    for paso, revision, lectura in (("publicar", 1, "a"), ("reingesta igual", 1, "b"), ("otra versión", 2, "c")):
        partes, chunks, _ = libro_de(citas, por_fragmento, revision, lectura)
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


def test_las_consultas_de_deshacer_no_dependen_de_cuanto_vuelve():
    def deshacer(citas):
        almacen = AlmacenContado()
        e = EscritorCanonico(almacen, Reloj())
        for a in (RAIZ, CAMPANA, P1):
            assert e.registrar_ambito(a, "x", "d").state == "publicado"
        partes, chunks, l = libro_de(citas)
        for lote, suyos in partes:
            assert e.publish(lote, suyos, version=chunks).state == "publicado"

        def publicado():
            """Todo lo publicado, con sus avisos y de dónde sale cada nivel; sin el historial ni la cuenta de lo que se ha repasado."""
            return {k: {c: v for c, v in r.items() if c not in M.DE_REPASO} for k, r in almacen.volcado(V).items() if k[0] not in _INTERNAS}
        antes = publicado()
        corregir(e, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"})
        assert {r["nivel"] for (x, _), r in publicado().items() if x in (M.DOCUMENTO, M.FRAGMENTO, M.EVIDENCIA, M.AFIRMACION)} == {"secreto"}
        cierra = derive_id("cor", V, "cambiar_visibilidad", "1")
        ve_todo = quien_dirige_sin_secretos(e, Permiso.dirigir, Permiso.clasificar, Permiso.ver_secreto)
        almacen.por_id.clear()
        previsto = e.alcance_de(orden("deshacer", [l.doc], undo_of=cierra), lectores=ve_todo)
        assert previsto.codigo is None and {M.EVIDENCIA, M.AFIRMACION} <= {x.etiqueta for x in previsto.elementos}
        assert almacen.por_id[M.EVIDENCIA] and not almacen.por_id[M.CLASIFICACION], almacen.por_id       # ni para decir antes qué haría
        almacen.consultas = 0
        almacen.por_id.clear()
        corregir(e, "deshacer", [l.doc], undo_of=cierra)
        assert publicado() == antes
        assert M.EVIDENCIA in almacen.por_id and M.CLASIFICACION not in almacen.por_id       # el historial de esa orden no se lee para nada
        return almacen.consultas
    poco, mucho = deshacer(40), deshacer(160)                # una por pieza que vuelve: cuatro veces más
    assert mucho <= 1.5 * poco, (poco, mucho)


def con_citas(etiqueta, antes, despues, **props):
    """El plan de cambiarle las citas a una pieza ya publicada, con lo que tenía y lo que tiene."""
    r = {"id": "una", "vault_id": V, "estado": "vigente", "evidencias": antes, **props}
    b = Borrador(SimpleNamespace(vault_id=V, leer=lambda _, ids: [r] if "una" in ids else [], buscar=lambda *_: [], listar=lambda _: []))
    b.cambiar(etiqueta, "una", evidencias=despues)
    return b.plan(), r, b.nodo(etiqueta, "una")


def test_el_plan_solo_construye_las_relaciones_que_cambian(monkeypatch):
    """Una entidad que sale en todo el libro lleva miles de citas; cada lote le añade unas pocas, y el plan se hace varias veces."""
    hechas = []
    monkeypatch.setattr("s9k_integracion.escritor.estado.Enlace", lambda *a: hechas.append(a) or Enlace(*a))
    citas = [f"cita{i}" for i in range(200)]
    plan, *_ = con_citas(M.ENTIDAD, citas, [*citas[1:], "nueva"], ambito_id="aqui")
    assert ([x.a for x in plan.enlazar], [x.a for x in plan.desenlazar]) == (["nueva"], ["cita0"])
    assert len(hechas) == 2, len(hechas)


def test_las_relaciones_del_plan_son_las_que_van_de_lo_que_habia_a_lo_que_hay(monkeypatch):
    # Dos campos que dan la misma relación: que uno la pierda no la quita si el otro la sigue teniendo.
    monkeypatch.setitem(M.REFERENCIAS, M.ENTIDAD, {**M.REFERENCIAS[M.ENTIDAD], "otras": M.REFERENCIAS[M.ENTIDAD]["evidencias"]})
    azar = random.Random(7)
    for _ in range(60):
        antes, despues, otras = (azar.sample("abcdef", azar.randint(0, 5)) for _ in range(3))
        plan, era, es = con_citas(M.ENTIDAD, antes, despues, ambito_id="aqui", otras=otras)
        habia, hay = _enlaces(M.ENTIDAD, era), _enlaces(M.ENTIDAD, es)
        assert {x.a for x in hay} == {"aqui", *despues, *otras}
        assert (set(plan.enlazar), set(plan.desenlazar)) == (hay - habia, habia - hay), (antes, despues, otras)
        assert len(plan.enlazar) + len(plan.desenlazar) == len(hay ^ habia)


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


# ----------------------------------------------------------------- dos documentos que dicen lo mismo, y versiones que llegan por partes
def parte(doc, rev, cosas, hasta):
    """Los primeros `hasta` fragmentos de una versión: con menos de los que tiene, queda incompleta."""
    l = Lote(f"{doc}-{rev}-{hasta}", ambito=P1, nivel="partida", doc=doc, revision=rev)
    for cosa in cosas[:hasta]:
        e = l.frase(f"Ana guarda {cosa}")
        l.afirma(l.entidad("Ana", e), "guarda", cosa, e, clave=f"{doc}-{rev}-{cosa}")
    lote, chunks = l.lote()
    return lote, {i: c.model_copy(update={"chunk_count": len(cosas)}) for i, c in chunks.items()}


def como_estan(esc):  # noqa: F811
    """Cada hecho, y quién lo dice o ha dejado de decirlo. Sin las revisiones: recorrerlo todo también escribe."""
    return {r["id"]: (r["estado"], sorted((x.split()[0], x.split()[2]) for x in r.get("dicha_en") or [])) for r in nodos(esc, M.AFIRMACION)}


def test_lo_que_otro_documento_deja_de_sostener_no_queda_vigente(esc):  # noqa: F811
    for que in (("uno", 1, ["la llave"], 1), ("otro", 1, ["la llave"], 1), ("uno", 2, ["el mapa"], 1)):
        esc.publish(*parte(*que))
    llave, = (r["id"] for r in nodos(esc, M.AFIRMACION) if "la llave" in r["contenido"])
    assert nodo(esc, M.AFIRMACION, llave)["estado"] == "vigente"
    esc.publish(*parte("otro", 2, ["el anillo", "la daga"], 1))                      # incompleta, y quizá no se complete nunca
    assert nodo(esc, M.DOCUMENTO, derive_id("doc", V, "uno"))["por_repasar"] == [llave]
    assert esc.publish(*parte("uno", 2, ["el mapa"], 1)).claims_superseded == 1
    assert nodo(esc, M.AFIRMACION, llave)["estado"] == "reemplazada"


def test_repasar_solo_lo_que_hace_falta_deja_lo_mismo_que_repasarlo_todo(monkeypatch):
    cerrar = Repaso.cerrar

    def entero(self, documento_id, decididas):
        if self.b.nodo(M.DOCUMENTO, documento_id) is not None:
            self.b.cambiar(M.DOCUMENTO, documento_id, repasado=None)
        return cerrar(self, documento_id, decididas)
    for semilla in range(40):
        azar, normal, completo = random.Random(semilla), _escritor_en_memoria(), _escritor_en_memoria()
        hoy, historia = {}, []
        for _ in range(14):
            doc = azar.choice(["uno", "otro", "tercero"])
            rev, cosas, hasta = hoy.get(doc, (0, [], 0))
            if not rev or azar.random() < .5:
                cosas = azar.sample(["la llave", "el mapa", "el anillo", "la daga"], azar.randint(1, 3))
                rev, hasta = rev + 1, azar.randint(1, len(cosas))
            elif azar.random() < .6:
                hasta = len(cosas)
            hoy[doc] = rev, cosas, hasta
            historia.append((doc, rev, cosas, hasta))
            r = normal.publish(*parte(doc, rev, cosas, hasta))
            with monkeypatch.context() as m:
                m.setattr(Repaso, "cerrar", entero)
                todo = completo.publish(*parte(doc, rev, cosas, hasta))
            assert r.state == todo.state != "rechazado", (semilla, historia, r.rejected)
            assert r.claims_superseded == todo.claims_superseded and como_estan(normal) == como_estan(completo), (semilla, historia)
