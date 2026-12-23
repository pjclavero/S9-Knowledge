"""Reclasificar el ámbito de un documento (PROPUESTA §4.3.4): es lo que saca de cuarentena lo que nació sin él.

Dos pasos en una sola transacción:

1. RETIRAR del ámbito antiguo todo lo que aportó el documento: queda como si no se hubiera ingerido. Lo que
   también dicen otras fuentes se queda, con el nivel de esas fuentes si es más restrictivo (nunca se abre).
2. REPRODUCIR sus lotes (`S9KLote`, guardados al publicar) en el ámbito nuevo con el planificador de siempre: queda
   como si se hubiera ingerido allí. Una entidad que el ámbito nuevo no puede ver se desdobla
   (`resolucion.id_reclasificado`); la reingesta encuentra después ese id.

Las concesiones NO se trasladan: se revocan. De lo que decidió una persona se trasladan las retiradas, las ediciones
de afirmaciones y los niveles más restrictivos; lo demás (fusiones, separaciones, nombres) se enumera en el informe
para que alguien lo decida de nuevo ante el público nuevo. Lo que no se puede separar sin ambigüedad se rechaza.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from s9k_contrato.comun import AmbitoRef, NivelVisibilidad as N, combinar_restrictivo
from s9k_contrato.conocimiento import Claim, KnowledgeBatch
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.publicacion import PublicationState

from . import modelo as M, resolucion
from .contexto import Contexto, NoAplicable, ambito_ref, canonica, clave_elemento, mas_permisivo, ref_de, sustituir_ids, volcar
from .estado import Registro
from .identidad import orden_apoyo, props_afirmacion
from .lectura import sostenida
from .lote import PlanificadorLote
from .resolucion import ANULADA, RECLASIFICADO
from .revelaciones import revocar_concesion

NO_RECLASIFICABLE = "RECLASIFICACION_NO_APLICABLE"
#: Elementos que llevan la lista de citas que los respaldan.
_CON_CITAS = (M.ENTIDAD, M.NOMBRE, M.DESCRIPCION, M.EVENTO, M.EQUIVALENCIA, M.PARTICIPACION, M.CONTRADICCION)
_NO_SE_TRASLADAN = ("fusionar", "separar", "editar")


@dataclass
class InformeReclasificacion:
    simulada: bool
    documento_id: str
    origen: str
    destino: str
    nivel: str = ""
    revision: int = 0
    lotes: int = 0
    retiradas: int = 0                                       # elementos que dejan de estar en el ámbito antiguo
    compartidas: int = 0                                     # elementos que se quedan porque los dicen otras fuentes
    concesiones_revocadas: int = 0
    propuestas_descartadas: int = 0
    eventos_sin_lugar_ni_fecha: int = 0
    entidades_desdobladas: int = 0
    decisiones_trasladadas: int = 0
    correcciones_sin_trasladar: list[str] = field(default_factory=list)
    #: Lo que el lote no pudo publicar en el ámbito nuevo: [objeto, código].
    retenidos: list[list[str]] = field(default_factory=list)
    #: Resumen de todo lo que se escribe. Es lo que se compara entre la simulación y la ejecución.
    manifiesto: str = ""

    @property
    def vacia(self) -> bool:
        return not self.lotes

    @property
    def huella(self) -> str:
        datos = {k: v for k, v in self.__dict__.items() if k != "simulada"}
        return hashlib.sha256(json.dumps(datos, sort_keys=True).encode("utf-8")).hexdigest()


def _no(mensaje: str, objeto: str | None = None) -> NoAplicable:
    return NoAplicable(NO_RECLASIFICABLE, mensaje, objeto)


# ----------------------------------------------------------------- lotes guardados
def guardar_lote(cx: Contexto, lote: KnowledgeBatch, chunks: dict[str, SourceChunk]) -> None:
    """El lote tal como llegó, sin el texto de los fragmentos (las citas ya van en sus evidencias)."""
    sin_texto = [c.model_copy(update={
        "text": "·" * len(c.text), "visual_regions": [r.model_copy(update={"extracted_text": None, "description": None}) for r in c.visual_regions],
        "prior_context": c.prior_context.model_copy(update={"text": None}) if c.prior_context else None})
        for _, c in sorted(chunks.items())]
    contenido, fragmentos = volcar(lote), json.dumps([c.model_dump(mode="json") for c in sin_texto], sort_keys=True, ensure_ascii=False)
    ident = M.huella("lote", contenido, fragmentos)
    if cx.b.nodo(M.LOTE, ident) is None:
        cx.b.crear(M.LOTE, ident, lote_id=lote.batch_id, contenido=contenido, fragmentos=fragmentos, revision=cx.revision + 1,
                   documentos=sorted({c.document_id for c in chunks.values() if c.chunk_id in lote.chunk_ids_processed}
                                     | {e.document_id for e in lote.evidences}))


def _lotes(cx: Contexto, documento_id: str) -> list[tuple[KnowledgeBatch, list[SourceChunk]]]:
    res = []
    for r in sorted(cx.b.buscar(M.LOTE, "documentos", [documento_id]), key=lambda r: (r["revision"], r["id"])):
        lote = KnowledgeBatch.model_validate_json(r["contenido"])
        chunks = [SourceChunk.model_validate(c) for c in json.loads(r["fragmentos"])]
        if r["documentos"] != [documento_id]:
            raise _no("un lote de este documento cita también otros: no se puede separar lo que aportó cada uno", lote.batch_id)
        res.append((lote, chunks))
    return res


# ----------------------------------------------------------------- orden
def planificar(cx: Contexto, documento_id: str, destino_id: str, nivel: N | None, por: str, motivo: str, *,
               simulada: bool) -> InformeReclasificacion:
    b = cx.b
    d, destino = b.nodo(M.DOCUMENTO, documento_id), ambito_ref(b, destino_id)
    if d is None or destino is None:
        raise _no("el documento o el ámbito de destino no están registrados", documento_id if d is None else destino_id)
    inf = InformeReclasificacion(simulada, documento_id, d["ambito_id"], destino_id, revision=cx.revision)
    if d["ambito_id"] == destino_id and d["nivel"] != N.pendiente_clasificacion.value:
        return inf                                           # ya está: repetir la orden no hace nada
    lotes = _lotes(cx, documento_id)
    citas = {e["id"] for e in b.buscar(M.EVIDENCIA, "document_id", [documento_id])}
    apoyos = b.buscar(M.APOYO, "document_id", [documento_id])
    suyos = {lote.batch_id for lote, _ in lotes}
    ajeno = next((a for a in apoyos if a["lote_id"] not in suyos), None)
    if not lotes or ajeno:
        raise _no("no consta todo lo que se publicó con este documento, o lo cita el lote de otro: reingiérelo", documento_id)
    niveles = _niveles(d, lotes, nivel)
    inf.lotes, inf.nivel = len(lotes), combinar_restrictivo(*niveles.values()).value

    decisiones = _Decisiones(cx, d["ambito_id"], citas, apoyos, [lote for lote, _ in lotes])
    _retirar(cx, d, citas, apoyos, suyos, por, motivo, inf)
    _trasladar_fuente(cx, d, destino, niveles, lotes)
    mapa: dict[str, str] = {}
    for lote, chunks in lotes:
        _reproducir(cx, lote, chunks, destino, niveles, mapa, inf)
    inf.entidades_desdobladas = sum(1 for k in mapa if k.startswith("ent:"))
    decisiones.aplicar(destino, documento_id, mapa, inf)
    plan = b.plan()
    # Sin instantes: la simulación y la ejecución tienen que dar lo mismo.
    resumen = {"crear": {e: sorted(r["id"] for r in rs) for e, rs in plan.crear.items() if e not in M.SOLO_SE_ANADEN},
               "cambiar": {e: sorted([i, r.get("estado"), r.get("nivel"), r.get("ambito_id")] for i, r in rs)
                           for e, rs in plan.cambiar.items()}}
    inf.manifiesto = hashlib.sha256(json.dumps(resumen, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return inf


def _niveles(d: Registro, lotes: list[tuple[KnowledgeBatch, list[SourceChunk]]], pedido: N | None) -> dict[str, N]:
    """Nivel de cada fragmento en el destino: lo más restrictivo de lo que declaró su fuente, lo que tiene hoy el
    documento y lo que pide la orden. Un nivel que solo se decidió para el público antiguo no basta."""
    actual = N(d["nivel"])
    res = {}
    for _, chunks in lotes:
        for c in chunks:
            propios = [n for n in (c.visibilidad_documental, pedido) if n not in (None, N.pendiente_clasificacion)]
            if not propios:
                raise _no("la fuente no declara nivel: indica con cuál se publica en el ámbito nuevo", c.chunk_id)
            n = combinar_restrictivo(*propios, *([actual] if actual != N.pendiente_clasificacion else []))
            if n == N.pendiente_clasificacion:
                raise _no("los niveles del documento no son comparables: indica uno más restrictivo que ambos", c.chunk_id)
            res[c.chunk_id] = n
    return res


# ----------------------------------------------------------------- 1. retirar del ámbito antiguo
def _retirar(cx: Contexto, d: Registro, citas: set[str], apoyos: list[Registro], lotes: set[str], por: str, motivo: str,
             inf: InformeReclasificacion) -> None:
    b = cx.b
    quitados: list[tuple[str, Registro]] = []                # (etiqueta, registro antes de anularlo)

    def anular(etiqueta: str, r: Registro, **props: Any) -> None:
        quitados.append((etiqueta, r))
        b.cambiar(etiqueta, r["id"], estado=ANULADA, motivo_estado=RECLASIFICADO, **props)

    tocadas = {a["afirmacion_id"] for a in apoyos} | {a["afirmacion_origen_id"] for a in apoyos}
    entidades: set[str] = set()
    for i in sorted(tocadas):
        r = b.nodo(M.AFIRMACION, i)
        entidades |= {x for x in r["referidos"] if b.nodo(M.ENTIDAD, x) is not None}
        _retirar_afirmacion(cx, r, d["id"], anular, inf)

    for etiqueta in _CON_CITAS:
        for r in b.listar(etiqueta):
            if not set(r.get("evidencias") or []) & citas or r.get("estado") == ANULADA:
                continue
            quedan = sorted(set(r["evidencias"]) - citas)
            b.cambiar(etiqueta, r["id"], evidencias=quedan)
            if etiqueta == M.ENTIDAD:
                entidades.add(r["id"])                       # se decide al final, con todo lo que cuelga de ella
            elif etiqueta not in (M.PARTICIPACION, M.CONTRADICCION):
                entidades |= {x for x in (r.get("titular_id"), r.get("entidad_id"), r.get("lugar_id"), *(r.get("entidades") or [])) if x}
                de_este = r.get("lote_id") in lotes
                if not quedan or (etiqueta == M.DESCRIPCION and de_este):    # el texto es suyo aunque otros lo respalden
                    anular(etiqueta, r)
                    continue
                if etiqueta == M.EVENTO and de_este and not r.get("detalle_de") and (r.get("tiempo") or r.get("lugar_id")):
                    ingesta = {**json.loads(r["ingesta"]), "lugar": None, "tiempo": None}
                    b.cambiar(etiqueta, r["id"], ingesta=volcar(ingesta), lugar_id=None, tiempo=None, referidos=[r["entidad_id"]])
                    inf.eventos_sin_lugar_ni_fecha += 1
                _solo_las_que_quedan(cx, etiqueta, r["id"], [b.nodo(M.EVIDENCIA, i) for i in quedan], inf)

    for i in sorted(entidades):
        _retirar_entidad(cx, i, anular, inf)
    for r in b.listar(M.AVISO):
        if set(r["evidencias"]) & citas:
            quedan = sorted(set(r["evidencias"]) - citas)
            b.cambiar(M.AVISO, r["id"], evidencias=quedan, **({} if quedan or r["estado"] != "pendiente" else {"estado": "resuelto"}))
    for r in b.buscar(M.AVISO, "elemento_clave", [d["elemento_clave"]]):
        if r["estado"] == "pendiente":
            b.cambiar(M.AVISO, r["id"], estado="resuelto")
    for r in b.listar(M.PROPUESTA):
        if set(r["evidencias"]) & citas and r["estado"] == "pendiente":
            b.cambiar(M.PROPUESTA, r["id"], estado="descartada")
            inf.propuestas_descartadas += 1

    for r in b.buscar(M.CLAVE_HISTORICA, "registro_id", [r["id"] for e, r in quitados if e == M.AFIRMACION]):
        b.cambiar(M.CLAVE_HISTORICA, r["id"], estado=ANULADA)
    fuente = [d, *b.buscar(M.FRAGMENTO, "document_id", [d["id"]]), *(b.nodo(M.EVIDENCIA, i) for i in sorted(citas))]
    claves = [r["elemento_clave"] for r in [*(r for _, r in quitados), *fuente] if r.get("elemento_clave")]
    for c in b.buscar(M.CONCESION, "elemento_clave", claves):
        inf.concesiones_revocadas += revocar_concesion(cx, c["id"], por, motivo)
    inf.retiradas = len(quitados)
    sin_trasladar = {r["id"] for _, r in quitados}
    inf.correcciones_sin_trasladar = sorted(c["id"] for c in b.listar(M.CORRECCION) if c["estado"] == "vigente" and
                                            c["op"] in _NO_SE_TRASLADAN and sin_trasladar & {*c["objetivos"]})


def _retirar_afirmacion(cx: Contexto, r: Registro, documento_id: str, anular: Any, inf: InformeReclasificacion) -> None:
    b, i = cx.b, r["id"]
    if r["estado"] == "unida":                               # sus citas cuelgan de la que la absorbió
        if all(a["document_id"] == documento_id for a in b.buscar(M.APOYO, "afirmacion_origen_id", [i])):
            anular(M.AFIRMACION, r)
        return
    todos = sorted(b.buscar(M.APOYO, "afirmacion_id", [i]), key=orden_apoyo)
    quedan = [a for a in todos if a["document_id"] != documento_id]
    if not quedan:
        anular(M.AFIRMACION, r, clave_logica=None, clave_sin_tiempo=None, precisa_a=None)
        return
    # La afirmación sigue con lo que dicen las demás; lo de este documento queda en un registro anulado.
    resto = M.AFIRMACION, resolucion.id_reclasificado(cx.vault, i, f"{documento_id}|{cx.revision + 1}")
    b.crear(*resto, **{k: v for k, v in r.items() if k not in ("id", "vault_id", "clave_logica", "clave_sin_tiempo", "precisa_a", "elemento_clave")},
            elemento_clave=clave_elemento(ref_de(r).model_copy(update={"id": resto[1]})))
    b.cambiar(*resto, estado=ANULADA, motivo_estado=RECLASIFICADO)
    for a in todos:
        if a["document_id"] == documento_id:
            b.cambiar(M.APOYO, a["id"], afirmacion_id=resto[1], afirmacion_origen_id=resto[1])
    if not r.get("corregida"):
        _dicha_por(cx, r, quedan)
    if r["estado"] == "vigente" and not sostenida(b, quedan):
        b.cambiar(M.AFIRMACION, i, estado="reemplazada")
    _solo_las_que_quedan(cx, M.AFIRMACION, i, [b.nodo(M.EVIDENCIA, a["evidencia_id"]) for a in quedan], inf)


def _dicha_por(cx: Contexto, r: Registro, apoyos: list[Registro]) -> None:
    """El texto de la afirmación (no su identidad) era el de la primera fuente: pasa a ser el de la primera que queda."""
    ingesta = Claim.model_validate_json(apoyos[0]["contenido_ingesta"])
    hoy = {i: cx.resolver(i) if cx.b.nodo(M.ENTIDAD, i) is not None else resolucion.seguir(cx.b, cx.b.nodo(M.AFIRMACION, i))["id"]
           for i in resolucion.referidos_de(ingesta)}
    hoy |= {ingesta.subject_id: r["sujeto_id"], **({ingesta.object_entity_id: r["objeto_id"]} if ingesta.object_entity_id else {})}
    props = props_afirmacion(canonica(ingesta, hoy, r["id"]), r["ambito_id"])
    if props["clave_logica"] != r["clave_logica"]:           # no debería: antes que cambiar de hecho, no se toca nada
        raise _no("no se puede reconstruir una afirmación compartida sin el texto de este documento", r["id"])
    cx.b.cambiar(M.AFIRMACION, r["id"], contenido=props["contenido"], predicado_es=props["predicado_es"], lote_id=apoyos[0]["lote_id"])
    for a in apoyos:
        cx.b.cambiar(M.APOYO, a["id"], contenido=props["contenido"])


def _solo_las_que_quedan(cx: Contexto, etiqueta: str, ident: str, soportes: list[Registro], inf: InformeReclasificacion) -> None:
    """Como si el documento no hubiera existido: el elemento no es más visible que la más abierta de sus otras fuentes."""
    cx.restringir(etiqueta, ident, [mas_permisivo(N(r["nivel"]) for r in soportes)], aunque_humano=True)
    inf.compartidas += 1


def _retirar_entidad(cx: Contexto, ident: str, anular: Any, inf: InformeReclasificacion) -> None:
    b, r = cx.b, cx.b.nodo(M.ENTIDAD, ident)
    if r["estado"] == ANULADA:
        return
    nombres = [n for n in b.buscar(M.NOMBRE, "titular_id", [ident]) if n["estado"] != ANULADA]
    soportes = [*(b.nodo(M.EVIDENCIA, i) for i in r.get("evidencias") or []), *(n for n in nombres if n.get("evidencias")),
                *(a for a in b.buscar(M.AFIRMACION, "referidos", [ident]) if a["estado"] not in (ANULADA, "unida")),
                *(e for e in b.buscar(M.EVENTO, "referidos", [ident]) if e["estado"] != ANULADA)]
    if r["estado"] == "fusionada":
        ligada = [n for n in b.buscar(M.NOMBRE, "titular_id", [cx.resolver(ident)]) if ref_de(n).id == ident and n["estado"] != ANULADA]
        if r.get("fusion_documentos") == [inf.documento_id] and ligada:
            raise _no("este documento fusionó entidades que otros también nombran: sepáralas antes", ident)
        return
    if soportes:
        _solo_las_que_quedan(cx, M.ENTIDAD, ident, soportes, inf)
        return
    personaje = any(x["personaje_id"] == ident for x in b.listar(M.MEMBRESIA)) or \
        any(ident in json.loads(x["contenido"])["participantes_autorizados"] for x in b.listar(M.SESION)) or \
        any(x["beneficiario_id"] == ident for x in b.listar(M.CONCESION))
    if personaje:
        raise _no("es un personaje registrado en el ámbito antiguo y solo consta en este documento", ident)
    anular(M.ENTIDAD, r)
    for etiqueta in (M.NOMBRE, M.DESCRIPCION):               # también los que puso una persona: son de esta entidad
        for n in b.buscar(etiqueta, "titular_id", [ident]):
            if n["estado"] != ANULADA:
                anular(etiqueta, n)


# ----------------------------------------------------------------- 2. publicar en el ámbito nuevo
def _trasladar_fuente(cx: Contexto, d: Registro, destino: AmbitoRef, niveles: dict[str, N],
                      lotes: list[tuple[KnowledgeBatch, list[SourceChunk]]]) -> None:
    """Documento, fragmentos y citas conservan su id (el del inventario) y empiezan de nuevo en el destino. La
    sesión era de la partida antigua: no se traslada."""
    primero = next(c for lote, cs in lotes for c in cs if c.chunk_id in lote.chunk_ids_processed)
    comun = {"ambito_id": destino.ambito_id, "nivel_humano": False, "session_id": None, "session_order": None}

    def nuevo(n: N) -> dict[str, Any]:
        return {**comun, "nivel": n.value, "niveles_origen": [n.value]}
    # Revisión 0: sus lotes vuelven a traer todas las versiones, en su orden.
    cx.b.cambiar(M.DOCUMENTO, d["id"], **nuevo(niveles[primero.chunk_id]), revision=0, source_hash=primero.source_hash,
                 ultima_revision=None, ultimo_hash=None, ultimo_nivel=None, ultima_version=None, en_revision=None)
    for f in cx.b.buscar(M.FRAGMENTO, "document_id", [d["id"]]):
        n = niveles.get(f["id"], combinar_restrictivo(*niveles.values()))
        cx.b.cambiar(M.FRAGMENTO, f["id"], **nuevo(n), nivel_contexto=n.value, confirmado=False)
    for e in cx.b.buscar(M.EVIDENCIA, "document_id", [d["id"]]):
        cx.b.cambiar(M.EVIDENCIA, e["id"], **nuevo(niveles.get(e["chunk_id"], combinar_restrictivo(*niveles.values()))))


def _reproducir(cx: Contexto, lote: KnowledgeBatch, chunks: list[SourceChunk], destino: AmbitoRef, niveles: dict[str, N],
                mapa: dict[str, str], inf: InformeReclasificacion) -> None:
    nuevo = lote.model_copy(update={"ambito": destino, "revelaciones_propuestas": []})   # proponen a los de antes
    trasladados = {c.chunk_id: c.model_copy(update={"ambito": destino, "visibilidad_documental": niveles[c.chunk_id],
                                                    "session_id": None, "session_order": None}) for c in chunks}
    traducido, suyo = resolucion.traducir(cx.b, nuevo, [*destino.cadena, destino.ambito_id], creando=True)
    mapa.update(suyo)
    r = PlanificadorLote(cx, traducido, trasladados).ejecutar()
    if r.state == PublicationState.rechazado:
        raise _no(f"no se puede publicar en el ámbito nuevo: {r.rejected[0].message_es}", r.rejected[0].object_id)
    inf.retenidos += sorted([x.object_id, x.code] for x in r.rejected)


# ----------------------------------------------------------------- lo que decidió una persona
class _Decisiones:
    """Lo humano que RESTRINGE se aplica también en el destino: lo retirado o corregido no resucita y lo que
    alguien ocultó no se abre."""

    def __init__(self, cx: Contexto, origen: str, citas: set[str], apoyos: list[Registro], lotes: list[KnowledgeBatch]) -> None:
        self.cx, b = cx, cx.b
        #: (lote, afirmación del lote) -> cómo está hoy en el ámbito antiguo y si una persona la editó.
        self.afirmaciones: dict[tuple[str, str], tuple[Registro, bool]] = {}
        for a in apoyos:
            r = b.nodo(M.AFIRMACION, a["afirmacion_id"])
            self.afirmaciones[a["lote_id"], a["afirmacion_lote_id"]] = r, bool(r.get("corregida"))
        for lote in lotes:                                   # y lo que ya estaba retirado o corregido cuando llegó
            for c in lote.claims:
                clave = lote.batch_id, c.claim_id
                hoy = {i: s for i in resolucion.referidos_de(c) if (s := cx.resolver(i)) != i}
                try:
                    claves = [props_afirmacion(canonica(c, m), origen)["clave_logica"] for m in ({}, hoy)]
                except ValidationError:                      # sus extremos son hoy la misma entidad
                    continue
                h = resolucion.afirmacion(b, *claves)
                if h is not None and (clave not in self.afirmaciones or h.sustituida):
                    self.afirmaciones[clave] = h.vigente, h.sustituida
        self.elementos = [(e, dict(r)) for e in (M.ENTIDAD, M.NOMBRE, M.DESCRIPCION, M.EVENTO, M.EQUIVALENCIA) for r in b.listar(e)
                          if r["ambito_id"] == origen and set(r.get("evidencias") or []) & citas and
                          (r["nivel_humano"] or r["estado"] == "retractada")]

    def aplicar(self, destino: AmbitoRef, documento_id: str, mapa: dict[str, str], inf: InformeReclasificacion) -> None:
        b, ambito = self.cx.b, destino.ambito_id
        hoy = {(a["lote_id"], a["afirmacion_lote_id"]): b.nodo(M.AFIRMACION, a["afirmacion_id"])
               for a in b.buscar(M.APOYO, "document_id", [documento_id]) if a["revision"] == self.cx.revision + 1}
        hechas: set[str] = set()
        for (lote, afirmacion), (antes, corregida) in sorted(self.afirmaciones.items(), key=lambda x: x[0]):
            r = hoy.get((lote, mapa.get(afirmacion, afirmacion)))
            if r is None or r["id"] in hechas or r["ambito_id"] != ambito or \
                    not (corregida or antes["estado"] == "retractada" or antes["nivel_humano"]):
                continue
            hechas.add(r["id"])
            if any(a["document_id"] != documento_id for a in b.buscar(M.APOYO, "afirmacion_id", [r["id"]])):
                continue                                     # en el destino ya lo decía otra fuente: es otra decisión
            inf.decisiones_trasladadas += 1
            if antes["nivel_humano"]:
                self.cx.restringir(M.AFIRMACION, r["id"], [N(antes["nivel"])])
            if antes["estado"] == "retractada" or (corregida and not self._editar(r, antes, mapa, [*destino.cadena, ambito])):
                b.cambiar(M.AFIRMACION, r["id"], estado="retractada", motivo_estado="correccion_humana")
        for etiqueta, antes in self.elementos:
            r = self._en_destino(etiqueta, antes, mapa, ambito)
            if r is None:
                continue
            inf.decisiones_trasladadas += 1
            if antes["nivel_humano"]:
                self.cx.restringir(etiqueta, r["id"], [N(antes["nivel"])])
            if antes["estado"] == "retractada":
                b.cambiar(etiqueta, r["id"], estado="retractada", motivo_estado="correccion_humana")

    def _editar(self, r: Registro, antes: Registro, mapa: dict[str, str], cadena: list[str]) -> bool:
        """La versión humana, si todo lo que cita está en el destino y nadie la publicó ya."""
        b = self.cx.b
        contenido = sustituir_ids(json.loads(antes["contenido"]), mapa)
        try:
            props = props_afirmacion(Claim.model_validate({**contenido, "claim_id": r["id"]}), r["ambito_id"])
        except ValidationError:
            return False
        if any(b.nodo(M.AFIRMACION, i) is None and self.cx.disponible(i, cadena) for i in props["referidos"]) or \
                b.buscar(M.AFIRMACION, "clave_logica", [props["clave_logica"]]):
            return False
        for h in b.buscar(M.CLAVE_HISTORICA, "registro_id", [r["id"]]):
            b.cambiar(M.CLAVE_HISTORICA, h["id"], sustituida=True)
        resolucion.recordar(b, r["clave_logica"], r["id"], r["contenido"], r["ambito_id"], self.cx.revision + 1, sustituida=True)
        for a in b.buscar(M.APOYO, "afirmacion_id", [r["id"]]):
            b.cambiar(M.APOYO, a["id"], contenido=props["contenido"])
        b.cambiar(M.AFIRMACION, r["id"], **props, corregida=True, precisa_a=None, claves_anteriores=[r["clave_logica"]])
        return True

    def _en_destino(self, etiqueta: str, antes: Registro, mapa: dict[str, str], ambito: str) -> Registro | None:
        b = self.cx.b
        if etiqueta == M.EQUIVALENCIA:
            suyas = sorted(self.cx.resolver(mapa.get(i, i)) for i in antes["entidades"])
            return next((r for r in b.buscar(M.EQUIVALENCIA, "entidades", suyas)
                         if r["entidades"] == suyas and r["ambito_id"] == ambito and r["estado"] != ANULADA), None)
        ref = ref_de(antes)
        ident = mapa.get(ref.id, ref.id)
        if etiqueta in (M.NOMBRE, M.DESCRIPCION):
            clase = "nombre" if etiqueta == M.NOMBRE else "descripcion"
            ident = resolucion.id_elemento(clase, ref.model_copy(update={"id": ident}), ambito)
        r = resolucion.publicado(b, etiqueta, ident)
        return r if r is not None and r["ambito_id"] == ambito else None


__all__ = ["InformeReclasificacion", "NO_RECLASIFICABLE", "guardar_lote", "planificar"]
