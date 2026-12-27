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
from s9k_contrato.web import ContextoLector, Permiso, decidir_visibilidad

from . import modelo as M
from .apoyos import sin_notas
from .citas import cita_a_la_vista, encima_de
from .contexto import ETIQUETA_DE, SIN_VERLO, Contexto, clave_elemento, mas_permisivo
from .estado import Borrador, Registro
from .lectura import concedida, estado_de, palabras_reveladas, revelada_en
from .niveles import (
    DE_UN_APOYO,
    Apoyo,
    apoyos_de,
    apoyos_vistos,
    cerrado_siendo_una,
    cierra_lo_de_su_fuente,
    como_la_ve,
    con_el_nivel_de,
    con_lo_cerrado,
    de_lectura,
    el_menos_cerrado,
    es_dicho,
    hasta_donde_abre,
    la_que_se_ensena,
    lo_dicho,
    lo_que_la_dice,
    los_que_lee,
    palabras,
    se_apoya,
    sostenida_para,
)
from .ocultacion import libre
from .resolucion import seguir

#: Propiedades que no se leen: cambiar solo estas no es un cambio para nadie.
DE_CONTROL = frozenset({"hereda_de", "cautela_de", "decidido_de", "decidido_cautela", "nivel_humano", "en_bloque", "ya_visible",
                        "en_espera", "cerrada_en", "niveles_origen", "nivel_declarado", "nivel_sin_fusion", "nivel_propio", "nivel_abierto",
                        "nivel_al_llegar", "fusion_revision", "union_revision", "propio_de_su_fuente",
                        "union_aparte", "absorbida_en", "motivo_estado", "fundida_con", "dicha_en", "nota_de", "personal", "aportes",
                        "dicho_por", "union_retirada",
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
        self._de_hecho: dict[str, list[Apoyo]] = {}          # afirmación -> los que ve

    @property
    def consta(self) -> bool:
        return self._lectores is not None

    def registro(self, etiqueta: str, ident: str) -> Registro | None:
        return self._b.nodo(etiqueta, ident)

    def administra(self, ambito_id: str, sesion: int | None) -> bool:
        """¿Dirige ese ámbito y llega a esa sesión? Entonces tiene en su lista lo que se reveló en ella, y a quién."""
        def suya(x: ContextoLector) -> bool:
            cadena, tope = x.cadena(), x.tope_efectivo(ambito_id)
            if x.personaje_activo_id is not None or ambito_id not in cadena:
                return False
            hasta = tope.valor if tope.estado == "valor" else x.sesion_pedida.get(ambito_id)
            return any(Permiso.dirigir in x.permisos_por_ambito.get(a, ()) for a in cadena[:cadena.index(ambito_id) + 1]) and (
                sesion is None or hasta is None or sesion <= hasta)
        return self._lectores is None or any(map(suya, self._lectores))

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

    def veria(self, etiqueta: str, r: Registro) -> bool:
        """La pieza como estaba en otro momento: `r`, con los demás como están hoy."""
        return self._lectores is None or self._ve(etiqueta, r)

    def _ve(self, etiqueta: str, r: Registro) -> bool:
        if etiqueta == M.CLAVE_HISTORICA:                    # estas dos no se le enseñan a nadie, pero hablan de algo que sí
            return self.ve(M.AFIRMACION, r["registro_id"])
        if etiqueta == M.BLOQUEO_FUSION:
            return all(self.ve(M.ENTIDAD, i) for i in r["entidades"])
        if etiqueta == M.APOYO:
            return self.ve(M.AFIRMACION, i := r["afirmacion_id"]) and any(r["id"] == a.registro for a in self._suyos(i))
        if etiqueta == M.PARTICIPACION:
            return self.ve(M.EVENTO, r["evento_id"]) and self.ve(M.ENTIDAD, r["entidad_id"]) and self._alguna(r)
        if etiqueta == M.CONTRADICCION:
            return all(self.ve(M.AFIRMACION, i) for i in r["afirmaciones"]) and self._alguna(r)
        if etiqueta in M.CON_APOYOS:                         # por cualquiera de sus apoyos
            return self._referidos(r.get("entidades") or r.get("referidos") or [r["titular_id"]]) and (
                any(concedida(self._b, r, x) for x in self._lectores or ())
                or sostenida_para(self._b, r, self._alcanza, lambda i: self.ve(M.EVIDENCIA, i)))
        if etiqueta == M.EVIDENCIA:
            return self._ve_cita(r)
        if etiqueta not in _ELEMENTOS or not self._alcanza(r):     # la contabilidad del escritor no se le enseña a nadie
            return False
        if etiqueta == M.ENTIDAD:
            return any(self._alcanza(n) for n in _nombres(self._b, r))
        if etiqueta == M.NOMBRE:
            return self.ve(M.ENTIDAD, r["titular_id"])
        return True

    def _ve_cita(self, e: Registro, como: Mapping[str, Registro] | None = None) -> bool:
        """`como`: con otro nivel del que tienen hoy, ella, su fragmento o su documento."""
        def alcanza(x: Registro, lector: ContextoLector) -> bool:
            return self._alcanza((como or {}).get(x["id"], x), [lector])
        return any(cita_a_la_vista(self._b, e, lambda x, l=l: alcanza(x, l), lambda x, l=l: revelada_en(self._b, x, [l]),      # type: ignore[misc]
                                   como)
                   for l in self._lectores or ())

    def apoyos(self, r: Registro) -> list[Apoyo]:
        """Los que ve de esa pieza (`niveles.apoyos_vistos`), también los que han perdido alguna cita: que se retire una se nota. Y los que
        veía cuando miró: que desde entonces se haya cerrado alguna de sus citas, también."""
        res = apoyos_vistos(self._b, r, self._por_si, lambda i: self.ve(M.EVIDENCIA, i), caidos=True)
        if self._vio is None or not se_apoya(self._b, r):
            return res
        citas = {i for a in apoyos_de(de_lectura(self._b), r, caidos=True) for i in a.citas}
        entonces = {i: N(n) for i in citas if (n := self._nivel_que_vio(self._b.nodo(M.EVIDENCIA, i)))}      # type: ignore[arg-type]
        ya = {(a.registro, a.citas) for a in res}
        return res + [a for a in apoyos_vistos(self._b, r, self._por_si, lambda i: self.ve(M.EVIDENCIA, i), entonces, caidos=True)
                      if (a.registro, a.citas) not in ya]

    def sus_citas(self, r: Registro) -> set[str]:
        """Las que sabe que la sostienen. Que una cita esté a su vista no basta: lo que dice de la pieza puede ser secreto."""
        if es_dicho(r):
            return set(self._lo_dicho(r)[0])
        return {i for a in self.apoyos(r) for i in a.citas}

    def _lo_dicho(self, r: Registro) -> tuple[list[str], str | None]:
        """De un papel o una contradicción, sus citas y sus palabras (`niveles.lo_dicho`), si ve todos los hechos de los que habla."""
        hechos = [self._la_que_ve(i) for i in ([r["afirmacion_id"]] if "rol_codigo" in r else r["afirmaciones"])]
        return ([], None) if None in hechos else lo_dicho(r, [self._suyos(i) for i in hechos if i])

    def _la_que_ve(self, afirmacion_id: str) -> str | None:
        """Con cuál conoce ese hecho: la que absorbió a esa o, si no la ve, ella (`lectura.afirmacion_para`)."""
        hoy = seguir(self._b, self._b.nodo(M.AFIRMACION, afirmacion_id))["id"]                         # type: ignore[arg-type]
        return next((i for i in (hoy, afirmacion_id) if self.ve(M.AFIRMACION, i)), None)

    def _suyos(self, afirmacion_id: str) -> list[Apoyo]:
        if afirmacion_id not in self._de_hecho:
            self._de_hecho[afirmacion_id] = self.apoyos(self._b.nodo(M.AFIRMACION, afirmacion_id))     # type: ignore[arg-type]
        return self._de_hecho[afirmacion_id]

    def nivel_al_abrir(self, b: Borrador, etiqueta: str, r: Registro) -> str | None:
        """Lo más cerrado que abre si decide su nivel o la revela (`niveles.abre`): lo que le dan hoy las fuentes que ve. None: no ve ninguna,
        y no las abre."""
        if etiqueta not in M.SE_ABREN:
            return r["nivel"]
        return hasta_donde_abre(b, r, {(a.registro, a.citas) for a in self.apoyos(r)} if self.consta else None)

    def nivel_visto(self, etiqueta: str, r: Registro | None) -> str | None:
        """El nivel con que se le puede enseñar. El de lo que se sostiene en sus apoyos puede venir de uno que no ve: para quien ordena
        es el del menos cerrado de los que ve; None, si no ve ninguno (se lo revelaron)."""
        if r is None or not self.consta or etiqueta not in M.CON_APOYOS or not libre(r):
            return (con_lo_cerrado(self._b, r) or {}).get("nivel")
        return (como_la_ve(self._b, r, self._alcanza, lambda i: self.ve(M.EVIDENCIA, i)) or {}).get("nivel")

    def la_cierra(self, b: Borrador, etiqueta: str, r: Registro, nivel: N) -> bool:
        """¿Es cerrarla ponerle ese nivel (`niveles.cierra_lo_de_su_fuente`), por lo que ve quien ordena? Lo que diga una fuente que no ve puede
        hacer que no sea así; decírselo la delataría."""
        if not self.consta:
            return cierra_lo_de_su_fuente(b, r, nivel)
        suyo = self.nivel_visto(etiqueta, r) or nivel.value
        vistas = [(ids, propio) for ids, propio in lo_que_la_dice(b, r)
                  if self._todas(ids) and self.alcanzaria(r, [propio.value] if propio else [])]
        return cierra_lo_de_su_fuente(b, {**r, "nivel": suyo, "niveles_origen": [suyo]}, nivel, vistas)

    def le_cambia_el_nivel(self, etiqueta: str, r: Registro, ajenas: set[int]) -> bool:
        """De una pieza que tiene el nivel de sus apoyos: ¿es otro, para quien ordena, por algo de esas revisiones? Se compara el que ve
        hoy con el que vería sin ellas: el de la pieza puede cambiar por una fuente que no ve, y decírselo la delataría."""
        b, sin, nuevas = self._b, {}, set()
        eran: dict[str, Registro] = {}                       # las citas, sus fragmentos y sus documentos, sin esas revisiones

        def suyas(x: Registro) -> list[Registro]:
            return sorted((c for c in b.buscar(M.CLASIFICACION, "elemento_clave", [x["elemento_clave"]]) if c["registro_id"] == x["id"]),
                          key=lambda c: (c["revision"], c["orden"]))
        hoy, apoyos = self.nivel_visto(etiqueta, r), apoyos_de(de_lectura(b), r)
        if (historia := suyas(r)) and historia[0]["revision"] in ajenas:
            return hoy is not None                           # acaba de nacer
        for i in {i for a in apoyos for i in a.citas}:
            e = b.nodo(M.EVIDENCIA, i)
            for x in (e, b.nodo(M.FRAGMENTO, e["chunk_id"]), b.nodo(M.DOCUMENTO, e["document_id"])):   # type: ignore[index]
                historia = suyas(x) if x is not None else []
                otras = [c for c in historia if c["revision"] not in ajenas]
                if otras and len(otras) < len(historia):
                    eran[x["id"]] = {**x, "nivel": otras[-1]["nivel"]}                                 # type: ignore[index]
                elif x is e and not otras:
                    nuevas.add(i)
            if i in eran:
                sin[i] = N(eran[i]["nivel"])
        nuevos = {a.registro for a in apoyos if a.registro and b.nodo(M.APOYO, a.registro)["revision"] in ajenas}    # type: ignore[index]
        if not (eran or nuevas or nuevos):
            return False

        def veia(i: str) -> bool:
            return self._ve_cita(b.nodo(M.EVIDENCIA, i), eran)                                         # type: ignore[arg-type]
        antes = con_el_nivel_de(r, [a for a in apoyos_vistos(b, r, self._alcanza, veia, sin)
                                    if a.registro not in nuevos and nuevas.isdisjoint(a.citas)])
        return (con_lo_cerrado(b, antes) or {}).get("nivel") != hoy

    def se_nota(self, etiqueta: str, ident: str, props: Mapping[str, list], calculada: bool) -> bool:
        """De lo que otra orden le cambió a una pieza (`props`: antes y después), ¿hay algo que vea? `calculada`: el nivel era y es el de sus
        apoyos, y se mira aparte (`le_cambia_el_nivel`); con él pueden cambiar las palabras con que se guarda un hecho."""
        quedan = set(props) - DE_CONTROL - DE_OTRAS - ({"nivel"} if calculada else set())
        # Las que cambia una persona constan en los apoyos (`visto._tocado`).
        if etiqueta == M.AFIRMACION and quedan <= {"contenido", "predicado_es"}:
            return False
        if "tipo_apoyos" in quedan:
            antes, despues = (set(x or []) for x in props["tipo_apoyos"])
            if not any(self._todas(x.split()) for x in antes ^ despues):
                quedan.discard("tipo_apoyos")
        if "evidencias" in quedan:                           # las que ve que la sostienen, antes y después
            r = self.registro(etiqueta, ident) or {}
            antes, despues = (self.sus_citas({**r, **{k: props[k][n] for k in ("evidencias", "aportes", "dicho_por") if k in props}}) for n in (0, 1))
            quedan -= {"evidencias"} if antes == despues else set()
        return bool(quedan)

    def como_se_le_ensena(self, etiqueta: str, r: Registro | None) -> Registro | None:
        """Una afirmación, con las palabras que puede leer (`sus_palabras`); si no consta ninguna, sin ellas: `contenido` y `predicado_es` son
        None, y nunca los de la pieza, que pueden ser de una fuente que no ve. Lo demás, con las citas que ve. Qué abrió quien decidió su nivel
        no se dice: puede llevar citas que no ve."""
        if r is None or not self.consta:
            return r
        if etiqueta in (M.PARTICIPACION, M.CONTRADICCION):   # con las palabras de las fuentes por las que lo conoce
            citas, texto = self._lo_dicho(r)
            campo, si_no = ("rol_es", r.get("rol_codigo")) if etiqueta == M.PARTICIPACION else ("nota_es", None)
            return {**r, "evidencias": citas, campo: texto or si_no, "dicho_por": None}
        if etiqueta not in M.CON_APOYOS:
            return r
        if etiqueta != M.AFIRMACION:
            suyas = self.sus_citas(r)
            return {**r, "evidencias": [i for i in r.get("evidencias") or [] if i in suyas], "nivel_abierto": None}
        contenido = self.sus_palabras(r)
        return {**r, "contenido": contenido, "predicado_es": json.loads(contenido)["predicate"]["label_es"] if contenido else None,
                "nivel_abierto": None}

    def sus_palabras(self, r: Registro) -> str | None:
        """Las de una fuente que ve o, si se le reveló y no ve ninguna, las que se guardaron al revelárselo (`lectura.texto_para`)."""
        return palabras(self._b, r, los_que_lee(self._b, r, self._por_si, lambda i: self.ve(M.EVIDENCIA, i))) or palabras_reveladas(
            self._b, r, self._lectores or ())

    def apoyos_que_ve(self, r: Registro) -> set[str] | None:
        """De una afirmación, los `APOYO` cuyas palabras puede haber leído. Ninguno, si solo la conoce porque se la revelaron: se le dice con las
        que se guardaron entonces. None: no consta qué ve, y cuentan todos."""
        if not self.consta:
            return None
        ve_cita = lambda i: self.ve(M.EVIDENCIA, i)                                                    # noqa: E731
        if vistos := {a.registro for a in apoyos_vistos(self._b, r, self._por_si, ve_cita) if a.registro}:
            return vistos
        menos = el_menos_cerrado(de_lectura(self._b), r, de=los_que_lee(self._b, r, self._por_si, ve_cita))
        return {menos.registro} if menos is not None and menos.registro else set()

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
        return not r.get("evidencias") or bool(self.sus_citas(r))

    def _referidos(self, ids: Iterable[str]) -> bool:
        return all(self.ve(M.AFIRMACION if self._b.nodo(M.AFIRMACION, i) is not None else M.ENTIDAD, i) for i in ids)

    def _alcanza(self, r: Registro, lectores: Sequence[ContextoLector] | None = None) -> bool:
        niveles = {r["nivel"], *([n] if (n := self._nivel_que_vio(r)) else [])}
        return any(decidir_visibilidad(estado, x).visible for n in sorted(niveles)
                   for estado in [estado_de(self._b, {**r, "nivel": n})] for x in lectores or self._lectores or ())

    def _por_si(self, r: Registro) -> bool:
        """Como `_alcanza`; pero si lo que se pregunta es por uno de sus apoyos, que viera la pieza no dice que viera ese."""
        if self._lectores is None or DE_UN_APOYO not in r:
            return self._lectores is None or self._alcanza(r)
        estado = estado_de(self._b, r)
        return any(decidir_visibilidad(estado, x).visible for x in self._lectores)

    def alcanzaria(self, r: Registro, niveles: Sequence[str]) -> bool:
        """¿Vería por sí misma una pieza como esa, si solo la cerraran esos niveles? Lo que se le reveló no cuenta. Sin ninguno, sí."""
        if self._lectores is None or not niveles:
            return True
        nivel = combinar_restrictivo(*map(N, niveles)).value
        estado = estado_de(self._b, {**r, "nivel": nivel, "niveles_origen": list(niveles)}).model_copy(update={"concesiones": []})
        return any(decidir_visibilidad(estado, x).visible for x in self._lectores)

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
    niveles += [n for _, n in cerrado_siendo_una(b, r)]
    es = [e for i in citas if (e := b.nodo(M.EVIDENCIA, i)) is not None] + ([r] if etiqueta == M.EVIDENCIA else [])
    niveles += [N(x["nivel"]) for e in es for x in (e, *(x for _, x in encima_de(b, e)))]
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
    grupos: dict[tuple[str, str, str, str], list[tuple[str, str]]] = {}
    for e, i in sorted(tocadas | cx.sin_unir | set(cx.hermanas) | {x for x in cx.sin_restaurar if x[0] in _ELEMENTOS}):
        r = antes.nodo(e, i)
        if r is not None and (i in cx.junto_a or not quien.ve(e, i)):      # de uno aparte, aunque quien ordena lo vea: otros no lo saben
            hoy = cx.b.nodo(e, i)
            # La orden aún no consta: lo que cierra a las que eran una con la nombrada se cuenta aquí.
            era = _reserva(antes, e, r).value
            queda = combinar_restrictivo(_reserva(cx.b, e, hoy), *cx.hermanas.get((e, i), ())).value   # type: ignore[arg-type]
            if era != queda or (e, i) in tocadas or (e, i) not in cx.hermanas:
                grupos.setdefault((r["ambito_id"], era, queda, cx.junto_a.get(i, "")), []).append((e, i))
    for (ambito, nivel, queda, junto), piezas in sorted(grupos.items()):
        cx.b.crear(M.AVISO, M.huella("aviso", SIN_VERLO, c.correction_id, ambito, nivel, queda, *([junto] if junto else [])), clase=SIN_VERLO,
                   estado="pendiente", **({"junto_a": junto} if junto else {}),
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
