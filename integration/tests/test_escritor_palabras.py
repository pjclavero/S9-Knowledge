"""Ningún lector recibe las PALABRAS, el papel ni la contradicción que dice una fuente que no alcanza ni se le contó, aunque vea su cita: ni al
leer ni en el alcance de una orden. Al azar, moviendo, fundiendo, revelando, cerrando y deshaciendo, contra una cuenta aparte."""
from __future__ import annotations

import json
import random
import re
from collections import Counter
from types import SimpleNamespace

from escritor_fabrica import P1, P2, V, Lote, elemento, revelacion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.lectura import contradicciones_para, participantes_para, texto_para, ver_afirmacion
from test_escritor import jugador, leer, nodos, publicar
from test_escritor_ambito import _escritor_en_memoria, mover
from test_escritor_ocultacion import MOTOR
from test_escritor_orden import DORA, EVA, GIL, LECTORES, tres
from test_escritor_quien import orden, quien_dirige_sin_secretos

RANGO = {"partida": 0, "director": 1, "secreto": 2, "denegado": 3}        # de menos a más cerrado
LLEGA = {"juega": 0, "dirige": 1, "secretos": 2}                          # hasta dónde ve cada uno por sí mismo
#: De qué hechos depende cada cosa que dice una fuente.
DEPENDE = {"guarda": ("guarda",), "va_a": ("va_a",), "papel": ("va_a",), "nota": ("guarda", "va_a")}
#: Cómo empiezan algunas historias: lo que el azar da pocas veces.
GUIONES = (
    [("llega", DORA, "director"), ("llega", EVA, "secreto"), ("funde",), ("revela",), ("cierra", 0, "denegado")],
    [("llega", DORA, "director"), ("llega", DORA, "secreto"), ("revela",), ("mueve", 0)],
    [("llega", DORA, "secreto"), ("llega", EVA, "director"), ("funde",), ("revela",), ("deshace",)],
    [("llega", DORA, None), ("llega", DORA, "secreto")],
)


class Historia:
    """El escritor, y lo que debería poder leer cada uno sin preguntárselo."""

    def __init__(self, semilla: int, cuenta: Counter) -> None:
        self.azar, self.cuenta, self.dice, self.w = random.Random(semilla), cuenta, [semilla], _escritor_en_memoria()
        self.bruno = tres(self.w)
        publicar(self.w, self.fuente("raiz2", GIL, "partida", {}, suelta=True))
        self.fuentes: dict[str, dict] = {}                   # documento -> su nivel, lo que restringe de cada hecho y dónde está
        self.hasta: dict[str, int] = {}                      # hecho -> lo más cerrado que se reveló de él
        self.contado: set[tuple[str, str]] = set()           # lo que dijo cada fuente de cada hecho cuando se reveló
        self.ordenes: list[tuple] = []

    def fuente(self, doc, quien, nivel, restringe, suelta=False):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        cita = l.frase(f"Guarda la llave y va a la fiesta, cuenta {doc}")
        fiesta = l.entidad("la fiesta", cita, is_event=True)
        hechos = {}
        for que, objeto in (("guarda", "la llave"), ("va_a", fiesta)):
            motor = {**MOTOR, "nivel": restringe[que]} if restringe.get(que) else None
            hechos[que] = l.afirma(quien if quien in l.referidas else l.referir(quien), que, objeto, cita,
                                   predicate_original=f"{que} según {doc}", restriccion_propuesta=motor)
        l.eventos.append({"event_id": fiesta, "evidence_ids": [cita], "claim_ids": [hechos["va_a"]], "decision": l.claims[0]["decision"],
                          "participants": [] if suelta else [{"entity_id": quien, "claim_id": hechos["va_a"],
                                                              "role": {"code": "asiste", "label_es": f"papel según {doc}"}}]})
        if not suelta:
            l.contras.append({"contradiction_id": derive_id("ctr", V, doc), "claim_ids": list(hechos.values()), "kind": "incompatibles",
                              "note_es": f"nota según {doc}"})
        return l

    # ------------------------------------------------------------- lo que debería leerse
    def nivel(self, doc, que):
        f = self.fuentes[doc]
        return max(f["cierre"] if f["cierre"] is not None else f["nivel"], f["restringe"][que])

    def apoyos(self):
        """(documento, qué hecho) -> los registros en que está hoy lo que dice de él, por el suyo y por el que lo absorbió."""
        de, que = {f["id"]: doc for doc, f in self.fuentes.items()}, {r["id"]: r["predicado_codigo"] for r in nodos(self.w, M.AFIRMACION)}
        res: dict[tuple[str, str], set[str]] = {}
        for a in nodos(self.w, M.APOYO):
            if a["document_id"] in de:
                res.setdefault((de[a["document_id"]], que[a["afirmacion_id"]]), set()).update((a["afirmacion_id"], a["afirmacion_origen_id"]))
        return res

    def abierto(self, quien, doc, que, apoyos):
        nivel = self.nivel(doc, que)
        return self.fuentes[doc]["esta"] and (nivel <= LLEGA[quien] or quien == "juega" and any(
            nivel <= self.hasta.get(i, -1) for i in apoyos.get((doc, que), ())))

    # ------------------------------------------------------------- lo que se lee
    def leido(self):
        """(quién, por dónde, texto) de todo lo que se da."""
        hechos = [r["id"] for r in nodos(self.w, M.AFIRMACION, ambito_id=P1.ambito_id)]

        def mirar(b, ctx):
            for i in hechos:
                if ver_afirmacion(b, i, ctx).visible:
                    yield "lee", texto_para(b, i, ctx) or ""
                    yield from (("lee", c["nota_es"]) for c in contradicciones_para(b, i, ctx))
            yield from (("lee", p["rol_es"]) for r in b.listar(M.EVENTO) for p in participantes_para(b, r["id"], ctx))
        res = {("juega", *x) for x in leer(self.w, lambda b: list(mirar(b, jugador(b, P1, self.bruno, 99))))}
        vigentes = [r["id"] for r in nodos(self.w, M.AFIRMACION, ambito_id=P1.ambito_id, estado="vigente")]
        for quien in ("dirige", "secretos"):
            lectores = quien_dirige_sin_secretos(self.w, *LECTORES[quien])
            res |= {(quien, *x) for x in leer(self.w, lambda b, c=lectores[0]: list(mirar(b, c)))}
            for i in vigentes:
                a = self.w.alcance_de(orden("retractar", [i], n="consulta"), lectores=lectores)
                res.add((quien, "alcance", json.dumps([[e.antes, e.despues] for e in a.elementos] + list(a.registros.values()), ensure_ascii=False)))
        return res

    def comprobar(self):
        apoyos = self.apoyos()
        for quien, por, texto in sorted(self.leido()):
            for cosa, doc in re.findall(r"(guarda|va_a|papel|nota) según (doc\d+)", texto):
                abierto = all(self.abierto(quien, doc, que, apoyos) for que in DEPENDE[cosa])
                contado = quien == "juega" and (doc, cosa) in self.contado
                assert abierto or contado, (self.dice, quien, por, cosa, doc)
                self.cuenta[f"{quien} {por} {'nota o papel' if cosa in ('nota', 'papel') else 'palabras'}"] += 1
                self.cuenta["solo contado"] += not abierto
        self.cuenta["oculto con la cita a la vista"] += sum(
            f["esta"] and f["nivel"] == 0 and f["cierre"] is None and not self.abierto("juega", doc, "guarda", apoyos)
            for doc, f in self.fuentes.items())

    # ------------------------------------------------------------- pasos
    def llega(self, quien=None, *restringe):
        azar, doc = self.azar, f"doc{len(self.fuentes)}"
        nivel = "partida" if restringe else azar.choice(["partida", "partida", "partida", "director", "secreto"])
        suyo = {que: restringe[0] if restringe else azar.choice([None, "director", "secreto"]) for que in ("guarda", "va_a")}
        suyo = {que: n if n and RANGO[n] > RANGO[nivel] else None for que, n in suyo.items()}     # el motor solo propone lo que cierra
        l = self.fuente(doc, quien or azar.choice([DORA, EVA]), nivel, suyo)
        publicar(self.w, l)
        self.fuentes[doc] = dict(id=l.doc, nivel=RANGO[nivel], cierre=None, esta=True, restringe={q: RANGO[n or "partida"] for q, n in suyo.items()})

    def _uno(self, n):
        docs = [d for d, f in self.fuentes.items() if f["esta"] and f["cierre"] is None]
        return None if not docs else docs[n] if n is not None else self.azar.choice(docs)

    def revela(self):
        hechos = [r for r in nodos(self.w, M.AFIRMACION, ambito_id=P1.ambito_id, estado="vigente") if r["sujeto_id"] in (DORA, EVA)]
        if not hechos:
            return
        r = self.azar.choice(sorted(hechos, key=lambda r: r["id"]))
        habia = len(nodos(self.w, M.CONCESION))
        rev = revelacion(P1, [elemento("afirmacion", r["id"])], Destinatario(tipo="personaje", id=self.bruno), self.azar.choice((3, 7, 9)),
                         concedida_por="p")
        self.ordena("revelar", [r["id"]], {"revelacion": rev.model_dump(mode="json")})
        if len(nodos(self.w, M.CONCESION)) > habia:
            que = r["predicado_codigo"]
            suyos = {doc: self.nivel(doc, que) for (doc, q), ids in self.apoyos().items()
                     if q == que and r["id"] in ids and self.fuentes[doc]["esta"]}
            hasta = min(suyos.values())
            self.hasta[r["id"]] = max(hasta, self.hasta.get(r["id"], -1))
            self.contado |= {(doc, que) for doc, n in suyos.items() if n <= hasta}

    def cierra(self, n=None, nivel=None):
        doc, nivel = self._uno(n), nivel or self.azar.choice(["secreto", "denegado"])
        if doc and self.ordena("cambiar_visibilidad", [self.fuentes[doc]["id"]], {"nivel": nivel}):
            self.fuentes[doc]["cierre"] = RANGO[nivel]
            self.ordenes[-1] += (doc,)

    def mueve(self, n=None):
        if (doc := self._uno(n)) is None:
            return
        try:
            mover(self.w, SimpleNamespace(doc=self.fuentes[doc]["id"]), P2)
        except NoAplicable as e:
            self.dice.append(("no se mueve", doc, e.mensaje_es))
            return
        self.fuentes[doc]["esta"] = False

    def funde(self):
        if not any(o.op == "fusionar" for o, *_ in self.ordenes):
            self.ordena("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})

    def deshace(self):
        if self.ordenes:
            previa, *doc = self.ordenes[-1]
            if self.ordena("deshacer", previa.target_ids, undo_of=previa.correction_id):
                self.ordenes = self.ordenes[:-1]
                for d in doc:
                    self.fuentes[d]["cierre"] = None

    def ordena(self, op, ids, payload=None, **kw):
        o = orden(op, ids, payload, n=str(len(self.dice)), **kw)
        r = self.w.apply_correction(o)
        if r.state != "publicado":
            self.dice.append((op, "no", [x.message_es for x in r.rejected]))
            return False
        if op in ("cambiar_visibilidad", "fusionar"):
            self.ordenes.append((o,))
        return True

    def correr(self, guion, pasos):
        azar = ["llega"] * 4 + ["revela"] * 2 + ["cierra", "cierra", "mueve", "funde", "deshace"]
        for paso in [*guion, *((self.azar.choice(azar),) for _ in range(pasos))]:
            self.dice.append(paso)
            getattr(self, paso[0])(*paso[1:])
            self.comprobar()


def test_ningun_lector_lee_las_palabras_el_papel_ni_la_contradiccion_de_una_fuente_que_no_alcanza():
    cuenta: Counter = Counter()
    for semilla in range(16):
        Historia(semilla, cuenta).correr(GUIONES[semilla % len(GUIONES)], 7)
    # Que lo comprobado ocurre: se leen de todas las maneras, algo solo porque se contó, y hay fuentes que no se leen aunque se vea su cita.
    assert not {x for x in ("juega lee palabras", "juega lee nota o papel", "dirige lee nota o papel", "secretos alcance palabras",
                            "dirige alcance palabras", "solo contado", "oculto con la cita a la vista") if not cuenta[x]}, cuenta
