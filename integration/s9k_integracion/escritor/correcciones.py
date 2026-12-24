"""Correcciones humanas (`KnowledgeWriter.apply_correction`). Prevalecen sobre el motor, se registran
con autor y se deshacen restaurando exactamente lo que cambiaron, si nada posterior lo ha tocado.

`Correction.payload` por operación:
- editar: {"cambios": {...}} sobre una afirmación, o {"nombre": str, "tipo": {code, label_es}} sobre una entidad;
- retractar: {};
- fusionar: {"superviviente": id} (los demás `target_ids` se absorben);
- separar: {"nombre": str, "tipo": {code, label_es}, "afirmaciones": [clm], "nombres": [ElementoRef]};
- cambiar_visibilidad: {"nivel": str, "elementos": [ElementoRef] (nombres, alias, descripciones), "ambito_id": amb};
- revelar: {"revelacion": Revelacion} o {"propuesta_id": rvp, "descartar": bool};
- revocar_revelacion: `target_ids` son revelaciones (cascada) o concesiones sueltas;
- deshacer: {} con `undo_of`; al deshacer una fusión o al separar, {"nivel_bloqueo": str} (por defecto, secreto).

Lo que se publicó DESPUÉS de una corrección se vuelve a proyectar al deshacerla: queda donde habría quedado sin
ella. Si algo posterior lo impide, la orden se rechaza con su motivo y no cambia nada.
"""
from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from s9k_contrato.comun import (
    ElementoRef,
    Etiqueta,
    NivelVisibilidad as N,
    TipoElemento as T,
    combinar_restrictivo,
    comparar_restriccion,
    subclave_texto,
)
from s9k_contrato.conocimiento import Claim
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id, prefijo_de
from s9k_contrato.publicacion import Correction, CorrectionOp, OrigenClasificacion, ProcedenciaRevelacion, Revelacion

from . import modelo as M, resolucion
from .contexto import Contexto, NoAplicable, canonica, clave_elemento, ref_de, volcar
from .estado import Plan
from .identidad import (
    clave_par,
    enlazar_precision,
    fusionar,
    orden_apoyo,
    props_afirmacion,
    proyeccion_evento,
    reasignar,
    recordar_clave,
    reemplazar,
)
from .ocultacion import en_otras_versiones
from .resolucion import ANULADA, id_elemento, referidos_de
from .revelaciones import Efecto, aplicar, registro_de_revocacion, revelacion_de_propuesta, revocar_concesion

NO_APLICABLE = "CORRECCION_NO_APLICABLE"

#: Campos identitarios que una persona puede editar en una afirmación.
EDITABLES = frozenset({"subject_id", "predicate", "predicate_original", "object_entity_id", "object_value", "symmetric",
                       "polarity", "modality", "attribution", "valid_time", "vigencia", "qualifiers"})
_POR_PREFIJO = {"ent": M.ENTIDAD, "clm": M.AFIRMACION, "evd": M.EVIDENCIA, "idn": M.EQUIVALENCIA, "doc": M.DOCUMENTO,
                "chk": M.FRAGMENTO}


def _no(mensaje: str, objeto: str | None = None) -> NoAplicable:
    return NoAplicable(NO_APLICABLE, mensaje, objeto)


def _vigente(cx: Contexto, ident: str, *etiquetas: str) -> tuple[str, dict[str, Any]]:
    etiqueta = _POR_PREFIJO.get(prefijo_de(ident) or "")
    r = cx.b.nodo(etiqueta, ident) if etiqueta else None
    if r is None or r["estado"] not in ("vigente", "reemplazada") or (etiquetas and etiqueta not in etiquetas):
        raise _no("el objeto no está publicado o no admite esta corrección", ident)
    return etiqueta, r


def aplicar_correccion(cx: Contexto, c: Correction) -> Efecto:
    """Modifica el borrador. Lanza NoAplicable si no procede; repetir la misma corrección no hace nada."""
    if c.vault_id != cx.vault:
        raise NoAplicable(C.AISLAMIENTO_BOVEDA, "la corrección es de otra bóveda", c.correction_id)
    if cx.b.nodo(M.CORRECCION, c.correction_id) is not None:
        return Efecto()
    try:
        efecto = _OPERACIONES[c.op](cx, c) or Efecto()
    except (ValidationError, KeyError, TypeError) as e:
        raise _no(f"datos de la corrección incompletos o inválidos ({type(e).__name__})", c.correction_id) from e
    plan = cx.b.plan()
    cx.b.crear(M.CORRECCION, c.correction_id, op=c.op.value, objetivos=list(c.target_ids), motivo_es=c.reason_es,
               autor=c.author, deshace=c.undo_of, estado="vigente", revision=cx.revision + 1, registrado_en=c.created_at.isoformat(),
               aplicada_en=cx.instante, cambios=json.dumps(_huella_de(plan), sort_keys=True, ensure_ascii=False))
    return efecto


def _huella_de(p: Plan) -> dict[str, Any]:
    """Lo que hay que saber para deshacer: valor anterior y posterior de cada propiedad, y altas."""
    return {"altas": [[e, r["id"]] for e, rs in sorted(p.crear.items()) for r in rs],
            "cambios": [[e, i, {k: [p.antes[e][i].get(k), v] for k, v in props.items()}]
                        for e, filas in sorted(p.cambiar.items()) for i, props in filas]}


# ----------------------------------------------------------------- operaciones
def _editar(cx: Contexto, c: Correction) -> None:
    if len(c.target_ids) != 1:
        raise _no("se edita un objeto cada vez")
    ident = c.target_ids[0]
    etiqueta, r = _vigente(cx, ident, M.AFIRMACION, M.ENTIDAD)
    if etiqueta == M.AFIRMACION:
        return _editar_afirmacion(cx, c, r)
    if not {"nombre", "tipo"} & set(c.payload):
        raise _no("no hay nada que editar", ident)
    if "tipo" in c.payload:
        tipo = Etiqueta.model_validate(c.payload["tipo"])
        cx.b.cambiar(M.ENTIDAD, ident, tipo_codigo=tipo.code, tipo_es=tipo.label_es, corregida=True)
    if "nombre" in c.payload:
        _nombre_preferido(cx, ident, c.payload["nombre"], r["ambito_id"], c.author)
    return None


def _nombre_preferido(cx: Contexto, titular: str, texto: str, ambito_id: str, por: str) -> None:
    """El nombre nuevo hereda la clasificación del preferido anterior: renombrar no abre nada."""
    if not isinstance(texto, str) or not texto.strip():
        raise _no("el nombre no puede estar vacío", titular)
    previos = [n for n in cx.b.buscar(M.NOMBRE, "titular_id", [titular]) if n.get("preferido") and n["ambito_id"] == ambito_id]
    niveles = [N(n["nivel"]) for n in previos] or [N(cx.b.nodo(M.ENTIDAD, titular)["nivel"])]
    for n in previos:
        cx.b.cambiar(M.NOMBRE, n["id"], preferido=False)
    ref = ElementoRef(tipo=T.nombre, id=titular, subclave=subclave_texto(texto))
    r = resolucion.nombre(cx.b, ref, titular, ambito_id)
    ident = r["id"] if r is not None else id_elemento("nombre", ref, ambito_id)
    if r is None:
        cx.crear_elemento(M.NOMBRE, ident, ref, ambito_id, niveles[0], niveles, origen=OrigenClasificacion.humano, por=por,
                          titular_id=titular, texto=texto, clase="nombre", preferido=True, evidencias=[])
    else:
        cx.b.cambiar(M.NOMBRE, ident, preferido=True, estado="vigente")


def _editar_afirmacion(cx: Contexto, c: Correction, r: dict[str, Any]) -> None:
    cambios = c.payload["cambios"]
    ajenos = set(cambios) - EDITABLES
    if ajenos or not cambios:
        raise _no(f"campos no editables: {sorted(ajenos)}" if ajenos else "no hay nada que editar", r["id"])
    nueva = Claim.model_validate({**json.loads(r["contenido"]), **cambios})
    cadena = cx.cadena(r["ambito_id"])
    for i in referidos_de(nueva):
        af = cx.b.nodo(M.AFIRMACION, i)
        motivo = None if af is not None and af["ambito_id"] in cadena else cx.disponible(i, cadena)
        if motivo:
            raise NoAplicable(*motivo, i)
    for a in cx.b.buscar(M.APOYO, "afirmacion_id", [r["id"]]):   # una migración de claves conserva la edición
        cx.b.cambiar(M.APOYO, a["id"], contenido=volcar(nueva))
    props = props_afirmacion(nueva, r["ambito_id"])
    if props["clave_logica"] == r["clave_logica"]:
        cx.b.cambiar(M.AFIRMACION, r["id"], **props, corregida=True)
        return
    if cx.b.buscar(M.AFIRMACION, "clave_logica", [props["clave_logica"]]):
        raise _no("ya hay publicada una afirmación idéntica a la corregida: retira esta", r["id"])
    # La clave antigua queda registrada: una reingesta no resucita lo que una persona corrigió.
    for h in cx.b.buscar(M.CLAVE_HISTORICA, "registro_id", [r["id"]]):
        if h["estado"] == "vigente":
            cx.b.cambiar(M.CLAVE_HISTORICA, h["id"], sustituida=True)
    recordar_clave(cx, r, sustituida=True)
    cx.b.cambiar(M.AFIRMACION, r["id"], **props, corregida=True, precisa_a=None,
                 claves_anteriores=sorted({*(r.get("claves_anteriores") or []), r["clave_logica"]}))


def _retractar(cx: Contexto, c: Correction) -> None:
    for i in c.target_ids:
        etiqueta, _ = _vigente(cx, i, M.AFIRMACION, M.ENTIDAD, M.EQUIVALENCIA)
        cx.b.cambiar(etiqueta, i, estado="retractada", motivo_estado="correccion_humana")


def _fusionar(cx: Contexto, c: Correction) -> None:
    superviviente = c.payload["superviviente"]
    absorbidas = [i for i in dict.fromkeys(c.target_ids) if i != superviviente]
    if not absorbidas:
        raise _no("una fusión necesita al menos dos entidades")
    for i in absorbidas:
        _bloquear(cx, i, superviviente, "retirado")
        fusionar(cx, i, superviviente)


def _bloquear(cx: Contexto, a: str, b: str, estado: str, nivel: str | None = None) -> None:
    """El escritor aplica siempre el bloqueo. Al motor solo se le entrega si su alcance puede ver `nivel`: que una
    persona separó dos entidades indica que alguien las creyó la misma."""
    ident = M.huella("bloqueo", *sorted([a, b]))
    if cx.b.nodo(M.BLOQUEO_FUSION, ident) is not None:
        cx.b.cambiar(M.BLOQUEO_FUSION, ident, estado=estado, **({"nivel": nivel} if nivel else {}))
    elif estado == "vigente":
        ambitos = [cx.b.nodo(M.ENTIDAD, i)["ambito_id"] for i in (a, b)]
        cx.b.crear(M.BLOQUEO_FUSION, ident, entidades=sorted([a, b]), estado=estado, nivel=nivel or N.secreto.value,
                   ambito_id=max(ambitos, key=lambda i: len(cx.cadena(i))))


def _nivel_bloqueo(c: Correction) -> str:
    return N(c.payload.get("nivel_bloqueo", N.secreto)).value


def _separar(cx: Contexto, c: Correction) -> None:
    if len(c.target_ids) != 1:
        raise _no("se separa una entidad cada vez")
    origen = c.target_ids[0]
    _, r = _vigente(cx, origen, M.ENTIDAD)
    tipo = Etiqueta.model_validate(c.payload["tipo"])
    nueva = derive_id("ent", cx.vault, "separada", c.correction_id)
    cx.crear_elemento(M.ENTIDAD, nueva, ElementoRef(tipo=T.entidad, id=nueva), r["ambito_id"], N(r["nivel"]),
                      [N(x) for x in r["niveles_origen"]], origen=OrigenClasificacion.humano, por=c.author,
                      tipo_codigo=tipo.code, tipo_es=tipo.label_es, es_evento=False, evidencias=[], separada_de=origen)
    _nombre_preferido(cx, nueva, c.payload["nombre"], r["ambito_id"], c.author)
    for e in c.payload.get("nombres") or []:
        clave = clave_elemento(ElementoRef.model_validate(e))
        suyos = [n for n in cx.b.buscar(M.NOMBRE, "elemento_clave", [clave]) if n["titular_id"] == origen]
        if not suyos:
            raise _no("el nombre no es de la entidad que se separa", origen)
        for n in suyos:
            cx.b.cambiar(M.NOMBRE, n["id"], titular_id=nueva, preferido=False)
    afirmaciones = []
    for i in c.payload.get("afirmaciones") or []:
        _, a = _vigente(cx, i, M.AFIRMACION)
        if origen not in a["referidos"]:
            raise _no("la afirmación no es de la entidad que se separa", i)
        afirmaciones.append(a)
    # Cada afirmación conserva su id, su nivel y sus concesiones: separar tampoco amplía nada.
    reasignar(cx, afirmaciones, {origen: nueva}, None)
    for p in cx.b.buscar(M.PARTICIPACION, "afirmacion_id", [a["id"] for a in afirmaciones]):
        if p["entidad_id"] == origen:                        # quien participó según esa afirmación es la separada
            cx.b.cambiar(M.PARTICIPACION, p["id"], entidad_id=nueva)
    _bloquear(cx, origen, nueva, "vigente", _nivel_bloqueo(c))


def _cambiar_visibilidad(cx: Contexto, c: Correction) -> None:
    nivel = N(c.payload["nivel"])
    if nivel == N.pendiente_clasificacion:
        raise _no("clasificar es elegir un nivel")
    if c.payload.get("elementos"):
        ambito = c.payload["ambito_id"]
        for e in c.payload["elementos"]:
            ref = ElementoRef.model_validate(e)
            etiqueta = {T.nombre: M.NOMBRE, T.alias: M.NOMBRE, T.descripcion: M.DESCRIPCION, T.evento: M.EVENTO}.get(ref.tipo)
            if etiqueta is None or ref.id not in c.target_ids:
                raise _no("en «elementos» van nombres, alias, descripciones o eventos de los objetos indicados", ref.id)
            if etiqueta == M.EVENTO:
                r = cx.b.nodo(M.EVENTO, ref.id)
                rs = [r] if r is not None else []
            else:
                rs = cx.b.buscar(etiqueta, "elemento_clave", [clave_elemento(ref)])
            rs = [r for r in rs if r["ambito_id"] == ambito]
            if not rs:
                raise _no("el elemento no está publicado en ese ámbito", ref.id)
            for r in rs:
                cx.clasificar_humano(etiqueta, r["id"], nivel, c.author)
        return
    for i in c.target_ids:
        etiqueta, _ = _vigente(cx, i)
        cx.clasificar_humano(etiqueta, i, nivel, c.author)
        if etiqueta == M.FRAGMENTO:                          # una cita es parte de él: no puede quedar más a la vista
            for e in cx.b.buscar(M.EVIDENCIA, "document_id", [cx.b.nodo(M.FRAGMENTO, i)["document_id"]]):
                if e["chunk_id"] == i:
                    cx.restringir(M.EVIDENCIA, e["id"], [nivel])
        if etiqueta in (M.FRAGMENTO, M.EVIDENCIA):           # y el mismo texto en las demás versiones del documento
            for otra, j, seguro in en_otras_versiones(cx.b, etiqueta, cx.b.nodo(etiqueta, i)):
                antes = cx.b.nodo(otra, j)
                if cx.restringir(otra, j, [nivel])["nivel"] != antes["nivel"]:
                    cx.b.cambiar(otra, j, nivel_humano=True, hereda_de=[i])
                    if not seguro:                           # puede que no lo diga: que alguien lo mire
                        cx.avisar(otra, j, N(antes["nivel"]), [j])
        if etiqueta == M.DOCUMENTO:
            _adoptar_version(cx, i, nivel)


def _adoptar_version(cx: Contexto, documento_id: str, nivel: N) -> None:
    """Una persona reclasifica el documento: si su última versión estaba aparte por ser más restrictiva y ya no lo
    es más que el documento, pasa a ser la publicada y reemplaza a la anterior."""
    d = cx.b.nodo(M.DOCUMENTO, documento_id)
    if not d.get("ultima_version") or comparar_restriccion(N(d["ultimo_nivel"]), nivel) not in ("menor", "igual"):
        return
    cx.b.cambiar(M.DOCUMENTO, documento_id, **json.loads(d["ultima_version"]), ultima_revision=None, ultimo_hash=None,
                 ultimo_nivel=None, ultima_version=None)
    reemplazar(cx, documento_id)


def _revelar(cx: Contexto, c: Correction) -> Efecto:
    if "propuesta_id" in c.payload:
        p = cx.b.nodo(M.PROPUESTA, c.payload["propuesta_id"])
        if p is None or p["estado"] != "pendiente":
            raise _no("la propuesta no existe o ya está resuelta", c.payload["propuesta_id"])
        if c.payload.get("descartar"):
            cx.b.cambiar(M.PROPUESTA, p["id"], estado="descartada")
            return Efecto()
        return aplicar(cx, revelacion_de_propuesta(cx, p, ProcedenciaRevelacion.propuesta_aceptada, c.author))
    r = Revelacion.model_validate(c.payload["revelacion"])
    if r.concedida_por != c.author:
        raise _no("la revelación la concede quien firma la corrección", r.revelacion_id)
    return aplicar(cx, r)


def _revocar(cx: Contexto, c: Correction) -> Efecto:
    total = Efecto()
    for i in c.target_ids:
        if prefijo_de(i) == "con":
            total.revocadas += revocar_concesion(cx, i, c.author, c.reason_es)
        elif prefijo_de(i) == "rev":
            total.revocadas += aplicar(cx, registro_de_revocacion(cx, i, c.author, c.reason_es)).revocadas
        else:
            raise _no("solo se revocan revelaciones o concesiones", i)
    return total


#: Historial: deshacer nunca lo toca (se añade otro registro o se exige una operación propia).
_HISTORIAL = frozenset({M.CLASIFICACION, M.CORRECCION})
_DERIVADAS = frozenset({"clave_logica", "clave_sin_tiempo", "claves_anteriores"})


def _deshacer(cx: Contexto, c: Correction) -> Efecto | None:
    previa = cx.b.nodo(M.CORRECCION, c.undo_of)
    if previa is None or previa["estado"] != "vigente":
        raise _no("la corrección que se quiere deshacer no existe o ya está deshecha", c.undo_of)
    op = CorrectionOp(previa["op"])
    if op in (CorrectionOp.revelar, CorrectionOp.revocar_revelacion, CorrectionOp.deshacer):
        raise _no("una revelación se anula con revocar_revelacion, y lo revocado se revela de nuevo con otra generación: "
                  "el historial no se deshace", c.undo_of)
    huella = json.loads(previa["cambios"])
    # Lo que después se fue a otro ámbito con su documento ya no está aquí: ni impide deshacer ni se restaura.
    huella["cambios"] = [x for x in huella["cambios"] if not _se_fue(cx, x[0], x[1])]
    for etiqueta, ident, props in huella["cambios"]:
        r = cx.b.nodo(etiqueta, ident)
        # Las claves se derivan del contenido: una migración de claves posterior no impide deshacer.
        if any(r.get(k) != despues for k, (_, despues) in props.items() if etiqueta != M.AFIRMACION or k not in _DERIVADAS):
            raise _no("un cambio posterior afecta al mismo objeto: deshazlo antes", ident)
    desde = previa["revision"]
    for etiqueta, ident in huella["altas"]:
        r = cx.b.nodo(etiqueta, ident)
        if etiqueta == M.ENTIDAD and _tiene_contenido_nuevo(cx, ident, huella, desde):
            raise _no("la entidad creada por la corrección ya tiene conocimiento posterior", ident)
        if etiqueta in _HISTORIAL or r is None or "estado" not in r:
            continue
        if etiqueta == M.NOMBRE and r.get("evidencias"):      # después lo dijo una fuente: queda, como un nombre más
            cx.b.cambiar(etiqueta, ident, preferido=False)
        else:
            cx.b.cambiar(etiqueta, ident, estado=ANULADA, motivo_estado="correccion_deshecha")
    for etiqueta, ident, props in huella["cambios"]:
        r = cx.b.cambiar(etiqueta, ident, **{k: antes for k, (antes, _) in props.items()})
        if etiqueta == M.AFIRMACION and r.get("clave_logica"):
            contenido = Claim.model_validate_json(r["contenido"])
            r = cx.b.cambiar(M.AFIRMACION, ident, **{k: v for k, v in props_afirmacion(contenido, r["ambito_id"]).items() if k in _DERIVADAS})
            if (h := cx.b.nodo(M.CLAVE_HISTORICA, r["clave_logica"])) is not None and h["registro_id"] == ident:
                cx.b.cambiar(M.CLAVE_HISTORICA, h["id"], estado=ANULADA)      # vuelve a ser su clave actual
        if "nivel" in props:
            cx.anotar_restauracion(etiqueta, ident, c.author)
    for etiqueta, ident, props in huella["cambios"]:
        _sin_entidad_fundida(cx, etiqueta, ident, props)
    absorbidas = {i: props["fusionada_en"][1] for e, i, props in huella["cambios"] if e == M.ENTIDAD and "fusionada_en" in props}
    conocidos = {(e, i) for e, i, _ in huella["cambios"]} | {(e, i) for e, i in huella["altas"]}
    for absorbida, superviviente in absorbidas.items():
        _devolver(cx, absorbida, cx.resolver(superviviente), conocidos, desde, c.author)
        if not cx.b.nodo(M.ENTIDAD, absorbida).get("evidencias") and not _tiene_algo(cx, absorbida):
            cx.b.cambiar(M.ENTIDAD, absorbida, estado=ANULADA, motivo_estado=resolucion.RECLASIFICADO)   # su documento se fue
        _bloquear(cx, absorbida, superviviente, "vigente", _nivel_bloqueo(c))   # el motor no la vuelve a fundir
    afectadas = {i for e, i in conocidos if e == M.AFIRMACION}
    _recolocar_apoyos(cx, afectadas | {r["id"] for s in absorbidas.values() for r in
                                       cx.b.buscar(M.AFIRMACION, "referidos", [cx.resolver(s)])}, afectadas, desde)
    cx.b.cambiar(M.CORRECCION, c.undo_of, estado="deshecha")
    return None


def _se_fue(cx: Contexto, etiqueta: str, ident: str) -> bool:
    r = cx.b.nodo(etiqueta, ident)
    if etiqueta == M.APOYO:
        r = cx.b.nodo(M.AFIRMACION, r["afirmacion_id"])
    return r.get("estado") == ANULADA and r.get("motivo_estado") == resolucion.RECLASIFICADO


def _sin_entidad_fundida(cx: Contexto, etiqueta: str, ident: str, props: dict[str, list[Any]]) -> None:
    """Lo restaurado no puede quedar colgando de una entidad que otra corrección fundió después: nadie lo vería."""
    r = cx.b.nodo(etiqueta, ident)
    if etiqueta == M.ENTIDAD or r.get("estado") in ("unida", ANULADA, "retractada"):
        return

    def citadas(n: int) -> set[str]:
        return {x for k in ("titular_id", "entidad_id", "entidades", "referidos") if k in props
                for x in (props[k][n] if isinstance(props[k][n], list) else [props[k][n]]) if x}
    for i in sorted(citadas(0) - citadas(1)):                # solo aquellas a las que vuelve
        if cx.resolver(i) != i:
            raise _no("una fusión posterior absorbió la entidad a la que volvería: deshazla antes", i)


def _tiene_contenido_nuevo(cx: Contexto, entidad: str, huella: dict[str, Any], desde: int) -> bool:
    conocidas = {i for _, i, _ in huella["cambios"]} | {i for _, i in huella["altas"]}
    if cx.b.nodo(M.ENTIDAD, entidad).get("evidencias"):
        return True
    suyos = [*cx.b.buscar(M.AFIRMACION, "referidos", [entidad]), *cx.b.buscar(M.NOMBRE, "titular_id", [entidad]),
             *cx.b.buscar(M.DESCRIPCION, "titular_id", [entidad]), *cx.b.buscar(M.EVENTO, "referidos", [entidad]),
             *cx.b.buscar(M.EQUIVALENCIA, "entidades", [entidad])]
    apoyos = cx.b.buscar(M.APOYO, "afirmacion_id", [r["id"] for r in suyos])
    return any(r["id"] not in conocidas and r.get("estado") != ANULADA for r in suyos) or any(
        a["revision"] > desde and entidad in referidos_de(Claim.model_validate_json(a["contenido_ingesta"])) for a in apoyos)


def _tiene_algo(cx: Contexto, entidad: str) -> bool:
    return any(r["estado"] not in (ANULADA, "unida") for e, campo in (
        (M.NOMBRE, "titular_id"), (M.DESCRIPCION, "titular_id"), (M.AFIRMACION, "referidos"), (M.EVENTO, "referidos"))
        for r in cx.b.buscar(e, campo, [entidad]))


def _sin_fusion(cx: Contexto, etiqueta: str, r: dict[str, Any], por: str) -> None:
    """Lo que nació restringido por colgar de una fusión recupera el nivel de su fuente al deshacerla."""
    if r.get("nivel_sin_fusion") and not r["nivel_humano"]:
        cambia = r["nivel"] != r["nivel_sin_fusion"]
        cx.b.cambiar(etiqueta, r["id"], nivel=r["nivel_sin_fusion"], niveles_origen=[r["nivel_sin_fusion"]], nivel_sin_fusion=None)
        if cambia:
            cx.anotar_restauracion(etiqueta, r["id"], por)


def _devolver(cx: Contexto, absorbida: str, superviviente: str, conocidos: set[tuple[str, str]], desde: int, por: str) -> None:
    """Lo publicado tras la fusión con los ids de la absorbida vuelve a ella."""
    b = cx.b

    def suya(i: str) -> bool:
        return cx.resolver(i) == absorbida
    for etiqueta in (M.NOMBRE, M.DESCRIPCION):
        for r in b.buscar(etiqueta, "titular_id", [superviviente]):
            if (etiqueta, r["id"]) not in conocidos and suya(ref_de(r).id):
                r = b.cambiar(etiqueta, r["id"], titular_id=absorbida)
                _sin_fusion(cx, etiqueta, r, por)
    for e in b.buscar(M.EVENTO, "referidos", [superviviente]):
        ingesta = json.loads(e["ingesta"])
        if (M.EVENTO, e["id"]) not in conocidos and e["revision"] > desde:
            r = b.cambiar(M.EVENTO, e["id"], **proyeccion_evento(cx, ingesta))
            if r != e:
                _sin_fusion(cx, M.EVENTO, r, por)
    for p in b.buscar(M.PARTICIPACION, "entidad_id", [superviviente]):
        if (M.PARTICIPACION, p["id"]) not in conocidos and p["revision"] > desde and suya(p["entidad_ingesta"]):
            b.cambiar(M.PARTICIPACION, p["id"], entidad_id=absorbida)
    for q in b.buscar(M.EQUIVALENCIA, "entidades", [superviviente]):
        if (M.EQUIVALENCIA, q["id"]) in conocidos or q["revision"] <= desde or not any(map(suya, q["entidades_ingesta"])):
            continue
        par = sorted(cx.resolver(i) for i in q["entidades_ingesta"])
        clave = clave_par(*par, q["ambito_id"])
        repetida = any(o["id"] != q["id"] for o in b.buscar(M.EQUIVALENCIA, "clave_par", [clave]))
        r = b.cambiar(M.EQUIVALENCIA, q["id"], entidades=par, clave_par=None if repetida else clave,
                      **({"estado": ANULADA} if repetida else {}))
        _sin_fusion(cx, M.EQUIVALENCIA, r, por)


def _recolocar_apoyos(cx: Contexto, afirmaciones: set[str], previas: set[str], desde: int) -> None:
    """Cada apoyo registrado después de la corrección va a la afirmación que dice su fuente, ya sin ella."""
    b = cx.b
    for i in sorted(afirmaciones):
        r = b.nodo(M.AFIRMACION, i)
        nuevos = [a for a in sorted(b.buscar(M.APOYO, "afirmacion_id", [i]), key=orden_apoyo) if a["revision"] > desde]
        if not nuevos or r["estado"] == "unida":
            continue
        if r["corregida"] and i not in previas:
            raise _no("una edición posterior afecta a una afirmación publicada tras la corrección: deshazla antes", i)
        for h in b.buscar(M.CLAVE_HISTORICA, "registro_id", [i]):   # las claves aprendidas desde entonces se vuelven a aprender
            if h["estado"] == "vigente" and h["revision"] > desde and not h["sustituida"]:
                b.cambiar(M.CLAVE_HISTORICA, h["id"], estado=ANULADA)
        contenidos = [(a, *_sin_correccion(cx, a)) for a in nuevos]
        # Primero lo que sigue siendo de esta afirmación: solo si no queda nada suyo se reescribe ella.
        contenidos.sort(key=lambda x: x[2]["clave_logica"] != r["clave_logica"])
        libre = r["revision"] > desde
        for a, cruda, props in contenidos:
            ingesta = props_afirmacion(cruda, r["ambito_id"])["clave_logica"]
            h = resolucion.afirmacion(b, ingesta, props["clave_logica"])
            if h is not None and not h.sustituida:
                destino = h.vigente["id"]
            elif libre:
                destino = i
                b.cambiar(M.AFIRMACION, i, **props, precisa_a=None)
                _sin_fusion(cx, M.AFIRMACION, b.nodo(M.AFIRMACION, i), "escritor")
                enlazar_precision(b, i)
            else:
                destino = _parte(cx, r, a, props)
            libre = libre and destino != i
            b.cambiar(M.APOYO, a["id"], afirmacion_id=destino, contenido=b.nodo(M.AFIRMACION, destino)["contenido"],
                      afirmacion_origen_id=destino if a["afirmacion_origen_id"] == i else a["afirmacion_origen_id"])
            for p in b.buscar(M.PARTICIPACION, "afirmacion_id", [i]):
                if (p["lote_id"], p["afirmacion_lote_id"]) == (a["lote_id"], a["afirmacion_lote_id"]):
                    b.cambiar(M.PARTICIPACION, p["id"], afirmacion_id=destino)
            for ct in b.buscar(M.CONTRADICCION, "afirmaciones", [i]):
                if ct["lote_id"] == a["lote_id"] and a["afirmacion_lote_id"] in ct["afirmaciones_lote"]:
                    b.cambiar(M.CONTRADICCION, ct["id"], afirmaciones=[
                        destino if l == a["afirmacion_lote_id"] else x for x, l in zip(ct["afirmaciones"], ct["afirmaciones_lote"])])
            if resolucion.afirmacion(b, ingesta) is None:
                resolucion.recordar(b, ingesta, destino, volcar(cruda), r["ambito_id"], cx.revision + 1)
        if not b.buscar(M.APOYO, "afirmacion_id", [i]):
            b.cambiar(M.AFIRMACION, i, estado=ANULADA, clave_logica=None, motivo_estado="correccion_deshecha")


def _sin_correccion(cx: Contexto, a: dict[str, Any]) -> tuple[Claim, dict[str, Any]]:
    cruda = Claim.model_validate_json(a["contenido_ingesta"])
    mapa = {}
    for i in referidos_de(cruda):
        af = cx.b.nodo(M.AFIRMACION, i)
        mapa[i] = resolucion.seguir(cx.b, af)["id"] if af is not None else cx.resolver(i)
    ambito = cx.b.nodo(M.AFIRMACION, a["afirmacion_id"])["ambito_id"]
    return cruda, props_afirmacion(canonica(cruda, mapa), ambito)


def _parte(cx: Contexto, r: dict[str, Any], a: dict[str, Any], props: dict[str, Any]) -> str:
    """Afirmación propia para un apoyo que solo la corrección había juntado. No hereda concesiones."""
    ident = derive_id("clm", cx.vault, "separada", r["id"], props["clave_logica"], str(cx.revision + 1))
    niveles = [N(cx.b.nodo(M.EVIDENCIA, e)["nivel"]) for e in a["evidencias_conjuntas"]]
    props = props_afirmacion(Claim.model_validate_json(props["contenido"]).model_copy(update={"claim_id": ident}), r["ambito_id"])
    cx.crear_elemento(M.AFIRMACION, ident, ElementoRef(tipo=T.afirmacion, id=ident), r["ambito_id"], combinar_restrictivo(*niveles),
                      niveles, **props, separada_de=r["id"], claves_anteriores=[], corregida=False,
                      revision=cx.revision + 1, **{k: r.get(k) for k in (
                          "clave_logica_version", "instrucciones_version", "decidida_por", "auto_aceptada", "lote_id")})
    enlazar_precision(cx.b, ident)
    return ident


_OPERACIONES = {
    CorrectionOp.editar: _editar, CorrectionOp.retractar: _retractar, CorrectionOp.fusionar: _fusionar,
    CorrectionOp.separar: _separar, CorrectionOp.cambiar_visibilidad: _cambiar_visibilidad,
    CorrectionOp.deshacer: _deshacer, CorrectionOp.revelar: _revelar, CorrectionOp.revocar_revelacion: _revocar,
}
