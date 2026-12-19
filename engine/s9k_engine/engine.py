"""`KnowledgeEngine.process` — coordinación del motor integrado (especificación §2, §2.2 y §8).

Por fragmento: Stanza (menciones y cadenas) -> LangExtract pasada E (entidades
y alias) -> LangExtract pasada R (afirmaciones, eventos y reglas). Un fragmento
solo cuenta como procesado si sus dos pasadas terminaron bien; si una falla
(respuesta cortada, JSON roto, error del proveedor, contexto excedido) va a
`chunk_ids_failed` con su incidencia y no aporta nada al lote.

Con todo el lote: identidad (candidatos de B + verificación de pares), mapeo a
DTO, verificación de soporte agrupada por fragmento, deduplicación semántica,
contradicciones, métricas y `validar_lote`. Ids, métricas y estados los
calcula el código, nunca el modelo.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import metadata
from typing import Sequence

from s9k_contrato.comun import Etiqueta, Issue, ModelRef, PrivacyClass, Severidad, Usage
from s9k_contrato.conocimiento import (
    Alias, AliasKind, Attribution, BatchMetrics, BatchOutcome, Claim, ClaimStatus, Contradiction,
    ContradictionKind, DecidedBy, Decision, Entity, EngineInfo, Event, Evidence, IdentityOperation,
    IdentityOp, IdentityState, KnowledgeBatch, LibraryRef, Mention, MentionKind, Participant,
    Polarity, ResolutionState, SupportCheck, SupportMethod, SupportVerdict, es_predicado_generico,
    es_publicable)
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import derive_id, vault_de
from s9k_contrato.motor import EngineContext, EntityCandidate, EntityProfile
from s9k_contrato.publicacion import clave_logica_afirmacion
from s9k_contrato.validacion import validar_lote
from s9k_contrato.version import CONTRACT_VERSION

from . import claims as cl
from .anchoring import AsignadorApariciones, a_documento, cita_verificada, pagina_de
from .identity import EnlaceAlias, Grupo, Veredicto, construir_grupos, decidir, es_nominal, normalizar
from .langextract_adapter import (VERSION_INSTRUCCIONES, MotivoFallo, PuenteProveedor, RegistroLlamadas,
                                  atributo, ejecutar_pasada)
from .stanza_adapter import AnalizadorStanza, MentionCandidate, ResultadoStanza, tipo_ner
from .verification import Elemento, verificar

SIN_CLASIFICAR = Etiqueta(code="sin_clasificar", label_es="sin clasificar")
_ORDEN_PRIVACIDAD = [PrivacyClass.publico, PrivacyClass.privado, PrivacyClass.reservado]
_REINTENTABLES = {MotivoFallo.respuesta_truncada, MotivoFallo.error_proveedor, MotivoFallo.contexto_excedido,
                  MotivoFallo.salida_vacia}
_MENSAJES = {
    "respuesta_truncada": "La respuesta del modelo se cortó por longitud; el fragmento no se da por procesado.",
    "error_proveedor": "El proveedor generativo devolvió un error; el fragmento no se da por procesado.",
    "salida_vacia": "El modelo devolvió una salida vacía; el fragmento no se da por procesado.",
    "json_invalido": "La respuesta del modelo no es JSON válido; el fragmento no se da por procesado.",
    "contexto_excedido": "La petición no cabe en el contexto configurado; no se trunca: hay que subdividir el fragmento.",
    "plazo_agotado": "Plazo agotado: los fragmentos restantes quedan pendientes para una continuación.",
    "fragmento_visual_no_soportado": "Fragmento sin texto: el motor textual no interpreta imágenes.",
    "stanza_no_disponible": "El análisis lingüístico (Stanza) no está disponible; el fragmento no se da por procesado.",
    "fragmento_de_otra_boveda": "Fragmento de otra bóveda: rechazado.",
    "candidato_de_otra_boveda": "La búsqueda devolvió un candidato de otra bóveda; se ha descartado.",
    "busqueda_no_disponible": "La búsqueda de candidatos falló; las entidades nuevas no se publican sin descartar duplicados.",
    "verificador_no_disponible": "No hay verificador: lo extraído queda como candidato no comprobado.",
    "verificacion_incompleta": "La verificación se cortó o falló: lo afectado queda no comprobado.",
    "verificacion_error_proveedor": "La verificación falló en el proveedor: lo afectado queda no comprobado.",
    "verificacion_json_invalido": "La respuesta de verificación no es JSON válido: lo afectado queda no comprobado.",
    "verificacion_respuesta_incompleta": "La verificación no respondió a todos los elementos: los ausentes quedan no comprobados.",
    "degradacion_linguistica": "Análisis lingüístico degradado en este fragmento (véase el detalle).",
    "salvaguarda_contrato": "El lote violaba el contrato; se han retirado todas las aceptaciones.",
}


@dataclass
class ConfiguracionMotor:
    dir_modelos_stanza: str | None = None
    max_char_buffer: int | None = None       # None: el fragmento de B entero, sin subdivisión de LangExtract
    limite_candidatos: int = 10
    margen_plazo_s: float = 5.0
    hilos: int | None = None
    correferencia: bool = True               # sin el modelo autorizado se degrada y se registra


def _version(paquete: str) -> str:
    try:
        return metadata.version(paquete)
    except metadata.PackageNotFoundError:
        return "no_instalada"


def _decision(status: ClaimStatus, motivo: str, texto: str, veredicto: str | None, modelo: str | None,
              auto: bool) -> Decision:
    if veredicto in (None, SupportVerdict.no_comprobado.value):
        soporte = SupportCheck(method=SupportMethod.no_comprobado, verdict=SupportVerdict.no_comprobado)
    else:
        soporte = SupportCheck(method=SupportMethod.modelo, verdict=SupportVerdict(veredicto), model=modelo)
    return Decision(status=status, reason_code=motivo, reason_es=texto, auto_accepted=auto, support=soporte)


_ESTADO = {"sustenta": ClaimStatus.sustentado, "parcial": ClaimStatus.incierto,
           "no_sustenta": ClaimStatus.rechazado}
_TEXTO_ESTADO = {"sustenta": "La evidencia sostiene la proposición completa (verificación focalizada).",
                 "parcial": "La evidencia sostiene solo una parte de la proposición.",
                 "no_sustenta": "La evidencia no sostiene la proposición."}


def _por_veredicto(v: str | None, modelo: str | None, bloqueo: str | None = None) -> Decision:
    if bloqueo:
        return _decision(ClaimStatus.candidato, bloqueo, f"No publicable: {bloqueo.replace('_', ' ')}.", None, None, False)
    if v in _ESTADO:
        return _decision(_ESTADO[v], f"verificacion_{v}", _TEXTO_ESTADO[v], v, modelo, False)
    return _decision(ClaimStatus.candidato, "no_comprobado", "Sin verificación de soporte: queda como candidato.",
                     None, None, False)


class MotorIntegrado:
    """Motor de DO-12: Stanza + LangExtract (+ Sentence Transformers en la búsqueda de B)."""

    name = "s9k-motor-integrado"
    version = "0.1.0"

    def __init__(self, config: ConfiguracionMotor | None = None, analizador=None):
        self.config = config or ConfiguracionMotor()
        if analizador is None and self.config.dir_modelos_stanza:
            analizador = AnalizadorStanza(self.config.dir_modelos_stanza, self.config.hilos,
                                          self.config.correferencia)
        self.analizador = analizador

    # ------------------------------------------------------------------ API
    def process(self, chunks: Sequence[SourceChunk], context: EngineContext) -> KnowledgeBatch:
        return _Ejecucion(self, list(chunks), context).ejecutar()


class _Ejecucion:
    def __init__(self, motor: MotorIntegrado, chunks: list[SourceChunk], ctx: EngineContext):
        self.m, self.ctx, self.vault = motor, ctx, ctx.vault_id
        self.chunks = sorted(chunks, key=lambda c: (c.document_id, c.sequence))
        self.por_id = {c.chunk_id: c for c in self.chunks}
        self.t0 = time.monotonic()
        self.reg = RegistroLlamadas()
        self.uso_ver = Usage()
        self.menciones: dict[tuple, MentionCandidate] = {}
        self.cadenas: dict[str, list[tuple]] = {}
        self.alias: list[EnlaceAlias] = []
        self.borradores: list[cl.Borrador] = []
        self.frases: dict[str, list[tuple[int, int]]] = {}
        self.procesados: list[str] = []
        self.pendientes: list[str] = []
        self.fallidos: list[str] = []
        self.issues: dict[str, Issue] = {}
        self.descartes: Counter = Counter()
        self.evidencias: dict[str, Evidence] = {}
        self.modelos: dict[tuple, ModelRef] = {}
        self.modelo_ver: str | None = None

    # ------------------------------------------------------------ utilidades
    def restante(self) -> float:
        return self.ctx.deadline_seconds - (time.monotonic() - self.t0)

    def incidencia(self, code: str, sev: Severidad, chunk: SourceChunk | None = None, detalle: str = "",
                   retryable: bool = False) -> None:
        cid = chunk.chunk_id if chunk else None
        iid = derive_id("iss", self.vault, self.ctx.run_id, code, cid or "", detalle)
        if iid in self.issues:
            return
        msg = _MENSAJES.get(code, code.replace("_", " ")) + (f" ({detalle})" if detalle else "")
        self.issues[iid] = Issue(issue_id=iid, code=code, severity=sev, message_es=msg, chunk_id=cid,
                                 document_id=chunk.document_id if chunk else None, retryable=retryable)

    def evidencia(self, chunk: SourceChunk, ini: int, fin: int) -> str:
        di, df = a_documento(chunk, ini, fin)
        eid = derive_id("evd", self.vault, chunk.chunk_id, str(di), str(df))
        if eid not in self.evidencias:
            cita = chunk.text[ini:fin]
            self.evidencias[eid] = Evidence(
                evidence_id=eid, document_id=chunk.document_id, source_hash=chunk.source_hash,
                chunk_id=chunk.chunk_id, quote=cita, char_start=di, char_end=df,
                page=pagina_de(chunk, ini), anchor_verified=cita_verificada(chunk, di, df, cita))
        return eid

    def frase_de(self, m: MentionCandidate) -> tuple[int, int]:
        for a, b in self.frases.get(m.chunk_id, []):
            if a <= m.inicio and m.fin <= b:
                return a, b
        return m.inicio, m.fin

    # ------------------------------------------------------------ fragmentos
    def ejecutar(self) -> KnowledgeBatch:
        agotado = False
        for ch in self.chunks:
            if agotado or self.restante() <= self.m.config.margen_plazo_s:
                if not agotado:
                    self.incidencia("plazo_agotado", Severidad.aviso, retryable=True)
                agotado = True
                self.pendientes.append(ch.chunk_id)
                continue
            self.fragmento(ch)
        return self.consolidar()

    def fallar(self, ch: SourceChunk, code: str, detalle: str = "", retryable: bool = False) -> None:
        self.fallidos.append(ch.chunk_id)
        self.incidencia(code, Severidad.error, ch, detalle, retryable)

    def fragmento(self, ch: SourceChunk) -> None:
        if ch.vault_id != self.vault:
            self.fallar(ch, "fragmento_de_otra_boveda")
            return
        if not ch.text:
            self.fallar(ch, "fragmento_visual_no_soportado")
            return
        if self.m.analizador is None:
            self.fallar(ch, "stanza_no_disponible", retryable=True)
            return
        try:
            st: ResultadoStanza = self.m.analizador.analizar(ch)
        except Exception as e:  # modelo ausente, memoria…: incidencia, nunca éxito fingido
            self.fallar(ch, "stanza_no_disponible", type(e).__name__, retryable=True)
            return
        for d in sorted(set(st.degradaciones)):
            self.incidencia("degradacion_linguistica", Severidad.aviso, ch, d)

        locales: dict[tuple, MentionCandidate] = {m.clave: m for m in st.menciones}
        pron = {(m.inicio, m.fin) for m in st.menciones if m.pronominal}

        def registrar(origen: str, ini: int, fin: int, **kw) -> tuple:
            clave = (ch.chunk_id, ini, fin)
            m = locales.get(clave)
            if m is None:
                m = MentionCandidate(ch.chunk_id, ini, fin, ch.text[ini:fin], set(), pronominal=(ini, fin) in pron)
                locales[clave] = m
            m.origen.add(origen)
            for k, v in kw.items():
                if v:
                    setattr(m, k, v)
            return clave

        puente = PuenteProveedor(self.ctx.providers.generation, ch.privacy,
                                 max_context_tokens=self.ctx.settings.max_context_tokens,
                                 max_output_tokens=self.ctx.settings.max_output_tokens, registro=self.reg)
        nombres_st = sorted({m.texto for m in st.menciones if not m.pronominal})[:60]
        ctx_e = ("Menciones detectadas por el análisis lingüístico (pueden faltar otras): " + "; ".join(nombres_st)) \
            if nombres_st else None
        pe = ejecutar_pasada("E", ch.text, puente, contexto=ctx_e, max_char_buffer=self.m.config.max_char_buffer)
        if not pe.ok:
            self.fallar(ch, pe.fallo.value, "pasada E", pe.fallo in _REINTENTABLES)
            return
        asig_e, alias_ch = AsignadorApariciones(ch.text), []
        for ex in pe.extracciones:
            a = asig_e.anclar(ex.extraction_text, ex.char_interval.start_pos if ex.char_interval else None)
            if not a.verificado:
                self.descartes[f"anclaje_{a.estado.value}"] += 1
                continue
            if ex.extraction_class == "entidad":
                registrar("le_entidad", a.inicio, a.fin, tipo_le=atributo(ex, "tipo_es"))
            elif ex.extraction_class == "alias":
                nom, ali = atributo(ex, "nombre"), atributo(ex, "alias")
                an = cl.anclar_dentro(ch.text, nom or "", a.inicio, a.fin) if nom else None
                aa = cl.anclar_dentro(ch.text, ali or "", a.inicio, a.fin) if ali else None
                if not (an and aa and an.verificado and aa.verificado) or (an.inicio, an.fin) == (aa.inicio, aa.fin):
                    self.descartes["alias_no_localizado"] += 1
                    continue
                kn = registrar("le_entidad", an.inicio, an.fin)
                ka = registrar("le_alias", aa.inicio, aa.fin)
                alias_ch.append(EnlaceAlias(kn, ka, ali, atributo(ex, "tipo_alias") or "alias",
                                            (ch.chunk_id, a.inicio, a.fin)))
            else:
                self.descartes["clase_no_esperada_e"] += 1

        nombres_ctx = sorted({m.texto for m in locales.values() if es_nominal(m)})[:80]
        ctx_r = ("Entidades del fragmento (referencias locales, no hechos): " + "; ".join(nombres_ctx)) \
            if nombres_ctx else None
        pr = ejecutar_pasada("R", ch.text, puente, contexto=ctx_r, max_char_buffer=self.m.config.max_char_buffer)
        if not pr.ok:
            self.fallar(ch, pr.fallo.value, "pasada R", pr.fallo in _REINTENTABLES)
            return
        asig_r, borr = AsignadorApariciones(ch.text), []
        for ex in pr.extracciones:
            if ex.extraction_class not in ("afirmacion", "regla", "evento"):
                self.descartes["clase_no_esperada_r"] += 1
                continue
            a = asig_r.anclar(ex.extraction_text, ex.char_interval.start_pos if ex.char_interval else None)
            if not a.verificado:
                self.descartes[f"anclaje_{a.estado.value}"] += 1
                continue
            b = cl.preparar(ex, ch.chunk_id, ch.text, a.inicio, a.fin,
                            lambda i, f: registrar("le_extremo", i, f))
            if b.motivo:
                self.descartes[b.motivo] += 1
                continue
            borr.append(b)

        # Fragmento completo: se incorpora todo de una vez.
        self.menciones.update(locales)
        for c in st.cadenas:
            self.cadenas[c.clave] = list(c.menciones)
        self.alias += alias_ch
        self.borradores += borr
        self.frases[ch.chunk_id] = st.frases
        self.procesados.append(ch.chunk_id)

    # ------------------------------------------------------------ identidad
    def tipo_grupo(self, g: Grupo) -> Etiqueta:
        for m in g.nominales:
            e = cl.etiqueta(m.tipo_le)
            if e:
                return e
        for m in g.nominales:
            if m.tipo_ner:
                t = tipo_ner(m.tipo_ner)
                if t:
                    return t
        return SIN_CLASIFICAR

    def privacidad(self, chunk_ids) -> PrivacyClass:
        ps = [self.por_id[c].privacy for c in chunk_ids if c in self.por_id] or [PrivacyClass.reservado]
        return max(ps, key=_ORDEN_PRIVACIDAD.index)

    def citas_grupo(self, g: Grupo, n: int = 2) -> list[str]:
        out = []
        for m in g.nominales[:n]:
            a, b = self.frase_de(m)
            out.append(self.por_id[m.chunk_id].text[a:b])
        return out

    def identidad(self):
        grupos, descartadas = construir_grupos(list(self.menciones.values()), self.cadenas, self.alias)
        if descartadas:
            self.descartes["cadena_incompatible"] += descartadas
        nominales = [g for g in grupos if g.ancla is not None]
        tipos = {g.clave: self.tipo_grupo(g) for g in nominales}
        candidatos: dict[str, list[EntityCandidate]] = {}
        busqueda_ok = True
        lk = self.ctx.lookup
        for g in nominales:
            chs = {m.chunk_id for m in g.menciones}
            perfil = EntityProfile(
                name=g.nombre, entity_type=tipos[g.clave] if tipos[g.clave] != SIN_CLASIFICAR else None,
                aliases=sorted({m.texto for m in g.nominales if m.texto != g.nombre})[:20],
                context=self.citas_grupo(g, 3), language=self.por_id[g.ancla.chunk_id].language,
                privacy=self.privacidad(chs))
            try:
                if hasattr(lk, "find_contextual"):
                    cands = lk.find_contextual(self.vault, perfil, self.m.config.limite_candidatos)
                else:
                    cands = lk.find(self.vault, [g.nombre, *perfil.aliases], self.m.config.limite_candidatos)
            except Exception as e:
                busqueda_ok = False
                self.incidencia("busqueda_no_disponible", Severidad.error, detalle=type(e).__name__, retryable=True)
                cands = []
            propios = []
            for c in cands:
                if vault_de(c.entity_id) != self.vault:
                    self.incidencia("candidato_de_otra_boveda", Severidad.error)
                    continue
                c = c.model_copy(update={"evidences": [e for e in c.evidences if vault_de(e.evidence_id) == self.vault]})
                propios.append(c)
            candidatos[g.clave] = propios

        # Pares a verificar: publicados con evidencia, y del lote con nombre o alias común.
        elementos, mapa_pub, mapa_lote = [], {}, {}
        for g in nominales:
            for c in candidatos[g.clave]:
                if not c.evidences:
                    continue   # sin evidencia verificable no se confirma por esta vía
                i = f"p{len(elementos)}"
                mapa_pub[i] = (g.clave, c.entity_id)
                elementos.append(Elemento(i, f"«{g.nombre}» (este documento) y «{c.preferred_label}» "
                                             f"({c.entity_type.label_es}, ya publicada)",
                                          self.citas_grupo(g), [e.quote for e in c.evidences[:3]]))
        pares_lote = []
        for i, a in enumerate(nominales):
            for b in nominales[i + 1:]:
                if a.nombres() & b.nombres():
                    pares_lote.append((a.clave, b.clave))
                    j = f"l{len(elementos)}"
                    mapa_lote[j] = (a.clave, b.clave)
                    elementos.append(Elemento(j, f"«{a.nombre}» y «{b.nombre}»", self.citas_grupo(a),
                                              self.citas_grupo(b)))
        ver = self.verificar(elementos, self.privacidad(self.procesados), identidad=True)
        vpub = {mapa_pub[i]: v for i, v in ver.items() if i in mapa_pub}
        vlote = {}
        for i, v in ver.items():
            if i in mapa_lote:
                a, b = mapa_lote[i]
                vlote[(a, b)] = vlote[(b, a)] = v
        res = decidir(nominales, tipos, candidatos, vpub, vlote, pares_lote)
        return grupos, tipos, res, busqueda_ok

    def verificar(self, elementos, privacidad, identidad=False) -> dict[str, str]:
        if not elementos:
            return {}
        verificador = self.ctx.providers.verification if self.ctx.settings.verification_enabled else None
        if self.restante() <= self.m.config.margen_plazo_s:
            self.incidencia("plazo_agotado", Severidad.aviso, detalle="verificación", retryable=True)
            return {}
        r = verificar(elementos, verificador, privacidad, identidad=identidad,
                      max_tokens=self.ctx.settings.max_output_tokens)
        for k, v in r.uso.model_dump().items():
            setattr(self.uso_ver, k, getattr(self.uso_ver, k) + v)
        for code in r.incidencias:
            self.incidencia(code, Severidad.aviso)
        if r.modelo:
            self.modelo_ver = r.modelo
        return r.veredictos

    # ------------------------------------------------------------ consolidación
    def consolidar(self) -> KnowledgeBatch:
        grupos, tipos, res, busqueda_ok = self.identidad()
        entidad_de: dict[tuple, str | None] = {}       # mención -> entidad (None = no resuelta/ambigua)
        mencion_dto: dict[tuple, dict] = {}
        entidades: dict[str, dict] = {}                 # entity_id -> datos
        referenciadas: set[str] = set()
        ops: list[IdentityOperation] = []
        vistos: set[str] = set()
        enlazadas = 0
        for g in grupos:
            r = res.get(g.clave)
            if r is None:                               # grupo sin nombre (solo pronombres o descripciones)
                for m in g.menciones:
                    entidad_de[m.clave] = None
                    mencion_dto[m.clave] = {"resolution": ResolutionState.no_resuelta}
                continue
            if g.clave in vistos:
                continue
            miembros = [g, *[x.grupo for k, x in res.items() if k in r.union_con]]
            vistos.update(x.clave for x in miembros)
            menciones = sorted((m for x in miembros for m in x.menciones), key=lambda m: (m.chunk_id, m.inicio))
            if r.ambigua and len(r.candidatas) >= 2:
                for m in menciones:
                    entidad_de[m.clave] = None
                    mencion_dto[m.clave] = {"resolution": ResolutionState.ambigua,
                                            "candidate_entity_ids": r.candidatas}
                    referenciadas.update(r.candidatas)
                self.descartes[r.motivo] += 1
                continue
            ancla = min((x.ancla for x in miembros), key=lambda m: (m.chunk_id, m.inicio))
            ch = self.por_id[ancla.chunk_id]
            a, b = self.frase_de(ancla)
            ev = self.evidencia(ch, a, b)
            if r.publicada:
                eid = r.publicada
                referenciadas.add(eid)
                enlazadas += 1
                ops.append(dict(op=IdentityOp.vincular_mencion, entity_ids=[eid], ev=[ev], chunk=ch.chunk_id,
                                menciones=[m.clave for m in menciones]))
            else:
                da, db = a_documento(ch, ancla.inicio, ancla.fin)
                eid = derive_id("ent", self.vault, "ancla", ch.document_id, str(da), str(db))
                alias = []
                for x in miembros:
                    for al in x.alias:
                        if normalizar(al.texto_alias) == normalizar(ancla.texto):
                            continue
                        try:
                            kind = AliasKind(al.tipo_alias)
                        except ValueError:
                            kind = AliasKind.alias
                        ce = self.por_id[al.evidencia[0]]
                        alias.append(Alias(text=al.texto_alias, kind=kind,
                                           evidence_ids=[self.evidencia(ce, al.evidencia[1], al.evidencia[2])]))
                bloqueo = None
                if r.pendiente:
                    bloqueo = r.motivo or "identidad_no_verificada"
                elif not busqueda_ok:
                    bloqueo = "busqueda_no_disponible"
                entidades[eid] = dict(nombre=ancla.texto, tipo=tipos[g.clave], ev=[ev], alias=alias,
                                      chunk=ch.chunk_id, bloqueo=bloqueo, menciones=[],
                                      candidatas=r.candidatas, grupo=g)
            for m in menciones:
                entidad_de[m.clave] = eid
                mencion_dto[m.clave] = {"resolution": ResolutionState.resuelta, "entity_id": eid,
                                        "candidate_entity_ids": [c for c in r.candidatas if c != eid]}
                if eid in entidades:
                    entidades[eid]["menciones"].append(m.clave)
            referenciadas.update(r.candidatas)

        # ---- afirmaciones, reglas y eventos
        def extremo(e: cl.Extremo | None) -> str | None | bool:
            if e is None:
                return None
            ids = {entidad_de.get(k) for k in e.claves}
            if len(ids) != 1 or None in ids:
                return False
            return next(iter(ids))

        borr_claims: list[tuple[cl.Borrador, dict]] = []
        borr_eventos: list[tuple[cl.Borrador, dict]] = []
        for b in self.borradores:
            ch = self.por_id[b.chunk_id]
            ev = self.evidencia(ch, b.inicio, b.fin)
            if b.clase == "evento":
                datos = self.preparar_evento(b, ch, ev, extremo)
                if datos:
                    borr_eventos.append((b, datos))
                continue
            datos = self.preparar_claim(b, ch, ev, extremo)
            if datos:
                borr_claims.append((b, datos))

        # ---- verificación agrupada por fragmento
        elementos_por_chunk: dict[str, list[Elemento]] = {}
        clave_elem: dict[str, tuple[str, object]] = {}

        def pedir(chunk_id: str, tipo: str, ref, texto: str, citas: list[str]) -> None:
            i = f"{tipo}{len(clave_elem)}"
            clave_elem[i] = (tipo, ref)
            elementos_por_chunk.setdefault(chunk_id, []).append(Elemento(i, texto, citas))

        for eid, d in entidades.items():
            if not d["bloqueo"]:
                alias_txt = "".join(f"; también llamada «{a.text}»" for a in d["alias"])
                citas = [self.evidencias[x].quote for x in d["ev"]] + \
                        [self.evidencias[x].quote for a in d["alias"] for x in a.evidence_ids]
                pedir(d["chunk"], "e", eid, f"«{d['nombre']}» es {d['tipo'].label_es}{alias_txt}", citas)
        for b, d in borr_claims:
            if not d["bloqueo"]:
                pedir(b.chunk_id, "c", id(d), d["texto"], [b.cita])
        for b, d in borr_eventos:
            if not d["bloqueo"]:
                pedir(b.chunk_id, "v", id(d), d["texto"], [b.cita])
        veredictos: dict[str, str] = {}
        for chunk_id, elems in elementos_por_chunk.items():
            veredictos.update(self.verificar(elems, self.por_id[chunk_id].privacy))
        por_ref = {(t, r): veredictos.get(i) for i, (t, r) in clave_elem.items()}
        mv = self.modelo_ver

        # ---- entidades
        entidades_dto: list[Entity] = []
        for eid, d in entidades.items():
            dec = _por_veredicto(por_ref.get(("e", eid)), mv, d["bloqueo"])
            if d["bloqueo"] and d["bloqueo"] != "busqueda_no_disponible":
                dec = _decision(ClaimStatus.incierto, d["bloqueo"],
                                "Hay candidatas con el mismo nombre sin identidad verificada: no se publica para no duplicar.",
                                None, None, False)
            if dec.status == ClaimStatus.sustentado:
                dec = dec.model_copy(update={"auto_accepted": True})
            entidades_dto.append(Entity(
                entity_id=eid, preferred_label=d["nombre"], entity_type=d["tipo"], aliases=d["alias"],
                mention_ids=[self.id_mencion(k) for k in d["menciones"]], evidence_ids=d["ev"],
                identity_state=IdentityState.provisional, decision=dec))
        publicables = {e.entity_id for e in entidades_dto if es_publicable(e.decision)} | referenciadas

        # ---- eventos (antes que las afirmaciones: sus entidades también son extremos)
        eventos_dto, claims_dto = [], []
        for b, d in borr_eventos:
            dec = _por_veredicto(por_ref.get(("v", id(d))), mv, d["bloqueo"])
            ok = dec.status == ClaimStatus.sustentado and all(x in publicables for x in d["extremos"])
            dec_auto = dec.model_copy(update={"auto_accepted": ok})
            entidades_dto.append(Entity(
                entity_id=d["event_id"], preferred_label=b.cita, entity_type=d["tipo"], is_event=True,
                evidence_ids=[d["ev"]], identity_state=IdentityState.provisional,
                decision=dec.model_copy(update={"auto_accepted": dec.status == ClaimStatus.sustentado})))
            if dec.status == ClaimStatus.sustentado:
                publicables.add(d["event_id"])
            for c in d["claims"]:
                claims_dto.append(c.model_copy(update={"decision": dec_auto}))
            eventos_dto.append(Event(event_id=d["event_id"], participants=d["participantes"],
                                     place_entity_id=d["lugar"], time=d["tiempo"],
                                     claim_ids=[c.claim_id for c in d["claims"]], evidence_ids=[d["ev"]],
                                     decision=dec_auto))

        for b, d in borr_claims:
            dec = _por_veredicto(por_ref.get(("c", id(d))), mv, d["bloqueo"])
            ok = dec.status == ClaimStatus.sustentado and all(x in publicables for x in d["extremos"])
            claims_dto.append(Claim(**d["claim"], decision=dec.model_copy(update={"auto_accepted": ok})))

        claims_dto = self.deduplicar(claims_dto, {cid for e in eventos_dto for cid in e.claim_ids})
        contradicciones = self.contradicciones(claims_dto)

        # ---- operaciones de identidad
        ops_dto = []
        for o in ops:
            dec = _decision(ClaimStatus.sustentado, "identidad_verificada",
                            "El verificador confirmó la identidad con citas de ambos lados.", "sustenta", mv, True)
            ops_dto.append(IdentityOperation(
                op_id=derive_id("idn", self.vault, o["op"].value, o["entity_ids"][0], o["chunk"],
                                *[self.id_mencion(k) for k in o["menciones"]]),
                op=o["op"], entity_ids=o["entity_ids"], mention_ids=[self.id_mencion(k) for k in o["menciones"]],
                evidence_ids=o["ev"], reason_es="Menciones vinculadas a una entidad ya publicada tras verificar la identidad.",
                decision=dec))

        menciones_dto = [self.mencion(m, mencion_dto.get(k, {"resolution": ResolutionState.no_resuelta}))
                         for k, m in sorted(self.menciones.items())]
        usadas = {x for e in entidades_dto for x in e.evidence_ids + [y for a in e.aliases for y in a.evidence_ids]}
        usadas |= {x for c in claims_dto for x in c.evidence_ids} | {x for e in eventos_dto for x in e.evidence_ids}
        usadas |= {x for o in ops_dto for x in o.evidence_ids}
        return self.lote(menciones_dto, entidades_dto, ops_dto, claims_dto, eventos_dto,
                         [self.evidencias[x] for x in sorted(usadas)], contradicciones,
                         referenciadas, sum(1 for e in entidades_dto if not e.is_event), enlazadas)

    def id_mencion(self, clave: tuple) -> str:
        ch = self.por_id[clave[0]]
        di, df = a_documento(ch, clave[1], clave[2])
        return derive_id("men", self.vault, ch.document_id, str(ch.document_revision), str(di), str(df))

    def mencion(self, m: MentionCandidate, res: dict) -> Mention:
        ch = self.por_id[m.chunk_id]
        di, df = a_documento(ch, m.inicio, m.fin)
        if m.pronominal:
            kind = MentionKind.pronombre
        elif "le_alias" in m.origen:
            kind = MentionKind.alias
        elif m.origen <= {"coref"}:
            kind = MentionKind.descripcion
        else:
            kind = MentionKind.nombre
        tipo = cl.etiqueta(m.tipo_le) or (tipo_ner(m.tipo_ner) if m.tipo_ner else None)
        return Mention(mention_id=self.id_mencion(m.clave), chunk_id=m.chunk_id, text=m.texto,
                       char_start=di, char_end=df, kind=kind, suggested_type=tipo, **res)

    # ------------------------------------------------------------ mapeo
    def preparar_claim(self, b: cl.Borrador, ch: SourceChunk, ev: str, extremo) -> dict | None:
        ex = b.ex
        sujeto, objeto = extremo(b.sujeto), extremo(b.objeto)
        if sujeto is False or sujeto is None or objeto is False:
            self.descartes["extremo_no_resuelto"] += 1
            return None
        pred = cl.etiqueta(atributo(ex, "predicado_es"))
        if pred is None:
            self.descartes["predicado_no_castellano_o_invalido"] += 1
            return None
        if es_predicado_generico(pred.code):
            self.descartes["predicado_generico"] += 1
            return None
        if objeto is not None and objeto == sujeto:
            self.descartes["sujeto_igual_objeto"] += 1
            return None
        pol, mod, atr, _, verbo = cl.factualidad(ex)
        bloqueo = None
        valor = None
        if objeto is None:
            valor, motivo = cl.valor(ex, b.cita)
            if valor is None:
                self.descartes[motivo] += 1
                return None
            bloqueo = motivo
        t, motivo_t = cl.tiempo(ex, b.cita)
        bloqueo = bloqueo or motivo_t
        if b.clase == "regla":
            cond = atributo(ex, "condicion")
            if not cond or cond not in b.cita:
                bloqueo = bloqueo or "condicion_no_literal"
        hablante = extremo(b.hablante) if b.hablante else None
        if hablante is False:
            hablante = None
        literales = [b.sujeto.literal] + ([b.objeto.literal] if b.objeto else [])
        if cl.solo_nombres(b.cita, literales):
            bloqueo = bloqueo or "evidencia_solo_nombres"
        original = atributo(ex, "predicado_original") or pred.label_es
        claim = dict(
            claim_id=derive_id("clm", self.vault, b.chunk_id, str(b.inicio), str(b.fin), sujeto, pred.code,
                               objeto or (valor.original_text if valor else ""), pol.value, mod.value, atr.value),
            subject_id=sujeto, predicate=pred, predicate_original=original, object_entity_id=objeto,
            object_value=valor, polarity=pol, modality=mod,
            attribution=Attribution(kind=atr, speaker_entity_id=hablante, verb_es=verbo),
            valid_time=t, evidence_ids=[ev])
        obj_txt = f"«{b.objeto.literal}»" if b.objeto else f"valor «{valor.original_text}»"
        texto = (f"{'Regla: ' if b.clase == 'regla' else ''}«{b.sujeto.literal}» — {pred.label_es} — {obj_txt}; "
                 f"polaridad {pol.value}; modalidad {mod.value}; atribución {atr.value}"
                 f"{' (' + b.hablante.literal + ')' if b.hablante else ''}"
                 f"{'; condición: ' + atributo(ex, 'condicion') if b.clase == 'regla' and atributo(ex, 'condicion') else ''}"
                 f"{'; tiempo: ' + t.original_text if t and t.original_text else ''}")
        extremos = [x for x in (sujeto, objeto, hablante) if x]
        return dict(claim=claim, bloqueo=bloqueo, texto=texto, extremos=extremos)

    def preparar_evento(self, b: cl.Borrador, ch: SourceChunk, ev: str, extremo) -> dict | None:
        ex = b.ex
        pol, mod, atr, _, verbo = cl.factualidad(ex)
        tipo = cl.etiqueta(atributo(ex, "tipo_es")) or Etiqueta(code="acontecimiento", label_es="acontecimiento")
        di, df = a_documento(ch, b.inicio, b.fin)
        event_id = derive_id("ent", self.vault, "evento", ch.document_id, str(di), str(df))
        participantes, claims, extremos = [], [], []
        for rol, e in b.participantes:
            pid = extremo(e)
            if not pid:
                self.descartes["participante_no_resuelto"] += 1
                continue
            etiqueta_rol = cl.etiqueta(rol) or Etiqueta(code="participante", label_es="participante")
            pred = Etiqueta(code=f"participa_como_{etiqueta_rol.code}"[:64].rstrip("_"),
                            label_es=f"participa como {etiqueta_rol.label_es}", is_new=True)
            cid = derive_id("clm", self.vault, "participa", event_id, pid, etiqueta_rol.code)
            claims.append(Claim(claim_id=cid, subject_id=pid, predicate=pred, predicate_original=b.cita,
                                object_entity_id=event_id, polarity=pol, modality=mod,
                                attribution=Attribution(kind=atr, verb_es=verbo), evidence_ids=[ev],
                                decision=_por_veredicto(None, None)))
            participantes.append(Participant(entity_id=pid, role=etiqueta_rol, claim_id=cid))
            extremos.append(pid)
        lugar = extremo(b.lugar) if b.lugar else None
        if lugar is False:
            lugar = None
        if lugar:
            extremos.append(lugar)
        t, motivo_t = cl.tiempo(ex, b.cita)
        texto = (f"Acontecimiento ({tipo.label_es}) descrito en la cita; participantes: "
                 + ", ".join(f"«{e.literal}» como {r}" for r, e in b.participantes)
                 + (f"; lugar «{b.lugar.literal}»" if b.lugar else "")
                 + (f"; tiempo: {t.original_text}" if t and t.original_text else "")
                 + f"; polaridad {pol.value}; modalidad {mod.value}; atribución {atr.value}")
        return dict(event_id=event_id, tipo=tipo, ev=ev, participantes=participantes, claims=claims,
                    lugar=lugar, tiempo=t, extremos=extremos, texto=texto, bloqueo=motivo_t)

    def deduplicar(self, claims: list[Claim], protegidas: set[str]) -> list[Claim]:
        """Mismo contenido semántico completo = un hecho con todas sus evidencias."""
        out: dict[str, Claim] = {}
        for c in claims:
            if c.claim_id in protegidas:
                out[c.claim_id] = c
                continue
            k = clave_logica_afirmacion(c)
            if k in out:
                prev = out[k]
                evs = sorted(set(prev.evidence_ids) | set(c.evidence_ids))
                mejor = prev if _rango(prev.decision) >= _rango(c.decision) else c
                out[k] = mejor.model_copy(update={"evidence_ids": evs})
                self.descartes["duplicado_semantico"] += 1
            else:
                out[k] = c
        return list(out.values())

    def contradicciones(self, claims: list[Claim]) -> list[Contradiction]:
        """Mismo sujeto, predicado y objeto, polaridad opuesta y tiempo comparable.
        Atribuciones distintas = versiones discrepantes; cargos sucesivos no son contradicción."""
        out = []
        for i, a in enumerate(claims):
            for b in claims[i + 1:]:
                if (a.subject_id, a.predicate.code, a.object_entity_id) != (b.subject_id, b.predicate.code, b.object_entity_id):
                    continue
                if a.object_value != b.object_value or a.polarity == b.polarity or a.modality != b.modality:
                    continue
                ta = a.valid_time.original_text if a.valid_time else None
                tb = b.valid_time.original_text if b.valid_time else None
                if ta != tb:
                    continue
                misma_fuente = (a.attribution.model_dump(exclude={"verb_es"}) if a.attribution else None) == \
                               (b.attribution.model_dump(exclude={"verb_es"}) if b.attribution else None)
                kind = ContradictionKind.incompatibles if misma_fuente else ContradictionKind.versiones_discrepantes
                out.append(Contradiction(
                    contradiction_id=derive_id("ctr", self.vault, *sorted([a.claim_id, b.claim_id])),
                    claim_ids=[a.claim_id, b.claim_id], kind=kind,
                    note_es="Polaridad opuesta sobre la misma proposición" +
                            ("." if misma_fuente else ", afirmada por fuentes distintas.")))
        ids = {}
        for ct in out:
            ids.setdefault(ct.claim_ids[0], []).append(ct.claim_ids[1])
            ids.setdefault(ct.claim_ids[1], []).append(ct.claim_ids[0])
        incompatibles = {x for ct in out if ct.kind == ContradictionKind.incompatibles for x in ct.claim_ids}
        for j, c in enumerate(claims):
            if c.claim_id in ids:
                upd = {"contradicts": sorted(ids[c.claim_id])}
                if c.claim_id in incompatibles:
                    upd["decision"] = _decision(ClaimStatus.contradictorio, "contradiccion_misma_fuente",
                                                "La misma fuente afirma y niega la proposición.", None, None, False)
                claims[j] = c.model_copy(update=upd)
        return out

    # ------------------------------------------------------------ lote
    def lote(self, menciones, entidades, ops, claims, eventos, evidencias, contradicciones,
             referenciadas, nuevas, enlazadas) -> KnowledgeBatch:
        ids_chunks = [c.chunk_id for c in self.chunks]
        hechos = any(es_publicable(c.decision) for c in claims)
        if self.pendientes or self.fallidos:
            outcome = BatchOutcome.fallido if not self.procesados and not self.pendientes else BatchOutcome.parcial
        elif not self.chunks:
            outcome = BatchOutcome.fallido
        else:
            outcome = BatchOutcome.completo if hechos else BatchOutcome.completo_sin_hechos
        modelos = {}
        for r in self.reg.resultados:
            modelos[(r.model.provider_id, r.model.model)] = r.model
        if self.modelo_ver:
            modelos.setdefault(("verificacion", self.modelo_ver),
                               ModelRef(provider_id="verificacion", capability="verificacion", model=self.modelo_ver))
        info = EngineInfo(
            name=self.m.name, version=self.m.version,
            libraries=[LibraryRef(name="stanza", version=_version("stanza"), role_es="análisis lingüístico y correferencia"),
                       LibraryRef(name="langextract", version=_version("langextract"),
                                  role_es=f"extracción anclada (instrucciones {VERSION_INSTRUCCIONES})")],
            models=list(modelos.values()))
        por_estado = Counter(c.decision.status for c in claims)
        metrics = BatchMetrics(
            chunks_received=len(self.chunks), chunks_processed=len(self.procesados),
            chunks_pending=len(self.pendientes), chunks_failed=len(self.fallidos),
            usage_generation=self.reg.uso(), usage_verification=self.uso_ver,
            wall_seconds=round(time.monotonic() - self.t0, 3), mentions=len(menciones),
            entities_new=nuevas, entities_linked=enlazadas, claims_by_status=dict(por_estado),
            discarded_by_reason=dict(self.descartes))
        datos = dict(
            schema_version=CONTRACT_VERSION,
            batch_id=derive_id("bat", self.vault, self.ctx.run_id, self.ctx.job_id, *ids_chunks),
            vault_id=self.vault, run_id=self.ctx.run_id, job_id=self.ctx.job_id,
            config_snapshot_id=self.ctx.config_snapshot_id, engine=info,
            created_at=datetime.now(timezone.utc), chunk_ids_processed=self.procesados,
            chunk_ids_pending=self.pendientes, chunk_ids_failed=self.fallidos,
            referenced_entity_ids=sorted(referenciadas), mentions=menciones, entities=entidades,
            identity_operations=ops, claims=claims, events=eventos, evidences=evidencias,
            contradictions=contradicciones, metrics=metrics, outcome=outcome)
        lote = KnowledgeBatch(**datos, issues=list(self.issues.values()))
        violaciones = validar_lote(lote, self.por_id)
        if violaciones:
            # Salvaguarda: nunca se entrega un lote con aceptaciones que el contrato rechaza.
            self.incidencia("salvaguarda_contrato", Severidad.error,
                            detalle=",".join(sorted({v.code.value for v in violaciones})))
            sin = _decision(ClaimStatus.candidato, "salvaguarda_contrato",
                            "Retirada la aceptación: el lote violaba el contrato.", None, None, False)
            datos.update(
                entities=[e.model_copy(update={"decision": sin}) for e in entidades],
                claims=[c.model_copy(update={"decision": sin}) for c in claims],
                events=[e.model_copy(update={"decision": sin}) for e in eventos],
                identity_operations=[o.model_copy(update={"decision": sin}) for o in ops])
            if datos["outcome"] == BatchOutcome.completo:
                datos["outcome"] = BatchOutcome.completo_sin_hechos
            lote = KnowledgeBatch(**datos, issues=list(self.issues.values()))
            restantes = validar_lote(lote, self.por_id)
            if restantes:
                raise RuntimeError("lote inválido incluso sin aceptaciones: " +
                                   "; ".join(f"{v.code}@{v.path}" for v in restantes))
        return lote


def _rango(d: Decision) -> int:
    return (2 if es_publicable(d) else 1 if d.status == ClaimStatus.sustentado else 0)


def crear_motor(dir_modelos_stanza: str | None = None, **opciones) -> MotorIntegrado:
    """Fábrica que usa B para cargar el motor (`s9k_engine:crear_motor`).

    `dir_modelos_stanza`: directorio de recursos de Stanza ya autorizados y
    descargados por B; si no se pasa, se lee de `S9K_STANZA_DIR`. Sin él,
    cada fragmento falla con `stanza_no_disponible` (nunca éxito fingido).
    `opciones`: resto de campos de `ConfiguracionMotor`.
    """
    import os
    if dir_modelos_stanza is None:
        dir_modelos_stanza = os.environ.get("S9K_STANZA_DIR") or None
    return MotorIntegrado(ConfiguracionMotor(dir_modelos_stanza=dir_modelos_stanza, **opciones))
