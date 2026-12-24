"""¿Sigue todo como lo vio quien da la orden? `payload["vista"]`, opcional en todas las correcciones:

    {"revision": R, "tras": [correction_id, …]}

`R` es la revisión de la bóveda que se le enseñó (`S9KBoveda.revision`); `tras`, las correcciones ya aplicadas de su misma
acción cuando se da en varios pasos. Lo que se publicó o cambió después de `R`, y no por ellas, no lo vio. Si algo de eso es
de lo que trata la orden, no se aplica nada. Se compara dentro de la transacción: no queda hueco entre mirar y escribir.

Trata de lo que la orden cambia (al resolver «por_decidir», también lo que nació de ahí); al abrir un documento o un
fragmento, de todo lo que contiene y se apoya en él; al ocultar un nombre, de las citas, afirmaciones y descripciones más
abiertas en las que se sigue leyendo. Al deshacer, de lo que tocó aquella corrección y de todo lo que cambia al deshacerla
(`alcance`), también lo que se vuelve a leer de una fuente que llegó mientras valía. Al editar, retractar, fusionar o separar, del objeto
y de lo que cambia con él: de una afirmación, también las fuentes que la dicen; de una entidad, sus nombres y, salvo al editarla,
todo lo que se dice de ella (y de la que queda). Al revelar, de los elementos y de quién los recibe: la sesión, el grupo y sus
miembros. Al revocar, de la revelación y sus concesiones. Si consta qué ve quien ordena (`quien`), solo cuenta lo que ve.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable, Iterator, Mapping

from s9k_contrato.comun import ElementoRef, NivelVisibilidad as N, TipoElemento as T, comparar_restriccion
from s9k_contrato.ids import derive_id, prefijo_de
from s9k_contrato.publicacion import Correction, CorrectionOp, OrigenClasificacion, Revelacion

from . import modelo as M
from .contexto import ETIQUETA_DE, Contexto, NoAplicable, clave_elemento
from .estado import Borrador, Registro
from .fundidas import hermanas
from .ocultacion import libre, nombra
from .quien import DE_ELLA, QuienOrdena, quien_ordena
from .resolucion import ANULADA
from .revelaciones import las_suyas

VISTA_CAMBIADA = "VISTA_CAMBIADA"
#: Lo que no es un elemento, pero cambia lo que se lee de los elementos a los que se refiere.
DE_QUIEN = {M.APOYO: ("afirmacion_id", M.AFIRMACION), M.PARTICIPACION: ("evento_id", M.EVENTO),
            M.CLAVE_HISTORICA: ("registro_id", M.AFIRMACION), M.BLOQUEO_FUSION: ("entidades", M.ENTIDAD),
            M.CONTRADICCION: ("afirmaciones", M.AFIRMACION)}
_OBJETO = {"ent": M.ENTIDAD, "clm": M.AFIRMACION, "idn": M.EQUIVALENCIA}
#: De qué trata la orden: etiqueta, registro y, si lo dice otra cita, esa cita.
Pieza = tuple[str, Registro, Registro | None]


def comprobar(cx: Contexto, c: Correction, apoyado_en: Callable[..., list[tuple[str, Registro, Any]]]) -> None:
    """Con la orden ya planificada y sin escribir. No dice qué ha cambiado: puede ser algo que quien ordena no ve."""
    ajenas = _ajenas(cx, c)
    if not ajenas:
        return
    if _han_cambiado(cx, ajenas, list(_de_que_trata(cx, c, apoyado_en)), _quien(cx, c)):
        raise _cambiada(c)


def comprobar_corregido(cx: Contexto, c: Correction) -> None:
    """Las demás operaciones, con la orden ya planificada, o cuando no se ha podido: quizá sea por lo que cambió sin que lo viera."""
    ajenas = _ajenas(cx, c)
    if not ajenas:
        return
    b, plan, quien = cx.b, cx.b.plan(), _quien(cx, c)
    escritos = {(e, r["id"]) for e, rs in plan.crear.items() for r in rs} | {(e, i) for e, fs in plan.cambiar.items() for i, _ in fs}
    suyas = {x for x in escritos if x[0] in DE_QUIEN or x[0] in ETIQUETA_DE.values()}
    piezas = {clave: r for x in sorted(suyas) for clave, r, _ in elementos_de(b, *x)}
    otros: set[str] = set()                                  # de lo que también trata y no es un elemento
    if c.op == CorrectionOp.revelar:
        elementos, otros = _que_se_revela(cx, c, quien)
        piezas |= elementos
    elif c.op == CorrectionOp.revocar_revelacion:
        otros = _que_se_revoca(cx, c)
    else:
        piezas |= _que_se_corrige(cx, c)
    piezas = {clave: r for clave, r in piezas.items() if quien.ve(*clave)}

    def ids(etiqueta: str) -> list[str]:
        return [i for e, i in piezas if e == etiqueta]
    citas = {x for (e, _), r in piezas.items() if e == M.EQUIVALENCIA for x in quien.sus_citas(r)}
    piezas |= {(M.EVIDENCIA, x): r for x in sorted(citas) if (r := b.nodo(M.EVIDENCIA, x)) is not None}
    llegados = [x for e, campo, de in ((M.APOYO, "afirmacion_id", M.AFIRMACION), (M.PARTICIPACION, "evento_id", M.EVENTO))
                for x in b.buscar(e, campo, ids(de)) if quien.ve(e, x["id"])]
    if any(x["revision"] in ajenas for x in llegados) or _con_recibo(cx, ajenas, otros) or _han_cambiado(
            cx, ajenas, [(e, r, None) for (e, _), r in piezas.items()], quien, {i for e, i in suyas if quien.ve(e, i)} | otros):
        raise _cambiada(c)


def _que_se_corrige(cx: Contexto, c: Correction) -> dict[tuple[str, str], Registro]:
    """Al editar, retractar, fusionar o separar: los objetos que nombra y lo que cambia con ellos."""
    b, res = cx.b, {}
    objetos = list(c.target_ids)
    if c.op == CorrectionOp.fusionar:
        objetos.append(c.payload["superviviente"])
    for i in objetos:
        etiqueta = _OBJETO.get(prefijo_de(i) or "")
        if etiqueta is None or (r := b.nodo(etiqueta, i)) is None:
            continue
        res[(etiqueta, i)] = r
        if etiqueta == M.ENTIDAD:
            res |= {(M.NOMBRE, x["id"]): x for x in b.buscar(M.NOMBRE, "titular_id", [i])}
            if c.op != CorrectionOp.editar:
                res |= {(e, x["id"]): x for e, campo in DE_ELLA for x in b.buscar(e, campo, [i])}
    return res


def _que_se_revela(cx: Contexto, c: Correction, quien: QuienOrdena) -> tuple[dict[tuple[str, str], Registro], set[str]]:
    """Los elementos y a quién: la propuesta, la sesión, el grupo con sus miembros. Descartar una propuesta no enseña nada."""
    b, propuesta = cx.b, c.payload.get("propuesta_id")
    if propuesta is not None:
        p = b.nodo(M.PROPUESTA, propuesta)
        if p is None or c.payload.get("descartar"):
            return {}, {propuesta}
        elementos, sesion, a_quien = [ElementoRef.model_validate_json(e) for e in p["elementos"]], p.get("session_id"), p.get("destinatario_id")
        otros = {propuesta}
    else:
        r = Revelacion.model_validate(c.payload["revelacion"])
        elementos, sesion, a_quien = r.elementos, r.session_id, r.destinatario.id
        otros = {x for x in (r.corrige_a, r.propuesta_id) if x} | {
            n["id"] for n in las_suyas(b, r.elementos, r.revelacion_id, quien)}      # la de otra persona que no ve, no
    piezas: dict[tuple[str, str], Registro] = {}
    for e in elementos:                                      # también los que ya no están vigentes: alguien los ha retirado
        etiqueta = ETIQUETA_DE.get(e.tipo)
        if etiqueta in (M.NOMBRE, M.DESCRIPCION):
            piezas |= {(etiqueta, x["id"]): x for x in b.buscar(etiqueta, "elemento_clave", [clave_elemento(e)])}
        elif etiqueta is not None and (x := b.nodo(etiqueta, e.id)) is not None:
            piezas[(etiqueta, e.id)] = x
    if a_quien and (x := b.nodo(M.ENTIDAD, a_quien)) is not None:
        piezas[(M.ENTIDAD, a_quien)] = x
    miembros = {m["id"] for m in b.buscar(M.MEMBRESIA, "grupo_id", [a_quien])
                if quien.ve(M.ENTIDAD, m["personaje_id"])} if a_quien else set()
    return piezas, otros | miembros | {x for x in (sesion, a_quien) if x}


def _que_se_revoca(cx: Contexto, c: Correction) -> set[str]:
    """La revelación entera, con lo que otra persona ya haya revocado de ella."""
    b = cx.b
    revelaciones = {(b.nodo(M.CONCESION, i) or {}).get("revelacion_id", i) for i in c.target_ids}
    concesiones = {x["id"] for x in b.buscar(M.CONCESION, "revelacion_id", revelaciones)}
    registros = {x["id"] for x in b.buscar(M.REVELACION, "revoca_a", revelaciones)}
    return revelaciones | concesiones | registros | {M.huella("revocacion", i) for i in concesiones}


def _con_recibo(cx: Contexto, ajenas: set[int], objetos: set[str]) -> bool:
    """¿Hubo en esas revisiones una orden sobre alguno? El catálogo y las revelaciones no dejan otro rastro de cuándo."""
    recibos = [derive_id("rcp", cx.vault, i, str(rev)) for i in sorted(objetos) if prefijo_de(i) for rev in sorted(ajenas)]
    cx.b.precargar(M.RECIBO, recibos)
    return any(cx.b.nodo(M.RECIBO, x) is not None for x in recibos)


def comprobar_deshacer(cx: Contexto, c: Correction, motivo: NoAplicable | None = None) -> None:
    """Con todo planificado, también lo que se vuelve a leer. `motivo`: por qué no se puede deshacer; si es por algo que quien
    ordena no llegó a ver, tampoco se le dice."""
    try:
        ajenas = _ajenas(cx, c)
    except (KeyError, TypeError) as e:
        raise NoAplicable("CORRECCION_NO_APLICABLE", "«vista» incompleta o inválida", c.correction_id) from e
    b = cx.b
    previa, quien = b.nodo(M.CORRECCION, c.undo_of), _quien(cx, c)
    if not ajenas or previa is None:
        return
    registrado, plan = json.loads(previa["cambios"]), b.plan()
    tocado = {(e, i) for e, i, *_ in [*registrado["altas"], *registrado["cambios"]]}
    esperaban: set[str] = set()                              # fuentes que dijeron algo de ello y no se pudo publicar entonces
    if motivo is None:
        tocado |= {(e, r["id"]) for e, rs in plan.crear.items() for r in rs} | {(e, i) for e, fs in plan.cambiar.items() for i, _ in fs}
        esperaban = {d for rs in plan.antes.values() for r in rs.values() for d in r.get("en_espera") or []
                      if quien.ve(M.DOCUMENTO, d)}
    suyas = {x for x in tocado if x[0] in DE_QUIEN or x[0] in ETIQUETA_DE.values()}
    piezas: list[Pieza] = [(e, r, None) for x in sorted(suyas) for (e, _), r, _ in elementos_de(b, *x)]
    antes = [b.nodo(M.CORRECCION, i) for i in (motivo.deshacer_antes if motivo is not None else ())]
    if (any(r["revision"] in ajenas for r in [*b.buscar(M.LOTE, "documentos", esperaban), *(x for x in antes if x is not None)])
            or _han_cambiado(cx, ajenas, piezas, quien, {i for e, i in suyas if quien.ve(e, i)})):
        raise _cambiada(c)


def comprobar_registro(cx: Contexto, vista: Mapping[str, Any] | None, objeto: str, de_que_trata: Callable[[], list[Registro | None]]) -> None:
    """Antes de registrar una sesión o una membresía, y de mirar nada más: otro motivo contaría qué ha cambiado. Sin `vista`, nada."""
    if vista is None:
        return
    vio = vista.get("revision") if isinstance(vista, Mapping) and set(vista) == {"revision"} else None
    if type(vio) is not int or not 0 <= vio <= cx.revision:
        raise NoAplicable("VISTA_INVALIDA", "«vista» incompleta o inválida", objeto)
    if any(r is not None and (r.get("cambio_revision") or 0) > vio for r in de_que_trata()):
        raise _cambiado(objeto)


def _cambiada(c: Correction) -> NoAplicable:
    return _cambiado(c.target_ids[0])


def _cambiado(objeto: str) -> NoAplicable:
    return NoAplicable(VISTA_CAMBIADA, "lo publicado ha cambiado desde que se miró: no se ha aplicado nada; vuelve a mirarlo", objeto)


def elementos_de(b: Borrador, etiqueta: str, ident: str) -> Iterator[tuple[tuple[str, str], Registro, list[str]]]:
    """El elemento, o aquellos a los que se refiere con el nivel de lo que se refiere a ellos."""
    r = b.nodo(etiqueta, ident)
    if r is None:                                            # aún no existe en este estado
        return
    campo, suya = DE_QUIEN.get(etiqueta, (None, None))
    if campo is None or suya is None:
        yield (etiqueta, ident), r, []
        return
    ids = r.get(campo) or []
    for i in ids if isinstance(ids, list) else [ids]:
        if (x := b.nodo(suya, i)) is not None:
            yield (suya, i), x, [r["nivel"]] if r.get("nivel") else []


def _quien(cx: Contexto, c: Correction) -> QuienOrdena:
    return quien_ordena(cx, c.payload["vista"]["revision"])


def _han_cambiado(cx: Contexto, ajenas: set[int], piezas: list[Pieza], quien: QuienOrdena, suyas: Iterable[str] = ()) -> bool:
    """`suyas`: ids de registros que no son elementos y también cuentan (apoyos, participaciones…)."""
    b = cx.b
    piezas = [(e, r, cita) for e, r, cita in piezas if quien.ve(e, r["id"]) and (cita is None or quien.ve(M.EVIDENCIA, cita["id"]))]
    ids, documentos, todo, calculadas = _tocado(cx, ajenas, quien)
    claves = {(x["elemento_clave"], x["ambito_id"]) for _, r, cita in piezas for x in (r, cita) if x is not None}
    suyos = {x["id"] for _, r, cita in piezas for x in (r, cita) if x is not None}

    def cuenta(x: Registro) -> bool:
        """El mismo nombre puede estar en dos registros: de uno que no ve no se le dice que ha cambiado. Tampoco que ha cambiado el nivel
        que a una pieza le dan sus apoyos, si no cambia el que ve: solo cuenta si lo decidió alguien."""
        etiqueta, i = ETIQUETA_DE[T(x["elemento_clave"].split("|")[0])], x["registro_id"]
        if not (i in suyos or quien.ve(etiqueta, i)):
            return False
        if not _de_sus_apoyos(etiqueta, i, quien):
            return True
        calculados.add((etiqueta, i))
        return x["origen"] == OrigenClasificacion.humano.value and f"{etiqueta} {i}" not in calculadas.get(x["revision"], ())
    calculados = {(e, r["id"]) for e, r, _ in piezas if _de_sus_apoyos(e, r["id"], quien)}
    nuevas = any(x["revision"] in ajenas and (x["elemento_clave"], x["ambito_id"]) in claves and cuenta(x)
                 for x in b.buscar(M.CLASIFICACION, "elemento_clave", {k for k, _ in claves}))
    hoy = quien_ordena(cx)                                   # sin lo que veía entonces: se compara con lo que ve ahora
    return (nuevas or bool(piezas and todo) or not ids.isdisjoint(suyas)
            or any(hoy.le_cambia_el_nivel(e, hoy.registro(e, i), ajenas) for e, i in sorted(calculados))       # type: ignore[arg-type]
            or any(r["id"] in ids or documentos & _documentos(cx, e, r, quien) or _la_dice_otro(r, ajenas, _documentos(cx, e, r, quien))
                   for e, r, _ in piezas))


def _de_sus_apoyos(etiqueta: str, ident: str, quien: QuienOrdena) -> bool:
    """¿Tiene hoy el nivel de sus apoyos, y puede haber alguno que no vea quien ordena?"""
    return quien.consta and etiqueta in M.CON_APOYOS and (r := quien.registro(etiqueta, ident)) is not None and libre(r)


def _la_dice_otro(r: Registro, ajenas: set[int], documentos: set[str]) -> bool:
    """¿Alguna de sus fuentes ha dejado de decirla en una versión nueva, o ha vuelto a decirla?"""
    return any(doc in documentos and int(revision) in ajenas for doc, revision, _ in (x.split() for x in r.get("dicha_en") or []))


def _ajenas(cx: Contexto, c: Correction) -> set[int]:
    """Las revisiones posteriores a lo que vio, sin contar las de su propia acción."""
    vista = c.payload["vista"]
    vio, suyas = vista["revision"], vista.get("tras") or []
    if type(vio) is not int or not 0 <= vio <= cx.revision or not isinstance(suyas, list):
        raise TypeError("vista")
    propias = set()
    for i in suyas:
        r = cx.b.nodo(M.CORRECCION, i)
        if r is None or r["autor"] != c.author:
            raise TypeError("vista.tras")
        propias.add(r["revision"])
    return set(range(vio + 1, cx.revision + 1)) - propias


def _tocado(cx: Contexto, ajenas: set[int], quien: QuienOrdena) -> tuple[set[str], set[str], bool, dict[int, set[str]]]:
    """Lo que cambiaron en esas revisiones las correcciones (ids) y las órdenes sobre documentos enteros; y si alguna fue
    sobre toda la bóveda. Lo que nació o cambió de nivel consta además en el historial de clasificación. Y, por revisión, las piezas a
    las que el nivel se lo daban, antes y después, sus apoyos."""
    ids: set[str] = set()
    documentos: set[str] = set()
    todo, calculadas = False, {}
    for r in cx.b.listar(M.CORRECCION):
        if r.get("revision") in ajenas:
            cambios = json.loads(r["cambios"])
            ids |= {i for _, i in cambios["altas"]}
            de = cx.b.nodo(M.CORRECCION, r["deshace"]) if r.get("deshace") else r
            ids |= {i for _, i in hermanas(cx, (de or {}).get("decidido_de") or [], (de or {}).get("vale_para") or [])}
            # A quien no lo ve todo no se le cuenta lo que en una pieza suya solo cambió por otra.
            suyas = calculadas[r["revision"]] = {*(r.get("niveles_calculados_antes") or [])} & {*(r.get("niveles_calculados_despues") or [])}
            if _edita(cx, r):                                # las palabras de una de sus fuentes, si la ve
                hechos = {a["afirmacion_id"] for e, i, _ in cambios["cambios"] if e == M.APOYO and (a := quien.registro(e, i)) is not None}
                for i in sorted(hechos):                     # como está publicado: con el nivel que le ponga esta orden vería otros
                    vistos = quien.apoyos_que_ve(h := quien.registro(M.AFIRMACION, i))
                    ids |= {h["id"]} if vistos is None or vistos & {i for _, i, _ in cambios["cambios"]} else set()
            ids |= {i for e, i, props in cambios["cambios"] if not quien.consta or quien.se_nota(e, i, props, f"{e} {i}" in suyas)}
    for r in cx.b.listar(M.MIGRACION):
        if r.get("revision") in ajenas and r.get("clase") != "aviso_resuelto":
            documentos |= {r["documento_id"]} if r.get("documento_id") else set()
            todo = todo or not r.get("documento_id")
    return ids, documentos, todo, calculadas


def _edita(cx: Contexto, r: Registro) -> bool:
    """¿Es una edición, o lo que la deshace?"""
    de = cx.b.nodo(M.CORRECCION, r["deshace"]) if r.get("deshace") else r
    return de is not None and de["op"] == CorrectionOp.editar.value


def _documentos(cx: Contexto, etiqueta: str, r: Registro, quien: QuienOrdena) -> set[str]:
    """Los que la dicen, entre los que ve quien ordena."""
    if etiqueta == M.DOCUMENTO:
        return {r["id"]}
    if etiqueta == M.AFIRMACION:
        def ve(a: Registro) -> bool:                         # uno que nace con esta misma orden no está publicado
            return quien.ve(*((M.APOYO, a["id"]) if quien.registro(M.APOYO, a["id"]) is not None else (M.EVIDENCIA, a["evidencia_id"])))
        return {a["document_id"] for a in cx.b.buscar(M.APOYO, "afirmacion_id", [r["id"]]) if ve(a)}
    return {r["document_id"]} if r.get("document_id") else {
        e["document_id"] for i in quien.sus_citas(r) if (e := cx.b.nodo(M.EVIDENCIA, i)) is not None}


def _abre(antes: N, nivel: N) -> bool:
    return antes == N.pendiente_clasificacion or comparar_restriccion(nivel, antes) not in ("igual", "mayor")


def _de_que_trata(cx: Contexto, c: Correction, apoyado_en: Callable[..., list[tuple[str, Registro, Any]]]) -> Iterator[Pieza]:
    b, plan, nivel = cx.b, cx.b.plan(), N(c.payload["nivel"])
    for etiqueta in sorted(set(ETIQUETA_DE.values())):
        for i, _ in plan.cambiar.get(etiqueta, ()):
            yield etiqueta, b.nodo(etiqueta, i), None        # type: ignore[misc]
    if c.payload.get("por_decidir"):
        return
    for x in c.payload.get("elementos") or []:
        ref = ElementoRef.model_validate(x)
        if ref.tipo in (T.nombre, T.alias):
            textos = {n["texto"] for n in b.buscar(M.NOMBRE, "elemento_clave", [clave_elemento(ref)])
                      if n["ambito_id"] == c.payload["ambito_id"]}
            for t in sorted(textos):
                yield from _donde_se_lee(cx, t, c.payload["ambito_id"], nivel, _quien(cx, c))
    for i in c.target_ids if not c.payload.get("elementos") else ():
        etiqueta = {"doc": M.DOCUMENTO, "chk": M.FRAGMENTO}.get(prefijo_de(i) or "")
        if etiqueta is None or not _abre(N((plan.antes.get(etiqueta, {}).get(i) or {}).get("nivel") or nivel), nivel):
            continue
        doc = i if etiqueta == M.DOCUMENTO else b.nodo(etiqueta, i)["document_id"]                # type: ignore[index]
        citas = [e for e in b.buscar(M.EVIDENCIA, "document_id", [doc]) if i in (doc, e["chunk_id"]) and e["estado"] != ANULADA]
        yield from ((M.EVIDENCIA, e, None) for e in citas)
        yield from ((M.FRAGMENTO, f, None) for f in b.buscar(M.FRAGMENTO, "document_id", [doc]) if i in (doc, f["id"]))
        yield from ((e, r, None) for e, r, _ in apoyado_en(cx, doc, {x["id"] for x in citas}))


def _donde_se_lee(cx: Contexto, nombre: str, ambito: str, nivel: N, quien: QuienOrdena) -> Iterator[Pieza]:
    """En el ámbito del nombre y en los que cuelgan de él; lo que ya es igual de reservado o más no lo delata."""
    b = cx.b

    def abierta(r: Registro) -> bool:
        return (r["estado"] in ("vigente", "reemplazada") and r["nivel"] != N.pendiente_clasificacion.value
                and _abre(nivel, N(r["nivel"])) and ambito in cx.cadena(r["ambito_id"]))
    for etiqueta, campo in ((M.EVIDENCIA, "cita"), (M.DESCRIPCION, "texto")):
        yield from ((etiqueta, r, None) for r in b.listar(etiqueta) if nombra(r[campo], nombre) and abierta(r))
    for r in b.listar(M.AFIRMACION):
        if _dice(r["contenido"], nombre) and abierta(r):
            yield M.AFIRMACION, r, None
    for a in b.listar(M.APOYO):                              # la misma afirmación, con las palabras de otra fuente
        if not _dice(a["contenido"], nombre) or not quien.ve(M.APOYO, a["id"]):
            continue
        if abierta(r := b.nodo(M.AFIRMACION, a["afirmacion_id"])):                                     # type: ignore[arg-type]
            yield M.AFIRMACION, r, b.nodo(M.EVIDENCIA, a["evidencia_id"])                         # type: ignore[misc]


def _dice(contenido: str, nombre: str) -> bool:
    def textos(v: Any) -> Iterable[str]:
        if isinstance(v, (dict, list)):
            for x in v.values() if isinstance(v, dict) else v:
                yield from textos(x)
        elif isinstance(v, str):
            yield v
    return any(nombra(t, nombre) for t in textos(json.loads(contenido)))


__all__ = ["DE_QUIEN", "VISTA_CAMBIADA", "comprobar", "comprobar_corregido", "comprobar_deshacer", "elementos_de"]
