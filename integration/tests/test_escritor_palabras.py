"""Ningún lector recibe las PALABRAS, el papel ni la contradicción que dice una fuente que no alcanza ni se le contó, aunque vea su cita: ni al
leer ni en el alcance de una orden. Tampoco lo que alguien cerró o retiró de una persona, ni de la que entonces era una con ella; ni siquiera
lo que se le contó, si se denegó o se retiró después. Y nadie deja de ver un hecho que alcanza y que nadie cerró. Al azar, moviendo, fundiendo,
revelando a dos, revocando, cerrando y abriendo hechos, y deshaciendo cualquier orden, y leyendo en dos sesiones, contra una cuenta aparte."""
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
from s9k_integracion.escritor import fundidas, lectura, modelo as M, niveles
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
#: El de una fuente: cuánto en esa escala y cuánto en la de los grupos y los personajes, que con la otra no se compara.
NIVEL = {**{n: (r, 0) for n, r in RANGO.items()}, "grupo": (0, 1), "personaje": (0, 2)}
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
    [("llega", DORA, "director"), ("revela", "guarda"), ("cierra_hecho", "cambiar_visibilidad", "guarda", "denegado")],
    [("llega", DORA, None), ("cierra_hecho", "cambiar_visibilidad", "guarda", "secreto"), ("funde",), ("llega", EVA, None),
     ("cierra_hecho", "cambiar_visibilidad", "guarda", "director"), ("deshace", "fusionar")],
    [("llega", DORA, None), ("llega", EVA, "secreto"), ("funde",), ("cierra_hecho", "cambiar_visibilidad", "guarda"), ("abre_hecho", "guarda"),
     ("deshace", "fusionar")],
    [("llega_grupo", DORA), ("cierra", 0, "director"), ("abre_hecho", "guarda"), ("llega", DORA, "secreto")],
    [("llega", DORA, "personaje"), ("llega", EVA, "grupo"), ("cierra_hecho", "cambiar_visibilidad", "guarda", "director"), ("funde",),
     ("abre_hecho", "guarda"), ("llega", DORA, "secreto")],
)


def junta(*niveles):
    """Lo que cierran juntos."""
    return tuple(max(n) for n in zip(*niveles))


def cabe(nivel, hasta):
    return all(n <= h for n, h in zip(nivel, hasta))


def abierto_hasta(nivel, hasta):
    """`hasta`: los niveles que pudo abrir la orden; ninguno, si no abrió nada."""
    return any(cabe(nivel, h) for h in hasta)


def alcanza(quien, nivel):
    """Lo de un grupo o un personaje lo ve quien dirige; y si no se puede comparar con lo demás que lo cierra, solo quien además clasifica."""
    rango, de_alguien = nivel
    return rango <= LLEGA.get(quien, 0) and (not de_alguien or quien == "dirige" or (quien == "secretos" and not rango))


def menos_cerrado(niveles, mas):
    """El que elige el escritor de lo que sostiene un hecho, si además lo cierran `mas`. Los que no se comparan, al final: entre ellos vale
    cualquiera de los que no cierran más que otro, pero no la suma de todos."""
    def orden(nivel):
        rango, de_alguien = junta(nivel, *mas)
        return bool(rango and de_alguien), rango, de_alguien
    menos = min(niveles, key=orden, default=None)
    if menos is None or not orden(menos)[0]:
        return {menos} - {None}
    juntos = {n: junta(n, *mas) for n in niveles}
    return {n for n, suyo in juntos.items() if not any(cabe(o, suyo) and o != suyo for o in juntos.values())}


def test_de_lo_que_no_se_compara_se_abre_lo_que_menos_cierra():
    """«Uno» lo cierran la dirección y el grupo; «dos», un secreto y el grupo. Quien lo abre no abre «dos», y la cuenta de aquí tiene que verlo."""
    assert menos_cerrado([(2, 1), (1, 1)], []) == {(1, 1)} and menos_cerrado([(1, 2), (2, 1)], []) == {(1, 2), (2, 1)}
    uno, dos = (niveles.Apoyo((i,), N.pendiente_clasificacion, de, False, que_abrir=de)
                for i, de in (("uno", ("director", "grupo")), ("dos", ("campana", "grupo", "secreto"))))
    assert niveles.el_menos_cerrado(None, {}, de=[dos, uno]) is uno


class Historia:
    """El escritor, y lo que debería poder leer cada uno sin preguntárselo."""

    def __init__(self, semilla: int, cuenta: Counter) -> None:
        self.azar, self.cuenta, self.dice, self.w = random.Random(semilla), cuenta, [semilla], _escritor_en_memoria()
        self.bruno = tres(self.w)
        publicar(self.w, self.fuente("raiz2", GIL, "partida", {}, suelta=True))
        self.fuentes: dict[str, dict] = {}                   # documento -> su nivel, lo que restringe de cada hecho y dónde está
        #: Cada concesión que vale: a quién, en qué sesión, de qué hecho, lo más cerrado que abrió y lo que dijo entonces cada fuente.
        self.revelado: dict[str, dict] = {}
        #: Orden -> qué hecho cerró, abrió (`abre`) o retiró, y de quiénes, que entonces eran una. `hasta`: lo más cerrado que se lee con el
        #: nivel que le puso, que es lo que lo sostenía entonces.
        self.decidido: dict[str, dict] = {}
        self.no_se_sabe: set[str] = set()                    # qué hechos: el que sea (guarda, va_a) o uno en concreto
        self.lo_han_dicho: dict[str, set[str]] = {}          # hecho -> los documentos que han estado en él
        self.nacio: dict[str, str] = {}                      # hecho -> de quién era al nacer: las órdenes que lo nombran son sobre el de esa
        self.ordenes: list[tuple] = []
        self.cuantas = 0                                     # veces que se han fundido

    def fuente(self, doc, quien, nivel, restringe, suelta=False):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc, sesion=3 if nivel == "grupo" else None)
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
        return junta(f["nivel"], (f["cierre"] or 0, 0), f["restringe"][que])

    def cierre(self, quien, que, idos=False):
        """Lo que alguien decidió de ese hecho, dicho de esa persona. Del suyo manda la última orden. La que nombró el de la otra se suma a lo
        del suyo, o lo sustituye si al darla rebajaba, salvo que estuviera denegado; y abrir el de la otra solo quita lo que cerraba a ese. Si
        el que nombró se fue con su documento, no cuenta (`idos`: sí)."""
        cerrado, retirado = {}, 0
        for d in self.decidido.values():
            if d["que"] != que or quien not in d["de"] or not (idos or nodo(self.w, M.AFIRMACION, d["hecho"]).get(
                    "motivo_estado") != RECLASIFICADO):
                continue
            if d["nivel"] == RETIRADO:
                retirado = RETIRADO
                continue
            if d["de"] == {quien} or self.nacio[d["hecho"]] == quien:
                cerrado = {}
            elif d["rebaja"]:
                cerrado = {i: n for i, n in cerrado.items() if n == RANGO["denegado"] and self.nacio[i] == quien}
            cerrado.pop(d["hecho"], None)
            if not d["abre"]:
                cerrado[d["hecho"]] = d["nivel"]
        return max([retirado, *cerrado.values()])

    def fundidas(self):
        return any(o.op == "fusionar" for o, *_ in self.ordenes)

    def abierto_por_nombre(self, quien, doc, que, apoyos):
        """¿Lo abre, para quien mira, la última orden sobre un hecho en el que está hoy lo que dice esa fuente?"""
        ultima = {d["hecho"]: d for d in self.decidido.values() if d["hecho"] in apoyos.get((doc, que), ())}
        return any(d["nivel"] <= LLEGA.get(quien, 0) and abierto_hasta(self.propio(doc, que), d["hasta"]) for d in ultima.values())

    def lo_que_abre(self, r, de):
        """Lo menos cerrado de lo que sostiene ese hecho, con lo que alguien decidió de los que hoy son uno con él. Lo denegado no cuenta: por
        encima no hay nada, y abrirlo no abre lo que dice en secreto una fuente. Sin nada más, no abre ninguna. Lo decidido puede cambiar cuál es
        el menos cerrado, y aquí se cuenta de más: valen el de antes y el de después."""
        que = r["predicado_codigo"]
        suyos = [self.propio(doc, q) for (doc, q), ids in self.apoyos().items() if r["id"] in ids and self.fuentes[doc]["esta"]]
        suyos = [n for n in suyos if n[0] < RANGO["denegado"]]
        otros = [(d["nivel"], 0) for d in self.decidido.values() if d["que"] == que and d["hecho"] != r["id"] and d["nivel"] < RANGO["denegado"]
                 and not d["abre"] and d["de"] & de]
        return {junta(n, *otros) for mas in ([], otros) for n in menos_cerrado(suyos, mas)}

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
        hoy = junta(nivel, (cierre, 0))
        return f["esta"] and cierre != RETIRADO and (alcanza(quien, hoy) or self.abierto_por_nombre(quien, doc, que, apoyos) or (
            hoy[0] < RANGO["denegado"] and any(abierto_hasta(nivel, x["hasta"]) for x in self.vale(quien, doc, que, apoyos))))

    def contado(self, quien, doc, cosa, apoyos):
        return cosa in ("guarda", "va_a") and self.cierre(self.fuentes[doc]["de"], cosa) < RANGO["denegado"] and any(
            (doc, cosa) in x["contado"] for x in self.revelado.values() if x["persona"] == JUEGAN.get(quien, (None,))[0]
            and x["sesion"] <= JUEGAN[quien][1])

    def en_que_hecho(self):
        """(documento, qué hecho) -> aquel en el que está hoy lo que dice."""
        de = {f["id"]: doc for doc, f in self.fuentes.items() if f["esta"]}
        que = {r["id"]: r["predicado_codigo"] for r in nodos(self.w, M.AFIRMACION)}
        return {(de[a["document_id"]], que[a["afirmacion_id"]]): a["afirmacion_id"] for a in nodos(self.w, M.APOYO) if a["document_id"] in de}

    def tiene_que_verse(self, doc, que, hechos):
        """Lo cerrado que puede estar, como mucho, ese hecho por esa fuente: por lo que dice ella y por lo que se decidió de él y de los que hoy
        son uno con él, o de aquel en el que entró siendo una (`suelo`). None: no se sabe, o no se puede comparar y hay que clasificarlo."""
        hecho = hechos[doc, que]
        suyos = self.han_estado_con(hecho)
        if any(d["que"] == que for d in self.decidido.values()) and any(
                not f["esta"] or f["cierre"] is not None for f in map(self.fuentes.get, suyos)):
            self.no_se_sabe.add(hecho)                       # lo que alguien decidió y además se cerró, o se fue, con su documento
        if {que, hecho} & self.no_se_sabe:
            return None
        una = {DORA, EVA} if self.fundidas() else {self.fuentes[doc]["de"]}
        juntas = [f for (d, _), i in hechos.items() if i == hechos[doc, que] for f in [self.fuentes[d]]]
        suelos = [f["suelo"][que] for f in juntas if not any(d["que"] == que and f["de"] in d["de"] for d in self.decidido.values())]
        nivel = junta(self.propio(doc, que), *((n, 0) for n in [*(self.cierre(i, que, idos=True) for i in una), *suelos]))
        return nivel if not all(nivel) else None

    def han_estado_con(self, hecho):
        """Los documentos que han estado en él, y los que han estado en otro con alguno de esos."""
        suyos, antes = set(self.lo_han_dicho[hecho]), None
        while suyos != antes:
            antes, suyos = suyos, suyos.union(*(docs for docs in self.lo_han_dicho.values() if docs & suyos))
        return suyos

    # ------------------------------------------------------------- lo que se lee
    def leido(self):
        """(quién, por dónde, texto) de todo lo que se da."""
        hechos = [r["id"] for r in nodos(self.w, M.AFIRMACION, ambito_id=P1.ambito_id)]

        def mirar(b, ctx):
            for i in hechos:
                if ver_afirmacion(b, i, ctx).visible:
                    yield "ve", i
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
        for r in nodos(self.w, M.AFIRMACION):
            self.nacio.setdefault(r["id"], r["sujeto_id"])
        apoyos, hechos, leido = self.apoyos(), self.en_que_hecho(), self.leido()
        for (doc, que), i in hechos.items():
            self.lo_han_dicho.setdefault(i, set()).add(doc)
        for (doc, que), i in sorted(hechos.items()):
            nivel = self.tiene_que_verse(doc, que, hechos)
            for quien in (*JUEGAN, *LLEGA) if nivel is not None else ():
                assert not alcanza(quien, nivel) or (quien, "ve", i) in leido, f"{quien} no ve «{que}», cerrado de más, según {doc}: {self.dice}"
                self.cuenta["de más"] += alcanza(quien, nivel) and any(d["que"] == que for d in self.decidido.values())
                self.cuenta["se ve tras cerrarlo menos"] += nivel == (LLEGA.get(quien), 0) and any(
                    d["nivel"] > nivel[0] for d in self.decidido.values())
        for quien, por, texto in sorted(leido):
            for cosa, doc in re.findall(r"(guarda|va_a|papel|nota) según (doc\d+)", texto):
                abierto = all(self.abierto(quien, doc, que, apoyos) for que in DEPENDE[cosa])
                assert abierto or self.contado(quien, doc, cosa, apoyos), "{} {} «{}» de {}, que {}: {}".format(
                    quien, por, cosa, doc, "alguien cerró" if all(self.abierto(quien, doc, que, apoyos, 0) for que in DEPENDE[cosa])
                    else "no alcanza", self.dice)
                self.cuenta[f"{quien} {por} {'nota o papel' if cosa in ('nota', 'papel') else 'palabras'}"] += 1
                self.cuenta["solo contado"] += not abierto
        self.cuenta["oculto con la cita a la vista"] += sum(
            f["esta"] and f["nivel"] == NIVEL["partida"] and f["cierre"] is None and not self.abierto("juega", doc, "guarda", apoyos)
            for doc, f in self.fuentes.items())
        self.cuenta["cerrado sin nombrarlo"] += sum(self.fuentes[doc]["de"] not in d["suyo"] and self.abierto("juega", doc, d["que"], apoyos, 0)
                                                    for d in self.decidido.values() if not d["abre"]
                                                    for doc in self.fuentes if self.fuentes[doc]["de"] in d["de"])

    # ------------------------------------------------------------- pasos
    def llega(self, quien=None, *restringe, nivel=None):
        azar, doc = self.azar, f"doc{len(self.fuentes)}"
        nivel = nivel or ("partida" if restringe else azar.choice(["partida"] * 6 + ["director", "secreto"] * 2 + ["grupo", "personaje"]))
        suyo = {que: restringe[0] if restringe else azar.choice([None, None, "director", "director", "secreto", "secreto", "grupo", "personaje"])
                for que in ("guarda", "va_a")}
        # El motor solo propone lo que cierra.
        suyo = {que: n if n and n != nivel and cabe(NIVEL[nivel], NIVEL[n]) else None for que, n in suyo.items()}
        quien = quien or azar.choice([DORA, EVA])
        l = self.fuente(doc, quien, nivel, suyo)
        assert self.w.publish(*l.lote()).state != "rechazado"
        self.fuentes[doc] = dict(id=l.doc, de=quien, nivel=NIVEL[nivel], cierre=None, esta=True, siendo_una=self.fundidas(),
                                 suelo={"guarda": 0, "va_a": 0},
                                 restringe={q: NIVEL[n or "partida"] for q, n in suyo.items()})

    def llega_grupo(self, quien):
        self.llega(quien, nivel="grupo")

    def _uno(self, n):
        docs = [d for d, f in self.fuentes.items() if f["esta"] and f["cierre"] is None]
        return None if not docs else docs[n] if n is not None else self.azar.choice(docs)

    def hechos(self, que=None):
        return sorted((r for r in nodos(self.w, M.AFIRMACION, ambito_id=P1.ambito_id, estado="vigente") if r["sujeto_id"] in (DORA, EVA)
                       and que in (None, r["predicado_codigo"])), key=lambda r: r["id"])

    def revela(self, que=None):
        if not (hechos := self.hechos(que)):
            return
        r, persona, sesion = self.azar.choice(hechos), self.azar.choice(("Bruno", "Bruno", "Ana")), self.azar.choice((3, 7, 9))
        habia, hasta = {x["id"] for x in nodos(self.w, M.CONCESION)}, self.lo_que_abre(r, self._de_quienes(r))
        rev = revelacion(P1, [elemento("afirmacion", r["id"])], Destinatario(tipo="personaje", id=ent(persona)), sesion, concedida_por="p")
        self.ordena("revelar", [r["id"]], {"revelacion": rev.model_dump(mode="json")})
        for nueva in {x["id"] for x in nodos(self.w, M.CONCESION)} - habia:
            que = r["predicado_codigo"]
            suyos = {doc: self.propio(doc, que) for (doc, q), ids in self.apoyos().items()
                     if q == que and r["id"] in ids and self.fuentes[doc]["esta"]}
            self.revelado[nueva] = dict(persona=persona, sesion=sesion, hecho=r["id"], hasta=hasta,
                                        contado={(doc, que) for doc, n in suyos.items() if abierto_hasta(n, hasta)})

    def revoca(self):
        if self.revelado and self.ordena("revocar_revelacion", [i := self.azar.choice(sorted(self.revelado))]):
            del self.revelado[i]
            self.cuenta["revoca"] += 1

    def _de_quienes(self, r):
        return {DORA, EVA} if self.fundidas() else {r["sujeto_id"]}

    def abre_hecho(self, que=None):
        """Alguien abre un hecho que quien juega no alcanza. Solo ese: a la otra, si se separan, le toca lo de sus fuentes y lo suyo."""
        if not (cerrados := [r for r in self.hechos(que) if r["nivel"] != "partida"]):
            return
        r = self.azar.choice(cerrados)
        de = self._de_quienes(r)
        hasta = self.lo_que_abre(r, de)
        if self.ordena("cambiar_visibilidad", [r["id"]], {"nivel": "partida"}):
            if len(de) > 1:                                  # de lo que tenía cerrado la otra
                self.no_se_sabe.add(r["predicado_codigo"])
            self.decidido[self.ordenes[-1][0].correction_id] = dict(
                hecho=r["id"], que=r["predicado_codigo"], de=de, suyo=set(), nivel=0, abre=True, rebaja=False, hasta=hasta)
            self.cuenta["abre un hecho"] += 1

    def cierra_hecho(self, op=None, que=None, nivel=None):
        """Alguien cierra o retira un hecho, esté ya cerrado o no: vale para esa persona y para la que hoy es una con ella."""
        if not (hechos := self.hechos(que)):
            return
        r, op = self.azar.choice(hechos), op or self.azar.choice(("cambiar_visibilidad", "retractar"))
        que, de = r["predicado_codigo"], self._de_quienes(r)
        # Por encima de todas sus fuentes: si no, ponerle ese nivel sería abrirlo.
        tope = max(self.propio(doc, que)[0] for doc in self.fuentes)
        nivel = nivel or self.azar.choice([n for n, rango in RANGO.items() if rango > tope] or [None])
        if nivel is None and op == "cambiar_visibilidad":
            return
        suyo = {self.fuentes[doc]["de"] for (doc, q), ids in self.apoyos().items() if r["id"] in ids}
        hasta = self.lo_que_abre(r, de)
        if self.ordena(op, [r["id"]], {"nivel": nivel} if op == "cambiar_visibilidad" else {}):
            self.decidido[self.ordenes[-1][0].correction_id] = dict(
                hecho=r["id"], que=que, de=de, abre=False, hasta=hasta, suyo=suyo if len(suyo) == 1 else {DORA},
                rebaja=op == "cambiar_visibilidad" and self._mas_cerrado(r["nivel"], nivel),
                nivel=RANGO[nivel] if op == "cambiar_visibilidad" else RETIRADO)

    @staticmethod
    def _mas_cerrado(tenia, nivel):
        """Lo que está sin clasificar, por dos que no se comparan, lo está más que cualquiera menos lo denegado."""
        return nivel != "denegado" if tenia == "pendiente_clasificacion" else RANGO.get(tenia, 0) > RANGO[nivel]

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
        if not self.fundidas():                              # lo cerrado ya de las dos, o de cuando fueron una: no se cuenta cuánto se abre
            self.no_se_sabe |= {d["que"] for d in self.decidido.values() if self.cuantas or self.nacio[d["hecho"]] == EVA}
            self.cuantas += self.ordena("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})

    def deshace(self, op=None):
        """Cualquiera de las que siguen valiendo, no solo la última."""
        if suyas := [x for x in self.ordenes if op in (None, x[0].op)]:
            previa, *doc = suya = self.azar.choice(suyas)
            if self.ordena("deshacer", previa.target_ids, undo_of=previa.correction_id):
                self.cuenta["deshace una anterior"] += suya is not self.ordenes[-1]
                self.ordenes = [x for x in self.ordenes if x is not suya]
                if previa.op == "fusionar":                  # lo que entró en un hecho ya cerrado se separa cerrado
                    for f in self.fuentes.values():
                        for que in f["suelo"] if f["siendo_una"] else ():
                            f["suelo"][que] = max([f["suelo"][que], *(d["nivel"] for d in self.decidido.values()
                                                                      if d["que"] == que and f["de"] not in d["de"])])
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
        azar = ["llega"] * 4 + ["revela"] * 2 + ["cierra", "cierra_hecho", "cierra_hecho", "abre_hecho", "mueve", "funde", "deshace", "deshace"]
        azar += ["revoca"]
        for paso in [*guion, *((self.azar.choice(azar),) for _ in range(pasos))]:
            self.dice.append(paso)
            getattr(self, paso[0])(*paso[1:])
            self.comprobar()


def test_ningun_lector_lee_las_palabras_el_papel_ni_la_contradiccion_de_una_fuente_que_no_alcanza():
    cuenta: Counter = Counter()
    for semilla in range(30):
        Historia(semilla, cuenta).correr(GUIONES[semilla % len(GUIONES)], 7)
    # Que lo comprobado ocurre: se leen de todas las maneras, algo solo porque se contó, y hay fuentes que no se leen aunque se vea su cita.
    assert not {x for x in ("juega lee palabras", "juega lee nota o papel", "dirige lee nota o papel", "secretos alcance palabras",
                            "dirige alcance palabras", "solo contado", "oculto con la cita a la vista", "cerrado sin nombrarlo", "revoca",
                            "deshace una anterior", "abre un hecho", "se ve tras cerrarlo menos") if not cuenta[x]}, cuenta
    assert cuenta["de más"] >= 50, cuenta                    # que se vea lo que nadie cerró tanto, tras decidir alguien sobre él


@pytest.mark.parametrize("donde, que, roto, dice", [
    (fundidas, "cierres", lambda *_: [], "«(guarda|va_a|papel|nota)» de doc[0-9]+, que alguien cerró"),
    (lectura, "los_que_lee", lambda b, r, *_: apoyos_de(de_lectura(b), r), "lee «(guarda|va_a)» de doc[0-9]+, que no alcanza"),
    (lectura, "palabras_reveladas", lambda b, r, _: r["contenido"], "lee «(guarda|va_a)» de doc[0-9]+, que (no alcanza|alguien cerró)"),
    (lectura, "lo_dicho", lambda r, _: (r["evidencias"], r.get("rol_es") or r.get("nota_es")), "lee «(papel|nota)» de doc[0-9]+, que no alcanza"),
    (lectura, "esta_retirada", lambda b, r: r["estado"] in lectura._RETIRADAS, "«(guarda|va_a|papel|nota)» de doc[0-9]+, que alguien cerró"),
    (niveles, "abre", lambda hasta, origenes, real=niveles.abre: bool(hasta) and (
        bool({",", "_"} & set(hasta)) or real(hasta, origenes)),
     "«guarda» de doc[0-9]+, que no alcanza"),
    (fundidas, "_sustituye", lambda *_: False, "dirige no ve «guarda», cerrado de más, según doc[0-9]+"),
    (lectura, "estado_de", lambda b, r, real=lectura.estado_de: (e := real(b, r)).model_copy(
        update={"nivel": N.secreto} if e.nivel == N.denegado else {}), "juega[^«]* lee «guarda» de doc[0-9]+, que alguien cerró"),
    ], ids=["cierres", "palabras", "reveladas", "papeles", "retirado", "sin clasificar", "de más", "denegado"])
def test_la_propiedad_ve_cada_garantia_rota(monkeypatch, donde, que, roto, dice):
    """Calibración: sin una de las garantías, alguna historia tiene que leer ESO. Cualquier otro error se ve como lo que es."""
    monkeypatch.setattr(donde, que, roto)
    dichos = []
    for semilla in range(30):
        try:
            Historia(semilla, Counter()).correr(GUIONES[semilla % len(GUIONES)], 4)
        except AssertionError as e:
            dichos.append(str(e))
            if re.search(dice, dichos[-1].split("\n")[0]):
                return
    pytest.fail(f"no lo ve: {[x[:200] for x in dichos]}")
