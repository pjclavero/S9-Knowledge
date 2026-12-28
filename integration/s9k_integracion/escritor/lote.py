"""Planificación de la publicación de un lote (pura): lote + fragmentos + estado publicado -> cambios.

Orden: rechazo del lote inválido; comprobación contra el catálogo y los documentos publicados;
resolución de pendientes; entidades y nombres; fusiones; equivalencias; afirmaciones; eventos;
contradicciones; versiones documentales; propuestas de revelación; recibo.

Lo que no se puede publicar no se publica y figura en el recibo con su motivo. Todo lo que
depende de ello (una afirmación sobre una entidad retenida, un evento, una propuesta) también se
retiene: el resto sigue siendo coherente por construcción.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from pydantic import ValidationError

from s9k_contrato import CONTRACT_VERSION, VERSION_CLAVE_LOGICA
from s9k_contrato.comun import (
    ElementoRef,
    NivelVisibilidad as N,
    TipoElemento as T,
    combinar_restrictivo,
    comparar_restriccion,
    normalizar_texto,
    subclave_texto,
)
from s9k_contrato.conocimiento import (
    Claim,
    ClaimStatus,
    DecidedBy,
    Decision,
    Entity,
    Event,
    Evidence,
    IdentityOp,
    IdentityOperation,
    KnowledgeBatch,
    RestriccionPropuesta,
    RevelacionPropuesta,
    SupportVerdict,
    TipoDestinatario as DestinoPropuesto,
    es_publicable,
)
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import OrigenClasificacion, PublicationReceipt, PublicationState, Rejection
from s9k_contrato.validacion import es_1_2, fusion_revela_equivalencia, pendientes_del_escritor, validar_lote
from s9k_contrato.web import ids_referidos

from . import equivalencias, fundidas, modelo as M, resolucion
from .citas import cerrado_por_alguien
from .contexto import (
    ESCRITOR,
    Contexto,
    NoAplicable,
    ambito_ref,
    canonica,
    mas_permisivo,
    mas_reservada,
    ref_de,
    sustituir_ids,
    volcar,
)
from .identidad import (
    anotar_quien_la_dice,
    avisar_de_las_otras,
    clave_par,
    comprobar_fusion,
    con_sus_palabras,
    en_revision,
    enlazar_precision,
    fusionar,
    ids_de_tiempo,
    precargar_sosten,
    props_afirmacion,
    proyeccion_evento,
)
from .lectura import sostenida
from .niveles import apoyos_de, aporte, asentar, dicho, sumar, sumar_a
from .ocultacion import Herencia, Seguimiento, SinOcultos, expreso, heredado, libre, huella_de, huella_de_cita, restringe, texto_de
from .repaso import Repaso, marcar_ocultos
from .resolucion import id_elemento, referidos_de
from .revelaciones import evaluar_propuesta, hay_concesiones

FRAGMENTOS_AUSENTES = "FRAGMENTOS_AUSENTES"
CORRECCION_HUMANA = "CORRECCION_HUMANA_PREVALECE"
VERSION_ANTERIOR = "VERSION_DOCUMENTAL_ANTERIOR"
FRAGMENTO_DISTINTO = "FRAGMENTO_DISTINTO"
OPERACION_EN_REVISION = "OPERACION_EN_REVISION"

Motivo = tuple[str, str]
#: Propiedades del documento cuando su última versión no es la publicada (es más restrictiva).
SIN_VERSION_APARTE = dict.fromkeys(("ultima_revision", "ultimo_hash", "ultimo_nivel", "ultima_version"))


@dataclass
class Contadores:
    entidades_nuevas: int = 0
    entidades_actualizadas: set[str] = field(default_factory=set)
    afirmaciones_nuevas: int = 0
    afirmaciones_iguales: int = 0
    afirmaciones_reemplazadas: int = 0
    en_cuarentena: set[tuple[str, str]] = field(default_factory=set)
    revelaciones: int = 0
    concesiones: int = 0


# ----------------------------------------------------------------- rechazo del lote (sin estado)
def motivos_de_rechazo(b: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None) -> list[Rejection]:
    """Un lote inválido, o un lote 1.2.0 sin TODOS sus fragmentos, se rechaza entero."""
    r: list[Rejection] = []
    if chunks is None:
        if es_1_2(b):
            r.append(Rejection(object_id=b.batch_id, code=FRAGMENTOS_AUSENTES,
                               message_es="Un lote 1.2.0 se publica con sus fragmentos."))
    else:
        for cid in [*b.chunk_ids_processed, *b.chunk_ids_pending, *b.chunk_ids_failed]:
            if cid not in chunks:
                # `validar_lote` no puede comprobar el ámbito de lo que no recibe.
                r.append(Rejection(object_id=cid, code=FRAGMENTOS_AUSENTES,
                                   message_es="Falta un fragmento del lote: su ámbito y su nivel no se pueden comprobar."))
        for cid, ch in chunks.items():
            if ch.chunk_id != cid or ch.vault_id != b.vault_id:
                r.append(Rejection(object_id=cid, code=C.AISLAMIENTO_BOVEDA.value,
                                   message_es="El fragmento no corresponde a su clave o es de otra bóveda."))
    return r + [Rejection(object_id=v.path, code=v.code.value, message_es=v.message_es) for v in validar_lote(b, chunks)]


class PlanificadorLote:
    def __init__(self, cx: Contexto, lote: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None,
                 version: Iterable[SourceChunk] = (), *, sin_texto: bool = False) -> None:
        """`version`: todos los fragmentos de la versión del documento, si se tienen; solo se mira su texto. `sin_texto`: es un lote
        guardado, y sus fragmentos no lo llevan (`reclasificacion.guardar_lote`)."""
        self.cx, self.b, self.lote, self.sin_texto = cx, cx.b, lote, sin_texto
        self.chunks, self.version = dict(chunks or {}), list(version)
        self._seguimientos: dict[tuple[str, int, str], Seguimiento] = {}
        self._herencias: dict[str, Herencia] = {}             # fragmento o cita del lote -> lo que hereda
        self.sin_fragmentos = chunks is None
        self.n = Contadores()
        self.retenidos: dict[str, Rejection] = {}
        self.no_confirmados: set[str] = set()
        self.evs = {e.evidence_id: e for e in lote.evidences}
        self.entidades = {e.entity_id: e for e in lote.entities}
        self.bloqueadas: dict[str, Motivo] = {}           # entidad -> por qué nada del lote puede colgar de ella
        self.contaminados: dict[str, Motivo] = {}         # fragmento con contexto no comprobado
        self.id_evidencia: dict[str, str] = {}            # evidencia del lote -> publicada (misma cita)
        self.id_afirmacion: dict[str, str] = {}
        self.citas_de: dict[str, list[str]] = {}
        self.aporte_de: dict[str, str] = {}
        self.id_ingesta: dict[str, str] = {}              # afirmación del lote -> la que se publicó con ese contenido
        self.id_equivalencia: dict[str, str] = {}
        self.id_descripcion: dict[str, str] = {}             # entidad del lote -> su descripción
        self.nacidas: set[tuple[str, str]] = set()        # elementos creados por este lote
        self.citas_nuevas: set[str] = set()               # evidencias creadas o restringidas por este lote
        self.versiones_nuevas: set[str] = set()           # documentos cuya versión trae este lote
        self.nacidos: set[str] = set()                    # documentos que publica por primera vez
        self._personales: dict[str, bool] = {}
        self._canonicas: dict[tuple[str, str], tuple[Claim, dict]] = {}
        self._sueltos: dict[str, str] = {}                # afirmación del lote -> su texto, para saber qué ids cita
        self.decididas: dict[str, set[str]] = {}          # documento -> afirmaciones que dejan de esperar revisión
        self.retiradas: dict[str, Motivo] = {}            # afirmaciones del lote que una persona retiró o editó

    # ------------------------------------------------------------- utilidades
    def retener(self, objeto: str, motivo: Motivo, evidencias: Iterable[str] = ()) -> None:
        self.retenidos.setdefault(objeto, Rejection(object_id=objeto, code=str(motivo[0]), message_es=motivo[1]))
        self.no_confirmados |= {self.evs[i].chunk_id for i in evidencias if i in self.evs}

    def _nivel_declarado(self, chunk_id: str) -> N:
        ch = self.chunks.get(chunk_id)
        return N.pendiente_clasificacion if ch is None or self.cuarentena else (ch.visibilidad_documental or N.pendiente_clasificacion)

    def _personal(self, chunk_id: str) -> bool:
        """¿Nació como nota de una persona? Un documento de todos que alguien cerró después hasta ese nivel no lo es."""
        if chunk_id not in self._personales:                 # como estaba al llegar el lote: después ya consta en el fragmento
            r, ch = self.b.nodo(M.FRAGMENTO, chunk_id), self.chunks.get(chunk_id)
            d = self.b.nodo(M.DOCUMENTO, ch.document_id) if ch is not None else None
            de_todos = d is not None and d["nivel_humano"] and not d.get("personal") and d["nivel"] == N.usuario.value
            # Lo nuevo de una nota también lo es, aunque alguien la haya abierto: si no, no se reconocería lo que se retiró de ella.
            de_nota = d is not None and bool(d.get("personal"))
            self._personales[chunk_id] = bool(r.get("personal")) if r is not None else de_nota or (
                self._nivel_declarado(chunk_id) == N.usuario and not de_todos)
        return self._personales[chunk_id]

    def _nota(self, c: Claim | IdentityOperation) -> list[str] | None:
        """Como `resolucion.nota_de`, también antes de publicar sus fragmentos."""
        return sorted({self.evs[i].document_id for i in c.evidence_ids if self._personal(self.evs[i].chunk_id)}) or None

    def _origenes(self, chunk_id: str, nivel: N) -> list[N]:
        """Lo que dice la fuente de lo que nace, no lo que hereda de una persona: así se sabe después qué puso cada una."""
        return [self._nivel_declarado(chunk_id), *([nivel] if nivel == N.pendiente_clasificacion else [])]

    def _declarado_aparte(self, chunk_id: str, nivel: N) -> str | None:
        """Lo que dice la fuente, si no va a constar en los orígenes: lo que hereda de dos niveles que no se comparan nace sin clasificar, y
        entonces los orígenes dicen quién puede hacerlo. Al deshacer lo que lo cerraba vuelve a este (`recalculo`)."""
        declarado = self._nivel_declarado(chunk_id)
        return declarado.value if nivel == N.pendiente_clasificacion != declarado else None

    def _nivel_documento(self, chunk_id: str) -> N:
        """Lo que un fragmento dice del documento entero: lo que declara, aunque una persona haya ocultado ese texto."""
        r = self.b.nodo(M.FRAGMENTO, chunk_id)
        return self._nivel_declarado(chunk_id) if r is None or r["nivel_humano"] else self._nivel_fragmento(chunk_id)

    def _nivel_fragmento(self, chunk_id: str) -> N:
        """Nivel declarado, nunca más permisivo que el ya publicado para ese fragmento ni que lo que se ocultó de su texto."""
        declarado = self._nivel_declarado(chunk_id)
        r = self.b.nodo(M.FRAGMENTO, chunk_id)
        if r is None:
            return combinar_restrictivo(declarado, *self._herencia(chunk_id).niveles)
        return N(r["nivel"]) if r["nivel_humano"] else combinar_restrictivo(N(r["nivel"]), declarado)

    def _seguimiento(self, chunk_id: str) -> Seguimiento | None:
        """Lo ocultado en versiones anteriores del documento de ese fragmento. Se calcula una vez por lote."""
        ch = self.chunks.get(chunk_id)
        if ch is None:
            return None
        clave, d = (ch.document_id, ch.document_revision, ch.source_hash), self.b.nodo(M.DOCUMENTO, ch.document_id)
        if clave not in self._seguimientos and (d is None or d.get("con_oculto") is False):
            self._seguimientos[clave] = SinOcultos(self.b, ch.document_id, ch.document_revision)
        if clave not in self._seguimientos:
            textos = {c.chunk_id: c for c in [*self.version, *self.chunks.values()]
                      if (c.document_id, c.document_revision, c.source_hash) == clave}
            self._seguimientos[clave] = Seguimiento(self.b, ch.document_id, ch.document_revision, textos.values())
        return self._seguimientos[clave]

    def _herencia(self, chunk_id: str) -> Herencia:
        """Lo que un fragmento nuevo hereda de lo que una persona ocultó en otra versión."""
        if chunk_id not in self._herencias:
            s = self._seguimiento(chunk_id)
            self._herencias[chunk_id] = s.fragmento(self.chunks[chunk_id], self._nivel_declarado(chunk_id)) if s else Herencia()
        return self._herencias[chunk_id]

    def _herencia_cita(self, e: Evidence) -> Herencia:
        if e.evidence_id not in self._herencias:
            s = self._seguimiento(e.chunk_id)
            self._herencias[e.evidence_id] = s.cita(e, self._nivel_declarado(e.chunk_id)) if s else Herencia()
        return self._herencias[e.evidence_id]

    def _herencia_afirmacion(self, c: Claim, nivel: N) -> Herencia:
        """Lo que hereda una afirmación nueva de otra que una persona ocultó y que decía el mismo texto."""
        h = Herencia()
        for i in c.evidence_ids:
            if (s := self._seguimiento(self.evs[i].chunk_id)) is not None:
                suya = s.afirmacion(self.evs[i], nivel)
                h.niveles += suya.niveles
                h.hereda_de |= suya.hereda_de
        return h

    def _de_su_region(self, e: Evidence) -> N | None:
        """Lo que restringe a la cita la región visual de la que sale, si es más que su fragmento."""
        ch = self.chunks.get(e.chunk_id)
        region = next((x for x in ch.visual_regions if x.region_id == e.region_id), None) if ch and e.region_id else None
        return region.visibilidad if region else None

    def _nivel_evidencia(self, evidence_id: str) -> N:
        e = self.evs[evidence_id]
        r = self.b.nodo(M.EVIDENCIA, self._id_cita(e))
        if r is not None and r["nivel_humano"]:
            return N(r["nivel"])
        region = self._de_su_region(e)
        h = self._herencia_cita(e) if r is None else None
        f = self.b.nodo(M.FRAGMENTO, e.chunk_id)
        # Idéntica y a la vista en la versión anterior: conserva su nivel aunque su fragmento quede restringido por lo que se ocultó
        # entonces. No se lee hasta que se abra él (`citas`), y entonces no hay que decidir también sobre ella.
        aparte = (h.ya_visible if h is not None else bool(r.get("ya_visible"))) and (f is None or heredado(f))
        niveles = [self._nivel_declarado(e.chunk_id) if aparte else self._nivel_fragmento(e.chunk_id),
                   *([region] if region else []), *(h.niveles if h is not None else [N(r["nivel"])])]
        return combinar_restrictivo(*niveles)

    def _niveles(self, ids: Iterable[str]) -> list[N]:
        return [self._nivel_evidencia(i) for i in ids]

    def _contaminada(self, ids: Iterable[str]) -> Motivo | None:
        return next((self.contaminados[self.evs[i].chunk_id] for i in ids if self.evs[i].chunk_id in self.contaminados), None)

    def _consolidar(self, etiqueta: str, ident: str, nivel: N, origenes: list[N], ids: list[str], previas: Iterable[str],
                    propio: N | None = None) -> None:
        """Otra aparición de algo que ya existe. Si nace en este mismo lote, lo más restrictivo; si ya estaba
        publicado, su nivel está fijado: la cita conserva el suyo y la diferencia queda como aviso."""
        if (etiqueta, ident) in self.nacidas:
            self.cx.restringir(etiqueta, ident, origenes, aunque_humano=True)   # aquí, lo que heredó de otra versión
            self.cx.recordar_propio(etiqueta, ident, propio)
        elif nuevas := [i for i in ids if i in self.citas_nuevas or i not in previas]:
            self.cx.otra_fuente(etiqueta, ident, nivel, nuevas)

    def _abrible(self, etiqueta: str, ident: str, nivel: N, ids: list[str], previas: Iterable[str]) -> None:
        """Una identidad (entidad o nombre) que ahora consta en una fuente MENOS restrictiva: solo aviso.
        Que una fuente más restrictiva la mencione es lo normal y no se avisa."""
        if (etiqueta, ident) not in self.nacidas and \
                comparar_restriccion(nivel, N(self.b.nodo(etiqueta, ident)["nivel"])) == "menor":
            self._consolidar(etiqueta, ident, nivel, [nivel], ids, previas)

    def _bloqueo(self, ids: Iterable[str | None]) -> Motivo | None:
        return next((self.bloqueadas[i] for i in ids if i in self.bloqueadas), None)

    def _contar(self, etiqueta: str, ident: str) -> None:
        r = self.b.nodo(etiqueta, ident)
        if r is not None and r.get("nivel") == N.pendiente_clasificacion.value:
            self.n.en_cuarentena.add((etiqueta, ident))

    @staticmethod
    def _con_restriccion(base: N, niveles: list[N], r: RestriccionPropuesta | None) -> tuple[N, list[N], OrigenClasificacion]:
        """Una restricción propuesta solo restringe: se combina, nunca sustituye."""
        if r is None:
            return base, niveles, OrigenClasificacion.fuente
        return combinar_restrictivo(base, r.nivel), [*niveles, r.nivel], OrigenClasificacion.motor

    @staticmethod
    def _propio(r: RestriccionPropuesta | None) -> N | None:
        return r.nivel if r is not None else None

    # ------------------------------------------------------------- secuencia
    def ejecutar(self) -> PublicationReceipt:
        raiz = self.cx.asegurar_raiz()
        ambito = self.lote.ambito
        self.cuarentena = ambito is None                   # sin ámbito declarado: todo pendiente de clasificar
        self.ambito_id = ambito.ambito_id if ambito else raiz
        self.cx.ambito_fuente = self.ambito_id
        rechazo = self._contra_catalogo() + self._contra_documentos() or self._contra_fragmentos()
        if rechazo:
            return rechazado(self.cx, self.lote.batch_id, rechazo)
        self.cadena = self.cx.cadena(self.ambito_id)
        marcar_ocultos(self.b)                               # lo que ya lleve hecho la orden de la que forma parte
        self._precargar()
        self.repaso = Repaso(self.cx, {c.document_id for c in self.chunks.values()},
                             ((i, c.document_id) for i, c in self.chunks.items()))
        self._resolver_contexto()
        self._comprobar_fusiones()
        self._comprobar_entidades()
        self._documentos()
        self._entidades()
        self._fusiones()
        self._equivalencias()
        self._afirmaciones()
        self._eventos()
        self._contradicciones()
        self._avisar_de_lo_que_se_tapa()
        self._reemplazar_versiones()
        self._confirmar_fragmentos()
        self._propuestas()
        return self._recibo()

    def _contra_catalogo(self) -> list[Rejection]:
        a = self.lote.ambito
        if a is None:
            return []
        catalogo = ambito_ref(self.b, a.ambito_id)
        if catalogo is None:
            texto = "El ámbito del lote no está registrado en el catálogo."
        elif catalogo.nivel != a.nivel or list(catalogo.cadena) != list(a.cadena):
            texto = "El nivel o la cadena de ámbitos del lote no son los del catálogo."
        else:
            return []
        return [Rejection(object_id=a.ambito_id, code=C.AISLAMIENTO_AMBITO.value, message_es=texto)]

    def _contra_documentos(self) -> list[Rejection]:
        """Un documento pertenece a un solo ámbito a la vez: cambiarlo es una migración explícita (§4.3.4)."""
        r: dict[str, Rejection] = {}
        self.b.precargar(M.DOCUMENTO, {e.document_id for e in self.lote.evidences} | {c.document_id for c in self.chunks.values()})
        for cid in self.lote.chunk_ids_processed:
            ch = self.chunks.get(cid)
            d = self.b.nodo(M.DOCUMENTO, ch.document_id) if ch else None
            if d is None:
                continue
            if d["ambito_id"] != self.ambito_id:
                r[ch.document_id] = Rejection(object_id=ch.document_id, code=C.AISLAMIENTO_AMBITO.value, message_es=(
                    "El documento está publicado en otro ámbito: reclasificarlo es una migración explícita."))
            elif ch.document_revision < d.get("ultima_revision", d["revision"]) or (
                    ch.document_revision == d.get("ultima_revision", d["revision"]) and
                    ch.source_hash != d.get("ultimo_hash", d["source_hash"])):
                r[ch.document_id] = Rejection(object_id=ch.document_id, code=VERSION_ANTERIOR, message_es=(
                    "El lote procede de una versión del documento anterior o distinta de la publicada."))
        return list(r.values())

    def _contra_fragmentos(self) -> list[Rejection]:
        """Un fragmento publicado no cambia de texto: con el mismo id y otro texto (otra lectura del mismo original), lo citado se
        comprobaría contra uno y se enseñaría como del otro. Se comparan sus palabras, también las de sus regiones, y, en la misma versión,
        su sitio. De los que se publicaron sin fragmentos (1.1.0) no consta el texto. De un lote guardado, que ya se comparó al llegar, solo
        el sitio."""
        ids = {*self.chunks, *(e.chunk_id for e in self.lote.evidences)}
        self.b.precargar(M.FRAGMENTO, ids)
        r = []
        for i in sorted(ids):
            f, ch = self.b.nodo(M.FRAGMENTO, i), self.chunks.get(i)
            if f is None or f.get("inicio") is None:
                continue
            if ch is None:
                r.append(Rejection(object_id=i, code=FRAGMENTO_DISTINTO, message_es=(
                    "El lote cita un fragmento ya publicado y no lo trae: no se puede comprobar que su texto sea el mismo.")))
            elif (not self.sin_texto and huella_de(ch) != f.get("texto_huella")) or (
                    ch.document_revision == f.get("revision_documento") and (ch.char_start, ch.char_end) != (f["inicio"], f["fin"])):
                r.append(Rejection(object_id=i, code=FRAGMENTO_DISTINTO, message_es=(
                    "El fragmento ya está publicado con otro texto o en otro sitio del documento: no se publica nada de este lote.")))
        return r

    def _precargar(self) -> None:
        """Todo lo que el lote va a consultar, de cada clase en una sola petición: sin esto, el resultado sería el mismo con una
        consulta por elemento."""
        lote, b = self.lote, self.b
        citados = {i for c in lote.claims for i in referidos_de(c)} | {
            i for ev in lote.events for i in (ev.event_id, ev.place_entity_id, *(p.entity_id for p in ev.participants)) if i}
        entidades = {*self.entidades, *lote.referenced_entity_ids, *citados}
        while entidades:                                     # y aquellas en las que se fundieron
            b.precargar(M.ENTIDAD, entidades)
            entidades = {r["fusionada_en"] for i in entidades if (r := b.nodo(M.ENTIDAD, i)) is not None and r["estado"] == "fusionada"}
        previos = {i for c in self.chunks.values() if c.prior_context for i in c.prior_context.previous_chunk_ids}
        b.precargar(M.FRAGMENTO, {*self.chunks, *(e.chunk_id for e in lote.evidences), *previos})
        nuevos = [c for i, c in self.chunks.items() if b.nodo(M.FRAGMENTO, i) is None]
        b.precargar(M.TEXTO, [c.chunk_id for c in nuevos])
        b.buscar(M.EVIDENCIA, "clave_cita", [self._clave_cita(e) for e in lote.evidences])
        b.precargar(M.EVIDENCIA, self.evs)
        nuevas = [e for e in lote.evidences if b.nodo(M.EVIDENCIA, self._id_cita(e)) is None]
        for doc in sorted({x.document_id for x in (*nuevos, *nuevas)} & {c.document_id for c in self.chunks.values()}):
            s = self._seguimiento(next(i for i, c in self.chunks.items() if c.document_id == doc))
            if isinstance(s, SinOcultos) and b.nodo(M.DOCUMENTO, doc) is not None:
                s.precargar([c for c in nuevos if c.document_id == doc], [e for e in nuevas if e.document_id == doc])
        self._precargar_nombres()
        self._precargar_afirmaciones(citados)
        self._precargar_eventos()
        b.buscar(M.EQUIVALENCIA, "clave_par", [clave_par(*map(self.cx.resolver, o.entity_ids), self.ambito_id, self._nota(o))
                                               for o in lote.identity_operations if o.op == IdentityOp.equivalencia])
        if publicadas := {i for o in lote.identity_operations if o.op == IdentityOp.equivalencia for i in map(self.cx.resolver, o.entity_ids)}:
            b.buscar(M.EQUIVALENCIA, "entidades", publicadas)
            equivalencias.las_que_pudieron_decirlo(b, {i for o in lote.identity_operations if o.op == IdentityOp.equivalencia
                                                       for i in o.entity_ids})
        b.precargar(M.PROPUESTA, [p.proposal_id for p in lote.revelaciones_propuestas])
        self.id_evidencia.clear()                            # dos citas iguales del lote son la misma en cuanto se publica una

    def _precargar_nombres(self) -> None:
        refs = [ElementoRef(tipo=t, id=e.entity_id, subclave=subclave_texto(x)) for e in self.lote.entities
                for t, x in [(T.nombre, e.preferred_label), *((T.alias, a.text) for a in e.aliases)]]
        self.b.precargar(M.NOMBRE, [id_elemento("nombre", ref, self.ambito_id) for ref in refs])
        self.b.buscar(M.NOMBRE, "titular_id", {self.cx.resolver(i) for i in self.entidades})
        if descritas := [e.entity_id for e in self.lote.entities if e.description_es]:
            self.b.precargar(M.DESCRIPCION, [
                id_elemento("descripcion", ElementoRef(tipo=T.descripcion, id=e.entity_id, subclave=n.value), self.ambito_id, e.description_es)
                for e in self.lote.entities if e.description_es for n in N])
            self.b.buscar(M.DESCRIPCION, "titular_id", {self.cx.resolver(i) for i in descritas})

    def _precargar_afirmaciones(self, citados: set[str]) -> None:
        b, claims = self.b, self.lote.claims
        claves: set[str] = set()
        for c in claims:
            for mapa in ({}, self._mapa()):
                with contextlib.suppress(ValidationError):   # tras las fusiones, sujeto y objeto son la misma entidad
                    props = self._canonica(c, mapa)[1]
                    claves |= {props["clave_logica"], props["clave_sin_tiempo"]}
        b.precargar(M.CLAVE_HISTORICA, claves)
        b.buscar(M.AFIRMACION, "clave_logica", claves)
        b.buscar(M.AFIRMACION, "clave_sin_tiempo", claves)
        b.buscar(M.CORRECCION, "vale_para", claves | fundidas.por_mirar(self.cx, claims))      # lo que alguien cerró siendo uno con otro (`fundidas`)
        siguen = {c.claim_id for c in claims} | citados | {h["registro_id"] for i in claves if (h := b.nodo(M.CLAVE_HISTORICA, i)) is not None}
        while siguen:                                        # y aquellas a las que se unieron
            b.precargar(M.AFIRMACION, siguen)
            siguen = {r["unida_a"] for i in siguen if (r := b.nodo(M.AFIRMACION, i)) is not None and r["estado"] == "unida"}
        halladas = {c.claim_id: h.vigente["id"] for c in claims if (h := self._localizar(c)[0]) is not None}
        suyas = {*(c.claim_id for c in claims), *halladas.values()}
        ya = {(a["afirmacion_id"], a["evidencia_id"]) for a in b.buscar(M.APOYO, "afirmacion_id", suyas)}
        nuevos = {(halladas.get(c.claim_id, c.claim_id), self._id_cita(self.evs[i])) for c in claims for i in c.evidence_ids} - ya
        b.precargar(M.APOYO, [M.huella("apoyo", *x) for x in nuevos])
        crecen = [a for a in b.buscar(M.APOYO, "afirmacion_id", {i for i, _ in nuevos} & set(halladas.values()))]
        b.precargar(M.EVIDENCIA, {i for a in crecen for i in a["evidencias_conjuntas"]})              # lo que hace falta para su nivel
        b.precargar(M.AFIRMACION, {a["afirmacion_origen_id"] for a in crecen})
        b.precargar(M.ENTIDAD, {i for a in crecen for x in a.get("aportes") or [] for i in x.split("|")[2].split()})
        b.buscar(M.AVISO, "elemento_clave", {f"afirmacion|{a['afirmacion_id']}|" for a in crecen})
        precargar_sosten(b, halladas.values())

    def _precargar_eventos(self) -> None:
        b, ids = self.b, {ev.event_id for ev in self.lote.events}
        b.precargar(M.EVENTO, ids)
        b.buscar(M.CORRECCION, "vale_para", ids)              # lo que se cerró siendo uno con otro (`fundidas`)
        suyos = {r["id"] for r in b.buscar(M.EVENTO, "entidad_id", {self.cx.resolver(i) for i in ids})}
        b.precargar(M.AFIRMACION, {p["afirmacion_id"] for p in b.buscar(M.PARTICIPACION, "evento_id", {*ids, *suyos})})

    # ------------------------------------------------------------- pendientes del escritor
    def _resolver_contexto(self) -> None:
        """CONTEXTO_NO_COMPROBABLE: se resuelve con el ámbito y el nivel publicados del fragmento previo.
        Si no se puede, nada de lo extraído de ese fragmento se publica."""
        self.pendientes_fusion: set[tuple[str, str]] = set()
        if self.sin_fragmentos:
            return
        for p in pendientes_del_escritor(self.lote, self.chunks):
            if p.code == C.EQUIVALENCIA_NO_COMPROBABLE:
                self.pendientes_fusion.add((p.path, p.elemento))
                continue
            motivo = (p.code.value, p.motivo_es)
            if p.elemento == self.lote.batch_id:            # contexto dado al lote entero
                afectados = list(self.lote.chunk_ids_processed)
                previos = {a: list(self.lote.referenced_chunk_ids) for a in afectados}
            else:
                contexto = self.chunks[p.elemento].prior_context
                afectados, previos = [p.elemento], {p.elemento: list(contexto.previous_chunk_ids) if contexto else []}
            for a in afectados:
                if a in self.contaminados:
                    continue
                if not previos[a] or not all(self._previo_comprobado(i, a) for i in previos[a]):
                    self.contaminados[a] = motivo
                    self.retener(a, motivo)
                    self.no_confirmados.add(a)

    def _previo_comprobado(self, previo: str, afectado: str) -> bool:
        """El fragmento previo, tal como está PUBLICADO, es de la cadena y no más restrictivo que el afectado.
        Si se ha proporcionado con su ámbito y su nivel, `validar_lote` ya lo ha comprobado."""
        ch = self.chunks.get(previo)
        if ch is not None and ch.ambito is not None and ch.visibilidad_documental is not None:
            return True
        r = self.b.nodo(M.FRAGMENTO, previo)
        return r is not None and r["ambito_id"] in self.cadena and \
            comparar_restriccion(N(r["nivel_contexto"]), self._nivel_fragmento(afectado)) in ("menor", "igual")

    def _comprobar_fusiones(self) -> None:
        """Una fusión que no se puede aplicar bloquea sus entidades: colgar del resultado lo que el motor
        extrajo de la otra revelaría la identidad igual que fusionarlas."""
        self.fusiones: list[IdentityOperation] = []
        for i, o in enumerate(self.lote.identity_operations):
            if o.op != IdentityOp.fusionar:
                continue
            ids = list(dict.fromkeys([*o.entity_ids, *o.result_entity_ids]))
            motivo = self._impedimento_fusion(f"identity_operations[{i}]", o, ids)
            if motivo:
                self.retener(o.op_id, motivo, o.evidence_ids)
                for e in ids:
                    self.bloqueadas.setdefault(e, motivo)
            elif es_publicable(o.decision):
                self.fusiones.append(o)

    def _impedimento_fusion(self, ruta: str, o: IdentityOperation, ids: list[str]) -> Motivo | None:
        resultado = o.result_entity_ids[0]
        publicadas = {i: r for i in ids if (r := resolucion.publicado(self.b, M.ENTIDAD, self.cx.resolver(i))) is not None}
        for i, r in publicadas.items():
            if r["ambito_id"] not in self.cadena:
                return C.AISLAMIENTO_AMBITO.value, f"la entidad {i} pertenece a otro ámbito"
            if i != resultado and r["id"] != self.cx.resolver(resultado) and r["ambito_id"] != self.ambito_id:
                return C.AISLAMIENTO_AMBITO.value, f"un lote no fusiona una entidad de un ámbito superior ({i})"
        for i in ids:
            par = sorted([self.cx.resolver(i), self.cx.resolver(resultado)])
            if (self.b.nodo(M.BLOQUEO_FUSION, M.huella("bloqueo", *par)) or {}).get("estado") == "vigente":
                return CORRECCION_HUMANA, "una persona separó estas entidades: el motor no las vuelve a fusionar"
        if o.decision.decided_by != DecidedBy.motor:
            return None
        contaminada = self._contaminada(o.evidence_ids)
        if contaminada:
            return contaminada
        apoyo = self._niveles(o.evidence_ids)
        visible_para_todos = any(all(comparar_restriccion(a, n) in ("menor", "igual") for n in N) for a in apoyo)
        for i in ids:
            r = publicadas.get(i)
            if r is None:
                if (ruta, i) in self.pendientes_fusion:
                    return C.EQUIVALENCIA_NO_COMPROBABLE.value, f"el nivel de {i} no consta en el lote ni está publicado"
                continue
            # También sin aviso del contrato: el nivel que cuenta es el PUBLICADO, no el de las citas del lote.
            nombres = self.b.buscar(M.NOMBRE, "titular_id", [r["id"]])
            niveles = [N(x["nivel"]) for x in [r, *nombres]]
            if visible_para_todos:
                continue
            if N.pendiente_clasificacion in niveles or N.denegado in niveles:
                return C.EQUIVALENCIA_NO_COMPROBABLE.value, f"la entidad {i} está publicada sin clasificar"
            if fusion_revela_equivalencia(apoyo, niveles):
                return C.EQUIVALENCIA_EXPUESTA.value, f"quien ya ve {i} no ve el apoyo de la fusión"
            if hay_concesiones(self.cx, [x["elemento_clave"] for x in [r, *nombres]]):
                return C.EQUIVALENCIA_EXPUESTA.value, f"{i} se ha revelado a quien no ve el apoyo de la fusión"
        return None

    def _comprobar_entidades(self) -> None:
        for i in [*self.entidades, *self.lote.referenced_entity_ids]:
            if i in self.bloqueadas or (i in self.entidades and resolucion.publicado(self.b, M.ENTIDAD, i) is None):
                continue
            motivo = self.cx.disponible(i, self.cadena)
            if motivo:
                self.bloqueadas[i] = motivo

    # ------------------------------------------------------------- documentos, fragmentos y evidencias
    def _documentos(self) -> None:
        self.nivel_version: dict[str, N] = {}
        for cid in self.lote.chunk_ids_processed:
            if cid in self.chunks:
                doc, nivel = self.chunks[cid].document_id, self._nivel_documento(cid)
                self.nivel_version[doc] = combinar_restrictivo(self.nivel_version.get(doc, nivel), nivel)
        for cid in self.lote.chunk_ids_processed:
            if cid in self.chunks:                          # un lote 1.1.0 puede llegar sin fragmentos: `_origen`
                self._fragmento(self.chunks[cid], self.ambito_id)

    def _fragmento(self, ch: SourceChunk, ambito_id: str) -> None:
        nivel, cid = self._nivel_fragmento(ch.chunk_id), ch.chunk_id
        d = self.b.nodo(M.DOCUMENTO, ch.document_id)
        version = dict(source_hash=ch.source_hash, revision=ch.document_revision, fragmentos_total=ch.chunk_count,
                       ruta=ch.source_ref.vault_path, titulo=ch.source_ref.title, mime=ch.source_ref.mime_type)
        if d is None:
            self.cx.crear_elemento(M.DOCUMENTO, ch.document_id, ElementoRef(tipo=T.documento, id=ch.document_id),
                                   ambito_id, nivel, [nivel], **version, con_oculto=False,
                                   personal=self._personal(cid) or None)
            self.nacidos.add(ch.document_id)
        else:
            self._version(ch, d, version, self._nivel_documento(cid))
        contexto = combinar_restrictivo(nivel, *[r.visibilidad for r in ch.visual_regions if r.visibilidad])
        if self.b.nodo(M.FRAGMENTO, cid) is None:
            h, personal = self._herencia(cid), self._personal(cid)
            self.cx.crear_elemento(M.FRAGMENTO, cid, ElementoRef(tipo=T.fragmento, id=cid), ambito_id, nivel, self._origenes(cid, nivel),
                                   revision_documento=ch.document_revision, inicio=ch.char_start, fin=ch.char_end,
                                   nivel_contexto=contexto.value, document_id=ch.document_id, source_hash=ch.source_hash,
                                   secuencia=ch.sequence, session_id=ch.session_id, session_order=ch.session_order,
                                   privacidad=ch.privacy.value, confirmado=False, texto_huella=huella_de(ch),
                                   personal=personal or None, nivel_declarado=self._declarado_aparte(cid, nivel))
            if (texto := texto_de(ch)) is not None:
                self.b.crear(M.TEXTO, cid, document_id=ch.document_id, **texto)
            if h:
                self.b.cambiar(M.FRAGMENTO, cid, **h.marcas(), **self.cx.cierre(M.FRAGMENTO))
            if h.con_aviso:
                self.cx.por_decidir(cid)
        else:
            r = self.cx.restringir(M.FRAGMENTO, cid, [nivel])
            if ch.document_revision > (r.get("revision_documento") or 0):      # el mismo id en una versión posterior
                self.b.cambiar(M.FRAGMENTO, cid, revision_documento=ch.document_revision, confirmado=False)
            self.b.cambiar(M.FRAGMENTO, cid, privacidad=mas_reservada(r.get("privacidad"), ch.privacy).value, nivel_contexto=combinar_restrictivo(N(r["nivel_contexto"]), contexto).value)

    def _version(self, ch: SourceChunk, d: dict, version: dict, nivel: N) -> None:
        """Una versión nueva sustituye a la publicada salvo que sea MÁS restrictiva: entonces cuenta como una
        fuente posterior. Lo que ya se veía sigue igual, hay aviso, y solo una persona reclasifica el documento."""
        doc, ultima = ch.document_id, d.get("ultima_revision", d["revision"])
        if ch.document_revision > ultima:
            nueva = self.nivel_version.get(doc, nivel)
            if comparar_restriccion(nueva, N(d["nivel"])) in ("menor", "igual"):
                self.versiones_nuevas.add(doc)
                self.b.cambiar(M.DOCUMENTO, doc, **version, **SIN_VERSION_APARTE, en_revision=None)
            else:
                self.b.cambiar(M.DOCUMENTO, doc, ultima_revision=ch.document_revision, ultimo_hash=ch.source_hash,
                               ultimo_nivel=nueva.value, ultima_version=volcar(version), en_revision=None)
                self.cx.avisar(M.DOCUMENTO, doc, nueva)
        elif ch.document_revision == d["revision"]:
            # El documento se reclasifica con un fragmento ya publicado; otro fragmento de la misma versión, llegado
            # después, no lo oculta. En la versión que trae este lote cuentan todos sus fragmentos.
            # Su ruta solo cambia por la orden de renombrado: un lote atrasado traería la antigua.
            self.b.cambiar(M.DOCUMENTO, doc, **{**version, "ruta": d.get("ruta") or version["ruta"]})
            if doc in self.nacidos or self.b.nodo(M.FRAGMENTO, ch.chunk_id) is not None:
                self.cx.restringir(M.DOCUMENTO, doc, [nivel])
            elif doc not in self.versiones_nuevas:
                self.cx.avisar(M.DOCUMENTO, doc, nivel)

    def _origen(self, e: Evidence) -> None:
        """Toda cita publicada tiene su fragmento y su documento, también la de un fragmento de contexto o
        la de un lote 1.1.0 sin fragmentos (entonces, sin clasificar y con lo único que consta: la cita)."""
        if self.b.nodo(M.FRAGMENTO, e.chunk_id) is not None:
            return
        ch = self.chunks.get(e.chunk_id)
        if ch is not None:
            self._fragmento(ch, ch.ambito.ambito_id if ch.ambito else self.ambito_id)
            return
        nivel = N.pendiente_clasificacion
        if self.b.nodo(M.DOCUMENTO, e.document_id) is None:
            self.cx.crear_elemento(M.DOCUMENTO, e.document_id, ElementoRef(tipo=T.documento, id=e.document_id), self.ambito_id,
                                   nivel, [nivel], source_hash=e.source_hash, revision=0, con_oculto=False)
        self.cx.crear_elemento(M.FRAGMENTO, e.chunk_id, ElementoRef(tipo=T.fragmento, id=e.chunk_id), self.ambito_id, nivel,
                               [nivel], nivel_contexto=nivel.value, document_id=e.document_id, source_hash=e.source_hash,
                               confirmado=False)

    @staticmethod
    def _clave_cita(e: Evidence) -> str:
        return M.huella("cita", e.chunk_id, str(e.char_start), str(e.char_end), e.region_id, e.quote)

    def _id_cita(self, e: Evidence) -> str:
        if e.evidence_id not in self.id_evidencia:
            ya = self.b.buscar(M.EVIDENCIA, "clave_cita", [self._clave_cita(e)])
            # Un id repetido con OTRA cita es otra evidencia: nunca se cuelga de la publicada con ese id.
            libre = self.b.nodo(M.EVIDENCIA, e.evidence_id) is None
            self.id_evidencia[e.evidence_id] = ya[0]["id"] if ya else e.evidence_id if libre else \
                derive_id("evd", self.cx.vault, self._clave_cita(e))
        return self.id_evidencia[e.evidence_id]

    def _evidencias(self, ids: Iterable[str]) -> list[str]:
        """Publica las evidencias que se usan y devuelve sus ids publicados."""
        res = []
        for i in ids:
            e = self.evs[i]
            nivel, ident = self._nivel_evidencia(i), self._id_cita(e)
            ch = self.chunks.get(e.chunk_id)
            privacidad, region = mas_reservada(ch.privacy if ch else None), self._de_su_region(e)
            nueva = self.b.nodo(M.EVIDENCIA, ident) is None
            if nueva:
                h = self._herencia_cita(e)
                self._origen(e)
                self.cx.crear_elemento(
                    M.EVIDENCIA, ident, ElementoRef(tipo=T.evidencia, id=ident), self.ambito_id, nivel, self._origenes(e.chunk_id, nivel),
                    clave_cita=self._clave_cita(e), document_id=e.document_id, source_hash=e.source_hash, chunk_id=e.chunk_id,
                    cita=e.quote, cita_huella=huella_de_cita(e.document_id, e.quote),
                    inicio=e.char_start, fin=e.char_end, pagina=e.page, region_id=e.region_id,
                    caja=volcar(e.bbox) if e.bbox else None, anclada=e.anchor_verified, privacidad=privacidad.value,
                    nivel_declarado=self._declarado_aparte(e.chunk_id, nivel))
                self.b.cambiar(M.EVIDENCIA, ident, **({**h.marcas(), **self.cx.cierre(M.EVIDENCIA)} if h else {"ya_visible": h.ya_visible or None}))
                self.citas_nuevas.add(ident)
            antes = self.b.nodo(M.EVIDENCIA, ident)["nivel"]
            if region is not None and not expreso(r := self.b.nodo(M.EVIDENCIA, ident)):
                self.cx.recordar_propio(M.EVIDENCIA, ident, region)
                if heredado(r):                              # aunque lo que heredó fuera menos que esto
                    self.cx.restringir(M.EVIDENCIA, ident, [region], aunque_humano=True)
            if not nueva:
                if self.cx.restringir(M.EVIDENCIA, ident, [nivel])["nivel"] != antes:
                    self.citas_nuevas.add(ident)
                self.b.cambiar(M.EVIDENCIA, ident, privacidad=mas_reservada(
                    self.b.nodo(M.EVIDENCIA, ident).get("privacidad"), privacidad).value)
            res.append(ident)
        return sorted(set(res))

    def _avisar_de_lo_que_se_tapa(self) -> None:
        """Una cita que se leía llega ahora en un fragmento cerrado por lo que alguien ocultó: deja de leerse sin que nadie la ocultara, y solo
        vuelve si alguien lo abre. También si es lo ocultado, letra a letra: por eso solo, nadie tendría que mirarlo (`ocultacion`). No
        hace falta avisar si se sigue leyendo en otro fragmento de esta versión."""
        for i in sorted(self.citas_nuevas):
            e = self.b.nodo(M.EVIDENCIA, i)
            f = self.b.nodo(M.FRAGMENTO, e["chunk_id"])                                                # type: ignore[index]
            if not heredado(f) or (s := self._seguimiento(f["id"])) is None or f["id"] in (            # type: ignore[index,arg-type]
                    esperan := self.cx.en_espera_de(e["document_id"])):                                # type: ignore[index]
                continue
            declarado = self._nivel_declarado(e["chunk_id"])                                           # type: ignore[index]

            def abierta(x: dict, declarado: N = declarado) -> bool:
                return not restringe(N(x["nivel"]), declarado)

            def se_lee(x: dict) -> bool:
                return abierta(x) and not cerrado_por_alguien(self.b.nodo(M.FRAGMENTO, x["chunk_id"]))  # type: ignore[arg-type]
            ahora = [x for x in self.b.buscar(M.EVIDENCIA, "cita_huella", [huella_de_cita(e["document_id"], e["cita"])])   # type: ignore[index]
                     if self.b.nodo(M.FRAGMENTO, x["chunk_id"]).get("revision_documento") == s.revision]     # type: ignore[union-attr]
            antes = s.ultimas(e["cita"])                                                               # type: ignore[index]
            if any(se_lee(x) or (abierta(x) and x["chunk_id"] in esperan) for x in antes) and not any(map(se_lee, ahora)):
                self.cx.por_decidir(f["id"])                                                           # type: ignore[index]

    # ------------------------------------------------------------- entidades, nombres y descripciones
    def _entidades(self) -> None:
        for e in self.lote.entities:
            if not es_publicable(e.decision):
                continue
            motivo = self._bloqueo([e.entity_id])
            limpias = [i for i in e.evidence_ids if self.evs[i].chunk_id not in self.contaminados]
            if motivo is None and len(limpias) < len(e.evidence_ids) and not self._pruebas_del_nombre(e, limpias):
                motivo = self._contaminada(e.evidence_ids)   # su nombre solo consta en lo no comprobado
            if motivo:
                r = self.b.nodo(M.ENTIDAD, self.cx.resolver(e.entity_id))
                if r is not None and r["estado"] == "retractada" and r["ambito_id"] == self.ambito_id:
                    self._espera(M.ENTIDAD, r["id"], e.evidence_ids, r.get("evidencias") or [])
                self.bloqueadas.setdefault(e.entity_id, motivo)
                self.retener(e.entity_id, motivo, e.evidence_ids)
                continue
            self._entidad(e, limpias)

    def _espera(self, etiqueta: str, ident: str, citas: Iterable[str], ya: Iterable[str]) -> None:
        """Una persona lo había retirado o corregido cuando llegó esta fuente: no se publica, pero queda anotada para
        que, si se deshace la corrección, quede como habría quedado sin ella (`reclasificacion.reproyectar`)."""
        docs = {self.evs[i].document_id for i in citas if self._id_cita(self.evs[i]) not in set(ya)}
        antes = self.b.nodo(etiqueta, ident).get("en_espera") or []
        if docs - set(antes):
            self.b.cambiar(etiqueta, ident, en_espera=sorted({*antes, *docs}))

    def _pruebas_del_nombre(self, e: Entity, evidencias: list[str]) -> list[str]:
        """Evidencias cuya cita contiene el nombre preferido."""
        buscado = normalizar_texto(e.preferred_label)
        return [i for i in evidencias if buscado and buscado in normalizar_texto(self.evs[i].quote)]

    def _entidad(self, e: Entity, evidencias: list[str]) -> None:
        niveles = self._niveles(evidencias) or [N.pendiente_clasificacion]
        ident = self.cx.resolver(e.entity_id)
        ids = self._evidencias(evidencias)
        absorbida = self.b.nodo(M.ENTIDAD, e.entity_id) if ident != e.entity_id else None
        if absorbida is not None:
            # La cita es de la absorbida: anotarla en la superviviente delataría la fusión y no se podría deshacer.
            if absorbida["ambito_id"] == self.ambito_id:
                self.b.cambiar(M.ENTIDAD, e.entity_id, evidencias=sorted({*(absorbida.get("evidencias") or []), *ids}))
        elif resolucion.publicado(self.b, M.ENTIDAD, ident) is None:  # nueva, o se fue con un documento reclasificado
            nivel, origenes, origen = self._con_restriccion(mas_permisivo(niveles), niveles, e.restriccion_propuesta)
            self.cx.crear_elemento(M.ENTIDAD, ident, ElementoRef(tipo=T.entidad, id=ident), self.ambito_id, nivel, origenes,
                                   propio=self._propio(e.restriccion_propuesta), origen=origen,
                                   tipo_codigo=e.entity_type.code, tipo_es=e.entity_type.label_es,
                                   tipo_apoyos=[" ".join(ids)], es_evento=e.is_event, evidencias=ids, decision=volcar(e.decision),
                                   lote_id=self.lote.batch_id)
            self.nacidas.add((M.ENTIDAD, ident))
            self.n.entidades_nuevas += 1
        else:
            # Una entidad ya publicada no cambia de nivel por citas nuevas: ni se abre ni se oculta (caso H).
            self._abrible(M.ENTIDAD, ident, mas_permisivo(niveles), ids, self.b.nodo(M.ENTIDAD, ident).get("evidencias") or [])
            # Un lote de una partida no modifica el registro de una entidad de un ámbito superior.
            r = self.b.nodo(M.ENTIDAD, ident)
            nuevas = sorted({*(r.get("evidencias") or []), *ids})
            if r["ambito_id"] == self.ambito_id and nuevas != (r.get("evidencias") or []):
                self.b.cambiar(M.ENTIDAD, ident, evidencias=nuevas)
                self.n.entidades_actualizadas.add(ident)
            if r["ambito_id"] == self.ambito_id and r["tipo_codigo"] == e.entity_type.code and ids and not r.get("tipo_humano"):
                apoyos = r.get("tipo_apoyos") or []          # otra fuente dice lo mismo: basta con ver una de las dos
                if not any(set(a.split()) <= set(ids) for a in apoyos):
                    self.b.cambiar(M.ENTIDAD, ident, tipo_apoyos=sorted({*apoyos, " ".join(ids)}))
        pruebas = self._pruebas_del_nombre(e, evidencias)
        nivel = mas_permisivo(self._niveles(pruebas)) if pruebas else combinar_restrictivo(*niveles)
        self._nombre(e.entity_id, T.nombre, e.preferred_label, "nombre", nivel, self._niveles(pruebas) or niveles,
                     self._evidencias(pruebas or evidencias), OrigenClasificacion.fuente, juntas=not pruebas)
        for a in e.aliases:
            suyas = [i for i in a.evidence_ids if self.evs[i].chunk_id not in self.contaminados]
            if not suyas:
                self.retener(f"{e.entity_id}#alias:{subclave_texto(a.text)}", self._contaminada(a.evidence_ids), a.evidence_ids)
                continue
            ns = self._niveles(suyas)
            nivel, origenes, origen = self._con_restriccion(mas_permisivo(ns), ns, a.restriccion_propuesta)
            self._nombre(e.entity_id, T.alias, a.text, a.kind.value, nivel, origenes, self._evidencias(suyas), origen,
                         self._propio(a.restriccion_propuesta))
        if e.description_es:
            self._descripcion(e, ident)
        self._contar(M.ENTIDAD, ident)

    def _nombre(self, entity_id: str, tipo: T, texto: str, clase: str, nivel: N, origenes: list[N], evidencias: list[str],
                origen: OrigenClasificacion, propio: N | None = None, *, juntas: bool = False) -> None:
        """Un registro por entidad DE INGESTA y ámbito: lo que una partida añade a una entidad general no pasa a sus
        hermanas, y lo que aportó una entidad absorbida sigue siendo suyo. `juntas`: ninguna de las citas lo contiene por sí sola."""
        suyos = [aporte(xs, propio, [entity_id]) for xs in ([evidencias] if juntas else [[i] for i in evidencias]) if xs]
        titular = self.cx.resolver(entity_id)
        ref = ElementoRef(tipo=tipo, id=entity_id, subclave=subclave_texto(texto))
        r = resolucion.nombre(self.b, ref, titular, self.ambito_id)
        ident = r["id"] if r is not None else id_elemento("nombre", ref, self.ambito_id)
        if r is None:
            preferido = tipo == T.nombre and not any(
                x.get("preferido") and x["ambito_id"] == self.ambito_id for x in self.b.buscar(M.NOMBRE, "titular_id", [titular]))
            self.cx.crear_elemento(M.NOMBRE, ident, ref, self.ambito_id, nivel, origenes, origen=origen, propio=propio, titular_id=titular,
                                   por_fusion=self.cx.absorbidas([entity_id]), texto=texto, clase=clase, preferido=preferido,
                                   evidencias=evidencias, aportes=sumar((), suyos))
            self.nacidas.add((M.NOMBRE, ident))
            self.n.entidades_actualizadas.add(titular)
        elif r["estado"] == "vigente":
            self._abrible(M.NOMBRE, ident, nivel, evidencias, r.get("evidencias") or [])
            nuevas, aportes = sorted({*(r.get("evidencias") or []), *evidencias}), sumar(r.get("aportes"), suyos)
            if (nuevas, aportes) != (r.get("evidencias") or [], r.get("aportes") or []):
                self.b.cambiar(M.NOMBRE, ident, evidencias=nuevas, aportes=aportes)
                self.n.entidades_actualizadas.add(titular)
        self._contar(M.NOMBRE, ident)

    def _descripcion(self, e: Entity, titular: str) -> None:
        """Texto sintetizado: lo más restrictivo de todo lo que usa. Se guardan todas, como los nombres; la misma frase con el mismo
        nivel es una, con un apoyo por cada fuente que la da. Cuál se enseña donde solo cabe una se elige al leer
        (`niveles.elegir_descripcion`), para que no dependa de cuál llegó antes."""
        usadas = e.description_evidence_ids or e.evidence_ids
        if not usadas or self._contaminada(usadas):
            self.retener(f"{e.entity_id}#descripcion", self._contaminada(usadas) or (
                C.EVIDENCIA_INSUFICIENTE.value, "la descripción no tiene evidencias"), usadas)
            return
        niveles = self._niveles(usadas)
        nivel, origenes, origen = self._con_restriccion(combinar_restrictivo(*niveles), niveles, e.restriccion_propuesta)
        ref = ElementoRef(tipo=T.descripcion, id=e.entity_id, subclave=nivel.value)
        citas = self._evidencias(usadas)
        suyo = aporte(citas, self._propio(e.restriccion_propuesta), [e.entity_id])
        ya = resolucion.descripcion(self.b, ref, titular, self.ambito_id, e.description_es, citas)       # type: ignore[arg-type]
        if ya is not None:
            ident = ya["id"]
            sumar_a(self.cx, M.DESCRIPCION, ident, [suyo])
        else:
            ident = id_elemento("descripcion", ref, self.ambito_id, e.description_es)
            self.cx.crear_elemento(M.DESCRIPCION, ident, ref, self.ambito_id, nivel, origenes, origen=origen, aportes=[suyo],
                                   por_fusion=self.cx.absorbidas([e.entity_id]), titular_id=titular, texto=e.description_es,
                                   evidencias=citas, lote_id=self.lote.batch_id)
        self.id_descripcion[e.entity_id] = ident
        self._contar(M.DESCRIPCION, ident)

    # ------------------------------------------------------------- fusiones y equivalencias
    def _fusiones(self) -> None:
        for o in self.fusiones:
            superviviente = self.cx.resolver(o.result_entity_ids[0])
            for i in o.entity_ids:
                absorbida = self.cx.resolver(i)
                if absorbida == superviviente or resolucion.publicado(self.b, M.ENTIDAD, absorbida) is None:
                    continue                                 # ya fusionada, o nunca publicada: nada que absorber
                try:
                    comprobar_fusion(self.cx, absorbida, superviviente)
                except NoAplicable as x:
                    motivo = (x.codigo, x.mensaje_es)
                    self.retener(o.op_id, motivo, o.evidence_ids)
                    for e in {*o.entity_ids, *o.result_entity_ids}:
                        self.bloqueadas.setdefault(e, motivo)
                    break
                fusionar(self.cx, absorbida, superviviente)
                self.b.cambiar(M.ENTIDAD, absorbida, fusion_documentos=sorted({self.evs[i].document_id for i in o.evidence_ids}))
                self.n.entidades_actualizadas.add(superviviente)

    def _equivalencias(self) -> None:
        for o in self.lote.identity_operations:
            if o.op in (IdentityOp.separar, IdentityOp.corregir) and es_publicable(o.decision):
                self.retener(o.op_id, (OPERACION_EN_REVISION, "separar o corregir una identidad publicada lo decide una "
                                       "persona (apply_correction)"))
            if o.op != IdentityOp.equivalencia or not es_publicable(o.decision):
                continue
            motivo = self._bloqueo(o.entity_ids) or self._contaminada(o.evidence_ids) or next(
                (m for i in o.entity_ids if (m := self.cx.disponible(i, self.cadena))), None)
            a, b = (self.cx.resolver(i) for i in o.entity_ids)
            if motivo:
                self.retener(o.op_id, motivo, o.evidence_ids)
                continue
            ns = self._niveles(o.evidence_ids) or [N.pendiente_clasificacion]
            nivel, origenes, origen = self._con_restriccion(combinar_restrictivo(*ns), ns, o.restriccion_propuesta)
            ids, nota = self._evidencias(o.evidence_ids), self._nota(o)
            clave, suyo = clave_par(a, b, self.ambito_id, nota), aporte(ids, self._propio(o.restriccion_propuesta), o.entity_ids)
            if a == b:
                equivalencias.guardar_siendo_una(self.cx, o.op_id, self.ambito_id, suyo, nota, nivel, origenes, origen=origen,
                                                 motivo_es=o.reason_es, lote_id=self.lote.batch_id)
                continue
            ya = [r for r in self.b.buscar(M.EQUIVALENCIA, "clave_par", [clave]) if r["estado"] != resolucion.ANULADA]
            if not (ya and suyo in (ya[0].get("aportes") or [])) and (manda := equivalencias.la_que_manda(
                    self.cx, self.ambito_id, nota, o.entity_ids, nivel, ya[0] if ya else None)) is not None:
                ya = [manda]
                if not equivalencias.retirada(manda):        # cerrada: suma allí su apoyo, y sigue cerrada
                    sumar_a(self.cx, M.EQUIVALENCIA, manda["id"], [suyo])
                    self.id_equivalencia[o.op_id] = manda["id"]
                    continue
            if ya and ya[0]["estado"] != "vigente":           # una persona la retiró: ni reaparece ni acumula citas
                self._espera(M.EQUIVALENCIA, ya[0]["id"], o.evidence_ids, ya[0].get("evidencias") or [])
                continue
            if ya:                                           # cada fuente que lo dice es un apoyo: la ve quien ve alguno (`niveles`)
                ident = ya[0]["id"]
                if not libre(ya[0]):                         # su nivel lo decidió alguien: solo se avisa
                    self._consolidar(M.EQUIVALENCIA, ident, nivel, origenes, ids, ya[0].get("evidencias") or [])
                sumar_a(self.cx, M.EQUIVALENCIA, ident, [suyo])
            else:
                ident = o.op_id if self.b.nodo(M.EQUIVALENCIA, o.op_id) is None else derive_id("idn", self.cx.vault, clave)
                self.cx.crear_elemento(M.EQUIVALENCIA, ident, ElementoRef(tipo=T.equivalencia_identidad, id=ident),
                                       self.ambito_id, nivel, origenes, origen=origen, entidades=sorted([a, b]), aportes=[suyo], nota_de=nota,
                                       por_fusion=self.cx.absorbidas(o.entity_ids), entidades_ingesta=sorted(o.entity_ids),
                                       clave_par=clave, revision=self.cx.revision + 1, evidencias=ids, motivo_es=o.reason_es, lote_id=self.lote.batch_id)
                self.nacidas.add((M.EQUIVALENCIA, ident))
            self.id_equivalencia[o.op_id] = ident
            self._contar(M.EQUIVALENCIA, ident)

    # ------------------------------------------------------------- afirmaciones
    def _mapa(self) -> dict[str, str]:
        """Ids del lote -> ids publicados (entidades fusionadas y afirmaciones ya consolidadas)."""
        ids = {*self.entidades, *self.lote.referenced_entity_ids}
        return {**{i: r for i in ids if (r := self.cx.resolver(i)) != i}, **self.id_afirmacion}

    def _dependencias(self, c: Claim) -> Motivo | None | str:
        """None si todo lo que la afirmación cita está publicado; un motivo si algo no puede estarlo;
        "esperar" si cita una afirmación del lote aún no tratada."""
        for i in referidos_de(c):
            if i in self.bloqueadas:
                return self.bloqueadas[i]
            if i in self.retiradas:
                return self.retiradas[i]
            if i in self.lote_claims:                         # tiempo relativo a otra afirmación del lote
                if i in self.retenidos or not es_publicable(self.lote_claims[i].decision):
                    return C.EXTREMO_NO_PUBLICABLE.value, f"cita la afirmación {i}, que no se publica"
                if i not in self.id_afirmacion:
                    return "esperar"
                continue
            motivo = self.cx.disponible(i, self.cadena)
            if motivo:
                return motivo
        return None

    def _afirmaciones(self) -> None:
        self.lote_claims = {c.claim_id: c for c in self.lote.claims}
        cola = [c for c in self.lote.claims if es_publicable(c.decision)]
        while cola:
            espera = []
            for c in cola:
                motivo = self._contaminada(c.evidence_ids) or self._dependencias(c)
                if motivo == "esperar":
                    espera.append(c)
                elif motivo:
                    self.retener(c.claim_id, motivo, c.evidence_ids)
                else:
                    self._afirmacion(c)
            if len(espera) == len(cola):
                for c in espera:
                    self.retener(c.claim_id, (C.REFERENCIA_ROTA.value, "referencia temporal circular"), c.evidence_ids)
                break
            cola = espera

    def _localizar(self, c: Claim) -> tuple[resolucion.Hallazgo | None, str, Claim | None]:
        """(lo ya publicado, la clave de ingesta, el contenido actual). La clave de ingesta no resuelve fusiones: es la
        misma cada vez que llega la misma fuente. `None` como contenido: sus extremos son ya la misma entidad."""
        clave = self._canonica(c, self.id_ingesta)[1]["clave_logica"]
        try:
            canon, props = self._canonica(c, self._mapa())
        except ValidationError:
            return resolucion.afirmacion(self.b, clave), clave, None
        return resolucion.afirmacion(self.b, clave, props["clave_logica"]), clave, canon

    def _canonica(self, c: Claim, mapa: dict[str, str]) -> tuple[Claim, dict]:
        """La afirmación con esos ids y sus propiedades. Se pide varias veces y casi nunca cambia."""
        if c.claim_id not in self._sueltos:
            self._sueltos[c.claim_id] = volcar({**c.model_dump(mode="json"), "claim_id": None})
        suyos = {i: hoy for i, hoy in mapa.items() if i in self._sueltos[c.claim_id]}
        clave = c.claim_id, volcar(suyos)
        if clave not in self._canonicas:
            canon = canonica(c, suyos)
            self._canonicas[clave] = canon, props_afirmacion(canon, self.ambito_id, self._nota(c))
        return self._canonicas[clave]

    def _afirmacion(self, c: Claim) -> None:
        h, ingesta, canon = self._localizar(c)
        if canon is None and (h is None or h.vigente["estado"] == "retractada"):
            self.retener(c.claim_id, (C.RESOLUCION_INCOHERENTE.value, "tras las fusiones publicadas, sujeto y objeto son la "
                                      "misma entidad"), c.evidence_ids)
            return
        if h is not None and (h.sustituida or h.vigente["estado"] == "retractada"):
            self.n.afirmaciones_iguales += 1                  # una persona la editó o retiró: no reaparece
            self._espera(M.AFIRMACION, h.vigente["id"], c.evidence_ids,
                         [a["evidencia_id"] for a in self.b.buscar(M.APOYO, "afirmacion_id", [h.vigente["id"]])])
            self.retiradas[c.claim_id] = (CORRECCION_HUMANA, f"una persona retiró o editó la afirmación {c.claim_id}")
            return
        niveles = self._niveles(c.evidence_ids)
        nivel, origenes, origen = self._con_restriccion(combinar_restrictivo(*niveles), niveles, c.restriccion_propuesta)
        if h is not None:
            ident, primera = h.vigente["id"], h.ingesta["id"]
            if not libre(h.vigente):                          # su nivel lo decidió alguien, o lo hereda: solo se avisa
                previas = {a["evidencia_id"] for a in self.b.buscar(M.APOYO, "afirmacion_id", [ident])}
                self._consolidar(M.AFIRMACION, ident, nivel, origenes, self._evidencias(c.evidence_ids), previas)
            self.n.afirmaciones_iguales += 1
        else:
            oculto = self._herencia_afirmacion(c, nivel)
            nivel = combinar_restrictivo(nivel, *oculto.niveles)       # lo heredado no es lo que dice la fuente
            # El id canónico es el del primer lote que la publicó; si ese id ya es de otra afirmación
            # (p. ej. la misma cita procesada en otra partida), uno determinista derivado de la clave.
            clave = props_afirmacion(canon, self.ambito_id, self._nota(c))["clave_logica"]
            ident = primera = c.claim_id if self.b.nodo(M.AFIRMACION, c.claim_id) is None else \
                derive_id("clm", self.cx.vault, clave, str(self.cx.revision + 1))
            canon = canon.model_copy(update={"claim_id": ident})
            props = props_afirmacion(canon, self.ambito_id, self._nota(c))
            self.cx.crear_elemento(M.AFIRMACION, ident, ElementoRef(tipo=T.afirmacion, id=ident), self.ambito_id, nivel,
                                   origenes, origen=origen,
                                   por_fusion=self.cx.absorbidas(referidos_de(c)), **props,
                                   clave_logica_version=VERSION_CLAVE_LOGICA,
                                   instrucciones_version=self.lote.engine.instructions_version, claves_anteriores=[],
                                   decidida_por=c.decision.decided_by.value, auto_aceptada=c.decision.auto_accepted,
                                   corregida=False, lote_id=self.lote.batch_id, revision=self.cx.revision + 1)
            if oculto:
                self.b.cambiar(M.AFIRMACION, ident, **oculto.marcas())
                self.cx.avisar(M.AFIRMACION, ident, combinar_restrictivo(*niveles), self._evidencias(c.evidence_ids))
            self.nacidas.add((M.AFIRMACION, ident))
            enlazar_precision(self.b, ident)
            self.n.afirmaciones_nuevas += 1
        self.id_afirmacion[c.claim_id], self.id_ingesta[c.claim_id] = ident, primera
        self.citas_de[c.claim_id] = self._evidencias(c.evidence_ids)
        cruda = canonica(c, {**self.id_ingesta, c.claim_id: primera})
        self.aporte_de[c.claim_id] = aporte(self.citas_de[c.claim_id], self._propio(c.restriccion_propuesta), referidos_de(cruda))
        if resolucion.afirmacion(self.b, ingesta) is None:    # llegó por su clave actual: que se la encuentre por esta
            resolucion.recordar(self.b, ingesta, primera, volcar(cruda), self.ambito_id, self.cx.revision + 1,
                                nota=self._nota(c))
        if self._apoyos(ident, primera, c, cruda) and h is not None:       # cada fuente la sostiene por su lado (`niveles`)
            for i in dict.fromkeys((ident, primera)):         # y la que esa fuente decía, si hoy es parte de otra
                asentar(self.cx, M.AFIRMACION, i, tambien_cerrar=True)
            self._avisar_de_sus_apoyos(primera)
        if h is None:                                        # alguien lo cerró o lo retiró cuando se decía de otra que era la misma
            fundidas.poner(self.cx, M.AFIRMACION, ident, ESCRITOR)
            if self.b.nodo(M.AFIRMACION, ident)["estado"] == "retractada":                            # type: ignore[index]
                self.retiradas[c.claim_id] = (CORRECCION_HUMANA, f"una persona retiró o editó la afirmación {c.claim_id}")
        self._contar(M.AFIRMACION, ident)

    def _avisar_de_sus_apoyos(self, ident: str) -> None:
        """Los que tienen otro nivel que ella: los mismos avisos lleguen en el orden en que lleguen. `ident`: la que dice su fuente; en
        aquella a la que alguien la unió se avisaría dos veces de lo mismo, y al deshacer la fusión el aviso quedaría en la otra."""
        r = self.b.nodo(M.AFIRMACION, ident)
        if not libre(r):                                                                              # type: ignore[arg-type]
            return
        for a in self.b.buscar(M.AVISO, "elemento_clave", [r["elemento_clave"]]):                     # type: ignore[index]
            if (a["clase"], a["estado"]) == ("nivel", "pendiente") and a["nivel_publicado"] != r["nivel"]:      # type: ignore[index]
                self.b.cambiar(M.AVISO, a["id"], estado="resuelto")
        for a in apoyos_de(self.cx, r):                                                               # type: ignore[arg-type]
            if self.b.nodo(M.APOYO, a.registro)["afirmacion_origen_id"] == ident:                      # type: ignore[index,arg-type]
                self.cx.avisar(M.AFIRMACION, ident, a.nivel, a.citas)

    def _apoyos(self, ident: str, primera: str, c: Claim, cruda: Claim) -> bool:
        """Un apoyo por evidencia, con la afirmación del lote completa (§4.3.1), su contenido con los ids de ingesta
        (`contenido_ingesta`: permite deshacer una fusión), el identitario actual con las palabras de su fuente (`contenido`, que
        sigue a fusiones, separaciones y ediciones: permite migrar claves) y lo que sostiene (`aportes`). ¿Cambia alguno?"""
        publicadas, r = self._evidencias(c.evidence_ids), self.b.nodo(M.AFIRMACION, ident)
        suyo = self.aporte_de[c.claim_id]
        existentes, cambia, contenido = self.b.buscar(M.APOYO, "afirmacion_id", [ident]), False, None
        for i in publicadas:
            if ya := [a for a in existentes if a["evidencia_id"] == i]:
                if not any(sumar(a.get("aportes"), [suyo]) == a.get("aportes") for a in ya):
                    a = next((a for a in ya if a["afirmacion_origen_id"] == primera), ya[0])
                    self.b.cambiar(M.APOYO, a["id"], aportes=sumar(a.get("aportes"), [suyo]))
                    cambia = True
                continue
            if contenido is None:                            # si acaba de nacer con esta, ya son las suyas
                contenido = con_sus_palabras(self.cx, r, cruda) if existentes else r["contenido"]     # type: ignore[arg-type,index]
            cambia = True
            e, apoyo = self.b.nodo(M.EVIDENCIA, i), M.huella("apoyo", ident, i)
            if self.b.nodo(M.APOYO, apoyo) is not None:       # ese apoyo pasó a otra afirmación al deshacer o migrar
                apoyo = M.huella("apoyo", ident, i, str(self.cx.revision + 1))
            self.b.crear(M.APOYO, apoyo, afirmacion_id=ident, afirmacion_origen_id=primera,
                         evidencia_id=i, document_id=e["document_id"], source_hash=e["source_hash"],
                         evidencias_conjuntas=publicadas, anclada=e["anclada"],
                         sustenta=c.decision.support.verdict == SupportVerdict.sustenta, afirmacion_lote=volcar(c),
                         contenido=contenido, contenido_ingesta=volcar(cruda), aportes=[suyo],
                         afirmacion_lote_id=c.claim_id, instrucciones_version=self.lote.engine.instructions_version,
                         lote_id=self.lote.batch_id, revision=self.cx.revision + 1, registrado_en=self.cx.instante)
        for doc in sorted({self.b.nodo(M.EVIDENCIA, i)["document_id"] for i in publicadas}):
            anotar_quien_la_dice(self.cx, ident, doc)
        r = self.b.nodo(M.AFIRMACION, ident)
        if r["estado"] == "reemplazada" and self._sostenida(ident):
            self.b.cambiar(M.AFIRMACION, ident, estado="vigente", motivo_estado=None)
        return cambia

    def _pendientes_de_revision(self) -> None:
        """Lo publicado que esta versión del documento trae pendiente de revisión: hasta que se decida, la versión
        anterior lo sigue sosteniendo (`identidad.reemplazar`)."""
        vistas: dict[str, dict[str, bool]] = {}               # documento -> afirmación publicada -> pendiente
        for c in self.lote.claims:
            h = self._localizar(c)[0]
            pendiente = c.decision.status == ClaimStatus.sustentado and not es_publicable(c.decision)
            for doc in {self.evs[i].document_id for i in c.evidence_ids} if h else ():
                v = vistas.setdefault(doc, {})
                v[h.vigente["id"]] = v.get(h.vigente["id"], False) or pendiente
        for doc, v in vistas.items():
            d = self.b.nodo(M.DOCUMENTO, doc)
            if d is not None:
                nuevas = ({*(d.get("en_revision") or [])} - set(v)) | {i for i, p in v.items() if p}
                if nuevas != {*(d.get("en_revision") or [])}:
                    self.decididas[doc] = en_revision(self.b, d)
                    self.b.cambiar(M.DOCUMENTO, doc, en_revision=sorted(nuevas) or None)

    # ------------------------------------------------------------- eventos y contradicciones
    def _eventos(self) -> None:
        for ev in self.lote.events:
            if es_publicable(ev.decision):
                self._evento(ev)

    def _evento(self, ev: Event) -> None:
        def falta(i: str) -> Motivo | None:
            if i in self.bloqueadas:
                return self.bloqueadas[i]
            if i in self.retiradas:
                return self.retiradas[i]
            if i in self.lote_claims:
                return None if i in self.id_afirmacion else (C.EXTREMO_NO_PUBLICABLE.value, f"cita {i}, que no se publica")
            return self.cx.disponible(i, self.cadena)

        necesarios = [ev.event_id, *([ev.place_entity_id] if ev.place_entity_id else []), *ids_referidos(None, (), ev.time)]
        motivo = self._contaminada(ev.evidence_ids) or next((m for i in necesarios if (m := falta(i))), None)
        clave = f"{ev.event_id}#evento"
        if motivo:
            self.retener(clave, motivo, ev.evidence_ids)
            return
        ns = self._niveles(ev.evidence_ids) or [N.pendiente_clasificacion]
        nivel, origenes, origen = self._con_restriccion(combinar_restrictivo(*ns), ns, ev.restriccion_propuesta)
        ids, r = self._evidencias(ev.evidence_ids), resolucion.evento(self.b, ev.event_id)
        ident = r["id"] if r is not None else ev.event_id
        lugar, tiempo = ev.place_entity_id, ev.time.model_dump(mode="json") if ev.time else None
        if tiempo:
            tiempo = sustituir_ids(tiempo, self.id_ingesta)
        clasificacion = dict(nivel=nivel, origenes=origenes, origen=origen, propio=self._propio(ev.restriccion_propuesta))
        suyo = aporte(ids, clasificacion["propio"], [ev.event_id])
        if r is None:
            r = self._crear_evento(ident, ev, None, None, ids, clasificacion, suyo)
        elif r["ambito_id"] == self.ambito_id and r["estado"] == "vigente":
            self._sostener_evento(r, suyo, ids, clasificacion)
        if r["estado"] == "vigente":                         # cada uno por su lado: que haya fecha puede decirlo solo una de sus fuentes
            if lugar:
                self._detalle_evento(r, ev, "lugar", lugar, None, ids, clasificacion)
            if tiempo:
                self._detalle_evento(r, ev, "tiempo", None, tiempo, ids, clasificacion)
        for p in ev.participants:
            motivo = falta(p.entity_id) or falta(p.claim_id)
            if motivo:
                self.retener(f"{clave}/{p.entity_id}", motivo)
                continue
            # Se ve si se ve su afirmación tal como la dice alguna de las fuentes que la colocan en el evento (`niveles.lo_dicho`).
            que, suyas = self.id_afirmacion[p.claim_id], self.citas_de[p.claim_id]
            suyo = dicho([self.aporte_de[p.claim_id]], p.role.label_es)
            ya = resolucion.participacion(self.b, ident, p.entity_id, p.role.code, que)
            if ya is not None:
                self.b.cambiar(M.PARTICIPACION, ya["id"], evidencias=sorted({*ya["evidencias"], *suyas}),
                               dicho_por=sorted({*(ya.get("dicho_por") or []), suyo}))
            else:
                pid = M.huella("participacion", ident, p.entity_id, p.role.code, que, str(self.cx.revision + 1))
                self.b.crear(M.PARTICIPACION, pid, evento_id=ident, entidad_id=self.cx.resolver(p.entity_id),
                             entidad_ingesta=p.entity_id, rol_codigo=p.role.code, rol_es=p.role.label_es,
                             afirmacion_id=que, lote_id=self.lote.batch_id, afirmacion_lote_id=p.claim_id, evidencias=suyas, dicho_por=[suyo],
                             ambito_id=self.ambito_id, revision=self.cx.revision + 1)
        self._contar(M.EVENTO, ident)

    def _crear_evento(self, ident: str, ev: Event, lugar: str | None, tiempo: dict | None, ids: list[str],
                      clasificacion: dict, suyo: str, detalle_de: str | None = None) -> dict:
        ingesta = {"entidad": ev.event_id, "lugar": lugar, "tiempo": tiempo}
        self.cx.crear_elemento(M.EVENTO, ident, ElementoRef(tipo=T.evento, id=ident), self.ambito_id,
                               clasificacion["nivel"], clasificacion["origenes"], origen=clasificacion["origen"], aportes=[suyo],
                               por_fusion=self.cx.absorbidas([ev.event_id, lugar, *ids_de_tiempo(tiempo)]),
                               **proyeccion_evento(self.cx, ingesta), ingesta=volcar(ingesta), detalle_de=detalle_de, evidencias=ids,
                               lote_id=self.lote.batch_id, revision=self.cx.revision + 1)
        self.nacidas.add((M.EVENTO, ident))
        r = self.b.nodo(M.EVENTO, ident)
        fundidas.avisar(self.cx, [r])                         # type: ignore[list-item]
        return r                                              # type: ignore[return-value]

    def _sostener_evento(self, r: dict, suyo: str, ids: list[str], clasificacion: dict) -> bool:
        """Otra fuente que lo dice: un apoyo más. ¿Lo es, o ya estaba?"""
        if suyo in (r.get("aportes") or []):
            return False
        if not libre(r):                                     # su nivel lo decidió alguien: solo se avisa
            self._consolidar(M.EVENTO, r["id"], clasificacion["nivel"], clasificacion["origenes"], ids, r.get("evidencias") or [])
        sumar_a(self.cx, M.EVENTO, r["id"], [suyo])
        return True

    def _detalle_evento(self, base: dict, ev: Event, campo: str, lugar: str | None, tiempo: dict | None, ids: list[str],
                        clasificacion: dict) -> None:
        """El lugar o la fecha de un acontecimiento: siempre un registro aparte, con las fuentes que lo dicen y con sus palabras. Que
        otra diga otra cosa no impide publicarlo, porque a quien no la ve se le notaría: se avisa a quien ve las dos."""
        ingesta = {"entidad": ev.event_id, "lugar": lugar, "tiempo": tiempo}
        hoy, suyo = proyeccion_evento(self.cx, ingesta), aporte(
            ids, clasificacion["propio"], [ev.event_id, *([lugar] if lugar else ids_de_tiempo(tiempo))])
        aqui = [e for e in self.b.buscar(M.EVENTO, "entidad_id", [base["entidad_id"]])
                if (e.get("detalle_de"), e["ambito_id"]) == (base["id"], self.ambito_id) and e["estado"] != resolucion.ANULADA]
        ya = next((e for e in aqui if e["ingesta"] == volcar(ingesta)), None) or next(
            (e for e in aqui if set(ids) <= set(e["evidencias"]) and all(e.get(k) == hoy[k] for k in ("lugar_id", "tiempo"))), None)
        if ya is None:
            ident = derive_id("ent", self.cx.vault, "detalle", base["id"], campo, volcar(ingesta), self.ambito_id)
            ya = self._crear_evento(ident, ev, lugar, tiempo, ids, clasificacion, suyo, detalle_de=base["id"])
        elif ya["estado"] != "vigente" or not self._sostener_evento(ya, suyo, ids, clasificacion):
            return
        avisar_de_las_otras(self.cx, self.b.nodo(M.EVENTO, ya["id"]))                                   # type: ignore[arg-type]

    def _contradicciones(self) -> None:
        for ct in self.lote.contradictions:
            de = {self.id_afirmacion[i]: i for i in sorted(set(ct.claim_ids)) if i in self.id_afirmacion}
            ids, clase = sorted(de), ct.kind.value
            if len(ids) < 2 or len(ids) < len(set(ct.claim_ids)):
                continue                                      # sin todas sus afirmaciones publicadas no hay nada que contraponer
            suyas = {x for i in de.values() for x in self.citas_de[i]}
            ya = resolucion.contradiccion(self.b, clase, ids)
            if ya is not None:                               # en el orden de las suyas, que hoy pueden ser parte de otras
                hoy = [resolucion.seguir(self.b, self.b.nodo(M.AFIRMACION, i))["id"] for i in ya["afirmaciones"]]      # type: ignore[arg-type]
                suyo = dicho((self.aporte_de[de[i]] for i in hoy), ct.note_es)
                self.b.cambiar(M.CONTRADICCION, ya["id"], evidencias=sorted({*ya["evidencias"], *suyas}),
                               dicho_por=sorted({*(ya.get("dicho_por") or []), suyo}))
                continue
            ident = derive_id("ctr", self.cx.vault, clase, *ids)
            if self.b.nodo(M.CONTRADICCION, ident) is not None:      # la de antes de una corrección, ya con otras afirmaciones
                ident = derive_id("ctr", self.cx.vault, clase, *ids, str(self.cx.revision + 1))
            self.b.crear(M.CONTRADICCION, ident, clase=clase, nota_es=ct.note_es, afirmaciones=ids, ambito_id=self.ambito_id,
                         lote_id=self.lote.batch_id, evidencias=sorted(suyas),
                         dicho_por=[dicho((self.aporte_de[de[i]] for i in ids), ct.note_es)])

    # ------------------------------------------------------------- versiones documentales
    def _confirmar_fragmentos(self) -> None:
        for cid in self.lote.chunk_ids_processed:
            if cid not in self.no_confirmados and self.b.nodo(M.FRAGMENTO, cid) is not None:
                self.b.cambiar(M.FRAGMENTO, cid, confirmado=True)

    def _sostenida(self, afirmacion_id: str) -> bool:
        return sostenida(self.b, self.b.buscar(M.APOYO, "afirmacion_id", [afirmacion_id]))

    def _reemplazar_versiones(self) -> None:
        self._confirmar_fragmentos()
        self._pendientes_de_revision()
        for doc in sorted({self.chunks[c].document_id for c in self.lote.chunk_ids_processed if c in self.chunks}):
            self.n.afirmaciones_reemplazadas += self.repaso.cerrar(doc, self.decididas.get(doc, ()))

    # ------------------------------------------------------------- propuestas de revelación
    def _propuestas(self) -> None:
        """Una propuesta se registra una vez: una reingesta no la repite, no la reabre ni cambia su sesión."""
        self.propuestas_pendientes = 0
        for p in self.lote.revelaciones_propuestas:
            if self.b.nodo(M.PROPUESTA, p.proposal_id) is None:
                if self._contaminada(p.evidence_ids):
                    self.retener(p.proposal_id, self._contaminada(p.evidence_ids), p.evidence_ids)
                    continue
                self._registrar_propuesta(p)
                efecto = evaluar_propuesta(self.cx, p.proposal_id)
                self.n.revelaciones += efecto.aplicadas
                self.n.concesiones += efecto.concesiones
            if self.b.nodo(M.PROPUESTA, p.proposal_id)["estado"] == "pendiente":
                self.propuestas_pendientes += 1

    def _registrar_propuesta(self, p: RevelacionPropuesta) -> None:
        elementos, publicados, registros = [], True, None
        for e in p.elementos:
            if e.tipo in (T.afirmacion, T.atributo, T.relacion):
                publicado = self.id_afirmacion.get(e.id)
                nuevo = ElementoRef(tipo=T.afirmacion, id=publicado or e.id)
            elif e.tipo == T.equivalencia_identidad:
                publicado = self.id_equivalencia.get(e.id)
                nuevo = ElementoRef(tipo=e.tipo, id=publicado or e.id)
            elif e.tipo == T.evidencia:
                publicado = self.id_evidencia.get(e.id)
                nuevo = ElementoRef(tipo=e.tipo, id=publicado or e.id)
            elif e.tipo in (T.entidad, T.nombre, T.alias, T.descripcion, T.evento):
                publicado = None if e.id in self.bloqueadas else self.cx.resolver(e.id)
                nuevo = ElementoRef(tipo=e.tipo, id=publicado or e.id, subclave=e.subclave)
                r = None
                if publicado and e.tipo in (T.nombre, T.alias):
                    r = resolucion.nombre(self.b, e, publicado, self.ambito_id)
                elif publicado and e.tipo == T.descripcion:
                    r = self.b.nodo(M.DESCRIPCION, self.id_descripcion.get(e.id))
                    registros = [*(registros or []), *([r["id"]] if r is not None else [])]
                elif publicado and e.tipo == T.evento:
                    r = resolucion.evento(self.b, e.id)
                nuevo = ref_de(r) if r is not None else nuevo
            else:
                publicado, nuevo = None, e
            publicados = publicados and publicado is not None
            if nuevo not in elementos:
                elementos.append(nuevo)
        d = p.destinatario
        resuelto = d.tipo == DestinoPropuesto.participantes_sesion or bool(d.entity_id or d.grupo_id)
        destino = self.cx.resolver(d.entity_id) if d.entity_id else d.grupo_id
        if d.entity_id in self.bloqueadas:
            resuelto, destino = False, None
        en_sesion = any(self.evs[i].anchor_verified and self.evs[i].chunk_id in self.chunks and
                        self.chunks[self.evs[i].chunk_id].session_id == p.session_id for i in p.evidence_ids)
        self.b.crear(M.PROPUESTA, p.proposal_id, ambito_id=self.ambito_id, elementos=[volcar(e) for e in elementos], registros=registros,
                     elementos_publicados=publicados, destinatario_tipo=d.tipo.value, destinatario_id=destino,
                     destinatario_texto=d.texto, destinatario_resuelto=resuelto, session_id=p.session_id,
                     session_order=p.session_order, comunicacion=p.comunicacion.value,
                     evidencias=self._evidencias(p.evidence_ids), decision=volcar(p.decision),
                     evidencia_anclada_en_sesion=bool(p.session_id) and en_sesion, estado="pendiente",
                     lote_id=self.lote.batch_id, registrado_en=self.cx.instante)

    # ------------------------------------------------------------- recibo
    def _recibo(self) -> PublicationReceipt:
        lote, n = self.lote, self.n
        decisiones: list[Decision] = [
            *(x.decision for x in [*lote.entities, *lote.claims, *lote.events]),
            *(o.decision for o in lote.identity_operations
              if o.op in (IdentityOp.fusionar, IdentityOp.separar, IdentityOp.equivalencia))]
        rechazos = [self.retenidos[i] for i in sorted(self.retenidos)]
        return recibo(
            self.cx, lote.batch_id, PublicationState.parcial if rechazos else PublicationState.publicado, rechazos,
            entities_created=n.entidades_nuevas,
            entities_updated=len({i for i in n.entidades_actualizadas if not self._creada_ahora(i)}),
            claims_written=n.afirmaciones_nuevas, claims_unchanged=n.afirmaciones_iguales,
            claims_superseded=n.afirmaciones_reemplazadas,
            objects_pending_review=sum(d.status == ClaimStatus.sustentado and not es_publicable(d) for d in decisiones),
            objects_not_published=sum(d.status != ClaimStatus.sustentado for d in decisiones),
            confirmed_chunk_ids=[c for c in lote.chunk_ids_processed if c not in self.no_confirmados],
            revelaciones_aplicadas=n.revelaciones, revelaciones_pendientes=self.propuestas_pendientes,
            concesiones_creadas=n.concesiones, objetos_en_cuarentena=len(n.en_cuarentena))

    def _creada_ahora(self, ident: str) -> bool:
        r = self.b.nodo(M.ENTIDAD, ident)
        return r is not None and r.get("lote_id") == self.lote.batch_id and r["registrado_en"] == self.cx.instante


def recibo(cx: Contexto, objeto: str, estado: PublicationState, rechazos: list[Rejection], **cuenta) -> PublicationReceipt:
    base = dict(entities_created=0, entities_updated=0, claims_written=0, claims_unchanged=0, claims_superseded=0,
                objects_pending_review=0, objects_not_published=0)
    return PublicationReceipt(schema_version=CONTRACT_VERSION, batch_id=objeto, vault_id=cx.vault, state=estado,
                              receipt_id=derive_id("rcp", cx.vault, objeto, str(cx.revision)), rejected=rechazos,
                              graph_revision=cx.revision, published_at=cx.ahora, **{**base, **cuenta})


def rechazado(cx: Contexto, objeto: str, rechazos: list[Rejection]) -> PublicationReceipt:
    return recibo(cx, objeto, PublicationState.rechazado, rechazos)
