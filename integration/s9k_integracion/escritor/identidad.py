"""Fusión de entidades y reasignación de afirmaciones. Regla única: una fusión NO AMPLÍA nada.

- Cada nombre, descripción, afirmación y evidencia conserva su clasificación, y lo que pasa a
  colgar de la superviviente se restringe además con el nivel de la absorbida (antes solo lo veía
  quien veía a esta).
- Las concesiones siguen ligadas a su elemento de origen: no se trasladan ni se replican.
- La clave lógica se recalcula con el id superviviente; la anterior queda en `claves_anteriores` y en el
  registro histórico (`resolucion`), por el que la reingesta encuentra la afirmación.
- Nunca entre partidas hermanas: la superviviente está en la cadena de ámbitos de la absorbida.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from pydantic import ValidationError

from s9k_contrato.comun import NivelVisibilidad as N, TemporalValue
from s9k_contrato.conocimiento import Claim
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.web import ids_referidos

from . import modelo as M, resolucion
from .contexto import Contexto, NoAplicable, canonica, claves_de, sustituir_ids, volcar
from .estado import Borrador, Registro
from .lectura import sostenida, version_completa
from .niveles import asentar
from .ocultacion import libre
from .quien import quien_ordena
from .resolucion import referidos_de


#: De una afirmación, lo que puede cambiar una persona.
EDITABLES = frozenset({"subject_id", "predicate", "predicate_original", "object_entity_id", "object_value", "symmetric",
                       "polarity", "modality", "attribution", "valid_time", "vigencia", "qualifiers"})


def props_afirmacion(c: Claim, ambito_id: str, nota: list[str] | None = None) -> Registro:
    """Propiedades derivadas del contenido canónico: se recalculan juntas, nunca por separado."""
    clave, sin_tiempo = claves_de(c, ambito_id, nota)
    return {"nota_de": nota, "clave_logica": clave, "clave_sin_tiempo": sin_tiempo, "contenido": volcar(c), "sujeto_id": c.subject_id,
            "objeto_id": c.object_entity_id, "predicado_codigo": c.predicate.code, "predicado_es": c.predicate.label_es,
            "polaridad": c.polarity.value, "modalidad": c.modality.value, "referidos": referidos_de(c)}


def enlazar_precision(b: Borrador, ident: str) -> None:
    """Un hecho con tiempo PRECISA al mismo hecho sin tiempo: se ligan, sin fundirse (§4.2)."""
    a = b.nodo(M.AFIRMACION, ident)
    if a["clave_sin_tiempo"] != a["clave_logica"]:
        sin_tiempo = b.buscar(M.AFIRMACION, "clave_logica", [a["clave_sin_tiempo"]])
        if sin_tiempo:
            b.cambiar(M.AFIRMACION, ident, precisa_a=[sin_tiempo[0]["id"]])
        return
    for r in b.buscar(M.AFIRMACION, "clave_sin_tiempo", [a["clave_logica"]]):
        if r["id"] != ident and r["estado"] != "unida":
            b.cambiar(M.AFIRMACION, r["id"], precisa_a=[ident])


def _seguir_en_apoyos(cx: Contexto, afirmacion_id: str, mapa: dict[str, str]) -> None:
    for a in cx.b.buscar(M.APOYO, "afirmacion_id", [afirmacion_id]):
        try:
            cx.b.cambiar(M.APOYO, a["id"], contenido=volcar(canonica(Claim.model_validate_json(a["contenido"]), mapa)))
        except ValidationError:                          # sujeto y objeto pasan a ser la misma entidad
            continue


def clave_par(a: str, b: str, ambito_id: str, nota: Iterable[str] | None = None) -> str:
    """`nota`: los documentos de la nota personal que lo dice. Como la de las afirmaciones (`claves_de`), es solo suya."""
    return M.huella("par", ambito_id, *sorted([a, b]), *(["nota", *nota] if nota else []))


def orden_apoyo(a: Registro) -> tuple:
    """Orden de registro, con desempate por evidencia (§4.3.3)."""
    return a["revision"], a["registrado_en"], a["evidencia_id"], a["id"]


def _primer_apoyo(cx: Contexto, afirmacion_id: str) -> tuple:
    apoyos = cx.b.buscar(M.APOYO, "afirmacion_id", [afirmacion_id])
    return min(map(orden_apoyo, apoyos), default=(1 << 62, "", "", ""))


def unir(cx: Contexto, x: str, y: str, clave: str) -> str:
    """Dos afirmaciones publicadas con la misma clave: sobrevive la del apoyo registrado antes; la otra
    queda `unida_a` con SUS concesiones, su nivel y (por `afirmacion_origen_id`) sus evidencias."""
    quien = quien_ordena(cx)
    for suya, otra in ((x, y), (y, x)):
        if quien.ve(M.AFIRMACION, suya) and not quien.ve(M.AFIRMACION, otra):
            apartar(cx, suya, otra, clave)
            return suya
    ganadora, perdedora = sorted([x, y], key=lambda i: (*_primer_apoyo(cx, i), i))
    g, p = cx.b.nodo(M.AFIRMACION, ganadora), cx.b.nodo(M.AFIRMACION, perdedora)
    for a in cx.b.buscar(M.APOYO, "afirmacion_id", [perdedora]):
        cx.b.cambiar(M.APOYO, a["id"], afirmacion_id=ganadora)
    estados = {g["estado"], p["estado"]}
    estado = next(e for e in ("retractada", "vigente", "reemplazada") if e in estados)   # lo humano prevalece
    cx.b.cambiar(M.AFIRMACION, perdedora, estado="unida", unida_a=ganadora, union_revision=cx.revision + 1, clave_logica=None,
                 claves_anteriores=sorted({*(p.get("claves_anteriores") or []), clave}))
    espera = {*(g.get("en_espera") or []), *(p.get("en_espera") or [])}
    cx.b.cambiar(M.AFIRMACION, ganadora, clave_logica=clave, estado=estado, **({"en_espera": sorted(espera)} if espera else {}))
    if not (libre(g) and libre(p)):                      # si no lo decidió nadie, ninguna cierra lo que sostiene la otra (`niveles`)
        cx.restringir(M.AFIRMACION, ganadora, [N(p["nivel"])], aunque_humano=True)
        cx.recordar_propio(M.AFIRMACION, ganadora, p.get("nivel_propio"))
    # Lo que se situaba en el tiempo respecto a la perdedora pasa a referirse a la que queda: si no, su
    # reingesta calcularía otra clave y lo duplicaría.
    relativas = [r for r in cx.b.buscar(M.AFIRMACION, "referidos", [perdedora]) if r["id"] not in (ganadora, perdedora)]
    reasignar(cx, relativas, {perdedora: ganadora}, None)
    asentar(cx, M.AFIRMACION, ganadora, tambien_cerrar=True)
    return ganadora


def apartar(cx: Contexto, suya: str, otra: str, clave: str) -> None:
    """Quien da la orden deja `suya` diciendo lo mismo que `otra`, que no ve. Decírselo la delataría: la otra queda unida a la suya
    con su nivel, sus citas y sus concesiones, y la suya ni se cierra ni cambia de estado. Lo que se sitúa respecto a la otra solo
    lo veía quien la veía, y sigue así."""
    b, p = cx.b, cx.b.nodo(M.AFIRMACION, otra)
    for a in b.buscar(M.APOYO, "afirmacion_id", [otra]):
        b.cambiar(M.APOYO, a["id"], afirmacion_id=suya)
    b.cambiar(M.AFIRMACION, otra, estado="unida", unida_a=suya, union_revision=cx.revision + 1, union_aparte=True, clave_logica=None,
              claves_anteriores=sorted({*(p.get("claves_anteriores") or []), clave}))
    b.cambiar(M.AFIRMACION, suya, clave_logica=clave)
    relativas = [r for r in b.buscar(M.AFIRMACION, "referidos", [otra]) if r["id"] not in (suya, otra)]
    for r in relativas:
        cx.recordar_propio(M.AFIRMACION, r["id"], p["nivel"])
        cx.restringir(M.AFIRMACION, r["id"], [N(p["nivel"])], aunque_humano=True)
    reasignar(cx, relativas, {otra: suya}, None)


def recordar_clave(cx: Contexto, r: Registro, *, sustituida: bool = False) -> None:
    """Antes de cambiar la clave de una afirmación."""
    resolucion.recordar(cx.b, r["clave_logica"], r["id"], r["contenido"], r["ambito_id"], cx.revision + 1, sustituida=sustituida,
                       nota=r.get("nota_de"))


def _sustituidas_siguen(cx: Contexto, historicas: Iterable[Registro], mapa: dict[str, str]) -> None:
    """Lo que una persona corrigió tampoco vuelve dicho con los ids nuevos."""
    for h in historicas:
        if h["sustituida"] and h["estado"] == "vigente" and set(mapa) & set(h["referidos"]):
            try:
                nueva = canonica(Claim.model_validate_json(h["contenido"]), mapa)
            except ValidationError:
                continue
            resolucion.recordar(cx.b, claves_de(nueva, h["ambito_id"], h.get("nota_de"))[0], h["registro_id"], volcar(nueva), h["ambito_id"],
                                cx.revision + 1, sustituida=True, nota=h.get("nota_de"))


def reasignar(cx: Contexto, afirmaciones: Iterable[Registro], mapa: dict[str, str], absorbida: str | None) -> None:
    """Sustituye entidades en afirmaciones publicadas y recalcula su clave (con unión si coincide con otra). `absorbida`: si es
    por una fusión."""
    for r in list(afirmaciones):
        r = cx.b.nodo(M.AFIRMACION, r["id"])
        if r["estado"] == resolucion.ANULADA:            # se fue con su documento: ni tiene clave ni vuelve
            continue
        contenido = Claim.model_validate_json(r["contenido"])
        if r["estado"] == "unida":                       # ya no tiene clave: solo sigue a sus entidades
            try:
                nueva = canonica(contenido, mapa)
            except ValidationError:
                continue
            cx.b.cambiar(M.AFIRMACION, r["id"], **{**props_afirmacion(nueva, r["ambito_id"], r.get("nota_de")), "clave_logica": None})
            continue
        _seguir_en_apoyos(cx, r["id"], mapa)
        _sustituidas_siguen(cx, cx.b.buscar(M.CLAVE_HISTORICA, "registro_id", [r["id"]]), mapa)
        anteriores = sorted({*(r.get("claves_anteriores") or []), r["clave_logica"]})
        try:
            nueva = canonica(contenido, mapa)
        except ValidationError:                          # sujeto y objeto pasan a ser la misma entidad
            cx.b.cambiar(M.AFIRMACION, r["id"], estado="retractada", motivo_estado="autorrelacion_tras_fusion")
            continue
        props = props_afirmacion(nueva, r["ambito_id"], r.get("nota_de"))
        otra = next((o for o in cx.b.buscar(M.AFIRMACION, "clave_logica", [props["clave_logica"]])
                     if o["id"] != r["id"]), None)
        clave = props["clave_logica"]
        if clave != r["clave_logica"]:
            recordar_clave(cx, r)
        if otra is not None:
            props = {**props, "clave_logica": None}
        cx.b.cambiar(M.AFIRMACION, r["id"], **props, claves_anteriores=anteriores)
        if absorbida is not None:
            cx.restringir_por_fusion(M.AFIRMACION, r["id"], absorbida)
            asentar(cx, M.AFIRMACION, r["id"], tambien_cerrar=True)
        if otra is not None:
            unir(cx, r["id"], otra["id"], clave)


def ids_de_tiempo(tiempo: dict | None) -> list[str]:
    return sorted(ids_referidos(None, (), TemporalValue.model_validate(tiempo))) if tiempo else []


def proyeccion_evento(cx: Contexto, ingesta: dict) -> Registro:
    """Lo que un evento muestra hoy, a partir de los ids con que se ingirió."""
    def hoy(i: str) -> str:
        af = cx.b.nodo(M.AFIRMACION, i)
        return resolucion.seguir(cx.b, af)["id"] if af is not None else cx.resolver(i)
    tiempo, lugar = ingesta["tiempo"], cx.resolver(ingesta["lugar"]) if ingesta["lugar"] else None
    citados = {i: hoy(i) for i in ids_de_tiempo(tiempo)}
    entidad = cx.resolver(ingesta["entidad"])
    return {"entidad_id": entidad, "lugar_id": lugar, "tiempo": volcar(sustituir_ids(tiempo, citados)) if tiempo else None,
            "referidos": sorted({entidad, *([lugar] if lugar else []), *citados.values()})}


def _dato_de(r: Registro) -> tuple[str, str] | None:
    """El lugar o la fecha que dice, sin las palabras con que lo dice."""
    if r.get("lugar_id"):
        return "lugar", r["lugar_id"]
    t = json.loads(r["tiempo"]) if r.get("tiempo") else None
    return ("tiempo", volcar({k: v for k, v in t.items() if k != "original_text"})) if t else None


def _se_contradicen(cx: Contexto, una: Registro, otra: Registro) -> bool:
    """¿Dan dos lugares, o dos fechas, del que hoy es el mismo acontecimiento, y en partidas que se ven?"""
    d, e = _dato_de(una), _dato_de(otra)
    return d is not None and e is not None and d[0] == e[0] and d[1] != e[1] and una["entidad_id"] == otra["entidad_id"] and (
        una["estado"], otra["estado"]) == ("vigente", "vigente") and (
        una["ambito_id"] in cx.cadena(otra["ambito_id"]) or otra["ambito_id"] in cx.cadena(una["ambito_id"]))


def avisar_de_las_otras(cx: Contexto, r: Registro) -> None:
    """De un lugar o una fecha: avisa de cada uno que diga otra cosa."""
    for e in cx.b.buscar(M.EVENTO, "entidad_id", [r["entidad_id"]]):
        if e.get("detalle_de") and e["id"] != r["id"] and _se_contradicen(cx, e, r):
            cx.avisar_contradiccion(_dato_de(r)[0], (e, _dato_de(e)[1]), (r, _dato_de(r)[1]))          # type: ignore[index]


def repasar_avisos(cx: Contexto, eventos: Iterable[Registro]) -> None:
    """Tras fundir o deshacer: los avisos son los que habría si las fuentes hubieran llegado ahora. Lo que alguien resolvió, resuelto."""
    ids = {r["id"] for r in eventos if r.get("detalle_de")}
    suyos: list[Registro] = [cx.b.nodo(M.EVENTO, i) for i in sorted(ids)]                             # type: ignore[misc]
    otros = ids | {e["id"] for e in cx.b.buscar(M.EVENTO, "entidad_id", {r["entidad_id"] for r in suyos}) if e.get("detalle_de")}
    pares = {cx.aviso_de_dos(i, j) for i in ids for j in otros if i != j}
    cx.b.precargar(M.AVISO, pares)
    for a in filter(None, (cx.b.nodo(M.AVISO, i) for i in sorted(pares))):
        if a["estado"] == "pendiente" and not _se_contradicen(cx, *(cx.b.nodo(M.EVENTO, i) for i in a["registros"])):      # type: ignore[arg-type]
            cx.b.cambiar(M.AVISO, a["id"], estado=resolucion.ANULADA)
    for r in suyos:
        avisar_de_las_otras(cx, r)


def comprobar_fusion(cx: Contexto, absorbida: str, superviviente: str) -> None:
    a, s = cx.b.nodo(M.ENTIDAD, absorbida), cx.b.nodo(M.ENTIDAD, superviviente)
    if a is None or s is None or a["estado"] != "vigente" or s["estado"] != "vigente":
        raise NoAplicable(C.EXTREMO_NO_PUBLICABLE, "solo se fusionan entidades publicadas y vigentes", absorbida)
    if s["ambito_id"] not in cx.cadena(a["ambito_id"]):
        raise NoAplicable(C.AISLAMIENTO_AMBITO, "la superviviente no pertenece a la cadena de ámbitos de la absorbida",
                          absorbida)


def fusionar(cx: Contexto, absorbida: str, superviviente: str) -> None:
    comprobar_fusion(cx, absorbida, superviviente)
    absorber(cx, absorbida, superviviente)


def absorber(cx: Contexto, absorbida: str, superviviente: str) -> None:
    cx.b.cambiar(M.ENTIDAD, absorbida, estado="fusionada", fusionada_en=superviviente, fusion_revision=cx.revision + 1)
    llevar(cx, absorbida, superviviente)


def llevar(cx: Contexto, absorbida: str, superviviente: str) -> None:
    """Todo lo que cuelga de una entidad absorbida pasa a la que la absorbió. Si ya no cuelga nada, no hace nada."""
    b, mapa = cx.b, {absorbida: superviviente}
    for etiqueta in (M.NOMBRE, M.DESCRIPCION):
        for r in b.buscar(etiqueta, "titular_id", [absorbida]):
            cambios = {"titular_id": superviviente} | ({"preferido": False} if etiqueta == M.NOMBRE else {})
            b.cambiar(etiqueta, r["id"], **cambios)
            cx.restringir_por_fusion(etiqueta, r["id"], absorbida)
    afirmaciones = b.buscar(M.AFIRMACION, "referidos", [absorbida])
    reasignar(cx, afirmaciones, mapa, absorbida)
    _sustituidas_siguen(cx, b.buscar(M.CLAVE_HISTORICA, "referidos", [absorbida]), mapa)
    eventos = b.buscar(M.EVENTO, "referidos", [absorbida])
    for e in eventos:
        b.cambiar(M.EVENTO, e["id"], entidad_id=mapa.get(e["entidad_id"], e["entidad_id"]),
                  lugar_id=mapa.get(e.get("lugar_id"), e.get("lugar_id")),
                  tiempo=volcar(sustituir_ids(json.loads(e["tiempo"]), mapa)) if e.get("tiempo") else None,
                  referidos=sorted({mapa.get(i, i) for i in e["referidos"]}))
        cx.restringir_por_fusion(M.EVENTO, e["id"], absorbida)
    repasar_avisos(cx, eventos)
    for p in b.buscar(M.PARTICIPACION, "entidad_id", [absorbida]):
        b.cambiar(M.PARTICIPACION, p["id"], entidad_id=superviviente)
    for q in b.buscar(M.EQUIVALENCIA, "entidades", [absorbida]):
        par = sorted(mapa.get(i, i) for i in q["entidades"])
        if q["estado"] != "vigente" and not q.get("clave_par"):
            if par[0] != par[1]:                             # ya es parte de otra: la sigue, pero no vuelve a ocupar su lugar
                b.cambiar(M.EQUIVALENCIA, q["id"], entidades=par)
            continue
        clave = clave_par(*par, q["ambito_id"], q.get("nota_de"))
        otra = next((o for o in b.buscar(M.EQUIVALENCIA, "clave_par", [clave]) if o["id"] != q["id"]), None)
        if par[0] == par[1] or otra is not None:
            aparte = _se_aparta(cx, q, otra) if otra is not None else None
            se_va, queda = (otra, q) if otra is not None and aparte is otra else (q, otra)
            # Lo que alguien retiró no sostiene a la que queda.
            retirada = se_va["estado"] != "vigente"
            b.cambiar(M.EQUIVALENCIA, se_va["id"], estado="retractada", clave_par=None,
                      motivo_estado="absorbida_por_una_fusion", absorbida_en=queda["id"] if queda is not None else None,
                      union_revision=cx.revision + 1, union_aparte=True if aparte is not None else None,
                      union_retirada=retirada or None)
            if queda is not None and aparte is None and libre(q) and libre(queda):
                asentar(cx, M.EQUIVALENCIA, queda["id"])                     # con los apoyos de las dos: ninguna cierra lo que sostiene la otra
            elif queda is not None and aparte is None and not retirada:
                # Sin apuntarle la fusión: es la otra la que habla de la absorbida, y ya cuenta mientras siga unida (`Contexto.unidas`).
                suyo = N(q["nivel"])
                cx.restringir(M.EQUIVALENCIA, queda["id"], [suyo, *cx.que_cierran(suyo, [b.nodo(M.ENTIDAD, absorbida)])], aunque_humano=True)
            if queda is not q:
                continue
        b.cambiar(M.EQUIVALENCIA, q["id"], entidades=par, clave_par=clave)
        cx.restringir_por_fusion(M.EQUIVALENCIA, q["id"], absorbida)


def _se_aparta(cx: Contexto, una: Registro, otra: Registro) -> Registro | None:
    """De dos equivalencias que pasan a decir lo mismo, la que no puede cerrar ni retirar a la otra: la que no ve quien ordena."""
    quien = quien_ordena(cx)
    ve_una, ve_otra = (quien.ve(M.EQUIVALENCIA, q["id"]) for q in (una, otra))
    return None if ve_una == ve_otra else otra if ve_una else una


def a_su_manera(suyo: str, hecho: Mapping[str, Any], ambito_id: str, nota: list[str] | None) -> str:
    """Lo que dice `hecho` (los campos de una afirmación, o los que cambian), con las palabras de una fuente (`suyo`): solo toma de él lo que
    hace que sea ese hecho y no otro. Que la expresión original pasara a ser la de otra fuente, o la de quien la edita sin haber visto esta,
    sería atribuirle lo que no dijo."""
    propio = json.loads(suyo)

    def clave(campos: Mapping[str, Any]) -> str:
        return claves_de(Claim.model_validate({**propio, **campos}), ambito_id, nota)[0]
    cambia = {k: v for k, v in hecho.items() if k in EDITABLES and v != propio.get(k)}
    es = clave(cambia)
    for k in sorted(cambia):
        sin = {x: v for x, v in cambia.items() if x != k}
        try:
            cambia = sin if clave(sin) == es else cambia
        except ValidationError:                          # sin ese campo no diría nada: el objeto y el valor cambian a la vez
            continue
    return volcar(Claim.model_validate({**propio, **cambia}))


def con_sus_palabras(cx: Contexto, r: Registro, ingesta: Claim) -> str:
    """Lo que dice hoy la afirmación, con las palabras con que lo dijo esa fuente, también si alguien la editó o separó sus entidades y ya
    no es exactamente lo que dijo. Las de la pieza solo si no se puede decir de otro modo."""
    hoy = {i: cx.resolver(i) if cx.b.nodo(M.ENTIDAD, i) is not None else resolucion.seguir(cx.b, cx.b.nodo(M.AFIRMACION, i))["id"]
           for i in referidos_de(ingesta)}
    hoy |= {ingesta.subject_id: r["sujeto_id"], **({ingesta.object_entity_id: r["objeto_id"]} if ingesta.object_entity_id else {})}
    try:
        props = props_afirmacion(canonica(ingesta, hoy, r["id"]), r["ambito_id"], r.get("nota_de"))
    except ValidationError:                              # sujeto y objeto son hoy la misma entidad
        return r["contenido"]
    return props["contenido"] if props["clave_logica"] == r["clave_logica"] else a_su_manera(
        props["contenido"], json.loads(r["contenido"]), r["ambito_id"], r.get("nota_de"))


def _marcas(cx: Contexto, afirmacion_id: str, documento_id: str) -> list[str] | None:
    """Las de `dicha_en`, si el documento ha dejado de decirla o vuelve a decirla. None: nada que anotar."""
    b = cx.b
    r = b.nodo(M.AFIRMACION, afirmacion_id)
    dice = sostenida(b, [a for a in b.buscar(M.APOYO, "afirmacion_id", [afirmacion_id]) if a["document_id"] == documento_id])
    marcas = {x.split()[0]: x for x in r.get("dicha_en") or []}
    decia = marcas[documento_id].endswith(" si") if documento_id in marcas else True
    if dice == decia:
        return None
    marcas[documento_id] = f"{documento_id} {cx.revision + 1} {'si' if dice else 'no'}"
    return sorted(marcas.values())


def anotar_quien_la_dice(cx: Contexto, afirmacion_id: str, documento_id: str) -> None:
    """Un documento deja de decirla en su versión nueva, o vuelve a decirla: con qué revisión (`visto`). Ni añade ni quita apoyos,
    y no dejaría otro rastro."""
    if (marcas := _marcas(cx, afirmacion_id, documento_id)) is not None:
        cx.b.cambiar(M.AFIRMACION, afirmacion_id, dicha_en=marcas)


def en_revision(b: Borrador, d: Registro) -> set[str]:
    """Lo que la versión publicada del documento trae pendiente de revisión."""
    return {resolucion.seguir(b, b.nodo(M.AFIRMACION, i))["id"] for i in d.get("en_revision") or []}


def precargar_sosten(b: Borrador, afirmaciones: Iterable[str]) -> list[Registro]:
    """Lee de una vez lo que hace falta para saber si siguen sostenidas, y devuelve sus apoyos."""
    ids = sorted(set(afirmaciones))
    b.precargar(M.AFIRMACION, ids)
    apoyos = b.buscar(M.APOYO, "afirmacion_id", ids)
    b.precargar(M.DOCUMENTO, {a["document_id"] for a in apoyos})
    ultimos: dict[tuple[str, str], Registro] = {}            # `sostenida` empieza por el último, y casi siempre le basta
    for a in apoyos:
        clave = a["afirmacion_id"], a["document_id"]
        if clave not in ultimos or a["revision"] >= ultimos[clave]["revision"]:
            ultimos[clave] = a
    b.precargar(M.EVIDENCIA, {a["evidencia_id"] for a in ultimos.values()})
    b.precargar(M.FRAGMENTO, {b.nodo(M.EVIDENCIA, a["evidencia_id"])["chunk_id"] for a in ultimos.values()})
    return apoyos


def _del_documento(cx: Contexto, documento_id: str, afirmaciones: Iterable[str]) -> list[str]:
    """De ellas, las que ese documento apoya."""
    return sorted({a["afirmacion_id"] for a in precargar_sosten(cx.b, afirmaciones) if a["document_id"] == documento_id})


def _sin_sosten(cx: Contexto, afirmacion_id: str) -> bool:
    b = cx.b
    return b.nodo(M.AFIRMACION, afirmacion_id)["estado"] == "vigente" and not sostenida(b, b.buscar(M.APOYO, "afirmacion_id", [afirmacion_id]))


def pide_repaso(cx: Contexto, documento_id: str, afirmaciones: Iterable[str]) -> list[str]:
    """Las que `repasar` cambiaría."""
    return [i for i in _del_documento(cx, documento_id, afirmaciones) if _marcas(cx, i, documento_id) is not None or _sin_sosten(cx, i)]


def repasar(cx: Contexto, documento_id: str, afirmaciones: Iterable[str]) -> int:
    """Con la versión publicada completa, lo que solo sostenía una anterior queda `reemplazada` (no se borra), salvo
    lo que la versión nueva trae pendiente de revisión: sigue vigente hasta que se acepte (o se descarte)."""
    n = 0
    for i in _del_documento(cx, documento_id, set(afirmaciones) - en_revision(cx.b, cx.b.nodo(M.DOCUMENTO, documento_id))):
        anotar_quien_la_dice(cx, i, documento_id)
        if _sin_sosten(cx, i):
            cx.b.cambiar(M.AFIRMACION, i, estado="reemplazada")
            n += 1
    return n


def reemplazar(cx: Contexto, documento_id: str) -> int:
    """`repasar` todo lo del documento, si su versión publicada está COMPLETA."""
    b = cx.b
    if not version_completa(b, b.nodo(M.DOCUMENTO, documento_id)):
        return 0
    return repasar(cx, documento_id, {a["afirmacion_id"] for a in b.buscar(M.APOYO, "document_id", [documento_id])})
