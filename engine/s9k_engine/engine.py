"""`KnowledgeEngine.process` — coordinación del motor integrado (especificación §2, §2.2 y §8).

Por fragmento: Stanza (menciones y cadenas) -> una llamada de LangExtract (ER:
entidades, alias, afirmaciones, eventos y reglas). Un fragmento solo cuenta como
procesado si la llamada terminó bien; si falla
(respuesta cortada, JSON roto, error del proveedor, contexto excedido) va a
`chunk_ids_failed` con su incidencia y no aporta nada al lote.

Con todo el lote: identidad (candidatos de B + verificación de pares), mapeo a
DTO, verificación de soporte agrupada por fragmento, deduplicación semántica,
contradicciones, métricas y `validar_lote`. Ids, métricas y estados los
calcula el código, nunca el modelo.
"""
from __future__ import annotations

import copy
import re
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from importlib import metadata
from typing import Sequence

from s9k_contrato.comun import (Calificador, combinar_restrictivo, comparar_restriccion, Etiqueta, Issue, ModelRef,
                                NivelVisibilidad, PrivacyClass, Severidad, TypedValue, Usage, ValueKind)
from s9k_contrato.conocimiento import (
    Alias, AliasKind, Attribution, BatchMetrics, BatchOutcome, Claim, ClaimStatus, Contradiction,
    ContradictionKind, DecidedBy, Decision, Entity, EngineInfo, Event, Evidence, IdentityOperation,
    IdentityOp, IdentityState, KnowledgeBatch, LibraryRef, Mention, MentionKind, Participant,
    OrigenRestriccion, Polarity, ResolutionState, RestriccionPropuesta, SupportCheck, SupportMethod, SupportVerdict,
    es_predicado_generico,
    es_publicable, Modality, AttributionKind)
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz, derive_id, vault_de
from s9k_contrato.errores import CodigoError, ContratoInvalido, violacion
from s9k_contrato.motor import AlcanceConsulta, EngineContext, EntityCandidate, EntityProfile, comprobar_entrada
from s9k_contrato.publicacion import clave_logica_afirmacion
from s9k_contrato.validacion import pendientes_del_escritor, validar_lote
from s9k_contrato.version import CONTRACT_VERSION

from . import analisis as an_mod
from . import claims as cl
from .anchoring import AsignadorApariciones, EstadoAnclaje, a_documento, apariciones, cita_verificada, pagina_de, ubicacion_visual
from .identity import (LNK, PUB, _Union, Arista, Audiencia, EnlaceAlias, Grupo, Veredicto, audiencia, combinar_vistas,
                       comunes_de, construir_grupos, decidir, es_nominal, nombres_compatibles, normalizar,
                       partir_por_audiencia, sin_tratamiento, ve_vista,
                       tipos_compatibles, variante_grafica)
from .lectores import madres, nivel_de, vistas_de_lectores
from .langextract_adapter import (VERSION_INSTRUCCIONES, VERSIONES_INSTRUCCIONES, CacheRespuestas, MotivoFallo, PuenteProveedor,
                                  RegistroLlamadas, ResultadoPasada, atributo, atributo_lista, ejecutar_pasada,
                                  es_pasajera)
from . import factualidad_sintactica as fs
from .regla_sintactica import sustenta_por_regla
from .stanza_adapter import (AnalizadorStanza, MentionCandidate, ResultadoStanza, agrupar_ventanas, rss_pico_mib,
                             tipo_ner)
from .verification import Elemento, verificar

SIN_CLASIFICAR = Etiqueta(code="sin_clasificar", label_es="sin clasificar")
_ORDEN_PRIVACIDAD = [PrivacyClass.publico, PrivacyClass.privado, PrivacyClass.reservado]
_REINTENTABLES = {MotivoFallo.respuesta_truncada, MotivoFallo.error_proveedor, MotivoFallo.contexto_excedido,
                  MotivoFallo.salida_vacia, MotivoFallo.json_invalido}
#: B02.4: atributos que pueden ser una lista; en los demás, una lista de varios valores no se recorta al primero.
_LISTAS_ADMITIDAS = frozenset({"part", "participantes"})
#: Sujetos u objetos en lista de una afirmación o regla: un hecho por combinación, hasta este tope.
MAX_COMBINACIONES_LISTA = 12
#: B02.4 (revisión independiente, A1): errores de forma de UN elemento de la respuesta del modelo (tipo,
#: lista, fecha o atribución imposibles que el contrato rechaza). Se aíslan por elemento: el elemento se
#: descarta con su incidencia y el resto del fragmento y del lote sigue; nunca se pierde un lote entero.
_ERRORES_DE_ELEMENTO = (ValueError, TypeError, AttributeError, KeyError, IndexError)

_MENSAJES = {
    "elemento_malformado": "Un elemento de la respuesta del modelo no se pudo interpretar (forma o valores que el "
                           "contrato rechaza): se descarta solo ese elemento",
    "elemento_invalido_retirado": "Un objeto del lote violaba el contrato: se retira solo ese objeto",
    "candidata_fuera_de_alcance": "Candidata de B fuera del alcance del lote (otro ámbito, sin ámbito o nivel, o "
                                  "más restringida): no se vincula ni se envían sus citas",
    "extremo_ambiguo": "El modelo dio un participante o lugar que aparece más de una vez en la cita, sin saber a "
                       "cuál se refiere: el hecho sigue sin él",
    "extremo_no_localizado": "El modelo dio un participante, lugar o hablante que no está en el texto: el hecho "
                             "sigue sin él (y, sin hablante, no se publica)",
    "elementos_descartados": "Elementos que el motor no emite (motivo y número); no se pierden en silencio",
    "lista_en_campo_unico": "El modelo devolvió varios valores en un campo de valor único: el campo no se usa",
    "lista_demasiado_larga": "Demasiadas combinaciones de sujetos y objetos en lista: el hecho no se emite",
    "alias_enumeracion": "Alias del modelo que es solo una enumeración de nombres distintos: no se une ninguno",
    "alias_no_localizado": "Alias del modelo sin el nombre y el alias juntos en el texto literal: no se une",
    "hecho_sin_cita_localizada": "El modelo propuso un hecho cuya cita no se localiza de forma única en el texto "
                                 "literal del fragmento: no se publica sin evidencia.",
    "respuesta_truncada": "La respuesta del modelo se cortó por longitud; el fragmento no se da por procesado.",
    "error_proveedor": "El proveedor generativo devolvió un error; el fragmento no se da por procesado.",
    "salida_vacia": "El modelo devolvió una salida vacía; el fragmento no se da por procesado.",
    "json_invalido": "La respuesta del modelo no es JSON válido; el fragmento no se da por procesado.",
    "contexto_excedido": "La petición no cabe en el contexto configurado; no se trunca: hay que subdividir el fragmento.",
    "plazo_agotado": "Plazo agotado: los fragmentos restantes quedan pendientes para una continuación.",
    "filas_perdidas": "Filas de la extracción con JSON roto en una respuesta terminada: se publican las demás.",
    "respuesta_cortada": "INCOMPLETO: la respuesta de extracción llegó cortada también tras su reintento. El fragmento "
                         "figura como procesado y el lote puede salir «completo», pero PUEDE FALTAR CONOCIMIENTO de "
                         "este fragmento: no lo trates como extraído entero.",
    "presupuesto_agotado": "Presupuesto de inferencia agotado: lo afectado queda pendiente para una continuación.",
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
    "ventana_supera_limite": "Fragmento mayor que la ventana lingüística medida: se analiza solo, con más memoria.",
    "salvaguarda_contrato": "El lote violaba el contrato; se han retirado todas las aceptaciones.",
    "manifiesto_incompleto": "No se pudo leer el manifiesto de recursos lingüísticos.",
    "verificacion_no_ejecutada": "Una verificación necesaria no se ejecutó (error, presupuesto o plazo): el fragmento queda pendiente y reintentable, sin nada publicado.",
}


@dataclass
class ConfiguracionMotor:
    dir_modelos_stanza: str | None = None
    max_char_buffer: int | None = None       # None: el fragmento de B entero, sin subdivisión de LangExtract
    limite_candidatos: int = 10
    margen_plazo_s: float = 5.0
    #: A7 (revisión independiente): segundos de plazo que se reservan, por fragmento ya extraído, para su
    #: verificación (identidad y soporte). La extracción no empieza un fragmento más si consumiría esa reserva:
    #: mejor menos fragmentos procesados que todos extraídos y ninguno verificado.
    #: Quinta revisión: 300 s por defecto, SOLO hasta la primera medida real. Verificado nada más extraerlo un
    #: fragmento con peticiones reales (`_Ejecucion.sondear`; sexta revisión: una sonda fallida, sin peticiones o
    #: servida de la caché no vale y se sondea el siguiente), manda lo medido: `max(reserva_verificacion_minima_s,
    #: margen_reserva_medida × lo medido)`, y la reserva se cuenta solo para lo extraído que falta por verificar.
    reserva_verificacion_s: float = 300.0
    reserva_verificacion_minima_s: float = 150.0
    margen_reserva_medida: float = 1.5
    #: N4 (segunda revisión): duración estimada de la próxima extracción antes de observar ninguna en este lote
    #: (el ejecutor de medición pasa la mayor observada en los lotes anteriores del mismo presupuesto).
    extraccion_estimada_s: float = 0.0
    #: Cuarta revisión: la misma reserva en tokens cuando el presupuesto también se mide en tokens
    #: (`process(..., tokens_restantes=)`): tokens por fragmento extraído para su verificación.
    reserva_verificacion_tokens: int = 4000
    reserva_verificacion_minima_tokens: int = 2000
    hilos: int | None = None
    correferencia: bool = True               # sin el modelo autorizado se degrada y se registra
    #: Ventana lingüística máxima (caracteres) para analizar fragmentos contiguos juntos.
    #: Medido en VM110 (ronda 2): ~1800 caracteres con correferencia = pico ~5,8 GB;
    #: ~3500 = ~7,2 GB. Con 8 GB, por defecto no se agrupan fragmentos de ~2000.
    max_caracteres_ventana: int = 2000
    max_idiomas_residentes: int = 1          # Pipelines de Stanza cargados a la vez
    max_cache_stanza: int = 256              # análisis reutilizables (fragmentos) entre lotes del mismo proceso
    #: Respuestas del modelo reutilizables (ronda 4): un reintento o continuación del
    #: mismo fragmento con la misma configuración no repite llamadas ya hechas. 0 = sin caché.
    max_cache_respuestas: int = 2048
    #: Verificación por regla sintáctica (ronda 4) de las afirmaciones más simples.
    verificacion_por_regla: bool = True
    #: Instrucciones de extracción (B02.4): «er9» por defecto (referencia congelada) o «er10».
    instrucciones: str = VERSION_INSTRUCCIONES


def _version(paquete: str) -> str:
    try:
        return metadata.version(paquete)
    except metadata.PackageNotFoundError:
        return "no_instalada"


def _decision(status: ClaimStatus, motivo: str, texto: str, veredicto: str | None, modelo: str | None,
              auto: bool, metodo: SupportMethod = SupportMethod.modelo) -> Decision:
    if veredicto in (None, SupportVerdict.no_comprobado.value):
        soporte = SupportCheck(method=SupportMethod.no_comprobado, verdict=SupportVerdict.no_comprobado)
    elif metodo == SupportMethod.regla:
        soporte = SupportCheck(method=SupportMethod.regla, verdict=SupportVerdict(veredicto),
                               note_es="Sujeto, verbo y objeto de la cita en una oración principal declarativa, "
                                       "sin negación, modalidad, atribución ni tiempo (análisis de Stanza).")
    else:
        soporte = SupportCheck(method=SupportMethod.modelo, verdict=SupportVerdict(veredicto), model=modelo)
    return Decision(status=status, reason_code=motivo, reason_es=texto, auto_accepted=auto, support=soporte)


#: Veredicto interno de la verificación por regla sintáctica (nunca lo da un modelo).
REGLA = "regla:sustenta"
_ESTADO = {"sustenta": ClaimStatus.sustentado, "parcial": ClaimStatus.incierto,
           "no_sustenta": ClaimStatus.rechazado}
_TEXTO_ESTADO = {"sustenta": "La evidencia sostiene la proposición completa (verificación focalizada).",
                 "parcial": "La evidencia sostiene solo una parte de la proposición.",
                 "no_sustenta": "La evidencia no sostiene la proposición."}


def _lectura(valor) -> str:
    """A6: el verificador ve también cómo se ha leído un número (cifra, unidad y acotación), no solo el texto."""
    if valor is None or valor.number is None:
        return ""
    n = valor.number
    cifra = str(int(n)) if n == int(n) else repr(n)
    extra = "".join([f", unidad «{valor.unit}»" if valor.unit else "",
                     f", acotación {valor.comparator.value.replace('_', ' ')}" if valor.comparator else ""])
    return f" (leído como número {cifra}{extra})"


_SIN_DECIDIR = _decision(ClaimStatus.candidato, "no_comprobado", "Sin verificación de soporte: queda como candidato.",
                         None, None, False)


def _por_veredicto(v: str | None, modelo: str | None, bloqueo: str | None = None) -> Decision:
    if bloqueo:
        return _decision(ClaimStatus.candidato, bloqueo, f"No publicable: {bloqueo.replace('_', ' ')}.", None, None, False)
    if v == REGLA:
        return _decision(ClaimStatus.sustentado, "verificacion_regla_sintactica",
                         "La estructura sintáctica de la cita sostiene la proposición completa (regla determinista).",
                         "sustenta", None, False, SupportMethod.regla)
    if v in _ESTADO:
        return _decision(_ESTADO[v], f"verificacion_{v}", _TEXTO_ESTADO[v], v, modelo, False)
    return _decision(ClaimStatus.candidato, "no_comprobado", "Sin verificación de soporte: queda como candidato.",
                     None, None, False)


#: Cópulas: no son predicados útiles (el atributo debe tener nombre: profesión, cargo…).
COPULAS = frozenset({"es", "era", "fue", "son", "eran", "fueron", "ser", "sera", "seria", "sido", "ha_sido",
                     "habia_sido", "estar", "esta", "estaba", "estuvo", "estan", "parece", "parecia", "resulta",
                     "is", "was", "are", "were", "be", "est", "etait", "fut", "sont", "etre"})
#: Cópulas de «ser» (no «estar», «parecer», «resultar»: estado o apariencia, no clasificación).
#: Con valor literal («fue un caballero templario…») son la clasificación del sujeto: predicado «ser».
COPULAS_SER = frozenset({"es", "era", "fue", "son", "eran", "fueron", "ser", "sera", "seria", "sido", "ha_sido",
                         "habia_sido", "is", "was", "are", "were", "be", "est", "etait", "fut", "sont", "etre"})
PREDICADO_SER = Etiqueta(code="ser", label_es="ser", is_new=True)
#: A2 (revisión independiente): solo un predicado de denominación COMPLETO es un alias («conocido como»,
#: «también llamado», «apodado», «alias»). «nombrado» (nombramiento: «fue nombrado capitán de…») no lo es, y
#: un predicado que solo contiene la palabra («llamado a filas», «nombrado gobernador») tampoco.
_ALIAS_PRED = re.compile(r"^(?:(?:tambien|fue|era|es|eran|fueron|son|mas|asimismo)_)*"
                         r"(?:conocid[oa]s?|llamad[oa]s?|apodad[oa]s?|denominad[oa]s?|apellidad[oa]s?|"
                         r"alias|apodo|sobrenombre|dich[oa]s?)"
                         r"(?:_(?:como|tambien|asimismo|por_el_nombre_de|con_el_nombre_de))?$")
_DENOMINACION = re.compile(r"^(?:(?:conocid|llamad|apodad|denominad|apellidad)[oa]s?|alias)\s+(?:como\s+)?",
                           re.IGNORECASE)
_COORD = re.compile(r"\s*[,;]\s*|\s+(?:y|e|o|u|ni|and|or|et|ou)\s+")
_VERBALES = frozenset({"VERB", "AUX"})


def es_predicado_alias(texto: str | None, extremos=(), intercalables=frozenset()) -> bool:
    """`extremos`: nombres de la afirmación que el tramo devuelto puede contener («conocido como X y Y»):
    se quitan, con sus conjunciones, antes de exigir el predicado de denominación completo.
    `intercalables` (N3, segunda revisión): formas que Stanza etiqueta en la cita como adverbio o auxiliar no
    negativos («también», «mejor», «popularmente», «ha», «sido»): por su categoría sintáctica, no por una lista
    de frases, no cambian la denominación («conocido también como», «ha sido llamado»)."""
    if not texto:
        return False
    for x in sorted((x for x in extremos if x), key=len, reverse=True):
        texto = texto.replace(x, " ")
    e = cl.slug(texto)
    if e:
        e = "_".join(w for w in e.split("_") if w not in ("y", "e", "o", "u", "ni") and w not in intercalables)
    return bool(e and _ALIAS_PRED.fullmatch(e))


#: Denominación (castellano general). Sustantivos: siempre; participios y formas verbales, según lo que los rodea.
_DENOMINA_NOMBRE = re.compile(r"^(?:sobrenombres?|apodos?|alias|motes?|apelativos?)$")
_DENOMINA_PARTICIPIO = re.compile(r"^(?:llamad|apodad|denominad|apellidad|motejad)[oa]s?$")
_DENOMINA_VERBO = re.compile(r"^(?:llam|apod|denomin|apellid|motej)\w*$")
_PRONOMBRE_DE_DENOMINACION = frozenset({"quien", "quienes", "que", "le", "les", "lo", "la", "los", "las", "se"})


def es_denominacion(texto: str | None, etiqueta: str | None, lemas=()) -> bool:
    """Tercera revisión, afinada en la cuarta: el predicado DENOMINA («recibió el sobrenombre de», «conocido por»,
    «conocido como», «llamado X», «a quien llamaban»), no es otro uso del verbo: «llamó a la guardia» (llamar a
    alguien), «fue llamado por» (agente de la pasiva), «era conocido de» (conocido por alguien) son hechos."""
    for t in (texto, etiqueta):
        w = [x for x in (cl.slug(t or "") or "").split("_") if x]
        for i, x in enumerate(w):
            sig = w[i + 1] if i + 1 < len(w) else None
            ant = w[i - 1] if i else None
            if _DENOMINA_NOMBRE.match(x):
                return True
            if re.match(r"^conocid[oa]s?$", x):
                if sig in (None, "como", "por"):
                    return True
                continue
            if _DENOMINA_PARTICIPIO.match(x):
                if sig not in ("por", "a"):
                    return True
                continue
            if _DENOMINA_VERBO.match(x) and ant in _PRONOMBRE_DE_DENOMINACION and sig != "a":
                return True
    return False


_ID_MENCION = re.compile(r"@(m\d+)\b")


def _registrador(ch: SourceChunk, locales: dict, pron: set):
    """Registro de menciones de un fragmento en `locales` (la misma mención para el mismo tramo)."""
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
    return registrar


#: Estado de la ejecución que la sonda de verificación (quinta revisión) usa en copia: lo que la consolidación
#: modifica. Los veredictos (`memo`, `memo_par`), el registro de llamadas, el uso y los tiempos se comparten.
_ESTADO_DE_LA_SONDA = ("menciones", "cadenas", "alias", "alias_excluidos", "borradores", "frases", "palabras",
                       "procesados", "pendientes", "fallidos", "issues", "descartes_de", "descartes", "evidencias",
                       "modelos", "no_verificados", "cadenas_descartadas", "diag")


def sustituir_ids(ex, ids: dict[str, str]):
    """«@m1» → nombre literal de la lista de contexto, en los extremos de un hecho de la llamada
    única. Un id desconocido se deja tal cual: no se localizará y el hecho se descarta."""
    def s(v):
        if isinstance(v, str):
            return _ID_MENCION.sub(lambda m: ids.get(m.group(1), m.group(0)), v)
        if isinstance(v, list):
            return [s(x) for x in v]
        return v
    if ex.attributes:
        ex.attributes = {k: s(v) if k in _CLAVES_CON_ID else v for k, v in ex.attributes.items()}
    return ex


#: Claves cortas y largas (y su forma con sufijo) de los extremos que admiten «@m1».
_CLAVES_CON_ID = frozenset({"s", "o", "h", "lugar", "part", "sujeto", "objeto", "hablante", "participantes"})


def partes_coordinadas(texto: str) -> list[str]:
    return [p.strip() for p in _COORD.split(texto) if p and p.strip()]


#: Categorías UD que no nombran nada por sí solas (preposición, determinante, conjunción,
#: partícula, auxiliar, pronombre, puntuación): «de», «von», «nuestros» no son entidades.
_FUNCIONALES = frozenset({"ADP", "DET", "CCONJ", "SCONJ", "PART", "AUX", "PRON", "PUNCT"})


def clasificar_tramos(menciones: list[MentionCandidate], palabras: list, exentas=frozenset()) -> dict[tuple, tuple]:
    """Marca los tramos que no pueden anclar una entidad (siguen siendo menciones):
    tramos coordinados de varios nombres; descripciones (coma, verbo, más de 8
    palabras, posesivo sin nombre propio); predicados nominales («Era X»: X tiene
    cópula); adjetivos sueltos y sustantivos comunes con mayúscula (cargos);
    títulos o nombres que son solo una parte de un nombre propio contiguo
    («Príncipe» de «Príncipe Federico») o de otra mención («Blume» de «Rutger Blume»).
    Ronda 5: palabras funcionales sueltas («de», «von», «nuestros»); sustantivos
    comunes en minúscula sin nombre propio ni NER («rey», «caballero», «honor»);
    y fragmentos de otra mención nominal que contiene un nombre propio, sea cual
    sea su origen («Blume» o «von» dentro de «Roger von Blume»).
    Solo usa sintaxis y morfología de Stanza: ninguna lista de palabras.

    `exentas`: extremos de reglas documentadas, cuyo sujeto es una clase genérica
    («Si un viajero porta…»): ahí el sustantivo común sí es el sujeto.

    Devuelve, para cada fragmento anidado, la mención que lo contiene: un extremo
    que el modelo escribe como parte del nombre se resuelve a la entidad entera."""
    nominal = {"ner", "le_entidad", "le_extremo", "le_alias"}
    contenedor: dict[tuple, tuple] = {}
    for m in menciones:
        m.no_entidad = None
        if m.pronominal or not (m.origen & nominal) or m.descrita:
            continue
        pal = [p for p in palabras if m.inicio <= p.inicio and p.fin <= m.fin]
        descrita = next((d for d in menciones if d.descrita and m.inicio < d.inicio and d.fin == m.fin), None)
        if descrita is not None and all(p.upos == "DET" for p in pal if p.fin <= descrita.inicio):
            m.no_entidad = "nombre_con_articulo"           # «le renard» es la mención «renard», no otra entidad
            contenedor[m.clave] = descrita.clave
            continue
        if m.texto[:1] in "-—–":
            m.no_entidad = "marca_de_dialogo"               # «-Ah!»: el guion abre un parlamento, no un nombre
            continue
        upos = [p.upos for p in pal]
        partes = partes_coordinadas(m.texto)
        contenido = [p for p in pal if p.upos not in _FUNCIONALES]
        if pal and not contenido:
            m.no_entidad = "palabra_funcional"
        elif "ner" not in m.origen and len(partes) >= 2 and sum(1 for x in partes if x[:1].isupper()) >= 2:
            m.no_entidad = "tramo_coordinado"
        elif "le_alias" in m.origen and not any(p.copula for p in pal):
            # Ronda 6c: un alias puede ser un adjetivo o una descripción («el Viejo»), pero no el
            # predicado de una cópula («su padre fue Alemán, llamado…»): eso es un atributo.
            continue
        elif "," in m.texto or ";" in m.texto or len(m.texto.split()) > 8 or any(u in _VERBALES for u in upos):
            m.no_entidad = "descripcion_no_entidad"
        elif pal and pal[0].posesivo and "PROPN" not in upos:
            m.no_entidad = "descripcion_no_entidad"
        elif any(p.copula for p in pal):
            m.no_entidad = "predicado_nominal"
        elif len(pal) == 1 and upos[0] == "ADJ":
            m.no_entidad = "gentilicio_o_adjetivo"
        elif len(pal) == 1 and upos[0] == "NOUN" and m.texto[:1].isupper():
            m.no_entidad = "cargo_o_nombre_comun"
        elif len(pal) == 1 and upos[0] == "PROPN" and ("ner" not in m.origen or m.tipo_ner == "MISC") \
                and _aposicion_de_nombre_propio(pal[0], palabras):
            # R3.7.4: «Ulrico Brand, Alemán,»: Stanza da PROPN/appos al gentilicio con mayúscula, igual que a un
            # nombre en aposición a un nombre común («la ciudad, Brindiz,»). Lo distingue la sintaxis: aposición
            # entre puntuación a OTRO nombre propio y sin NER de entidad. Pendiente mejor que una entidad inventada.
            m.no_entidad = "aposicion_a_nombre_propio"
        elif len(pal) == 1 and upos[0] == "PROPN" and _parte_de_nombre(pal[0], palabras):
            m.no_entidad = "nombre_parcial"
        elif len(pal) == 1 and upos[0] == "PROPN" and _coordinado_con_nombre_comun(pal[0], palabras):
            m.no_entidad = "cargo_coordinado_con_nombre_comun"
        elif (m.clave not in exentas and "ner" not in m.origen and contenido
              and all(p.upos != "PROPN" for p in contenido)
              and m.texto[contenido[0].inicio - m.inicio:][:1].islower()):
            # Ronda 6c: también con varias palabras sin nombre propio («madre Italiana»).
            m.no_entidad = "nombre_comun"
    validas = [m for m in menciones if not m.no_entidad and not m.pronominal and m.origen & nominal]
    for m in menciones:
        if m.pronominal or not (m.origen & (nominal - {"le_alias"})) or "le_alias" in m.origen \
                or (m.no_entidad and m.no_entidad not in ("palabra_funcional", "nombre_parcial")):
            continue
        if any((p.deprel or "") == "appos" for p in palabras if m.inicio <= p.inicio and p.fin <= m.fin):
            continue           # nombre en aposición a un título («Aimar» en «Conde Aimar»): es el nombre
        for n in sorted(validas, key=lambda x: x.inicio - x.fin):        # el contenedor más largo
            if n is m or not (n.inicio <= m.inicio and m.fin <= n.fin) or (n.inicio, n.fin) == (m.inicio, m.fin):
                continue
            resto = [p for p in palabras if n.inicio <= p.inicio and p.fin <= n.fin
                     and not (m.inicio <= p.inicio and p.fin <= m.fin)]
            if not resto:          # sin palabras de Stanza: el criterio anterior, por texto
                resto_txt = (n.texto[:m.inicio - n.inicio] + " " + n.texto[m.fin - n.inicio:]).split()
                ok = bool(resto_txt) and all(w[:1].isupper() for w in resto_txt)
            else:
                # El resto del contenedor es nombre propio (mayúscula) o partículas: m es parte del nombre.
                ok = all(p.upos in _FUNCIONALES or n.texto[p.inicio - n.inicio:][:1].isupper() for p in resto) \
                    and any(p.upos not in _FUNCIONALES for p in resto)
            if ok:
                # R3.7.5: un nombre parcial («Aldo», núcleo de «Aldo Ferro») dentro de una mención válida resuelve
                # a ella como extremo; antes quedaba sin entidad y el hecho perdía su extremo.
                if m.no_entidad != "nombre_parcial":
                    m.no_entidad = "nombre_parcial_anidado"
                contenedor[m.clave] = n.clave
                break
    # Ronda 6c («Blume» suelto, que el NER no da como persona, junto a «Rutger Blume»): un nombre
    # propio de una palabra que es parte del nombre completo de una persona del fragmento, y que
    # no se reconoce él mismo como persona, es la palabra del nombre (uso metalingüístico), no
    # otra entidad. Si es persona («otra Irene», «Murió Ricardo») puede ser otra o la misma: lo
    # decide la identidad, no esta regla.
    es_persona = lambda n: n.tipo_ner == "PER" or normalizar(n.tipo_le or "") == "persona"
    personas = [n for n in validas if not n.no_entidad and len(n.texto.split()) > 1 and es_persona(n)]
    for m in menciones:
        if m.no_entidad or m.pronominal or not (m.origen & nominal) or "le_alias" in m.origen or es_persona(m):
            continue
        pal = [p for p in palabras if m.inicio <= p.inicio and p.fin <= m.fin and p.upos not in _FUNCIONALES]
        if len(pal) != 1 or pal[0].upos != "PROPN" or len(m.texto.split()) != 1:
            continue
        if any(m.texto in n.texto.split() and not (n.inicio <= m.inicio and m.fin <= n.fin) for n in personas):
            m.no_entidad = "nombre_parcial_suelto"
    return contenedor


def _definido(p) -> bool:
    return p.upos == "DET" and p.rasgo("Definite") == "Def"


def nombre_descrito(texto: str, literal: str | None, palabras: list) -> tuple[str, list[tuple[int, int]]] | None:
    """«le renard», «el posadero», «the old king»: quien el texto nombra SIEMPRE con un nombre común y artículo
    definido en singular es un personaje, un lugar o un objeto como otro cualquiera, aunque no tenga nombre propio.
    Devuelve el nombre sin su artículo y todas sus apariciones, o None si no lo es: lleva un nombre propio, va en
    plural, nunca lleva artículo definido o solo se menciona una vez (una descripción suelta no abre una ficha).
    Solo usa la sintaxis y la morfología de Stanza: ninguna lista de palabras."""
    literal = (literal or "").strip()
    if not literal or len(literal.split()) > 6:
        return None
    primera = next(((i, i + len(literal)) for i in _apariciones_sin_caja(texto, literal)), None)
    if primera is None:
        return None
    pal = [p for p in palabras if primera[0] <= p.inicio and p.fin <= primera[1]]
    while pal and pal[0].upos == "DET":
        pal = pal[1:]
    if not pal or any(p.upos not in ("NOUN", "ADJ", "ADP", "DET") for p in pal) \
            or not any(p.upos == "NOUN" for p in pal) or any(p.posesivo or p.copula for p in pal) \
            or not texto[pal[0].inicio].islower():
        return None
    nucleo = next(p for p in pal if p.upos == "NOUN")
    if nucleo.rasgo("Number") == "Plur":
        return None
    nombre = texto[pal[0].inicio:pal[-1].fin]
    tramos = [(i, i + len(nombre)) for i in _apariciones_sin_caja(texto, nombre)]
    if len(tramos) < 2:
        return None
    anteriores = [max((p for p in palabras if p.fin <= i), key=lambda p: p.fin, default=None) for i, _ in tramos]
    if not any(a is not None and _definido(a) and not texto[a.fin:i].strip() for a, (i, _) in zip(anteriores, tramos)):
        return None
    return nombre, tramos


def _apariciones_sin_caja(texto: str, t: str) -> list[int]:
    """Apariciones de `t` como palabra completa, sin distinguir mayúsculas («Le renard» al empezar la frase)."""
    return [m.start() for m in re.finditer(rf"(?<!\w){re.escape(t)}(?!\w)", texto, re.IGNORECASE)]


def sin_articulo(valor, descritos: dict[str, str], determinantes: frozenset):
    """Un extremo escrito como «Le renard» se lee como el nombre registrado, «renard»."""
    if not isinstance(valor, str):
        return [sin_articulo(v, descritos, determinantes) for v in valor] if isinstance(valor, list) else valor
    cabeza, barra, rol = valor.partition("|")
    n = normalizar(cabeza)
    for clave, nombre in descritos.items():
        if n == clave or (n.endswith(clave) and n[:-len(clave)].strip() in determinantes):
            return nombre + barra + rol
    return valor


def sin_articulos(ex, descritos: dict[str, str], determinantes: frozenset):
    if ex.attributes:
        ex.attributes = {k: sin_articulo(v, descritos, determinantes) if k in _CLAVES_CON_ID else v
                         for k, v in ex.attributes.items()}
    return ex


def nombres_cortos_de_persona(menciones: list[MentionCandidate]) -> set[tuple]:
    """Ronda 6e («Murió Ricardo» junto a «Ricardo de Flor»): nombre de una palabra que el NER (o
    LangExtract) da como persona y que es parte del nombre completo de otra persona del mismo
    fragmento. Puede ser la misma persona o otra («otra Irene»): no se fusiona por regla; si la
    identidad no lo une al nombre completo, su entidad no se publica (`posible_duplicado`)."""
    nominal = {"ner", "le_entidad", "le_extremo", "le_alias"}
    es_persona = lambda n: n.tipo_ner == "PER" or normalizar(n.tipo_le or "") == "persona"    # noqa: E731
    validas = [m for m in menciones if not m.no_entidad and not m.pronominal and m.origen & nominal]
    completos = [n for n in validas if len(n.texto.split()) > 1 and es_persona(n)]
    return {m.clave for m in validas if len(m.texto.split()) == 1 and es_persona(m)
            and any(n.chunk_id == m.chunk_id and m.texto in n.texto.split()
                    and not (n.inicio <= m.inicio and m.fin <= n.fin) for n in completos)}


def _coordinado_con_nombre_comun(w, palabras) -> bool:
    """Ronda 6d («eligieron por General y suprema cabeza»): un nombre propio de una palabra coordinado
    con un sustantivo común (NOUN) sin determinante es un cargo o una descripción, no un nombre propio. Con
    determinante («Pedro y los caballeros») es una enumeración de referentes y no se aplica."""
    for x in palabras:
        if x.upos != "NOUN" or (x.deprel or "").split(":")[0] != "conj":
            continue
        enlazados = x.nucleo == (w.inicio, w.fin) or (
            (w.deprel or "").split(":")[0] == "conj" and w.nucleo == (x.inicio, x.fin))
        if not enlazados:
            continue
        det = any(p.nucleo == (x.inicio, x.fin) and p.upos == "DET" for p in palabras)
        if not det:
            return True
    return False


def _aposicion_de_nombre_propio(w, palabras) -> bool:
    """R3.7.4: `w` está en aposición (`appos`) a un nombre propio y separado de él por puntuación
    («Ulrico Brand, Alemán,»). Sin puntuación («Conde Aimar») o con núcleo común («la ciudad, Brindiz») no."""
    if (w.deprel or "").split(":")[0] != "appos" or w.nucleo is None:
        return False
    n = next((x for x in palabras if (x.inicio, x.fin) == w.nucleo), None)
    if n is None or n.upos != "PROPN":
        return False
    a, b = (n.fin, w.inicio) if n.fin <= w.inicio else (w.fin, n.inicio)
    return any(p.upos == "PUNCT" and a <= p.inicio and p.fin <= b for p in palabras)


def _parte_de_nombre(w, palabras) -> bool:
    """`w` es el núcleo de un nombre propio contiguo (flat/appos) que queda fuera del tramo."""
    for x in palabras:
        if x is w or x.upos != "PROPN" or not (0 <= x.inicio - w.fin <= 1 or 0 <= w.inicio - x.fin <= 1):
            continue
        # Solo el núcleo («Príncipe» en «Príncipe Federico», donde «Federico» depende de
        # él); el dependiente («Federico») sí puede nombrar a la entidad.
        if x.nucleo == (w.inicio, w.fin) and (x.deprel or "").split(":")[0] in ("flat", "appos"):
            return True
    return False


class MotorIntegrado:
    """Motor de DO-12: Stanza + LangExtract (+ Sentence Transformers en la búsqueda de B)."""

    name = "s9k-motor-integrado"
    version = "0.1.0"

    def __init__(self, config: ConfiguracionMotor | None = None, analizador=None):
        self.config = config or ConfiguracionMotor()
        if self.config.instrucciones not in VERSIONES_INSTRUCCIONES:
            raise ValueError(f"instrucciones desconocidas: {self.config.instrucciones}")
        #: Tiempos de pared por etapa de la última llamada a `process` (medición; no van en el lote).
        self.ultimos_tiempos: dict[str, float] = {}
        if analizador is None and self.config.dir_modelos_stanza:
            analizador = AnalizadorStanza(self.config.dir_modelos_stanza, self.config.hilos,
                                          self.config.correferencia, self.config.max_idiomas_residentes)
        self.analizador = analizador
        #: Reanudación mínima (§8): el análisis de Stanza de un fragmento ya
        #: analizado se reutiliza si B reenvía el fragmento (continuación o
        #: reintento tras un fallo de la pasada generativa). La clave incluye
        #: documento, revisión, hash, fragmentación y configuración lingüística.
        self._cache: OrderedDict[tuple, ResultadoStanza] = OrderedDict()
        self.respuestas = CacheRespuestas(self.config.max_cache_respuestas) if self.config.max_cache_respuestas else None
        self.diagnostico: dict = {}

    def clave_cache(self, ch: SourceChunk) -> tuple:
        return (ch.vault_id, ch.chunk_id, ch.document_id, ch.document_revision, ch.source_hash,
                ch.chunking_version, ch.char_start, ch.char_end, ch.language, self.config.correferencia)

    def recordar(self, ch: SourceChunk, r: ResultadoStanza) -> None:
        k = self.clave_cache(ch)
        self._cache[k] = r
        self._cache.move_to_end(k)
        while len(self._cache) > self.config.max_cache_stanza:
            self._cache.popitem(last=False)

    def recuperar(self, ch: SourceChunk) -> ResultadoStanza | None:
        k = self.clave_cache(ch)
        r = self._cache.get(k)
        if r is not None:
            self._cache.move_to_end(k)
        return r

    def liberar_modelos(self) -> None:
        """Libera los Pipelines de Stanza (p. ej. antes de que B cargue otro modelo pesado)."""
        if hasattr(self.analizador, "liberar"):
            self.analizador.liberar()

    # ------------------------------------------------------------------ API
    def process(self, chunks: Sequence[SourceChunk], context: EngineContext, *,
                analisis_precalculado=None, reloj=None, tokens_restantes=None) -> KnowledgeBatch:
        """`analisis_precalculado` (dict, JSON o `AnalisisPrecalculado` de `analizar`):
        fase 2 sin Stanza. No se carga ningún Pipeline; un fragmento sin análisis
        válido queda pendiente (`stanza_no_disponible`), nunca procesado.

        `reloj` (N4, segunda revisión): función sin argumentos que da los segundos consumidos; el plazo
        (`deadline_seconds`) se mide con ella. Por defecto, el reloj de pared; el ejecutor de medición pasa los
        segundos de inferencia del presupuesto, para que extracción y verificación quepan en el MISMO tope.
        Respuestas de extracción incompletas (M6; V5 de la cuarta revisión): una fila con JSON roto en una
        respuesta terminada se descarta y el resto se publica (incidencia `filas_perdidas`). Una respuesta cortada
        se reintenta una vez con más salida; si sigue cortada, lo recuperado se verifica y se publica y el
        fragmento figura como PROCESADO con la incidencia `respuesta_cortada` (severidad `error`, reintentable):
        el lote puede salir `completo` aunque falte conocimiento de ese fragmento. Quien integra debe mirar esa
        incidencia; la medición (`comparar_variantes`) cuenta esos fragmentos aparte y el documento no es par
        completo.
        `tokens_restantes` (cuarta revisión): función sin argumentos con los tokens que quedan del presupuesto; la
        extracción y sus reintentos dejan la misma reserva de verificación en tokens que en tiempo."""
        if not chunks:
            # Baja (revisión independiente): el contrato no tiene estado coherente para un lote sin fragmentos
            # (ni completo ni fallido); se rechaza la entrada con un error claro en vez de un lote inválido.
            raise ValueError("ENTRADA_VACIA: process() necesita al menos un fragmento")
        # Contrato 1.2.0 (§5.4): fragmentos de otra bóveda o de otro ámbito se rechazan (sin partición silenciosa).
        comprobar_entrada(list(chunks), context)
        comprobar_contexto_de_entrada(list(chunks), context)
        pre, motivo = None, ""
        if analisis_precalculado is not None:
            try:
                pre = (analisis_precalculado if isinstance(analisis_precalculado, an_mod.AnalisisPrecalculado)
                       else an_mod.cargar(analisis_precalculado))
                motivo = pre.compatible(self.config.correferencia, self.config.max_caracteres_ventana) or ""
                if not motivo and pre.vault_id != context.vault_id:
                    motivo = "analisis_de_otra_boveda"
            except an_mod.AnalisisInvalido as e:
                pre, motivo = an_mod.AnalisisPrecalculado("", {}, {}, {}), f"analisis_invalido:{str(e)[:80]}"
        return _Ejecucion(self, list(chunks), context, pre, motivo, reloj=reloj,
                          tokens_restantes=tokens_restantes).ejecutar()

    def ventanas(self, chunks: Sequence[SourceChunk], vault_id: str) -> list[list[SourceChunk]]:
        """Las ventanas lingüísticas que usa `process`: mismo orden y mismo agrupamiento."""
        orden = sorted(chunks, key=lambda c: (c.language.split("-")[0], c.document_id, c.sequence))
        validos = [c for c in orden if c.vault_id == vault_id and c.text]
        return agrupar_ventanas(validos, self.config.max_caracteres_ventana)

    def analizar(self, chunks: Sequence[SourceChunk]) -> dict:
        """Fase 1: análisis de Stanza de los fragmentos, serializable y versionado
        (`analisis.py`). Todos los fragmentos deben ser de la misma bóveda."""
        bovedas = {c.vault_id for c in chunks}
        if len(bovedas) != 1:
            raise ValueError("AISLAMIENTO_BOVEDA: analizar() recibe fragmentos de una sola bóveda")
        if self.analizador is None:
            raise RuntimeError("stanza_no_disponible: el motor no tiene analizador lingüístico")
        vault = next(iter(bovedas))
        pares = []
        for v in self.ventanas(chunks, vault):
            if hasattr(self.analizador, "analizar_ventana"):
                res = self.analizador.analizar_ventana(v)
            else:
                res = {c.chunk_id: self.analizador.analizar(c) for c in v}
            pares.append((v, res))
        modelos = self.analizador.modelos() if hasattr(self.analizador, "modelos") else []
        return an_mod.documento(pares, vault_id=vault, correferencia=self.config.correferencia,
                                max_caracteres_ventana=self.config.max_caracteres_ventana, motor_nombre=self.name,
                                motor_version=self.version, stanza_version=_version("stanza"), modelos=modelos)


class _Medido:
    """Proveedor de verificación con la duración de cada petición medida con el reloj del plazo."""

    def __init__(self, prov, ejec: "_Ejecucion"):
        self.prov, self.ejec = prov, ejec

    def generate(self, req):
        t, k = self.ejec.reloj(), self.ejec.tokens()
        try:
            return self.prov.generate(req)
        finally:
            self.ejec.mayor_verificacion = max(self.ejec.mayor_verificacion, self.ejec.reloj() - t)
            self.ejec.mayor_verificacion_tok = max(self.ejec.mayor_verificacion_tok, k - self.ejec.tokens())

    def __getattr__(self, nombre):
        return getattr(self.prov, nombre)


class _Ejecucion:
    def __init__(self, motor: MotorIntegrado, chunks: list[SourceChunk], ctx: EngineContext,
                 pre: "an_mod.AnalisisPrecalculado | None" = None, motivo_pre: str = "", reloj=None,
                 tokens_restantes=None):
        self.m, self.ctx, self.vault = motor, ctx, ctx.vault_id
        self.reloj = reloj or time.monotonic
        self.tokens_restantes = tokens_restantes
        self.mayor_extraccion_tok = 0               # tokens de la mayor extracción observada (sin reintento)
        self.mayor_verificacion_tok = 0             # tokens de la mayor petición de verificación observada
        #: Fase 2 con análisis precalculado: no se usa el analizador ni su caché.
        self.pre, self.motivo_pre = pre, motivo_pre
        self.chunks = sorted(chunks, key=lambda c: (c.document_id, c.sequence))
        self.por_id = {c.chunk_id: c for c in self.chunks}
        # Orden de trabajo: por idioma, para cargar cada Pipeline una vez y no alternar.
        self.orden = sorted(self.chunks, key=lambda c: (c.language.split("-")[0], c.document_id, c.sequence))
        self.ventana_de: dict[str, list[SourceChunk]] = {}
        for v in motor.ventanas(self.chunks, ctx.vault_id):
            for c in v:
                self.ventana_de[c.chunk_id] = v
        self.cadenas_descartadas: set[str] = set()
        self.memo: dict[tuple, str] = {}           # veredictos por contenido del elemento
        #: A4: veredictos de identidad por par de menciones ancla (no por petición): si un fragmento se retira,
        #: los grupos que quedan reutilizan lo ya decidido aunque la petición conjunta cambie.
        self.memo_par: dict[tuple, str] = {}
        #: Audiencias de las citas de cada veredicto recordado: solo lo reutiliza quien las ve todas (24-12-2026).
        self.memo_aud: dict[tuple, frozenset] = {}
        self.memo_citas: dict[tuple, tuple] = {}     # y las citas de la pregunta que lo decidió
        self.no_verificados: set[str] = set()      # fragmentos con verificación necesaria no ejecutada
        self.presupuesto_agotado = False           # el proveedor declaró agotado el presupuesto
        #: Tercera revisión: la mayor duración observada de una petición de verificación (reloj del plazo). Antes de
        #: cada petición tiene que caber otra así: el tope no se rebasa verificando.
        self.mayor_verificacion = 0.0
        self.extraidos = 0                         # fragmentos ya extraídos (reserva de verificación del reintento)
        #: Quinta revisión: reserva de verificación por fragmento en uso (segundos y tokens). Empieza en la de la
        #: configuración y, verificado el primer fragmento extraído, pasa al máximo de esa y lo medido (`sondear`).
        self.reserva_s = motor.config.reserva_verificacion_s
        self.reserva_tok = motor.config.reserva_verificacion_tokens
        self.sondeado = False                      # ya hay una medida real de la verificación de un fragmento
        self.verificados_ya = 0                    # fragmentos extraídos ya verificados (sondas): sin reserva
        self.medida_s, self.medida_tok = 0.0, 0    # mayor verificación medida por fragmento (segundos, tokens)
        self.issues_de_verificacion: set[str] = set()   # incidencias nacidas en `verificar` (la sonda las conserva)
        #: Tiempos de pared por etapa (s), para la medición: no forman parte del lote.
        self.tiempos: Counter = Counter()
        self.palabras: dict[str, list] = {}
        self.diag = {"ventanas": [], "reutilizados": 0, "llamadas": Counter(), "respuestas_reutilizadas": Counter(),
                     "verificadas_por_regla": 0, "polaridad_corregida_por_sintaxis": 0}
        #: Ámbito de la caché de respuestas: nunca entre bóvedas, configuraciones, ámbitos ni clasificaciones
        #: (contrato 1.2.0 §5.3).
        amb = ctx.ambito
        #: Clasificación del lote (1.2.0): la más restrictiva del contexto y de los fragmentos; un fragmento
        #: sin clasificar cuenta como pendiente_clasificacion (nunca la más permisiva).
        nivel = combinar_restrictivo(*([ctx.nivel_lote] if ctx.nivel_lote is not None else []),
                                     *(c.visibilidad_documental for c in chunks)) if chunks else ctx.nivel_lote
        self.nivel_lote = nivel
        self.ambito = (ctx.vault_id, ctx.config_snapshot_id, amb.ambito_id if amb is not None else "",
                       nivel.value if nivel is not None else "")
        #: Alcance de las consultas a B (1.2.0): sin ámbito, None (B devuelve solo la raíz y `general`).
        self.alcance = AlcanceConsulta.de_ambito(amb, nivel) if amb is not None else None
        self.t0 = self.reloj()
        self.reg = RegistroLlamadas()
        self.uso_ver = Usage()
        self.menciones: dict[tuple, MentionCandidate] = {}
        self.cadenas: dict[str, list[tuple]] = {}
        self.alias: list[EnlaceAlias] = []
        #: T1 (tercera revisión): cada ENLACE de alias (nombre, alias, cita) se verifica por sí mismo ANTES de
        #: agrupar; el agrupamiento solo recibe enlaces aceptados. Sin excepción por ancla ni por orden.
        self.alias_excluidos: set[tuple] = set()
        self.borradores: list[cl.Borrador] = []
        self.frases: dict[str, list[tuple[int, int]]] = {}
        self.procesados: list[str] = []
        self.pendientes: list[str] = []
        self.fallidos: list[str] = []
        self.issues: dict[str, Issue] = {}
        #: B02.4: descartes de cada fragmento, para que ninguno quede sin incidencia visible.
        self.descartes_de: dict[str, Counter] = {}
        #: Por fragmento, los personajes sin nombre propio («renard»): nombre normalizado → nombre en el texto.
        self.descritos: dict[str, dict[str, str]] = {}
        self.descartes: Counter = Counter()
        self.evidencias: dict[str, Evidence] = {}
        self.modelos: dict[tuple, ModelRef] = {}
        self.modelo_ver: str | None = None

    # ------------------------------------------------------------ utilidades
    def restante(self) -> float:
        return self.ctx.deadline_seconds - (self.reloj() - self.t0)

    def incidencia(self, code: str, sev: Severidad, chunk: SourceChunk | None = None, detalle: str = "",
                   retryable: bool = False) -> None:
        cid = chunk.chunk_id if chunk else None
        iid = derive_id("iss", self.vault, self.ctx.run_id, code, cid or "", detalle)
        if iid in self.issues:
            return
        msg = _MENSAJES.get(code, code.replace("_", " ")) + (f" ({detalle})" if detalle else "")
        self.issues[iid] = Issue(issue_id=iid, code=code, severity=sev, message_es=msg, chunk_id=cid,
                                 document_id=chunk.document_id if chunk else None, retryable=retryable)

    def malformado(self, chunk: SourceChunk | None, clase: str, error: Exception, descartes: Counter | None = None) -> None:
        """A1: un elemento que no se puede interpretar se descarta solo, con incidencia y en el recuento."""
        (descartes if descartes is not None else self.descartes)["elemento_malformado"] += 1
        self.incidencia("elemento_malformado", Severidad.aviso, chunk,
                        f"{clase}: {type(error).__name__}: {str(error).splitlines()[0][:100] if str(error) else ''}")

    def evidencia(self, chunk: SourceChunk, ini: int, fin: int) -> str:
        di, df = a_documento(chunk, ini, fin)
        eid = derive_id("evd", self.vault, chunk.chunk_id, str(di), str(df))
        if eid not in self.evidencias:
            cita = chunk.text[ini:fin]
            region, caja = ubicacion_visual(chunk, ini, fin)
            self.evidencias[eid] = Evidence(
                evidence_id=eid, document_id=chunk.document_id, source_hash=chunk.source_hash,
                chunk_id=chunk.chunk_id, quote=cita, char_start=di, char_end=df,
                page=pagina_de(chunk, ini), region_id=region, bbox=caja,
                anchor_verified=cita_verificada(chunk, di, df, cita))
        return eid

    def frase_de(self, m: MentionCandidate) -> tuple[int, int]:
        for a, b in self.frases.get(m.chunk_id, []):
            if a <= m.inicio and m.fin <= b:
                return a, b
        return m.inicio, m.fin

    # ------------------------------------------------------------ fragmentos
    def ejecutar(self) -> KnowledgeBatch:
        # Primero la llamada de extracción de todos los fragmentos (prefijo exacto común, que
        # Ollama no vuelve a evaluar) y después el anclaje de sus hechos (sin llamadas).
        # Un fragmento sigue contando como procesado solo si sus dos pasadas terminan bien.
        self.agotado = False
        t0 = time.monotonic()
        try:
            return self._ejecutar()
        finally:
            self.tiempos["total_s"] = time.monotonic() - t0
            self.m.ultimos_tiempos = {k: round(v, 2) for k, v in self.tiempos.items()}

    def _ejecutar(self) -> KnowledgeBatch:
        estados: dict[str, dict] = {}
        t = time.monotonic()
        sonda0 = self.tiempos["sonda_verificacion_s"]
        mayor_extraccion = self.m.config.extraccion_estimada_s
        for ch in self.orden:
            # N4 (segunda revisión): antes de extraer un fragmento más, tiene que caber su extracción (la mayor
            # observada) y la verificación estimada de todo lo extraído, ESE incluido. Si no, se para de extraer
            # y se verifica lo ya extraído dentro del mismo tope.
            reserva = (len(estados) + 1 - self.verificados_ya) * self.reserva_s + mayor_extraccion
            if self.sin_plazo(ch, reserva=reserva):
                continue
            self.extraidos = len(estados)
            if not self.agotado and not self.caben_tokens(1):
                # Cuarta revisión: con presupuesto de tokens, la misma reserva de verificación que en tiempo.
                self.incidencia("presupuesto_agotado", Severidad.aviso, detalle="tokens: reserva de verificación",
                                retryable=True)
                self.agotado = True
                self.pendientes.append(ch.chunk_id)
                continue
            t_e, r_e, k_e, rk_e = self.reloj(), self.reg.reintentos_s, self.tokens(), self.reg.reintentos_tok
            est = self.fragmento_e(ch)
            # V1 (cuarta revisión): la estimación es la de una extracción sin su reintento (M6).
            mayor_extraccion = max(mayor_extraccion, self.reloj() - t_e - (self.reg.reintentos_s - r_e))
            self.mayor_extraccion_tok = max(self.mayor_extraccion_tok,
                                            k_e - self.tokens() - (self.reg.reintentos_tok - rk_e))
            if est is not None:
                estados[ch.chunk_id] = est
                if not self.sondeado and len(self.orden) > 1 and self.verificador() is not None:
                    # Quinta y sexta revisión: se verifica ya, para medir la reserva, hasta tener una medida real.
                    if not self.sondear(ch, est):
                        del estados[ch.chunk_id]
        # Sexta revisión: la verificación de las sondas va aparte (`sonda_verificacion_s`), no en la extracción.
        self.tiempos["extraccion_s"] += time.monotonic() - t - (self.tiempos["sonda_verificacion_s"] - sonda0)
        if self.restante() > self.m.config.margen_plazo_s:
            # A7: la extracción paró para dejar la reserva de verificación; lo ya extraído sigue (anclaje y
            # verificación). Los fragmentos no extraídos ya quedaron pendientes.
            self.agotado = False
        t = time.monotonic()
        for ch in self.orden:
            if ch.chunk_id in estados and not self.sin_plazo(ch):
                self.fragmento_r(ch, estados[ch.chunk_id])
        self.tiempos["anclaje_s"] += time.monotonic() - t
        pos = {c.chunk_id: i for i, c in enumerate(self.orden)}
        self.pendientes.sort(key=lambda c: pos.get(c, -1))
        descartes = Counter(self.descartes)
        descartes_de = {k: Counter(v) for k, v in self.descartes_de.items()}
        lote = self.consolidar()
        # Falso completo prohibido: los fragmentos con alguna verificación necesaria sin
        # ejecutar pasan a pendientes (reintentables) y se retira todo lo que aportaban.
        # Nueva consolidación con los veredictos ya obtenidos (por elemento y por par); lo que falte se pregunta si
        # hay plazo. Si aun así falta, también esos fragmentos quedan pendientes; nunca PROCESADO con algo perdido.
        # Cada vuelta retira al menos un fragmento.
        while True:
            afectados = sorted(self.no_verificados & set(self.procesados))
            if not afectados:
                return lote
            for cid in afectados:
                self.incidencia("verificacion_no_ejecutada", Severidad.error, self.por_id[cid], retryable=True)
            self.retirar(set(afectados))
            self.descartes = Counter(descartes)
            self.descartes_de = {k: Counter(v) for k, v in descartes_de.items()}
            # T2 (tercera revisión): los veredictos se guardan por elemento y por par; lo que falte tras retirar se
            # pregunta si queda plazo (`verificar` comprueba el plazo y el presupuesto antes de cada llamada).
            lote = self.consolidar()

    def sin_plazo(self, ch: SourceChunk, reserva: float = 0.0) -> bool:
        if self.agotado or self.restante() <= self.m.config.margen_plazo_s + reserva:
            if not self.agotado:
                self.incidencia("plazo_agotado", Severidad.aviso, retryable=True)
            self.agotado = True
            self.pendientes.append(ch.chunk_id)
            return True
        return False

    def puente(self, ch: SourceChunk) -> PuenteProveedor:
        return PuenteProveedor(self.ctx.providers.generation, ch.privacy,
                               max_context_tokens=self.ctx.settings.max_context_tokens,
                               max_output_tokens=self.ctx.settings.max_output_tokens, registro=self.reg,
                               cache=self.m.respuestas, ambito=self.ambito, cabe_reintento=self.cabe_reintento,
                               reloj=self.reloj)

    def cabe_reintento(self, segundos: float) -> bool:
        """M6: otro intento de extracción (hasta el doble de salida) cabe si deja el margen y la reserva de
        verificación de TODO lo extraído, este fragmento incluido (V1, cuarta revisión): un fragmento cortado no
        puede costar la verificación de los demás. Con `--max-tokens`, la misma reserva en tokens."""
        reserva = (self.extraidos + 1 - self.verificados_ya) * self.reserva_s
        return self.restante() > self.m.config.margen_plazo_s + 2 * segundos + reserva and self.caben_tokens(2)

    def verificador(self):
        return self.ctx.providers.verification if self.ctx.settings.verification_enabled else None

    def sondear(self, ch: SourceChunk, est: dict) -> bool:
        """Quinta revisión (reserva medida): el primer fragmento extraído se ancla y se verifica en una COPIA del
        estado, nada más extraerlo. Lo que cuesta (reloj y tokens del presupuesto) fija desde ahí la reserva por
        fragmento: `max(reserva configurada, lo medido)`. Los veredictos quedan en `memo`/`memo_par` (compartidos)
        y la consolidación final no los vuelve a pedir; la copia se descarta, salvo las incidencias que nacieron
        en la verificación. Si la verificación del fragmento no se pudo ejecutar, queda PENDIENTE ya (False): es
        lo que haría la consolidación final, sin volver a pedirla."""
        sonda = copy.copy(self)
        for k in _ESTADO_DE_LA_SONDA:
            setattr(sonda, k, copy.deepcopy(getattr(self, k)))
        sonda.issues_de_verificacion = set()
        # El lote de la sonda (que se descarta) es un lote parcial válido: lo aún no extraído figura pendiente.
        vistos = {ch.chunk_id, *sonda.pendientes, *sonda.fallidos}
        sonda.pendientes += [c.chunk_id for c in self.orden if c.chunk_id not in vistos]
        est2 = copy.deepcopy({k: v for k, v in est.items() if k != "registrar"}, {id(c): c for c in self.chunks})
        est2["registrar"] = _registrador(ch, est2["locales"], est2["pron"])
        t, k, pared = self.reloj(), self.tokens(), time.monotonic()
        llamadas0 = self.uso_ver.calls
        reutilizadas0 = sum(v for e, v in sonda.diag["respuestas_reutilizadas"].items() if e.startswith("verificacion"))
        sonda.fragmento_r(ch, est2)
        sonda.consolidar()
        medido, medido_tok = self.reloj() - t, k - self.tokens()
        self.tiempos["sonda_verificacion_s"] += time.monotonic() - pared
        reales = self.uso_ver.calls - llamadas0
        reutilizadas = sum(v for e, v in sonda.diag["respuestas_reutilizadas"].items()
                           if e.startswith("verificacion")) - reutilizadas0
        for iid in sonda.issues_de_verificacion:
            if iid not in self.issues:
                self.issues[iid] = sonda.issues[iid]
                self.issues_de_verificacion.add(iid)
        for clave in ("llamadas", "respuestas_reutilizadas"):
            self.diag[clave] = Counter(sonda.diag[clave])
        self.mayor_verificacion = max(self.mayor_verificacion, sonda.mayor_verificacion)
        self.mayor_verificacion_tok = max(self.mayor_verificacion_tok, sonda.mayor_verificacion_tok)
        self.modelo_ver = sonda.modelo_ver or self.modelo_ver
        # Sexta revisión: solo vale una medida real: verificación ejecutada, con peticiones y ninguna de la caché.
        valida = ch.chunk_id not in sonda.no_verificados and reales > 0 and reutilizadas == 0
        intento = {"fragmento": ch.chunk_id, "segundos": round(medido, 2),
                   "tokens": medido_tok if self.tokens_restantes is not None else None,
                   "peticiones": reales, "reutilizadas": reutilizadas, "valida": valida}
        self.diag.setdefault("sondas", []).append(intento)
        if valida:
            self.sondeado = True
            self.medir_reserva(medido, medido_tok if self.tokens_restantes is not None else None)
            self.diag["sonda_verificacion"] = dict(intento, reserva_s=round(self.reserva_s, 2),
                                                   reserva_tokens=self.reserva_tok)
        if ch.chunk_id in sonda.no_verificados:
            self.incidencia("verificacion_no_ejecutada", Severidad.error, ch, retryable=True)
            self.pendientes.append(ch.chunk_id)
            return False
        self.verificados_ya += 1
        return True

    def medir_reserva(self, segundos: float, tokens: float | None) -> None:
        """Quinta revisión: la reserva por fragmento pasa a lo medido (la mayor verificación de un fragmento medida
        hasta ahora) con margen y suelo; la fija de la configuración solo vale hasta la primera medida. Cada
        verificación de un fragmento que se mida antes del final la vuelve a ajustar."""
        c = self.m.config
        self.medida_s = max(self.medida_s, segundos)
        self.reserva_s = max(c.reserva_verificacion_minima_s, c.margen_reserva_medida * self.medida_s)
        if tokens is not None:
            self.medida_tok = max(self.medida_tok, int(tokens))
            self.reserva_tok = max(c.reserva_verificacion_minima_tokens, int(c.margen_reserva_medida * self.medida_tok))

    def tokens(self) -> float:
        return self.tokens_restantes() if self.tokens_restantes is not None else float("inf")

    def caben_tokens(self, extracciones: int) -> bool:
        """Quedan tokens para `extracciones` extracciones más (la mayor observada) y la verificación de todo lo
        extraído, el fragmento en curso incluido. Sin presupuesto de tokens, siempre."""
        if self.tokens_restantes is None:
            return True
        necesarios = extracciones * self.mayor_extraccion_tok \
            + (self.extraidos + 1 - self.verificados_ya) * self.reserva_tok
        return self.tokens() > necesarios

    def pasada(self, etapa: str, ch: SourceChunk, contexto: str | None):
        antes, malformadas = self.reg.reutilizadas, self.reg.malformadas
        r = ejecutar_pasada(etapa, ch.text, self.puente(ch), contexto=contexto,
                            max_char_buffer=self.m.config.max_char_buffer, version=self.m.config.instrucciones)
        if self.reg.malformadas > malformadas:
            self.descartes["extraccion_malformada"] += self.reg.malformadas - malformadas
        self.diag["llamadas"][etapa] += r.llamadas
        self.diag["respuestas_reutilizadas"][etapa] += self.reg.reutilizadas - antes
        return r

    def retirar(self, ids: set[str]) -> None:
        self.procesados = [c for c in self.procesados if c not in ids]
        self.pendientes += [c for c in sorted(ids, key=lambda c: (self.por_id[c].document_id, self.por_id[c].sequence))]
        self.menciones = {k: v for k, v in self.menciones.items() if k[0] not in ids}
        self.borradores = [b for b in self.borradores if b.chunk_id not in ids]
        self.alias = [a for a in self.alias if not ({a.nombre[0], a.alias[0], a.evidencia[0]} & ids)]
        for c in ids:
            self.frases.pop(c, None)

    def analisis(self, ch: SourceChunk) -> ResultadoStanza:
        """Stanza bajo demanda: una llamada por ventana, reutilizando lo ya analizado."""
        r = self.m.recuperar(ch)
        if r is not None:
            self.diag["reutilizados"] += 1
            return r
        an = self.m.analizador
        if not hasattr(an, "analizar_ventana"):
            r = an.analizar(ch)
            self.m.recordar(ch, r)
            return r
        ventana = self.ventana_de.get(ch.chunk_id, [ch])
        if len(ch.text) > self.m.config.max_caracteres_ventana:
            self.incidencia("ventana_supera_limite", Severidad.aviso, ch, str(len(ch.text)))
        t = time.monotonic()
        res = an.analizar_ventana(ventana)
        self.diag["ventanas"].append({
            "idioma": ch.language, "fragmentos": len(ventana), "caracteres": sum(len(c.text) for c in ventana),
            "segundos": round(time.monotonic() - t, 2), "rss_pico_mib": rss_pico_mib(),
            "cadenas": len(next(iter(res.values())).cadenas) if res else 0,
            "ceros": sum(len(x.ceros) for x in res.values())})
        for c in ventana:
            if c.chunk_id in res:
                self.m.recordar(c, res[c.chunk_id])
        return res[ch.chunk_id]

    def fallar(self, ch: SourceChunk, code: str, detalle: str = "", retryable: bool = False) -> None:
        self.fallidos.append(ch.chunk_id)
        self.incidencia(code, Severidad.error, ch, detalle, retryable)

    def fragmento_e(self, ch: SourceChunk) -> dict | None:
        """Stanza y llamada de extracción (ER): entidades y alias ya anclados; los hechos se
        devuelven en el estado para `fragmento_r`. None si falló."""
        if ch.vault_id != self.vault:
            self.fallar(ch, "fragmento_de_otra_boveda")
            return None
        if not ch.text:
            self.fallar(ch, "fragmento_visual_no_soportado")
            return None
        if self.pre is not None:
            st, motivo = (None, self.motivo_pre) if self.motivo_pre else self.pre.resultado(ch)
            if st is None:
                # Fase 2 sin su fase 1: pendiente para la fase lingüística, nunca procesado.
                self.pendientes.append(ch.chunk_id)
                self.incidencia("stanza_no_disponible", Severidad.aviso, ch, motivo, retryable=True)
                return None
            self.diag["reutilizados"] += 1
        elif self.m.analizador is None:
            self.fallar(ch, "stanza_no_disponible", retryable=True)
            return None
        else:
            try:
                st = self.analisis(ch)
            except Exception as e:  # modelo ausente, memoria…: incidencia, nunca éxito fingido
                self.fallar(ch, "stanza_no_disponible", type(e).__name__, retryable=True)
                return None
        for d in sorted(set(st.degradaciones)):
            self.incidencia("degradacion_linguistica", Severidad.aviso, ch, d)
        for c in st.cadenas:                       # copia: el análisis puede estar en la caché
            self.cadenas.setdefault(c.clave, list(c.menciones))

        locales: dict[tuple, MentionCandidate] = {m.clave: m for m in st.menciones}
        pron = {(m.inicio, m.fin) for m in st.menciones if m.pronominal}
        registrar = _registrador(ch, locales, pron)

        # Ronda 6d (decisión del organizador, orden §5): una sola llamada de extracción (ER) con
        # entidades, alias y hechos; la modalidad de dos pasadas (E+R) se retiró.
        contexto, ids = self.pistas_er(st, ch)
        pe = self.pasada("ER", ch, contexto)
        if not pe.ok and pe.codigo == "presupuesto_agotado":
            # Tercera revisión: agotar el presupuesto (p. ej. `--max-tokens`) durante la extracción deja el
            # fragmento PENDIENTE (reintentable), no fallido, y no se extrae nada más.
            self.presupuesto_agotado = self.agotado = True
            self.incidencia("presupuesto_agotado", Severidad.aviso, ch, retryable=True)
            self.pendientes.append(ch.chunk_id)
            return None
        if not pe.ok:
            self.fallar(ch, pe.fallo.value, "pasada ER" + (f": {pe.detalle}" if pe.detalle else ""),
                        pe.fallo in _REINTENTABLES)
            return None
        # M6 (tercera revisión, regla definitiva): las filas recuperadas siguen el camino normal (misma verificación).
        self.diag["reintentos_extraccion"] = self.diag.get("reintentos_extraccion", 0) + pe.reintentos
        if pe.perdidas:
            # Respuesta terminada (la lista se cierra) con filas rotas: se publican las buenas, sin reintento.
            self.incidencia("filas_perdidas", Severidad.aviso, ch, f"{pe.perdidas} fila(s) rota(s)")
        if pe.cortadas:
            # Siguió cortada tras el reintento (o no cabía): puede faltar conocimiento del fragmento.
            self.incidencia("respuesta_cortada", Severidad.error, ch,
                            f"{pe.recuperadas_de_cortadas} fila(s) recuperada(s); puede faltar conocimiento",
                            retryable=True)
        descartes_e = Counter()
        pe.extracciones = self.normalizar_listas(ch, pe.extracciones, descartes_e)
        hechos = []
        for ex in pe.extracciones:
            if ex.extraction_class in ("afirmacion", "regla", "evento"):
                try:
                    hechos.append(sustituir_ids(ex, ids))
                except _ERRORES_DE_ELEMENTO as e:
                    self.malformado(ch, ex.extraction_class, e, descartes_e)
        pe.extracciones = [ex for ex in pe.extracciones if ex.extraction_class not in ("afirmacion", "regla", "evento")]
        asig_e, alias_ch = AsignadorApariciones(ch.text), []
        for ex in pe.extracciones:
            try:
                self.elemento_e(ch, ex, asig_e, registrar, alias_ch, descartes_e, st)
            except _ERRORES_DE_ELEMENTO as e:
                self.malformado(ch, ex.extraction_class, e, descartes_e)

        clasificar_tramos(list(locales.values()), st.palabras_pos)
        # Nombres (NER/LangExtract) que son el núcleo de un sintagma de una cadena: se
        # añaden a la cadena ya (si el fragmento falla, construir_grupos los ignora).
        for cadena, claves in self.enlazar_nucleos(locales):
            lista = self.cadenas.setdefault(cadena, [])
            lista += [k for k in claves if k not in lista]
        return dict(st=st, locales=locales, registrar=registrar, alias=alias_ch, descartes=descartes_e,
                    hechos=hechos, pron=pron)

    def elemento_e(self, ch: SourceChunk, ex, asig_e, registrar, alias_ch, descartes_e: Counter, st) -> None:
        """Una entidad o un alias de la llamada de extracción (aislado: si falla, solo se pierde él)."""
        descrito = (nombre_descrito(ch.text, ex.extraction_text, st.palabras_pos)
                    if ex.extraction_class == "entidad" else None)
        if descrito is not None:
            nombre, tramos = descrito
            claves = [registrar("le_entidad", i, f, tipo_le=atributo(ex, "tipo_es"), descrita=True) for i, f in tramos]
            self.descritos.setdefault(ch.chunk_id, {})[normalizar(nombre)] = nombre
            # Mismo nombre común con artículo definido en el mismo fragmento: el mismo referente.
            self.cadenas.setdefault(f"descrita:{ch.chunk_id}:{normalizar(nombre)}", claves)
            return
        if ex.extraction_class == "entidad" and ex.extraction_text:
            # Tercera revisión (propiedad «alias rechazado = sin ese alias»): una fila de entidad dice que ESE NOMBRE
            # es una entidad en el fragmento; se registran todas sus apariciones como palabra completa. La posición
            # que LangExtract alinea en orden depende de las filas anteriores (un alias rechazado la movería).
            t, txt = ex.extraction_text, ch.text
            todas = [i for i in apariciones(txt, t)
                     if not (i > 0 and txt[i - 1].isalnum()) and not (i + len(t) < len(txt) and txt[i + len(t)].isalnum())]
            if len(todas) > 1:
                for i in todas:
                    registrar("le_entidad", i, i + len(t), tipo_le=atributo(ex, "tipo_es"))
                return
        a = asig_e.anclar(ex.extraction_text, ex.char_interval.start_pos if ex.char_interval else None)
        if not a.verificado:
            descartes_e[f"anclaje_{a.estado.value}"] += 1
            return
        if a.estado == EstadoAnclaje.tolerante:
            self.anclaje_tolerante(ch, ex, a.inicio, a.fin)
        if ex.extraction_class == "entidad":
            registrar("le_entidad", a.inicio, a.fin, tipo_le=atributo(ex, "tipo_es"))
        elif ex.extraction_class == "alias":
            nom, ali = atributo(ex, "nombre"), atributo(ex, "alias")
            an = cl.anclar_dentro(ch.text, nom or "", a.inicio, a.fin) if nom else None
            if not (an and an.verificado and ali):
                descartes_e["alias_no_localizado"] += 1
                self.incidencia("alias_no_localizado", Severidad.aviso, ch,
                                f"«{(ali or ex.extraction_text or '')[:80]}» como alias de «{(nom or '')[:60]}»")
                return
            piezas = partes_coordinadas(ex.extraction_text or "")
            if len(piezas) >= 3 and set(piezas) <= {nom, *partes_coordinadas(ali)}:
                # B02.4 («don Miguel de Luciá, don Blasco de Alagón, don Rodrigo Lizana y …» con todos como
                # alias del primero): el tramo es solo una enumeración de nombres, sin nada que diga que
                # designan a la misma entidad. No se une ninguno; queda como incidencia.
                descartes_e["alias_enumeracion"] += 1
                self.incidencia("alias_enumeracion", Severidad.aviso, ch, f"«{(ex.extraction_text or '')[:100]}»")
                return
            kn = registrar("le_entidad", an.inicio, an.fin)
            self.alias_de(ch, kn, ali, atributo(ex, "tipo_alias") or "alias", a.inicio, a.fin, registrar, alias_ch,
                          descartes_e, palabras=st.palabras_pos)
        else:
            descartes_e["clase_no_esperada_e"] += 1

    def anclaje_tolerante(self, ch: SourceChunk, ex, ini: int, fin: int,
                          estado: EstadoAnclaje = EstadoAnclaje.tolerante) -> None:
        """B02.4: la cita del modelo difería solo en la forma (o en la flexión: `por_tramo_literal`).
        La evidencia usa el texto original (`ch.text[ini:fin]`); la cita del modelo se conserva aquí,
        en el diagnóstico."""
        clave = {EstadoAnclaje.tolerante: "anclajes_tolerantes", EstadoAnclaje.por_argumentos:
                 "acontecimientos_disparador_no_literal"}.get(estado, "anclajes_por_tramo_literal")
        self.diag.setdefault(clave, []).append(
            {"chunk_id": ch.chunk_id, "clase": ex.extraction_class, "cita_modelo": ex.extraction_text,
             "texto_original": ch.text[ini:fin], "inicio": ini, "fin": fin})

    def fragmento_r(self, ch: SourceChunk, est: dict) -> None:
        """Anclaje de los hechos de la llamada de extracción; incorpora el fragmento entero."""
        st, locales, registrar, alias_ch, descartes = (est["st"], est["locales"], est["registrar"], est["alias"],
                                                       est["descartes"])
        pr = ResultadoPasada("ER", extracciones=est["hechos"])           # devueltos por la llamada única
        referente = self.referente_de(ch, locales, st)
        borr = []
        descritos = self.descritos.get(ch.chunk_id, {})
        if descritos:
            dets = frozenset(normalizar(ch.text[p.inicio:p.fin]) for p in st.palabras_pos if p.upos == "DET")
            pr.extracciones = [sin_articulos(ex, descritos, dets) for ex in pr.extracciones]
        for ex in pr.extracciones:
            try:
                b = self.hecho_r(ch, ex, st, locales, registrar, referente, alias_ch, descartes)
            except _ERRORES_DE_ELEMENTO as e:
                self.malformado(ch, ex.extraction_class, e, descartes)
                continue
            if b is not None:
                borr.append(b)

        # Fragmento completo: se incorpora todo de una vez.
        self.menciones.update(locales)
        self.alias += alias_ch
        self.borradores += borr
        self.frases[ch.chunk_id] = st.frases
        self.palabras[ch.chunk_id] = st.palabras_pos
        self.descartes.update(st.descartes)
        self.descartes.update(descartes)
        self.descartes_de[ch.chunk_id] = Counter(st.descartes) + descartes
        self.procesados.append(ch.chunk_id)

    def hecho_r(self, ch: SourceChunk, ex, st, locales, registrar, referente, alias_ch, descartes: Counter):
        """Un hecho de la llamada de extracción: su borrador o None (aislado: si falla, solo se pierde él)."""
        if ex.extraction_class not in ("afirmacion", "regla", "evento"):
            descartes["clase_no_esperada_r"] += 1
            return None
        estado, cita, ext = cl.anclar_hecho(ch.text, ex, st.frases,
                                            ex.char_interval.start_pos if ex.char_interval else None)
        if cita is None:
            descartes[f"anclaje_{estado.value}"] += 1
            # B02.4: no desaparece; queda como incidencia con la cita del modelo.
            self.incidencia("hecho_sin_cita_localizada", Severidad.aviso, ch,
                            f"{estado.value}: «{(ex.extraction_text or '')[:120]}»")
            return None
        if estado in (EstadoAnclaje.tolerante, EstadoAnclaje.por_tramo_literal, EstadoAnclaje.por_argumentos):
            self.anclaje_tolerante(ch, ex, *(ext or cita), estado=estado)
        intercalables = frozenset(
            cl.slug(ch.text[p.inicio:p.fin]) for p in st.palabras_pos
            if cita[0] <= p.inicio and p.fin <= cita[1] and p.upos in ("ADV", "AUX")
            and p.rasgo("Polarity") != "Neg" and p.rasgo("PronType") != "Neg")
        if ex.extraction_class == "afirmacion" and es_predicado_alias(
                atributo(ex, "predicado_es") or ex.extraction_text,
                [atributo(ex, "sujeto"), *atributo_lista(ex, "objeto"), *atributo_lista(ex, "valor")], intercalables):
            # «conocido como X y Y», «llamado X»: alias de la entidad con su cita, no una relación.
            suj = cl.localizar_extremo(ch.text, atributo(ex, "sujeto"), *cita,
                                       lambda i, f: registrar("le_extremo", i, f), referente, foco=ext)
            if suj and suj.cadena and len(set(suj.claves)) > 1:
                # Ronda 6g («también fue conocido como Roger von Blume…» con el sujeto omitido): la
                # cadena da varias menciones del MISMO texto; el alias se ata al antecedente más
                # cercano, como la evidencia contextual del referente.
                suj.claves = [min(suj.claves, key=lambda k: (k[0] != ch.chunk_id, abs(k[1] - cita[0])))]
            if not suj or len(set(suj.claves)) != 1 or suj.sin_estructura:
                descartes["alias_sin_sujeto_localizado"] += 1
                return None
            # Todos los nombres de la lista, no solo el primero (ronda 6: se perdía «Rutger Blume»).
            nombres = atributo_lista(ex, "objeto") or atributo_lista(ex, "valor")
            self.alias_de(ch, suj.claves[0], "; ".join(nombres), "alias",
                          *cita, registrar, alias_ch, descartes, foco=ext, palabras=st.palabras_pos)
            return None
        b = cl.preparar(ex, ch.chunk_id, ch.text, *cita, lambda i, f: registrar("le_extremo", i, f), referente,
                        ext=ext)
        # B02.4 (organizador, DO-06): un acontecimiento por argumentos con TODOS los argumentos declarados
        # literales en su frase sigue la vía de antes (puede autoaceptarse si el verificador lo sostiene);
        # si alguno no es literal, nunca se autoacepta.
        b.anclaje_no_literal = estado == EstadoAnclaje.por_tramo_literal or (
            estado == EstadoAnclaje.por_argumentos
            and not all(x in ch.text[cita[0]:cita[1]] for x in cl.literales_hecho(ex)))
        if b.motivo:
            descartes[b.motivo] += 1
            return None
        for que in b.no_localizados:
            descartes["extremo_secundario_no_localizado"] += 1
            self.incidencia("extremo_no_localizado", Severidad.aviso, ch,
                            f"{que} en «{(ex.extraction_text or '')[:60]}»")
        for que in b.ambiguos:
            descartes["extremo_secundario_ambiguo"] += 1
            self.incidencia("extremo_ambiguo", Severidad.aviso, ch, f"{que} en «{(ex.extraction_text or '')[:60]}»")
        if b.clase == "afirmacion" and b.objeto is None:
            self.objeto_en_valor(b, ch, locales, st.palabras_pos)
        if b.clase == "afirmacion" and b.objeto is None:
            self.objeto_por_correferencia(b, ch, locales, st)
        return b

    def normalizar_listas(self, ch: SourceChunk, exs: list, descartes: Counter | None = None) -> list:
        """B02.4: ninguna lista se recorta en silencio al primer elemento. En un alias, todos los alias
        («A; B»); en una afirmación o regla con sujetos u objetos en lista, un hecho por combinación (cada
        uno se ancla y se verifica por separado); en cualquier otro campo de valor único, incidencia y el
        campo no se usa (no se adivina cuál de los valores es)."""
        out = []
        for ex in exs:
            try:
                out += self.normalizar_lista(ch, ex)
            except _ERRORES_DE_ELEMENTO as e:
                self.malformado(ch, getattr(ex, "extraction_class", "?"), e, descartes)
        return out

    def normalizar_lista(self, ch: SourceChunk, ex) -> list:
        out = []
        a, cls, multi = dict(ex.attributes or {}), ex.extraction_class, {}
        for k, v in list(a.items()):
            if not isinstance(v, list) or len(v) < 2 or k in _LISTAS_ADMITIDAS:
                continue
            vals = [str(x).strip() for x in v if str(x).strip()]
            if cls == "alias" and k == "alias":
                a[k] = "; ".join(vals)
            elif cls in ("afirmacion", "regla") and k in ("s", "sujeto", "o", "objeto"):
                # Un elemento que es a su vez una coordinación («A y B») son dos nombres.
                multi[k] = [p for v in vals for p in partes_coordinadas(v)]
            else:
                self.incidencia("lista_en_campo_unico", Severidad.aviso, ch,
                                f"{cls}.{k} en «{(ex.extraction_text or '')[:60]}»")
                del a[k]
        combos = [{}]
        for k, vals in multi.items():
            combos = [{**c, k: x} for c in combos for x in vals]
        if len(combos) > MAX_COMBINACIONES_LISTA:
            self.incidencia("lista_demasiado_larga", Severidad.aviso, ch, f"«{(ex.extraction_text or '')[:60]}»")
            self.descartes["lista_demasiado_larga"] += 1
            return out
        for c in combos:
            nuevo = copy.copy(ex)
            nuevo.attributes = {**a, **c}
            out.append(nuevo)
        return out

    def objeto_en_valor(self, b: cl.Borrador, ch: SourceChunk, locales: dict, palabras: list) -> None:
        """Ronda 6g («al servicio de → valor "rey Federico II de Sicilia (hijo de Pedro III…)"»): si el valor
        literal es un nombre propio de entidad, o un sustantivo con ese nombre en aposición, el extremo es esa
        entidad, no el sintagma con sus aposiciones. Solo si hay exactamente una mención así."""
        v = atributo(b.ex, "valor")
        p = ch.text.find(v, b.inicio, b.fin) if v else -1
        if p == -1 or not palabras:
            return
        h = fs.cabeza(palabras, p, p + len(v))
        if h is None:
            return
        cands = []
        for m in locales.values():
            if m.pronominal or m.no_entidad or not m.origen & {"ner", "le_entidad"} \
                    or not (p <= m.inicio and m.fin <= p + len(v)):
                continue
            w = fs.cabeza(palabras, m.inicio, m.fin)
            if w is not None and w.upos == "PROPN" and (w is h or (
                    w.nucleo == (h.inicio, h.fin) and (w.deprel or "").split(":")[0] in ("appos", "flat"))):
                cands.append(m)
        if len(cands) == 1 and cands[0].clave not in b.sujeto.claves:
            m = cands[0]
            b.objeto = cl.Extremo(m.texto, claves=[m.clave])
            self.diag["objeto_en_valor"] = self.diag.get("objeto_en_valor", 0) + 1

    def objeto_por_correferencia(self, b: cl.Borrador, ch: SourceChunk, locales: dict, st: ResultadoStanza) -> None:
        """Ronda 6g («expulsado de → valor "orden"», de «fue expulsado de la orden»): si el valor está dentro de una
        descripción de una cadena de Stanza («la orden») y la cadena tiene un único nombre («Orden del Temple»), el
        objeto es esa entidad, con la frase del nombre como contexto (como el sujeto). La cadena se comprueba
        después en la identidad (sin fusiones indebidas ni homónimos); si se descarta, el hecho vuelve a su
        valor y queda pendiente. Con dos nombres distintos en la cadena, pendiente."""
        v = atributo(b.ex, "valor")
        if not v:
            return
        foco = (b.ext_inicio, b.ext_fin) if b.ext_inicio is not None else (b.inicio, b.fin)
        pos = [p for p in (foco[0] + q for q in cl.apariciones(ch.text[foco[0]:foco[1]], v))]
        if len(pos) != 1:
            pos = [p for p in (b.inicio + q for q in cl.apariciones(b.cita, v))]
        if len(pos) != 1:
            return
        p = pos[0]
        pal = st.palabras_pos
        descr = [m for m in locales.values() if m.cadena and not m.pronominal and not es_nominal(m)
                 and m.inicio <= p and p + len(v) <= m.fin]
        if len(descr) != 1:
            return
        m = descr[0]
        h = fs.cabeza(pal, m.inicio, m.fin)
        if h is None or h.copula or not (p <= h.inicio and h.fin <= p + len(v)):
            # Solo si el valor es el núcleo de la descripción («la orden»), nunca el atributo de una
            # cópula («fue un caballero templario…»): eso es una clasificación del sujeto, no otra entidad.
            return
        nombres = {}
        for k in self.cadenas.get(m.cadena, []):
            n = locales.get(k) if k[0] == ch.chunk_id else self.menciones.get(k)
            if n is not None and not n.pronominal and not n.no_entidad and n.origen & {"ner", "le_entidad"}:
                nombres.setdefault(normalizar(n.texto), []).append(k)
        if len(nombres) != 1:
            if len(nombres) > 1:
                b.bloqueo = b.bloqueo or "objeto_correferencia_ambigua"
            return
        [claves] = nombres.values()
        antecedente = min(claves, key=lambda k: (k[0] != ch.chunk_id, k[1] >= b.inicio, abs(k[1] - b.inicio)))
        frase = self.frase_clave(antecedente, st.frases if antecedente[0] == ch.chunk_id else None)
        nombre = self.texto_de(antecedente) if antecedente[0] != ch.chunk_id else ch.text[antecedente[1]:antecedente[2]]
        b.objeto = cl.Extremo(nombre, claves=[m.clave], cadena=m.cadena, via="descripcion", enlace=m.clave,
                              contexto=[frase], de_valor=True)
        self.diag["objeto_por_correferencia"] = self.diag.get("objeto_por_correferencia", 0) + 1

    def alias_de(self, ch: SourceChunk, nombre: tuple, texto: str, tipo: str, ini: int, fin: int, registrar,
                 destino: list, descartes: Counter, foco: tuple[int, int] | None = None,
                 palabras: list | None = None) -> None:
        """Alias documentado en la cita [ini, fin): cada nombre coordinado («X y Y») es
        un alias distinto, anclado literalmente; nunca el tramo coordinado entero."""
        # Ronda 6d («Alemán, llamado Ricardo de Flor» → alias «llamado Ricardo de Flor»): el verbo de
        # denominación no forma parte del nombre.
        partes = [_DENOMINACION.sub("", p).strip() for p in partes_coordinadas(texto)] if texto else []
        partes = [p for p in partes if p]
        if not partes:
            descartes["alias_no_localizado"] += 1
        for parte in partes:
            aa = cl.anclar_dentro(ch.text, parte, *foco) if foco else None
            if aa is None or not aa.verificado:
                aa = cl.anclar_dentro(ch.text, parte, ini, fin)
            if not aa.verificado or (ch.chunk_id, aa.inicio, aa.fin) == nombre:
                descartes["alias_no_localizado"] += 1
                continue
            if not any(c.isupper() for c in parte):
                descartes["alias_sin_nombre_propio"] += 1     # «señor», «el capitán»: atributo, no alias
                continue
            if palabras and nombre[0] == ch.chunk_id and fs.coordinados(palabras, nombre[1:], (aa.inicio, aa.fin)):
                # B02.4 («los nobles de Aragón don Miguel de Luciá, don Blasco de Alagón…» devuelto como alias
                # de «don Miguel de Luciá»): dos nombres coordinados son personas distintas, no un alias.
                descartes["alias_coordinado"] += 1
                continue
            ka = registrar("le_alias", aa.inicio, aa.fin)
            destino.append(EnlaceAlias(nombre, ka, parte, tipo, (ch.chunk_id, ini, fin)))

    # ------------------------------------------------------------ Stanza -> LangExtract
    def texto_de(self, clave: tuple) -> str:
        ch = self.por_id.get(clave[0])
        return ch.text[clave[1]:clave[2]] if ch else ""

    def enlazar_nucleos(self, locales: dict[tuple, MentionCandidate]) -> list[tuple[str, list[tuple]]]:
        """Las menciones de cadena de Stanza son sintagmas completos («el valeroso
        Amadís»); NER y LangExtract dan el nombre («Amadís»). Se unen a la cadena
        solo si el nombre contiene el núcleo sintáctico del sintagma o una palabra
        en aposición a él («la capitana Irene Valdés»). «La hermana del herrero
        Tomás» no se une a «Tomás»: su núcleo es «hermana»."""
        nominales = [m for m in locales.values() if es_nominal(m)]
        out = []
        for m in locales.values():
            if not m.cadena or es_nominal(m) or m.nucleo is None:
                continue
            puntos = [m.nucleo, *m.aposiciones]
            dentro = [n for n in nominales if m.inicio <= n.inicio and n.fin <= m.fin and n.clave != m.clave
                      and any(n.inicio <= a and b <= n.fin for a, b in puntos)]
            if len({normalizar(n.texto) for n in dentro}) == 1:
                out.append((m.cadena, [n.clave for n in dentro]))
            elif dentro:
                self.descartes["nucleo_ambiguo"] += 1
        return out

    def _cadenas_legibles(self, st: ResultadoStanza, ch: SourceChunk, limite: int = 12) -> list[str]:
        out = []
        for c in st.cadenas:
            textos = []
            for k in self.cadenas.get(c.clave, c.menciones):
                t = self.texto_de(k)
                if t and t not in textos:
                    textos.append(t)
            verbos = [ch.text[z.verbo_inicio:z.verbo_fin] for z in c.ceros
                      if z.chunk_id == ch.chunk_id and z.verbo_inicio is not None]
            if len(textos) + len(verbos) >= 2 and textos:
                linea = " ~ ".join(f"«{t}»" for t in textos[:8])
                if verbos:
                    linea += "; sujeto omitido de: " + ", ".join(f"«{v}»" for v in verbos[:6])
                out.append(linea)
            if len(out) >= limite:
                break
        return out

    def pistas_er(self, st: ResultadoStanza, ch: SourceChunk) -> tuple[str | None, dict[str, str]]:
        """Contexto de Stanza para la llamada de extracción: entidades NER con su tipo y un id corto
        («m1=Roger de Flor (persona)»; en los hechos el modelo puede escribir «@m1», menos salida) y
        cadenas de correferencia. Son pistas: todo lo que devuelva se ancla por código."""
        ner = sorted({(m.texto, (tipo_ner(m.tipo_ner).label_es if m.tipo_ner and tipo_ner(m.tipo_ner) else ""))
                      for m in st.menciones if "ner" in m.origen and m.chunk_id == ch.chunk_id})[:60]
        ids = {f"m{i + 1}": t for i, (t, _) in enumerate(ner)}
        partes = []
        if ner:
            partes.append("Entidades ya detectadas (id=nombre, tipo provisional; pueden faltar otras): "
                          + "; ".join(f"m{i + 1}={t}" + (f" ({e})" if e else "") for i, (t, e) in enumerate(ner)))
        cad = self._cadenas_legibles(st, ch)
        if cad:
            partes.append("Cadenas de correferencia (hipótesis, no hechos): " + " | ".join(cad))
        return ("\n".join(partes) if partes else None), ids

    def referente_de(self, ch: SourceChunk, locales: dict[tuple, MentionCandidate], st: ResultadoStanza):
        """Apoyo estructural para un extremo que no aparece en la cita: un pronombre
        o descripción de una cadena, o un verbo con sujeto omitido de una cadena,
        dentro de la cita, y en esa misma cadena un antecedente con el texto del
        extremo. Solo evidencia contextual: la cita sigue siendo el texto real y la
        frase del antecedente se añade como segunda evidencia."""
        def buscar(literal: str, ini: int, fin: int):
            objetivo = normalizar(literal)
            vias = []
            for m in locales.values():
                if m.cadena and not es_nominal(m) and ini <= m.inicio and m.fin <= fin:
                    vias.append((m.cadena, "pronombre" if m.pronominal else "descripcion", m.clave))
            for z in st.ceros:
                if z.chunk_id == ch.chunk_id and z.verbo_inicio is not None and ini <= z.verbo_inicio and z.verbo_fin <= fin:
                    vias.append((z.cadena, z.origen, (z.verbo_inicio, z.verbo_fin)))
            hallados = {}
            for cadena, via, enlace in vias:
                miembros = [k for k in self.cadenas.get(cadena, []) if normalizar(self.texto_de(k)) == objetivo]
                if miembros:
                    # Ronda 6g: de las vías de una misma cadena, la que no es complemento de otro verbo con
                    # sujeto propio (un sujeto omitido, un «se» o un posesivo, antes que el «le» de «los
                    # templarios le acusaron»).
                    indirecta = via == "pronombre" and self.complemento_de_otro_sujeto(enlace, cadena, st)
                    previo = hallados.get(cadena)
                    if previo is None or (previo[3] and not indirecta):
                        hallados[cadena] = (via, enlace, miembros, indirecta)
            if len(hallados) != 1:
                if len(hallados) > 1:
                    self.descartes["referente_ambiguo"] += 1
                return None
            cadena, (via, enlace, miembros, indirecta) = next(iter(hallados.items()))
            # Ronda 6g: el antecedente que precede a la cita (anáfora) antes que una mención posterior.
            antecedente = min(miembros, key=lambda k: (k[0] != ch.chunk_id, k[1] >= ini, abs(k[1] - ini)))
            frase = self.frase_clave(antecedente, st.frases if antecedente[0] == ch.chunk_id else None)
            return cl.Extremo(literal, claves=sorted(miembros), cadena=cadena, via=via, enlace=enlace,
                              contexto=[frase], indirecto=indirecta)
        return buscar

    def complemento_de_otro_sujeto(self, clave: tuple, cadena: str, st: ResultadoStanza) -> bool:
        """El pronombre depende (complemento o clítico: «le acusaron», «se desarrolló») de una palabra cuyo
        sujeto explícito no es de la cadena: no sostiene el sujeto omitido de otro verbo."""
        pal = st.palabras_pos
        w = next((p for p in pal if p.inicio == clave[1] and p.fin == clave[2]), None)
        if w is None or w.nucleo is None or (w.deprel or "").startswith("nsubj"):
            return False
        de_cadena = {(k[1], k[2]) for k in self.cadenas.get(cadena, []) if k[0] == clave[0]}
        for p in pal:
            if p.nucleo == w.nucleo and (p.deprel or "").startswith("nsubj"):
                if not any(a <= p.inicio and p.fin <= b for a, b in de_cadena):
                    return True
        return False

    def frase_clave(self, clave: tuple, frases: list | None = None) -> tuple[str, int, int]:
        """Frase (local a su fragmento) que contiene una mención; los fragmentos aún
        en curso se buscan en su análisis de Stanza. Ronda 6g: el fragmento en curso pasa sus frases
        (con el análisis precalculado no está en la caché y la «frase» era solo el nombre)."""
        frases = frases if frases is not None else self.frases.get(clave[0])
        if frases is None:
            r = self.m.recuperar(self.por_id[clave[0]]) if clave[0] in self.por_id else None
            frases = r.frases if r else []
        for a, b in frases:
            if a <= clave[1] and clave[2] <= b:
                return clave[0], a, b
        return clave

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

    @staticmethod
    def id_alias(a: EnlaceAlias) -> tuple:
        return (a.nombre, a.alias, a.evidencia, a.texto_alias)

    def verificar_alias(self) -> None:
        """T1 (tercera revisión): cada enlace de alias es un elemento propio («X» también se llama «Y», con la cita
        que lo documenta y la frase del nombre) y se verifica ANTES de agrupar, agrupado por el fragmento de su
        cita. Sin veredicto «sustenta» no entra en el agrupamiento (y su fragmento, si faltó el veredicto, queda
        pendiente). El veredicto se guarda por elemento: no depende del ancla ni del orden de aparición."""
        elems, de = [], {}
        for a in self.alias:
            ia = self.id_alias(a)
            if ia in self.alias_excluidos:
                continue
            nombre = self.menciones.get(a.nombre)
            cev = self.por_id.get(a.evidencia[0])
            if nombre is None or cev is None:
                self.alias_excluidos.add(ia)
                continue
            citas = [cev.text[a.evidencia[1]:a.evidencia[2]]]
            fa, fb = self.frase_de(nombre)
            frase_nombre = self.por_id[nombre.chunk_id].text[fa:fb]
            if frase_nombre not in citas[0]:
                citas.append(frase_nombre)
            i = f"a{len(elems)}"
            de[i] = (ia, a.evidencia[0], nombre.chunk_id)
            elems.append((a.evidencia[0], Elemento(i, f"«{nombre.texto}» también se llama «{a.texto_alias}»", citas)))
        por_chunk: dict[str, list[Elemento]] = {}
        for c, e in elems:
            por_chunk.setdefault(c, []).append(e)
        for c, es in por_chunk.items():
            ver = self.verificar(es, self.por_id[c].privacy, chunks_de=lambda i: {de[i][1], de[i][2]})
            for e in es:
                if ver.get(e.id_local) != "sustenta":
                    self.alias_excluidos.add(de[e.id_local][0])

    def excluir_alias(self) -> None:
        """N1: quita los alias rechazados y, si una mención solo existía por ellos, la mención misma (sin el
        alias, el modelo no la habría dado). Lo demás queda exactamente como si el alias no se hubiera extraído."""
        fuera = [a for a in self.alias if self.id_alias(a) in self.alias_excluidos]
        if not fuera:
            return
        self.alias = [a for a in self.alias if self.id_alias(a) not in self.alias_excluidos]
        quedan = {a.alias for a in self.alias}
        for a in fuera:
            m = self.menciones.get(a.alias)
            if m is None or a.alias in quedan:
                continue
            if m.origen <= {"le_alias"}:
                del self.menciones[a.alias]
            else:
                m.origen.discard("le_alias")
        self.descartes["alias_no_sustentado"] += len(fuera)

    def citas_grupo(self, g: Grupo, n: int = 2) -> list[str]:
        out = []
        for m in g.nominales[:n]:
            a, b = self.frase_de(m)
            out.append(self.por_id[m.chunk_id].text[a:b])
        return out

    def identidad(self):
        self.contenedor = {}
        exentas = {k for b in self.borradores if b.clase == "regla" for e in cl.extremos_de(b) for k in e.claves}
        for cid in {k[0] for k in self.menciones}:
            self.contenedor.update(clasificar_tramos([m for k, m in self.menciones.items() if k[0] == cid],
                                                     self.palabras.get(cid, []), exentas))
        for m in self.menciones.values():
            if m.no_entidad:
                self.descartes[m.no_entidad] += 1
        self.nombres_cortos = nombres_cortos_de_persona(list(self.menciones.values()))
        # Ronda 6c («su padre fue Alemán, llamado Ricardo…» como alias «Alemán» de Ricardo): el
        # predicado de una cópula es un atributo, nunca otro nombre de la entidad.
        antes = len(self.alias)
        self.alias = [a for a in self.alias if "predicado_nominal" not in
                      {getattr(self.menciones.get(k), "no_entidad", None) for k in (a.nombre, a.alias)}]
        if len(self.alias) != antes:
            self.descartes["alias_predicado_nominal"] += antes - len(self.alias)
        self.verificar_alias()
        if self.alias_excluidos:
            self.excluir_alias()
        aristas_g: list = []
        grupos, descartadas = construir_grupos(list(self.menciones.values()), self.cadenas, self.alias,
                                               self.apartables(), aristas_g)
        self.cadenas_descartadas = descartadas
        if descartadas:
            self.descartes["cadena_incompatible"] += len(descartadas)
        # Audiencias (24-12-2026): cada grupo se parte en piezas de una sola audiencia (nivel de la región citada y,
        # en personaje, grupo o usuario, el documento). En un lote de un solo nivel no cambia nada.
        aud_m = {k: self.audiencia_tramo(k) for k in self.menciones}
        grupos, internas = partir_por_audiencia(grupos, aud_m, self.audiencia_tramo, aristas_g)
        self.pieza_de = {m.clave: g.clave for g in grupos for m in g.menciones}
        nominales = [g for g in grupos if g.ancla is not None]
        self.aud_pieza = {g.clave: aud_m[g.ancla.clave] for g in nominales}
        self.equivalencias = []
        self.multi_audiencia = False
        self.vistas_lectores: list[frozenset] = []
        tipos = {g.clave: self.tipo_grupo(g) for g in nominales}
        candidatos: dict[str, list[EntityCandidate]] = {}
        aud_pub: dict[str, Audiencia] = {}
        amb_pub: dict[str, str | None] = {}
        busqueda_ok = True
        lk = self.ctx.lookup
        perfiles: dict[str, tuple] = {}
        for g in nominales:
            chs = {m.chunk_id for m in g.menciones}
            perfil = EntityProfile(
                name=g.nombre, entity_type=tipos[g.clave] if tipos[g.clave] != SIN_CLASIFICAR else None,
                aliases=sorted({m.texto for m in g.nominales if m.texto != g.nombre})[:20],
                context=self.citas_grupo(g, 3), language=self.por_id[g.ancla.chunk_id].language,
                privacy=self.privacidad(chs))
            # E2: cada pieza pregunta con el alcance de SU audiencia, nunca con el del lote ni el más amplio.
            alcance, nivel_q = self.alcance_de(self.aud_pieza[g.clave])
            try:
                if hasattr(lk, "find_contextual"):
                    cands = lk.find_contextual(self.vault, perfil, self.m.config.limite_candidatos, alcance=alcance)
                else:
                    cands = lk.find(self.vault, [g.nombre, *perfil.aliases], self.m.config.limite_candidatos,
                                    alcance=alcance)
            except Exception as e:
                if es_pasajera(e):       # p. ej. la guarda deniega cargar E5: el trabajo espera, no se degrada
                    raise
                busqueda_ok = False
                self.incidencia("busqueda_no_disponible", Severidad.error, detalle=type(e).__name__, retryable=True)
                cands = []
            perfiles[g.clave] = (perfil, nivel_q, {c.entity_id for c in cands})
            cands = [c for c in cands if self.candidata_en_alcance(c)]
            fuera = [c for c in cands if c.nivel_visibilidad is not None
                     and comparar_restriccion(c.nivel_visibilidad, nivel_q) not in ("menor", "igual")]
            if fuera:
                self.descartes["candidata_fuera_de_su_audiencia"] += len(fuera)
                cands = [c for c in cands if c not in fuera]
            cands = self.acotar_semanticas([c for c in cands if not self.semantica_incompatible(g, tipos[g.clave], c)])
            propios = []
            for c in cands:
                if vault_de(c.entity_id) != self.vault:
                    self.incidencia("candidato_de_otra_boveda", Severidad.error)
                    continue
                c = c.model_copy(update={"evidences": [e for e in c.evidences if vault_de(e.evidence_id) == self.vault]})
                propios.append(c)
                aud_pub[c.entity_id] = audiencia(c.nivel_visibilidad, "")
                amb_pub[c.entity_id] = c.ambito_id
            candidatos[g.clave] = propios
        # Decisión del organizador sobre «separado entre lotes»: el orden de ingesta no cambia el resultado. Cada
        # pieza consulta también con el alcance de los demás lectores reales; lo que solo encuentra uno de esos
        # alcances queda como enlace (`LNK`) que solo ve quien ve ese nivel: los permisos se aplican antes de recuperar
        # y a la pieza nunca le llega lo que su propia audiencia no ve.
        self.enlace_pub: dict[tuple, set[str]] = {}
        self.version_lnk: dict[str, EntityCandidate] = {}      # cada enlace, con lo que ve su lector
        aud_lnk: dict[str, Audiencia] = {}
        if busqueda_ok and self.ctx.ambito is not None:
            for g in nominales:
                perfil, nivel_q, vistos = perfiles[g.clave]
                otras = self.candidatas_de_otros_lectores(g, perfil, nivel_q, vistos, tipos[g.clave])
                if otras is None:
                    busqueda_ok = False
                    break
                for c, enlaces, aud_c in otras:
                    candidatos[g.clave].append(c)
                    aud_pub.setdefault(c.entity_id, aud_c)
                    amb_pub.setdefault(c.entity_id, c.ambito_id)
                    for n, version in enlaces:
                        z = f"{LNK}{g.clave}|{c.entity_id}|{n}"
                        aud_lnk[z] = audiencia(*n.split("|", 1)) if "|" in n else audiencia(n, "")
                        self.enlace_pub.setdefault((g.clave, c.entity_id), set()).add(z)
                        self.version_lnk[z] = version

        # Pares a verificar: publicados con evidencia, y del lote con nombre o alias común.
        elementos, mapa_pub, mapa_lote = [], {}, {}
        self.mismas_descritas: set[tuple[str, str]] = set()
        self.mapa_lnk: dict[str, tuple] = {}
        for g in nominales:
            for c in candidatos[g.clave]:
                zs = self.enlace_pub.get((g.clave, c.entity_id))
                # Revisión (1): lo que trae la consulta de otro lector se pregunta POR ENLACE, con la versión que ve
                # su lector; el veredicto se guarda por enlace.
                if zs is None and self.mismo_descrito(g, c):
                    self.mismas_descritas.add((g.clave, c.entity_id))
                    continue
                for z, v in ([(None, c)] if zs is None else [(z, self.version_lnk[z]) for z in sorted(zs)]):
                    if not v.evidences:
                        continue   # sin evidencia verificable no se confirma por esta vía
                    i = f"p{len(elementos)}"
                    if z is None:
                        mapa_pub[i] = (g.clave, c.entity_id)
                    else:
                        self.mapa_lnk[i] = (g.clave, c.entity_id, z)
                    elementos.append(Elemento(i, f"«{g.nombre}» (este documento) y «{v.preferred_label}» "
                                                 f"({v.entity_type.label_es}, ya publicada)",
                                              self.citas_grupo(g), [e.quote for e in v.evidences[:3]]))
        # Pares del lote con nombre común o variante gráfica. Ronda 4: los grupos con el
        # MISMO nombre se verifican juntos (un elemento con una cita de cada grupo, hasta
        # `MAX_GRUPO_IDENTIDAD`, y «misma» solo si TODAS designan a la misma entidad) en
        # vez de en todos sus pares (coste cuadrático). Si el veredicto no es «misma», se
        # verifican sus pares como antes. Las variantes gráficas siguen por pares.
        internos = {frozenset((e.a, e.b)) for e in internas}
        pares_lote, pendientes_par, grupos_nombre = [], [], {}
        homonimos: dict[tuple, tuple] = {}
        nombres_g = [g.nombres() for g in nominales]
        en_nombre: dict[str, set[str]] = {}            # claves ya puestas en cada `grupos_nombre` (sin recorrer la lista)
        for i, j in self.pares_por_nombre(nominales):   # ya con un nombre en común o variante gráfica
            a, b = nominales[i], nominales[j]
            if frozenset((a.clave, b.clave)) in internos:
                continue          # dos piezas del mismo grupo: las une su propio enlace, con sus audiencias
            pares_lote.append((a.clave, b.clave))
            comun = sorted(nombres_g[i] & nombres_g[j])
            en_frase = self.homonimos_en_frase(a, b) if comun else None
            if en_frase:
                # M3 (revisión independiente): el mismo nombre dos veces en una frase, sin cadena de Stanza
                # que las una («Aldo Ferro, hijo de Aldo Ferro…»): no entran en la pregunta conjunta del
                # nombre; se preguntan como par y la petición dice cuál de las dos apariciones es cada una.
                homonimos[(a.clave, b.clave)] = en_frase
                pendientes_par.append((a, b))
            elif comun:
                ya = en_nombre.setdefault(comun[0], set())
                for x in (a, b):
                    if x.clave not in ya:
                        ya.add(x.clave)
                        grupos_nombre.setdefault(comun[0], []).append(x)
            else:
                pendientes_par.append((a, b))
        por_clave = {g.clave: g for g in nominales}
        # M4: la privacidad de la petición es la más restrictiva entre los fragmentos y las candidatas citadas.
        priv_id = max([self.privacidad(self.procesados)] + [c.privacy for g in nominales for c in candidatos[g.clave]
                                                            if c.evidences], key=_ORDEN_PRIVACIDAD.index)
        aud_atomos = {**self.aud_pieza, **{PUB + e: a for e, a in aud_pub.items()}, **aud_lnk}
        # Un solo lector decide si todo lector que ve alguna pieza las ve todas, y todas las publicadas y enlaces
        # (p. ej. un lote sin clasificar con una publicada general: los demás solo ven la publicada). Entonces su
        # decisión es la de un solo nivel y va por ese camino: las mismas peticiones (CI de d748262e).
        if len(set(aud_atomos.values())) > 1 and not self.decide_uno_solo(aud_atomos, amb_pub):
            self.multi_audiencia = True
            res = self.identidad_por_audiencias(nominales, tipos, candidatos, elementos, mapa_pub, mapa_lote,
                                                pares_lote, pendientes_par, grupos_nombre, homonimos, internas,
                                                aud_atomos, priv_id, amb_pub)
            return grupos, tipos, res, busqueda_ok
        unica = frozenset(aud_atomos.values())
        mapa_conj: dict[str, list[str]] = {}
        vlote: dict[tuple, str] = {}

        def par(x, y) -> tuple:
            return tuple(sorted((por_clave[x].ancla.clave, por_clave[y].ancla.clave)))
        transitiva = self.misma_transitiva(lambda k: self.memo_visible(unica, k))

        def deducido(x, y) -> str | None:
            """T2: veredicto del par ya decidido, o «misma» deducida por transitividad de «misma» (nunca a través de
            un componente con un «distinta»: eso es conflicto, no unión)."""
            k = par(x, y)
            return (self.memo_par.get(k) if self.memo_visible(unica, k) else None) or transitiva(*k)
        for nombre, gs in grupos_nombre.items():
            gs = sorted(gs, key=lambda g: (g.ancla.chunk_id, g.ancla.inicio))
            ancla, resto = gs[0], gs[1:]
            for k in range(0, len(resto), self.MAX_GRUPO_IDENTIDAD - 1):
                miembros = [ancla, *resto[k:k + self.MAX_GRUPO_IDENTIDAD - 1]]
                if all(deducido(x.clave, y.clave) for x in miembros for y in miembros if x is not y):
                    for x in miembros:              # A4/T2: ya decidido, par a par (o por transitividad), antes
                        for y in miembros:
                            if x is not y:
                                vlote[(x.clave, y.clave)] = deducido(x.clave, y.clave)
                    continue
                j = f"n{len(elementos)}"
                mapa_conj[j] = [g.clave for g in miembros]
                elementos.append(Elemento(j, f"Las {len(miembros)} citas nombran «{ancla.nombre}»: ¿designan todas "
                                             f"a la misma entidad?", [self.citas_grupo(g, 1)[0] for g in miembros]))
        por_grupo = {g.clave: {m.chunk_id for m in g.menciones} for g in nominales}

        def anadir_par(a: Grupo, b: Grupo) -> None:
            v = deducido(a.clave, b.clave)
            if v is not None:
                vlote[(a.clave, b.clave)] = vlote[(b.clave, a.clave)] = v
                return
            j = f"l{len(elementos)}"
            mapa_lote[j] = (a.clave, b.clave)
            elementos.append(self.elemento_par(j, a, b, homonimos))

        for a, b in pendientes_par:
            anadir_par(a, b)

        def chunks_de(i):
            if i in mapa_pub:
                return por_grupo[mapa_pub[i][0]]
            if i in self.mapa_lnk:
                return por_grupo[self.mapa_lnk[i][0]]
            if i in mapa_conj:
                return set().union(*(por_grupo[g] for g in mapa_conj[i]))
            a, b = mapa_lote[i]
            return por_grupo[a] | por_grupo[b]
        ver = self.verificar(elementos, priv_id, identidad=True, chunks_de=chunks_de)
        for i, v in ver.items():
            if i in mapa_conj and v == "misma":
                for x in mapa_conj[i]:
                    for y in mapa_conj[i]:
                        if x != y:
                            vlote[(x, y)] = "misma"
                            self.recordar_par(par(x, y), "misma", unica)
        # Grupos sin «misma» (o sin respuesta válida): sus pares, uno a uno.
        n0 = len(elementos)
        for i, miembros in mapa_conj.items():
            if i in ver and ver[i] != "misma":
                for k, x in enumerate(miembros):
                    for y in miembros[k + 1:]:
                        if (x, y) not in vlote:
                            anadir_par(por_clave[x], por_clave[y])
        if len(elementos) > n0:
            ver.update(self.verificar(elementos[n0:], priv_id, identidad=True, chunks_de=chunks_de))
        vpub = self.veredictos_publicadas(ver, mapa_pub, candidatos, por_clave)
        vpub.update(self.veredictos_enlaces(ver, por_clave))           # un solo lector: los ve todos
        for i, v in ver.items():
            if i in mapa_lote:
                a, b = mapa_lote[i]
                vlote[(a, b)] = vlote[(b, a)] = v
                self.recordar_par(par(a, b), v, unica)
        res = decidir(nominales, tipos, candidatos, vpub, vlote, pares_lote)
        return grupos, tipos, res, busqueda_ok

    # ------------------------------------------------------------ audiencias (24-12-2026)
    @staticmethod
    def pares_por_nombre(nominales) -> list[tuple[int, int]]:
        """Pares (i, j), i < j, de grupos con algún nombre en común o variante gráfica, en el orden del recorrido
        de siempre (todos los pares). Medida de 500 fragmentos (organizador): el recorrido de todos los pares de
        grupos con `variante_grafica` era cuadrático. Ahora se compara cada par de nombres distintos una vez y solo
        se recorren los pares de grupos que comparten un nombre o una variante: el mismo resultado y el mismo orden."""
        nombres = [g.nombres() for g in nominales]
        por_nombre: dict[str, list[int]] = {}
        for i, ns in enumerate(nombres):
            for n in ns:
                por_nombre.setdefault(n, []).append(i)
        unicos = sorted(por_nombre)
        vg: dict[tuple, bool] = {}
        pares: set[tuple[int, int]] = set()
        for p, x in enumerate(unicos):
            for y in unicos[p:]:
                vg[(x, y)], vg[(y, x)] = variante_grafica(x, y), variante_grafica(y, x)
                if vg[(x, y)] or vg[(y, x)]:
                    for i in por_nombre[x]:
                        for j in por_nombre[y]:
                            if i != j:
                                pares.add((min(i, j), max(i, j)))
        # La condición exacta de siempre (nombre de a, nombre de b, en ese orden), con lo ya calculado.
        return [(i, j) for i, j in sorted(pares) if any(vg[(x, y)] for x in nombres[i] for y in nombres[j])]

    def audiencia_tramo(self, t) -> Audiencia:
        """Audiencia de lo citado en (fragmento, inicio, fin): el nivel de su región (§5.2) y, en personaje, grupo
        o usuario, el documento (E1: cada documento de esos niveles es su propia audiencia)."""
        from s9k_contrato.validacion import _nivel_region
        ch = self.por_id.get(t[0])
        if ch is None:
            return audiencia(NivelVisibilidad.pendiente_clasificacion, "")
        return audiencia(_nivel_region(ch, ubicacion_visual(ch, t[1], t[2])[0]), ch.document_id)

    def alcance_de(self, a: Audiencia):
        """E2: alcance de la consulta a B para una audiencia, y el nivel con que se filtra. `AlcanceConsulta` no tiene
        destinatario: para personaje y grupo se usa `partida` (lo más cerrado común que no incluye lo de otro
        personaje o grupo) y para usuario `general` (usuario solo está por encima de general)."""
        nivel = NivelVisibilidad(a.nivel)
        if a.destinatario:
            nivel = NivelVisibilidad.general if nivel == NivelVisibilidad.usuario else NivelVisibilidad.partida
        if self.nivel_lote is not None and comparar_restriccion(self.nivel_lote, nivel) in ("menor", "igual"):
            nivel = self.nivel_lote                # nunca más amplio que el lote (y el mismo alcance si coincide)
        amb = self.ctx.ambito
        if amb is None:
            return None, nivel
        if nivel == self.nivel_lote:
            return self.alcance, nivel
        return AlcanceConsulta.de_ambito(amb, nivel), nivel

    def memo_visible(self, vista: frozenset, k) -> bool:
        """Un veredicto recordado solo sirve a quien ve todas sus citas."""
        auds = self.memo_aud.get(k)
        return auds is None or all(ve_vista(vista, a) for a in auds)

    def recordar_par(self, k, v, auds, citas=()) -> None:
        self.memo_par[k] = v
        self.memo_aud[k] = frozenset(auds)
        self.memo_citas[k] = tuple(citas)

    def elemento_par(self, j: str, a: Grupo, b: Grupo, homonimos: dict) -> Elemento:
        hf = homonimos.get((a.clave, b.clave)) or homonimos.get((b.clave, a.clave))
        if hf:
            (ma, na), (mb, nb) = hf
            texto = (f"«{ma.texto}» ({na}.ª aparición de ese nombre en la cita) y «{mb.texto}» "
                     f"({nb}.ª aparición de ese nombre en la misma cita)")
            cita = self.por_id[ma.chunk_id].text[slice(*self.frase_de(ma))]
            return Elemento(j, texto, [cita], [cita])
        return Elemento(j, f"«{a.nombre}» y «{b.nombre}»", self.citas_grupo(a), self.citas_grupo(b))

    def mismo_descrito(self, g: Grupo, c: EntityCandidate) -> bool:
        """«el zorro» de un fragmento y «el zorro» ya publicado del MISMO documento son el mismo: es lo que dice el
        artículo definido. En otro documento puede ser otro zorro, y se verifica como cualquier identidad."""
        nominales = g.nominales
        docs = {self.por_id[m.chunk_id].document_id for m in nominales}
        return (bool(nominales) and all(m.descrita for m in nominales)
                and normalizar(c.preferred_label) == normalizar(g.nombre)
                and any(e.document_id in docs for e in c.evidences))

    def veredictos_publicadas(self, ver, mapa_pub, candidatos, por_clave) -> dict:
        vpub = {mapa_pub[i]: v for i, v in ver.items() if i in mapa_pub}
        vpub.update({k: Veredicto.misma for k in self.mismas_descritas if k[0] in por_clave})
        for (gk, eid), v in list(vpub.items()):
            if v != Veredicto.misma:
                continue
            c = next((x for x in candidatos.get(gk, []) if x.entity_id == eid), None)
            if c is not None and c.retrieved_by and not set(c.retrieved_by) - {"semantica"} \
                    and not nombres_compatibles(c, por_clave[gk]):
                vpub[(gk, eid)] = Veredicto.insuficiente
                if (gk, eid) not in getattr(self, "enlace_pub", {}):      # sin rastro de lo de otro lector
                    self.descartes["identidad_semantica_sin_nombre_comun"] += 1
        return vpub

    def veredictos_enlaces(self, ver: dict, por_clave: dict, V=None) -> dict:
        """Veredicto de cada (pieza, publicada) que llega por enlaces, con los enlaces que ve V (todos si None): uno
        «distinta» manda; si no, uno «misma» (cada enlace se preguntó con lo que ve su lector, que V ve entero); si no,
        insuficiente. Una «misma» solo semántica sin nombre compatible no une (sin contarlo: sin rastro)."""
        por_par: dict[tuple, list] = {}
        for i, (gk, eid, z) in self.mapa_lnk.items():
            if V is None or z in V:
                por_par.setdefault((gk, eid), []).append((ver.get(i), z))
        out = {}
        for k, vs in por_par.items():
            vals = {v for v, _ in vs}
            if Veredicto.distinta in vals:
                out[k] = Veredicto.distinta
            elif Veredicto.misma in vals:
                z = next(z for v, z in sorted(vs, key=lambda t: t[1]) if v == Veredicto.misma)
                c = self.version_lnk[z]
                out[k] = Veredicto.misma if not (c.retrieved_by and not set(c.retrieved_by) - {"semantica"}
                                                 and not nombres_compatibles(c, por_clave[k[0]])) \
                    else Veredicto.insuficiente
            else:
                out[k] = Veredicto.insuficiente
        return out

    def tramo_cita(self, c) -> tuple[int, int]:
        """Una cita de arista es una mención (se cita su frase) o un tramo literal (la cita de un alias)."""
        m = self.menciones.get(c)
        return self.frase_de(m) if m is not None else (c[1], c[2])

    def frases_pieza(self, g: Grupo, n: int = 2) -> tuple:
        """Tramos de las citas de una pieza (las mismas que `citas_grupo`)."""
        return tuple((m.chunk_id, *self.frase_de(m)) for m in g.nominales[:n])

    def identidad_por_audiencias(self, nominales, tipos, candidatos, elementos, mapa_pub, mapa_lote, pares_lote,
                                 pendientes_par, grupos_nombre, homonimos, internas, aud, priv_id, amb_pub):
        """Lote con varias audiencias. Las vistas son los lectores reales (`lectores.vistas_de_lectores`, con la
        decisión de visibilidad del contrato): cada una decide con SU evidencia, como si el lote fuera solo suyo.

        - Herencia: una vista hereda los veredictos de sus madres (las vistas contenidas en ella) y solo pregunta por
          lo que toca a una pieza que ninguna madre veía. Si dos madres discrepan en un par, la hija no lo une (queda
          separado, y la madre que lo unía lo propone como equivalencia).
        - Preguntas: por nombre, las tandas de siempre sobre lo que la vista ve (ancla y grupos de cinco), con el
          ancla en lo ya visto; solo se pregunta la tanda con alguna pieza nueva (y, si no es «misma», sus pares con
          algo nuevo). Cota por vista y nombre: min(nuevas, ⌈visibles/5⌉) conjuntas más esos pares; cada pieza es
          nueva solo en las vistas mínimas que la contienen (normalmente una), no K·G. E4: lo que preguntan las vistas
          con madre se cuenta aparte (`identidad_por_audiencia`). Sin presupuesto, sin veredicto: pendiente.
        - `identity.combinar_vistas` une por capas y deja como equivalencia lo que no puede unir."""
        por_clave = {g.clave: g for g in nominales}
        vistas = self.vistas_de(aud, amb_pub)
        self.vistas_lectores = vistas
        mad = madres(vistas)
        prof: dict = {}
        for V in vistas:                                   # de menos a más átomos: las madres van antes
            prof[V] = 1 + max((prof[M] for M in mad[V]), default=-1)
        vieja = {V: frozenset().union(*mad[V]) if mad[V] else frozenset() for V in vistas}
        orden_anc = {g.clave: (g.ancla.chunk_id, g.ancla.inicio) for g in nominales}
        auds_de = {V: {aud[z] for z in V} for V in vistas}
        vl: dict = {V: {} for V in vistas}                # veredicto de cada par para cada vista
        fuente: dict = {V: {} for V in vistas}            # y la arista que lo sostiene (citas y audiencias)

        def poner(V, x, y, v, auds, citas):
            vl[V][(x, y)] = vl[V][(y, x)] = v
            fuente[V].setdefault(frozenset((x, y)), Arista(x, y, v, frozenset(auds), tuple(citas)))

        def citas_conj(t, x, y) -> tuple:
            """La «misma» conjunta que une x e y se apoya en TODAS las citas de la pregunta (no solo en las de x e y)
            y vale para quien las ve todas (hallazgo 5)."""
            return [self.frases_pieza(por_clave[z], 1)[0] for z in t], {aud[z] for z in t}

        def citas_par(x, y) -> tuple:
            return self.frases_pieza(por_clave[x]) + self.frases_pieza(por_clave[y]), {aud[x], aud[y]}
        por_grupo = {g.clave: {m.chunk_id for m in g.menciones} for g in nominales}
        mapa_conj: dict[str, list[str]] = {}
        conj: dict[tuple, str] = {}
        pedidos: dict[frozenset, str] = {}
        contador = [len(elementos)]
        ver: dict = {}
        uso_extra = {k: 0 for k in ("calls", "prompt_tokens", "completion_tokens")}
        n_extra = 0

        def chunks_de(i):
            if i in mapa_pub:
                return por_grupo[mapa_pub[i][0]]
            if i in self.mapa_lnk:
                return por_grupo[self.mapa_lnk[i][0]]
            if i in mapa_conj:
                return set().union(*(por_grupo[g] for g in mapa_conj[i]))
            a, b = mapa_lote[i]
            return por_grupo[a] | por_grupo[b]

        def atomos_de(i) -> set:
            if i in mapa_pub:
                return {mapa_pub[i][0], PUB + mapa_pub[i][1]}
            if i in self.mapa_lnk:
                gk, eid, z = self.mapa_lnk[i]
                return {gk, PUB + eid, z}
            if i in mapa_conj:
                return set(mapa_conj[i])
            return set(mapa_lote[i])

        def verificar(lista: list, extra: bool) -> None:
            """Revisión de b0524464 (2): una llamada por grupo de elementos que ven exactamente los mismos lectores;
            nunca una petición con preguntas de vistas distintas."""
            nonlocal n_extra
            if not lista:
                return
            grupos_l: dict[frozenset, list] = {}
            for e in lista:
                quien = frozenset(k for k, V in enumerate(vistas) if atomos_de(e.id_local) <= V)
                grupos_l.setdefault(quien, []).append(e)
            for parte in grupos_l.values():                 # en el orden de aparición
                antes = self.uso_ver.model_copy()
                ver.update(self.verificar(parte, priv_id, identidad=True, chunks_de=chunks_de))
                # Lo que trae la consulta de otro lector cuenta como pregunta por audiencia (E4).
                de_otro = sum(1 for e in parte if e.id_local in self.mapa_lnk)
                if extra or de_otro:
                    n_extra += len(parte) if extra else de_otro
                    for k in uso_extra:
                        uso_extra[k] += getattr(self.uso_ver, k) - getattr(antes, k)

        def pedir_par(a: str, b: str, destino: list, unico: bool = True) -> None:
            clave = frozenset((a, b))
            if unico and clave in pedidos:
                return
            j = f"l{contador[0]}"
            contador[0] += 1
            if unico:
                pedidos[clave] = j
            mapa_lote[j] = (a, b)
            destino.append(self.elemento_par(j, por_clave[a], por_clave[b], homonimos))
        vpar: dict[frozenset, str] = {}
        tandas: dict = {V: [] for V in vistas}
        primera = True
        for p in sorted(set(prof.values())):
            capa = [V for V in vistas if prof[V] == p]
            conjuntas: list[Elemento] = []
            # 1) Herencia y tandas de cada vista de esta capa.
            for V in capa:
                for M in mad[V]:
                    for (x, y), v in vl[M].items():
                        if x in V and y in V and x < y:
                            otras = {vl[W].get((x, y)) for W in mad[V] if x in W and y in W}
                            if len(otras) == 1:                    # todas las madres que lo ven, de acuerdo
                                vl[V][(x, y)] = vl[V][(y, x)] = v
                                fuente[V].setdefault(frozenset((x, y)), fuente[M][frozenset((x, y))])
                # Coste (CI de d748262e, `--restringidos`): lo que ya se deduce de lo heredado no se pregunta. Si x e y
                # están en un mismo componente de «misma» heredado sin ningún «distinta» dentro (p. ej. dos diarios de
                # personaje unidos cada uno a la misma pieza general), `decidir` los une por ese componente.
                u_her = _Union()
                for (x, y), v in vl[V].items():
                    if v == Veredicto.misma:
                        u_her.union(x, y)
                choque = {u_her.find(x) for (x, y), v in vl[V].items()
                          if v == Veredicto.distinta and u_her.find(x) == u_her.find(y)}

                def deducido(x, y, u_her=u_her, choque=choque) -> bool:
                    return x in u_her.p and y in u_her.p and u_her.find(x) == u_her.find(y) and \
                        u_her.find(x) not in choque

                def par_nuevo(x, y, V=V, deducido=deducido) -> bool:
                    """Un par que ninguna madre ve entero (una pieza nueva, o dos que solo V ve juntas) y que lo
                    heredado no decide ya por transitividad."""
                    return not any(x in M and y in M for M in mad[V]) and not deducido(x, y)
                for nombre, gs in grupos_nombre.items():
                    vis = sorted((g.clave for g in gs if g.clave in V), key=orden_anc.__getitem__)
                    if len(vis) < 2:
                        continue
                    # Las tandas de siempre sobre lo que V ve (ancla y grupos de cinco), con el ancla en lo ya visto
                    # si lo hay: solo se pregunta la tanda que tiene algo nuevo; las demás se heredan.
                    ancla = next((x for x in vis if x in vieja[V]), vis[0])
                    resto = [x for x in vis if x != ancla]
                    for i in range(0, len(resto), self.MAX_GRUPO_IDENTIDAD - 1):
                        t = (ancla, *resto[i:i + self.MAX_GRUPO_IDENTIDAD - 1])
                        nuevos = frozenset(frozenset((x, y)) for k, x in enumerate(t) for y in t[k + 1:]
                                           if par_nuevo(x, y))
                        if not nuevos:
                            continue                               # todo heredado
                        tandas[V].append(("conjunta", t, nuevos))
                        if t not in conj:
                            j = f"n{contador[0]}"
                            contador[0] += 1
                            conj[t] = j
                            mapa_conj[j] = list(t)
                            conjuntas.append(Elemento(
                                j, f"Las {len(t)} citas nombran «{por_clave[t[0]].nombre}»: ¿designan todas a la "
                                   f"misma entidad?", [self.citas_grupo(por_clave[x], 1)[0] for x in t]))
            base = [*elementos, *conjuntas] if primera else conjuntas
            for V in capa:                                         # variantes y homónimos que tocan algo nuevo
                for a, b in pendientes_par:
                    if a.clave in V and b.clave in V and not any(a.clave in M and b.clave in M for M in mad[V]):
                        pedir_par(a.clave, b.clave, base)
            verificar(base, extra=not primera)
            primera = False
            # 2) Pares de las tandas sin «misma» y de las variantes que tocan algo nuevo.
            pares: list[Elemento] = []
            for V in capa:
                for clase, t, nuevos in tandas[V]:
                    v = ver.get(conj[t])
                    if v is None or v == Veredicto.misma:
                        continue
                    for k, x in enumerate(t):
                        for y in t[k + 1:]:
                            if frozenset((x, y)) in nuevos:
                                pedir_par(x, y, pares)
            verificar(pares, extra=p > 0)
            for i, v in ver.items():
                if i in mapa_lote:
                    vpar[frozenset(mapa_lote[i])] = v
            # 3) Lo que cada vista de la capa sabe ahora.
            for V in capa:
                for clase, t, nuevos in tandas[V]:
                    v = ver.get(conj[t])
                    for x in t:
                        for y in t:
                            if x >= y:
                                continue
                            if frozenset((x, y)) not in nuevos:
                                # Lo ya visto se hereda; una «misma» conjunta solo completa lo que la madre no
                                # decidió (con todas las citas de la pregunta: hallazgo 5).
                                if v == Veredicto.misma and vl[V].get((x, y)) not in (Veredicto.misma,
                                                                                     Veredicto.distinta):
                                    vl[V].pop((x, y), None)
                                    fuente[V].pop(frozenset((x, y)), None)
                                    poner(V, x, y, v, *citas_conj(t, x, y)[::-1])
                                continue
                            if v == Veredicto.misma:
                                poner(V, x, y, v, *citas_conj(t, x, y)[::-1])
                            elif (pv := vpar.get(frozenset((x, y)))) is not None:
                                poner(V, x, y, pv, *citas_par(x, y)[::-1])
                for a, b in pendientes_par:
                    if a.clave in V and b.clave in V and (pv := vpar.get(frozenset((a.clave, b.clave)))) is not None:
                        poner(V, a.clave, b.clave, pv, *citas_par(a.clave, b.clave)[::-1])
        vpub = self.veredictos_publicadas(ver, mapa_pub, candidatos, por_clave)
        decisiones, aristas = {}, {}

        def enlaces(V, gk, eid) -> set | None:
            """Enlaces `LNK` de la pareja que V ve; None si la encontró la consulta propia de la pieza."""
            zs = self.enlace_pub.get((gk, eid))
            return None if zs is None else {z for z in zs if z in V}

        def version(V, g, c):
            """La candidata que V usa: la propia, o la versión de un enlace que V ve."""
            zs = enlaces(V, g, c.entity_id)
            return c if zs is None else self.version_lnk[min(zs)]
        for V in vistas:
            gs_v = [g for g in nominales if g.clave in V]
            claves_v = {g.clave for g in gs_v}
            vl_v = dict(vl[V])
            pares_v = [(a, b) for a, b in pares_lote if a in claves_v and b in claves_v]
            ar = dict(fuente[V])
            for e in internas:
                if e.a in claves_v and e.b in claves_v and e.auds <= auds_de[V]:
                    vl_v[(e.a, e.b)] = vl_v[(e.b, e.a)] = Veredicto.misma
                    ar[frozenset((e.a, e.b))] = e
                    pares_v.append((e.a, e.b))
            cands_v = {g: [version(V, g, c) for c in candidatos[g]
                           if PUB + c.entity_id in V and enlaces(V, g, c.entity_id) != set()] for g in claves_v}
            vpub_v = {k: v for k, v in vpub.items() if k[0] in claves_v and PUB + k[1] in V}
            vpub_v.update({k: v for k, v in self.veredictos_enlaces(ver, por_clave, V).items()
                           if k[0] in claves_v and PUB + k[1] in V})
            decisiones[V] = decidir(gs_v, tipos, cands_v, vpub_v, vl_v, pares_v)
            ar = list(ar.values())
            for (gk, eid), v in sorted(vpub_v.items()):
                if v == Veredicto.misma:
                    zs = enlaces(V, gk, eid) or set()
                    ar.append(Arista(gk, PUB + eid, v, frozenset({aud[gk], aud[PUB + eid], *(aud[z] for z in zs)}),
                                     self.frases_pieza(por_clave[gk]), restringe=frozenset(aud[z].nivel for z in zs)))
            aristas[V] = ar
        res, self.equivalencias = combinar_vistas(vistas, [x for x in aud if not x.startswith(LNK)], decisiones,
                                                  aristas)
        self.diag["identidad_por_audiencia"] = {
            "vistas": len(vistas), "preguntas": n_extra, **uso_extra,
            "equivalencias": len(self.equivalencias)}
        return res

    def decide_uno_solo(self, aud: dict, amb_pub: dict) -> bool:
        """Con dos o más publicadas no: quien no ve las piezas las ve separadas, y si el lector único confirmara
        varias, `combinar_vistas` deja la pieza aparte con equivalencias, no ambigua (CI de b8249f18:
        `publicada_confirmada_que_otra_ve_separada`)."""
        if sum(x.startswith(PUB) for x in aud) > 1:
            return False
        todos = frozenset(aud)
        lect = [V for V in self.vistas_de(aud, amb_pub) if V & set(self.aud_pieza)]
        return bool(lect) and all(V == todos for V in lect)

    def vistas_de(self, aud: dict, amb_pub: dict) -> list[frozenset]:
        """Vistas de los lectores reales sobre los átomos; lo que no ve ningún lector (p. ej. denegado) va en una
        vista suya, solo."""
        amb = self.ctx.ambito
        amb_lote = amb.ambito_id if amb is not None else None
        atomos = {x: (nivel_de(a.nivel), a.destinatario,
                      amb_pub.get(x[len(PUB):]) if x.startswith(PUB) else amb_lote) for x, a in aud.items()}
        vistas = vistas_de_lectores(self.vault, amb, atomos)
        cubiertos = frozenset().union(*vistas) if vistas else frozenset()
        return sorted({*vistas, *(frozenset({x}) for x in aud if x not in cubiertos and not x.startswith(LNK))},
                      key=lambda V: (len(V), sorted(V)))

    def misma_transitiva(self, usable=None):
        """T2: componentes de «misma» de los pares ya decididos (por mención ancla). Devuelve f(a, b) -> «misma» si
        a y b están en el mismo componente y en él no hay ningún «distinta» decidido; si no, None. Cada par deducido
        queda en el diagnóstico (`pares_deducidos`) con la cadena de pares «misma» de la que sale."""
        u = _Union()
        vecinos: dict[tuple, list[tuple]] = {}
        memo = {k: v for k, v in self.memo_par.items() if usable is None or usable(k)}
        for (a, b), v in memo.items():
            if v == Veredicto.misma:
                u.union(a, b)
                vecinos.setdefault(a, []).append(b)
                vecinos.setdefault(b, []).append(a)
        conflicto = {u.find(a) for (a, b), v in memo.items()
                     if v == Veredicto.distinta and u.find(a) == u.find(b)}
        registro = self.diag.setdefault("pares_deducidos", [])
        ya = {tuple(d["par"]) for d in registro}          # sin recorrer el registro en cada par (era cuadrático)

        def nombre(k):
            m = self.menciones.get(k)
            return f"«{m.texto if m else '?'}» {k[0]}:{k[1]}-{k[2]}"

        def camino(a, b):
            previo, cola = {a: None}, [a]
            while cola:
                x = cola.pop(0)
                if x == b:
                    break
                for y in vecinos.get(x, []):
                    if y not in previo:
                        previo[y] = x
                        cola.append(y)
            nodos, x = [], b
            while x is not None:
                nodos.append(x)
                x = previo.get(x)
            return list(reversed(nodos))

        def f(a, b):
            ra, rb = u.find(a), u.find(b)
            if not (ra == rb and a != b and ra not in conflicto):
                return None
            clave = [nombre(a), nombre(b)]
            if tuple(clave) not in ya:
                ya.add(tuple(clave))
                n = camino(a, b)
                registro.append({"par": clave, "desde": [[nombre(x), nombre(y)] for x, y in zip(n, n[1:])]})
            return Veredicto.misma
        f.camino = camino
        return f

    def homonimos_en_frase(self, a: Grupo, b: Grupo):
        """M3: dos menciones nominales del mismo texto, una de cada grupo, en la misma frase; con el número de
        aparición de cada una en la frase. None si no las hay."""
        for x in a.nominales:
            for y in b.nominales:
                if x.chunk_id == y.chunk_id and normalizar(x.texto) == normalizar(y.texto) \
                        and self.frase_de(x) == self.frase_de(y) and (x.inicio, x.fin) != (y.inicio, y.fin):
                    f0 = self.frase_de(x)[0]
                    texto = self.por_id[x.chunk_id].text
                    orden = lambda m: texto[f0:m.inicio].count(m.texto) + 1      # noqa: E731
                    return (x, orden(x)), (y, orden(y))
        return None

    #: Candidatas recuperadas solo por similitud que se llevan a verificación.
    MAX_SEMANTICAS = 3
    #: Grupos con el mismo nombre verificados en un solo elemento (ronda 4).
    MAX_GRUPO_IDENTIDAD = 6

    def apartables(self) -> dict[str, set[tuple]]:
        """Ronda 6g (Roger de Flor, fragmento 0: la cadena «Roger de Flor … Roger … Roger» se descartaba
        entera y con ella nueve hechos con el sujeto omitido): nombres cortos de persona de una cadena
        que son una palabra de otro nombre de la MISMA cadena. No se apartan si la cadena contiene una
        descripción con nombre propio en aposición a su núcleo («el emperador Federico II», «el rey
        Federico II de Sicilia»): un título con nombre es otra identidad posible y la cadena se descarta
        entera, como antes."""
        out: dict[str, set[tuple]] = {}
        nominal = {"ner", "le_entidad"}
        for cadena, claves in self.cadenas.items():
            ms = [self.menciones[k] for k in claves if k in self.menciones]
            nombres = [m for m in ms if not m.pronominal and m.origen & nominal]
            cortos = {m.clave for m in nombres if m.clave in self.nombres_cortos
                      and any(m.texto in n.texto.split() and len(n.texto.split()) > 1 for n in nombres)}
            if not cortos:
                continue
            titulada = False
            for m in ms:
                if m.pronominal or m.clave in {n.clave for n in nombres}:
                    continue
                pal = self.palabras.get(m.chunk_id, [])
                h = fs.cabeza(pal, m.inicio, m.fin)
                if h is None or any(x.upos == "PROPN" and x.nucleo == (h.inicio, h.fin)
                                    and (x.deprel or "").split(":")[0] in ("appos", "flat")
                                    and m.inicio <= x.inicio and x.fin <= m.fin for x in pal):
                    titulada = True        # sin núcleo único tampoco se puede descartar: conservador
                    break
            if not titulada:
                out[cadena] = cortos
        return out

    #: Niveles con que consulta a B algún lector real (`lectores.py`): los máximos de lo que ven. El jugador (partida,
    #: con o sin referencia) y quien dirige (director con secreto o futuro) quedan cubiertos por estos tres más los
    #: intermedios, que solo se consultan para situar lo que aparece (de más a menos restrictivo).
    #: `personaje` es la consulta legítima de quien dirige (DO-17: ve lo de todos los grupos y personajes de su
    #: ámbito); `en_alcance` le da personaje, grupo y lo menos restringido (CI de b8249f18, semilla 5).
    NIVELES_MAXIMOS = (NivelVisibilidad.referencia, NivelVisibilidad.secreto, NivelVisibilidad.futuro,
                       NivelVisibilidad.personaje)
    NIVELES_INTERMEDIOS = (NivelVisibilidad.director, NivelVisibilidad.partida)

    def candidatas_de_otros_lectores(self, g: Grupo, perfil: EntityProfile, nivel_q, vistos: set, tipo
                                     ) -> list[tuple[EntityCandidate, list, Audiencia]] | None:
        """Candidatas de la pieza que solo devuelve la consulta de otro lector (un alcance que la de la pieza no
        cubre). Cota por pieza: una consulta por cada nivel máximo que su alcance no cubre (como mucho cuatro) y, solo
        si aparece algo nuevo, una por nivel intermedio y, para lo que solo aparece con `personaje`, una más con
        `partida` por la misma vía (`find_contextual`, misma privacidad). Lo que ya devolvió la consulta propia no se
        repite. None si la búsqueda falla (con su incidencia).

        Revisión independiente de b0524464 (1): cada ENLACE lleva su propia versión de la candidata, con las citas,
        nombres y alias que ve su lector: la del nivel (lo que devuelve B con ese alcance) o, para un documento de
        personaje o grupo, lo visible con `partida` más lo de ESE documento. El enlace solo existe si con esa versión
        el nombre de la pieza sigue coincidiendo. Sin documento atribuible, un enlace `director` con lo de quien dirige.
        Devuelve (candidata representativa, [(enlace, versión)], audiencia de la publicada)."""
        lk, amb = self.ctx.lookup, self.ctx.ambito
        cache: dict = {}
        P = NivelVisibilidad.personaje

        def sobre(n) -> bool:
            return comparar_restriccion(n, nivel_q) not in ("menor", "igual")

        def buscar(n, perfil_):
            alcance = AlcanceConsulta.de_ambito(amb, n)
            if hasattr(lk, "find_contextual"):
                return lk.find_contextual(self.vault, perfil_, self.m.config.limite_candidatos, alcance=alcance)
            return lk.find(self.vault, [perfil_.name, *perfil_.aliases], self.m.config.limite_candidatos,
                           alcance=alcance)

        def consulta(n) -> dict:
            if n in cache:
                return cache[n]
            out = {}
            for c in buscar(n, perfil):
                if c.entity_id in vistos or vault_de(c.entity_id) != self.vault or c.entity_id in out:
                    continue
                # Las mismas comprobaciones que la consulta propia, con el nivel de este lector (sin incidencia: B ya
                # filtró; lo que sobra no se usa).
                if not self.candidata_en_alcance(c, n, avisar=False) or (
                        c.nivel_visibilidad is not None
                        and comparar_restriccion(c.nivel_visibilidad, n) not in ("menor", "igual")):
                    continue
                out[c.entity_id] = c.model_copy(update={
                    "evidences": [e for e in c.evidences if vault_de(e.evidence_id) == self.vault]})
            cache[n] = out
            return out

        def coincide(v: EntityCandidate, z: str) -> bool:
            """Con lo que ve el lector del enlace, ¿sigue coincidiendo el nombre? Si solo es semántica, basta que quede
            alguna cita, salvo en un documento de personaje o grupo: la similitud pudo usar un alias de otro documento
            (revisión de 6794b5bc, B), así que se exige también `nombres_compatibles` con esa versión."""
            if not v.evidences:
                return False
            if v.retrieved_by and not set(v.retrieved_by) - {"semantica"}:
                return not z.startswith("personaje|") or nombres_compatibles(v, g)
            ajenos = {normalizar(x) for t in (v.preferred_label, *(a.text for a in v.aliases))
                      for x in (t, sin_tratamiento(t))}
            return bool(ajenos & g.nombres())
        try:
            niveles: dict[str, set] = {}
            for n in self.NIVELES_MAXIMOS:
                if sobre(n):
                    for eid in consulta(n):
                        niveles.setdefault(eid, set()).add(n)
            if not niveles:
                return []
            ausentes: set = set()                                # no están en el nivel intermedio anterior
            for n in self.NIVELES_INTERMEDIOS:                 # director y, solo si aparece ahí, partida
                if not sobre(n):
                    continue
                for eid, ns in niveles.items():
                    debajo = {x for x in ns if comparar_restriccion(n, x) == "menor"}
                    if not debajo or eid in ausentes:
                        continue
                    if eid in consulta(n):
                        niveles[eid] = (ns - debajo) | {n}
                    else:
                        ausentes.add(eid)
            # Lo que ve `partida` de lo que solo aparece con `personaje`, por la misma vía y con la misma privacidad
            # que la consulta propia (revisión, 4): una cita privada no se toma por restringida.
            de_partida: dict[str, EntityCandidate] = {}
            for eid, ns in niveles.items():
                if P in ns:
                    pers = cache[P][eid]
                    if not pers.evidences:
                        # B la vació (privacidad): sin citas no hay enlace, y su nombre no sale en otra consulta
                        # (iría a los embeddings con `texto_de_perfil`; revisión de 6794b5bc, C).
                        continue
                    # Con los nombres de la pieza y los que ve `personaje`: B solo ofrece una entidad con algún nombre
                    # visible en el alcance (lo que `partida` ve de ella sale con alguno de ellos).
                    p2 = perfil.model_copy(update={"aliases": list(dict.fromkeys(
                        [*perfil.aliases, pers.preferred_label, *(a.text for a in pers.aliases)]))[:20]})
                    x = next((c for c in buscar(NivelVisibilidad.partida, p2) if c.entity_id == eid), None)
                    if x is not None:
                        de_partida[eid] = x
        except Exception as e:
            if es_pasajera(e):           # espera del entorno: sale del motor tal cual (interfaz con B, 24-12)
                raise
            self.incidencia("busqueda_no_disponible", Severidad.error, detalle=type(e).__name__, retryable=True)
            return None
        out = []
        for eid in sorted(niveles):
            ns = niveles[eid]
            enlaces: list[tuple[str, EntityCandidate]] = []
            for n in sorted((x for x in ns if x != P), key=str):
                enlaces.append((str(n), cache[n][eid]))
            docs: list[str] = []
            if P in ns:
                pers = cache[P][eid]
                cp = de_partida.get(eid)                       # la candidata completa que devuelve `partida`
                vis_p = {e.evidence_id for e in cp.evidences} if cp is not None else set()
                docs = sorted({e.document_id for e in pers.evidences if e.evidence_id not in vis_p})
                for d in docs:
                    evs = [e for e in pers.evidences if e.evidence_id in vis_p or e.document_id == d]
                    v = self.version_de_documento(pers, cp, evs, d)
                    if v is not None:
                        enlaces.append((f"personaje|{d}", v))
                if not docs:
                    enlaces.append(("director", pers))
            enlaces = [(z, v) for z, v in enlaces if coincide(v, z)]
            if not enlaces:
                continue
            c = enlaces[0][1]
            if self.semantica_incompatible(g, tipo, c, contar=False):
                continue
            docs = [z.split("|", 1)[1] for z, _ in enlaces if z.startswith("personaje|")]   # los que quedan
            n_pub = str(getattr(c.nivel_visibilidad, "value", c.nivel_visibilidad) or "")
            if n_pub in ("personaje", "grupo", "usuario"):
                # Una publicada de documento restringido la ve el lector de ese documento; de varios o de ninguno
                # atribuible, solo quien dirige (un átomo no puede ser de dos documentos).
                aud_c = audiencia(n_pub, docs[0]) if len(docs) == 1 else audiencia(NivelVisibilidad.director, "")
            else:
                aud_c = audiencia(c.nivel_visibilidad, "")
            out.append((c, enlaces, aud_c))
        # Sin rastro en el lote: ni descartes ni avisos de lo que solo ve otro lector.
        keep = {c.entity_id for c in self.acotar_semanticas([c for c, _, _ in out], contar=False)}
        return [x for x in out if x[0].entity_id in keep]

    @staticmethod
    def version_de_documento(pers: EntityCandidate, cp: EntityCandidate | None, evs: list, d: str
                             ) -> EntityCandidate | None:
        """La candidata como la ve el lector del documento `d` (personaje o grupo): las citas `evs` (lo de `partida` más
        lo de `d`) y solo los nombres que ve. Una sola regla para el nombre y los alias (revisiones de 6794b5bc, A, y de
        3047f27f, 1): se conservan si `partida` los ofrece como nombre o alias, o si los respalda una cita PROPIA de `d`
        (de `d` y no vista por `partida`); el alias, por sus `evidence_ids`; el nombre, por palabra completa, como
        `_nombrar` de B. Una cita general no respalda un nombre: alguien pudo restringirlo (B lo guarda en el nombre, no
        en la cita). Si el nombre no queda, el de `partida` o el primer alias que quede; sin ninguno, None (no hay
        enlace). Una candidata de `partida` vaciada por privacidad no ofrece nada (revisión de 3047f27f, 2)."""
        if cp is not None and not cp.evidences:
            cp = None
        vis_p = {e.evidence_id for e in cp.evidences} if cp is not None else set()
        propias = [e for e in evs if e.document_id == d and e.evidence_id not in vis_p]
        ids_p = {e.evidence_id for e in propias}
        ofrece = {normalizar(t) for t in ((cp.preferred_label, *(a.text for a in cp.aliases)) if cp else ())}

        def respalda(t: str) -> bool:
            patron = re.compile(rf"(?<!\w){re.escape(normalizar(t))}(?!\w)")
            return any(patron.search(normalizar(e.quote)) for e in propias)
        alias = [a for a in pers.aliases if normalizar(a.text) in ofrece or set(a.evidence_ids) & ids_p]
        nombre = pers.preferred_label
        if normalizar(nombre) not in ofrece and not respalda(nombre):
            if cp is not None:
                nombre = cp.preferred_label
            elif alias:
                nombre = alias[0].text
            else:
                return None
        alias = [a for a in alias if normalizar(a.text) != normalizar(nombre)]
        return pers.model_copy(update={"evidences": evs, "aliases": alias, "preferred_label": nombre})

    def candidata_en_alcance(self, c: EntityCandidate, nivel: NivelVisibilidad | None = None, avisar: bool = True
                             ) -> bool:
        """M4 (revisión independiente): una candidata de otro ámbito (partida hermana) o de un nivel más
        restrictivo que el del lote no se usa: ni se vincula ni sus citas se envían al verificador."""
        amb = self.ctx.ambito
        motivo = None
        if amb is not None and (c.ambito_id is None or c.nivel_visibilidad is None):
            # M4 (segunda revisión): con ámbito en el lote, una candidata sin ámbito o sin nivel no se puede
            # situar: fuera (nunca se supone que es de la raíz ni `general`).
            motivo = "candidata_sin_ambito_o_nivel"
        elif amb is None and c.nivel_visibilidad in (None, NivelVisibilidad.pendiente_clasificacion):
            # Tercera revisión: sin ámbito en el lote tampoco se supone el nivel: sin nivel, o pendiente de
            # clasificar, fuera.
            motivo = "candidata_sin_nivel"
        elif c.nivel_visibilidad == NivelVisibilidad.pendiente_clasificacion:
            motivo = "candidata_sin_nivel"
        elif amb is not None and c.ambito_id not in {amb.ambito_id, *amb.cadena}:
            motivo = "candidata_de_otro_ambito"
        elif amb is None and c.ambito_id is not None and c.ambito_id != ambito_raiz(self.vault):
            # Sin ámbito en el lote, solo la raíz (contrato 1.2.0: B devuelve la raíz y `general`).
            motivo = "candidata_de_otro_ambito"
        elif c.nivel_visibilidad is not None and comparar_restriccion(
                c.nivel_visibilidad, nivel or (self.nivel_lote if self.nivel_lote is not None
                                               else NivelVisibilidad.general)) not in ("menor", "igual"):
            motivo = "candidata_mas_restringida"
        if motivo and avisar:
            self.descartes[motivo] += 1
            self.incidencia("candidata_fuera_de_alcance", Severidad.aviso, detalle=f"{motivo}: {c.entity_id}")
        return motivo is None

    def semantica_incompatible(self, g: Grupo, tipo: Etiqueta, c: EntityCandidate, contar: bool = True) -> bool:
        """Ronda 5 (coste de identidad): una candidata recuperada SOLO por similitud no se
        lleva a verificación si el código ya sabe que no puede ser la misma entidad:
        - tipos conocidos e incompatibles (persona / lugar);
        - dos nombres completos (dos o más palabras en mayúscula) sin ninguna palabra
          en mayúscula común, ni en el nombre ni en los alias de la candidata.
        Las candidatas por nombre o alias exacto se verifican siempre."""
        if c.retrieved_by and set(c.retrieved_by) - {"semantica"}:
            return False
        motivo = None
        if tipo != SIN_CLASIFICAR and not tipos_compatibles(tipo, c.entity_type):
            motivo = "tipo"
        else:
            def mayus(t: str) -> list[str]:
                return [normalizar(w) for w in t.split() if w[:1].isupper()]
            propios = [mayus(m.texto) for m in g.nominales]
            ajenos = [mayus(c.preferred_label)] + [mayus(a.text) for a in c.aliases]
            if any(len(x) >= 2 for x in propios) and len(ajenos[0]) >= 2 and \
                    not ({w for x in propios for w in x} & {w for x in ajenos for w in x}):
                motivo = "nombre"
        if motivo and contar:
            self.descartes["candidata_semantica_incompatible"] += 1
        return motivo is not None

    def acotar_semanticas(self, cands: list[EntityCandidate], contar: bool = True) -> list[EntityCandidate]:
        """La similitud solo ordena: con e5-small casi todo queda en 0,85-0,90 (medido
        por B), así que no hay umbral absoluto. Se conservan siempre las candidatas
        por nombre o alias y, de las solo semánticas, las mejores por orden relativo.
        Ninguna se une sin veredicto «misma» con citas de ambos lados."""
        lexicas = [c for c in cands if not c.retrieved_by or set(c.retrieved_by) - {"semantica"}]
        semanticas = sorted((c for c in cands if c not in lexicas), key=lambda c: -(c.similarity or 0))
        if len(semanticas) > self.MAX_SEMANTICAS and contar:
            self.descartes["candidata_semantica_fuera_de_ranking"] += len(semanticas) - self.MAX_SEMANTICAS
        return lexicas + semanticas[:self.MAX_SEMANTICAS]

    def verificar(self, elementos, privacidad, identidad=False, chunks_de=None) -> dict[str, str]:
        antes = set(self.issues)
        try:
            return self._verificar(elementos, privacidad, identidad, chunks_de)
        finally:
            self.issues_de_verificacion.update(set(self.issues) - antes)

    def _verificar(self, elementos, privacidad, identidad=False, chunks_de=None) -> dict[str, str]:
        """Verificación agrupada con memoria por contenido del elemento.

        `chunks_de(id_local) -> fragmentos` dice qué fragmentos dependen de cada
        elemento. Un elemento cuya petición no se ejecutó (error del proveedor,
        presupuesto, respuesta cortada, JSON roto o plazo) marca esos fragmentos
        como no verificados: el lote no puede declararlos completos (§8, CA falso
        completo). En la segunda consolidación (`solo_memoria`) no se llama al
        proveedor: se reutilizan los veredictos ya obtenidos."""
        if not elementos:
            return {}
        clave = {e.id_local: (identidad, e.proposicion_es, tuple(e.citas), tuple(e.lado_b or ()), tuple(e.contexto or ()))
                 for e in elementos}
        out = {e.id_local: self.memo[clave[e.id_local]] for e in elementos if clave[e.id_local] in self.memo}
        pendientes = [e for e in elementos if e.id_local not in out]
        if not pendientes:
            return out
        verificador = self.ctx.providers.verification if self.ctx.settings.verification_enabled else None
        if verificador is not None and self.restante() <= self.m.config.margen_plazo_s + self.mayor_verificacion:
            self.incidencia("plazo_agotado", Severidad.aviso, detalle="verificación", retryable=True)
            self.marcar_no_verificados({e.id_local for e in pendientes}, chunks_de)
            return out
        t = time.monotonic()
        r = verificar(pendientes, _Medido(verificador, self) if verificador is not None else None, privacidad,
                      identidad=identidad, max_tokens=self.ctx.settings.max_output_tokens, cache=self.m.respuestas,
                      ambito=self.ambito, antes_de_pedir=self.cabe_verificacion)
        etapa = "verificacion_identidad" if identidad else "verificacion_soporte"
        self.tiempos[etapa + "_s"] += time.monotonic() - t
        self.diag["llamadas"][etapa] += r.uso.calls + r.uso.failures
        self.diag["respuestas_reutilizadas"][etapa] += r.reutilizadas
        for k, v in r.uso.model_dump().items():
            setattr(self.uso_ver, k, getattr(self.uso_ver, k) + v)
        for code, reintentable, detalle in r.incidencias:
            self.incidencia(code, Severidad.aviso, detalle=detalle, retryable=reintentable)
            if detalle == "presupuesto_agotado":   # T3: el agotamiento se declara por código, no por texto
                self.incidencia("presupuesto_agotado", Severidad.aviso, detalle="verificación", retryable=True)

        if r.modelo:
            self.modelo_ver = r.modelo
        for i, v in r.veredictos.items():
            self.memo[clave[i]] = v
        self.marcar_no_verificados(r.no_ejecutados, chunks_de)
        return {**out, **r.veredictos}

    def cabe_verificacion(self) -> bool:
        if self.restante() <= self.m.config.margen_plazo_s + self.mayor_verificacion \
                or self.tokens() <= self.mayor_verificacion_tok:
            self.incidencia("plazo_agotado", Severidad.aviso, detalle="verificación", retryable=True)
            return False
        return True

    def marcar_no_verificados(self, ids: set[str], chunks_de) -> None:
        for i in ids:
            self.no_verificados.update(chunks_de(i) if chunks_de else self.procesados)

    # ------------------------------------------------------------ consolidación
    def consolidar(self) -> KnowledgeBatch:
        t = time.monotonic()
        grupos, tipos, res, busqueda_ok = self.identidad()
        self.tiempos["identidad_s"] += time.monotonic() - t
        entidad_de: dict[tuple, str | None] = {}       # mención -> entidad (None = no resuelta/ambigua)
        mencion_dto: dict[tuple, dict] = {}
        entidades: dict[str, dict] = {}                 # entity_id -> datos
        referenciadas: set[str] = set()
        ops: list[IdentityOperation] = []
        vistos: set[str] = set()
        enlazadas = 0
        ref_ent: dict[str, tuple[str, str]] = {}        # entidad -> (nombre, evidencia de su ancla)
        eid_de_grupo: dict[str, str] = {}
        #: Pronombres y descripciones unidos solo por una cadena de Stanza: hipótesis.
        #: Se resuelven si una afirmación que pasa por ellos queda sustentada por el
        #: verificador (que ve el referente y la frase del antecedente); si no,
        #: quedan `no_resuelta` con la entidad como candidata.
        por_confirmar: dict[tuple, str] = {}
        for g in grupos:
            r = res.get(g.clave)
            if r is None:                               # grupo sin nombre (solo pronombres o descripciones)
                for m in g.menciones:
                    entidad_de[m.clave] = None
                    mencion_dto[m.clave] = {"resolution": ResolutionState.no_resuelta}
                continue
            if g.clave in vistos:
                continue
            union_con = set(r.union_con)
            miembros = [g, *[x.grupo for k, x in res.items() if k in union_con]]
            vistos.update(x.clave for x in miembros)
            menciones = sorted((m for x in miembros for m in x.menciones), key=lambda m: (m.chunk_id, m.inicio))
            # Revisión de 070490f4 (1): con varias audiencias, cada mención lleva las candidatas de SU pieza (nunca
            # las que solo ve otra audiencia). En un lote de un nivel, las del grupo, como siempre.
            def de_pieza(m):
                return res.get(self.pieza_de.get(m.clave), r) if self.multi_audiencia else r
            if r.ambigua and len(r.candidatas) >= 2:
                for m in menciones:
                    entidad_de[m.clave] = None
                    mencion_dto[m.clave] = {"resolution": ResolutionState.ambigua,
                                            "candidate_entity_ids": de_pieza(m).candidatas}
                    referenciadas.update(de_pieza(m).candidatas)
                self.descartes[r.motivo] += 1
                continue
            # M7 (revisión independiente): el ancla (y con ella el id de la entidad) es la primera mención nominal
            # en el orden del documento (documento, `sequence`, posición), no en el de los hash de fragmento:
            # el mismo documento procesado en lotes distintos da el mismo id.
            # Hallazgo 7 (24-12-2026): el nombre, el id y el tipo salen de las piezas de la audiencia que ven todos
            # los que ven la entidad (la mínima), sin depender del orden. En un lote de un nivel, todas.
            comunes = comunes_de(self.vistas_lectores, {x.clave for x in miembros}) if self.multi_audiencia else None
            de_todos = [x for x in miembros if comunes is None or x.clave in comunes] or miembros
            ancla = min((m for x in de_todos for m in x.nominales),
                        key=lambda m: (self.por_id[m.chunk_id].document_id, self.por_id[m.chunk_id].sequence, m.inicio))
            g_ancla = next(x for x in de_todos if any(m is ancla for m in x.menciones)) if len(de_todos) < len(miembros) else g
            ch = self.por_id[ancla.chunk_id]
            a, b = self.frase_de(ancla)
            ev = self.evidencia(ch, a, b)
            # Punto 3 (24-12-2026): la entidad conserva un apoyo por cada fuente que la nombra (fragmento y región
            # visual), no solo el de su ancla: el escritor calcula la visibilidad a partir de cada apoyo y el orden
            # de ingesta no puede cambiarla. La verificación sigue pidiéndose con la cita del ancla (`ev_ver`).
            evs, fuentes = [ev], {(ch.chunk_id, ubicacion_visual(ch, a, b)[0])}
            for m in sorted((m for x in miembros for m in x.nominales),
                            key=lambda m: (self.por_id[m.chunk_id].document_id, self.por_id[m.chunk_id].sequence,
                                           m.inicio)):
                cm = self.por_id[m.chunk_id]
                fa, fb = self.frase_de(m)
                k = (cm.chunk_id, ubicacion_visual(cm, fa, fb)[0])
                if k not in fuentes:
                    fuentes.add(k)
                    evs.append(self.evidencia(cm, fa, fb))
            if r.publicada:
                eid = r.publicada
                referenciadas.add(eid)
                enlazadas += 1
                ops.append(dict(op=IdentityOp.vincular_mencion, entity_ids=[eid], ev=[ev], chunk=ch.chunk_id,
                                menciones=[m.clave for m in menciones]))
            else:
                da, db = a_documento(ch, ancla.inicio, ancla.fin)
                eid = derive_id("ent", self.vault, "ancla", ch.document_id, str(da), str(db))
                alias, alias_claves, alias_enlaces = [], [], []
                claves_m = {x.clave for x in miembros}
                for x in miembros:
                    for al in x.alias:
                        if self.pieza_de.get(al.alias, x.clave) not in claves_m:
                            continue          # el alias es de otra pieza que no se ha unido: no es de esta entidad
                        if normalizar(al.texto_alias) == normalizar(ancla.texto):
                            continue
                        try:
                            kind = AliasKind(al.tipo_alias)
                        except ValueError:
                            kind = AliasKind.alias
                        ce = self.por_id[al.evidencia[0]]
                        alias.append(Alias(text=al.texto_alias, kind=kind,
                                           evidence_ids=[self.evidencia(ce, al.evidencia[1], al.evidencia[2])]))
                        alias_claves.append(al.alias)
                        alias_enlaces.append(self.id_alias(al))
                bloqueo = None
                # Con varias audiencias el estado es el de las piezas que todos ven (todas lo comparten: no se une
                # lo que cada audiencia decide distinto).
                r_est = res.get(g_ancla.clave, r) if self.multi_audiencia else r
                if r_est.pendiente:
                    bloqueo = r_est.motivo or "identidad_no_verificada"
                elif not busqueda_ok:
                    bloqueo = "busqueda_no_disponible"
                elif g.nominales and all(m.clave in self.nombres_cortos for m in g.nominales):
                    bloqueo = "posible_duplicado"
                    self.descartes["posible_duplicado"] += 1
                entidades[eid] = dict(nombre=ancla.texto, tipo=tipos[g_ancla.clave], ev=evs, ev_ver=[ev], alias=alias,
                                      alias_claves=alias_claves, alias_enlaces=alias_enlaces, ancla=ancla.clave,
                                      chunk=ch.chunk_id, bloqueo=bloqueo, menciones=[],
                                      candidatas=r_est.candidatas, grupo=g)
            ref_ent[eid] = (ancla.texto, ev)
            for x in miembros:
                eid_de_grupo[x.clave] = eid
            for m in menciones:
                entidad_de[m.clave] = eid
                if "coref" in m.origen and not es_nominal(m):
                    por_confirmar[m.clave] = eid
                    continue
                mencion_dto[m.clave] = {"resolution": ResolutionState.resuelta, "entity_id": eid,
                                        "candidate_entity_ids": [c for c in de_pieza(m).candidatas if c != eid]}
                if eid in entidades:
                    entidades[eid]["menciones"].append(m.clave)
                referenciadas.update(de_pieza(m).candidatas)

        # ---- afirmaciones, reglas y eventos
        def extremo(e: cl.Extremo | None) -> str | None | bool:
            if e is None:
                return None
            if e.cadena and e.cadena in self.cadenas_descartadas:
                self.descartes["extremo_por_cadena_descartada"] += 1
                return False
            ids = {entidad_de.get(self.contenedor.get(k, k)) for k in e.claves}
            if len(ids) != 1 or None in ids:
                return False
            return next(iter(ids))

        borr_claims: list[tuple[cl.Borrador, dict]] = []
        borr_eventos: list[tuple[cl.Borrador, dict]] = []
        for b in self.fusionar_eventos(self.borradores):
            ch = self.por_id[b.chunk_id]
            try:
                ev = self.evidencia(ch, b.inicio, b.fin)
                if b.clase == "evento":
                    datos = self.preparar_evento(b, ch, ev, extremo)
                    if datos:
                        borr_eventos.append((b, datos))
                    continue
                datos = self.preparar_claim(b, ch, ev, extremo)
                if datos:
                    self.contexto_coref(b, datos, entidad_de, ref_ent)
                    borr_claims.append((b, datos))
            except _ERRORES_DE_ELEMENTO as e:
                # A1: un borrador imposible (rumor con hablante, fecha que el contrato rechaza…) se descarta
                # solo, con su incidencia; el lote sigue.
                self.malformado(ch, b.clase, e, self.descartes_de.setdefault(ch.chunk_id, Counter()))
                self.descartes["elemento_malformado"] += 1
        # «X fue capitán de la flota» junto a «X — cargo — capitán de la flota»: la clasificación «ser»
        # con el mismo valor ya está dicha con un atributo con nombre; no se duplica.
        con_nombre = {(d["claim"]["subject_id"], d["claim"]["object_value"].original_text)
                      for _, d in borr_claims if d["pred"] != PREDICADO_SER and d["claim"]["object_value"]}
        antes = len(borr_claims)
        borr_claims = [(b, d) for b, d in borr_claims if not (
            d["pred"] == PREDICADO_SER and d["claim"]["object_value"]
            and (d["claim"]["subject_id"], d["claim"]["object_value"].original_text) in con_nombre)]
        if len(borr_claims) != antes:
            self.descartes["ser_redundante_con_atributo"] += antes - len(borr_claims)

        # ---- verificación agrupada por fragmento
        elementos_por_chunk: dict[str, list[Elemento]] = {}
        clave_elem: dict[str, tuple[str, object]] = {}

        mismas: dict[tuple, str] = {}
        refs_de: dict[str, list[tuple[str, object]]] = {}

        def pedir(chunk_id: str, tipo: str, ref, texto: str, citas: list[str], contexto=None) -> None:
            # Ronda 6g (c19 y c23): la misma proposición con las mismas citas se verifica una sola vez.
            k = (chunk_id, tipo, texto, tuple(citas), tuple(contexto or ()))
            if k in mismas:
                refs_de[mismas[k]].append((tipo, ref))
                self.diag["proposicion_repetida"] = self.diag.get("proposicion_repetida", 0) + 1
                return
            i = f"{tipo}{len(clave_elem)}"
            clave_elem[i] = (tipo, ref)
            mismas[k] = i
            refs_de[i] = [(tipo, ref)]
            elementos_por_chunk.setdefault(chunk_id, []).append(Elemento(i, texto, citas, contexto=contexto or None))

        for eid, d in entidades.items():
            if not d["bloqueo"]:
                # T1: los alias ya llegan verificados (antes de agrupar); la entidad no depende de ellos.
                citas = [self.evidencias[x].quote for x in d["ev_ver"]]
                pedir(d["chunk"], "e", eid, f"«{d['nombre']}» es {d['tipo'].label_es}", citas)
        por_regla: set[int] = set()
        for b, d in borr_claims:
            if d["bloqueo"]:
                continue
            if self.por_regla(b, d):
                por_regla.add(id(d))
                continue
            pedir(b.chunk_id, "c", id(d), d["texto"], d["citas"], d["contexto"])
        for b, d in borr_eventos:
            if not d["bloqueo"]:
                pedir(b.chunk_id, "v", id(d), d["texto"], [b.cita])
        veredictos: dict[str, str] = {}
        for chunk_id, elems in elementos_por_chunk.items():
            veredictos.update(self.verificar(elems, self.por_id[chunk_id].privacy,
                                             chunks_de=lambda i, c=chunk_id: {c}))
        por_ref = {tr: veredictos.get(i) for i in clave_elem for tr in refs_de[i]}
        por_ref.update({("c", r): REGLA for r in por_regla})
        self.diag["verificadas_por_regla"] = len(por_regla)
        mv = self.modelo_ver

        # ---- entidades
        entidades_dto: list[Entity] = []
        for eid, d in entidades.items():
            dec = _por_veredicto(por_ref.get(("e", eid)), mv, d["bloqueo"])
            if d["bloqueo"] and d["bloqueo"] != "busqueda_no_disponible":
                dec = _decision(ClaimStatus.incierto, d["bloqueo"],
                                "Nombre que es parte del de otra persona del fragmento, sin identidad verificada: "
                                "no se publica para no duplicar." if d["bloqueo"] == "posible_duplicado" else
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
            ok = dec.status == ClaimStatus.sustentado and all(x in publicables for x in d["extremos"]) \
                and not b.anclaje_no_literal
            dec_auto = dec.model_copy(update={"auto_accepted": ok})
            entidades_dto.append(Entity(
                entity_id=d["event_id"], preferred_label=d["etiqueta"], entity_type=d["tipo"], is_event=True,
                evidence_ids=[d["ev"]], identity_state=IdentityState.provisional,
                decision=dec.model_copy(update={"auto_accepted": dec.status == ClaimStatus.sustentado
                                                and not b.anclaje_no_literal})))
            if dec.status == ClaimStatus.sustentado:
                publicables.add(d["event_id"])
            for c in d["claims"]:
                claims_dto.append(c.model_copy(update={"decision": dec_auto}))
            eventos_dto.append(Event(event_id=d["event_id"], participants=d["participantes"],
                                     place_entity_id=d["lugar"], time=d["tiempo"],
                                     claim_ids=[c.claim_id for c in d["claims"]], evidence_ids=[d["ev"]],
                                     decision=dec_auto))

        confirmadas: set[tuple] = set()
        for b, d in borr_claims:
            dec = _por_veredicto(por_ref.get(("c", id(d))), mv, d["bloqueo"])
            ok = dec.status == ClaimStatus.sustentado and all(x in publicables for x in d["extremos"]) \
                and not b.anclaje_no_literal
            if dec.status == ClaimStatus.sustentado:
                confirmadas.update(d["coref"])
            claims_dto.append(Claim(**d["claim"], decision=dec.model_copy(update={"auto_accepted": ok})))
        for k, eid in por_confirmar.items():
            if k in confirmadas:
                mencion_dto[k] = {"resolution": ResolutionState.resuelta, "entity_id": eid}
                if eid in entidades:
                    for e in entidades_dto:
                        if e.entity_id == eid:
                            e.mention_ids.append(self.id_mencion(k))
            else:
                mencion_dto[k] = {"resolution": ResolutionState.no_resuelta, "candidate_entity_ids": [eid]}
                self.descartes["correferencia_sin_confirmar"] += 1

        claims_dto = self.deduplicar(claims_dto, {cid for e in eventos_dto for cid in e.claim_ids})
        contradicciones = self.contradicciones(claims_dto)

        # ---- operaciones de identidad
        # Equivalencias (24-12-2026, `identity.combinar_vistas`): lo que una audiencia une con su evidencia y el lote
        # no puede unir sin revelarlo a otra queda en entidades separadas con una equivalencia. Su apoyo son las
        # citas que la motivaron (las de sus dos lados y las de la pregunta), nunca el ancla de otra entidad: el
        # escritor la muestra solo a quien las ve todas.
        equivalencias: dict[tuple, list[str]] = {}
        for e in self.equivalencias:
            ids = [x[len(PUB):] if x.startswith(PUB) else eid_de_grupo.get(x) for x in (e.a, e.b)]
            if None in ids or ids[0] == ids[1] or not all(x in entidades or x in referenciadas or z.startswith(PUB)
                                                          for x, z in zip(ids, (e.a, e.b))):
                continue
            evs = sorted({self.evidencia(self.por_id[c[0]], *self.tramo_cita(c)) for c in e.citas
                          if isinstance(c, tuple) and len(c) == 3 and c[0] in self.por_id})
            if evs:
                k = (*sorted(ids), *evs)
                previa = equivalencias.get(k, (evs, True, None))
                # Decisión del organizador: la equivalencia que se apoya en un enlace que solo encuentra otro lector
                # (`LNK`) se propone con el nivel de ese enlace; si dos aristas la sostienen, basta la menos
                # restrictiva (cada una prueba la identidad a quien la ve); sin enlace, sin restricción.
                nivel_r = self.nivel_de_enlace(e.restringe, evs) if e.restringe else None
                restr = previa[2] if k in equivalencias else nivel_r
                if k in equivalencias and (previa[2] is None or nivel_r is None):
                    restr = None
                elif k in equivalencias and comparar_restriccion(nivel_r, previa[2]) == "menor":
                    restr = nivel_r
                equivalencias[k] = (evs, previa[1] and e.aceptada, restr)
        ops_dto = []
        for clave, (evs, aceptada, restr) in sorted(equivalencias.items()):
            e1, e2 = clave[0], clave[1]
            referenciadas.update(x for x in (e1, e2) if x not in entidades)
            ops_dto.append(IdentityOperation(
                op_id=derive_id("idn", self.vault, IdentityOp.equivalencia.value, e1, e2, *evs),
                op=IdentityOp.equivalencia, entity_ids=[e1, e2], evidence_ids=evs,
                reason_es="Identidad confirmada por el verificador que se propone como equivalencia: las entidades "
                          "siguen separadas.",
                # Revisión (4): se acepta sola con el criterio con que esa unión se habría publicado; si no, pendiente.
                decision=_decision(ClaimStatus.sustentado, "identidad_verificada",
                                   "El verificador confirmó la identidad con citas de ambos lados.", "sustenta", mv,
                                   True) if aceptada else
                _decision(ClaimStatus.incierto, "identidad_pendiente",
                          "La audiencia que ve la prueba dejaría la unión pendiente.", None, None, False),
                restriccion_propuesta=None if restr is None else RestriccionPropuesta(
                    nivel=restr, origen=OrigenRestriccion.heredada_de_fuente, reason_code="enlace_de_otra_audiencia",
                    reason_es="La identidad se apoya en lo publicado que solo ve esta audiencia.")))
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

    def nivel_de_enlace(self, niveles, evs) -> NivelVisibilidad:
        """Nivel con que se propone una equivalencia apoyada en enlaces (`LNK`): el menos restrictivo de sus niveles
        que restringe alguna de sus citas (una restricción propuesta solo restringe: `VISIBILIDAD_AMPLIADA`; las citas
        las tiene que ver además quien la vea). Si ninguno lo hace (niveles incomparables, p. ej. referencia frente a
        una cita secreta), `pendiente_clasificacion`: solo quien clasifica (el contrato no tiene un nivel «secreto y
        referencia»)."""
        from s9k_contrato.validacion import _nivel_region
        fuentes = {_nivel_region(self.por_id[ev.chunk_id], ev.region_id) for ev in
                   (self.evidencias.get(x) for x in evs) if ev is not None and ev.chunk_id in self.por_id}
        buenos = [NivelVisibilidad(n) for n in sorted(niveles)
                  if not fuentes or any(comparar_restriccion(n, f) in ("igual", "mayor") for f in fuentes)]
        for n in buenos:
            if all(comparar_restriccion(n, m) in ("menor", "igual") for m in buenos):
                return n
        return buenos[0] if buenos else NivelVisibilidad.pendiente_clasificacion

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
        elif m.origen <= {"coref"} or m.no_entidad:
            kind = MentionKind.descripcion
        else:
            kind = MentionKind.nombre
        tipo = cl.etiqueta(m.tipo_le) or (tipo_ner(m.tipo_ner) if m.tipo_ner else None)
        return Mention(mention_id=self.id_mencion(m.clave), chunk_id=m.chunk_id, text=m.texto,
                       char_start=di, char_end=df, region_id=ubicacion_visual(ch, m.inicio, m.fin)[0],
                       kind=kind, suggested_type=tipo, **res)

    # ------------------------------------------------------------ mapeo
    def preparar_claim(self, b: cl.Borrador, ch: SourceChunk, ev: str, extremo) -> dict | None:
        ex = b.ex
        sujeto, objeto = extremo(b.sujeto), extremo(b.objeto)
        if objeto is False and b.objeto is not None and b.objeto.de_valor:
            # Ronda 6g: la cadena del objeto no se usó (incompatible): vuelve a ser el valor literal, pendiente.
            b.objeto, objeto = None, None
            b.bloqueo = b.bloqueo or "objeto_correferencia_no_resuelta"
        if sujeto is False or sujeto is None or objeto is False:
            self.descartes["extremo_no_resuelto"] += 1
            return None
        p_txt = atributo(ex, "predicado_es")
        if not p_txt and ch.language.split("-")[0] == "es" and b.ext_inicio is not None \
                and len(b.texto_ext.split()) <= 6:
            # Salida mínima (ronda 4): en castellano el predicado literal es el propio tramo
            # extraído. En otra lengua se exige `p` en castellano (CA-01).
            p_txt = b.texto_ext
        extremos_lit = [x for x in (b.sujeto and b.sujeto.literal, b.objeto and b.objeto.literal, atributo(ex, "valor")) if x]
        if p_txt and any(p_txt.strip().casefold() == x.strip().casefold() for x in extremos_lit):
            # B02.4 («Roger — Gran Compañía Catalana → Gran Compañía Catalana»: sin `p`, el tramo devuelto era el
            # propio objeto): un predicado que es uno de sus extremos no expresa ninguna relación.
            self.descartes["predicado_es_extremo"] += 1
            return None
        pred = cl.etiqueta(p_txt)
        if pred is None:
            self.descartes["predicado_no_castellano_o_invalido"] += 1
            return None
        if es_predicado_generico(pred.code):
            self.descartes["predicado_generico"] += 1
            return None
        if pred.code in COPULAS:
            if pred.code in COPULAS_SER and objeto is None and b.objeto is None and atributo(ex, "valor") \
                    and self.valor_con_copula(b, atributo(ex, "valor")):
                # Ronda 6: «Roger de Flor fue un caballero templario…»: clasificación con valor literal.
                # Se publica como «ser» + valor (lo comprueba el verificador); con objeto-entidad
                # («X es Y») seguiría siendo una identidad, no una relación: se descarta.
                pred = PREDICADO_SER
                self.diag["copulativa_con_valor"] = self.diag.get("copulativa_con_valor", 0) + 1
            else:
                self.descartes["predicado_copulativo"] += 1      # «fue»: debe ser un atributo con nombre
                return None
        if objeto is not None and objeto == sujeto:
            self.descartes["sujeto_igual_objeto"] += 1
            return None
        pol, mod, atr, _, verbo = cl.factualidad(ex)
        bloqueo = b.bloqueo
        pal = self.palabras.get(b.chunk_id, [])
        p_ini = ch.text.find(p_txt, b.inicio, b.fin) if pal and p_txt else -1
        if p_ini != -1:
            h_p = fs.cabeza(pal, p_ini, p_ini + len(p_txt))
            if h_p is not None and h_p.copula:
                # Ronda 6g («Roger de Flor — Hermano sargento → Halcón», de «allí fue Hermano sargento al mando
                # del navío Halcón»): el predicado es el atributo nominal de una cópula, no una relación. Con
                # ser/estar el atributo es el valor (`p` cargo, `v` Hermano sargento): candidata.
                bloqueo = bloqueo or "predicado_atributo_copulativo"
        if pal and b.ext_inicio is not None:
            tramos = [k[1:] for k in (b.sujeto.claves[:1] if len(b.sujeto.claves) == 1 and not b.sujeto.via else [])]
            if b.objeto is not None and len(b.objeto.claves) == 1 and not b.objeto.via:
                tramos.append(b.objeto.claves[0][1:])
            elif b.objeto is None and atributo(ex, "valor"):
                v_txt = atributo(ex, "valor")
                p_v = ch.text.find(v_txt, b.inicio, b.fin)
                if p_v != -1:
                    tramos.append((p_v, p_v + len(v_txt)))
            negada = fs.negacion_del_hecho(pal, b.ext_inicio, b.ext_fin, tramos)
            if pol == Polarity.afirmativa and negada:
                # La negación está en la sintaxis del predicado literal: el «+» del modelo no se acepta.
                pol = Polarity.negativa
                self.diag["polaridad_corregida_por_sintaxis"] += 1
            elif pol == Polarity.negativa and not negada:
                # Ronda 6 («Murió Ricardo…» con «-»): el modelo niega lo que la sintaxis no niega.
                # No se convierte en afirmativa (puede ser una negación léxica): queda pendiente.
                bloqueo = bloqueo or "negacion_sin_marca_sintactica"
            if atr == AttributionKind.narrador and fs.discurso_referido(pal, b.ext_inicio, b.ext_fin):
                # Lo dicho o creído por otro no es un hecho del narrador: candidato, no se publica.
                bloqueo = bloqueo or "atribucion_referida_no_narrador"
            matriz = fs.matriz_no_verbal(pal, b.ext_inicio, b.ext_fin)
            if matriz is not None and not (
                    mod != Modality.hecho and not fs.negada(pal, matriz)
                    and mod.value in {normalizar(x) for x in (matriz.lemma or "", ch.text[matriz.inicio:matriz.fin])}):
                # M2: «Es falso que…», «No es cierto que…»: el hecho está incrustado en una valoración. N5: si la
                # valoración ES la modalidad declarada («Es posible que…» con modalidad «posible», sin negar), el
                # hecho está contrastado y no se bloquea.
                bloqueo = bloqueo or "factualidad_incrustada"
            if b.objeto is not None and es_denominacion(ch.text[b.ext_inicio:b.ext_fin], pred.label_es, [
                    p.lemma for p in pal if p.lemma and b.ext_inicio <= p.inicio and p.fin <= b.ext_fin]):
                # Tercera revisión: «recibió el sobrenombre de», «conocido por», «a quien llamaban»: una denominación
                # que no tiene la forma de alias no es una relación entre dos entidades: nunca se autoacepta.
                bloqueo = bloqueo or "predicado_de_denominacion"
            if b.objeto is not None and len(b.objeto.claves) == 1 and len(b.sujeto.claves) == 1 \
                    and not b.objeto.via and not b.sujeto.via:
                suj_s = fs.sujetos_del_predicado(pal, ch.text, b.ext_inicio, b.ext_fin, pred.label_es)
                ko, ks = b.objeto.claves[0], b.sujeto.claves[0]
                if suj_s and any(ko[1] <= i and f <= ko[2] for i, f in suj_s) \
                        and not any(ks[1] <= i and f <= ks[2] for i, f in suj_s):
                    # Ronda 6 («honor — conferian — los ricoshombres»): el sujeto sintáctico del verbo
                    # está en el objeto. Dirección invertida: el verificador la dio por buena.
                    bloqueo = bloqueo or "direccion_contraria_a_sintaxis"
                v = fs.verbo_del_predicado(pal, ch.text, b.ext_inicio, b.ext_fin, pred.label_es)
                co = fs.cabeza(pal, ko[1], ko[2])
                if v is not None and co is not None and (co.deprel or "").startswith("nsubj") \
                        and co.nucleo != (v.inicio, v.fin):
                    # Ronda 6 («don Pedro — accedió — el do Monforte», de «accedió don Pedro, fiado
                    # en el amor que le manifestaba el de Monforte»): el objeto es el sujeto de otro
                    # verbo, no un argumento del predicado. El verificador la dio por buena.
                    bloqueo = bloqueo or "objeto_sujeto_de_otra_oracion"
        valor = None
        if objeto is None:
            lemas = {ch.text[p.inicio:p.fin].casefold(): p.lemma.casefold() for p in pal
                     if p.lemma and b.inicio <= p.inicio and p.fin <= b.fin}
            cats = {ch.text[p.inicio:p.fin].casefold(): p.upos for p in pal
                    if getattr(p, "upos", None) and b.inicio <= p.inicio and p.fin <= b.fin}
            valor, motivo = cl.valor(ex, b.cita, lemas.get, cats.get)
            if valor is None:
                self.descartes[motivo] += 1
                return None
            bloqueo = bloqueo or motivo
            if self.valor_modifica_al_predicado(b, valor.original_text, [pred.label_es, b.texto_ext]):
                # Ronda 6c («Roger de Flor — madre → Italiana», «— padres → nobles»): el adjetivo describe
                # al pariente que nombra el predicado, no al sujeto. Publicado se leería como atributo del
                # sujeto o como nombre del pariente: candidato hasta que exista el nodo del pariente.
                bloqueo = bloqueo or "valor_modifica_al_predicado"
                self.diag["valor_modifica_al_predicado"] = self.diag.get("valor_modifica_al_predicado", 0) + 1
        t, motivo_t = self.tiempo(ex, b.cita)
        bloqueo = bloqueo or motivo_t
        calificadores = []
        if b.clase == "regla":
            cond = atributo(ex, "condicion")
            if not cond or cond not in b.cita:
                bloqueo = bloqueo or "condicion_no_literal"
            else:
                # M5 (revisión independiente): la condición identifica la regla (dos reglas con condiciones
                # distintas no son la misma): va a `qualifiers`, que entra en la clave lógica.
                calificadores.append(Calificador(code="condicion", label_es="condición",
                                                 value=TypedValue(kind=ValueKind.texto, original_text=cond)))
        hablante = extremo(b.hablante) if b.hablante else None
        if hablante is False:
            hablante = None
        if atr == AttributionKind.personaje and hablante is None and \
                cl.texto_del_hablante(atr, b.hablante, b.cita) is None:
            # M8: lo que dice un personaje sin hablante identificado no se acepta automáticamente.
            bloqueo = bloqueo or "personaje_sin_hablante"
        literales = [b.sujeto.literal] + ([b.objeto.literal] if b.objeto else [])
        # Lo que el modelo señaló como sustento (el tramo extraído) no puede ser solo nombres.
        if cl.solo_nombres(b.texto_ext, literales):
            bloqueo = bloqueo or "evidencia_solo_nombres"
        original = atributo(ex, "predicado_original") or b.texto_ext
        claim = dict(
            subject_id=sujeto, predicate=pred, predicate_original=original, object_entity_id=objeto,
            object_value=valor, polarity=pol, modality=mod,
            attribution=Attribution(kind=atr, speaker_entity_id=hablante, verb_es=verbo,
                                    speaker_text=cl.texto_del_hablante(atr, b.hablante, b.cita)),
            **colocar_tiempo(b.clase, t), evidence_ids=[ev], qualifiers=calificadores)
        # A1 (revisión independiente): el id lleva TODO lo que identifica la afirmación (la clave lógica del
        # contrato: tiempo, vigencia, hablante, calificadores…) además de su cita. Dos afirmaciones distintas de
        # la misma frase (dos tiempos, dos hablantes) ya no comparten id. Construirla aquí valida el borrador:
        # si el contrato la rechaza, se descarta solo ella (`_ERRORES_DE_ELEMENTO`).
        provisional = Claim(claim_id=derive_id("clm", self.vault, "provisional"), **claim, decision=_SIN_DECIDIR)
        claim["claim_id"] = derive_id("clm", self.vault, b.chunk_id, str(b.inicio), str(b.fin),
                                      clave_logica_afirmacion(provisional, self.ctx.ambito.ambito_id
                                                              if self.ctx.ambito is not None else None))
        obj_txt = f"«{b.objeto.literal}»" if b.objeto else f"valor «{valor.original_text}»{_lectura(valor)}"
        suj_txt = f"«{b.sujeto.literal}»"
        if b.objeto and b.objeto.literal == b.sujeto.literal and len(b.sujeto.claves) == 1 == len(b.objeto.claves):
            # M3: el mismo nombre en sujeto y objeto (dos entidades homónimas): se dice qué aparición es cada una.
            n = lambda k: b.cita[:k[1] - b.inicio].count(b.sujeto.literal) + 1      # noqa: E731
            suj_txt += f" ({n(b.sujeto.claves[0])}.ª aparición)"
            obj_txt += f" ({n(b.objeto.claves[0])}.ª aparición)"
        texto = (f"{'Regla: ' if b.clase == 'regla' else ''}{suj_txt} — {pred.label_es} — {obj_txt}; "
                 f"polaridad {pol.value}; modalidad {mod.value}; atribución {atr.value}"
                 f"{' (' + b.hablante.literal + ')' if b.hablante else ''}"
                 f"{'; condición: ' + atributo(ex, 'condicion') if b.clase == 'regla' and atributo(ex, 'condicion') else ''}"
                 f"{'; tiempo: ' + t.original_text if t and t.original_text else ''}")
        extremos = [x for x in (sujeto, objeto, hablante) if x]
        simple = (b.clase == "afirmacion" and objeto is not None and valor is None and t is None and b.hablante is None
                  and (pol, mod, atr) == (Polarity.afirmativa, Modality.hecho, AttributionKind.narrador)
                  and len(b.sujeto.claves) == 1 and len(b.objeto.claves) == 1
                  and not b.sujeto.via and not b.objeto.via and not b.sujeto.sin_estructura
                  and not b.objeto.sin_estructura)
        return dict(claim=claim, bloqueo=bloqueo, texto=texto, extremos=extremos, citas=[b.cita], contexto=[], coref=set(),
                    simple=simple, pred=pred)

    def por_regla(self, b: cl.Borrador, d: dict) -> bool:
        """Verificación determinista (ronda 4, §6.2 «reglas que realmente prueban el
        significado»): solo afirmaciones de narrador, afirmativas, de hecho, sin tiempo
        ni hablante, con sujeto y objeto literales y únicos en la cita, sin
        correferencia y cuya cita es una sola oración en la que Stanza analiza
        sujeto-verbo-objeto en la oración principal declarativa (ver `regla_sintactica`).
        Todo lo demás va al verificador generativo."""
        if not (self.m.config.verificacion_por_regla and d.get("simple")) or d["coref"] or len(d["citas"]) != 1 \
                or d["contexto"] or b.anclaje_no_literal:
            return False
        if (b.inicio, b.fin) not in self.frases.get(b.chunk_id, []):
            return False
        suj, obj = b.sujeto.claves[0], b.objeto.claves[0]
        for k in (suj, obj):
            m = self.menciones.get(k)
            if m is None or m.pronominal or not es_nominal(m):
                return False
        return sustenta_por_regla(self.palabras.get(b.chunk_id, []), (b.inicio, b.fin), b.cita, d["pred"].label_es,
                                  (suj[1], suj[2]), (obj[1], obj[2]))

    def contexto_coref(self, b: cl.Borrador, d: dict, entidad_de: dict, ref_ent: dict) -> None:
        """Si un extremo se resolvió a través de una cadena de Stanza (pronombre o
        descripción de la cita, o verbo con sujeto omitido), la verificación ve el
        referente y la frase literal del antecedente, que se añade como segunda
        evidencia de la afirmación. La correferencia no se da por buena: la
        confirma (o no) el verificador al juzgar la proposición completa."""
        notas, evs = [], []
        for e in cl.extremos_de(b):
            eid = {entidad_de.get(k) for k in e.claves}
            eid = next(iter(eid)) if len(eid) == 1 else None
            if eid is None:
                continue
            nombre, ev_ancla = ref_ent.get(eid, (None, None))
            if e.via:                                   # ausente de la cita: cadena con pronombre o verbo
                ch = self.por_id[e.contexto[0][0]] if e.contexto else None
                if ch is not None:
                    evs.append(self.evidencia(ch, e.contexto[0][1], e.contexto[0][2]))
                enlace = self.texto_de((b.chunk_id, *e.enlace[-2:])) if e.enlace else ""
                tipo = "sujeto omitido del verbo" if e.via in ("verbo_en_cadena", "nodo_vacio") else "referencia"
                notas.append(f"«{e.literal}» no está en la cita: {tipo} «{enlace}», según la correferencia")
                if e.via in ("pronombre", "descripcion") and isinstance(e.enlace, tuple) and len(e.enlace) == 3:
                    d["coref"].add(e.enlace)
                continue
            pron = [k for k in e.claves if k in self.menciones and not es_nominal(self.menciones[k])]
            if pron and nombre:
                if ev_ancla:
                    evs.append(ev_ancla)
                notas.append(f"«{e.literal}» se refiere a «{nombre}», según la correferencia")
                d["coref"].update(pron)
        if not notas:
            return
        evs = [x for x in dict.fromkeys(evs) if x not in d["claim"]["evidence_ids"]]
        d["claim"]["evidence_ids"] = d["claim"]["evidence_ids"] + evs
        # Ronda 6g: la frase del antecedente va marcada como contexto, no como cita que sostenga el hecho.
        d["contexto"] = d["contexto"] + [self.evidencias[x].quote for x in evs]
        d["texto"] += "; " + "; ".join(notas)

    def preparar_evento(self, b: cl.Borrador, ch: SourceChunk, ev: str, extremo) -> dict | None:
        ex = b.ex
        pol, mod, atr, _, verbo = cl.factualidad(ex)
        bloqueo = b.bloqueo
        pal = self.palabras.get(b.chunk_id, [])
        tramo = (b.ext_inicio, b.ext_fin) if b.ext_inicio is not None else None
        if pal and tramo is None:
            # M2/N5 (revisiones independientes): anclado por argumentos, el contraste se hace con TODOS los
            # argumentos literales (participantes, lugar y tiempo): el verbo que los rige da la negación; el
            # camino entero hasta la raíz, el discurso referido o la valoración; un inciso nominal («Aldo Ferro
            # (Villa Roca, 1120) nunca visitó…») no hereda la negación del verbo de la oración.
            args = [k[1:] for e in [x for _, x in b.participantes] + [b.lugar] if e is not None
                    for k in e.claves[:1] if len(e.claves) == 1 and k[0] == b.chunk_id]
            t_txt = atributo(ex, "tiempo_texto")
            p_t = ch.text.find(t_txt, b.inicio, b.fin) if t_txt else -1
            if p_t != -1:
                args.append((p_t, p_t + len(t_txt)))
            # El marco de todos los argumentos y, además, el de los participantes y el de cada argumento: el discurso
            # referido o la valoración en cualquiera de ellos cuenta (no depende de un solo enlace).
            parts = [k[1:] for _, e in b.participantes for k in e.claves[:1] if len(e.claves) == 1 and k[0] == b.chunk_id]
            marcos = [fs.marco_de_los_argumentos(pal, x) for x in [args, parts] + [[a] for a in args] if x]
            marco = next((m for m in marcos[:2] if m is not None), None)
            if marco is None:
                if fs.negacion(pal, b.inicio, b.fin):
                    # Sin verbo de los argumentos, una negación en la frase no se puede atribuir: pendiente.
                    bloqueo = bloqueo or "factualidad_sin_contraste"
            elif marco["verbo"] is not None:
                negado = fs.negacion(pal, *marco["verbo"])
                if pol == Polarity.afirmativa and negado:
                    pol = Polarity.negativa
                    self.diag["polaridad_corregida_por_sintaxis"] += 1
                elif pol == Polarity.negativa and not negado:
                    bloqueo = bloqueo or "negacion_sin_marca_sintactica"
            if any(m and m["referido"] for m in marcos) and atr == AttributionKind.narrador:
                bloqueo = bloqueo or "atribucion_referida_no_narrador"
            if any(m and m["incrustada"] for m in marcos):
                bloqueo = bloqueo or "factualidad_incrustada"
            if pol != Polarity.afirmativa or atr != AttributionKind.narrador:
                # Sin disparador literal, una factualidad distinta de la neutra queda pendiente (como antes).
                bloqueo = bloqueo or "factualidad_sin_contraste"
        elif pal and tramo is not None:
            # Ronda 6: el mismo contraste sintáctico que las afirmaciones («Murió Ricardo…» con «-»).
            if pol == Polarity.afirmativa and fs.negacion(pal, *tramo):
                pol = Polarity.negativa
                self.diag["polaridad_corregida_por_sintaxis"] += 1
            elif pol == Polarity.negativa and not fs.negacion(pal, *tramo):
                bloqueo = bloqueo or "negacion_sin_marca_sintactica"
            if atr == AttributionKind.narrador and fs.discurso_referido(pal, *tramo):
                bloqueo = bloqueo or "atribucion_referida_no_narrador"
            if fs.completiva_no_verbal(pal, *tramo):
                bloqueo = bloqueo or "factualidad_incrustada"
        elif b.ext_inicio is None and (pol != Polarity.afirmativa or atr != AttributionKind.narrador):
            # Anclado por argumentos (sin tramo del predicado): una factualidad distinta de la
            # neutra no se puede contrastar con la sintaxis: pendiente.
            bloqueo = bloqueo or "factualidad_sin_contraste"
        tipo = cl.etiqueta(atributo(ex, "tipo_es")) or Etiqueta(code="acontecimiento", label_es="acontecimiento")
        di, df = a_documento(ch, b.inicio, b.fin)
        # Ronda 6: dos acontecimientos pueden compartir la frase («Murió Ricardo en la batalla…»:
        # muerte y batalla; nacimiento y muerte en el paréntesis de una biografía). Los distingue
        # el tramo del disparador o, anclado por argumentos (sin tramo), el tipo.
        extra = [str(x) for x in a_documento(ch, b.ext_inicio, b.ext_fin)] if b.ext_inicio is not None \
            else [tipo.code]
        event_id = derive_id("ent", self.vault, "evento", ch.document_id, str(di), str(df), *extra)
        participantes, claims, extremos = [], [], []
        for rol, e in b.participantes:
            pid = extremo(e)
            if not pid:
                self.descartes["participante_no_resuelto"] += 1
                continue
            etiqueta_rol = cl.etiqueta(rol) if self.rol_en_texto(rol, b) else None
            if etiqueta_rol is None and rol and rol != "participante":
                # Ronda 6 (verificación real: «Carlos de Anjou — participa como atacante» aceptada de
                # «la batalla que Carlos de Anjou tuvo con Coradino»): el verificador no juzga bien
                # los roles. Un rol que el texto no dice se publica como «participante».
                self.descartes["rol_no_literal_generico"] += 1
            etiqueta_rol = etiqueta_rol or Etiqueta(code="participante", label_es="participante")
            pred = Etiqueta(code=f"participa_como_{etiqueta_rol.code}"[:64].rstrip("_"),
                            label_es=f"participa como {etiqueta_rol.label_es}", is_new=True)
            cid = derive_id("clm", self.vault, "participa", event_id, pid, etiqueta_rol.code)
            if any(c.claim_id == cid for c in claims):
                self.descartes["participante_repetido"] += 1
                continue
            claims.append(Claim(claim_id=cid, subject_id=pid, predicate=pred, predicate_original=b.texto_ext or b.cita,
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
        t, motivo_t = self.tiempo(ex, b.cita)
        bloqueo = bloqueo or motivo_t
        texto = (f"Acontecimiento ({tipo.label_es}) descrito en la cita; participantes: "
                 + ", ".join(f"«{e.literal}» como {r}" for r, e in b.participantes)
                 + (f"; lugar «{b.lugar.literal}»" if lugar else "")      # ronda 6: solo si se localizó
                 + (f"; tiempo: {t.original_text}" if t and t.original_text else "")
                 + f"; polaridad {pol.value}; modalidad {mod.value}; atribución {atr.value}")
        # Etiqueta corta (no la frase entera, defecto 4): tipo y nombres literales de los participantes.
        nombres = list(dict.fromkeys(e.literal for _, e in b.participantes))[:3]
        etiqueta = f"{tipo.label_es} ({', '.join(nombres) if nombres else (b.texto_ext or tipo.label_es)})"
        # Ronda 6g («militar (Roger de Flor)» de «defensa de Mesina en 1302»): el disparador literal de 2 a 6
        # palabras nombra mejor el acontecimiento que el tipo del modelo. Una sola palabra («murió»): respaldo.
        if b.ext_inicio is not None and 2 <= len(b.texto_ext.split()) <= 6:
            etiqueta = " ".join(b.texto_ext.split())
        return dict(event_id=event_id, tipo=tipo, ev=ev, participantes=participantes, claims=claims, etiqueta=etiqueta,
                    lugar=lugar, tiempo=t, extremos=extremos, texto=texto, bloqueo=bloqueo)

    def fusionar_eventos(self, borradores: list[cl.Borrador]) -> list[cl.Borrador]:
        """Ronda 6c (comparación real, ID_DUPLICADO): dos acontecimientos con el mismo disparador en
        la misma frase («murieron X e Y» como dos muertes) tienen el mismo identificador. Son un
        acontecimiento: se fusionan sus participantes. Si el modelo les dio otro tipo u otra
        factualidad, el acontecimiento fusionado queda pendiente."""
        out: list[cl.Borrador] = []
        por_clave: dict[tuple, cl.Borrador] = {}
        for b in borradores:
            if b.clase != "evento":
                out.append(b)
                continue
            tipo = (cl.etiqueta(atributo(b.ex, "tipo_es")) or Etiqueta(code="acontecimiento", label_es="x")).code
            clave = (b.chunk_id, b.inicio, b.fin) + ((b.ext_inicio, b.ext_fin) if b.ext_inicio is not None else (tipo,))
            p = por_clave.get(clave)
            if p is None:
                por_clave[clave] = p = replace(b, participantes=list(b.participantes))
                out.append(p)
                continue
            self.descartes["acontecimiento_fusionado"] += 1
            ya = {(r, e.literal) for r, e in p.participantes}
            p.participantes += [(r, e) for r, e in b.participantes if (r, e.literal) not in ya]
            p.lugar = p.lugar or b.lugar
            tipo_p = (cl.etiqueta(atributo(p.ex, "tipo_es")) or Etiqueta(code="acontecimiento", label_es="x")).code
            if tipo_p != tipo or cl.factualidad(p.ex)[:3] != cl.factualidad(b.ex)[:3]:
                p.bloqueo = p.bloqueo or "acontecimiento_fusionado_distinto"
        return out

    def valor_modifica_al_predicado(self, b: cl.Borrador, valor: str, predicado: list[str]) -> bool:
        """El valor es un adjetivo (amod, según Stanza) de una palabra de la cita que es el propio
        predicado: «su madre Italiana» con `p` «madre». Solo sintaxis: ninguna lista de palabras."""
        ch = self.por_id[b.chunk_id]
        pal = self.palabras.get(b.chunk_id, [])
        i = ch.text.find(valor, b.inicio, b.fin)
        if i == -1 or not pal:
            return False
        h = fs.cabeza(pal, i, i + len(valor))
        if h is None:
            return False
        rel = lambda p: (p.deprel or "").split(":")[0]          # noqa: E731
        if rel(h) == "amod" and h.nucleo:
            nucleo = normalizar(ch.text[h.nucleo[0]:h.nucleo[1]])
            if any(nucleo in {normalizar(w) for w in re.findall(r"\w+", p or "")} for p in predicado):
                return True
        # Ronda 6d, caso invertido («Roger de Flor — nobleza → padres» de «padres nobles»): el valor es el
        # sustantivo y el adjetivo que lo describe está en el tramo del hecho. Salvo que el sustantivo sea
        # el propio sujeto en aposición o predicado de una cópula («X, capitán mercenario»).
        if b.ext_inicio is None or h.copula:
            return False
        suj = b.sujeto.claves[0] if b.sujeto and len(set(b.sujeto.claves)) == 1 else None
        if suj and rel(h) == "appos" and h.nucleo and suj[1] <= h.nucleo[0] and h.nucleo[1] <= suj[2]:
            return False
        return any(p.nucleo == (h.inicio, h.fin) and rel(p) == "amod" and b.ext_inicio <= p.inicio
                   and p.fin <= b.ext_fin and not (i <= p.inicio < i + len(valor)) for p in pal)

    def valor_con_copula(self, b: cl.Borrador, valor: str) -> bool:
        """Ronda 6 («las caballerías… constituyen nobleza» extraída como «es nobleza»): el «ser» del
        modelo solo vale si Stanza analiza el valor como predicado nominal con cópula."""
        ch = self.por_id[b.chunk_id]
        i = ch.text.find(valor, b.inicio, b.fin)
        if i == -1:
            return False
        h = fs.cabeza(self.palabras.get(b.chunk_id, []), i, i + len(valor))
        return h is not None and h.copula

    def rol_en_texto(self, rol: str, b: cl.Borrador) -> bool:
        """Regla léxica: el rol (una palabra) es una palabra de la cita."""
        r = normalizar(rol or "")
        return bool(r) and " " not in r and r in {normalizar(w) for w in re.findall(r"\w+", b.cita)}

    def tiempo(self, ex, cita: str):
        """Ronda 6: un tiempo que no es literal de la cita («t»: «exacta» en la batalla) no se
        publica, pero no invalida el hecho: el hecho sin tiempo es lo que dice la cita."""
        t, motivo = cl.tiempo(ex, cita)
        if motivo == "tiempo_no_literal":
            self.descartes["tiempo_no_literal"] += 1
            return None, None
        return t, motivo

    def deduplicar(self, claims: list[Claim], protegidas: set[str]) -> list[Claim]:
        """Mismo contenido semántico completo = un hecho con todas sus evidencias."""
        out: dict[str, Claim] = {}
        for c in claims:
            if c.claim_id in protegidas:
                out[c.claim_id] = c
                continue
            # Clave lógica v2 del contrato 1.2.0, con el ámbito del lote: dos valores de texto distintos
            # («caballero templario», «caudillo mercenario italiano») ya no colisionan.
            k = clave_logica_afirmacion(c, self.ctx.ambito.ambito_id if self.ctx.ambito is not None else None)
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
                ta = [x.original_text if x else None for x in (a.valid_time, a.vigencia)]
                tb = [x.original_text if x else None for x in (b.valid_time, b.vigencia)]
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
        fuente_modelos = self.pre if self.pre is not None else self.m.analizador
        if hasattr(fuente_modelos, "modelos"):
            try:
                for mr in fuente_modelos.modelos():
                    modelos.setdefault((mr.provider_id, mr.model), mr)
            except Exception:
                self.incidencia("manifiesto_incompleto", Severidad.aviso)
        an = self.m.analizador
        self.m.diagnostico = dict(self.diag, cargas=dict(getattr(an, "cargas", {})),
                                  liberaciones=dict(getattr(an, "liberaciones", {})),
                                  carga_segundos=dict(getattr(an, "carga_segundos", {})),
                                  sin_correferencia=dict(getattr(an, "sin_coref", {})),
                                  rss_pico_mib=rss_pico_mib())
        info = EngineInfo(
            name=self.m.name, version=self.m.version, instructions_version=self.m.config.instrucciones,
            libraries=[LibraryRef(name="stanza", version=_version("stanza"), role_es="análisis lingüístico y correferencia"),
                       LibraryRef(name="langextract", version=_version("langextract"),
                                  role_es=f"extracción anclada (instrucciones {self.m.config.instrucciones})")],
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
            config_snapshot_id=self.ctx.config_snapshot_id, engine=info, ambito=self.ctx.ambito,
            created_at=datetime.now(timezone.utc), chunk_ids_processed=self.procesados,
            chunk_ids_pending=self.pendientes, chunk_ids_failed=self.fallidos,
            referenced_entity_ids=sorted(referenciadas), mentions=menciones, entities=entidades,
            identity_operations=ops, claims=claims, events=eventos, evidences=evidencias,
            contradictions=contradicciones, metrics=metrics, outcome=outcome)
        # Contrato 1.2.0 (§5.3): lo que violaría una regla nueva no se emite; queda en cuarentena con incidencia.
        datos, retirados = poner_en_cuarentena(datos, self.por_id, list(self.issues.values()))
        for code, ident in retirados:
            self.incidencia("cuarentena_" + code.value.lower(), Severidad.aviso, detalle=ident)
        # Avisos del contrato (pendientes_del_escritor): no invalidan el lote ni lo pierden; viajan con
        # él como incidencias visibles para que el escritor los resuelva antes de publicar.
        for pend in pendientes_del_escritor(KnowledgeBatch(**datos, issues=list(self.issues.values())), self.por_id):
            self.incidencia("pendiente_" + pend.code.value.lower(), Severidad.aviso,
                            detalle=f"{pend.elemento}: {pend.motivo_es}")
        # B02.4: todo lo que entra sale publicado, en cuarentena, incierto o como incidencia: cada motivo de
        # descarte queda visible, por fragmento cuando se conoce y, el resto, en el lote.
        total = Counter(datos["metrics"].discarded_by_reason)
        for cid, cnt in self.descartes_de.items():
            for motivo, n in sorted(cnt.items()):
                if n > 0:
                    self.incidencia("elementos_descartados", Severidad.aviso, self.por_id.get(cid), f"{motivo}: {n}")
                    total[motivo] -= n
        for motivo, n in sorted(total.items()):
            if n > 0:
                self.incidencia("elementos_descartados", Severidad.aviso, detalle=f"{motivo}: {n}")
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
                # A1: lo que sigue violando el contrato sin aceptaciones se retira objeto a objeto (afirmación u
                # operación de identidad), con su incidencia; el lote se entrega con todo lo demás.
                datos, retirados = poner_en_cuarentena(datos, self.por_id, list(self.issues.values()),
                                                       codigos=None)
                for code, ident in retirados:
                    self.incidencia("elemento_invalido_retirado", Severidad.error, detalle=f"{code.value}: {ident}")
                lote = KnowledgeBatch(**datos, issues=list(self.issues.values()))
                restantes = validar_lote(lote, self.por_id)
            if restantes:
                raise RuntimeError("lote inválido incluso sin aceptaciones: " +
                                   "; ".join(f"{v.code}@{v.path}: {v.message_es}" for v in restantes))
        return lote


def comprobar_contexto_de_entrada(chunks: Sequence[SourceChunk], context: EngineContext) -> None:
    """Contrato 1.2.0 (§5.2-§5.3): lo que la entrada trae mal y el lote heredaría como violación se
    rechaza ANTES de procesar (ContratoInvalido), no después perdiendo el trabajo: un fragmento con
    la cadena de ámbitos distinta de la del contexto, o con un `prior_context` cuyo fragmento previo
    (presente en la entrada) es más restrictivo que él. El motor no usa el texto del contexto previo;
    lo que no se puede comprobar aquí (previo de otro lote) no es un error: viaja como pendiente."""
    from s9k_contrato.validacion import _ambito_de, _nivel_contexto, _nivel_de
    v = []
    amb = context.ambito
    for c in chunks:
        suyo = getattr(c, "ambito", None)
        if amb is not None and suyo is not None and (list(suyo.cadena) != list(amb.cadena) or suyo.nivel != amb.nivel):
            v.append(violacion(CodigoError.AISLAMIENTO_AMBITO, f"chunks[{c.chunk_id}].ambito",
                               "la cadena del fragmento no es la del contexto"))
    por_id = {c.chunk_id: c for c in chunks}
    cadena = {amb.ambito_id, *amb.cadena} if amb is not None else {None}
    for c in chunks:
        for pid in (c.prior_context.previous_chunk_ids if c.prior_context else []):
            prev = por_id.get(pid)
            if prev is None:
                continue
            if _ambito_de(prev) is not None and _ambito_de(prev) not in cadena:
                v.append(violacion(CodigoError.AISLAMIENTO_AMBITO, f"chunks[{c.chunk_id}].prior_context", pid))
            if getattr(prev, "visibilidad_documental", None) is not None and \
                    comparar_restriccion(_nivel_contexto(prev), _nivel_de(c)) not in ("menor", "igual"):
                v.append(violacion(CodigoError.VISIBILIDAD_AMPLIADA, f"chunks[{c.chunk_id}].prior_context", pid))
    if v:
        raise ContratoInvalido(v)


def colocar_tiempo(clase: str, t) -> dict:
    """Regla de colocación A2 (contrato 1.2.0 §3): un evento (y sus participaciones) y una afirmación
    puntual llevan el momento en `valid_time`; una afirmación con intervalo, inicio o fin lleva su
    periodo en `vigencia`. Sin inferencias: `open_end` siempre falso en B02.4."""
    if t is None:
        return {"valid_time": None}
    from s9k_contrato.comun import TemporalPrecision
    if clase != "evento" and t.precision == TemporalPrecision.intervalo:
        return {"valid_time": None, "vigencia": t}
    return {"valid_time": t}


#: Reglas 1.2.0 cuyo elemento infractor el motor retira antes de emitir (§5.3).
_CUARENTENA = frozenset({CodigoError.TIEMPO_SIN_EXPRESION_ORIGINAL, CodigoError.TIEMPO_DE_INGESTA,
                         CodigoError.VISIBILIDAD_AMPLIADA, CodigoError.EQUIVALENCIA_EXPUESTA,
                         CodigoError.REVELACION_INDEBIDA, CodigoError.CLASIFICACION_INVALIDA})
_RUTA = re.compile(r"^(claims|events|identity_operations|revelaciones_propuestas|entities)\[(\d+)\]")


def poner_en_cuarentena(datos: dict, chunks, issues: list, codigos=_CUARENTENA
                        ) -> tuple[dict, list[tuple[CodigoError, str]]]:
    """Retira del lote lo que violaría una regla 1.2.0, para que el lote sea válido:
    una afirmación sale entera (y con ella sus participaciones y contradicciones); de un evento
    se retira su tiempo; una operación de identidad o una revelación propuesta salen enteras; una
    restricción propuesta de una entidad se retira. Devuelve (datos, [(código, id retirado)])."""
    viol = [v for v in validar_lote(KnowledgeBatch(**datos, issues=issues), chunks)
            if codigos is None or v.code in codigos]
    if not viol:
        return datos, []
    fuera: dict[str, set[int]] = {}
    retirados: list[tuple[CodigoError, str]] = []
    for v in viol:
        m = _RUTA.match(v.path)
        if not m:
            continue
        lista, i = m.group(1), int(m.group(2))
        if i not in fuera.setdefault(lista, set()):
            fuera[lista].add(i)
            el = datos[lista][i]
            ident = (getattr(el, "claim_id", None) or getattr(el, "event_id", None) or getattr(el, "op_id", None)
                     or getattr(el, "proposal_id", None) or getattr(el, "entity_id", None))
            retirados.append((v.code, ident))
    d = dict(datos)
    quitar = {d["claims"][i].claim_id for i in fuera.get("claims", ())}
    d["claims"] = [c.model_copy(update={"contradicts": [x for x in c.contradicts if x not in quitar]})
                   for c in d["claims"] if c.claim_id not in quitar]
    d["contradictions"] = [c for c in d.get("contradictions", []) if not set(c.claim_ids) & quitar]
    d["events"] = [e.model_copy(update={
        "time": None if i in fuera.get("events", ()) else e.time,
        "participants": [p for p in e.participants if p.claim_id not in quitar],
        "claim_ids": [x for x in e.claim_ids if x not in quitar]}) for i, e in enumerate(d["events"])]
    for lista in ("identity_operations", "revelaciones_propuestas"):
        if lista in d:
            d[lista] = [x for i, x in enumerate(d[lista]) if i not in fuera.get(lista, ())]
    d["entities"] = [e.model_copy(update={"restriccion_propuesta": None}) if i in fuera.get("entities", ()) else e
                     for i, e in enumerate(d["entities"])]
    return d, retirados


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
