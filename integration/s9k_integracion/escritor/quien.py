"""Qué ve quien da una orden, para que la respuesta no cambie por algo que no ve.

`lectores` (en `apply_correction`, `alcance_de` y `alcance_de_deshacer`): los contextos con los que se le enseñan las cosas a esa
persona, uno por ámbito que alcanza. Los calcula quien autentica, desde la sesión; nunca llegan con la petición. Con ellos:

- «lo publicado ha cambiado» solo cuenta lo que ve o veía cuando miró, y con sus palabras: citas y fuentes que ve;
- el alcance, el recibo y los motivos no nombran nada que no vea;
- decidir de una vez no abre lo que no ve, y deshacer deja cerrado lo que otra orden que no ve cerró después;
- lo que la orden le hace a algo que no ve queda en un aviso (`SIN_VERLO`), con el nivel de esas piezas, para quien sí las ve.

Sin ellos no se sabe qué ve: cuenta todo, y el recibo y la corrección lo dicen (`sin_lectores`).
"""
from __future__ import annotations

import json
from typing import Iterable, Mapping, Sequence

from s9k_contrato.comun import ElementoRef, NivelVisibilidad as N, combinar_restrictivo
from s9k_contrato.ids import prefijo_de
from s9k_contrato.publicacion import Correction, CorrectionOp
from s9k_contrato.web import ContextoLector, decidir_visibilidad

from . import modelo as M
from .apoyos import sin_notas
from .contexto import ETIQUETA_DE, SIN_VERLO, Contexto, clave_elemento, mas_permisivo
from .estado import Borrador, Registro
from .lectura import concedida, estado_de
from .niveles import apoyos_de, apoyos_vistos, como_la_ve, con_el_nivel_de, de_lectura, el_menos_cerrado, la_que_se_ensena, palabras, sostenida_para
from .ocultacion import libre

#: Propiedades que no se leen: cambiar solo estas no es un cambio para nadie.
DE_CONTROL = frozenset({"hereda_de", "cautela_de", "decidido_de", "decidido_cautela", "nivel_humano", "en_bloque", "ya_visible",
                        "en_espera", "niveles_origen", "nivel_sin_fusion", "nivel_propio", "fusion_revision", "union_revision",
                        "union_aparte", "absorbida_en", "motivo_estado", "fundida_con", "dicha_en", "nota_de", "personal", "aportes", "union_retirada",
                        "copia_de", "copia_revision", "antes_de_copiar", "dicha_siendo_una",
                        *M.DE_REPASO})
#: Tampoco se leen, y pueden cambiar por otra pieza que no se ve (se le une, se liga a ella).
DE_OTRAS = frozenset({"clave_logica", "clave_sin_tiempo", "claves_anteriores", "clave_par", "precisa_a"})
_ELEMENTOS = frozenset(ETIQUETA_DE.values())
#: Lo que se dice de una entidad, además de sus nombres.
DE_ELLA = ((M.DESCRIPCION, "titular_id"), (M.AFIRMACION, "referidos"), (M.EVENTO, "referidos"), (M.EQUIVALENCIA, "entidades"))


class QuienOrdena:
    """`b`: el estado que se mira. `vio`: la revisión que se le enseñó; entonces también vale lo que veía en ella."""

    def __init__(self, b: Borrador, lectores: Sequence[ContextoLector] | None, vio: int | None = None) -> None:
        self._b, self._lectores, self._vio = b, lectores, vio
        self._sabido: dict[tuple[str, str], bool] = {}

    @property
    def consta(self) -> bool:
        return self._lectores is not None

    def registro(self, etiqueta: str, ident: str) -> Registro | None:
        return self._b.nodo(etiqueta, ident)

    def ve(self, etiqueta: str, ident: str) -> bool:
        """Por su nivel y por el de aquello sin lo que no se le enseñaría. No mira si sigue vigente: que se retire también lo nota."""
        if self._lectores is None:
            return True
        clave = etiqueta, ident
        if clave not in self._sabido:
            self._sabido[clave] = False                      # mientras se mira, por si se refieren una a otra
            r = self._b.nodo(etiqueta, ident)
            self._sabido[clave] = r is not None and self._ve(etiqueta, r)
        return self._sabido[clave]

    def _ve(self, etiqueta: str, r: Registro) -> bool:
        if etiqueta == M.CLAVE_HISTORICA:                    # estas dos no se le enseñan a nadie, pero hablan de algo que sí
            return self.ve(M.AFIRMACION, r["registro_id"])
        if etiqueta == M.BLOQUEO_FUSION:
            return all(self.ve(M.ENTIDAD, i) for i in r["entidades"])
        if etiqueta == M.APOYO:
            return self.ve(M.AFIRMACION, r["afirmacion_id"]) and self._todas(r["evidencias_conjuntas"])
        if etiqueta == M.PARTICIPACION:
            return self.ve(M.EVENTO, r["evento_id"]) and self.ve(M.ENTIDAD, r["entidad_id"]) and self._alguna(r)
        if etiqueta == M.CONTRADICCION:
            return all(self.ve(M.AFIRMACION, i) for i in r["afirmaciones"]) and self._alguna(r)
        if etiqueta in M.CON_APOYOS:                         # por cualquiera de sus apoyos
            return self._referidos(r.get("entidades") or r.get("referidos") or [r["titular_id"]]) and (
                any(concedida(self._b, r, x) for x in self._lectores or ())
                or sostenida_para(self._b, r, self._alcanza, lambda i: self.ve(M.EVIDENCIA, i)))
        if etiqueta not in _ELEMENTOS or not self._alcanza(r):     # la contabilidad del escritor no se le enseña a nadie
            return False
        if etiqueta == M.ENTIDAD:
            return any(self._alcanza(n) for n in _nombres(self._b, r))
        if etiqueta == M.NOMBRE:
            return self.ve(M.ENTIDAD, r["titular_id"])
        if etiqueta == M.EVENTO:
            return self._referidos(r["referidos"]) and self._alguna(r)
        return True

    def nivel_visto(self, etiqueta: str, r: Registro | None) -> str | None:
        """El nivel con que se le puede enseñar. El de lo que se sostiene en sus apoyos puede venir de uno que no ve: para quien ordena
        es el del menos cerrado de los que ve; None, si no ve ninguno (se lo revelaron)."""
        if r is None or not self.consta or etiqueta not in M.CON_APOYOS or not libre(r):
            return (r or {}).get("nivel")
        return (como_la_ve(self._b, r, self._alcanza, lambda i: self.ve(M.EVIDENCIA, i)) or {}).get("nivel")

    def le_cambia_el_nivel(self, etiqueta: str, r: Registro, ajenas: set[int]) -> bool:
        """De una pieza que tiene el nivel de sus apoyos: ¿es otro, para quien ordena, por algo de esas revisiones? Se compara el que ve
        hoy con el que vería sin ellas: el de la pieza puede cambiar por una fuente que no ve, y decírselo la delataría."""
        b, sin, nuevas = self._b, {}, set()

        def suyas(x: Registro) -> list[Registro]:
            return sorted((c for c in b.buscar(M.CLASIFICACION, "elemento_clave", [x["elemento_clave"]]) if c["registro_id"] == x["id"]),
                          key=lambda c: (c["revision"], c["orden"]))
        hoy, apoyos = self.nivel_visto(etiqueta, r), apoyos_de(de_lectura(b), r)
        if (historia := suyas(r)) and historia[0]["revision"] in ajenas:
            return hoy is not None                           # acaba de nacer
        for i in {i for a in apoyos for i in a.citas}:
            historia = suyas(b.nodo(M.EVIDENCIA, i))                                                   # type: ignore[arg-type]
            otras = [c for c in historia if c["revision"] not in ajenas]
            if not otras:
                nuevas.add(i)
            elif len(otras) < len(historia):
                sin[i] = N(otras[-1]["nivel"])
        nuevos = {a.registro for a in apoyos if a.registro and b.nodo(M.APOYO, a.registro)["revision"] in ajenas}    # type: ignore[index]
        if not (sin or nuevas or nuevos):
            return False

        def veia(i: str) -> bool:
            e = b.nodo(M.EVIDENCIA, i)
            return self._alcanza({**e, "nivel": sin[i].value}) if i in sin else self.ve(M.EVIDENCIA, i)       # type: ignore[dict-item]
        antes = con_el_nivel_de(r, [a for a in apoyos_vistos(b, r, self._alcanza, veia, sin)
                                    if a.registro not in nuevos and nuevas.isdisjoint(a.citas)])
        return (antes or {}).get("nivel") != hoy

    def se_nota(self, etiqueta: str, ident: str, props: Mapping[str, list], calculada: bool) -> bool:
        """De lo que otra orden le cambió a una pieza (`props`: antes y después), ¿hay algo que vea? `calculada`: el nivel era y es el de sus
        apoyos, y se mira aparte (`le_cambia_el_nivel`); con él pueden cambiar las palabras con que se guarda un hecho."""
        quedan = set(props) - DE_CONTROL - DE_OTRAS - ({"nivel"} if calculada else set())
        # Las que cambia una persona constan en los apoyos (`visto._tocado`).
        if etiqueta == M.AFIRMACION and quedan <= {"contenido", "predicado_es"}:
            return False
        for campo in {"evidencias", "tipo_apoyos"} & quedan:
            antes, despues = (set(x or []) for x in props[campo])
            if not any(self._todas(x.split()) for x in antes ^ despues):
                quedan.discard(campo)
        return bool(quedan)

    def como_se_le_ensena(self, etiqueta: str, r: Registro | None) -> Registro | None:
        """Una afirmación, con las palabras de una fuente que ve: las de la pieza pueden ser de otra."""
        if r is None or etiqueta != M.AFIRMACION or not self.consta:
            return r
        contenido = palabras(self._b, r, apoyos_vistos(self._b, r, self._alcanza, lambda i: self.ve(M.EVIDENCIA, i)))
        return {**r, "contenido": contenido, "predicado_es": json.loads(contenido)["predicate"]["label_es"]}

    def apoyos_que_ve(self, r: Registro) -> set[str] | None:
        """De una afirmación, los `APOYO` cuyas palabras puede haber leído. Si solo se la revelaron, sin ninguna cita, el menos cerrado: son
        las que se le dan. None: no consta qué ve, y cuentan todos."""
        if not self.consta:
            return None
        vistos = {a.registro for a in apoyos_vistos(self._b, r, self._alcanza, lambda i: self.ve(M.EVIDENCIA, i)) if a.registro}
        menos = el_menos_cerrado(de_lectura(self._b), r) if not vistos else None
        return vistos or ({menos.registro} if menos is not None and menos.registro else set())

    def descripcion(self, rs: Iterable[Registro], cadena: Sequence[str] = ()) -> Registro | None:
        """De esas, que ve, la que se le enseña."""
        return la_que_se_ensena(rs, cadena, lambda r: {**r, "nivel": n} if (n := self.nivel_visto(M.DESCRIPCION, r)) else None)

    def ve_propuesta(self, p: Registro) -> bool:
        """Como se le enseña: todo lo que propone revelar, a quién y todas sus citas."""
        if not self.consta:
            return True
        for x in p["elementos"]:
            e = ElementoRef.model_validate_json(x)
            etiqueta = ETIQUETA_DE.get(e.tipo)
            if etiqueta is None:
                return False
            ids = p["registros"] if etiqueta == M.DESCRIPCION and p.get("registros") is not None else [
                r["id"] for r in self._b.buscar(etiqueta, "elemento_clave", [clave_elemento(e)])] \
                if etiqueta in (M.NOMBRE, M.DESCRIPCION) else [e.id]
            if not any(self.ve(etiqueta, i) for i in ids):
                return False
        a_quien = p.get("destinatario_id")
        return self._todas(p["evidencias"]) and (self._b.nodo(M.ENTIDAD, a_quien) is None or self.ve(M.ENTIDAD, a_quien))

    def _todas(self, citas: Iterable[str]) -> bool:
        return all(self.ve(M.EVIDENCIA, i) for i in citas)

    def _alguna(self, r: Registro) -> bool:
        citas = r.get("evidencias") or []
        return not citas or any(self.ve(M.EVIDENCIA, i) for i in citas)

    def _referidos(self, ids: Iterable[str]) -> bool:
        return all(self.ve(M.AFIRMACION if self._b.nodo(M.AFIRMACION, i) is not None else M.ENTIDAD, i) for i in ids)

    def _alcanza(self, r: Registro) -> bool:
        niveles = {r["nivel"], *([n] if (n := self._nivel_que_vio(r)) else [])}
        return any(decidir_visibilidad(estado, x).visible for n in sorted(niveles)
                   for estado in [estado_de(self._b, {**r, "nivel": n})] for x in self._lectores or ())

    def _nivel_que_vio(self, r: Registro) -> str | None:
        """El que tenía en la revisión que se le enseñó, si ya estaba: que desde entonces se haya cerrado también es un cambio."""
        if self._vio is None:
            return None
        suyas = [c for c in self._b.buscar(M.CLASIFICACION, "elemento_clave", [r["elemento_clave"]])
                 if c["registro_id"] == r["id"] and c["revision"] <= self._vio]      # no las de otro nombre con el mismo texto
        return max(suyas, key=lambda c: (c["revision"], c["orden"]))["nivel"] if suyas else None


def quien_ordena(cx: Contexto, vio: int | None = None) -> QuienOrdena:
    """Sobre lo publicado, sin lo que la orden lleve ya planificado: lo que ella misma cierre o abra no cuenta."""
    if vio not in cx.quienes:
        cx.quienes[vio] = QuienOrdena(cx.b.publicado() if cx.lectores is not None else cx.b, cx.lectores, vio)
    return cx.quienes[vio]


def _nombres(b: Borrador, r: Registro) -> list[Registro]:
    """Los de una entidad. Los de una absorbida cuelgan ya de la que queda, pero siguen diciendo de quién eran."""
    queda = r
    while queda["estado"] == "fusionada":
        queda = b.nodo(M.ENTIDAD, queda["fusionada_en"])     # type: ignore[assignment]
    rs = b.buscar(M.NOMBRE, "titular_id", [queda["id"]])
    return rs if queda is r else [n for n in rs if n["elemento_clave"].split("|")[1] == r["id"]]


def _reserva(b: Borrador, etiqueta: str, r: Registro) -> N:
    """El de la pieza y el de todo aquello por lo que puede no verse: el aviso no lo alcanza quien no ve la pieza."""
    niveles, entidades = [N(r["nivel"])], [r["titular_id"]] if r.get("titular_id") else [*(r.get("referidos") or []), *(r.get("entidades") or [])]
    citas = list(r.get("evidencias") or [])
    if etiqueta == M.AFIRMACION:
        citas = [a["evidencia_id"] for a in b.buscar(M.APOYO, "afirmacion_id", [r["id"]])]
    if etiqueta == M.ENTIDAD:
        entidades, citas = [r["id"]], []
    niveles += [N(x["nivel"]) for i in citas if (x := b.nodo(M.EVIDENCIA, i)) is not None]
    for i in entidades:
        entidad = b.nodo(M.ENTIDAD, i)
        if (x := entidad or b.nodo(M.AFIRMACION, i)) is not None:
            niveles.append(N(x["nivel"]))
        if entidad is not None and (nombres := _nombres(b, entidad)):
            niveles.append(mas_permisivo(N(n["nivel"]) for n in sin_notas(b, entidad, nombres) or nombres))
    return combinar_restrictivo(*niveles)


def avisar_de_lo_que_no_ve(cx: Contexto, c: Correction) -> None:
    """Con la orden ya planificada: un aviso por ámbito y por niveles, antes y después. Quien la da no se entera; si la deshace,
    los avisos se van con ella."""
    if cx.lectores is None:
        return
    quien, antes, plan = quien_ordena(cx), cx.b.publicado(), cx.b.plan()
    tocadas = {(e, i) for e in _ELEMENTOS for i, props in plan.cambiar.get(e, ()) if set(props) - DE_CONTROL - DE_OTRAS}
    for e, i in sorted(tocadas):                             # al retirar una entidad deja de verse todo lo que se dice de ella
        if e == M.ENTIDAD and c.op in (CorrectionOp.retractar, CorrectionOp.deshacer) and "estado" in dict(plan.cambiar[e])[i]:
            tocadas |= {(x, r["id"]) for x, campo in ((M.NOMBRE, "titular_id"), *DE_ELLA) for r in cx.b.buscar(x, campo, [i])}
    grupos: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
    for e, i in sorted(tocadas | cx.sin_unir | {x for x in cx.sin_restaurar if x[0] in _ELEMENTOS}):
        r = antes.nodo(e, i)
        if r is not None and not quien.ve(e, i):
            hoy = cx.b.nodo(e, i)
            grupos.setdefault((r["ambito_id"], _reserva(antes, e, r).value, _reserva(cx.b, e, hoy).value), []).append((e, i))   # type: ignore[arg-type]
    for (ambito, nivel, queda), piezas in sorted(grupos.items()):
        cx.b.crear(M.AVISO, M.huella("aviso", SIN_VERLO, c.correction_id, ambito, nivel, queda), clase=SIN_VERLO, estado="pendiente",
                   elemento_clave=antes.nodo(*piezas[0])["elemento_clave"], ambito_id=ambito, ambito_fuente=ambito,   # type: ignore[index]
                   nivel_publicado=nivel, nivel_fuente=queda, evidencias=[], correccion_id=c.correction_id,
                   afectados=[f"{e} {i}" for e, i in piezas], registrado_en=cx.instante)


#: Etiqueta de un id de los que puede llevar un rechazo. De otro no consta de qué es, y no se nombra.
_DE_PREFIJO = {"ent": M.ENTIDAD, "clm": M.AFIRMACION, "evd": M.EVIDENCIA, "idn": M.EQUIVALENCIA, "doc": M.DOCUMENTO, "chk": M.FRAGMENTO}


def puede_nombrarse(cx: Contexto, c: Correction, objeto: str | None) -> bool:
    if objeto is None or cx.lectores is None or objeto in (*c.target_ids, c.correction_id, c.undo_of):
        return True
    etiqueta = _DE_PREFIJO.get(prefijo_de(objeto) or "")
    return etiqueta is not None and quien_ordena(cx).ve(etiqueta, objeto)


__all__ = ["DE_CONTROL", "DE_ELLA", "DE_OTRAS", "QuienOrdena", "avisar_de_lo_que_no_ve", "puede_nombrarse", "quien_ordena"]
