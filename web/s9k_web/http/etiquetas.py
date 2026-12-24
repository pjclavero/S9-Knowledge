"""Textos en castellano que `s9k_web.textos` aún no tiene, y los formatos de las plantillas.

Un valor sin texto es un fallo del programa (`KeyError`), nunca un código en pantalla."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum

from s9k_contrato.comun import Postura, Severidad, TemporalPrecision, TemporalValue
from s9k_contrato.conocimiento import AttributionKind, DecidedBy, Modality, Polarity
from s9k_contrato.ejecucion import JobOperation, JobState, Stage
from s9k_contrato.web import ClaimView

from .. import textos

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
    DecidedBy: {"motor": "el motor", "humano": "una persona"},
}


def es(valor: StrEnum) -> str:
    propios = _TEXTOS.get(type(valor))
    return propios[valor.value] if propios is not None else textos.texto(valor)


def quien_decide(valor: str) -> str:
    """`ClaimView.decided_by` es texto."""
    return _TEXTOS[DecidedBy].get(valor, valor)


def tiempo(t: TemporalValue) -> str:
    """Lo que dice la fuente, sin convertir ni completar nada."""
    if t.original_text:
        dicho = textos.cita(t.original_text)
    elif t.start and t.end:
        dicho = f"de {t.start} a {t.end}"
    elif t.start:
        dicho = f"desde {t.start}" if t.open_end else t.start
    elif t.end:
        dicho = f"hasta {t.end}"
    elif t.session_order is not None:
        return f"en la sesión {t.session_order}"
    elif t.duration is not None:
        dicho = textos.cita(t.duration.original_text)
    else:
        dicho = es(t.precision)
    calendario = (t.calendar or "").strip()
    return dicho if calendario in ("", "desconocido", "gregoriano") else f"{dicho} (calendario {calendario})"


def instante(d: datetime | float) -> str:
    """Con su huso, el del servidor."""
    d = datetime.fromtimestamp(d, timezone.utc) if isinstance(d, (int, float)) else d
    return d.astimezone().strftime("%d-%m-%Y %H:%M (%Z)")


def matices(c: ClaimView, hablante: str | None) -> list[str]:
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


def niega(c: ClaimView) -> bool:
    return c.polarity == Polarity.negativa
