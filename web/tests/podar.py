"""Oráculo independiente: un almacén del que se han quitado los registros que un lector no ve.

No usa `proyeccion`: decide solo con las funciones del contrato a través de `escritor.lectura` y repite
hasta que no queda nada por quitar."""
from __future__ import annotations

import copy
import json

from mundo import AlmacenMemoria, V
from s9k_contrato.publicacion import TipoBeneficiario
from s9k_contrato.web import Permiso
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.estado import Borrador
from s9k_integracion.escritor.lectura import _alcanza, avisos_para, de_version, ver_afirmacion, version_completa

ELEMENTOS = (M.ENTIDAD, M.NOMBRE, M.DESCRIPCION, M.AFIRMACION, M.EVENTO, M.EQUIVALENCIA, M.EVIDENCIA, M.DOCUMENTO, M.FRAGMENTO)


def podar(almacen, ctx) -> AlmacenMemoria:
    a = AlmacenMemoria()
    a.nodos = copy.deepcopy(almacen.nodos)
    dirige = ctx.personaje_activo_id is None and any(Permiso.dirigir in p for p in ctx.permisos_por_ambito.values())

    def de(etiqueta):
        return [r for (e, _, _), r in a.nodos.items() if e == etiqueta]

    #: De las citas que ve, su fragmento y su documento, si no los ve. No se quitan, porque el escritor cuenta con ellos: se vacían al final.
    tapados = set()

    def esta(etiqueta, i):
        return (etiqueta, V, i) in a.nodos and (etiqueta, i) not in tapados

    def con_borrador(f):
        return a.leer_con(V, lambda tx: f(Borrador(tx)))
    completos = con_borrador(lambda b: {d["id"] for d in de(M.DOCUMENTO) if version_completa(b, d)})
    avisos = con_borrador(lambda b: {x["id"] for x in avisos_para(b, ctx)})
    a_medias = set()                             # documentos cuyo aviso no sale: espera también algo que no ve

    def incompleto(r):
        return r["clase"] == "por_decidir" and any(
            (p := almacen.nodos.get((e, V, i))) is not None and p["estado"] in ("vigente", "reemplazada") and not esta(e, i)
            for e, campo in ((M.FRAGMENTO, "elementos"), (M.EVIDENCIA, "evidencias")) for i in r.get(campo) or [])
    while True:
        fuera = con_borrador(lambda b: {(e, r["id"]) for e in ELEMENTOS if e != M.AFIRMACION for r in de(e) if not _alcanza(b, e, r["id"], ctx)} | {
            (M.AFIRMACION, r["id"]) for r in de(M.AFIRMACION) if not ver_afirmacion(b, r["id"], ctx).visible})
        fuera |= {(e, r["id"]) for e in (M.NOMBRE, M.DESCRIPCION) for r in de(e) if not esta(M.ENTIDAD, r["titular_id"])}
        fuera |= {(M.APOYO, r["id"]) for r in de(M.APOYO) if not esta(M.AFIRMACION, r["afirmacion_id"])}
        fuera |= {(e, r["id"]) for e in (M.AFIRMACION, M.EVENTO) for r in de(e)
                  if not all(esta(M.ENTIDAD, i) or esta(M.AFIRMACION, i) for i in r["referidos"])}
        fuera |= {(M.EQUIVALENCIA, r["id"]) for r in de(M.EQUIVALENCIA) if not all(esta(M.ENTIDAD, i) for i in r["entidades"])}
        fuera |= {(M.PARTICIPACION, r["id"]) for r in de(M.PARTICIPACION) if not (
            esta(M.AFIRMACION, r["afirmacion_id"]) and esta(M.ENTIDAD, r["entidad_id"]) and any(esta(M.EVIDENCIA, i) for i in r["evidencias"]))}
        fuera |= {(M.CONTRADICCION, r["id"]) for r in de(M.CONTRADICCION) if not (
            all(esta(M.AFIRMACION, i) for i in r["afirmaciones"]) and any(esta(M.EVIDENCIA, i) for i in r["evidencias"]))}
        fuera |= {(M.AVISO, r["id"]) for r in de(M.AVISO) if r["id"] not in avisos or incompleto(r)}
        a_medias |= {r["elemento_clave"].split("|")[1] for r in de(M.AVISO) if incompleto(r)}
        for r in de(M.CONCESION):
            c = json.loads(r["contenido"])
            suya = c["beneficiario"] == {"tipo": TipoBeneficiario.personaje.value, "id": ctx.personaje_activo_id}
            tope = ctx.tope_efectivo(c["ambito_id"])
            if not dirige and not (suya and tope.valor is not None and c["desde_sesion_orden"] <= tope.valor):
                fuera.add((M.CONCESION, r["id"]))
        if not dirige:
            vivas = {r["revelacion_id"] for r in de(M.CONCESION)}
            fuera |= {(M.REVELACION, r["id"]) for r in de(M.REVELACION) if r["id"] not in vivas}
            fuera |= {(e, r["id"]) for e in (M.CORRECCION, M.PROPUESTA, M.GRUPO, M.MEMBRESIA) for r in de(e)}
        fuera |= {(M.MEMBRESIA, r["id"]) for r in de(M.MEMBRESIA) if not esta(M.ENTIDAD, r["personaje_id"]) or (
            (t := ctx.tope_efectivo(r["ambito_id"]).valor) is not None and json.loads(r["contenido"])["desde_sesion_orden"] > t)}
        fuera |= {(M.SESION, r["id"]) for r in de(M.SESION) if ctx.tope_efectivo(r["ambito_id"]).valor is not None
                  and r["orden"] > ctx.tope_efectivo(r["ambito_id"]).valor}
        fuera |= {(e, r["id"]) for e in (M.CLASIFICACION, M.LOTE, M.CLAVE_HISTORICA, M.TEXTO) for r in de(e)}
        tapados |= fuera & {x for r in de(M.EVIDENCIA) if (M.EVIDENCIA, r["id"]) not in fuera
                            for x in ((M.FRAGMENTO, r["chunk_id"]), (M.DOCUMENTO, r["document_id"]))}
        fuera = {(e, i) for e, i in fuera if esta(e, i)}
        if not fuera:
            break
        for e, i in fuera:
            del a.nodos[(e, V, i)]
        for r in de(M.APOYO):                    # sin su cita (o las leídas con ella), un apoyo no es nada
            if not all(esta(M.EVIDENCIA, i) for i in {r["evidencia_id"], *r["evidencias_conjuntas"]}):
                del a.nodos[(M.APOYO, V, r["id"])]
    for r in a.nodos.values():
        if "evidencias" in r:
            r["evidencias"] = [i for i in r["evidencias"] if esta(M.EVIDENCIA, i)]
    suyas = {r["afirmacion_id"] for r in de(M.APOYO) if r["document_id"] in a_medias}
    for r in [*de(M.FRAGMENTO), *de(M.EVIDENCIA), *de(M.AFIRMACION)]:      # sin ese aviso, son piezas reservadas como cualquier otra
        if r.get("document_id") in a_medias or r["id"] in suyas:
            r.pop("cautela_de", None)
    for d in de(M.DOCUMENTO):                    # un documento completo lo sigue siendo sin lo que no se ve
        suyos = [f for f in de(M.FRAGMENTO) if f["document_id"] == d["id"] and de_version(f, d["source_hash"], d["revision"])]
        if d["id"] in completos:
            d["fragmentos_total"] = max(1, len(suyos))
    for r in de(M.EVIDENCIA):                    # de quien no ve el documento, solo la frase
        if (M.DOCUMENTO, r["document_id"]) in tapados:
            r.update(inicio=0, fin=len(r["cita"]), pagina=None)
    for etiqueta, i in tapados:
        a.nodos[(etiqueta, V, i)].update({"titulo": "Vacío", "ruta": "vacio.txt"} if etiqueta == M.DOCUMENTO else {
            "session_id": None, "session_order": None, "revision_documento": None})
    return a
