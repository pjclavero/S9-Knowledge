"""Textos en castellano que `s9k_web.textos` aún no tiene, y los formatos de las plantillas.

Un valor sin texto es un fallo del programa (`KeyError`), nunca un código en pantalla."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import datetime, timezone
from enum import StrEnum
from typing import TYPE_CHECKING

from markupsafe import Markup

from s9k_contrato.comun import NivelVisibilidad, Postura, Severidad, TemporalPrecision, TemporalValue
from s9k_contrato.conocimiento import AttributionKind, DecidedBy, Modality, Polarity
from s9k_contrato.ejecucion import JobOperation, JobState, Stage
from s9k_contrato.web import ClaimView, Permiso

from .. import textos
from ..vistas import AristaView

if TYPE_CHECKING:
    from .nucleo import Boveda

_TEXTOS: dict[type[StrEnum], dict[str, str]] = {
    JobState: {"pendiente": "Pendiente", "ejecutando": "En marcha", "parcial": "A medias", "completo": "Completo",
               "completo_sin_hechos": "Completo, sin conocimiento que publicar", "fallido": "Fallido", "cancelado": "Cancelado"},
    Stage: {"en_cola": "En cola", "detectando": "Detectando el formato", "leyendo": "Leyendo el documento",
            "fragmentando": "Dividiendo en fragmentos", "extrayendo": "Extrayendo conocimiento", "resolviendo": "Resolviendo identidades",
            "publicando": "Publicando", "terminado": "Terminado"},
    JobOperation: {"procesar": "Procesar", "reanudar": "Reanudar", "reprocesar": "Volver a procesar", "cancelar": "Cancelar"},
    TemporalPrecision: {"exacta": "fecha exacta", "intervalo": "intervalo", "aproximada": "aproximada", "relativa": "relativa a otro momento",
                        "desconocida": "fecha desconocida", "anio": "solo el año", "periodo": "periodo", "duracion": "duración",
                        "orden_narrativo": "por orden del relato", "orden_sesion": "durante una sesión"},
    Severidad: {"info": "Información", "aviso": "Aviso", "error": "Error"},
    Permiso: {"ver_referencia": "Ver la referencia", "dirigir": "Dirigir", "ver_secreto": "Ver lo secreto", "ver_futuro": "Ver lo futuro",
              "clasificar": "Clasificar", "administrar": "Administrar"},
    DecidedBy: {"motor": "el motor", "humano": "una persona"},
}

#: Los que se pueden elegir al clasificar.
NIVELES = tuple(n for n in NivelVisibilidad if n != NivelVisibilidad.pendiente_clasificacion)
#: Lo que hay que saber antes de elegir uno que después no se abre con un permiso.
AYUDA_NIVEL = {
    **{n: "Lo verán quien dirige el ámbito y aquellos a quienes se revele." for n in (NivelVisibilidad.grupo, NivelVisibilidad.personaje)},
    NivelVisibilidad.usuario: "Es de una sola persona: ningún permiso lo abre, tampoco el de quien dirige.",
    NivelVisibilidad.denegado: "Ningún permiso ni revelación lo abre: nadie podrá volver a decidirlo ni deshacerlo desde la web, tampoco tú."}


def es(valor: StrEnum) -> str:
    propios = _TEXTOS.get(type(valor))
    return propios[valor.value] if propios is not None else textos.texto(valor)


#: Los códigos del registro y de las incidencias son palabras en castellano, sin tildes ni espacios.
_PALABRAS = {k: v for v in ("contraseña", "bóveda", "ámbito", "sesión", "revelación", "afirmación", "corrección", "aplicación", "evaluación", "clasificación",
                            "publicación", "conexión", "orígenes", "página", "fusión", "excepción", "límite", "extracción", "validación", "resolución",
                            "código", "versión", "modificación", "inválido", "inválida", "válido", "válida", "vacío", "vacía", "decisión", "petición", "verificación",
                            "sección", "tamaño", "máximo", "máxima", "reanudación", "cancelación", "generación", "visión", "membresía", "dirección", "ningún")
             for k in ("".join(c for c in unicodedata.normalize("NFKD", v) if not unicodedata.combining(c)),)}


#: Los que, palabra por palabra, no dirían lo que pasó.
_ENTEROS = {"proveedores_autorizar_boveda": "Autorizar que un proveedor externo reciba esta bóveda",
            "proveedores_retirar_boveda": "Dejar de enviar esta bóveda a un proveedor externo",
            "nombre_no_utf8": "El nombre tiene caracteres que no se entienden: cámbialo",
            "entrada_ilegible": "No se ha podido leer: revisa sus permisos",
            "carpeta_ilegible": "No se ha podido entrar en la carpeta: revisa sus permisos",
            "raiz_no_disponible": "La carpeta de las bóvedas no contesta",
            "raiz_vacia_posible_montaje_caido": "La carpeta de las bóvedas está vacía: puede que no esté montada",
            "boveda_vacia_posible_montaje_caido": "Su carpeta está vacía: puede que no esté montada",
            "boveda_desaparecida_posible_montaje_caido": "Su carpeta ya no está: puede que no esté montada",
            "boveda_ilegible": "No se ha podido leer su carpeta",
            "nombre_de_boveda_invalido": "Con ese nombre no puede ser una bóveda: ponle alguna letra o cifra",
            "id_de_boveda_repetido": "Otra carpeta da el mismo identificador: no se lee ninguna de las dos hasta que una cambie de nombre"}


def legible(codigo: str) -> str:
    """Un código del registro o de una incidencia, para leerlo."""
    if codigo in _ENTEROS:
        return _ENTEROS[codigo]
    t = " ".join(_PALABRAS.get(p, p) for p in codigo.split("_"))
    return t[:1].upper() + t[1:]


def cifra(v: int | None) -> str:
    """Lo que no se sabe no es cero."""
    return "sin dato" if v is None else f"{v:,}".replace(",", ".")


def cuantos(v: int | None, uno: str, varios: str) -> str:
    return "sin dato" if v is None else f"{cifra(v)} {uno if v == 1 else varios}"


def a_ojo(v: float, de: str, menos: bool) -> str:
    """El consumo de una bóveda, que el servicio da ya redondeado. `menos`: no llega a esa cantidad."""
    if de == "tokens":
        t = cifra(v)
    elif de == "euros":
        t = f"{v:.2f} €".replace(".", ",")
    else:
        m = int(v) // 60
        t = f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"
    return f"menos de {t}" if menos else f"unos {t}" if de == "tokens" and v else t


def euros(v: float | None) -> str:
    return "sin dato" if v is None else f"{v:.4f}".replace(".", ",") + " €" if 0 < v < 0.01 else f"{v:.2f}".replace(".", ",") + " €"


def duracion(v: float | None) -> str:
    if v is None:
        return "sin dato"
    if 0 < v < 1:
        return "menos de 1 s"
    h, m, s = int(v) // 3600, int(v) % 3600 // 60, int(v) % 60
    return f"{h} h {m} min" if h else f"{m} min {s} s" if m else f"{s} s"


def estado_de_cola(valor: str) -> str:
    """El de un documento en la cola llega como texto, y puede no tener trabajo."""
    return "Sin procesar" if valor == "sin_trabajo" else _TEXTOS[JobState][valor]


def etapa(valor: str) -> str:
    return _TEXTOS[Stage][valor]


def quien_decide(valor: str) -> str:
    """`ClaimView.decided_by` es texto."""
    return _TEXTOS[DecidedBy].get(valor, valor)


def tiempo(t: TemporalValue, boveda: Boveda) -> str:
    """Lo que dice la fuente, sin convertir ni completar nada. `boveda`: de quien lee depende cómo se nombra una sesión."""
    if t.original_text:
        dicho = textos.cita(t.original_text)
    elif t.start and t.end:
        dicho = f"de {t.start} a {t.end}"
    elif t.start:
        dicho = f"desde {t.start}" if t.open_end else t.start
    elif t.end:
        dicho = f"hasta {t.end}"
    elif t.session_order is not None:
        return boveda.en_sesion(t.session_order, t.session_id).strip() or es(t.precision)
    elif t.duration is not None:
        dicho = textos.cita(t.duration.original_text)
    else:
        dicho = es(t.precision)
    calendario = (t.calendar or "").strip()
    return dicho if calendario in ("", "desconocido", "gregoriano") else f"{dicho} (calendario {calendario})"


def instante(d: datetime | float) -> Markup:
    """En UTC, y dicho; `hora.js` lo pasa a la hora de quien mira. Solo lleva números: nada de aquí viene de un documento."""
    d = datetime.fromtimestamp(d, timezone.utc) if isinstance(d, (int, float)) else d.astimezone(timezone.utc)
    return Markup('<time datetime="{}">{} (UTC)</time>').format(d.strftime("%Y-%m-%dT%H:%M:%SZ"), d.strftime("%d-%m-%Y %H:%M"))


def fecha(iso: str) -> str:
    """La de una corrección, que llega como texto."""
    try:
        return instante(datetime.fromisoformat(iso))
    except ValueError:
        return iso


def natural(texto: str) -> list[tuple[int, int, str]]:
    """Para ordenar como lo haría una persona: «Vecina 2» antes que «Vecina 10», sin mirar mayúsculas ni tildes."""
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.findall("[0-9]+|[^0-9]+", _plano(texto))]


def _plano(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto).casefold() if not unicodedata.combining(c))


def letra(texto: str) -> str:
    """La inicial por la que se busca en una lista larga; lo que no empieza por una letra va junto."""
    c = _plano(texto)[:1].upper()
    return c if c.isalpha() else "#"


def reservado(n: NivelVisibilidad) -> bool:
    """No lo ve cualquiera que pertenezca al ámbito."""
    return n not in (NivelVisibilidad.general, NivelVisibilidad.referencia, NivelVisibilidad.campana, NivelVisibilidad.partida)


def matices(c: ClaimView | AristaView, hablante: str | None) -> list[str]:
    """Lo que impide leer la afirmación como un hecho del mundo sin más. Se enseña siempre junto a ella."""
    res = []
    if c.modality != Modality.hecho:
        res.append(es(c.modality))
    a = c.attribution
    if a is not None and not (a.kind in (AttributionKind.narrador, AttributionKind.documento) and a.stance in (None, Postura.afirma)):
        res.append(f"según {hablante}" if hablante else es(a.kind))
        if a.stance is not None:
            res.append(es(a.stance))
    return res


def anonima(c: ClaimView) -> bool:
    """Habla de algo de lo que quien lee no ve ningún nombre: se enseña con su cita, y sin enlace a una ficha que no hay."""
    return textos.SIN_NOMBRE in (c.subject_label, c.object_label)


def niega(c: ClaimView | AristaView) -> bool:
    return c.polarity == Polarity.negativa


def gemelas(cs: Sequence[ClaimView]) -> dict[str, str]:
    """Las que dicen lo mismo con las mismas palabras se publican aparte si algo las distingue: en qué, para que no parezcan un error."""
    grupos: dict[tuple, list[ClaimView]] = {}
    for c in cs:
        grupos.setdefault((c.subject_id, c.predicate.code, c.object_entity_id, c.object_label, c.polarity), []).append(c)
    distinguen = {
        # De una cita sin documento no se sabe de qué fuente es: que se distingan en eso lo diría.
        "la fuente": lambda c: sorted({e.vault_path for e in c.evidences}) if sabida else None, "cuándo": lambda c: c.valid_time, "la vigencia": lambda c: c.vigencia,
        "los detalles": lambda c: c.qualifiers, "si es un hecho o no": lambda c: (c.modality, c.attribution), "el estado": lambda c: c.state,
        "el ámbito": lambda c: c.ambito_id, "quién puede verla": lambda c: c.nivel_visibilidad}
    res = {}
    for iguales in grupos.values():
        if len(iguales) > 1:
            sabida = all(e.document_title for c in iguales for e in c.evidences)
            en = [t for t, dato in distinguen.items() if any(dato(c) != dato(iguales[0]) for c in iguales[1:])] or ["las citas"]
            cuantas = "otra que dice" if len(iguales) == 2 else f"otras {len(iguales) - 1} que dicen"
            res |= {c.claim_id: f"Hay {cuantas} lo mismo. Se distinguen en: {', '.join(en)}." for c in iguales}
    return res
