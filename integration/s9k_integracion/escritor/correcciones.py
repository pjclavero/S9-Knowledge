"""Correcciones humanas (`KnowledgeWriter.apply_correction`). Prevalecen sobre el motor, se registran
con autor y se deshacen restaurando exactamente lo que cambiaron, si nada posterior lo ha tocado.

`Correction.payload` por operación:
- editar: {"cambios": {...}} sobre una afirmación, o {"nombre": str, "tipo": {code, label_es}} sobre una entidad;
- retractar: {} ;
- fusionar: {"superviviente": id} (los demás `target_ids` se absorben);
- separar: {"nombre": str, "tipo": {code, label_es}, "afirmaciones": [clm], "nombres": [ElementoRef]};
- cambiar_visibilidad: {"nivel": str, "elementos": [ElementoRef] (nombres, alias, descripciones), "ambito_id": amb};
- revelar: {"revelacion": Revelacion} o {"propuesta_id": rvp, "descartar": bool};
- revocar_revelacion: `target_ids` son revelaciones (cascada) o concesiones sueltas;
- deshacer: {} con `undo_of`.
"""
from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from s9k_contrato.comun import ElementoRef, Etiqueta, NivelVisibilidad as N, TipoElemento as T, subclave_texto
from s9k_contrato.conocimiento import Claim
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id, prefijo_de
from s9k_contrato.publicacion import Correction, CorrectionOp, OrigenClasificacion, ProcedenciaRevelacion, Revelacion

from . import modelo as M
from .contexto import Contexto, NoAplicable, clave_elemento, volcar
from .estado import Plan
from .identidad import fusionar, props_afirmacion, reasignar, referidos_de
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
               autor=c.author, deshace=c.undo_of, estado="vigente", registrado_en=c.created_at.isoformat(),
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
    ident = M.huella("nombre", clave_elemento(ref), ambito_id)
    if cx.b.nodo(M.NOMBRE, ident) is None:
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
    sustituida = cx.b.nodo(M.CLAVE_SUSTITUIDA, r["clave_logica"])
    if sustituida is None:
        cx.b.crear(M.CLAVE_SUSTITUIDA, r["clave_logica"], afirmacion_id=r["id"], estado="vigente", contenido=r["contenido"],
                   ambito_id=r["ambito_id"], clave_logica_version=r["clave_logica_version"])
    else:
        cx.b.cambiar(M.CLAVE_SUSTITUIDA, r["clave_logica"], afirmacion_id=r["id"], estado="vigente")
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


def _bloquear(cx: Contexto, a: str, b: str, estado: str) -> None:
    ident = M.huella("bloqueo", *sorted([a, b]))
    if cx.b.nodo(M.BLOQUEO_FUSION, ident) is not None:
        cx.b.cambiar(M.BLOQUEO_FUSION, ident, estado=estado)
    elif estado == "vigente":
        cx.b.crear(M.BLOQUEO_FUSION, ident, entidades=sorted([a, b]), estado=estado)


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
    _bloquear(cx, origen, nueva, "vigente")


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


def _deshacer(cx: Contexto, c: Correction) -> Efecto | None:
    previa = cx.b.nodo(M.CORRECCION, c.undo_of)
    if previa is None or previa["estado"] != "vigente":
        raise _no("la corrección que se quiere deshacer no existe o ya está deshecha", c.undo_of)
    op = CorrectionOp(previa["op"])
    if op in (CorrectionOp.revelar, CorrectionOp.revocar_revelacion, CorrectionOp.deshacer):
        raise _no("una revelación se anula con revocar_revelacion, y lo revocado se revela de nuevo con otra generación: "
                  "el historial no se deshace", c.undo_of)
    huella = json.loads(previa["cambios"])
    for etiqueta, ident, props in huella["cambios"]:
        r = cx.b.nodo(etiqueta, ident)
        if any(r.get(k) != despues for k, (_, despues) in props.items()):
            raise _no("un cambio posterior afecta al mismo objeto: deshazlo antes", ident)
    for etiqueta, ident in huella["altas"]:
        r = cx.b.nodo(etiqueta, ident)
        if etiqueta == M.ENTIDAD and _tiene_contenido_nuevo(cx, ident, huella):
            raise _no("la entidad creada por la corrección ya tiene conocimiento posterior", ident)
        if etiqueta not in _HISTORIAL and r is not None and "estado" in r:
            cx.b.cambiar(etiqueta, ident, estado="retractada", motivo_estado="correccion_deshecha")
    for etiqueta, ident, props in huella["cambios"]:
        cx.b.cambiar(etiqueta, ident, **{k: antes for k, (antes, _) in props.items()})
        if "nivel" in props:
            cx.anotar_restauracion(etiqueta, ident, c.author)
        if etiqueta == M.ENTIDAD and op == CorrectionOp.fusionar and "fusionada_en" in props:
            _bloquear(cx, ident, props["fusionada_en"][1], "vigente")   # el motor no la vuelve a fundir
    cx.b.cambiar(M.CORRECCION, c.undo_of, estado="deshecha")
    return None


def _tiene_contenido_nuevo(cx: Contexto, entidad: str, huella: dict[str, Any]) -> bool:
    conocidas = {i for _, i, _ in huella["cambios"]} | {i for _, i in huella["altas"]}
    return any(r["id"] not in conocidas for r in [*cx.b.buscar(M.AFIRMACION, "referidos", [entidad]),
                                                  *cx.b.buscar(M.NOMBRE, "titular_id", [entidad])])


_OPERACIONES = {
    CorrectionOp.editar: _editar, CorrectionOp.retractar: _retractar, CorrectionOp.fusionar: _fusionar,
    CorrectionOp.separar: _separar, CorrectionOp.cambiar_visibilidad: _cambiar_visibilidad,
    CorrectionOp.deshacer: _deshacer, CorrectionOp.revelar: _revelar, CorrectionOp.revocar_revelacion: _revocar,
}
