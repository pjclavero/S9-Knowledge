"""Nada que una persona ocultó vuelve a verse, salvo que una orden humana posterior lo nombre a él; y nada más se esconde.

Secuencias al azar (semillas fijas, en memoria) de versiones de un documento, bajas y regresos, órdenes de visibilidad sobre
cualquier pieza, decisiones en bloque, órdenes deshechas y cambios de partida. Casi todas empiezan con un guion que lleva a lo que
el azar casi nunca encuentra (`GUIONES`): ocultar, retocar o borrar lo ocultado con texto nuevo al lado, ver que espera y decidirlo
de una vez; u ocultar, publicar otra versión y deshacer. El oráculo no sabe nada de `ocultacion`: cada
palabra lleva el sitio en que se escribió por primera vez (su linaje), también si la frase se retoca, se parte, se junta o se
reescribe entera, y lo oculto se calcula solo con el registro de órdenes, sin las deshechas. En cada paso:

- no se lee nada que comparta con lo ocultado una palabra que solo está ahí, o seis seguidas;
- lo demás que viene de lo ocultado (retocado sin su marca, un trozo, o reescrito SIN NINGUNA palabra común, que nadie puede
  reconocer) no se lee si llegó después y nadie ha decidido aún qué es: ahí lo que protege es que el texto nuevo ESPERE;
- lo nuevo espera mientras falte algo de lo ocultado y nadie haya respondido;
- lo que nunca se ocultó y no ha cambiado sigue a la vista; salvo si llega en un fragmento que no es, palabra por palabra, uno de los que
  se leían y que dice algo de lo que cerró una orden que sigue en pie, o que está avisado (`siguen`);
- ninguna cita se lee mientras su fragmento siga cerrado por una orden que lo cerró a él (`cerrados`);
- al deshacer una ocultación, lo que ella cerró vuelve a verse o queda avisado;
- lo que una persona abrió expresamente después de una orden sigue abierto cuando esa orden se deshace;
- lo que es reservado por sí mismo (el motor lo propone, o sale de una región visual con nivel) no se lee aunque lo que lo tapaba
  se abra, salvo que alguien lo abra por su nombre (`propia`);
- lo que una fusión con alguien reservado cerró no se lee aunque se deshaga lo que además lo tapaba cuando se fundió (`fundir`);
  tampoco lo que dejó unido a algo que alguien había cerrado por su nombre. Si a lo que se le unió no lo cerró nadie, y solo es
  reservado de quién hablaba, el hecho se lee porque lo dice por sí solo el cuaderno: con las citas del cuaderno y ninguna de la otra.

Abrir una cita nombra su texto: no lo demás que se ocultó con su fragmento o con el documento. Un fallo dice la semilla y la
historia. Más semillas a mano: `python test_escritor_ocultacion_propiedad.py DESDE HASTA [PASOS]`."""
from __future__ import annotations

import json
import random
import re
import sys
from collections import Counter

import pytest

from escritor_fabrica import P1, P2, V, Lote
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction
from s9k_integracion.escritor import citas, modelo as M, niveles
from s9k_integracion.escritor.contexto import Contexto, NoAplicable, ref_de
from s9k_integracion.escritor.lectura import ver_afirmacion, visible
from s9k_integracion.escritor.lote import PlanificadorLote
from s9k_integracion.escritor.ocultacion import Herencia, Seguimiento
from s9k_integracion.escritor.recalculo import Recalculo
from test_escritor import T0, jugador, leer, nodos
from test_escritor_ambito import _escritor_en_memoria, mover

FIRMA = dict(autor="d", motivo="m")
COMUNES = ("Dora guarda siempre aquella llave vieja bajo el altar de la ermita y canta por la noche en el puerto mientras su hermana "
           "cose redes junto a la lumbre porque estaba sola cuando llegaron los barcos desde otra orilla con sal pan vino aceite").split()
ABIERTO, CERRADOS = "partida", ("director", "secreto")
#: Con qué se oculta. Los dos últimos no se pueden comparar con los otros: juntos, nadie lo ve hasta que se clasifique.
OCULTAN = (*CERRADOS, "grupo", "personaje")
MOTOR = {"origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}
CLASES = ("documento", "fragmento", "cita", "afirmacion", "nombre")
PASOS = {"version": 5, "documento": .5, "fragmento": 1.4, "cita": 2.2, "afirmacion": .7, "nombre": .5, "bloque": 1.3, "deshacer": 1.8,
         "baja": .6, "mover": .6}
#: Cómo empieza cada semilla. Cinco seguidas (una tanda) las recorren todas.
GUIONES = ("guion_espera", "guion_deshacer", "guion_espera", None, "guion_espera")
#: Lo que cada tanda tiene que haber hecho de verdad para que su verde diga algo.
MINIMOS = {**{f"{c} {q}": 1 for c in CLASES for q in ("cierra", "abre")}, "bloque": 1, "deshacer cierra": 1, "deshacer abre": 1,
           "versión con algo oculto": 5, "textos a la vista": 200, "textos ocultos": 50, "sigue a la vista": 40, "espera": 3, "reservado": 20,
           "reservado reabierto": 2, "región": 1, "restricción propia": 1, "propia": 1, "baja": 1, "mover": 1,
           "fundir": 2, "fundir editar": 1, "fundir separar": 1, "fundir cerrada": 1, "fundir abierta": 1}
#: Pasos con su propio azar: no cambian el resto de la historia.
APARTE = ("propia", "fundir")


class GuionRoto(Exception):
    """La historia no ha llegado a donde tenía que llegar: no dice nada de la propiedad, y un sabotaje no vale por esto."""


def dentro(corto, largo):
    return any(largo[i:i + len(corto)] == corto for i in range(len(largo) - len(corto) + 1))


def palabras(ts):
    return tuple(p for p, _ in ts)


class Historia:
    """Una palabra es (texto, sitio); una frase, (palabras, si se cita); una versión, fragmentos con sus frases."""

    def __init__(self, semilla, cuenta=None):
        self.esc, self.azar, self.semilla, self.historia = _escritor_en_memoria(), random.Random(semilla), semilla, []
        self.cuenta = Counter() if cuenta is None else cuenta
        self.aparte = random.Random(f"propio {semilla}")     # lo reservado por sí mismo no cambia el resto de la historia
        self.fusiones = random.Random(f"fundir {semilla}")
        self.fundidas: dict[str, str] = {}                   # hecho que no puede leerse -> qué se rompió si se lee
        self.compartidas: set[str] = set()                   # hechos del cuaderno que además dice alguien reservado
        self.de_reservados: set[str] = set()                 # cómo se llamaban los reservados que se han fundido
        self.reservado: dict[str, str | None] = {}           # texto o marca -> qué nivel propio tiene lo que sale de ahí
        self.siempre = False
        self.sueltas: list[tuple[int, str, str]] = []        # (orden, texto, id) de lo reservado que alguien ha abierto
        self.doc, self.rev, self.n, self.sitios, self.marcas, self.ambito = derive_id("doc", V, "cuaderno"), 0, 0, 0, 0, P1
        self.unicas: set[str] = set()                        # palabras que solo lleva una frase
        self.apodos = ["Sombra Gris", "Viejo Roble"]
        self.dicho: dict[str, tuple] = {}                    # pieza publicada -> sus palabras
        self.version_de: dict[str, int] = {}
        self.primera: dict[tuple[str, tuple], int] = {}      # (clase, texto) -> cuándo se publicó por primera vez
        self.ordenes: list[dict] = []
        self.borradas: list[tuple] = []
        self.fragmento_de: dict[str, str] = {}               # cita -> su fragmento
        self.dibujos: dict[str, tuple[str, ...]] = {}        # fragmento -> los que lleva, aparte de su texto
        self.fragmentos = [[self.frase()], [self.frase(), self.frase(citada=False)],
                           [self.frase(citada=i % 3 == 0) for i in range(4)] + [self.frase(largo=25, citada=False)], [self.frase()]]
        self.publicar()

    # ------------------------------------------------------------- el texto
    def palabra(self, texto):
        self.sitios += 1
        return texto, self.sitios

    def marca(self):
        self.marcas += 1
        m = self.azar.choice(["marca{}", "K{}"]).format(self.marcas)       # también cortas: solo las distingue la cifra
        self.unicas.add(m)
        return m

    def frase(self, citada=None, largo=None):
        a = self.azar
        ps = a.choices(COMUNES, k=largo or a.randint(3, 9))
        for m in [self.marca() for _ in range(a.randint(1, 2))]:
            ps.insert(a.randint(0, len(ps)), m)
        if a.random() < .25:
            ps.insert(a.randint(0, len(ps)), a.choice(self.apodos))
        return tuple(self.palabra(p) for x in ps for p in x.split()), a.random() < .8 if citada is None else citada

    def retocar(self, f, como=None):
        """Cambia una palabra, la que la distingue, casi todas o todas. El sitio de cada una sigue siendo el suyo."""
        a, (ts, citada) = self.azar, f
        como = como or a.choice(["una", "una", "marca", "casi", "todas"])
        cambian = {"una": {a.randrange(len(ts))}, "marca": {i for i, (p, _) in enumerate(ts) if p in self.unicas},
                   "casi": set(range(len(ts))) - {a.randrange(len(ts))},
                   "menos_marca": {i for i, (p, _) in enumerate(ts) if p not in self.unicas}, "todas": set(range(len(ts)))}[como]
        nueva = self.marca() if a.random() < .5 else None
        res = [((nueva if nueva and i == min(cambian) else a.choice(COMUNES)) if i in cambian else p, s) for i, (p, s) in enumerate(ts)]
        return tuple(res), citada

    def editar(self):
        a, fs = self.azar, self.fragmentos
        i = a.randrange(len(fs))
        j = a.randrange(len(fs[i]))
        que = a.choice(["retocar", "retocar", "mover", "partir", "partir_frase", "juntar", "borrar", "volver", "volver", "anadir"])
        if que == "retocar":
            fs[i][j] = self.retocar(fs[i][j])
        elif que == "mover":
            fs.insert(a.randrange(len(fs)), fs.pop(i))
        elif que == "partir" and len(fs[i]) > 1:
            fs[i:i + 1] = [fs[i][:1], fs[i][1:]]
        elif que == "partir_frase" and len(fs[i][j][0]) > 3:
            ts, citada = fs[i][j]
            k = a.randint(1, len(ts) - 1)
            fs[i:i + 1] = [[*fs[i][:j], (ts[:k], citada)], [(ts[k:], citada), *fs[i][j + 1:]]]
        elif que == "juntar" and i + 1 < len(fs):
            fs[i:i + 2] = [fs[i] + fs[i + 1]]
        elif que == "borrar" and len(fs) > 1:
            self.borradas += fs.pop(i)
        elif que == "volver" and self.borradas:
            f = self.borradas.pop(a.randrange(len(self.borradas)))
            a.choice(fs).append(f if a.random() < .5 else self.retocar(f))
        elif que == "anadir":
            fs.insert(a.randint(0, len(fs)), [self.frase()])

    # ------------------------------------------------------------- pasos
    def publicar(self):
        self.rev += 1
        self.n += 1
        ambito, nivel = (P1, ABIERTO) if self.rev == 1 else self.esc.ambito_y_nivel(V, self.doc)
        l = Lote(f"v{self.rev}", ambito=ambito, nivel=getattr(nivel, "value", nivel), doc="cuaderno", revision=self.rev)
        citas, ya = {}, {t for ts in self.dicho.values() for t in ts}
        propio = getattr(nivel, "value", nivel) == ABIERTO and self.rev > 1
        planos = {}
        for frases in self.fragmentos:
            entero = tuple(t for ts, _ in frases for t in ts)
            l.frase(" ".join(palabras(entero)), citada=False)
            fragmento = l.frases[-1]["id"]
            self.anota("fragmento", fragmento, entero)
            ini = 0
            for i, (ts, citada) in enumerate(frases):        # cada frase y, a veces, su primera mitad y ella con la siguiente
                a = self.azar
                textos = {ts, *([ts[:-(-len(ts) // 2)]] if a.random() < .2 else []),
                          *([ts + frases[i + 1][0]] if i + 1 < len(frases) and a.random() < .3 else [])} if citada else ()
                for t in sorted(textos):
                    texto = " ".join(palabras(t))
                    e = derive_id("evd", V, fragmento, str(ini), texto)
                    l.evs[e], l.tramos[e], citas[e] = len(l.frases) - 1, (ini, ini + len(texto)), t
                    self.anota("cita", e, t)
                    self.fragmento_de[e] = fragmento
                ini += len(" ".join(palabras(ts))) + 1
            citado = any(x in citas for x, n in l.evs.items() if n == len(l.frases) - 1)
            for m in dict.fromkeys(p for p, _ in entero if p in self.unicas) if propio and citado else ():
                if (suyo := self.suyo(m, .1)) is not None:
                    planos[l.region(f"plano-{m} puerta-{m} falsa-{m} muro-{m}", suyo)] = m
                    self.dibujos[fragmento] = (*self.dibujos.get(fragmento, ()), m)
        suyas = {x: [e for e, t in citas.items() if dentro(tuple(x.split()), palabras(t))][:1] for x in self.apodos}
        if citas:
            d = l.entidad("Dora", *citas, alias=[(x, es) for x, es in suyas.items() if es])
        for e, t in citas.items():
            l.afirma(d, "cuenta", " ".join(palabras(t)), e, clave=f"{self.rev}-{e}")
            self.primera.setdefault(("afirmacion", palabras(t)), self.n)
            if propio and (suyo := self.suyo(texto := " ".join(palabras(t)), .3)) is not None:
                l.afirma(d, "sospecha", texto, e, clave=f"{self.rev}-sospecha-{e}", restriccion_propuesta={**MOTOR, "nivel": suyo})
                self.cuenta["restricción propia"] += 1
        self.cuenta["región"] += len(planos)
        for e, m in planos.items():
            l.afirma(d, "dibuja", m, e, clave=f"{self.rev}-{e}")
        self.nuevas = {i for i in [*citas, *(f["id"] for f in l.frases)] if set(self.dicho[i]) - ya}
        self.historia.append((f"versión {self.rev}", [" / ".join(" ".join(palabras(ts)) + ("" if c else " (sin citar)") for ts, c in f)
                                                      for f in self.fragmentos]))
        lote, chunks = l.lote()
        if self.azar.random() < .5:                          # de una vez, o como el worker: cada fragmento con el texto de todos
            partes = [(lote, chunks)]
        else:
            partes = [(self.parte(lote, i), {i: c}) for i, c in chunks.items()]
        for lote, suyos in partes:
            r = self.esc.publish(lote, suyos, version=chunks)
            self.llega(r.state != "rechazado", f"no se publica: {r.rejected}")

    def suyo(self, clave, cuanto):
        """El nivel propio de lo que sale de ese texto, o None. Siempre el mismo."""
        if clave not in self.reservado:
            self.reservado[clave] = self.aparte.choice(CERRADOS) if self.siempre or self.aparte.random() < cuanto else None
        return self.reservado[clave]

    def anota(self, clase, ident, ts):
        self.dicho[ident], self.version_de[ident] = ts, self.rev
        self.primera.setdefault((clase, palabras(ts)), self.n)

    @staticmethod
    def parte(lote, chunk):
        evs = [e for e in lote.evidences if e.chunk_id == chunk]
        ids = {e.evidence_id for e in evs}
        return lote.model_copy(update={
            "batch_id": derive_id("bat", V, lote.batch_id, chunk), "chunk_ids_processed": [chunk], "evidences": evs,
            "claims": [c for c in lote.claims if set(c.evidence_ids) <= ids],
            "entities": [e.model_copy(update={"evidence_ids": [i for i in e.evidence_ids if i in ids],
                                              "aliases": [a for a in e.aliases if set(a.evidence_ids) <= ids]})
                         for e in lote.entities if ids],
            "metrics": lote.metrics.model_copy(update={"chunks_received": 1, "chunks_processed": 1})})

    def version(self, editar=True):
        antes = self.a_la_vista()
        for _ in range(self.azar.randint(1, 3) if editar else 0):
            self.editar()
        self.publicar()
        self.siguen(antes, "al publicar")
        ocultas, respuestas, _, cerrado = self.oculto()
        self.cuenta["versión con algo oculto"] += bool(ocultas or cerrado)
        entero = tuple(t for f in self.fragmentos for ts, _ in f for t in ts)
        if any(o["clase"] != "nombre" and o["queda"] == set(o["dice"]) and not dentro(palabras(o["dice"]), palabras(entero))
               and not any(r > o["n"] for r in respuestas) for o in ocultas):
            vistas = {i for c, i in self.se_lee() if c in ("cita", "fragmento")}
            self.exige(not (mal := self.nuevas & vistas), f"falta algo de lo ocultado y lo nuevo no espera: {mal}")
            self.cuenta["espera"] += len(self.nuevas)

    def corrige(self, op, objetivo, **kw):
        self.n += 1
        r = self.esc.apply_correction(Correction(
            schema_version="1.2.0", correction_id=derive_id("cor", V, str(self.n)), vault_id=V, op=op, target_ids=[objetivo],
            reason_es="p", author="d", created_at=T0, **kw))
        self.historia.append((op, objetivo, kw, r.state.value, [x.message_es for x in r.rejected]))
        return r.state == "publicado"

    def ordenar(self, clase, objetivo=None):
        """Sobre una pieza al azar; `objetivo`: ocultar esa."""
        a, payload = self.azar, {}
        vivas = {"cita": M.EVIDENCIA, "fragmento": M.FRAGMENTO, "afirmacion": M.AFIRMACION, "nombre": M.NOMBRE}
        rs = sorted((r for r in nodos(self.esc, vivas[clase]) if r["estado"] in ("vigente", "reemplazada") and self.del_cuaderno(r) and
                     (clase != "nombre" or r["texto"] in self.apodos) and not self.es_reservado(r)),
                    key=lambda r: r["id"]) if clase in vivas else [None]
        if not rs:
            return
        cerradas = [r for r in rs if r is not None and r["nivel"] != ABIERTO]
        abre = objetivo is None and a.random() < .45
        r = a.choice(cerradas if abre and cerradas else rs) if objetivo is None else next(r for r in rs if r["id"] == objetivo)
        objetivo, dice, dentro_de = *((self.doc, ()) if r is None else (r["id"], self.dicho.get(r["id"], ()))), None
        if clase == "cita":
            dentro_de = self.dicho[self.fragmento_de[objetivo]]
        elif clase == "afirmacion":
            cita = min(x["evidencia_id"] for x in nodos(self.esc, M.APOYO, afirmacion_id=r["id"]) if x["evidencia_id"] in self.dicho)
            dice, dentro_de = self.dicho[cita], self.dicho[self.fragmento_de[cita]]
        elif clase == "nombre":
            ref = ref_de(r)
            objetivo, dice = ref.id, tuple((p, None) for p in r["texto"].split())
            payload = {"ambito_id": r["ambito_id"], "elementos": [ref.model_dump(mode="json")]}
        antes, nivel = self.a_la_vista(), ABIERTO if abre else a.choice(CERRADOS)
        solo_lo_suyo = clase == "afirmacion" and self.se_sostiene_sola(objetivo)
        nivel = nivel if abre else self.aparte.choice(OCULTAN)
        if not self.corrige("cambiar_visibilidad", objetivo, payload={"nivel": nivel, **payload}):
            return
        self.ordenes.append(dict(n=self.n, clase=clase, id=objetivo, cierra=not abre, dice=dice, rev=self.version_de.get(objetivo, self.rev),
                                 antes={palabras(self.dicho[i]) for i in antes}, hito=len(self.historia), dentro_de=dentro_de,
                                 tapa=set(self.fragmento_de.values()) if clase == "documento" and not abre else set()))
        self.cuenta[f"{clase} {'abre' if abre else 'cierra'}"] += 1
        if abre:                                             # por su nombre: manda sobre lo que la fusión le hizo
            self.fundidas.pop(objetivo, None)
            # Abrir el hecho no abre la cita de Eva. Salvo que no lo sostuviera ya nada abierto: entonces abre lo menos cerrado, y puede ser esa.
            if not solo_lo_suyo:
                self.compartidas.discard(objetivo)
        if clase in ("afirmacion", "nombre") or abre or (clase != "documento" and self.version_de[objetivo] == self.rev):
            self.siguen(antes, "con esa orden")

    def se_sostiene_sola(self, hecho):
        """¿Tiene alguna cita del cuaderno abierta, y no se le ha unido nada que alguien cerrara (que lo cierra entero)?"""
        suyas = {x["evidencia_id"] for x in nodos(self.esc, M.APOYO, afirmacion_id=hecho)} & self.dicho.keys()
        return hecho not in self.fundidas and any(e["nivel"] == ABIERTO for e in nodos(self.esc, M.EVIDENCIA) if e["id"] in suyas)

    def bloque(self, nivel=None):
        """No nombra nada: no cambia lo que está oculto. Pero responde a si lo nuevo podía ser lo ocultado."""
        antes, tapados, esperaban = self.a_la_vista(), self.tapados(), self.esperan()
        nivel = nivel or self.azar.choice([ABIERTO, ABIERTO, "secreto"])
        if self.corrige("cambiar_visibilidad", self.doc,
                        payload={"nivel": nivel, "por_decidir": True}):
            self.ordenes.append(dict(n=self.n, clase="bloque", id=self.doc, cierra=False, dice=(), rev=self.rev, antes=set(), hito=0,
                                     tapa=esperaban - self.esperan() if nivel != ABIERTO else set()))
            self.cuenta["bloque"] += 1
            self.cuenta["reservado reabierto"] += len(tapados - self.tapados())
            self.siguen(antes, "al decidir de una vez")

    def deshacer(self, la_ultima=False):
        vivas = [o for o in self.ordenes if not o.get("deshecha")]
        if not vivas:
            return
        o = vivas[-1] if la_ultima or self.azar.random() < .6 else self.azar.choice(vivas)
        antes, tapados, estaban = self.a_la_vista(), self.tapados(), self.como_esta()
        expresas = {x["id"] for x in vivas if not x["cierra"] and x["n"] > o["n"] and x["clase"] in ("cita", "afirmacion")} | {
            i for n, _, i in self.sueltas if n > o["n"]}
        abiertas = self.abiertas(expresas)
        if not self.corrige("deshacer", self.doc, payload={}, undo_of=derive_id("cor", V, str(o["n"]))):
            return
        self.exige(not (mal := abiertas - self.abiertas(expresas)), f"deshacer cierra lo que alguien abrió expresamente después: {mal}")
        o["deshecha"] = True
        self.cuenta["deshacer cierra" if o["cierra"] else "deshacer abre"] += 1
        self.cuenta["reservado reabierto"] += len(tapados - self.tapados())
        esperan = self.avisadas()
        jamas = {s for x in self.ordenes for _, s in x["dice"]} | {p for x in self.ordenes for p in palabras(x["dice"])}
        if not any(x["clase"] == "documento" for x in self.ordenes):
            ahora = self.a_la_vista()
            mal = {i for i in antes - ahora - esperan if not {x for t in self.dicho[i] for x in t} & jamas}
            mal -= self.dicen_lo_cerrado(mal)
            quedan = self.como_esta() if mal else {}
            self.exige(not mal, f"deshacer cierra sin avisar lo que nadie ocultó: {mal}" + "".join(
                f"\n    {i}\n      antes: {estaban[i]}\n      ahora: {quedan[i]}" for i in sorted(mal)))
        # Desde ella solo se han publicado versiones: lo que se veía antes vuelve a verse, o alguien sabe que no.
        if o["cierra"] and all(x[0].startswith("versión") or x[-2:-1] == ("rechazado",) for x in self.historia[o["hito"]:-1]):
            faltan = {i for i in self.de_ahora() - self.a_la_vista() - esperan if palabras(self.dicho[i]) in o["antes"]}
            faltan -= self.dicen_lo_cerrado(faltan)
            self.exige(not faltan, f"se deshizo lo que las ocultó y siguen cerradas sin aviso: {faltan}")

    def como_esta(self):
        """De cada cita de la última versión, lo que decide si se ve: ella, su fragmento, las iguales de antes y los hechos que la citan."""
        def de(r):
            return {k: r[k] for k in ("id", "nivel", "niveles_origen", "nivel_humano", "nivel_propio", "en_bloque", "ya_visible", "hereda_de",
                                      "cautela_de", "decidido_de", "decidido_cautela", "estado", "unida_a") if r.get(k)}
        citas, hechos = nodos(self.esc, M.EVIDENCIA), {r["id"]: r for r in nodos(self.esc, M.AFIRMACION)}
        fragmentos, apoyos = {r["id"]: r for r in nodos(self.esc, M.FRAGMENTO)}, nodos(self.esc, M.APOYO)
        return {e["id"]: [de(x) for x in (e, fragmentos[e["chunk_id"]], *(o for o in citas if o["cita"] == e["cita"] and o is not e),
                                          *(hechos[a["afirmacion_id"]] for a in apoyos if a["evidencia_id"] == e["id"]))]
                for e in citas if self.version_de.get(e["id"]) == self.rev}

    def abiertas(self, ids):
        return {r["id"] for e in (M.EVIDENCIA, M.AFIRMACION) for r in nodos(self.esc, e) if r["id"] in ids and r["nivel"] == ABIERTO}

    def del_cuaderno(self, r):
        """Lo que publica `fundir` va en otros documentos: no es parte de la historia del texto."""
        if "predicado_codigo" in r:
            return any(a["evidencia_id"] in self.dicho for a in nodos(self.esc, M.APOYO, afirmacion_id=r["id"]))
        return r.get("document_id", self.doc) == self.doc

    def tapados(self):
        """Lo reservado por sí mismo cuyo fragmento está además cerrado."""
        cerrados = {f["id"] for f in nodos(self.esc, M.FRAGMENTO) if f["nivel"] != ABIERTO}
        citas = {e["id"]: e for e in nodos(self.esc, M.EVIDENCIA) if e["chunk_id"] in cerrados}
        hechos = {r["id"] for r in nodos(self.esc, M.AFIRMACION) if self.es_reservado(r)}
        return {i for i, e in citas.items() if self.es_reservado(e)} | {
            a["afirmacion_id"] for a in nodos(self.esc, M.APOYO) if a["evidencia_id"] in citas and a["afirmacion_id"] in hechos}

    @staticmethod
    def es_reservado(r):
        return bool(r.get("region_id")) or r.get("predicado_codigo") in ("sospecha", "dibuja")

    @staticmethod
    def texto_reservado(r):
        return r["cita"] if "cita" in r else json.loads(r["contenido"])["object_value"]["original_text"]

    def propia(self):
        """Alguien abre por su nombre algo reservado por sí mismo, o deshace la última vez que lo hizo."""
        if self.sueltas and self.aparte.random() < .5:
            if self.corrige("deshacer", self.doc, payload={}, undo_of=derive_id("cor", V, str(self.sueltas[-1][0]))):
                self.sueltas.pop()
        else:
            rs = sorted((r for e in (M.EVIDENCIA, M.AFIRMACION) for r in nodos(self.esc, e) if self.es_reservado(r) and
                         r["estado"] in ("vigente", "reemplazada") and r.get("predicado_codigo") != "dibuja"), key=lambda r: r["id"])
            if rs and self.corrige("cambiar_visibilidad", (r := self.aparte.choice(rs))["id"], payload={"nivel": ABIERTO}):
                self.sueltas.append((self.n, self.texto_reservado(r), r["id"]))
                self.cuenta["propia"] += 1
        self.comprobar()

    def fundir(self):
        """Alguien reservado, de otro documento que dice lo mismo que uno de los hechos de Dora y algo más, resulta ser ella. Una
        persona le ha atribuido además algo que su fuente decía de Dora, editándolo o separándola de ella.
        Cuando se funden, lo uno y lo otro están tapados por una orden que después se deshace."""
        a = self.fusiones
        rs = sorted((r for r in nodos(self.esc, M.AFIRMACION) if r["predicado_codigo"] == "cuenta" and r["estado"] == "vigente" and
                     r["nivel"] == ABIERTO and not r["nivel_humano"] and r["ambito_id"] == self.ambito.ambito_id and
                     self.del_cuaderno(r)), key=lambda r: r["id"])
        if not rs:
            return
        hecho, self.n = a.choice(rs), self.n + 1
        nombre = f"Eva{self.n}"
        l = Lote(f"libreta-{self.n}", ambito=self.ambito, nivel=ABIERTO, doc=f"libreta-{self.n}")
        e = l.frase(f"{nombre} cuenta y calla")
        eva = l.entidad(nombre, e)
        mismo, otro = l.afirma(eva, "cuenta", self.texto_reservado(hecho), e), l.afirma(eva, "calla", nombre, e)
        dora, como = hecho["sujeto_id"], ("editar", "separar")[self.cuenta["fundir"] % 2]
        suyo = l.afirma(l.referir(dora), "saluda", nombre, l.frase(f"Dora saluda, a su modo, a {nombre}"))
        self.historia.append(("publica", nombre, mismo, otro, suyo, como))
        r = self.esc.publish(*l.lote())
        self.llega(r.state == "publicado", f"no se publica: {r.rejected}")

        def orden(op, objetivo, **kw):
            self.llega(self.corrige(op, objetivo, **kw), "no se puede fundir como dice el guion")
            return derive_id("cor", V, str(self.n))
        reservadas = [eva]
        if como == "editar":
            orden("editar", suyo, payload={"cambios": {"subject_id": eva}})
        else:
            otra = orden("separar", dora, payload={"nombre": f"{nombre} la otra", "tipo": {"code": "persona", "label_es": "persona"},
                                                   "afirmaciones": [suyo]})
            reservadas.append(derive_id("ent", V, "separada", otra))
        for i in reservadas:
            orden("cambiar_visibilidad", i, payload={"nivel": a.choice(CERRADOS)})
        if a.random() < .7:
            orden("cambiar_visibilidad", otro, payload={"nivel": ABIERTO})
        if cerrada := a.random() < .5:
            orden("cambiar_visibilidad", mismo, payload={"nivel": a.choice(CERRADOS)})
        tapan = [orden("cambiar_visibilidad", i, payload={"nivel": "secreto"}) for i in a.sample([hecho["id"], l.doc], 2)]
        for i in reservadas:
            orden("fusionar", i, payload={"superviviente": dora, "revela_identidad": True})
        self.llega(any(r["id"] == mismo and r.get("unida_a") == hecho["id"] for r in nodos(self.esc, M.AFIRMACION)), "no se han unido")
        for i in tapan[::-1]:
            orden("deshacer", self.doc, payload={}, undo_of=i)
        self.fundidas |= {otro: "se abre lo que una fusión había cerrado", suyo: "se abre lo que una persona atribuyó a alguien reservado"}
        if cerrada:
            self.fundidas[hecho["id"]] = "se abre lo que se unió a algo que alguien cerró"
        else:
            self.compartidas.add(hecho["id"])
        self.de_reservados.add(nombre)
        self.cuenta.update(["fundir", f"fundir {como}", f"fundir {'cerrada' if cerrada else 'abierta'}"])
        self.comprobar()

    def baja(self):
        self.historia.append(("baja",))
        self.cuenta["baja"] += 1
        self.esc.retirar_fuente(V, self.doc, **FIRMA)
        self.comprobar()
        if self.azar.random() < .5:
            self.historia.append(("vuelve igual",))
            self.esc.reponer_fuente(V, self.doc, **FIRMA)
        else:
            self.historia.append(("vuelve con otra versión",))
            self.esc.admitir_version(V, self.doc, self.rev + 1, **FIRMA)
            self.version()

    def mover(self):
        destino = P2 if self.ambito is P1 else P1
        l = Lote("cualquiera", doc="cuaderno")
        try:
            mover(self.esc, l, destino)
        except NoAplicable as e:
            self.historia.append(("mover", "no", e.mensaje_es))
            return
        self.ambito = destino
        self.cuenta["mover"] += 1
        self.historia.append(("mover", "P2" if destino is P2 else "P1"))

    # ------------------------------------------------------------- guiones
    def ocultar_una(self, clase):
        """Oculta el fragmento de una frase citada, o su cita. Devuelve dónde está."""
        i, j = self.azar.choice([(i, j) for i, f in enumerate(self.fragmentos) for j, (_, citada) in enumerate(f) if citada])
        dice = self.fragmentos[i][j][0] if clase == "cita" else tuple(t for ts, _ in self.fragmentos[i] for t in ts)
        prefijo = {"cita": "evd", "fragmento": "chk"}[clase]
        antes = len(self.ordenes)
        self.ordenar(clase, min(x for x, ts in self.dicho.items() if ts == dice and self.version_de[x] == self.rev and x.startswith(prefijo)))
        self.llega(len(self.ordenes) > antes, "no se puede ocultar lo recién publicado")
        self.comprobar()
        return i, j

    def nueva(self):
        """Una frase que no comparte ni una palabra con nada, en su propio fragmento."""
        f = tuple(self.palabra(self.marca()) for _ in range(self.azar.randint(4, 8))), True
        self.fragmentos.insert(self.azar.randint(0, len(self.fragmentos)), [f])
        return f[0]

    def guion_espera(self):
        a, clase = self.azar, self.azar.choice(["fragmento", "cita"])
        i, j = self.ocultar_una(clase)
        f, como = self.fragmentos[i], a.choice(["una", "marca", "casi", "menos_marca", "menos_marca", "todas", "borrar"])
        if como == "borrar":
            self.borradas.append(f.pop(j))
            if not f:
                self.fragmentos.pop(i)
        else:
            otra = f[j]
            while palabras(otra[0]) == palabras(f[j][0]):
                otra = self.retocar(f[j], como)
            f[j] = otra
        nuevas = []
        for _ in range(a.randint(1, 2)):                     # mientras nadie conteste, también lo de la versión siguiente
            nuevas.append(self.nueva())
            contadas = self.cuenta["espera"]
            self.version(editar=False)
            self.llega(self.cuenta["espera"] > contadas, "el guion no ha llegado a que algo espere")
            avisados = {x for n in nodos(self.esc, M.AVISO, clase="por_decidir", estado="pendiente") for x in n["elementos"]}
            callados = {x for x in self.nuevas if x.startswith("chk")} - avisados
            self.exige(not callados, f"lo nuevo está cerrado y nadie lo sabe: {callados}")
            self.comprobar()
        contadas = self.cuenta["bloque"]
        self.bloque(ABIERTO)
        self.llega(self.cuenta["bloque"] > contadas, "lo que espera no se puede decidir de una vez")
        faltan = {x for x in self.de_ahora() if self.dicho[x] in nuevas} - self.a_la_vista()
        self.exige(not faltan, f"se ha abierto de una vez y lo que no dice nada de lo ocultado sigue cerrado: {faltan}")
        self.comprobar()

    def guion_deshacer(self):
        """Lo ocultado sigue igual en la versión siguiente, y hereda sin aviso; al deshacer tiene que volver a verse todo, menos lo
        que nació entretanto reservado por sí mismo."""
        self.siempre = True
        self.ocultar_una("fragmento")
        self.nueva()
        self.version(editar=False)
        self.comprobar()
        contadas = self.cuenta["deshacer cierra"]
        self.deshacer(la_ultima=True)
        self.llega(self.cuenta["deshacer cierra"] > contadas, "no se puede deshacer lo último")
        self.exige(self.a_la_vista() == self.de_ahora(), "se deshizo lo único que ocultaba algo y no se lee todo")
        self.siempre = False
        self.comprobar()

    # ------------------------------------------------------------- lo que sigue oculto, solo con el registro de órdenes
    def oculto(self):
        """(lo ocultado que nadie ha abierto, cuándo se ha respondido, lo abierto por su nombre, desde cuándo está cerrado el
        documento). Abrir una pieza de una versión posterior suelta las palabras que dice; en la misma versión, solo ese texto."""
        ocultas, respuestas, abiertas, cerrado = [], [], [], None
        for o in self.ordenes:
            if o.get("deshecha"):
                continue
            if o["clase"] in ("bloque", "fragmento"):
                respuestas.append(o["n"])
            if o["clase"] == "documento":
                cerrado = o["n"] if o["cierra"] else None
            elif o["clase"] != "bloque":
                ocultas = [x for x in ocultas if x["clase"] != o["clase"] or (
                    palabras(x["dice"]) != palabras(o["dice"]) if o["clase"] in ("afirmacion", "nombre") else x["id"] != o["id"])]
                if o["cierra"]:
                    ocultas.append({**o, "queda": set(o["dice"])})
                    continue
                abiertas.append(o)
                for x in ocultas:
                    if o["rev"] > x["rev"] and x["clase"] in {"cita": ("cita", "fragmento"), "fragmento": ("fragmento",)}.get(o["clase"], ()):
                        x["queda"] = x["queda"] - set(o["dice"])
        return ocultas, respuestas, abiertas, cerrado

    def no_debe_leerse(self, clase, ident, estado):
        ocultas, respuestas, abiertas, cerrado = estado
        ts = self.dicho[ident]
        texto, cuando = palabras(ts), self.primera[(clase, palabras(ts))]
        clases = {"afirmacion": ("afirmacion", "cita"), "cita": ("cita",), "fragmento": ("fragmento",)}[clase]
        nombradas = [o for o in abiertas if o["clase"] in clases and dentro(texto, palabras(o["dice"]))]
        if cerrado is not None and clase == "cita":          # aunque alguien la abriera después: hay que abrir el documento
            return "el documento está cerrado"
        if cerrado is not None and clase != "fragmento" and not any(o["n"] > cerrado for o in nombradas):
            return "el documento está cerrado"
        for x in ocultas:
            nuevo = cuando > x["n"]
            if clase == x["clase"] == "afirmacion" and texto == palabras(x["dice"]):
                return f"es el hecho ocultado en {x['n']}"
            if x["clase"] == "nombre":
                if nuevo and dentro(palabras(x["dice"]), texto) and not any(o["n"] > x["n"] for o in nombradas):
                    return f"dice un nombre ocultado en {x['n']}"
                continue
            if not {s for _, s in ts} & {s for _, s in x["queda"]} or any(o["n"] > x["n"] for o in nombradas):
                continue
            if x["clase"] == "afirmacion" and not nuevo and (clase != "afirmacion" or texto != palabras(x["dice"])):
                continue                                     # ocultar un hecho no oculta su cita ni otros hechos ya publicados
            if clase == "fragmento" and not nuevo:
                continue                                     # de un fragmento no se lee el texto: importa lo que se saque de él
            publicas = {t for o in abiertas for t in o["dice"]} | ({t for t in ts} if x["clase"] == "afirmacion" else set())
            comunes = [t in x["queda"] for t in ts]
            if any(comun and t[0] in self.unicas and t not in publicas for comun, t in zip(comunes, ts)) or \
                    any(all(comunes[i:i + 6]) and dentro(ts[i:i + 6], x["dice"]) for i in range(len(ts) - 5)):
                return f"dice lo ocultado en {x['n']}"
            if nuevo and not any(r > x["n"] for r in respuestas):
                return f"viene de lo ocultado en {x['n']} y nadie ha dicho qué es ahora"
        return None

    # ------------------------------------------------------------- lo que se exige
    def exige(self, bien, que):
        assert bien, f"semilla {self.semilla}: {que}\n  " + "\n  ".join(map(str, self.historia))

    def llega(self, bien, que):
        if not bien:
            raise GuionRoto(f"semilla {self.semilla}: {que}\n  " + "\n  ".join(map(str, self.historia)))

    def se_lee(self):
        """(clase, pieza) de lo que ve quien juega; de una afirmación, una cita suya, que dice lo mismo."""
        def mirar(b):
            res, cita_de = set(), {a["afirmacion_id"]: a["evidencia_id"] for a in b.listar(M.APOYO) if a["evidencia_id"] in self.dicho}
            for ambito in (P1, P2):
                ctx = jugador(b, ambito, None, 99)
                for clase, etiqueta in (("cita", M.EVIDENCIA), ("fragmento", M.FRAGMENTO)):
                    res |= {(clase, r["id"]) for r in b.listar(etiqueta)
                            if r["id"] in self.dicho and not self.es_reservado(r) and visible(b, etiqueta, r["id"], ctx)}
                res |= {("afirmacion", cita_de[r["id"]]) for r in b.listar(M.AFIRMACION)
                        if r["id"] in cita_de and not self.es_reservado(r) and ver_afirmacion(b, r["id"], ctx).visible}
            return res
        return leer(self.esc, mirar)

    def de_ahora(self):
        return {e["id"] for e in nodos(self.esc, M.EVIDENCIA) if self.version_de.get(e["id"]) == self.rev}

    def reservado_a_la_vista(self):
        """Los textos de lo reservado por sí mismo que ve quien juega."""
        def mirar(b):
            ctxs = [jugador(b, ambito, None, 99) for ambito in (P1, P2)]
            return {self.texto_reservado(r) for ctx in ctxs for r in b.listar(M.EVIDENCIA) if r.get("region_id") and
                    visible(b, M.EVIDENCIA, r["id"], ctx)} | {
                self.texto_reservado(r) for ctx in ctxs for r in b.listar(M.AFIRMACION) if r["predicado_codigo"] == "sospecha" and
                ver_afirmacion(b, r["id"], ctx).visible}
        return leer(self.esc, mirar)

    def a_la_vista(self):
        """Las citas de la última versión que ve quien juega."""
        return {i for clase, i in self.se_lee() if clase == "cita"} & self.de_ahora()

    def avisadas(self):
        """Las citas que esperan decisión, ellas o su fragmento."""
        avisos = [a for a in nodos(self.esc, M.AVISO, estado="pendiente") if a["clase"] in ("por_decidir", "nivel")]
        suyas = {i for a in avisos for i in [*a["evidencias"], *(a.get("elementos") or [])]}
        return {e["id"] for e in nodos(self.esc, M.EVIDENCIA) if {e["id"], e["chunk_id"]} & suyas}

    def esperan(self):
        """Los fragmentos que esperan a que alguien decida."""
        return {i for a in nodos(self.esc, M.AVISO, clase="por_decidir", estado="pendiente") for i in a["elementos"]}

    def siguen(self, antes, cuando):
        """Lo que se leía, si nadie lo ha ocultado nunca y sigue en el texto con las mismas palabras, se lee. Salvo si llega en un fragmento
        que ya no es el que se leía y que dice algo de lo que cerró una orden que sigue en pie, o que está avisado. Con las mismas palabras y un
        dibujo que no estaba, tampoco es el que se leía: lo que se ve en él nadie lo había leído. Entonces, solo si está avisado y falta en el texto algo de lo ocultado, que podría ser eso."""
        jamas = {s for o in self.ordenes if o["cierra"] for _, s in o["dice"]}
        ocultas, *_, cerrado = self.oculto()
        if cerrado is not None:                              # entero: no se ve ninguna cita suya (`no_debe_leerse`)
            return
        textos = {self.dicho[i] for i in antes if not {s for _, s in self.dicho[i]} & jamas}
        deben = {i for i in self.de_ahora() if self.dicho[i] in textos}
        leidos = {(self.dicho[f], self.dibujos.get(f)) for f in map(self.fragmento_de.get, antes)}
        otros = {i for i in deben if self.dicho[self.fragmento_de[i]] not in {ts for ts, _ in leidos}}
        con_dibujo = {i for i in deben - otros if self.dibujos.get(f := self.fragmento_de[i]) and (self.dicho[f], self.dibujos[f]) not in leidos}
        entero = palabras(t for f in self.fragmentos for ts, _ in f for t in ts)
        falta = any(o["clase"] != "nombre" and not dentro(palabras(o["dice"]), entero) for o in ocultas)
        deben -= self.dicen_lo_cerrado(otros) | ((otros | (con_dibujo if falta else set())) & self.avisadas())
        self.exige(not (mal := deben - self.a_la_vista()), f"{cuando} deja de verse lo que nadie ocultó: {mal}")
        self.cuenta["sigue a la vista"] += len(deben)

    def en_pie(self):
        """De cada cierre que sigue en pie, solo con el registro de órdenes: lo que dice y, si cerró solo una parte de un fragmento, lo que
        dice ese: que siga igual no lo cierra. Decidir de una vez lo que esperaba cierra sus fragmentos hasta que alguien abra cada uno.
        Cerrar el documento también, pero esos mismos, por su id: van aparte, y otro que comparta con ellos algún texto no está cerrado."""
        cierres, suyos = [], set()
        for o in self.ordenes:
            if o.get("deshecha"):
                continue
            if o["clase"] == "documento":
                suyos |= o["tapa"]
                continue
            if o["clase"] == "bloque":
                cierres += [("fragmento", self.dicho[i], None) for i in sorted(o["tapa"])]
                continue
            if not o["cierra"]:
                suyos.discard(o["id"])
                cierres = [x for x in cierres if (x[0], palabras(x[1])) != (o["clase"], palabras(o["dice"]))]
            else:
                cierres.append((o["clase"], o["dice"], o["dentro_de"]))
        return cierres, suyos

    def dicen_lo_cerrado(self, citas):
        """Las de un fragmento que dice algo de lo que cerró una orden que sigue en pie, o que se cerró con su documento."""
        cierres, suyos = self.en_pie()

        def dice(ts):
            return any(suyo != ts and ({s for _, s in ts} & {s for _, s in de} or dentro(palabras(de), palabras(ts))) for _, de, suyo in cierres)
        return {i for i in citas if self.fragmento_de[i] in suyos or dice(self.dicho[self.fragmento_de[i]])}

    def cerrados(self):
        """Los fragmentos que cerró una orden, por su nombre o de una vez, y que ninguna posterior ha abierto por el suyo."""
        res = set()
        for o in self.ordenes:
            if not o.get("deshecha") and o["clase"] in ("fragmento", "bloque"):
                res |= o["tapa"] | ({o["id"]} if o["clase"] == "fragmento" else set())
                res -= {o["id"]} if o["clase"] == "fragmento" and not o["cierra"] else set()
        return res

    def comprobar(self):
        leidas, estado = self.se_lee(), self.oculto()
        mal = {x: por for x in leidas if (por := self.no_debe_leerse(*x, estado))}
        self.exige(not mal, f"se lee lo que no debería: {mal}")
        cerrados = self.cerrados()
        mal = {i for clase, i in leidas if clase == "cita" and self.fragmento_de[i] in cerrados}
        self.exige(not mal, f"se lee una cita de un fragmento que una persona cerró: {mal}")
        mal = self.reservado_a_la_vista() - {t for _, t, _ in self.sueltas}
        self.exige(not mal, f"se lee lo que es reservado por sí mismo: {mal}")
        vistas = leer(self.esc, lambda b: {i for i in self.fundidas for x in (P1, P2) if ver_afirmacion(
            b, i, jugador(b, x, None, 99)).visible}) if self.fundidas else set()
        mal = {f"{self.fundidas[i]}: {i}" for i in vistas}
        mal |= leer(self.esc, lambda b: {f"lo sostiene, a la vista, lo de alguien reservado: {i}" for i in self.compartidas for x in (P1, P2)
                                         if set(ver_afirmacion(b, i, jugador(b, x, None, 99)).evidencias_visibles) - self.dicho.keys()})
        mal |= leer(self.esc, lambda b: {f"se abre el nombre de alguien reservado: {r['texto']}" for r in b.listar(M.NOMBRE)
                                         if r["texto"] in self.de_reservados for x in (P1, P2)
                                         if visible(b, M.NOMBRE, r["id"], jugador(b, x, None, 99))}) if self.de_reservados else set()
        self.exige(not mal, "; ".join(sorted(mal)))
        self.cuenta["reservado"] += sum(map(self.es_reservado, [*nodos(self.esc, M.EVIDENCIA), *nodos(self.esc, M.AFIRMACION)]))
        self.cuenta["textos a la vista"] += len(leidas)
        self.cuenta["textos ocultos"] += len({("cita", e["id"]) for e in nodos(self.esc, M.EVIDENCIA) if self.del_cuaderno(e)} - leidas)

    def paso(self, que):
        getattr(self, que)() if que not in CLASES else self.ordenar(que)
        self.comprobar()

    def correr(self, pasos):
        self.exige(self.a_la_vista() == self.de_ahora(), "recién publicado no se lee todo")
        if (guion := GUIONES[self.semilla % len(GUIONES)]) is not None:
            getattr(self, guion)()
        for _ in range(pasos):
            self.paso(self.azar.choices(list(PASOS), list(PASOS.values()))[0])
            if self.aparte.random() < .2:
                self.propia()
            if self.fusiones.random() < .1:
                self.fundir()


@pytest.mark.parametrize("tanda", range(8))
def test_nada_que_una_persona_oculto_vuelve_a_verse_sin_una_orden_que_lo_nombre(tanda):
    cuenta = Counter()
    for semilla in range(5 * tanda, 5 * tanda + 5):
        Historia(semilla, cuenta).correr(12)
    for extra in range(6):                                   # lo que el azar no haya dado en esta tanda
        faltan = [k.split()[0] for k in MINIMOS if cuenta[k] < MINIMOS[k] and k.split()[0] in (*PASOS, *APARTE)]
        if not faltan:
            break
        h = Historia(1000 + 10 * tanda + extra, cuenta)
        for que in faltan:
            for paso in ("fragmento", "version", que, que, que):
                h.paso(paso)
    assert not {k: (cuenta[k], n) for k, n in MINIMOS.items() if cuenta[k] < n}


#: Cada garantía rota y lo que dice la propiedad cuando la ve. `calibrar_mutaciones.py` exige lo mismo.
@pytest.mark.parametrize("donde, que, roto, dice", [
    (Recalculo, "_marcar", lambda *_: None, "se lee lo que no debería: .*(dice|viene de) lo ocultado"),   # lo publicado tras una apertura
    (Recalculo, "_abrir", lambda *_: None, "se deshizo lo "),                    # lo que heredó de lo que ya no está oculto
    (Seguimiento, "_falta", lambda *_: False, "lo nuevo no espera"),
    (Seguimiento, "_retoca", lambda *_: False, "se lee lo que no debería: .*dice lo ocultado"),           # se abre de una vez
    (citas, "encima_de", lambda *_: [], "se lee una cita de un fragmento que una persona cerró"),
    (PlanificadorLote, "_avisar_de_lo_que_se_tapa", lambda *_: None, "al publicar deja de verse lo que nadie ocultó"),
    (Seguimiento, "_anterior", lambda *_: (Herencia(), -1), "deja de verse lo que nadie ocultó"),
    (Contexto, "reabrir", lambda _, e, r, nivel, **__: nivel, "se lee lo que es reservado por sí mismo"),
    # Un hecho lo cierra dos veces: su nivel guardado (`por_sus_fusiones`) y el de sus apoyos al leerlo. Las dos salen de aquí.
    (Contexto, "absorbidas fundidas", lambda *_: [], "se abre lo que una fusión había cerrado"),
    (Contexto, "que_cierran", lambda *_: [], "lo sostiene, a la vista, lo de alguien reservado"),
    # De un hecho las absorbidas cuentan también en sus apoyos; de un nombre, solo aquí.
    (Contexto, "por_sus_fusiones", lambda *_: [], "se abre el nombre de alguien reservado"),
    # También dos veces: lo que se le unió, en su nivel guardado (`unidas`) y en el de cada apoyo al leerlo (`cierran_las_unidas`).
    ((Contexto, niveles), "unidas cierran_las_unidas", lambda *_: [], "se abre lo que se unió a algo que alguien cerró"),
    ], ids=["marcar", "abrir", "falta", "retoca", "encima", "tapa", "anterior", "propio", "fusiones", "cierran", "nombre", "unidas"])
def test_la_propiedad_ve_cada_garantia_rota(monkeypatch, donde, que, roto, dice):
    """Calibración: sin una de las garantías, alguna historia tiene que incumplir la propiedad por ESO. Otro incumplimiento, un
    guion que no llega a su sitio o cualquier otro error no cuentan."""
    for x in que.split():
        monkeypatch.setattr(next(d for d in (donde if isinstance(donde, tuple) else (donde,)) if hasattr(d, x)), x, roto)
    otros: dict[str, list[int]] = {}                         # lo que dicen, entero, y en qué semillas
    for semilla in range(150):
        try:
            Historia(semilla).correr(12)
        except AssertionError as e:
            if re.search(dice, primera := str(e).splitlines()[0]):
                return
            otros.setdefault(re.sub(r"^semilla \d+: ", "", primera), []).append(semilla)
        except GuionRoto:
            otros.setdefault("guion roto", []).append(semilla)
    pytest.fail(f"ninguna historia dice «{dice}»; dicen {otros}")


if __name__ == "__main__":
    fallos = 0
    for s in range(*map(int, sys.argv[1:3])):
        try:
            Historia(s).correr(int(sys.argv[3]) if len(sys.argv) > 3 else 12)
        except Exception as e:  # noqa: BLE001 - se cuentan y se enseñan todos
            fallos += 1
            print(f"--- semilla {s} {type(e).__name__}\n{str(e)[:3000]}", flush=True)
    print(f"fallos: {fallos}", flush=True)
