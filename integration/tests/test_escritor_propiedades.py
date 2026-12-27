"""Secuencias al azar (semillas fijas) de ingestas, correcciones, deshacer, migrar, retirar, reponer y reclasificar.

Tras cada paso se comprueba lo que debe cumplirse siempre; un fallo dice la semilla y la secuencia. Adaptado de los
guiones de la revisión independiente. Más semillas a mano: `python test_escritor_propiedades.py DESDE HASTA`."""
from __future__ import annotations

import random
import sys
from collections import Counter

import pytest

from escritor_fabrica import P1, P2, V
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from test_escritor import T0, esc, nodos  # noqa: F401
from test_escritor_ambito import _escritor_en_memoria, en, mover, sin_citas_ajenas
from test_escritor_reingesta import DORA, PERSONA, _migrar, lote_cuervo, lote_dora, poblar, vistas

FIRMA = dict(autor="d", motivo="m")
VISIBLES = (M.NOMBRE, M.DESCRIPCION, M.EVIDENCIA, M.AFIRMACION, M.ENTIDAD)
MEMORIA, NEO4J = range(26), range(2)
PESOS = {"corregir": 5, "deshacer": 4, "reingerir": 3, "secreto": 1.2, "nuevo": 1, "migrar": .6, "retirar": .7, "reponer": .8, "mover": 1}


class Secuencia:
    def __init__(self, esc, semilla):  # noqa: F811
        self.esc, self.azar, self.historia = poblar(esc), random.Random(semilla), []
        self.semilla, self.n = semilla, 0
        self.lotes = {l.doc: l for l in esc.lotes}
        self.donde, self.retiradas, self.pila = dict.fromkeys(self.lotes, P1), set(), []
        self.vista = vistas(esc)

    def exige(self, bien, que, detalle=""):
        assert bien, f"semilla {self.semilla}: {que}\n  " + "\n  ".join(map(str, self.historia)) + f"\n  -> {str(detalle)[:1500]}"

    def igual(self, a, b, que):
        self.exige(a == b, que, [(q, k, [x for x in a[q][k] if x not in b[q][k]][:2], [x for x in b[q][k] if x not in a[q][k]][:2])
                                 for q in a for k in a[q] if a[q][k] != b[q][k]])

    def nada_nuevo(self, antes, ahora, quienes, que):
        for q in quienes:
            for e in VISIBLES:
                sobra = {x[0] for x in ahora[q][e]} - {x[0] for x in antes[q][e]}
                self.exige(not sobra, que, (q, e, sobra))

    # ------------------------------------------------------------- pasos
    def una_correccion(self):
        a = self.azar
        vivas = [r["id"] for r in nodos(self.esc, M.ENTIDAD, estado="vigente", ambito_id=P1.ambito_id)]
        hechos = nodos(self.esc, M.AFIRMACION, estado="vigente", ambito_id=P1.ambito_id)
        op = a.choice(["fusionar"] * 3 + ["separar"] * 2 + ["editar", "renombrar", "retractar", "cambiar_visibilidad"])
        if op == "fusionar":
            x, y = a.sample(vivas, 2)
            return op, [x], {"superviviente": y, "revela_identidad": True}
        if op == "renombrar":
            return "editar", [a.choice(vivas)], {"nombre": a.choice(["Dora", "El Cuervo", "Otro", "la Dama"])}
        c = a.choice(hechos)
        if op == "editar":
            return op, [c["id"]], {"cambios": {"polarity": "negativa"}}
        if op == "retractar":
            return op, [c["id"]], {}
        if op == "cambiar_visibilidad":
            citas = [r["evidencia_id"] for r in nodos(self.esc, M.APOYO, afirmacion_id=c["id"])]
            return op, [a.choice([a.choice(vivas), c["id"], c["id"], a.choice(citas)])], {"nivel": "secreto"}
        s = c["sujeto_id"]
        otras = [x["id"] for x in hechos if x["sujeto_id"] == s and a.random() < .4]
        suyos = [n for n in nodos(self.esc, M.NOMBRE, titular_id=s, estado="vigente") if not n.get("preferido")]
        nombres = []
        if suyos and a.random() < .5:
            tipo, i, sub = a.choice(suyos)["elemento_clave"].split("|")
            nombres = [{"tipo": tipo, "id": i, "subclave": sub}]
        return op, [s], {"nombre": f"Nueva{a.randrange(99)}", "tipo": PERSONA, "afirmaciones": sorted({c["id"], *otras}), "nombres": nombres}

    def aplica(self, op, objetivos, payload, **kw):
        ident = derive_id("cor", V, "azar", op, str(self.n))
        r = self.esc.apply_correction(Correction(
            schema_version="1.2.0", correction_id=ident, vault_id=V, op=op, target_ids=objetivos, payload=payload, reason_es="p",
            author="d", created_at=T0, **kw))
        self.historia.append((op, [x[-5:] for x in objetivos], str(payload)[:150], r.state.value, [x.message_es for x in r.rejected]))
        return ident if r.state == "publicado" else None

    def corregir(self):
        ident = self.aplica(*self.una_correccion())
        if ident is None:
            return
        antes, self.vista = self.vista, vistas(self.esc)
        if self.azar.random() < .35:
            self.reingerir()
            self.exige(self.aplica("deshacer", [DORA], {}, undo_of=ident), "deshacer lo último se rechaza")
            self.vista = vistas(self.esc)
            self.igual(antes, self.vista, "deshacer no restaura")
        else:
            self.pila.append(ident)

    def deshacer(self):
        if self.pila:
            i = self.azar.randrange(len(self.pila))
            if self.aplica("deshacer", [DORA], {}, undo_of=self.pila[i]):
                self.pila.pop(i)
                self.vista = vistas(self.esc)

    def reingerir(self):
        suyos = [l for l in self.lotes.values() if l.doc not in self.retiradas]
        self.azar.shuffle(suyos)
        self.historia.append(("reingerir",))
        for l in suyos:
            r = self.esc.publish(*l.lote())
            self.exige(r.state != "rechazado" and not r.claims_written, "la reingesta se rechaza o escribe", (l.nombre, r))
        self.igual(self.vista, vistas(self.esc), "la reingesta cambia la vista")
        antes = self.esc.almacen.volcado(V)
        for l in suyos:
            self.esc.publish(*l.lote())
        self.exige(antes == self.esc.almacen.volcado(V), "la segunda reingesta escribe")

    def nuevo(self, nivel="partida"):
        l = self.azar.choice([lambda: lote_cuervo(f"n{self.n}", nivel, f"A{self.n}", lugar=self.azar.random() < .5),
                              lambda: lote_dora(f"n{self.n}", nivel)])()
        self.historia.append((nivel, l.nombre, len(l.claims)))
        r = self.esc.publish(*l.lote())
        self.exige(r.state != "rechazado", "una fuente nueva se rechaza", r)
        self.lotes[l.doc], self.donde[l.doc] = l, P1
        antes, self.vista = self.vista, vistas(self.esc)
        ajenos = ("ana", "bruno", "hermana") if nivel == "secreto" else ("hermana",)
        self.igual({q: antes[q] for q in ajenos}, {q: self.vista[q] for q in ajenos}, "se nota una fuente que no se ve")

    def secreto(self):
        self.nuevo("secreto")

    def migrar(self):
        self.historia.append(("migrar",))
        _migrar(self.esc, "")
        self.igual(self.vista, vistas(self.esc), "migrar cambia la vista")

    def retirar(self):
        doc = self.azar.choice(sorted(set(self.lotes) - self.retiradas) or [None])
        if doc is None:
            return
        self.historia.append(("retirar", self.lotes[doc].nombre))
        self.esc.retirar_fuente(V, doc, **FIRMA)
        self.retiradas.add(doc)
        antes, self.vista = self.vista, vistas(self.esc)
        self.nada_nuevo(antes, self.vista, ("ana", "bruno", "hermana"), "retirar enseña algo nuevo")
        if self.azar.random() < .5:
            self.reponer(doc)
            self.igual(antes, self.vista, "reponer no restaura")

    def reponer(self, doc=None):
        if self.retiradas:
            doc = doc or self.azar.choice(sorted(self.retiradas))
            self.historia.append(("reponer", self.lotes[doc].nombre))
            self.esc.reponer_fuente(V, doc, **FIRMA)
            self.retiradas.discard(doc)
            self.vista = vistas(self.esc)

    def ocultas(self, doc):
        """Afirmaciones y citas del documento que una persona ocultó (ella misma o una a la que se unió)."""
        v = self.esc.almacen.volcado(V)
        a_mano = {i for (e, i), r in v.items() if e in (M.AFIRMACION, M.EVIDENCIA) and r.get("nivel_humano") and r["nivel"] == "secreto"}
        a_mano |= {r["unida_a"] for (e, i), r in v.items() if e == M.AFIRMACION and i in a_mano and r["estado"] == "unida"}
        apoyos = [r for (e, _), r in v.items() if e == M.APOYO and r["document_id"] == doc]
        return {(r["lote_id"], r["afirmacion_lote"]) for r in apoyos if {r["afirmacion_id"], r["evidencia_id"]} & a_mano}

    def mover(self):
        doc = self.azar.choice(sorted(self.lotes))
        l, destino = self.lotes[doc], P2 if self.donde[doc] is P1 else P1
        ocultas = self.ocultas(doc)
        try:
            mover(self.esc, l, destino)
        except NoAplicable as e:
            self.historia.append(("mover", l.nombre, "no", e.mensaje_es))
            return
        self.historia.append(("mover", l.nombre, "P2" if destino is P2 else "P1"))
        en(l, destino)
        self.donde[doc] = destino
        ahora = vistas(self.esc)
        self.nada_nuevo(self.vista, ahora, ("ana", "bruno") if destino is P2 else ("hermana",), "reclasificar enseña algo en el origen")
        self.exige(sin_citas_ajenas(self.esc), "algo cuelga de una cita de otro ámbito")
        ve = {i for q in (("hermana",) if destino is P2 else ("ana", "bruno")) for x in ahora[q][M.EVIDENCIA] for i in [x[0]]}
        abiertas = [r for r in nodos(self.esc, M.APOYO, document_id=doc) if r["evidencia_id"] in ve and r["afirmacion_id"] in
                    {x[0] for q in (("hermana",) if destino is P2 else ("ana", "bruno")) for x in ahora[q][M.AFIRMACION]}]
        frases = {(r["lote_id"], r["afirmacion_lote"]) for r in abiertas}
        self.exige(not frases & ocultas, "reclasificar abre lo que una persona ocultó", frases & ocultas)
        # Lo que no se pudo publicar por faltar una entidad puede entrar ahora: se deja llegar antes de seguir comparando.
        for x in self.lotes.values():
            if x.doc not in self.retiradas:
                self.esc.publish(*x.lote())
        self.vista = vistas(self.esc)

    def siempre(self):
        apoyos = [r for r in nodos(self.esc, M.APOYO) if self.esc_estado(r["afirmacion_id"]) != "anulada"]
        veces = Counter((r["lote_id"], r["afirmacion_lote_id"], r["evidencia_id"]) for r in apoyos)
        self.exige(max(veces.values(), default=1) == 1, "una fuente sostiene dos afirmaciones con la misma frase",
                   [k for k, n in veces.items() if n > 1])

    def esc_estado(self, i):
        return self.estados.get(i)

    def correr(self, pasos):
        for self.n in range(1, pasos + 1):
            getattr(self, self.azar.choices(list(PESOS), list(PESOS.values()))[0])()
            self.estados = {r["id"]: r["estado"] for r in nodos(self.esc, M.AFIRMACION)}
            self.siempre()


@pytest.mark.parametrize("semilla", MEMORIA)
def test_secuencias_al_azar(semilla):
    Secuencia(_escritor_en_memoria(), semilla).correr(8)


@pytest.mark.parametrize("semilla", NEO4J)
def test_secuencias_al_azar_en_los_dos_almacenes(esc, semilla):  # noqa: F811
    Secuencia(esc, 100 + semilla).correr(5)


if __name__ == "__main__":
    fallos = Counter()
    for s in range(*map(int, sys.argv[1:3])):
        try:
            Secuencia(_escritor_en_memoria(), s).correr(int(sys.argv[3]) if len(sys.argv) > 3 else 8)
        except Exception as e:  # noqa: BLE001 - se cuentan y se enseñan todos
            linea = str(e).split("\n")[0].split(": ", 1)[-1] if isinstance(e, AssertionError) else repr(e)[:200]
            fallos[linea] += 1
            if fallos[linea] <= 1:
                print(f"--- semilla {s} {type(e).__name__}\n{str(e)[:3000]}", flush=True)
                if not isinstance(e, AssertionError):
                    import traceback
                    traceback.print_exc(limit=-3, file=sys.stdout)
    print(dict(fallos) or "sin fallos", flush=True)
