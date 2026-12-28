"""Reclasificar el ámbito de un documento (PROPUESTA §4.3.4): es lo que saca de cuarentena lo que nació sin él.

Dos pasos en una sola transacción:

1. RETIRAR del ámbito antiguo todo lo que aportó el documento: queda como si no se hubiera ingerido. Lo que
   también dicen otras fuentes se queda, con el nivel de esas fuentes si es más restrictivo (nunca se abre). Una fuente
   de otro ámbito no pierde lo suyo por apoyarse en una entidad que nombraba este documento (`_conservar`).
2. REPRODUCIR sus lotes (`S9KLote`, guardados al publicar) en el ámbito nuevo con el planificador de siempre: queda
   como si se hubiera ingerido allí. Una entidad que el ámbito nuevo no puede ver se desdobla
   (`resolucion.id_reclasificado`); la reingesta encuentra después ese id.

Las concesiones NO se trasladan: se revocan. De lo que decidió una persona se trasladan las retiradas, las ediciones
de afirmaciones y todo nivel puesto a mano (también en citas y fragmentos); lo demás (fusiones, separaciones, nombres) se enumera en el informe
para que alguien lo decida de nuevo ante el público nuevo. Lo que no se puede separar sin ambigüedad se rechaza.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from pydantic import ValidationError

from s9k_contrato.comun import (
    AmbitoRef,
    NivelVisibilidad as N,
    TipoElemento,
    combinar_restrictivo,
    comparar_restriccion,
    normalizar_texto,
)
from s9k_contrato.conocimiento import Claim, KnowledgeBatch
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz
from s9k_contrato.publicacion import PublicationState

from . import modelo as M, resolucion
from .apoyos import sin_notas
from .citas import cerrado_por_alguien
from .contexto import SIN_VERLO, Contexto, NoAplicable, ambito_ref, canonica, clave_elemento, mas_permisivo, ref_de, sustituir_ids, volcar
from .estado import Registro
from .fuentes import descartada
from .identidad import orden_apoyo, props_afirmacion
from .lectura import sostenida
from .lote import VERSION_ANTERIOR, PlanificadorLote
from .niveles import (
    a_su_manera,
    aporte,
    asentar,
    cerrado_siendo_una,
    citas_de_lo_dicho,
    la_abrieron,
    nivel_por,
    partes,
    poner_palabras,
    como_lo_dijeron,
    nivel_de_origen,
    sin_lo_que_cerraron,
    se_dice_con,
    sumar,
)
from .ocultacion import SIN_TEXTO, expreso, libre
from .resolucion import ANULADA, RECLASIFICADO
from .revelaciones import revocar_concesion

log = logging.getLogger(__name__)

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
    #: Las citan otras fuentes, pero en ninguna cita suya consta cómo se llaman.
    entidades_sin_nombre: list[str] = field(default_factory=list)
    #: Lo que dicen de ellas, también en otra partida: [ámbito, elemento]. Se conserva, pero allí sin ese nombre.
    afectadas: list[list[str]] = field(default_factory=list)
    decisiones_trasladadas: int = 0
    #: Lo que ya decía allí otra fuente y aquí restringió una persona: no se cierra, hay que mirarlo.
    decisiones_en_aviso: list[str] = field(default_factory=list)
    #: Fusiones, separaciones, nombres, tipos y ediciones que en el destino hay que decidir de nuevo.
    correcciones_sin_trasladar: list[str] = field(default_factory=list)
    #: Lo que una persona había abierto por encima de sus fuentes: en el destino llega con el nivel que le dan ellas (ids de allí).
    aperturas_sin_trasladar: list[str] = field(default_factory=list)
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
        "text": SIN_TEXTO * len(c.text),
        "visual_regions": [r.model_copy(update={"extracted_text": None, "description": None}) for r in c.visual_regions],
        "prior_context": c.prior_context.model_copy(update={"text": None}) if c.prior_context else None})
        for _, c in sorted(chunks.items())]
    contenido, fragmentos = volcar(lote), json.dumps([c.model_dump(mode="json") for c in sin_texto], sort_keys=True, ensure_ascii=False)
    ident = M.huella("lote", contenido, fragmentos)
    if cx.b.nodo(M.LOTE, ident) is None:
        cx.b.crear(M.LOTE, ident, lote_id=lote.batch_id, contenido=contenido, fragmentos=fragmentos, revision=cx.revision + 1,
                   documentos=sorted({c.document_id for c in chunks.values() if c.chunk_id in lote.chunk_ids_processed}
                                     | {e.document_id for e in lote.evidences}))


def reproyectar(cx: Contexto, correccion_id: str, recuperadas: Iterable[str] = ()) -> None:
    """Tras deshacer una corrección, vuelve a leer las fuentes que llegaron mientras valía y no pudieron decir lo suyo. También de las
    equivalencias que se recuperan con ella."""
    b = cx.b
    documentos: set[str] = set()
    previa = b.nodo(M.CORRECCION, correccion_id)
    tocadas = [(etiqueta, i) for etiqueta, i, _ in json.loads(previa["cambios"])["cambios"]]             # type: ignore[index]
    tocadas += [(e, i) for i in previa.get("vale_para") or [] for e in (M.ENTIDAD, M.AFIRMACION)             # type: ignore[union-attr]
                if (e, i) not in tocadas and b.nodo(e, i) is not None]
    for etiqueta, i in [*tocadas, *((M.EQUIVALENCIA, i) for i in recuperadas)]:
        espera = (b.nodo(etiqueta, i) or {}).get("en_espera")
        if espera:
            listas = [d for d in espera if b.nodo(M.DOCUMENTO, d)["estado"] == "vigente"]
            b.cambiar(etiqueta, i, en_espera=sorted(set(espera) - set(listas)) or None)
            documentos |= set(listas)
    _releer(cx, documentos)


def _releer(cx: Contexto, documentos: set[str]) -> None:
    """Lo mismo que volver a ingerir esos documentos, donde estén hoy: publica lo que falte y no cambia lo demás."""
    b = cx.b
    for r in sorted(b.buscar(M.LOTE, "documentos", documentos), key=lambda r: (r["revision"], r["id"])):
        lote, chunks = _guardado(r)
        d = b.nodo(M.DOCUMENTO, r["documentos"][0])
        if any(descartada(b.nodo(M.DOCUMENTO, c.document_id) or {}, c.document_revision) for c in chunks):
            continue
        declarado = lote.ambito.ambito_id if lote.ambito else ambito_raiz(cx.vault)
        if len(r["documentos"]) == 1 and d is not None and (
                declarado != d["ambito_id"] or (lote.ambito is None and d["nivel"] != N.pendiente_clasificacion.value)):
            hoy = ambito_ref(b, d["ambito_id"])              # se reclasificó después de guardarlo
            lote = lote.model_copy(update={"ambito": hoy, "revelaciones_propuestas": []})
            chunks = [c.model_copy(update={"ambito": hoy, "session_id": None, "session_order": None, "visibilidad_documental":
                                           N((b.nodo(M.FRAGMENTO, c.chunk_id) or d)["nivel"])}) for c in chunks]
        if lote.ambito:
            lote, _ = resolucion.traducir(b, lote, [*lote.ambito.cadena, lote.ambito.ambito_id])
        recibo = PlanificadorLote(cx, lote, {c.chunk_id: c for c in chunks}, sin_texto=True).ejecutar()
        # Lo de una versión que ya no vale se rechaza solo. Cualquier otro rechazo dejaría sin decir lo que esa fuente decía.
        if recibo.state == PublicationState.rechazado and (malos := [x for x in recibo.rejected if x.code != VERSION_ANTERIOR]):
            log.error("no se puede volver a leer el lote guardado %s: %s en %s", lote.batch_id, malos[0].code, malos[0].object_id)
            raise NoAplicable("CORRECCION_NO_APLICABLE", "no se puede recomponer cómo habría quedado todo sin esa orden: no se ha deshecho nada. "
                                                         "El motivo está en el registro del servidor")


def _guardado(r: Registro) -> tuple[KnowledgeBatch, list[SourceChunk]]:
    """Se guardó sin textos y el contrato exige que toda región visual tenga uno: se le pone el que dice que no está."""
    fragmentos = json.loads(r["fragmentos"])
    for region in (x for c in fragmentos for x in c["visual_regions"]):
        region["extracted_text"] = region["extracted_text"] or SIN_TEXTO
    return KnowledgeBatch.model_validate_json(r["contenido"]), [SourceChunk.model_validate(c) for c in fragmentos]


def _lotes(cx: Contexto, documento_id: str) -> list[tuple[KnowledgeBatch, list[SourceChunk]]]:
    res = []
    for r in sorted(cx.b.buscar(M.LOTE, "documentos", [documento_id]), key=lambda r: (r["revision"], r["id"])):
        lote, chunks = _guardado(r)
        if r["documentos"] != [documento_id]:
            raise _no("un lote de este documento cita también otros: no se puede separar lo que aportó cada uno", lote.batch_id)
        if not any(descartada(cx.b.nodo(M.DOCUMENTO, documento_id), c.document_revision) for c in chunks):
            res.append((lote, chunks))
    return res


# ----------------------------------------------------------------- orden
def planificar(cx: Contexto, documento_id: str, destino_id: str, nivel: N | None, por: str, motivo: str, *,
               simulada: bool) -> InformeReclasificacion:
    b = cx.b
    d, destino = b.nodo(M.DOCUMENTO, documento_id), ambito_ref(b, destino_id)
    if d is None:
        raise _no("el documento no está publicado", documento_id)
    if destino is None:
        raise _no("el ámbito de destino no está registrado en el catálogo: regístralo antes (`registrar_ambito`)", destino_id)
    inf = InformeReclasificacion(simulada, documento_id, d["ambito_id"], destino_id, revision=cx.revision)
    if d["ambito_id"] == destino_id and d["nivel"] != N.pendiente_clasificacion.value:
        return inf                                           # ya está: repetir la orden no hace nada
    lotes = _lotes(cx, documento_id)
    if d["estado"] != "vigente":
        raise _no("la fuente está retirada: reponla antes", documento_id)
    citas = {e["id"] for e in b.buscar(M.EVIDENCIA, "document_id", [documento_id])}
    apoyos = b.buscar(M.APOYO, "document_id", [documento_id])
    suyos = {r["lote_id"] for r in b.buscar(M.LOTE, "documentos", [documento_id])}      # también los de antes de una baja
    ajeno = next((a for a in apoyos if a["lote_id"] not in suyos), None)
    if not lotes or ajeno:
        raise _no("no consta todo lo que se publicó con este documento, o lo cita el lote de otro: reingiérelo", documento_id)
    niveles = _niveles(d, lotes, nivel)
    inf.lotes, inf.nivel = len(lotes), combinar_restrictivo(*niveles.values()).value

    decisiones = _Decisiones(cx, d["ambito_id"], documento_id, citas, apoyos, [lote for lote, _ in lotes])
    quitados = _retirar(cx, d, citas, apoyos, por, motivo, inf)
    _conservar(cx, quitados, destino_id, inf)
    _trasladar_fuente(cx, d, destino, niveles, lotes, {i: n for _, i, n in decisiones.fuente})
    mapa: dict[str, str] = {}
    for lote, chunks in lotes:
        _reproducir(cx, lote, chunks, destino, niveles, mapa, inf)
    inf.entidades_desdobladas = sum(1 for k in mapa if k.startswith("ent:"))
    b.cambiar(M.DOCUMENTO, documento_id, ruta=d.get("ruta"))  # la de hoy, no la de cuando se ingirió
    decisiones.aplicar(destino, documento_id, mapa, inf)
    inf.correcciones_sin_trasladar = decisiones.sin_trasladar({r["id"] for _, r in quitados}, mapa, [*destino.cadena, destino_id])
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
def _retirar(cx: Contexto, d: Registro, citas: set[str], apoyos: list[Registro], por: str, motivo: str,
             inf: InformeReclasificacion) -> list[tuple[str, Registro]]:
    """Lo anulado, como estaba."""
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
            if etiqueta in M.CON_APOYOS or r.get("aportes"):    # un apoyo vale con todas sus citas
                apoyos_ = [a for a in r.get("aportes") or [] if not set(partes(a)[0]) & citas]
                quedan = sorted({i for a in apoyos_ for i in partes(a)[0]})
                b.cambiar(etiqueta, r["id"], aportes=apoyos_)
            if r.get("dicho_por"):
                b.cambiar(etiqueta, r["id"], dicho_por=[x for x in r["dicho_por"] if not citas_de_lo_dicho(x) & citas])
            b.cambiar(etiqueta, r["id"], evidencias=quedan)
            if etiqueta == M.ENTIDAD:
                entidades.add(r["id"])                       # se decide al final, con todo lo que cuelga de ella
            elif etiqueta not in (M.PARTICIPACION, M.CONTRADICCION):
                entidades |= {x for x in (r.get("titular_id"), r.get("entidad_id"), r.get("lugar_id"), *(r.get("entidades") or [])) if x}
                if not (apoyos_ if etiqueta in M.CON_APOYOS else quedan):
                    # Deja su sitio: si otra fuente dice después, aquí, que esas dos son la misma, es otra equivalencia.
                    anular(etiqueta, r, **({"clave_par": None} if etiqueta == M.EQUIVALENCIA else {}))
                    continue
                if etiqueta in M.CON_APOYOS and libre(r):
                    asentar(cx, etiqueta, r["id"], tambien_cerrar=True)
                    inf.compartidas += 1
                    continue
                _solo_las_que_quedan(cx, etiqueta, r["id"], [b.nodo(M.EVIDENCIA, i) for i in quedan], inf)

    for i in sorted(entidades):
        _retirar_entidad(cx, i, anular, inf)
    for r in b.listar(M.AVISO):
        if r["clase"] != "contradiccion" and set(r["evidencias"]) & citas:
            quedan = sorted(set(r["evidencias"]) - citas)
            b.cambiar(M.AVISO, r["id"], evidencias=quedan, **({} if quedan or r["estado"] != "pendiente" else {"estado": "resuelto"}))
    for r in b.buscar(M.AVISO, "elemento_clave", [x["elemento_clave"] for x in [d, *b.buscar(M.FRAGMENTO, "document_id", [d["id"]])]]):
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
    ids = {r["id"] for r in [*(r for _, r in quitados), *fuente]}
    for c in b.buscar(M.CONCESION, "elemento_clave", claves):
        if set(c.get("registros") or ()) - ids:              # también abre el mismo nombre dicho en otro registro, que se queda
            continue
        inf.concesiones_revocadas += revocar_concesion(cx, c["id"], por, motivo)
    _avisos_de_lo_que_se_va(cx, ids)
    inf.eventos_sin_lugar_ni_fecha = len(_sin_su_dato(cx, d["ambito_id"], quitados))
    inf.retiradas = len(quitados)
    return quitados


def _avisos_de_lo_que_se_va(cx: Contexto, idos: set[str]) -> None:
    """Los que nombran piezas concretas: sin ninguna que se quede aquí no hay nada que mirar, y no se le enseñarían a nadie."""
    for a in cx.b.listar(M.AVISO):
        if a["estado"] != "pendiente":
            continue
        if a["clase"] == SIN_VERLO and (quedan := [x for x in a["afectados"] if x.split()[1] not in idos]) != a["afectados"]:
            cx.b.cambiar(M.AVISO, a["id"], afectados=quedan, **({} if quedan else {"estado": "resuelto"}))
        elif a["clase"] == "contradiccion" and set(a["registros"]) & idos:
            cx.b.cambiar(M.AVISO, a["id"], estado=ANULADA)   # si vuelve, vuelve a haber dos
        elif a["clase"] == "contradiccion" and set(a["evidencias"]) & idos:      # lo sigue diciendo otra
            cx.b.cambiar(M.AVISO, a["id"], evidencias=cx.b.nodo(M.EVENTO, a["registros"][1])["evidencias"])      # type: ignore[index]


def _sin_su_dato(cx: Contexto, ambito_id: str, quitados: list[tuple[str, Registro]]) -> set[str]:
    """Los acontecimientos que siguen aquí y se quedan sin ningún lugar, o sin ninguna fecha."""
    def dato(r: Registro) -> tuple[str, bool]:
        return r["detalle_de"], bool(r.get("lugar_id"))
    quedan = {dato(r) for r in cx.b.listar(M.EVENTO) if r.get("detalle_de") and r["estado"] != ANULADA and r["ambito_id"] == ambito_id}
    return {i for i, campo in {dato(r) for e, r in quitados if e == M.EVENTO and r.get("detalle_de")} - quedan
            if cx.b.nodo(M.EVENTO, i)["estado"] != ANULADA}


def _conservar(cx: Contexto, quitados: list[tuple[str, Registro]], destino_id: str, inf: InformeReclasificacion) -> None:
    """Lo que otras fuentes también decían, o decían apoyándose en este documento, sigue siendo suyo. Lo que no se puede
    conservar se enumera en `afectadas`, ya en la simulación."""
    b = cx.b

    def vivos(etiqueta: str, campo: str, valor: str) -> list[Registro]:
        return [r for r in b.buscar(etiqueta, campo, [valor]) if r["estado"] not in (ANULADA, "unida")]

    # Una entidad que siguen citando otras conserva el nombre que conste en las citas de ELLAS, en su ámbito.
    perdidos: dict[str, list[Registro]] = {}
    for e, r in quitados:
        if e == M.NOMBRE and r["estado"] == "vigente":
            perdidos.setdefault(cx.resolver(r["titular_id"]), []).append(r)
    for i, nombres in sorted(perdidos.items()):
        if b.nodo(M.ENTIDAD, i)["estado"] == ANULADA:
            continue
        usos: dict[str, list[Registro]] = {}
        for r in [*vivos(M.AFIRMACION, "referidos", i), *vivos(M.EVENTO, "referidos", i), *vivos(M.EQUIVALENCIA, "entidades", i)]:
            usos.setdefault(r["ambito_id"], []).append(r)
        for ambito in sorted(usos, key=lambda a: (len(cx.cadena(a)), a)):
            cadena = cx.cadena(ambito)
            if destino_id not in cadena and not _nombrar(cx, i, nombres, cadena, usos[ambito]):
                inf.entidades_sin_nombre += [i] if i not in inf.entidades_sin_nombre else []
                inf.afectadas += [[ambito, r["id"]] for r in usos[ambito]]
    inf.afectadas.sort()


def _nombrar(cx: Contexto, entidad: str, perdidos: list[Registro], cadena: list[str], usos: list[Registro]) -> bool:
    """¿Tiene allí un nombre quien ve esos usos? Si no, el que conste en sus propias citas; nunca uno que solo decía el
    documento que se va, ni el que una persona ocultó."""
    b, ambito = cx.b, cadena[-1]
    nivel = mas_permisivo(N(r["nivel"]) for r in usos)
    if any(n["ambito_id"] in cadena and n["estado"] == "vigente" and comparar_restriccion(N(n["nivel"]), nivel) in ("menor", "igual")
           for n in b.buscar(M.NOMBRE, "titular_id", [entidad])):
        return True
    con: dict[str, list[N]] = {}                             # cita -> con qué nivel se dice cada cosa con ella, que puede ser más cerrado
    dicho: dict[str, list[N]] = {}                           # lo mismo, sin lo que cerró una persona: lo que se guarda como propio de la fuente
    for i, suyo in (x for r in usos for x in como_lo_dijeron(cx, r).items()):
        dicho.setdefault(i, []).append(suyo)
    for ids, suyo in (x for r in usos for x in se_dice_con(cx, r)):
        for e in (b.nodo(M.EVIDENCIA, i) for i in ids):
            if e["estado"] == "vigente":
                con.setdefault(e["id"], []).append(suyo or N(e["nivel"]))
    citas = [b.nodo(M.EVIDENCIA, i) for i in sorted(con)]
    puesto = False
    for n in sorted(perdidos, key=lambda n: (ref_de(n).tipo != TipoElemento.nombre, n["id"])):
        ref, texto = ref_de(n), re.escape(normalizar_texto(n["texto"]))
        suyas = [e for e in citas if texto and re.search(rf"(?<!\w){texto}(?!\w)", normalizar_texto(e["cita"]))]
        if not suyas or n["nivel_humano"] or resolucion.nombre(b, ref, entidad, ambito) is not None:
            continue
        niveles = [mas_permisivo(con[e["id"]]) for e in suyas]
        suyo = sin_lo_que_cerraron(nivel_de_origen(b, n), N(n["nivel"]))
        cx.crear_elemento(M.NOMBRE, resolucion.id_elemento("nombre", ref, ambito), ref, ambito,
                          combinar_restrictivo(mas_permisivo(niveles), N(n["nivel"])), [*niveles, N(n["nivel"])],
                          propio=N(n["nivel_propio"]) if n.get("nivel_propio") else None,
                          por_fusion=cx.absorbidas([ref.id]), titular_id=entidad, texto=n["texto"], clase=n["clase"],
                          preferido=not puesto and ref.tipo == TipoElemento.nombre, evidencias=[e["id"] for e in suyas],
                          aportes=sumar((), (aporte([e["id"]], combinar_restrictivo(mas_permisivo(dicho.get(e["id"]) or [x]), suyo), [ref.id])
                                           for e, x in zip(suyas, niveles))))
        puesto = True
    return puesto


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
        b.cambiar(M.AFIRMACION, i, lote_id=quedan[0]["lote_id"])
    if r["estado"] == "vigente" and not sostenida(b, quedan):
        b.cambiar(M.AFIRMACION, i, estado="reemplazada")
    asentar(cx, M.AFIRMACION, i, tambien_cerrar=True)        # con las palabras, y el nivel, de las que quedan
    if libre(r):
        inf.compartidas += 1
    else:
        _solo_las_que_quedan(cx, M.AFIRMACION, i, [b.nodo(M.EVIDENCIA, a["evidencia_id"]) for a in quedan], inf)


def _solo_las_que_quedan(cx: Contexto, etiqueta: str, ident: str, soportes: list[Registro], inf: InformeReclasificacion) -> None:
    """Como si el documento no hubiera existido: el elemento no es más visible que la más abierta de sus otras fuentes."""
    soportes = sin_notas(cx.b, cx.b.nodo(etiqueta, ident), soportes) or soportes                         # type: ignore[arg-type]
    pieza = cx.b.nodo(etiqueta, ident)                      # con los apoyos que le quedan: lo que dice de ella cada cita, no la cita
    cx.restringir(etiqueta, ident, [mas_permisivo(nivel_por(cx.b, pieza, r) for r in soportes)], aunque_humano=True)      # type: ignore[arg-type]
    inf.compartidas += 1


def _retirar_entidad(cx: Contexto, ident: str, anular: Any, inf: InformeReclasificacion) -> None:
    b, r = cx.b, cx.b.nodo(M.ENTIDAD, ident)
    if r["estado"] == ANULADA:
        return
    nombres = [n for n in b.buscar(M.NOMBRE, "titular_id", [ident]) if n["estado"] != ANULADA]
    soportes = [*(b.nodo(M.EVIDENCIA, i) for i in r.get("evidencias") or []), *(n for n in nombres if n.get("evidencias")),
                *(a for a in b.buscar(M.AFIRMACION, "referidos", [ident]) if a["estado"] not in (ANULADA, "unida")),
                *(e for e in b.buscar(M.EVENTO, "referidos", [ident]) if e["estado"] != ANULADA),
                *(e for e in b.buscar(M.EQUIVALENCIA, "entidades", [ident]) if e["estado"] != ANULADA)]
    if r["estado"] == "fusionada":
        ligada = [n for n in b.buscar(M.NOMBRE, "titular_id", [cx.resolver(ident)]) if ref_de(n).id == ident and n["estado"] != ANULADA]
        if r.get("fusion_documentos") == [inf.documento_id] and ligada:
            raise _no("este documento fusionó entidades que otros también nombran: sepáralas antes", ident)
        return
    if soportes:
        soportes = sin_notas(b, r, soportes) or soportes
        if all(s["ambito_id"] == r["ambito_id"] for s in soportes):
            _solo_las_que_quedan(cx, M.ENTIDAD, ident, soportes, inf)
        else:                                                # la usa otra partida: con el nivel de esta dejaría de alcanzarla
            inf.compartidas += 1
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
                      lotes: list[tuple[KnowledgeBatch, list[SourceChunk]]], decididos: dict[str, N]) -> None:
    """Documento, fragmentos y citas conservan su id (el del inventario) y empiezan de nuevo en el destino, ya con el
    nivel que les puso una persona (`decididos`). La sesión era de la partida antigua: no se traslada."""
    primero = next(c for lote, cs in lotes for c in cs if c.chunk_id in lote.chunk_ids_processed)
    comun = {"ambito_id": destino.ambito_id, "nivel_humano": False, "session_id": None, "session_order": None, "cerrada_en": None, "nivel_al_llegar": None}

    def nuevo(n: N, *piezas: str) -> dict[str, Any]:
        origen, n = n, combinar_restrictivo(n, *(decididos[i] for i in piezas if i in decididos))
        return {**comun, "nivel": n.value, "niveles_origen": [origen.value], "nivel_declarado": None,
                "nivel_humano": bool(piezas) and piezas[0] in decididos,
                "nivel_propio": decididos[piezas[0]].value if piezas and piezas[0] in decididos else None}

    def cuando(r: Registro) -> dict[str, Any]:
        return {"cerrada_en": r.get("cerrada_en")} if r["id"] in decididos else {}
    suyo = nuevo(niveles[primero.chunk_id])
    if cerrado_por_alguien(d):                               # entero: también allí, y no solo para lo que trae
        suyo |= {"nivel": combinar_restrictivo(*niveles.values()).value, "nivel_humano": True, "nivel_propio": d.get("nivel_propio"),
                 "cerrada_en": d.get("cerrada_en")}
    # Revisión 0: sus lotes vuelven a traer todas las versiones, en su orden.
    cx.b.cambiar(M.DOCUMENTO, d["id"], **suyo, revision=0, source_hash=primero.source_hash,
                 ultima_revision=None, ultimo_hash=None, ultimo_nivel=None, ultima_version=None, en_revision=None)
    for f in cx.b.buscar(M.FRAGMENTO, "document_id", [d["id"]]):
        n = niveles.get(f["id"], combinar_restrictivo(*niveles.values()))
        suyo = nuevo(n, f["id"]) | cuando(f)
        cx.b.cambiar(M.FRAGMENTO, f["id"], **suyo, nivel_contexto=suyo["nivel"], confirmado=False)
    for e in cx.b.buscar(M.EVIDENCIA, "document_id", [d["id"]]):
        n = niveles.get(e["chunk_id"], combinar_restrictivo(*niveles.values()))
        cx.b.cambiar(M.EVIDENCIA, e["id"], **(nuevo(n, e["id"], e["chunk_id"]) | cuando(e)))


def _reproducir(cx: Contexto, lote: KnowledgeBatch, chunks: list[SourceChunk], destino: AmbitoRef, niveles: dict[str, N],
                mapa: dict[str, str], inf: InformeReclasificacion) -> None:
    nuevo = lote.model_copy(update={"ambito": destino, "revelaciones_propuestas": []})   # proponen a los de antes
    trasladados = {c.chunk_id: c.model_copy(update={"ambito": destino, "visibilidad_documental": niveles[c.chunk_id],
                                                    "session_id": None, "session_order": None}) for c in chunks}
    traducido, suyo = resolucion.traducir(cx.b, nuevo, [*destino.cadena, destino.ambito_id], creando=True)
    mapa.update(suyo)
    r = PlanificadorLote(cx, traducido, trasladados, sin_texto=True).ejecutar()
    if r.state == PublicationState.rechazado:
        raise _no(f"no se puede publicar en el ámbito nuevo: {r.rejected[0].message_es}", r.rejected[0].object_id)
    inf.retenidos += sorted([x.object_id, x.code] for x in r.rejected)


# ----------------------------------------------------------------- lo que decidió una persona
@dataclass
class _Humano:
    """Lo que hay decidido sobre una pieza, directamente o sobre otra a la que se unió."""
    registro: Registro
    corregida: bool = False
    retractada: bool = False
    niveles: list[N] = field(default_factory=list)
    origenes: set[str] = field(default_factory=set)          # ids del ámbito antiguo
    abierta: bool = False                                    # con un nivel menos cerrado que el que le dan sus fuentes

    def __bool__(self) -> bool:
        return self.corregida or self.retractada or bool(self.niveles)

    def con(self, o: _Humano) -> _Humano:
        return _Humano(self.registro if self.corregida or not o.corregida else o.registro, self.corregida or o.corregida,
                       self.retractada or o.retractada, [*self.niveles, *o.niveles], self.origenes | o.origenes,
                       self.abierta or o.abierta)


def _decidido(registro: Registro, piezas: list[Registro], ademas: Iterable[N] = ()) -> _Humano:
    return _Humano(registro, any(bool(p.get("corregida")) for p in piezas), any(p["estado"] == "retractada" for p in piezas),
                   [*(N(p["nivel"]) for p in piezas if p["nivel_humano"]), *ademas], {p["id"] for p in piezas},
                   any(la_abrieron(p) for p in piezas if expreso(p)))


def _que_dato(r: Registro) -> tuple[bool, bool]:
    """El acontecimiento, su lugar o su fecha: lo que se decidió sobre uno no se aplica a otro."""
    return bool(r.get("detalle_de")), bool(r.get("lugar_id"))


class _Decisiones:
    """Lo humano que RESTRINGE se aplica también en el destino, sobre cualquier pieza (también la que una fusión unió a
    otra): lo retirado o corregido no resucita y lo que alguien ocultó no se abre. Si en el destino ya lo decía otra
    fuente, lo publicado allí no se cierra: se ocultan las citas de este documento y queda aviso."""

    def __init__(self, cx: Contexto, origen: str, documento: str, citas: set[str], apoyos: list[Registro],
                 lotes: list[KnowledgeBatch]) -> None:
        self.cx, self.citas, b = cx, citas, cx.b
        #: Si el documento ya se había reclasificado, sus lotes traen los ids de entonces: id de hoy -> id del lote.
        self.del_lote: dict[str, str] = {}
        de_hoy = []
        for lote in lotes:
            hoy, suyo = resolucion.traducir(b, lote.model_copy(update={"ambito": None}), cx.cadena(origen))
            self.del_lote |= {v: k for k, v in suyo.items()}
            de_hoy.append(hoy)
        lotes = de_hoy

        def de_afirmacion(vigente: Registro, corregida: bool = False) -> _Humano:
            r = _decidido(vigente, [b.nodo(M.AFIRMACION, i) for i in resolucion.con_unidas(b, [vigente["id"]])])   # type: ignore[misc]
            r.corregida |= corregida
            return r
        #: (lote, afirmación del lote, cita) -> lo que dice esa fuente con lo que cambió una persona. Con los ids que tenía aquí: en el
        #: destino, y otra vez si después se vuelve a trasladar, la afirmación puede tener otro (`aplicar`).
        self.editados = {(a["lote_id"], a["afirmacion_lote_id"], a["evidencia_id"]): a["contenido"] for a in apoyos if a.get("editado")}
        #: (lote, afirmación del lote) -> lo decidido sobre ella en el ámbito antiguo.
        self.afirmaciones: dict[tuple[str, str], _Humano] = {
            (a["lote_id"], a["afirmacion_lote_id"]): de_afirmacion(b.nodo(M.AFIRMACION, a["afirmacion_id"])) for a in apoyos}   # type: ignore[arg-type]
        for lote in lotes:                                   # y lo que ya estaba retirado o corregido cuando llegó
            for c in lote.claims:
                clave = lote.batch_id, c.claim_id
                hoy = {i: s for i in resolucion.referidos_de(c) if (s := cx.resolver(i)) != i}
                nota = resolucion.nota_de(b, ((e.document_id, e.chunk_id) for e in lote.evidences if e.evidence_id in c.evidence_ids))
                try:
                    claves = [props_afirmacion(canonica(c, m), origen, nota)["clave_logica"] for m in ({}, hoy)]
                except ValidationError:                      # sus extremos son hoy la misma entidad
                    continue
                h = resolucion.afirmacion(b, *claves)
                if h is not None and (clave not in self.afirmaciones or h.sustituida):
                    self.afirmaciones[clave] = de_afirmacion(h.vigente, h.sustituida)
        #: entidad del lote -> lo decidido sobre ella o sobre aquella en la que se fundió.
        self.entidades: dict[str, _Humano] = {}
        for i in sorted({x for lote in lotes for x in (*(e.entity_id for e in lote.entities), *lote.referenced_entity_ids)}):
            cadena, r = [], b.nodo(M.ENTIDAD, i)
            while r is not None:
                cadena.append(r)
                r = b.nodo(M.ENTIDAD, r["fusionada_en"]) if r["estado"] == "fusionada" else None
            if cadena:
                self.entidades[i] = _decidido(cadena[-1], cadena)
        self.elementos = [(e, h) for e in (M.NOMBRE, M.DESCRIPCION, M.EVENTO, M.EQUIVALENCIA) for r in b.listar(e)
                          if set(r.get("evidencias") or []) & citas and (h := _decidido(dict(r), [r], [
                              n for x, n in cerrado_siendo_una(b, r) if x is r]))]
        self.esperan = [(e, i) for e in (M.FRAGMENTO, M.EVIDENCIA) for i in cx.en_espera_de(documento, e)]
        self.fuente = [(e, r["id"], N(r["nivel"])) for e, rs in (
            (M.EVIDENCIA, [b.nodo(M.EVIDENCIA, i) for i in sorted(citas)]),
            (M.FRAGMENTO, b.buscar(M.FRAGMENTO, "document_id", [documento]))) for r in rs if r["nivel_humano"]]

    def aplicar(self, destino: AmbitoRef, documento_id: str, mapa: dict[str, str], inf: InformeReclasificacion) -> None:
        mapa.update({hoy: mapa.get(i, i) for hoy, i in self.del_lote.items()})
        b, ambito = self.cx.b, destino.ambito_id
        self.documento_id, self.inf, self.aplicadas = documento_id, inf, set()
        self.editados = {(lote, mapa.get(i, i), cita): x for (lote, i, cita), x in self.editados.items()}
        for etiqueta, i, nivel in self.fuente:
            self._ocultar(etiqueta, i, [nivel])
            inf.decisiones_trasladadas += 1
        for etiqueta, i in self.esperan:                     # siguen esperando a que alguien lo decida
            self.cx.por_decidir(i, etiqueta)
        hoy = {(a["lote_id"], a["afirmacion_lote_id"]): a["afirmacion_id"]
               for a in b.buscar(M.APOYO, "document_id", [documento_id]) if a["revision"] == self.cx.revision + 1}
        juntas: dict[str, _Humano] = {}                      # dos afirmaciones del lote pueden ser aquí la misma
        for (lote, afirmacion), antes in sorted(self.afirmaciones.items(), key=lambda x: x[0]):
            i = hoy.get((lote, mapa.get(afirmacion, afirmacion)))
            if antes and i is not None:
                juntas[i] = juntas[i].con(antes) if i in juntas else antes
        for i, antes in sorted(juntas.items()):
            r = b.nodo(M.AFIRMACION, i)
            inf.aperturas_sin_trasladar += [i] if antes.abierta else []
            apoyos = b.buscar(M.APOYO, "afirmacion_id", [i])
            if r["ambito_id"] != ambito or self._compartida(M.AFIRMACION, r, antes, [(a["document_id"], a["evidencia_id"]) for a in apoyos]):
                continue
            inf.decisiones_trasladadas += 1
            self._ocultar(M.AFIRMACION, i, antes.niveles)
            editada = antes.corregida and not antes.retractada and self._editar(r, antes.registro, mapa, [*destino.cadena, ambito])
            if editada or antes.retractada or not antes.corregida:
                self.aplicadas |= antes.origenes
            if antes.retractada or (antes.corregida and not editada):
                b.cambiar(M.AFIRMACION, i, estado="retractada", motivo_estado="correccion_humana")
        for etiqueta, antes, r in [*((M.ENTIDAD, h, b.nodo(M.ENTIDAD, self.cx.resolver(mapa.get(i, i)))) for i, h in self.entidades.items() if h),
                                   *((e, h, r) for e, h in self.elementos for r in self._en_destino(e, h.registro, mapa, ambito))]:
            if r is None or r["ambito_id"] != ambito or r["estado"] not in ("vigente", "reemplazada"):
                continue
            inf.aperturas_sin_trasladar += [r["id"]] if antes.abierta else []
            citas = [(b.nodo(M.EVIDENCIA, i)["document_id"], i) for i in r.get("evidencias") or []]
            if self._compartida(etiqueta, r, antes, citas):
                continue
            inf.decisiones_trasladadas += 1
            self._ocultar(etiqueta, r["id"], antes.niveles)
            if antes.retractada:
                b.cambiar(etiqueta, r["id"], estado="retractada", motivo_estado="correccion_humana")

    def _ocultar(self, etiqueta: str, ident: str, niveles: list[N]) -> None:
        """Sigue siendo una decisión humana en el destino: vuelve a trasladarse si el documento se mueve otra vez."""
        if niveles:
            self.cx.restringir(etiqueta, ident, niveles, aunque_humano=True)
            self.cx.recordar_propio(etiqueta, ident, combinar_restrictivo(*niveles))
            self.cx.b.cambiar(etiqueta, ident, nivel_humano=True, **({"nivel_abierto": None} if etiqueta in M.SE_ABREN else {}))

    def _compartida(self, etiqueta: str, r: Registro, antes: _Humano, citas: list[tuple[str, str]]) -> bool:
        if all(d == self.documento_id for d, _ in citas):
            return False
        for _, i in (x for x in citas if x[0] == self.documento_id):
            self._ocultar(M.EVIDENCIA, i, antes.niveles)
        for n in antes.niveles:
            self.cx.avisar(etiqueta, r["id"], n, [i for d, i in citas if d == self.documento_id])
        self.inf.decisiones_en_aviso.append(r["id"])
        return True

    def _editar(self, r: Registro, antes: Registro, mapa: dict[str, str], cadena: list[str]) -> bool:
        """La versión humana, si todo lo que cita está en el destino y nadie la publicó ya. Cada fuente, con lo que alguien cambió en ella o con
        sus palabras: las que se guardaban en la pieza pueden ser de un documento que se queda en el otro ámbito."""
        b = self.cx.b
        contenido = sustituir_ids(json.loads(antes["contenido"]), mapa)
        try:
            suyo = a_su_manera(r["contenido"], contenido, r["ambito_id"], r.get("nota_de"))
            props = props_afirmacion(Claim.model_validate_json(suyo), r["ambito_id"], r.get("nota_de"))
        except ValidationError:
            return False
        if any(b.nodo(M.AFIRMACION, i) is None and self.cx.disponible(i, cadena) for i in props["referidos"]) or \
                any(x["id"] != r["id"] for x in b.buscar(M.AFIRMACION, "clave_logica", [props["clave_logica"]])):
            return False
        otro = props["clave_logica"] != r["clave_logica"]    # si solo cambiaron las palabras, es el mismo hecho
        for h in b.buscar(M.CLAVE_HISTORICA, "registro_id", [r["id"]]) if otro else ():
            b.cambiar(M.CLAVE_HISTORICA, h["id"], sustituida=True)
        if otro:
            resolucion.recordar(b, r["clave_logica"], r["id"], r["contenido"], r["ambito_id"], self.cx.revision + 1, sustituida=True,
                                nota=r.get("nota_de"))
        for a in b.buscar(M.APOYO, "afirmacion_id", [r["id"]]):
            editado = self.editados.get((a["lote_id"], a["afirmacion_lote_id"], a["evidencia_id"]))
            suyo = volcar(sustituir_ids(json.loads(editado), mapa)) if editado else a["contenido"]
            b.cambiar(M.APOYO, a["id"], contenido=a_su_manera(suyo, contenido, r["ambito_id"], r.get("nota_de")), editado=bool(editado) or None)
        b.cambiar(M.AFIRMACION, r["id"], **props, corregida=True, **({"precisa_a": None, "claves_anteriores": [r["clave_logica"]]} if otro else {}))
        poner_palabras(self.cx, r["id"])
        return True

    def _en_destino(self, etiqueta: str, antes: Registro, mapa: dict[str, str], ambito: str) -> list[Registro]:
        """La misma pieza en el destino; si no se reconoce (una fusión la dejó a nombre de otra entidad), todas las de su
        clase que salen de las mismas citas: ante la duda, lo más restrictivo."""
        b, ref = self.cx.b, ref_de(antes)
        if etiqueta == M.EQUIVALENCIA:
            suyas = sorted(self.cx.resolver(mapa.get(i, i)) for i in antes["entidades"])
            iguales = [r for r in b.buscar(M.EQUIVALENCIA, "entidades", suyas) if r["entidades"] == suyas]
        else:
            ident = mapa.get(ref.id, ref.id)
            if etiqueta in (M.NOMBRE, M.DESCRIPCION):
                clase = "nombre" if etiqueta == M.NOMBRE else "descripcion"
                ident = resolucion.id_elemento(clase, ref.model_copy(update={"id": ident}), ambito,
                                               antes["texto"] if etiqueta == M.DESCRIPCION else None)
            iguales = [r for r in [b.nodo(etiqueta, ident)] if r is not None]
        def aqui(rs: list[Registro]) -> list[Registro]:
            return [r for r in rs if r["ambito_id"] == ambito and r["estado"] != ANULADA]
        citas = set(antes["evidencias"]) & self.citas
        return aqui(iguales) or [r for r in aqui(b.listar(etiqueta)) if citas & set(r.get("evidencias") or []) and
                                 (etiqueta != M.NOMBRE or ref_de(r).subclave == ref.subclave) and
                                 (etiqueta != M.DESCRIPCION or r["texto"] == antes["texto"]) and
                                 (etiqueta != M.EVENTO or _que_dato(r) == _que_dato(antes))]

    def sin_trasladar(self, quitados: set[str], mapa: dict[str, str], cadena: list[str]) -> list[str]:
        """Correcciones que en el destino hay que decidir de nuevo: ediciones que no se pudieron llevar y toda fusión,
        separación o cambio de nombre o tipo de una entidad de este documento que allí es otra."""
        b = self.cx.b
        suyas = {i for h in self.afirmaciones.values() for i in h.origenes}
        entidades = {i for h in self.entidades.values() for i in h.origenes} | {
            i for h in self.afirmaciones.values() for i in h.registro["referidos"]}
        otras = {i for i in entidades if i in mapa or i in quitados or
                 ((r := b.nodo(M.ENTIDAD, i)) is not None and r["ambito_id"] not in cadena)}
        res = []
        for c in b.listar(M.CORRECCION):
            if c["estado"] != "vigente" or c["op"] not in _NO_SE_TRASLADAN:
                continue
            cambios = json.loads(c["cambios"])
            tocadas = {*c["objetivos"], *(i for e, i in cambios["altas"] if e == M.ENTIDAD),
                       *(p["fusionada_en"][1] for e, _, p in cambios["cambios"] if e == M.ENTIDAD and "fusionada_en" in p)}
            separa = c["op"] == "separar" and suyas & {i for e, i, _ in cambios["cambios"] if e == M.AFIRMACION}
            if tocadas & otras or separa or (tocadas & suyas) - self.aplicadas:
                res.append(c["id"])
        return sorted(res)


__all__ = ["InformeReclasificacion", "NO_RECLASIFICABLE", "guardar_lote", "planificar"]
