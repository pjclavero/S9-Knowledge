"""Ningún lector recibe una cita de una fuente que no alcanza por sí mismo ni se le abrió: ni al leer, ni porque la regla revele, ni por una
concesión, ni en el alcance de una orden, ni en un aviso. Al azar, contra una cuenta aparte de qué abrió cada orden."""
from __future__ import annotations

from functools import cache
import random
import re
from types import SimpleNamespace

import pytest

from escritor_fabrica import P1, P2, V, Lote, elemento, revelacion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_integracion.escritor import lectura, modelo as M, niveles, quien
from s9k_integracion.escritor.contexto import NoAplicable, ref_de
from s9k_integracion.escritor.lectura import avisos_para, evidencias_para, ver_afirmacion, visible
from s9k_integracion.escritor.niveles import apoyos_de, de_lectura
from s9k_integracion.escritor.resolucion import id_reclasificado
from test_escritor import _activar, jugador, leer, nodos, publicar
from test_escritor_ambito import _escritor_en_memoria, mover
from test_escritor_ocultacion import MOTOR
from test_escritor_orden import DORA, EVA, FIESTA, GIL, LECTORES, VERBENA, celebran, sostiene, tres
from test_escritor_palabras import LLEGA, NIVEL, abierto_hasta, alcanza, junta, menos_cerrado
from test_escritor_quien import orden, quien_dirige_sin_secretos

RANGO = {"partida": 0, "director": 1, "secreto": 2}                       # de menos a más cerrado
CLASES = {"hecho": M.AFIRMACION, "equivalencia": M.EQUIVALENCIA, "descripción": M.DESCRIPCION, "acontecimiento": M.EVENTO, "fecha": M.EVENTO,
          "el otro": M.EVENTO, "fecha del otro": M.EVENTO}
HERMANA = {"acontecimiento": "el otro", "el otro": "acontecimiento", "fecha": "fecha del otro", "fecha del otro": "fecha"}
#: Lo que se decide sobre uno, o se revela de él, vale para la otra.
DE_QUIEN = {"fecha": "acontecimiento", "fecha del otro": "el otro"}
SE_RETIRAN = ("hecho", "equivalencia")                   # lo demás se clasifica como parte de una entidad, y no se retira solo


def etiqueta_de(pieza):
    """Con otro nivel, la misma frase es otra descripción, y lo que se decide sobre una no vale para las demás: «descripción» y su nivel."""
    return CLASES.get(pieza, M.DESCRIPCION)


class Cuenta:
    """Lo que debería poder ver cada uno, sin preguntárselo al escritor."""

    def __init__(self) -> None:
        self.fuentes: dict[tuple[str, str], dict] = {}       # (pieza, cita) -> documento, nivel de la cita y de lo que dice de la pieza
        self.cerrados: set[str] = set()
        self.retirados: set[str] = set()
        self.idos: set[str] = set()                          # a la otra partida
        self.decidido: dict[str, tuple[int, set]] = {}       # pieza -> (nivel que le puso alguien, lo más cerrado que abrió)
        self.siendo_uno: list[tuple[str, int, bool, bool]] = []      # lo decidido, en orden: pieza, nivel, si eran una, y si cierra
        self.conocidas: set[str] = set()                     # las concesiones ya apuntadas
        self.revelado: dict[str, list[set]] = {}           # pieza -> cada vez, lo más cerrado que se le reveló a quien juega
        self.de_la_regla: dict[str, list[set]] = {}          # lo mismo, si solo se lo reveló la regla
        self.cerrado_en: dict[str, int] = {}                 # documento -> en qué paso lo cerró alguien, la última vez
        self.cita_revelada_en: dict[str, int] = {}           # lo mismo, de cada cita que se le reveló a quien juega

    def de_cual(self, pieza: str, cita: str) -> str:
        """Al irse a la otra partida, la descripción que da esa cita puede tener allí otro nivel."""
        return pieza if pieza in CLASES else next((de for de, i in self.fuentes if i == cita and de not in CLASES), pieza)

    def niveles(self, f: dict) -> tuple[tuple, tuple]:
        minimo = NIVEL["secreto" if f["doc"] in self.cerrados else "partida"]
        return junta(f["cita"], minimo), junta(f["dicho"], minimo)

    def menos_cerrado(self, pieza: str, mas=()) -> set[tuple]:
        suyos = [self.niveles(f)[1] for (de, _), f in self.fuentes.items() if de == pieza and f["doc"] not in self.retirados | self.idos]
        return menos_cerrado(suyos, mas)

    def lo_que_abre(self, pieza: str) -> set[tuple]:
        """Lo que se cerró de la otra puede cambiar cuál es la menos cerrada, y aquí se cuenta de más: valen las dos."""
        otras = [(self.cerrada_con_otra(de), 0) for de in {pieza, DE_QUIEN.get(pieza, pieza)}]
        return self.menos_cerrado(pieza) | self.menos_cerrado(pieza, otras)

    def cerrada_con_otra(self, pieza: str) -> int:
        """El nivel que le puso, si la cerró, la última decisión sobre la otra tomada cuando eran una; si después nadie decide sobre ella."""
        res = 0
        for de, nivel, juntas, cierra in self.siendo_uno:
            if de == pieza:
                res = 0
            elif juntas and de == HERMANA.get(pieza):
                res = nivel if cierra else 0
        return res

    def le_dieron(self, quien: str, cita: str) -> bool:
        """Se la revelaron a quien juega, y nadie ha cerrado después su documento."""
        doc = next(f["doc"] for (_, i), f in self.fuentes.items() if i == cita)
        return quien == "juega" and cita in self.cita_revelada_en and (
            doc not in self.cerrados or self.cita_revelada_en[cita] >= self.cerrado_en[doc])    # en el mismo paso, se revela después

    def cerrada_por_su_nombre(self, pieza: str) -> bool:
        """¿La puso alguien, nombrándola, más cerrada que lo que decían entonces sus fuentes? Lo que concede la regla no la abre."""
        nivel, abria = self.decidido.get(pieza, (0, ()))
        return bool(abria) and all(nivel > rango for rango, _ in abria)

    def lo_que_le_dieron(self, pieza: str) -> list[set]:
        return [*self.revelado.get(pieza, ()), *(() if self.cerrada_por_su_nombre(pieza) else self.de_la_regla.get(pieza, ()))]

    def puede(self, quien: str, por: str, pieza: str, cita: str) -> bool:
        """En el alcance sale lo que hay publicado, también de una fuente retirada. A la otra partida no va nada de lo que se decidió aquí.
        `por` «sola»: la cita, sin lo que se dice con ella."""
        f, llega = self.fuentes[pieza, cita], LLEGA.get(quien, 0)
        nivel, dicho = self.niveles(f)
        if por == "allí":
            return f["doc"] in self.idos and alcanza(quien, junta(nivel, dicho))
        ve_cita = alcanza(quien, nivel) or self.le_dieron(quien, cita)
        if por == "sola":
            return f["doc"] not in self.idos | self.retirados and ve_cita
        for de in {pieza, DE_QUIEN.get(pieza, pieza)}:
            if self.cerrada_con_otra(de) > llega and not (quien == "juega" and de in self.revelado):
                return False
        abierto = False
        for de in {pieza, DE_QUIEN.get(pieza, pieza)}:
            decidido = self.decidido.get(de)
            abierto |= decidido is not None and decidido[0] <= llega and abierto_hasta(dicho, decidido[1])
            abierto |= quien == "juega" and any(abierto_hasta(dicho, x) for x in self.lo_que_le_dieron(de))
        return f["doc"] not in self.idos and (por == "alcance" or f["doc"] not in self.retirados) and ve_cita and (
            alcanza(quien, dicho) or abierto)

    def lo_revelado(self, w, piezas: dict, por_la_regla: bool, donde: tuple) -> int:
        """Apunta lo que se ha revelado desde la última vez, tal como están ahora las fuentes. Devuelve cuánto reveló la regla."""
        cuantas = 0
        for c in nodos(w, M.CONCESION):
            de = next((p for p, r in piezas.items() if r["elemento_clave"] == c["elemento_clave"]), None)
            if c["id"] in self.conocidas or de is None:
                continue
            self.conocidas.add(c["id"])
            hoy = self.menos_cerrado(de)
            (self.de_la_regla if por_la_regla else self.revelado).setdefault(de, []).append(self.lo_que_abre(de))
            if por_la_regla:                                 # se apoya en una cita que ya ve quien juega, y que no es más cerrada
                assert not self.cerrada_por_su_nombre(de), donde
                cuantas += 1
                suyas = [(i, *self.niveles(f)) for (p, i), f in self.fuentes.items() if p == de and f["doc"] not in self.retirados | self.idos]
                assert any((cita == NIVEL["partida"] or self.le_dieron("juega", i)) and abierto_hasta(dicho, hoy) for i, cita, dicho in suyas), donde
        return cuantas


def clase_de(r):
    otro = (r.get("detalle_de") or r["id"]) in (VERBENA, id_reclasificado(V, VERBENA, P2.ambito_id))
    return ("fecha" if r.get("detalle_de") else "acontecimiento") if not otro else "fecha del otro" if r.get("detalle_de") else "el otro"


def piezas_de(w, ambito=P1):
    """Lo que hay publicado allí de cada clase."""
    return {p if e != M.DESCRIPCION else f"{p} {r['elemento_clave'].split('|')[2]}": r
            for p, e in CLASES.items() for r in nodos(w, e, ambito_id=ambito.ambito_id)
            if r["estado"] not in ("anulada", "unida", "retractada") and (e != M.EVENTO or clase_de(r) == p)}


def llega(w, cuenta, pieza, n, azar, *fijo):
    """Una fuente que dice una de esas cosas; si es un hecho que oyó el grupo, propone revelárselo."""
    nivel, restriccion = fijo or azar.choice([("partida", None), ("partida", "director"), ("partida", "secreto"), ("director", None),
                                      ("director", "secreto"), ("secreto", None), ("grupo", None), ("partida", "grupo"),
                                      ("partida", "personaje"), ("personaje", None)])
    motor = {**MOTOR, "nivel": restriccion} if restriccion else None
    if pieza == "hecho":
        l = Lote(f"doc{n}", ambito=P1, nivel=nivel, doc=f"doc{n}", sesion=3 if nivel == "grupo" else None)
        cita = l.frase(f"Dora guarda la llave, dice doc{n}")
        if n in (1, 4, 7, 10):                               # y otra parte del documento es más cerrada: el entero también
            l.frase("Y nadie más lo sabe", nivel="secreto", citada=False)
        c = l.afirma(l.referir(DORA), "guarda", "la llave", cita, restriccion_propuesta=motor)
        if nivel == "grupo":
            l.propone([elemento("afirmacion", c).model_dump(mode="json")], {"tipo": "participantes_sesion", "resolution": "resuelta"},
                      l.frase("Todos lo oyen", nivel="partida"))
        r = w.publish(*l.lote())
        assert r.state == "publicado", r.rejected
    elif CLASES[pieza] == M.EVENTO:
        l = celebran(w, f"doc{n}", nivel, "1204" if pieza in DE_QUIEN else None, motor, "la verbena" if "otro" in pieza else "la fiesta")
        cita, = l.evs
    else:
        _, l = sostiene(w, pieza, f"doc{n}", nivel, motor)
        cita, = l.evs
    dicho = restriccion or nivel
    pieza = pieza if pieza != "descripción" else f"{pieza} {dicho}"
    for de in {pieza, DE_QUIEN.get(pieza, pieza)}:           # quien dice cuándo fue dice también que lo hubo
        cuenta.fuentes[de, cita] = dict(doc=l.doc, cita=NIVEL[nivel], dicho=NIVEL[dicho])
    return l.doc


def clasificar(pieza, r, nivel, n):
    ref = ref_de(r)
    return orden("cambiar_visibilidad", [ref.id], {"nivel": nivel, **({} if pieza in SE_RETIRAN else {
        "ambito_id": P1.ambito_id, "elementos": [ref.model_dump(mode="json")]})}, n=n)


def recibidas(w, bruno, piezas, fuentes):
    """(quién, por dónde, pieza, cita) de todo lo que se da."""
    sueltas = {i: pieza for pieza, i in sorted(fuentes)}     # las citas, por sí solas

    def leidas(b, ctx, por, piezas):
        for pieza, r in piezas.items():
            r = b.nodo(etiqueta_de(pieza), r["id"])
            if pieza == "hecho":
                d = ver_afirmacion(b, r["id"], ctx)
                if d.visible:
                    yield from ((por, pieza, i) for i in {*d.evidencias_visibles, *evidencias_para(b, r, ctx)})
            elif visible(b, etiqueta_de(pieza), r["id"], ctx):
                yield from ((por, pieza, i) for i in evidencias_para(b, r, ctx))
        if por == "lee":
            yield from (("sola", sueltas[e["id"]], e["id"]) for e in b.listar(M.EVIDENCIA)
                        if e["id"] in sueltas and e["estado"] == "vigente" and visible(b, M.EVIDENCIA, e["id"], ctx))
        suyas = {r["id"]: pieza for pieza, r in piezas.items()}
        yield from (("aviso", suyas[a["registro_id"]], i) for a in avisos_para(b, ctx) if a.get("registro_id") in suyas for i in a["evidencias"])
    res = {("juega", *x) for x in leer(w, lambda b: list(leidas(b, jugador(b, P1, bruno, 99), "lee", piezas)))}
    res |= {("juega", *x) for x in leer(w, lambda b, suyas=piezas_de(w, P2): list(leidas(b, jugador(b, P2, bruno, 99), "allí", suyas)))}
    for quien in ("dirige", "secretos"):
        lectores = quien_dirige_sin_secretos(w, *LECTORES[quien])
        res |= {(quien, *x) for x in leer(w, lambda b, c=lectores[0]: list(leidas(b, c, "lee", piezas)))}
        for pieza, r in piezas.items():
            consulta = orden("retractar", [r["id"]], n="consulta") if pieza in SE_RETIRAN else clasificar(pieza, r, "secreto", "consulta")
            alcance = w.alcance_de(consulta, lectores=lectores)
            res |= {(quien, "alcance", pieza, i) for e in alcance.elementos
                    if (e.etiqueta, e.id) == (etiqueta_de(pieza), r["id"])      # la entidad de un acontecimiento tiene su mismo id
                    for x in (e.antes, e.despues) for i in (x or {}).get("evidencias") or []}
    return res


@cache
def comun():
    """Lo que comparten todas las historias se publica una vez."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    l = Lote("fiestas", ambito=P1, nivel="partida", doc="fiestas")
    for fiesta in ("la fiesta", "la verbena"):
        l.entidad(fiesta, l.frase(f"Se habla de {fiesta}"), is_event=True)
    publicar(w, l)
    _activar(w)
    return w.almacen.nodos, bruno


def una_historia(semilla, dadas, hechas):
    """Devuelve cuántas citas se dieron solo porque algo se abrió, y cuántas cosas reveló la regla."""
    abiertas = por_la_regla = 0
    azar, otro, cuenta, historia, ordenes = random.Random(semilla), random.Random(f"citas {semilla}"), Cuenta(), [], []
    w, (nodos_, bruno) = _escritor_en_memoria(), comun()
    w.almacen.nodos = dict(nodos_)                           # escribir sustituye los registros: no toca los comunes
    if semilla % 2:                                      # lo oye el grupo, y ya lo decía otra: a la vista, o restringida por el motor
        llega(w, cuenta, "hecho", "a", azar, "partida", azar.choice([None, "director"]))
        llega(w, cuenta, "hecho", "b", azar, "grupo", None)
    se_ira = llega(w, cuenta, "fecha", "c", azar, "partida", None) if semilla % 5 == 0 else None
    guion = {}                                           # se funden, alguien cierra uno, y se separan sin deshacer el cierre
    if semilla % 3 == 0:
        llega(w, cuenta, "fecha", "d", azar, "partida", None)
        llega(w, cuenta, "fecha del otro", "e", azar, "partida", None)
        guion = {2: "funde", 3: "clasifica", 9: "separa"}
    por_la_regla += cuenta.lo_revelado(w, piezas_de(w), True, (semilla, "antes de empezar"))
    for n in range(14):
        piezas = piezas_de(w)
        paso = azar.choice(["llega"] * 6 + ["clasifica"] * 3 + ["revela", "cierra", "retira", "funde", "traslada", "deshace", "deshace"])
        paso = "traslada" if se_ira and n == 13 else paso
        pieza = azar.choice(list(CLASES))
        if n in guion:
            paso, pieza = guion[n], azar.choice(list(HERMANA))
        if pieza == "descripción" and paso != "llega":   # una de las que hay
            pieza = next(reversed([p for p in piezas if etiqueta_de(p) == M.DESCRIPCION]), pieza)
        fundidos = [i for i, o in enumerate(ordenes) if (o[0].op, o[0].target_ids) == ("fusionar", [FIESTA])]
        docs = sorted({f["doc"] for f in cuenta.fuentes.values()} - cuenta.retirados - cuenta.cerrados - cuenta.idos)
        antes, hace = (dict(cuenta.decidido), set(cuenta.cerrados)), None
        if paso == "llega":
            llega(w, cuenta, pieza, n, azar)
        elif paso == "retira" and docs:
            doc = azar.choice(docs)
            w.retirar_fuente(V, doc, autor="d", motivo="m")
            cuenta.retirados.add(doc)
        elif paso == "traslada" and docs:
            doc = se_ira if n == 13 and se_ira in docs else azar.choice(docs)
            try:
                mover(w, SimpleNamespace(doc=doc), P2)
            except NoAplicable:                          # no se puede llevar tal como está: no se ha escrito nada
                continue
            cuenta.idos.add(doc)
            hechas.add(paso)
        elif paso == "funde":
            una, otra = azar.choice([(FIESTA, VERBENA), (DORA, GIL)][:1 if n in guion else 2])
            hace = orden("fusionar", [una], {"superviviente": otra, "revela_identidad": True}, n=str(n))
        elif paso == "cierra" and docs:
            doc = azar.choice(docs)
            hace = orden("cambiar_visibilidad", [doc], {"nivel": "secreto"}, n=str(n))
        elif paso == "separa" and fundidos:              # lo decidido después sigue valiendo
            hace = orden("deshacer", [FIESTA], undo_of=ordenes[fundidos[-1]][0].correction_id, n=str(n))
        elif paso == "deshace" and ordenes:
            hace = orden("deshacer", ordenes[-1][0].target_ids, undo_of=ordenes[-1][0].correction_id, n=str(n))
        elif paso in ("clasifica", "revela") and pieza in piezas:
            ref = ref_de(piezas[pieza])
            if paso == "revela":
                rev = revelacion(P1, [ref], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
                hace = orden("revelar", [ref.id], {"revelacion": rev.model_dump(mode="json")}, n=str(n))
            else:
                nivel = azar.choice(["director", "secreto"] if n in guion else ["partida", "partida", "director", "secreto"])
                hace = clasificar(pieza, piezas[pieza], nivel, str(n))
        era, hasta = cuenta.menos_cerrado(pieza), cuenta.lo_que_abre(pieza)      # de lo que hay antes de la orden
        if hace is not None and w.apply_correction(hace).state == "publicado":
            hechas.add(paso)
            if paso == "deshace":
                cuenta.decidido, cuenta.cerrados = ordenes.pop()[1]
            elif paso == "separa":
                ordenes.pop(fundidos[-1])
            else:
                if paso == "cierra":
                    cuenta.cerrados.add(doc)
                    cuenta.cerrado_en[doc] = n
                elif paso == "clasifica":
                    cuenta.decidido[pieza] = RANGO[nivel], hasta
                if paso != "revela":
                    dice = (pieza, RANGO[nivel], bool(fundidos), not abierto_hasta(NIVEL[nivel], era)) if paso == "clasifica" else None
                    ordenes.append((hace, antes, dice))
            cuenta.siendo_uno = [o[2] for o in ordenes if o[2]]
        historia.append((paso, pieza, hace and hace.payload.get("nivel")))
        if cuenta.fuentes and otro.random() < 0.25:          # aparte de los demás pasos, se le revela a quien juega solo una cita
            cita = otro.choice(sorted({i for _, i in cuenta.fuentes}))
            rev = revelacion(P1, [elemento("evidencia", cita)], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
            da = orden("revelar", [cita], {"revelacion": rev.model_dump(mode="json")}, n=f"cita{n}")
            if w.apply_correction(da).state == "publicado":
                cuenta.cita_revelada_en[cita] = n
                historia.append(("revela la cita", cita))
        piezas = piezas_de(w)
        por_la_regla += cuenta.lo_revelado(w, piezas, paso != "revela", (semilla, historia))
        for quien, por, de, cita in sorted(recibidas(w, bruno, piezas, cuenta.fuentes)):
            de = cuenta.de_cual(de, cita)
            f = cuenta.fuentes.get((de, cita))
            assert f is not None and cuenta.puede(quien, por, de, cita), f"{quien} {por} «{de}»: {(semilla, historia, f)}"
            dadas |= {(quien, por), de if de in CLASES else "descripción"}
            abiertas += por != "sola" and not alcanza(quien, cuenta.niveles(f)[1])
            if not alcanza(quien, cuenta.niveles(f)[0]):
                dadas.add("una cita revelada")
    return abiertas, por_la_regla


def test_ningun_lector_recibe_una_cita_que_no_alcanza_ni_se_le_abrio():
    dadas, abiertas, por_la_regla, hechas = set(), 0, 0, set()
    for semilla in range(32):
        suyas, suyo = una_historia(semilla, dadas, hechas)
        abiertas, por_la_regla = abiertas + suyas, por_la_regla + suyo
    # Que lo comprobado ocurre: por cada camino se da alguna, y de cada clase; alguna solo porque se abrió; la regla revela; y se funde y traslada.
    assert hechas >= {"funde", "separa", "traslada", "deshace", "clasifica", "revela", "cierra"} and dadas >= {*CLASES, ("juega", "allí")}
    assert dadas >= {("juega", "lee"), ("juega", "sola"), ("dirige", "lee"), ("dirige", "alcance"), ("dirige", "aviso"), "una cita revelada"}
    assert abiertas and por_la_regla


@pytest.mark.parametrize("donde, que, roto, dice", [
    (niveles, "cierres", lambda *_: [], "(lee|aviso)"),             # lo que se cerró de uno siendo los dos uno
    (lectura, "_vistos", lambda b, r, *_: apoyos_de(de_lectura(b), r), "(lee|aviso)"),
    (quien, "apoyos_vistos", lambda b, r, *_, **__: apoyos_de(de_lectura(b), r), "alcance"),
    ], ids=["cierres", "leer", "alcance"])
def test_la_propiedad_ve_cada_garantia_rota_en_un_acontecimiento(monkeypatch, donde, que, roto, dice):
    """Calibración: sin una de las garantías, alguna historia tiene que dar ESO de un acontecimiento. Otro incumplimiento no cuenta."""
    comun()                                                  # sin romper nada
    monkeypatch.setattr(donde, que, roto)
    dichos = []
    for semilla in range(32):
        try:
            una_historia(semilla, set(), set())
        except AssertionError as e:
            dichos.append(str(e).split("\n")[0][:200])
            if re.match(rf"\w+ {dice} «({'|'.join(HERMANA)})»", dichos[-1]):
                return
    pytest.fail(f"no lo ve: {dichos}")
