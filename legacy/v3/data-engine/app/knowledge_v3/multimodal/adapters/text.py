# -*- coding: utf-8 -*-
"""Adaptador de texto plano y notas.

Un episodio por parrafo (`modality=TEXT`), un fragmento de evidencia por frase
(`media_type=EMBEDDED_TEXT`). Los offsets del fragmento son relativos al TEXTO
DEL EPISODIO, no al fichero: el episodio es la unidad direccionable del
contrato, y un offset relativo al fichero obligaria a reabrir la fuente para
verificar una cita.

DOCUMENTOS LARGOS
-----------------
El contrato congelado pone techo a lo que cabe en un documento:
`SourceEpisode.text` (`EPISODE_TEXT_MAX_CHARS`) y `EvidenceFragment.
literal_text`/`normalized_text` (`FRAGMENT_TEXT_MAX_CHARS`). Hasta ahora, UN
parrafo o UNA frase sin puntuacion que pasara del techo hacia que el validador
rechazase la fuente ENTERA: un manual de cuatrocientas paginas se perdia por
una tabla mal extraida. El techo es correcto -- un episodio es la unidad que
se cita y se revisa, y una cita de doscientos mil caracteres no es una cita --,
asi que no se toca: lo que pasa del techo se TROCEA (`textutil.split_bounded`)
en episodios o fragmentos consecutivos, cada uno con sus offsets exactos y su
pagina. Por debajo del techo la segmentacion es identica a la de siempre.
"""
from __future__ import annotations

from ..base import AdapterOutput, EpisodeDraft, FragmentDraft, IngestOptions, SourceAdapter, SourceInput
from ..quality import normalize_text, text_quality
from ..textutil import (
    decode_text,
    normalize_newlines,
    split_bounded,
    split_paragraphs,
    split_sentences,
)

#: Techo de `SourceEpisode.text` en `source-episode-v3.schema.json`
#: (`maxLength`). Un test lo compara con el esquema: si el contrato cambia,
#: esto no se queda atras en silencio.
EPISODE_TEXT_MAX_CHARS = 200_000

#: Techo de `EvidenceFragment.literal_text` y de `normalized_text` en
#: `evidence-fragment-v3.schema.json` (`maxLength`). Mismo testigo.
FRAGMENT_TEXT_MAX_CHARS = 20_000

#: Lo que mas puede crecer un caracter al pasar por NFKC (U+FDFA da 18). El
#: `normalized_text` del fragmento sale de NFKC y tiene el MISMO techo que el
#: literal: una frase de 14.000 caracteres llena de ligaduras de PDF (U+FB01
#: -> `fi`) cabe como literal y revienta como normalizado.
_NFKC_MAX_EXPANSION = 18


def _fragment_fits(sentence: str) -> bool:
    """Si esta frase cabe como fragmento, literal Y normalizada."""
    if len(sentence) > FRAGMENT_TEXT_MAX_CHARS:
        return False
    if len(sentence) * _NFKC_MAX_EXPANSION <= FRAGMENT_TEXT_MAX_CHARS:
        return True
    return len(normalize_text(sentence)) <= FRAGMENT_TEXT_MAX_CHARS


def _bounded_fragment_spans(
    offset: int, sentence: str, max_chars: int
) -> list[tuple[int, int, str]]:
    """Una frase que no cabe, en trozos que si caben. Offsets sobre el episodio."""
    out: list[tuple[int, int, str]] = []
    for start, end, piece in split_bounded(sentence, max_chars):
        if _fragment_fits(piece) or max_chars <= 1:
            out.append((offset + start, offset + end, piece))
        else:
            out.extend(_bounded_fragment_spans(offset + start, piece, max(1, max_chars // 2)))
    return out


def fragment_spans(episode_text: str) -> list[tuple[int, int, str]]:
    """Frases del episodio; la que pase del techo del contrato, troceada."""
    out: list[tuple[int, int, str]] = []
    for start, end, sentence in split_sentences(episode_text):
        if _fragment_fits(sentence):
            out.append((start, end, sentence))
        else:
            out.extend(_bounded_fragment_spans(start, sentence, FRAGMENT_TEXT_MAX_CHARS))
    return out


def episode_texts(paragraph: str) -> list[str]:
    """El parrafo como texto de episodio; si pasa del techo, en trozos."""
    if len(paragraph) <= EPISODE_TEXT_MAX_CHARS:
        return [paragraph]
    return [piece for _, _, piece in split_bounded(paragraph, EPISODE_TEXT_MAX_CHARS)]


def episodes_from_text(
    text: str, *, page: int | None = None, media_type: str = "EMBEDDED_TEXT"
) -> list[EpisodeDraft]:
    """Parrafos -> episodios TEXT con un fragmento por frase.

    Normaliza saltos de linea antes de segmentar (idempotente): el texto puede
    venir de `decode_text`, que ya lo hizo, o de un extractor como pypdf, que
    no. Los offsets se refieren al texto normalizado.

    Un parrafo o una frase que no quepan en el contrato se trocean (ver
    "DOCUMENTOS LARGOS" arriba); cada trozo conserva `page`.
    """
    text = normalize_newlines(text)
    drafts: list[EpisodeDraft] = []
    for _, _, paragraph in split_paragraphs(text):
        for episode_text in episode_texts(paragraph):
            fragments = [
                FragmentDraft(
                    literal_text=sentence,
                    start=start,
                    end=end,
                    media_type=media_type,
                    confidence=1.0,
                    page=page,
                )
                for start, end, sentence in fragment_spans(episode_text)
            ]
            drafts.append(
                EpisodeDraft(
                    modality="TEXT",
                    text=episode_text,
                    page=page,
                    quality=text_quality(episode_text),
                    fragments=fragments,
                )
            )
    return drafts


class PlainTextAdapter(SourceAdapter):
    """`TEXT` y `NOTE`: el caso base, sin ningun proveedor por medio."""

    name = "knowledge_v3.multimodal.adapters.text"
    source_kinds = ("TEXT", "NOTE")
    mime_types = ("text/plain",)
    extensions = (".txt", ".text", ".note")
    is_stub = False

    def extract(self, source: SourceInput, options: IngestOptions) -> AdapterOutput:
        text = decode_text(source.data, where=source.original_name)
        episodes = episodes_from_text(text)
        if not episodes:
            from .. import errors

            raise errors.NormalizationError(
                errors.EMPTY_SOURCE,
                f"{source.original_name} no contiene texto: 0 parrafos",
            )
        return AdapterOutput(
            source_kind=source.source_kind or "TEXT",
            mime_type="text/plain",
            episodes=episodes,
            trace_steps=[self.local_step(["episodes", "text", "evidence_fragments"])],
            report={"paragraphs": len(episodes), "characters": len(text)},
        )
