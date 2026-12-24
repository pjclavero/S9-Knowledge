"""Comparador independiente del Equipo B (B02.4; PLAN_DE_PRUEBAS §5, CRITERIOS §1-§3).

Compara lotes `KnowledgeBatch` de una o varias bóvedas con el gold `s9k-gold/1`
y calcula, por etapa (E1-E4), categoría y ámbito, TP, FP, FN, P, R y F1.

Reglas que aplica (todas deterministas salvo el juez, que queda registrado):
- P no definida si no hay predicciones: nunca se convierte en 100 %; con gold
  no vacío, R = F1 = 0.
- Una entidad coincide por identidad, no por cadena: nombre o alias documentado
  tras normalizar, con tipo compatible; si hay posiciones, mandan las menciones.
  Un homónimo mal resuelto no coincide (FP + FN).
- Una segunda predicción de la misma entidad o del mismo hecho es FP (duplicado).
- Una relación invertida es FP + FN salvo que el gold la marque simétrica.
- Polaridad y modalidad (hecho frente a atribuido/hipotético) cuentan cuando
  cambian la verdad.
- Solo los fragmentos `exhaustivo: true` cuentan para recobrado; lo que cae
  fuera se informa como «fuera de alcance», sin TP ni FP.
- E4 en H1 = objetos `es_publicable` de lotes sin violaciones de `validar_lote`.

Contrato 1.2.0 (COMPARADOR.md, «Versiones»): vigencia (`periodos_comparables`),
calificadores (`calificador_canonico`, sin orden) y postura cuentan cuando el gold
los anota; un rumor o una postura distinta de `afirma` no son hechos. Dos
afirmaciones alineadas con el mismo gold se clasifican con la clave lógica del
contrato (`clave_logica_afirmacion`, nunca reimplementada): duplicado, defecto
de canonización del motor, fallo de clave, subsunción temporal u otro ámbito.
Dos afirmaciones alineadas con golds distintos y la misma clave son una
colisión de clave (debe ser 0). Un lote 1.1.0 sin campos nuevos da las mismas
cifras que el comparador 1.0.0.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any, Iterable, Mapping

from s9k_contrato.comun import Calificador, Postura, atribucion_canonica, calificador_canonico, \
    comparar_restriccion, periodos_comparables, tiempo_canonico
from s9k_contrato.conocimiento import (
    AttributionKind,
    ClaimStatus,
    KnowledgeBatch,
    Modality,
    es_publicable,
)
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.publicacion import clave_logica_afirmacion, material_clave_logica
from s9k_contrato.validacion import validar_lote

from .gold import GoldBoveda
from .juez import ConsultaJuez, JuezEquivalencia, JuezNulo, RegistroJuez, comprobar_independencia
from .normalizacion import contiene_secuencia, norm, numero, solapan, tipos_compatibles

VERSION_COMPARADOR = "1.2.0"
VERSION_CRITERIOS = "CRITERIOS_DE_ACEPTACION.md ratificados 2026-12-19"
ETAPAS = ("E1", "E2", "E3", "E4")
CATEGORIAS = ("entidades", "relaciones", "identidades", "atributos", "eventos", "cronologia")
#: CRITERIOS §1 (precisión, recobrado mínimos).
UMBRALES = {
    "entidades": (0.85, 0.75), "relaciones": (0.75, 0.60), "identidades": (0.95, 0.75),
    "atributos": (0.75, 0.60), "eventos": (0.75, 0.60), "cronologia": (0.75, 0.60),
}
PRECISION_AUTOACEPTADO = 0.98
MINIMO_H1, MINIMO_H2 = 15, 30


# --------------------------------------------------------------------------- cuentas
@dataclass
class Cuenta:
    tp: int = 0                 # hechos del gold encontrados (lado recobrado)
    fp: int = 0
    fn: int = 0
    tp_prediccion: int = 0      # predicciones correctas (lado precisión)
    n_gold: int = 0             # hechos gold obligatorios en alcance
    fuera_de_alcance: int = 0
    errores: list[dict] = field(default_factory=list)

    def sumar(self, o: "Cuenta") -> None:
        self.tp += o.tp; self.fp += o.fp; self.fn += o.fn
        self.tp_prediccion += o.tp_prediccion; self.n_gold += o.n_gold
        self.fuera_de_alcance += o.fuera_de_alcance
        self.errores += o.errores

    @property
    def precision(self) -> float | None:
        d = self.tp_prediccion + self.fp
        return None if d == 0 else self.tp_prediccion / d

    @property
    def recobrado(self) -> float | None:
        d = self.tp + self.fn
        return None if d == 0 else self.tp / d

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recobrado
        if r is None:
            return None
        if p is None or p + r == 0:
            return 0.0  # salida vacía con gold no vacío: F1 = 0, nunca 100 %
        return 2 * p * r / (p + r)

    def informe(self, minimo: int, umbral: tuple[float, float] | None = None) -> dict:
        d: dict[str, Any] = {
            "tp": self.tp, "fp": self.fp, "fn": self.fn, "tp_prediccion": self.tp_prediccion,
            "n_gold": self.n_gold, "fuera_de_alcance": self.fuera_de_alcance,
            "precision": self.precision, "recobrado": self.recobrado, "f1": self.f1,
            "muestra_suficiente": self.n_gold >= minimo,
        }
        if self.n_gold < minimo:
            d["estado"] = "no evaluable"
            d["motivo"] = f"N/A: {self.n_gold} hechos gold < mínimo {minimo} (CRITERIOS §4.1)"
        elif umbral is not None:
            p, r = self.precision, self.recobrado
            ok = p is not None and r is not None and p >= umbral[0] and r >= umbral[1]
            d["estado"] = "conforme" if ok else "no conforme"
        if self.errores:
            d["errores"] = self.errores
        return d


def _sha(source_hash: str) -> str:
    return source_hash.removeprefix("sha256:")


#: Atribuciones cuyo contenido no es un hecho establecido (1.2.0 añade `rumor`).
_NO_FACTUALES = (AttributionKind.personaje, AttributionKind.fuente, AttributionKind.rumor)


def _factual(c) -> bool:
    """¿La afirmación se presenta como hecho establecido (no atribuida, rumor ni hipotética)?

    Desde 1.2.0, una postura declarada distinta de `afirma` («cree», «sospecha»…) tampoco lo es."""
    if c.modality != Modality.hecho:
        return False
    a = c.attribution
    if a is None:
        return True
    if a.kind in _NO_FACTUALES:
        return False
    return a.stance in (None, Postura.afirma)


def _postura(c) -> str | None:
    """Postura efectiva (regla del contrato): sin atribución, la del narrador (`afirma`)."""
    a = c.attribution
    if a is None:
        return Postura.afirma.value
    return atribucion_canonica(a.kind, a.speaker_entity_id, a.stance)["st"]


#: Clasificación de dos afirmaciones alineadas con el MISMO gold (ver `_Boveda._par_mismo_gold`).
#: Cuentan como FP (segunda predicción del mismo hecho) y como duplicado para CA-05:
DUPLICADOS_DEL_MOTOR = ("duplicada", "defecto_canonizacion_motor", "fallo_clave")
#: No son duplicado del motor: la segunda afirmación es correcta y distinta en el grafo.
NO_DUPLICADOS = ("subsuncion_temporal", "otro_ambito")


# --------------------------------------------------------------------------- predicción de una bóveda
class _Prediccion:
    """Une los lotes de una bóveda (los ids se comparten entre lotes)."""

    def __init__(self, lotes: list[KnowledgeBatch], chunks: Mapping[str, SourceChunk]) -> None:
        self.lotes = lotes
        self.entidades, self.menciones, self.claims, self.eventos, self.evidencias = {}, {}, {}, {}, {}
        self.lote_de: dict[str, str] = {}
        self.ambito_lote: dict[str, str | None] = {
            b.batch_id: b.ambito.ambito_id if b.ambito is not None else None for b in lotes}
        self._claves: dict[str, tuple[dict | None, str | None]] = {}
        self.violaciones: dict[str, list] = {}
        self.chunk_sha: dict[str, str] = {cid: _sha(ch.source_hash) for cid, ch in chunks.items()}
        for b in lotes:
            vs = validar_lote(b, {k: v for k, v in chunks.items() if k in self._chunks_de(b)} if chunks else None)
            self.violaciones[b.batch_id] = vs
            for coleccion, objs, clave in ((self.entidades, b.entities, "entity_id"),
                                           (self.menciones, b.mentions, "mention_id"),
                                           (self.claims, b.claims, "claim_id"),
                                           (self.eventos, b.events, "event_id"),
                                           (self.evidencias, b.evidences, "evidence_id")):
                for o in objs:
                    i = getattr(o, clave)
                    if i not in coleccion:
                        coleccion[i] = o
                        self.lote_de[i] = b.batch_id
            for e in b.evidences:
                self.chunk_sha.setdefault(e.chunk_id, _sha(e.source_hash))
        self.claims_participacion = {p.claim_id for ev in self.eventos.values() for p in ev.participants}
        self.ids_evento = {ev.event_id for ev in self.eventos.values()} | {
            e.entity_id for e in self.entidades.values() if e.is_event}

    @staticmethod
    def _chunks_de(b: KnowledgeBatch) -> set[str]:
        s = set(b.chunk_ids_processed) | set(b.chunk_ids_failed) | set(b.referenced_chunk_ids)
        return s | {e.chunk_id for e in b.evidences} | {m.chunk_id for m in b.mentions}

    def lote_valido(self, obj_id: str) -> bool:
        return not self.violaciones.get(self.lote_de.get(obj_id, ""), [])

    def en_etapa(self, etapa: str, obj_id: str, decision, evidence_ids: list[str]) -> bool:
        if etapa == "E1":
            return True
        if etapa == "E4":
            return es_publicable(decision) and self.lote_valido(obj_id)
        if decision.status != ClaimStatus.sustentado:
            return False
        anclada = bool(evidence_ids) and all(
            x in self.evidencias and self.evidencias[x].anchor_verified for x in evidence_ids)
        if not anclada:
            return False
        return etapa == "E2" or decision.auto_accepted

    def tramos_evidencia(self, evidence_ids: Iterable[str]) -> list[tuple[str, int | None, int | None]]:
        out = []
        for x in evidence_ids:
            e = self.evidencias.get(x)
            if e is not None:
                out.append((_sha(e.source_hash), e.char_start, e.char_end))
        return out

    def clave(self, cid: str) -> tuple[dict | None, str | None]:
        """(material, clave lógica) de una afirmación, SIEMPRE con el contrato y el ámbito de su lote.

        (None, None) si el contrato no puede calcularla (p. ej., id sin bóveda reconocible)."""
        if cid not in self._claves:
            cl, amb = self.claims[cid], self.ambito_lote.get(self.lote_de.get(cid, ""))
            try:
                self._claves[cid] = (material_clave_logica(cl, amb), clave_logica_afirmacion(cl, amb))
            except ValueError:
                self._claves[cid] = (None, None)
        return self._claves[cid]

    def tramo_mencion(self, mid: str) -> tuple[str, int, int] | None:
        m = self.menciones.get(mid)
        if m is None or m.char_start is None:
            return None
        sha = self.chunk_sha.get(m.chunk_id)
        return None if sha is None else (sha, m.char_start, m.char_end)


# --------------------------------------------------------------------------- comparación de una bóveda
class _Boveda:
    def __init__(self, gold: GoldBoveda, pred: _Prediccion, juez: RegistroJuez, minimo: int) -> None:
        self.g, self.p, self.juez, self.minimo = gold, pred, juez, minimo
        self.marcas: list[dict] = []   # errores detectados (fusiones, invertidas, homónimos…)
        # Clave lógica (1.2.0): afirmación -> clave interna del gold con la que se alinea, y pares
        # de afirmaciones alineadas con el mismo gold clasificados, por etapa.
        self.alineadas: dict[str, dict[str, str]] = defaultdict(dict)
        self.pares: dict[str, Counter] = defaultdict(Counter)
        # Código de calificador: True = solo coincidencia literal (cifra informativa); False = literal,
        # equivalentes declarados por el gold y, si no, juez (cifra que decide).
        self.calificador_literal = False
        self._alinear_menciones()
        self._alinear_entidades()
        self._alinear_eventos()

    # ---- utilidades
    def _marca(self, tipo: str, **datos) -> None:
        self.marcas.append({"tipo": tipo, "boveda": self.g.vault_id, **datos})

    def _alcance(self, tramos: list[tuple[str, int | None, int | None]]) -> bool:
        con_pos = [t for t in tramos if t[0] is not None]
        return not con_pos or any(self.g.en_alcance(sha, ini) for sha, ini, _ in con_pos)

    def _preguntar(self, tipo, pred: str, gold: str, ref_p="", ref_g="", contexto=None) -> bool:
        return self.juez.equivalente(ConsultaJuez(tipo, pred, gold, self.g.vault_id, ref_p, ref_g, contexto))

    # ---- menciones e identidades
    def _alinear_menciones(self) -> None:
        gold_m = defaultdict(list)
        for gid, ge in self.g.entidades.items():
            for (sha, i, f) in ge.menciones:
                gold_m[sha].append((i, f, gid))
        pares = []
        for mid, m in self.p.menciones.items():
            t = self.p.tramo_mencion(mid)
            if t is None:
                continue
            for (i, f, gid) in gold_m.get(t[0], []):
                s = solapan((t[1], t[2]), (i, f))
                if s > 0:
                    pares.append((-s, mid, (t[0], i, f, gid)))
        pares.sort()
        usadas_p, usadas_g = set(), set()
        self.mencion_gold: dict[str, tuple[str, int, int, str]] = {}
        for _, mid, gk in pares:
            if mid in usadas_p or gk in usadas_g:
                continue
            usadas_p.add(mid); usadas_g.add(gk)
            self.mencion_gold[mid] = gk

    def _alinear_entidades(self) -> None:
        self.entidad_gold: dict[str, str | None] = {}
        indice_nombres = defaultdict(set)
        for gid, ge in self.g.entidades.items():
            for n in ge.nombres:
                indice_nombres[n].add(gid)
        for eid in sorted(self.p.entidades):
            e = self.p.entidades[eid]
            if e.is_event:
                continue
            nombres = {norm(e.preferred_label)} | {norm(a.text) for a in e.aliases}
            nombres |= {norm(self.p.menciones[m].text) for m in e.mention_ids
                        if m in self.p.menciones and self.p.menciones[m].kind.value in ("nombre", "alias", "apodo", "titulo")}
            nombres.discard("")
            cand = set().union(*(indice_nombres.get(n, set()) for n in nombres)) if nombres else set()
            votos = Counter(self.mencion_gold[m][3] for m in e.mention_ids if m in self.mencion_gold)
            elegido: str | None = None
            if votos:
                if len(votos) > 1:
                    self._marca("fusion_incorrecta", entidad=eid, etiqueta=e.preferred_label,
                                gold=sorted(votos))
                en_cand = [g for g in votos if g in cand]
                if en_cand:
                    elegido = max(en_cand, key=lambda g: (votos[g], g))
                elif cand:
                    # El nombre apunta a una entidad y las menciones a otra: homónimo mal resuelto.
                    self._marca("identidad_incorrecta", entidad=eid, etiqueta=e.preferred_label,
                                por_nombre=sorted(cand), por_menciones=sorted(votos))
                else:
                    g = max(votos, key=lambda g: (votos[g], g))
                    if self._preguntar("entidad", e.preferred_label, self.g.entidades[g].nombre, eid, g):
                        elegido = g
                    else:
                        self._marca("entidad_pendiente_de_juez", entidad=eid, gold=g)
            elif cand:
                if len(cand) == 1:
                    elegido = next(iter(cand))
                else:
                    exactos = indice_nombres.get(norm(e.preferred_label), set())
                    if len(exactos) == 1:
                        elegido = next(iter(exactos))
                        self._marca("fusion_incorrecta", entidad=eid, etiqueta=e.preferred_label,
                                    gold=sorted(cand), motivo="sus nombres designan entidades distintas del gold")
                    else:
                        self._marca("homonimo_ambiguo", entidad=eid, etiqueta=e.preferred_label, gold=sorted(cand))
            if elegido is not None:
                ge = self.g.entidades[elegido]
                # Con tipo disputado entre anotadores (R5) vale cualquiera de los aceptados.
                comps = [tipos_compatibles(e.entity_type.label_es, t) for t in ge.tipos]
                comp = True if any(c is True for c in comps) else None
                if comp is None and not self._preguntar("tipo", e.entity_type.label_es, ge.tipo or "", eid, elegido):
                    self._marca("tipo_incompatible", entidad=eid, tipo_predicho=e.entity_type.label_es, gold=elegido,
                                tipo_gold=ge.tipo)
                    elegido = None
            self.entidad_gold[eid] = elegido

    def _tramos_entidad(self, e) -> list:
        t = [self.p.tramo_mencion(m) for m in e.mention_ids]
        return [x for x in t if x] + self.p.tramos_evidencia(e.evidence_ids)

    def contar_entidades(self, etapa: str) -> Cuenta:
        c = Cuenta()
        por_gold = defaultdict(list)
        for eid in sorted(self.p.entidades):
            e = self.p.entidades[eid]
            if e.is_event or not self.p.en_etapa(etapa, eid, e.decision, e.evidence_ids):
                continue
            g = self.entidad_gold.get(eid)
            if g is not None and not self.g.entidades[g].en_alcance:
                c.fuera_de_alcance += 1
            elif g is not None:
                por_gold[g].append(eid)
            elif not self._alcance(self._tramos_entidad(e)):
                c.fuera_de_alcance += 1
            else:
                c.fp += 1
                c.errores.append({"error": "entidad_sin_pareja", "id": eid, "etiqueta": e.preferred_label})
        for gid, ge in self.g.entidades.items():
            if not ge.en_alcance:
                continue
            c.n_gold += ge.obligatorio
            preds = por_gold.get(gid, [])
            if preds:
                c.tp += 1; c.tp_prediccion += 1
                for extra in preds[1:]:
                    c.fp += 1
                    c.errores.append({"error": "entidad_duplicada", "id": extra, "gold": gid})
            elif ge.obligatorio:
                c.fn += 1
                c.errores.append({"error": "entidad_faltante", "gold": gid, "nombre": ge.nombre})
        return c

    def contar_identidades(self, etapa: str) -> Cuenta:
        c = Cuenta()
        oro = defaultdict(list)
        for gid, ge in self.g.entidades.items():
            for (sha, i, f) in ge.menciones:
                if self.g.en_alcance(sha, i):
                    oro[gid].append((sha, i, f, gid))
        pares_gold, todos_gold = set(), set()
        for gid, ms in oro.items():
            pares = {frozenset(p) for p in combinations(sorted(set(ms)), 2)}
            todos_gold |= pares
            if self.g.entidades[gid].obligatorio:
                pares_gold |= pares
        validas = {k for ms in oro.values() for k in ms}
        pares_pred = set()
        for eid, e in self.p.entidades.items():
            if e.is_event or not self.p.en_etapa(etapa, eid, e.decision, e.evidence_ids):
                continue
            ks = sorted({self.mencion_gold[m] for m in e.mention_ids if m in self.mencion_gold} & validas)
            pares_pred |= {frozenset(p) for p in combinations(ks, 2)}
        c.n_gold = len(pares_gold)
        c.tp = len(pares_gold & pares_pred)
        c.tp_prediccion = len(pares_pred & todos_gold)
        malos = pares_pred - todos_gold
        c.fp = len(malos)
        c.fn = len(pares_gold - pares_pred)
        for p in sorted(malos, key=lambda x: sorted(x))[:50]:
            a, b = sorted(p)
            c.errores.append({"error": "par_fusionado_indebidamente", "gold": [a[3], b[3]],
                              "tramos": [[a[1], a[2]], [b[1], b[2]]]})
        if c.fn:
            c.errores.append({"error": "pares_no_agrupados", "n": c.fn})
        return c

    # ---- campos 1.2.0 (solo cuentan si el gold los anota)
    def _vigencia_ok(self, cl, gv, ref_g: str) -> bool:
        """Vigencia predicha frente a la del gold. Sin vigencia en alguno de los dos no se exige
        (gold v1 o subsunción temporal). Disjuntas según `periodos_comparables`: incorrecta sin
        consultar a nadie. Iguales en forma canónica (o en sus extremos si se solapan, o en su
        expresión original si no son disjuntas): correcta. Lo demás, al juez."""
        pv = cl.vigencia
        if gv is None or pv is None:
            return True
        comp = periodos_comparables(pv, gv)
        if comp == "disjuntos":
            return False
        tp, tg = tiempo_canonico(pv), tiempo_canonico(gv)
        if tp == tg or (comp == "solapan" and (tp["s"], tp["e"], tp["oe"]) == (tg["s"], tg["e"], tg["oe"])):
            return True
        if pv.original_text and gv.original_text and norm(pv.original_text) == norm(gv.original_text):
            return True
        return self._preguntar("vigencia", pv.original_text or "", gv.original_text or "", cl.claim_id, ref_g)

    def _calificadores_ok(self, cl, gq, equivalentes=None, ref_g: str = "") -> bool:
        """Multiconjunto de calificadores canónicos (`calificador_canonico`), sin depender del orden.
        La entidad de un calificador predicho se traduce a su pareja del gold antes de canonizar.

        El CÓDIGO se trata como el predicado: literal; si no, los equivalentes que declara el gold; si
        no, el juez (DP-16), sin saber de qué configuración viene el caso. La entidad y el valor (con
        unidad y comparador) siguen exactos en forma canónica: «al menos 12» y «12» nunca coinciden."""
        if gq is None:
            return True
        pred = [json.loads(calificador_canonico(Calificador.model_construct(
            code=q.code, label_es=q.label_es, value=q.value,
            entity_id=(self.entidad_gold.get(q.entity_id) or f"?{q.entity_id}") if q.entity_id else None)))
            for q in cl.qualifiers]
        gold = [json.loads(calificador_canonico(q)) for q in gq]
        if len(pred) != len(gold):
            return False
        clave = lambda m: json.dumps(m, sort_keys=True, ensure_ascii=False)  # noqa: E731
        if sorted(map(clave, pred)) == sorted(map(clave, gold)):
            return True
        if self.calificador_literal:
            return False
        equivalentes = equivalentes or {}

        def codigo_ok(pc: str, gc: str) -> bool:
            return pc == gc or norm(pc) in equivalentes.get(gc, ()) or \
                self._preguntar("calificador", pc, gc, "", ref_g)

        usados = [False] * len(pred)

        def asignar(i: int) -> bool:
            if i == len(gold):
                return True
            for j, pq in enumerate(pred):
                if not usados[j] and pq["e"] == gold[i]["e"] and pq["v"] == gold[i]["v"] \
                        and codigo_ok(pq["c"], gold[i]["c"]):
                    usados[j] = True
                    if asignar(i + 1):
                        return True
                    usados[j] = False
            return False
        return asignar(0)

    def _v12_ok(self, cl, g, marcas: list[str]) -> bool:
        """Postura, vigencia y calificadores del gold (GRelacion o GAtributo)."""
        if g.postura is not None and _postura(cl) != g.postura:
            marcas.append("postura_incorrecta"); return False
        if not self._vigencia_ok(cl, g.vigencia, g.clave):
            marcas.append("vigencia_incorrecta"); return False
        if not self._calificadores_ok(cl, g.calificadores, g.equivalentes_calificador, g.clave):
            marcas.append("calificador_incorrecto"); return False
        return True

    # ---- visibilidad (separada del F1 de conocimiento)
    def contar_visibilidad(self, etapa: str) -> Counter:
        """Pares alineados (predicción, gold con visibilidad anotada) clasificados por la restricción
        propuesta: correcta, omitida, más abierta que el gold, más cerrada o incomparable."""
        c: Counter = Counter()
        casos: list[dict] = []
        hechos = {x.clave: x for x in (*self.g.relaciones, *self.g.atributos)}
        pares = [(cid, hechos.get(gk), self.p.claims[cid]) for cid, gk in sorted(self.alineadas[etapa].items())]
        for eid in sorted(self.p.entidades):
            e, gid = self.p.entidades[eid], self.entidad_gold.get(eid)
            if gid is not None and not e.is_event and self.p.en_etapa(etapa, eid, e.decision, e.evidence_ids):
                pares.append((eid, self.g.entidades.get(gid), e))
        for oid, g, obj in pares:
            if g is None or g.visibilidad is None:
                continue
            rp = getattr(obj, "restriccion_propuesta", None)
            if rp is None:
                tipo = "omitida"
                if g.visibilidad != "general":
                    c["omitida_con_gold_restringido"] += 1
            else:
                tipo = {"igual": "correcta", "menor": "mas_abierta_que_el_gold", "mayor": "mas_cerrada_que_el_gold",
                        "incomparable": "incomparable"}[comparar_restriccion(rp.nivel, g.visibilidad)]
            c["n"] += 1
            c[tipo] += 1
            if tipo == "mas_abierta_que_el_gold":
                casos.append({"id": oid, "gold": getattr(g, "clave", getattr(g, "id", None)),
                              "propuesta": str(rp.nivel.value), "gold_nivel": g.visibilidad})
        c["_casos"] = casos   # type: ignore[assignment]
        return c

    # ---- clave lógica (1.2.0)
    @staticmethod
    def _clasificar_par(m1, k1, m2, k2) -> str:
        """Dos afirmaciones alineadas con el mismo gold. Material y clave, del contrato."""
        if m1 is None or m2 is None:
            return "duplicada"
        if m1["a"] != m2["a"]:
            return "otro_ambito"             # el mismo hecho en otro ámbito es otro hecho del grafo
        if k1 == k2:
            return "duplicada"
        if m1 == m2:
            return "fallo_clave"             # mismo material, claves distintas: la clave falla
        dif = {x for x in m1.keys() | m2.keys() if m1.get(x) != m2.get(x)}
        if dif == {"p"}:
            return "defecto_canonizacion_motor"
        if dif == {"vig"} and (m1["vig"] is None) != (m2["vig"] is None):
            return "subsuncion_temporal"
        return "duplicada"

    _PRIORIDAD_PAR = ("duplicada", "fallo_clave", "defecto_canonizacion_motor", "subsuncion_temporal", "otro_ambito")

    def _par_mismo_gold(self, etapa: str, cid: str, previas: list[str]) -> tuple[str, str]:
        m2, k2 = self.p.clave(cid)
        tipos = [(self._clasificar_par(*self.p.clave(x), m2, k2), x) for x in previas]
        tipo, previa = min(tipos, key=lambda t: self._PRIORIDAD_PAR.index(t[0]))
        self.pares[etapa][tipo] += 1
        return tipo, previa

    def _segunda(self, c: "Cuenta", etapa: str, cid: str, gclave: str, previas: list[str],
                 err_dup: str, desc: dict) -> None:
        """Segunda afirmación alineada con un gold ya tomado."""
        tipo, previa = self._par_mismo_gold(etapa, cid, previas)
        if tipo in NO_DUPLICADOS:
            c.tp_prediccion += 1                 # correcta y distinta en el grafo; no suma recobrado
            c.errores.append({"error": tipo, **desc, "gold": gclave, "previa": previa})
            self._marca(tipo, etapa=etapa, afirmacion=cid, previa=previa)
            return
        c.fp += 1
        if tipo == "duplicada":   # mismo registro que el comparador 1.0.0
            c.errores.append({"error": err_dup, **desc, **({"gold": gclave} if err_dup == "relacion_duplicada" else {})})
        else:
            c.errores.append({"error": tipo, **desc, "gold": gclave, "previa": previa})
            self._marca(tipo, etapa=etapa, afirmacion=cid, previa=previa)

    def analizar_claves(self, etapa: str) -> dict:
        """Colisión de clave: afirmaciones alineadas con golds DISTINTOS que comparten clave (debe ser 0)."""
        por_clave: dict[str, set[str]] = defaultdict(set)
        sin_clave = 0
        for cid, gclave in self.alineadas[etapa].items():
            k = self.p.clave(cid)[1]
            if k is None:
                sin_clave += 1
            else:
                por_clave[k].add(gclave)
        casos = [{"clave": k, "gold": sorted(gs)} for k, gs in sorted(por_clave.items()) if len(gs) > 1]
        for caso in casos:
            self._marca("colision_clave", etapa=etapa, **caso)
        return {"colision_clave": sum(len(x["gold"]) - 1 for x in casos), "casos_colision": casos,
                "afirmaciones_sin_clave": sin_clave,
                "pares_mismo_gold": {t: self.pares[etapa].get(t, 0) for t in self._PRIORIDAD_PAR}}

    # ---- relaciones y atributos
    def _nombres_predicado(self, cl) -> set[str]:
        return {norm(cl.predicate.label_es), norm(cl.predicate.code)} - {""}

    def _coincide_relacion(self, cl, s: str | None, o: str | None):
        """Devuelve (relación gold | None, marcas)."""
        if s is None or o is None:
            return None, ["extremo_sin_pareja"]
        nombres = self._nombres_predicado(cl)
        pol, fac = cl.polarity.value, _factual(cl)
        marcas: list[str] = []
        directas = [r for r in self.g.relaciones if (r.sujeto, r.objeto) == (s, o)]
        cruzadas = [r for r in self.g.relaciones if (r.sujeto, r.objeto) == (o, s)]

        def verdad(r) -> bool:
            if r.polaridad is not None and r.polaridad != pol:
                marcas.append("polaridad_incorrecta"); return False
            if r.postura is not None and _postura(cl) != r.postura:
                marcas.append("postura_incorrecta"); return False
            if r.factual is not None and r.factual != fac:
                marcas.append("modalidad_incorrecta"); return False
            return self._v12_ok(cl, r, marcas)

        for usar_juez in (False, True):
            for r in directas:
                ok = bool(nombres & r.predicados) or (
                    usar_juez and self._preguntar("predicado", cl.predicate.label_es, r.etiqueta, cl.claim_id, r.clave))
                if ok and verdad(r):
                    return r, marcas
            if not usar_juez:
                for r in cruzadas:
                    if (nombres & r.inversos or (r.simetrica and nombres & r.predicados)) and verdad(r):
                        return r, marcas
        if any(nombres & r.predicados and not r.simetrica for r in cruzadas):
            marcas.append("relacion_invertida")
        return None, marcas

    def _negativo_violado(self, cl, s, o_val) -> bool:
        if cl.polarity.value != "afirmativa" or not _factual(cl):
            return False
        nombres = self._nombres_predicado(cl)
        return any(ns == s and np in nombres and (no == o_val or norm(no) == norm(o_val or ""))
                   for (ns, np, no) in self.g.negativos)

    def contar_relaciones(self, etapa: str) -> Cuenta:
        c = Cuenta()
        tomadas: dict[str, list[str]] = {}
        for cid in sorted(self.p.claims):
            cl = self.p.claims[cid]
            if cl.object_entity_id is None or cid in self.p.claims_participacion \
                    or cl.object_entity_id in self.p.ids_evento:
                continue
            if not self.p.en_etapa(etapa, cid, cl.decision, cl.evidence_ids):
                continue
            s, o = self.entidad_gold.get(cl.subject_id), self.entidad_gold.get(cl.object_entity_id)
            r, marcas = self._coincide_relacion(cl, s, o)
            desc = {"id": cid, "sujeto": s, "predicado": cl.predicate.label_es, "objeto": o,
                    "polaridad": cl.polarity.value}
            if r is not None and not r.en_alcance:
                c.fuera_de_alcance += 1
                continue
            if r is not None:
                self.alineadas[etapa][cid] = r.clave
                if r.clave not in tomadas:
                    tomadas[r.clave] = [cid]
                    c.tp_prediccion += 1
                else:
                    self._segunda(c, etapa, cid, r.clave, tomadas[r.clave], "relacion_duplicada", desc)
                    tomadas[r.clave].append(cid)
                continue
            if not self._alcance(self.p.tramos_evidencia(cl.evidence_ids)):
                c.fuera_de_alcance += 1
                continue
            c.fp += 1
            if self._negativo_violado(cl, s, o):
                marcas.append("negativo_violado")
            c.errores.append({"error": "relacion_sin_pareja", **desc, "marcas": sorted(set(marcas))})
            for m in sorted(set(marcas) - {"extremo_sin_pareja"}):
                self._marca(m, etapa=etapa, afirmacion=cid)
        for r in self.g.relaciones:
            if not r.en_alcance:
                continue
            c.n_gold += r.obligatorio
            if r.clave in tomadas:
                c.tp += 1
            elif r.obligatorio:
                c.fn += 1
                c.errores.append({"error": "relacion_faltante", "gold": r.clave})
        return c

    def _valor_igual(self, v, gv, gunidad) -> bool:
        gn = numero(gv)
        pn = v.number if v.number is not None else numero(v.original_text)
        if gn is not None and pn is not None:
            return abs(gn - pn) < 1e-9 and (not gunidad or not v.unit or norm(gunidad) == norm(v.unit))
        textos = {norm(v.original_text), norm(v.text_es)} - {""}
        return norm(str(gv)) in textos

    def contar_atributos(self, etapa: str) -> Cuenta:
        c = Cuenta()
        tomadas: dict[str, list[str]] = {}
        for cid in sorted(self.p.claims):
            cl = self.p.claims[cid]
            if cl.object_value is None or not self.p.en_etapa(etapa, cid, cl.decision, cl.evidence_ids):
                continue
            s = self.entidad_gold.get(cl.subject_id)
            cands = [a for a in self.g.atributos if a.sujeto == s] if s else []
            elegido = None
            marcas: list[str] = []
            # La polaridad del atributo (afirmativa salvo relación negada con valor) debe coincidir. Antes
            # de 1.1.0 solo se emparejaban afirmaciones afirmativas: un atributo negado no podía coincidir.
            for usar_juez in (False, True):
                for a in cands:
                    nombre_ok = any(norm(n) == norm(a.atributo) or contiene_secuencia(n, a.atributo)
                                    or contiene_secuencia(a.atributo, n)
                                    for n in (cl.predicate.label_es, cl.predicate.code))
                    valor_ok = self._valor_igual(cl.object_value, a.valor, a.unidad)
                    if a.polaridad != cl.polarity.value:
                        if nombre_ok and valor_ok and not usar_juez:
                            marcas.append("polaridad_incorrecta")
                        continue
                    if usar_juez:
                        nombre_ok = nombre_ok or self._preguntar("atributo", cl.predicate.label_es, a.atributo, cid, a.clave)
                        valor_ok = valor_ok or (nombre_ok and self._preguntar(
                            "valor", cl.object_value.original_text, str(a.valor), cid, a.clave))
                    if nombre_ok and valor_ok and self._v12_ok(cl, a, marcas):
                        elegido = a; break
                if elegido:
                    break
            desc = {"id": cid, "sujeto": s, "atributo": cl.predicate.label_es,
                    "valor": cl.object_value.original_text}
            if elegido is not None and not elegido.en_alcance:
                c.fuera_de_alcance += 1
            elif elegido is not None:
                self.alineadas[etapa][cid] = elegido.clave
                if elegido.clave not in tomadas:
                    tomadas[elegido.clave] = [cid]; c.tp_prediccion += 1
                else:
                    self._segunda(c, etapa, cid, elegido.clave, tomadas[elegido.clave], "atributo_duplicado", desc)
                    tomadas[elegido.clave].append(cid)
            elif not self._alcance(self.p.tramos_evidencia(cl.evidence_ids)):
                c.fuera_de_alcance += 1
            else:
                c.fp += 1
                if self._negativo_violado(cl, s, cl.object_value.original_text):
                    self._marca("negativo_violado", etapa=etapa, afirmacion=cid)
                for mc in sorted(set(marcas)):
                    self._marca(mc, etapa=etapa, afirmacion=cid)
                c.errores.append({"error": "atributo_sin_pareja", **desc})
        for a in self.g.atributos:
            if not a.en_alcance:
                continue
            c.n_gold += a.obligatorio
            if a.clave in tomadas:
                c.tp += 1
            elif a.obligatorio:
                c.fn += 1
                c.errores.append({"error": "atributo_faltante", "gold": a.clave})
        return c

    # ---- eventos y cronología
    def _tramos_evento(self, ev) -> list:
        ids = list(ev.evidence_ids)
        for cid in ev.claim_ids + [p.claim_id for p in ev.participants]:
            if cid in self.p.claims:
                ids += self.p.claims[cid].evidence_ids
        return self.p.tramos_evidencia(ids)

    def _alinear_eventos(self) -> None:
        self.evento_gold: dict[str, str | None] = {}
        for vid in sorted(self.p.eventos):
            ev = self.p.eventos[vid]
            ent = self.p.entidades.get(vid)
            etiqueta = ent.preferred_label if ent else ""
            parts = {self.entidad_gold.get(p.entity_id) for p in ev.participants} - {None}
            tramos = self._tramos_evento(ev)
            mejor, puntos = None, (-1, -1)
            por_tramo = []
            for gid, ge in self.g.eventos.items():
                sol = sum(solapan((a1, b1), (a2, b2)) for (s1, a1, b1) in tramos for (s2, a2, b2) in ge.evidencias
                          if s1 == s2 and None not in (a1, b1, a2, b2))
                if sol > 0:
                    por_tramo.append(gid)
                    comunes = len(parts & ge.participantes)
                    if (comunes > 0 or not ge.participantes) and (comunes, sol) > puntos:
                        mejor, puntos = gid, (comunes, sol)
            if mejor is None:
                exactos = [g for g, ge in self.g.eventos.items() if etiqueta and norm(ge.descripcion) == norm(etiqueta)]
                if len(exactos) == 1:
                    mejor = exactos[0]
                else:
                    for gid in sorted(por_tramo):
                        if self._preguntar("evento", etiqueta, self.g.eventos[gid].descripcion, vid, gid):
                            mejor = gid; break
            self.evento_gold[vid] = mejor

    def contar_eventos(self, etapa: str) -> tuple[Cuenta, dict]:
        c = Cuenta()
        detalle = Counter()
        por_gold = defaultdict(list)
        for vid in sorted(self.p.eventos):
            ev = self.p.eventos[vid]
            if not self.p.en_etapa(etapa, vid, ev.decision, ev.evidence_ids):
                continue
            g = self.evento_gold.get(vid)
            if g is not None and not self.g.eventos[g].en_alcance:
                c.fuera_de_alcance += 1
            elif g is not None:
                por_gold[g].append(vid)
            elif not self._alcance(self._tramos_evento(ev)):
                c.fuera_de_alcance += 1
            else:
                c.fp += 1
                c.errores.append({"error": "evento_sin_pareja", "id": vid})
        for gid, ge in self.g.eventos.items():
            if not ge.en_alcance:
                continue
            c.n_gold += ge.obligatorio
            preds = por_gold.get(gid, [])
            if not preds:
                if ge.obligatorio:
                    c.fn += 1
                    c.errores.append({"error": "evento_faltante", "gold": gid})
                continue
            c.tp += 1; c.tp_prediccion += 1
            for extra in preds[1:]:
                c.fp += 1
                c.errores.append({"error": "evento_duplicado", "id": extra, "gold": gid})
            ev = self.p.eventos[preds[0]]
            parts = {self.entidad_gold.get(p.entity_id) for p in ev.participants}
            detalle["participantes_tp"] += len(parts & ge.participantes)
            detalle["participantes_fp"] += len(parts - ge.participantes)
            detalle["participantes_fn"] += len(ge.participantes - parts)
            if ge.lugar is not None:
                lugar = self.entidad_gold.get(ev.place_entity_id) if ev.place_entity_id else None
                detalle["lugar_correcto" if lugar == ge.lugar else "lugar_incorrecto_o_ausente"] += 1
            t = ev.time
            if ge.tiempo is None and t is not None and (t.start or t.end):
                detalle["tiempo_inventado"] += 1
                self._marca("tiempo_inventado", etapa=etapa, evento=preds[0])
        return c, dict(detalle)

    def contar_cronologia(self, etapa: str) -> Cuenta:
        c = Cuenta()
        oro = {(a, b) for a, b, _ in self.g.cronologia}
        cierre = _clausura(oro)
        en_etapa = {vid for vid, ev in self.p.eventos.items()
                    if self.p.en_etapa(etapa, vid, ev.decision, ev.evidence_ids)}
        crudos = []
        for vid in sorted(en_etapa):
            t = self.p.eventos[vid].time
            if t and t.relative_to_id and t.relation and t.relative_to_id in en_etapa \
                    and t.relation.value in ("antes", "despues"):
                crudos.append((vid, t.relative_to_id) if t.relation.value == "antes" else (t.relative_to_id, vid))
        # Orden derivado de fechas exactas gregorianas, solo para pares que el gold pregunta.
        inv = defaultdict(list)
        for vid in en_etapa:
            inv[self.evento_gold.get(vid)].append(vid)
        for (ga, gb) in oro:
            for va in inv.get(ga, []):
                for vb in inv.get(gb, []):
                    fa, fb = _fecha(self.p.eventos[va].time), _fecha(self.p.eventos[vb].time)
                    if fa and fb and fa != fb:
                        crudos.append((va, vb) if fa < fb else (vb, va))
        pares_pred = {(self.evento_gold.get(a), self.evento_gold.get(b)) for a, b in crudos}
        for (ga, gb) in sorted(pares_pred, key=str):
            if ga is not None and gb is not None and (ga, gb) in cierre:
                c.tp_prediccion += 1
            else:
                c.fp += 1
                inv_ = ga is not None and gb is not None and (gb, ga) in cierre
                c.errores.append({"error": "cronologia_invertida" if inv_ else "cronologia_sin_pareja",
                                  "antes": ga, "despues": gb})
                if inv_:
                    self._marca("cronologia_invertida", etapa=etapa, antes=ga, despues=gb)
        cierre_pred = _clausura({p for p in pares_pred if None not in p})
        for (a, b, ob) in self.g.cronologia:
            c.n_gold += ob
            if (a, b) in cierre_pred:
                c.tp += 1
            elif ob:
                c.fn += 1
                c.errores.append({"error": "cronologia_faltante", "antes": a, "despues": b})
        return c


def _clausura(pares: set[tuple[str, str]]) -> set[tuple[str, str]]:
    suc = defaultdict(set)
    for a, b in pares:
        suc[a].add(b)
    cierre = set()
    for a in list(suc):
        pila, vistos = list(suc[a]), set()
        while pila:
            x = pila.pop()
            if x in vistos:
                continue
            vistos.add(x); cierre.add((a, x)); pila.extend(suc.get(x, ()))
    return cierre


def _fecha(t) -> str | None:
    if t is None or t.precision.value != "exacta" or norm(t.calendar) != "gregoriano" or not t.start:
        return None
    return t.start if re.fullmatch(r"-?\d{4}(-\d{2}(-\d{2})?)?", t.start) else None


# --------------------------------------------------------------------------- API
def _sin_errores(d: dict) -> dict:
    d.pop("errores", None)
    return d


def _informe_visibilidad(c: Counter, casos: list, minimo: int) -> dict:
    """Visibilidad propuesta frente a la del gold, APARTE del F1 de conocimiento. Lo que deja más
    abierto que el gold va destacado (`ALERTA_mas_abierta_que_el_gold`): es una fuga potencial."""
    n = c.get("n", 0)
    out = {"n": n, "estado": "evaluable" if n >= minimo else "no evaluable",
           "ALERTA_mas_abierta_que_el_gold": {"n": c.get("mas_abierta_que_el_gold", 0), "casos": casos},
           "correcta": c.get("correcta", 0), "omitida": c.get("omitida", 0),
           "omitida_con_gold_restringido": c.get("omitida_con_gold_restringido", 0),
           "mas_cerrada_que_el_gold": c.get("mas_cerrada_que_el_gold", 0), "incomparable": c.get("incomparable", 0)}
    if n >= minimo:
        out["tasa_correcta"] = round(out["correcta"] / n, 4)
        out["tasa_mas_abierta"] = round(out["ALERTA_mas_abierta_que_el_gold"]["n"] / n, 4)
    return out


def comparar(golds: list[GoldBoveda], lotes: Iterable[KnowledgeBatch], *,
             chunks: Iterable[SourceChunk] = (), textos: Mapping[str, str] | None = None,
             juez: JuezEquivalencia | None = None, asignacion: Mapping[str, str] | None = None,
             documentos_extra: Mapping[str, Iterable[str]] | None = None, minimo: int = MINIMO_H1) -> dict:
    """Compara lotes con el gold y devuelve el informe (dict serializable a JSON).

    - `asignacion`: vault_id del lote -> vault_id del gold (por defecto, el mismo).
    - `textos`: sha256 (hex) -> texto normalizado del documento, para recomprobar
      cada cita de forma independiente (CA-02). Sin textos, se declara no verificado.
    - `chunks`: fragmentos entregados (anclaje del contrato y falsos completos, CA-06).
    - `documentos_extra`: vault del gold -> sha256 de documentos de la bóveda sin gold.
    """
    from .comprobaciones import condiciones  # evita ciclo

    lotes = list(lotes)
    juez = juez or JuezNulo()
    comprobar_independencia(juez, {m.model for b in lotes for m in b.engine.models})
    registro = RegistroJuez(juez)
    asignacion = dict(asignacion or {})
    chunks_d = {c.chunk_id: c for c in chunks}
    por_vault = defaultdict(list)
    for b in lotes:
        por_vault[asignacion.get(b.vault_id, b.vault_id)].append(b)
    golds_d = {g.vault_id: g for g in golds}

    totales = {e: {cat: defaultdict(Cuenta) for cat in CATEGORIAS + ("aceptado_automaticamente",)} for e in ETAPAS}
    por_boveda: dict[str, dict] = {}
    detalle_eventos: dict[str, dict] = {}
    marcas: list[dict] = []
    preds: dict[str, _Prediccion] = {}
    clave_logica: dict[str, dict] = {}
    literal = {e: {cat: defaultdict(Cuenta) for cat in ("relaciones", "atributos")} for e in ETAPAS}
    visib = {e: Counter() for e in ETAPAS}
    casos_abierta: dict[str, list] = {e: [] for e in ETAPAS}
    for vid, g in sorted(golds_d.items()):
        p = _Prediccion(por_vault.get(vid, []), chunks_d)
        preds[vid] = p
        bov = _Boveda(g, p, registro, minimo)
        por_boveda[vid] = {"ambito": g.ambito, "particion": g.particion, "exhaustivo": g.exhaustivo,
                           "lotes": [b.batch_id for b in p.lotes], "etapas": {}}
        for etapa in ETAPAS:
            cuentas = {"entidades": bov.contar_entidades(etapa), "identidades": bov.contar_identidades(etapa),
                       "relaciones": bov.contar_relaciones(etapa), "atributos": bov.contar_atributos(etapa)}
            cuentas["eventos"], det = bov.contar_eventos(etapa)
            cuentas["cronologia"] = bov.contar_cronologia(etapa)
            claves = bov.analizar_claves(etapa)
            v = bov.contar_visibilidad(etapa)
            casos_abierta[etapa] += [{"boveda": vid, **x} for x in v.pop("_casos")]
            visib[etapa].update(v)
            # Cifra literal del código de calificador (informativa): se recuenta sin equivalencia y se
            # restaura el estado, para que las marcas y la clave lógica sean las de la cifra que decide.
            copia = (dict(bov.alineadas[etapa]), len(bov.marcas), Counter(bov.pares[etapa]))
            bov.calificador_literal = True
            for cat, cu in (("relaciones", bov.contar_relaciones(etapa)), ("atributos", bov.contar_atributos(etapa))):
                for clave in ("conjunto", f"ambito:{g.ambito}"):
                    literal[etapa][cat][clave].sumar(cu)
            bov.calificador_literal = False
            bov.alineadas[etapa], bov.pares[etapa] = copia[0], copia[2]
            del bov.marcas[copia[1]:]
            por_boveda[vid].setdefault("clave_logica", {})[etapa] = claves
            tot = clave_logica.setdefault(etapa, {"colision_clave": 0, "pares_mismo_gold": Counter()})
            tot["colision_clave"] += claves["colision_clave"]
            tot["pares_mismo_gold"].update(claves["pares_mismo_gold"])
            detalle_eventos.setdefault(vid, {})[etapa] = det
            auto = Cuenta()
            for cat in ("entidades", "relaciones", "atributos", "eventos"):
                auto.sumar(cuentas[cat])
            cuentas["aceptado_automaticamente"] = auto
            por_boveda[vid]["etapas"][etapa] = {cat: cu.informe(minimo, UMBRALES.get(cat)) for cat, cu in cuentas.items()}
            for cat, cu in cuentas.items():
                for clave in ("conjunto", f"ambito:{g.ambito}"):
                    totales[etapa][cat][clave].sumar(cu)
        marcas += bov.marcas
        if not p.lotes:
            marcas.append({"tipo": "boveda_sin_prediccion", "boveda": vid,
                           "nota": "no se excluye: todo el gold cuenta como FN"})
    sin_gold = sorted(set(por_vault) - set(golds_d))

    metricas = {}
    for etapa in ETAPAS:
        metricas[etapa] = {}
        for cat, grupos in totales[etapa].items():
            umbral = None if cat == "aceptado_automaticamente" or etapa != "E4" else UMBRALES[cat]
            metricas[etapa][cat] = {k: cu.informe(minimo, umbral) for k, cu in sorted(grupos.items())}
            for d in metricas[etapa][cat].values():
                d.pop("errores", None)  # el detalle va por bóveda
            if cat == "aceptado_automaticamente" and etapa == "E3":
                for d in metricas[etapa][cat].values():
                    d["cobertura_final"] = d["recobrado"]
                    if d["muestra_suficiente"]:
                        p = d["precision"]
                        d["estado"] = "conforme" if p is not None and p >= PRECISION_AUTOACEPTADO else "no conforme"

    informe = {
        "comparador": {"version": VERSION_COMPARADOR, "criterios": VERSION_CRITERIOS, "minimo_por_categoria": minimo,
                       "juez": {"id": juez.juez_id, "modelo": juez.modelo}},
        "gold": {g.vault_id: {"sha256": g.sha_gold, "ambito": g.ambito, "particion": g.particion,
                              "referencia": "validada" if g.revisado else "provisional (no apto para declarar H1)"}
                 for g in golds},
        "apto_para_declarar_h1": bool(golds) and all(g.revisado for g in golds),
        "lotes_sin_gold": sin_gold,
        "metricas": metricas,
        "por_boveda": por_boveda,
        "detalle_eventos": detalle_eventos,
        "marcas": marcas,
        "juez": {"veredictos": registro.veredictos, "pendientes": len(registro.pendientes())},
        "fraccion_e4_autoaceptada": _fraccion_auto(preds),
        "clave_logica": {e: {"colision_clave": d["colision_clave"],
                             "pares_mismo_gold": {t: d["pares_mismo_gold"].get(t, 0) for t in _Boveda._PRIORIDAD_PAR}}
                         for e, d in clave_logica.items()},
    }
    informe["calificador_codigo"] = {
        "decide": "con_equivalencia",
        "regla": "código literal; si no, equivalentes declarados en el gold; si no, juez sin conocer la "
                 "configuración. Entidad, valor, unidad y comparador, exactos en forma canónica.",
        "literal": {e: {cat: {k: _sin_errores(cu.informe(minimo, UMBRALES[cat] if e == "E4" else None)) for k, cu in sorted(gr.items())}
                        for cat, gr in literal[e].items()} for e in ETAPAS},
        "con_equivalencia": {e: {cat: metricas[e][cat] for cat in ("relaciones", "atributos")} for e in ETAPAS},
        "consultas_al_juez": sum(1 for x in registro.veredictos if x["tipo"] == "calificador"),
    }
    informe["visibilidad"] = {e: _informe_visibilidad(visib[e], casos_abierta[e], minimo) for e in ETAPAS}
    informe["condiciones"] = condiciones(golds_d, preds, lotes, asignacion, chunks_d, textos,
                                         documentos_extra or {}, informe)
    return informe


def _fraccion_auto(preds: Mapping[str, _Prediccion]) -> float | None:
    total = auto = 0
    for p in preds.values():
        objs = [(i, o.decision) for i, o in p.entidades.items()] + [(i, o.decision) for i, o in p.claims.items()] \
            + [(i, o.decision) for i, o in p.eventos.items()]
        for i, d in objs:
            if p.en_etapa("E4", i, d, []):
                total += 1
                auto += bool(d.auto_accepted)
    return None if total == 0 else auto / total
