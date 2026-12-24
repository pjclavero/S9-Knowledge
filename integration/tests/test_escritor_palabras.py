"""Ningún lector recibe las PALABRAS, el papel ni la contradicción que dice una fuente que no alcanza ni se le contó, aunque vea su cita: ni al
leer ni en el alcance de una orden. Tampoco lo que alguien cerró o retiró de una persona, ni de la que entonces era una con ella; tampoco
lo que se contó, si después se denegó o se retiró el hecho. Al azar,
moviendo, fundiendo, revelando a dos, revocando, cerrando y deshaciendo cualquier orden, y leyendo en dos sesiones, contra una cuenta aparte."""
from __future__ import annotations

import json
import random
import re
from collections import Counter
from types import SimpleNamespace

import pytest

from escritor_fabrica import P1, P2, V, Lote, elemento, ent, revelacion
from s9k_contrato.comun import NivelVisibilidad as N
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_integracion.escritor import fundidas, lectura, modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.lectura import contradicciones_para, participantes_para, texto_para, ver_afirmacion
from s9k_integracion.escritor.niveles import apoyos_de, de_lectura
from s9k_integracion.escritor.resolucion import RECLASIFICADO
from test_escritor import jugador, leer, nodo, nodos, publicar
from test_escritor_ambito import _escritor_en_memoria, mover
from test_escritor_ocultacion import MOTOR
from test_escritor_orden import DORA, EVA, GIL, LECTORES, tres
from test_escritor_quien import orden, quien_dirige_sin_secretos

RANGO = {"partida": 0, "director": 1, "secreto": 2, "denegado": 3}        # de menos a más cerrado
LLEGA = {"dirige": 1, "secretos": 2}                                      # hasta dónde ve cada uno por sí mismo; quien juega, 0
RETIRADO = 9
#: Quién juega, y hasta qué sesión ha llegado.
JUEGAN = {"juega": ("Bruno", 99), "juega, antes": ("Bruno", 5), "juega otra": ("Ana", 99)}
#: De qué hechos depende cada cosa que dice una fuente.
DEPENDE = {"guarda": ("guarda",), "va_a": ("va_a",), "papel": ("va_a",), "nota": ("guarda", "va_a")}
#: Cómo empiezan algunas historias: lo que el azar da pocas veces.
GUIONES = (
    [("llega", DORA, "director"), ("llega", EVA, "secreto"), ("funde",), ("revela",), ("cierra", 0, "denegado")],
    [("llega", DORA, "director"), ("llega", DORA, "secreto"), ("revela",), ("mueve", 0)],
    [("llega", DORA, "secreto"), ("llega", EVA, "director"), ("funde",), ("revela",), ("deshace",)],
    [("llega", DORA, None), ("llega", DORA, "secreto")],
    [("llega", DORA, None), ("llega", EVA, None), ("funde",), ("cierra_hecho", "cambiar_visibilidad"), ("deshace", "fusionar")],
    [("llega", DORA, None), ("funde",), ("cierra_hecho", "retractar"), ("llega", EVA, None), ("deshace", "fusionar"), ("llega", EVA, None)],
    [("llega", DORA, None), ("llega", EVA, None), ("funde",), ("cierra_hecho", "retractar"), ("deshace", "fusionar"), ("funde",),
     ("deshace", "retractar")],
)
#: Aparte, para que las demás sean las mismas historias: se cuenta algo y después se deniega.
SE_DENIEGA = [("llega", DORA, "director"), ("revela", "guarda"), ("cierra_hecho", "cambiar_visibilidad", "guarda", "denegado")]


class Historia:
    """El escritor, y lo que debería poder leer cada uno sin preguntárselo."""

    def __init__(self, semilla: int, cuenta: Counter) -> None:
        self.azar, self.cuenta, self.dice, self.w = random.Random(semilla), cuenta, [semilla], _escritor_en_memoria()
        self.bruno = tres(self.w)
        publicar(self.w, self.fuente("raiz2", GIL, "partida", {}, suelta=True))
        self.fuentes: dict[str, dict] = {}                   # documento -> su nivel, lo que restringe de cada hecho y dónde está
        #: Cada concesión que vale: a quién, en qué sesión, de qué hecho, lo más cerrado que abrió y lo que dijo entonces cada fuente.
        self.revelado: dict[str, dict] = {}
        self.decidido: dict[str, dict] = {}                  # orden -> qué hecho cerró o retiró, y de quiénes, que entonces eran una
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
    def propio(self, doc, que):
        """Lo cerrado que lo dice esa fuente."""
        f = self.fuentes[doc]
        return max(f["cierre"] if f["cierre"] is not None else f["nivel"], f["restringe"][que])

    def cierre(self, quien, que):
        """Lo que alguien decidió de ese hecho, dicho de esa persona. Si el que nombró se fue con su documento, no cuenta."""
        return max((d["nivel"] for d in self.decidido.values() if d["que"] == que and quien in d["de"]
                    and nodo(self.w, M.AFIRMACION, d["hecho"]).get("motivo_estado") != RECLASIFICADO), default=0)

    def vale(self, quien, doc, que, apoyos):
        """De lo que se le reveló, lo que es de un hecho en el que está hoy lo que dice esa fuente."""
        persona, sesion = JUEGAN.get(quien, (None, 0))
        return [x for x in self.revelado.values() if x["persona"] == persona and x["sesion"] <= sesion and x["hecho"] in apoyos.get((doc, que), ())]

    def apoyos(self):
        """(documento, qué hecho) -> los registros en que está hoy lo que dice de él, por el suyo y por el que lo absorbió."""
        de, que = {f["id"]: doc for doc, f in self.fuentes.items()}, {r["id"]: r["predicado_codigo"] for r in nodos(self.w, M.AFIRMACION)}
        res: dict[tuple[str, str], set[str]] = {}
        for a in nodos(self.w, M.APOYO):
            if a["document_id"] in de:
                res.setdefault((de[a["document_id"]], que[a["afirmacion_id"]]), set()).update((a["afirmacion_id"], a["afirmacion_origen_id"]))
        return res

    def abierto(self, quien, doc, que, apoyos, cierre=None):
        f, nivel = self.fuentes[doc], self.propio(doc, que)
        cierre = self.cierre(f["de"], que) if cierre is None else cierre
        return f["esta"] and cierre != RETIRADO and (max(nivel, cierre) <= LLEGA.get(quien, 0) or cierre < RANGO["denegado"] and any(
            nivel <= x["hasta"] for x in self.vale(quien, doc, que, apoyos)))

    def contado(self, quien, doc, cosa, apoyos):
        return cosa in ("guarda", "va_a") and self.cierre(self.fuentes[doc]["de"], cosa) < RANGO["denegado"] and any(
            (doc, cosa) in x["contado"] for x in self.revelado.values() if x["persona"] == JUEGAN.get(quien, (None,))[0]
            and x["sesion"] <= JUEGAN[quien][1])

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
        res = {(quien, *x) for quien, (persona, sesion) in JUEGAN.items()
               for x in leer(self.w, lambda b, p=ent(persona), s=sesion: list(mirar(b, jugador(b, P1, p, s))))}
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
                assert abierto or self.contado(quien, doc, cosa, apoyos), "{} {} «{}» de {}, que {}: {}".format(
                    quien, por, cosa, doc, "alguien cerró" if all(self.abierto(quien, doc, que, apoyos, 0) for que in DEPENDE[cosa])
                    else "no alcanza", self.dice)
                self.cuenta[f"{quien} {por} {'nota o papel' if cosa in ('nota', 'papel') else 'palabras'}"] += 1
                self.cuenta["solo contado"] += not abierto
        self.cuenta["oculto con la cita a la vista"] += sum(
            f["esta"] and f["nivel"] == 0 and f["cierre"] is None and not self.abierto("juega", doc, "guarda", apoyos)
            for doc, f in self.fuentes.items())
        self.cuenta["cerrado sin nombrarlo"] += sum(self.fuentes[doc]["de"] not in d["suyo"] and self.abierto("juega", doc, d["que"], apoyos, 0)
                                                    for d in self.decidido.values() for doc in self.fuentes if self.fuentes[doc]["de"] in d["de"])

    # ------------------------------------------------------------- pasos
    def llega(self, quien=None, *restringe):
        azar, doc = self.azar, f"doc{len(self.fuentes)}"
        nivel = "partida" if restringe else azar.choice(["partida", "partida", "partida", "director", "secreto"])
        suyo = {que: restringe[0] if restringe else azar.choice([None, "director", "secreto"]) for que in ("guarda", "va_a")}
        suyo = {que: n if n and RANGO[n] > RANGO[nivel] else None for que, n in suyo.items()}     # el motor solo propone lo que cierra
        quien = quien or azar.choice([DORA, EVA])
        l = self.fuente(doc, quien, nivel, suyo)
        assert self.w.publish(*l.lote()).state != "rechazado"
        self.fuentes[doc] = dict(id=l.doc, de=quien, nivel=RANGO[nivel], cierre=None, esta=True,
                                 restringe={q: RANGO[n or "partida"] for q, n in suyo.items()})

    def _uno(self, n):
        docs = [d for d, f in self.fuentes.items() if f["esta"] and f["cierre"] is None]
        return None if not docs else docs[n] if n is not None else self.azar.choice(docs)

    def hechos(self, que=None):
        return sorted((r for r in nodos(self.w, M.AFIRMACION, ambito_id=P1.ambito_id, estado="vigente") if r["sujeto_id"] in (DORA, EVA)
                       and que in (None, r["predicado_codigo"])),
                      key=lambda r: r["id"])

    def revela(self, que=None):
        if not (hechos := self.hechos(que)):
            return
        r, persona, sesion = self.azar.choice(hechos), self.azar.choice(("Bruno", "Bruno", "Ana")), self.azar.choice((3, 7, 9))
        habia = {x["id"] for x in nodos(self.w, M.CONCESION)}
        rev = revelacion(P1, [elemento("afirmacion", r["id"])], Destinatario(tipo="personaje", id=ent(persona)), sesion, concedida_por="p")
        self.ordena("revelar", [r["id"]], {"revelacion": rev.model_dump(mode="json")})
        for nueva in {x["id"] for x in nodos(self.w, M.CONCESION)} - habia:
            que = r["predicado_codigo"]
            suyos = {doc: self.propio(doc, que) for (doc, q), ids in self.apoyos().items()
                     if q == que and r["id"] in ids and self.fuentes[doc]["esta"]}
            hasta = min(suyos.values())
            self.revelado[nueva] = dict(persona=persona, sesion=sesion, hecho=r["id"], hasta=hasta,
                                        contado={(doc, que) for doc, n in suyos.items() if n <= hasta})

    def revoca(self):
        if self.revelado and self.ordena("revocar_revelacion", [i := self.azar.choice(sorted(self.revelado))]):
            del self.revelado[i]
            self.cuenta["revoca"] += 1

    def cierra_hecho(self, op=None, que=None, nivel=None):
        """Alguien cierra o retira un hecho que no lo está: vale para esa persona y para la que hoy es una con ella."""
        una = {DORA, EVA} if any(o.op == "fusionar" for o, *_ in self.ordenes) else set()
        hechos = [(r, {r["sujeto_id"]} | (una if r["sujeto_id"] in una else set())) for r in self.hechos(que)]
        hechos = [(r, de) for r, de in hechos if not any(self.cierre(i, r["predicado_codigo"]) for i in de)]
        if not hechos:
            return
        (r, de), op = self.azar.choice(hechos), op or self.azar.choice(("cambiar_visibilidad", "retractar"))
        que = r["predicado_codigo"]
        # Por encima de todas sus fuentes: si no, ponerle ese nivel sería abrirlo.
        nivel = nivel or ("denegado" if any(self.propio(doc, que) > RANGO["director"] for doc in self.fuentes) else "secreto")
        suyo = {self.fuentes[doc]["de"] for (doc, q), ids in self.apoyos().items() if r["id"] in ids}
        if self.ordena(op, [r["id"]], {"nivel": nivel} if op == "cambiar_visibilidad" else {}):
            self.decidido[self.ordenes[-1][0].correction_id] = dict(
                hecho=r["id"], que=que, de=de, suyo=suyo if len(suyo) == 1 else {DORA},
                nivel=RANGO[nivel] if op == "cambiar_visibilidad" else RETIRADO)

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

    def deshace(self, op=None):
        """Cualquiera de las que siguen valiendo, no solo la última."""
        if suyas := [x for x in self.ordenes if op in (None, x[0].op)]:
            previa, *doc = suya = self.azar.choice(suyas)
            if self.ordena("deshacer", previa.target_ids, undo_of=previa.correction_id):
                self.cuenta["deshace una anterior"] += suya is not self.ordenes[-1]
                self.ordenes = [x for x in self.ordenes if x is not suya]
                self.decidido.pop(previa.correction_id, None)
                for d in doc:
                    self.fuentes[d]["cierre"] = None

    def ordena(self, op, ids, payload=None, **kw):
        o = orden(op, ids, payload, n=str(len(self.dice)), **kw)
        r = self.w.apply_correction(o)
        if r.state != "publicado":
            self.dice.append((op, "no", [x.message_es for x in r.rejected]))
            return False
        if op in ("cambiar_visibilidad", "fusionar", "retractar"):
            self.ordenes.append((o,))
        return True

    def correr(self, guion, pasos):
        azar = ["llega"] * 4 + ["revela"] * 2 + ["cierra", "cierra_hecho", "cierra_hecho", "mueve", "funde", "deshace", "deshace", "revoca"]
        for paso in [*guion, *((self.azar.choice(azar),) for _ in range(pasos))]:
            self.dice.append(paso)
            getattr(self, paso[0])(*paso[1:])
            self.comprobar()


def test_ningun_lector_lee_las_palabras_el_papel_ni_la_contradiccion_de_una_fuente_que_no_alcanza():
    cuenta: Counter = Counter()
    for semilla in range(21):
        Historia(semilla, cuenta).correr(GUIONES[semilla % len(GUIONES)], 7)
    for semilla in range(21, 24):
        Historia(semilla, cuenta).correr(SE_DENIEGA, 7)
    # Que lo comprobado ocurre: se leen de todas las maneras, algo solo porque se contó, y hay fuentes que no se leen aunque se vea su cita.
    assert not {x for x in ("juega lee palabras", "juega lee nota o papel", "dirige lee nota o papel", "secretos alcance palabras",
                            "dirige alcance palabras", "solo contado", "oculto con la cita a la vista", "cerrado sin nombrarlo", "revoca",
                            "deshace una anterior") if not cuenta[x]}, cuenta


@pytest.mark.parametrize("donde, que, roto, dice", [
    (fundidas, "cierres", lambda *_: [], "«(guarda|va_a|papel|nota)» de doc[0-9]+, que alguien cerró"),
    (lectura, "los_que_lee", lambda b, r, *_: apoyos_de(de_lectura(b), r), "lee «(guarda|va_a)» de doc[0-9]+, que no alcanza"),
    (lectura, "palabras_reveladas", lambda b, r, _: r["contenido"], "lee «(guarda|va_a)» de doc[0-9]+, que (no alcanza|alguien cerró)"),
    (lectura, "lo_dicho", lambda r, _: (r["evidencias"], r.get("rol_es") or r.get("nota_es")), "lee «(papel|nota)» de doc[0-9]+, que no alcanza"),
    (lectura, "_retirada", lambda b, r: r["estado"] in lectura._RETIRADAS, "«(guarda|va_a|papel|nota)» de doc[0-9]+, que alguien cerró"),
    (lectura, "estado_de", lambda b, r, real=lectura.estado_de: (e := real(b, r)).model_copy(
        update={"nivel": N.secreto} if e.nivel == N.denegado else {}), "juega[^«]* lee «guarda» de doc[0-9]+, que alguien cerró"),
    ], ids=["cierres", "palabras", "reveladas", "papeles", "retirado", "denegado"])
def test_la_propiedad_ve_cada_garantia_rota(monkeypatch, donde, que, roto, dice):
    """Calibración: sin una de las garantías, alguna historia tiene que leer ESO. Cualquier otro error se ve como lo que es."""
    monkeypatch.setattr(donde, que, roto)
    dichos = []
    for semilla in range(28):
        try:
            Historia(semilla, Counter()).correr([*GUIONES, SE_DENIEGA][semilla % (len(GUIONES) + 1)] if semilla >= 21 else
                                                GUIONES[semilla % len(GUIONES)], 4)
        except AssertionError as e:
            dichos.append(str(e))
            if re.search(dice, dichos[-1].split("\n")[0]):
                return
    pytest.fail(f"no lo ve: {[x[:200] for x in dichos]}")
