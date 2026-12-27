"""Ningún lector recibe una cita de una fuente que no alcanza por sí mismo ni se le abrió: ni al leer, ni porque la regla revele, ni por una
concesión, ni en el alcance de una orden, ni en un aviso. Al azar, contra una cuenta aparte de qué abrió cada orden."""
from __future__ import annotations

import random

from escritor_fabrica import P1, V, Lote, elemento, revelacion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import ref_de
from s9k_integracion.escritor.lectura import avisos_para, evidencias_para, ver_afirmacion, visible
from test_escritor import _activar, jugador, leer, nodos
from test_escritor_ambito import _escritor_en_memoria
from test_escritor_ocultacion import MOTOR
from test_escritor_orden import DORA, EVA, LECTORES, sostiene, tres
from test_escritor_palabras import LLEGA, NIVEL, abierto_hasta, alcanza, junta, menos_cerrado
from test_escritor_quien import orden, quien_dirige_sin_secretos

RANGO = {"partida": 0, "director": 1, "secreto": 2}                       # de menos a más cerrado
CLASES = {"hecho": M.AFIRMACION, "equivalencia": M.EQUIVALENCIA, "descripción": M.DESCRIPCION}


def etiqueta_de(pieza):
    """Con otro nivel, la misma frase es otra descripción, y lo que se decide sobre una no vale para las demás: «descripción» y su nivel."""
    return CLASES.get(pieza, M.DESCRIPCION)


def piezas_de(w):
    return {p if e != M.DESCRIPCION else f"{p} {r['elemento_clave'].split('|')[2]}": r for p, e in CLASES.items() for r in nodos(w, e)}


class Cuenta:
    """Lo que debería poder ver cada uno, sin preguntárselo al escritor."""

    def __init__(self) -> None:
        self.fuentes: dict[str, dict] = {}                   # cita -> pieza, documento, nivel de la cita y de lo que dice
        self.cerrados: set[str] = set()
        self.retirados: set[str] = set()
        self.decidido: dict[str, tuple[int, set]] = {}       # pieza -> (nivel que le puso alguien, lo más cerrado que abrió)
        self.conocidas: set[str] = set()                     # las concesiones ya apuntadas
        self.revelado: dict[str, list[set]] = {}           # pieza -> cada vez, lo más cerrado que se le reveló a quien juega
        self.de_la_regla: dict[str, list[set]] = {}          # lo mismo, si solo se lo reveló la regla
        self.cerrado_en: dict[str, int] = {}                 # documento -> en qué paso lo cerró alguien, la última vez
        self.cita_revelada_en: dict[str, int] = {}           # lo mismo, de cada cita que se le reveló a quien juega

    def niveles(self, f: dict) -> tuple[tuple, tuple]:
        minimo = NIVEL["secreto" if f["doc"] in self.cerrados else "partida"]
        return junta(f["cita"], minimo), junta(f["dicho"], minimo)

    def menos_cerrado(self, pieza: str) -> set[tuple]:
        suyos = [self.niveles(f)[1] for f in self.fuentes.values() if f["pieza"] == pieza and f["doc"] not in self.retirados]
        return menos_cerrado(suyos, [])

    def le_dieron(self, quien: str, cita: str) -> bool:
        """Se la revelaron a quien juega, y nadie ha cerrado después su documento."""
        doc = self.fuentes[cita]["doc"]
        return quien == "juega" and cita in self.cita_revelada_en and (
            doc not in self.cerrados or self.cita_revelada_en[cita] >= self.cerrado_en[doc])    # en el mismo paso, se revela después

    def cerrada_por_su_nombre(self, pieza: str) -> bool:
        """¿La puso alguien, nombrándola, más cerrada que lo que decían entonces sus fuentes? Lo que concede la regla no la abre."""
        nivel, abria = self.decidido.get(pieza, (0, ()))
        return bool(abria) and all(nivel > rango for rango, _ in abria)

    def lo_que_le_dieron(self, pieza: str) -> list[set]:
        return [*self.revelado.get(pieza, ()), *(() if self.cerrada_por_su_nombre(pieza) else self.de_la_regla.get(pieza, ()))]

    def puede(self, quien: str, por: str, cita: str) -> bool:
        """En el alcance sale lo que hay publicado, también de una fuente retirada. `por` «sola»: la cita, sin lo que se dice con ella."""
        f = self.fuentes[cita]
        (nivel, dicho), decidido = self.niveles(f), self.decidido.get(f["pieza"])
        abierto = (decidido is not None and decidido[0] <= LLEGA.get(quien, 0) and abierto_hasta(dicho, decidido[1])) or (
            quien == "juega" and any(abierto_hasta(dicho, x) for x in self.lo_que_le_dieron(f["pieza"])))
        return (por == "alcance" or f["doc"] not in self.retirados) and (alcanza(quien, nivel) or self.le_dieron(quien, cita)) and (
            por == "sola" or alcanza(quien, dicho) or abierto)

    def lo_revelado(self, w, piezas: dict, por_la_regla: bool, donde: tuple) -> int:
        """Apunta lo que se ha revelado desde la última vez, tal como están ahora las fuentes. Devuelve cuánto reveló la regla."""
        cuantas = 0
        for c in nodos(w, M.CONCESION):
            de = next((p for p, r in piezas.items() if r["elemento_clave"] == c["elemento_clave"]), None)
            if c["id"] in self.conocidas or de is None:
                continue
            self.conocidas.add(c["id"])
            hoy = self.menos_cerrado(de)
            (self.de_la_regla if por_la_regla else self.revelado).setdefault(de, []).append(hoy)
            if por_la_regla:                                 # se apoya en una cita que ya ve quien juega, y que no es más cerrada
                assert not self.cerrada_por_su_nombre(de), donde
                cuantas += 1
                suyas = [(i, *self.niveles(f)) for i, f in self.fuentes.items() if f["pieza"] == de and f["doc"] not in self.retirados]
                assert any((cita == NIVEL["partida"] or self.le_dieron("juega", i)) and abierto_hasta(dicho, hoy) for i, cita, dicho in suyas), donde
        return cuantas


def llega(w, cuenta, pieza, n, azar, *fijo):
    """Una fuente que dice una de las tres cosas; si es un hecho que oyó el grupo, propone revelárselo."""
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
    else:
        _, l = sostiene(w, pieza, f"doc{n}", nivel, motor)
        cita, = l.evs
    dicho = restriccion or nivel
    cuenta.fuentes[cita] = dict(pieza=pieza if pieza != "descripción" else f"{pieza} {dicho}", doc=l.doc, cita=NIVEL[nivel], dicho=NIVEL[dicho])


def recibidas(w, bruno, piezas, fuentes):
    """(quién, por dónde, cita) de todo lo que se da."""
    def leidas(b, ctx):
        for pieza, r in piezas.items():
            r = b.nodo(etiqueta_de(pieza), r["id"])
            if pieza == "hecho":
                d = ver_afirmacion(b, r["id"], ctx)
                if d.visible:
                    yield from (("lee", i) for i in {*d.evidencias_visibles, *evidencias_para(b, r, ctx)})
            elif visible(b, etiqueta_de(pieza), r["id"], ctx):
                yield from (("lee", i) for i in evidencias_para(b, r, ctx))
        yield from (("sola", e["id"]) for e in b.listar(M.EVIDENCIA) if e["estado"] == "vigente" and e["id"] in fuentes and visible(b, M.EVIDENCIA, e["id"], ctx))
        suyas = {r["id"] for r in piezas.values()}
        yield from (("aviso", i) for a in avisos_para(b, ctx) if a.get("registro_id") in suyas for i in a["evidencias"])
    res = {("juega", *x) for x in leer(w, lambda b: list(leidas(b, jugador(b, P1, bruno, 99))))}
    for quien in ("dirige", "secretos"):
        lectores = quien_dirige_sin_secretos(w, *LECTORES[quien])
        res |= {(quien, *x) for x in leer(w, lambda b, c=lectores[0]: list(leidas(b, c)))}
        for r in (r for pieza, r in piezas.items() if etiqueta_de(pieza) != M.DESCRIPCION):      # esa no se retira sola
            alcance = w.alcance_de(orden("retractar", [r["id"]], n="consulta"), lectores=lectores)
            res |= {(quien, "alcance", i) for e in alcance.elementos if e.id == r["id"]
                    for x in (e.antes, e.despues) for i in (x or {}).get("evidencias") or []}
    return res


def test_ningun_lector_recibe_una_cita_que_no_alcanza_ni_se_le_abrio():
    dadas, abiertas, por_la_regla, reveladas = set(), 0, 0, 0
    base = _escritor_en_memoria()                            # lo que comparten todas las historias se publica una vez
    bruno = tres(base)
    _activar(base)
    for semilla in range(24):
        azar, otro, cuenta, historia, ordenes = random.Random(semilla), random.Random(f"citas {semilla}"), Cuenta(), [], []
        w = _escritor_en_memoria()
        w.almacen.nodos = dict(base.almacen.nodos)           # escribir sustituye los registros: no toca los de `base`
        if semilla % 2:                                      # lo oye el grupo, y ya lo decía otra: a la vista, o restringida por el motor
            llega(w, cuenta, "hecho", "a", azar, "partida", azar.choice([None, "director"]))
            llega(w, cuenta, "hecho", "b", azar, "grupo", None)
        por_la_regla += cuenta.lo_revelado(w, piezas_de(w), True, (semilla, "antes de empezar"))
        for n in range(12):
            piezas = piezas_de(w)
            paso = azar.choice(["llega"] * 5 + ["clasifica"] * 3 + ["revela", "cierra", "retira", "deshace", "deshace"])
            pieza = azar.choice(list(CLASES))
            if pieza == "descripción" and paso != "llega":   # una de las que hay
                pieza = next(reversed([p for p in piezas if etiqueta_de(p) == M.DESCRIPCION]), pieza)
            docs = sorted({f["doc"] for f in cuenta.fuentes.values()} - cuenta.retirados - cuenta.cerrados)
            antes, hace = (dict(cuenta.decidido), set(cuenta.cerrados)), None
            if paso == "llega":
                llega(w, cuenta, pieza, n, azar)
            elif paso == "retira" and docs:
                doc = azar.choice(docs)
                w.retirar_fuente(V, doc, autor="d", motivo="m")
                cuenta.retirados.add(doc)
            elif paso == "cierra" and docs:
                doc = azar.choice(docs)
                hace = orden("cambiar_visibilidad", [doc], {"nivel": "secreto"}, n=str(n))
            elif paso == "deshace" and ordenes:
                hace = orden("deshacer", ordenes[-1][0].target_ids, undo_of=ordenes[-1][0].correction_id, n=str(n))
            elif paso in ("clasifica", "revela") and pieza in piezas:
                ref = ref_de(piezas[pieza])
                if paso == "revela":
                    rev = revelacion(P1, [ref], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
                    hace = orden("revelar", [ref.id], {"revelacion": rev.model_dump(mode="json")}, n=str(n))
                else:
                    nivel = azar.choice(["partida", "partida", "director", "secreto"])
                    hace = orden("cambiar_visibilidad", [ref.id], {"nivel": nivel, **({} if pieza in CLASES else {
                        "ambito_id": P1.ambito_id, "elementos": [ref.model_dump(mode="json")]})}, n=str(n))
            hasta = cuenta.menos_cerrado(pieza)              # de lo que hay antes de la orden
            if hace is not None and w.apply_correction(hace).state == "publicado":
                if paso == "deshace":
                    cuenta.decidido, cuenta.cerrados = ordenes.pop()[1]
                else:
                    if paso == "cierra":
                        cuenta.cerrados.add(doc)
                        cuenta.cerrado_en[doc] = n
                    elif paso == "clasifica":
                        cuenta.decidido[pieza] = RANGO[nivel], hasta
                    if paso != "revela":
                        ordenes.append((hace, antes))
            historia.append((paso, pieza, hace and hace.payload.get("nivel")))
            if cuenta.fuentes and otro.random() < 0.25:      # aparte de los demás pasos, se le revela a quien juega solo una cita
                cita = otro.choice(sorted(cuenta.fuentes))
                rev = revelacion(P1, [elemento("evidencia", cita)], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
                da = orden("revelar", [cita], {"revelacion": rev.model_dump(mode="json")}, n=f"cita{n}")
                if w.apply_correction(da).state == "publicado":
                    cuenta.cita_revelada_en[cita] = n
                    historia.append(("revela la cita", cita))
            piezas = piezas_de(w)
            por_la_regla += cuenta.lo_revelado(w, piezas, paso != "revela", (semilla, historia))
            for quien, por, cita in sorted(recibidas(w, bruno, piezas, cuenta.fuentes)):
                assert cita in cuenta.fuentes and cuenta.puede(quien, por, cita), (semilla, historia, quien, por, cuenta.fuentes.get(cita))
                dadas.add((quien, por))
                abiertas += not alcanza(quien, cuenta.niveles(cuenta.fuentes[cita])[1])
                reveladas += not alcanza(quien, cuenta.niveles(cuenta.fuentes[cita])[0])
    # Que lo comprobado ocurre: por cada camino se da alguna, alguna solo porque se abrió, y la regla revela.
    assert dadas >= {("juega", "lee"), ("dirige", "lee"), ("dirige", "alcance"), ("dirige", "aviso")} and abiertas and por_la_regla and reveladas
