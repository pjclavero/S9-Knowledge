# -*- coding: utf-8 -*-
"""Segmentacion textual determinista y decodificacion de bytes.

Todo lo de este modulo devuelve tramos `(start, end, texto)` con offsets
ABSOLUTOS sobre la cadena de entrada, de forma que siempre se cumple
`texto == entrada[start:end]`. Es la base del invariante de anclaje: si la
segmentacion mintiera aqui, toda la evidencia aguas abajo apuntaria mal.

Normalizacion de saltos de linea — decision documentada
-------------------------------------------------------
`decode_text()` convierte CRLF y CR sueltos a LF ANTES de segmentar. Los
offsets de todo el subsistema se refieren, por tanto, al **texto normalizado**,
no a los bytes originales del fichero.

Es una decision, y estas son las dos razones:

1. Sin ella, un `.txt` de Windows no casa con el separador de parrafos
   (`\\n\\s*\\n`) y el fichero ENTERO acaba en un unico episodio; pasado de
   200.000 caracteres, el contrato lo rechaza y la fuente se pierde por
   completo. La granularidad de episodios no puede depender del sistema
   operativo donde se escribio el fichero.
2. El anclaje sigue siendo verificable: `episode.text[start:end]` es exacto
   contra el texto del episodio, que es la unidad direccionable del contrato.
   Quien quiera volver a los bytes originales tiene `content_hash` del asset.

La normalizacion es idempotente, asi que aplicarla dos veces en la cadena no
cambia nada.
"""
from __future__ import annotations

import re

from . import errors

#: Fin de frase: puntuacion terminal seguida de espacio o fin de linea. No
#: pretende ser un segmentador linguistico: pretende ser reproducible.
_SENTENCE_END = re.compile(r"[.!?…](?=\s|$)")

#: Separador de parrafos: una o mas lineas en blanco.
_PARAGRAPH_SPLIT = re.compile(r"\n[ \t]*\n")

#: Bytes de control que no aparecen en texto legible y delatan un binario.
_BINARY_MARKERS = bytes(range(0, 9)) + bytes(range(14, 32))


def normalize_newlines(text: str) -> str:
    """CRLF y CR sueltos -> LF. Idempotente.

    Se aplica ANTES de segmentar, de modo que los offsets se refieren al texto
    normalizado (ver la nota del encabezado del modulo).
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def decode_text(data: bytes, *, where: str = "fuente") -> str:
    """Decodifica UTF-8 estricto, rechaza binarios y normaliza saltos de linea.

    No usa `errors="replace"`: sustituir bytes ilegibles por `�` produce un
    texto que parece valido y no lo es, y ese texto acabaria como evidencia
    literal de algo que nadie escribio.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    sample = data[:4096]
    if b"\x00" in sample or sum(sample.count(bytes([b])) for b in _BINARY_MARKERS) > 0:
        raise errors.NormalizationError(
            errors.CORRUPT_SOURCE,
            f"{where} contiene bytes de control binarios: no es texto",
        )
    try:
        return normalize_newlines(data.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise errors.NormalizationError(
            errors.UNDECODABLE_TEXT, f"{where} no es UTF-8 valido: {exc}"
        ) from exc


def strip_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Recorta espacios en los extremos de `[start, end)` conservando offsets."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def split_paragraphs(text: str) -> list[tuple[int, int, str]]:
    """Parrafos separados por linea en blanco, con offsets absolutos."""
    spans: list[tuple[int, int, str]] = []
    cursor = 0
    for match in _PARAGRAPH_SPLIT.finditer(text):
        spans.append((cursor, match.start(), text))
        cursor = match.end()
    spans.append((cursor, len(text), text))
    out: list[tuple[int, int, str]] = []
    for start, end, _ in spans:
        start, end = strip_span(text, start, end)
        if start < end:
            out.append((start, end, text[start:end]))
    return out


#: Corte de palabra a final de linea: letra, guion (o guion blando U+00AD),
#: salto, y la palabra sigue en MINUSCULA. Con mayuscula detras es mas probable
#: un compuesto o un nombre propio («anglo-\nNormando») y no se toca.
_WORD_BREAK = re.compile(r"(\w+)[-­]\n(\w+)")


def _join_word_break(match: "re.Match[str]") -> str:
    antes, despues = match.group(1), match.group(2)
    if not (antes[-1].isalpha() and despues[0].isalpha() and despues[0].islower()):
        return match.group(0)
    # MISMA LONGITUD: «pala-\nbra» (10) -> «  palabra» (10). Los dos caracteres
    # que sobran (guion y salto) pasan a ser dos espacios DELANTE de la palabra
    # unida, de modo que nada de lo que hay antes ni despues se desplaza: solo
    # cambian los offsets DENTRO de esa palabra.
    return "  " + antes + despues


def join_wrapped_lines(text: str) -> str:
    """Las lineas visuales de un PDF, vueltas a unir en su parrafo. MISMA LONGITUD.

    pypdf termina cada linea VISUAL con `\\n`, y el extractor trata `\\n` como
    fin de frase (`extraction/text.py`, `_SENTENCE_END_RE`). Sin esto, toda
    relacion cuyo sujeto y objeto caen en lineas distintas se perdia: «Sela
    Marrec es miembro de la\\nCofradia de Ambar» eran dos frases.

    Que hace, sin cambiar la longitud del texto (cada posicion sigue siendo la
    misma, salvo dentro de una palabra cortada):

      1. une los cortes de palabra con guion a final de linea («pala-\\nbra»
         -> «  palabra»), solo si la palabra sigue en minuscula;
      2. convierte en espacio todo salto de linea SUELTO;
      3. deja intactos los saltos que forman parte de una linea en blanco
         (`\\n[ \\t]*\\n`): siguen separando parrafos, igual que en un texto.

    Limite declarado: un compuesto real partido justo en su guion y seguido de
    minuscula («franco-\\nprusiana») se une sin guion («francoprusiana»). Es el
    precio de recuperar las palabras cortadas, que son mucho mas frecuentes en
    un libro maquetado.
    """
    text = _WORD_BREAK.sub(_join_word_break, normalize_newlines(text))
    protegidos: set[int] = set()
    for match in _PARAGRAPH_SPLIT.finditer(text):
        for posicion in range(match.start(), match.end()):
            if text[posicion] == "\n":
                protegidos.add(posicion)
    if "\n" not in text:
        return text
    return "".join(
        " " if caracter == "\n" and posicion not in protegidos else caracter
        for posicion, caracter in enumerate(text)
    )


def split_bounded(text: str, max_chars: int) -> list[tuple[int, int, str]]:
    """Tramos consecutivos de `text` de como mucho `max_chars`, con offsets absolutos.

    Existe para los documentos LARGOS (manuales, libros en PDF): un parrafo o
    una frase que pase del techo del contrato congelado no puede rechazar el
    documento entero, y subir el techo seria cambiar un contrato para tapar un
    problema de segmentacion. Se trocea, y cada trozo sigue cumpliendo
    `trozo == text[start:end]`, asi que la evidencia sigue anclada.

    Donde corta, por orden de preferencia y SIEMPRE dentro de la ventana:

      1. en el ultimo salto de linea (un PDF lo pone al final de cada linea);
      2. tras el ultimo fin de frase;
      3. en el ultimo espacio o tabulador;
      4. si no hay nada de eso (una ristra sin blancos), en seco.

    Los blancos de los extremos se recortan como en `split_paragraphs`, y un
    trozo que quede solo con blancos no se emite. No pierde texto: entre dos
    trozos consecutivos solo quedan blancos.
    """
    if max_chars < 1:
        raise ValueError(f"max_chars tiene que ser >= 1, no {max_chars}")
    out: list[tuple[int, int, str]] = []
    total = len(text)
    cursor = 0
    while cursor < total:
        while cursor < total and text[cursor].isspace():
            cursor += 1
        if cursor >= total:
            break
        limit = cursor + max_chars
        if limit >= total:
            end = total
        else:
            cut = text.rfind("\n", cursor + 1, limit)
            if cut == -1:
                last = None
                for last in _SENTENCE_END.finditer(text, cursor, limit):
                    pass
                if last is not None and last.end() > cursor:
                    cut = last.end()
            if cut == -1:
                cut = max(text.rfind(" ", cursor + 1, limit),
                          text.rfind("\t", cursor + 1, limit))
            end = cut if cut > cursor else limit
        start, stop = strip_span(text, cursor, end)
        if start < stop:
            out.append((start, stop, text[start:stop]))
        cursor = end
    return out


def split_sentences(text: str) -> list[tuple[int, int, str]]:
    """Frases de `text`, con offsets absolutos sobre `text`.

    Si no hay puntuacion terminal, devuelve el texto entero como una frase: es
    preferible un fragmento largo y correcto a varios cortos e inventados.
    """
    out: list[tuple[int, int, str]] = []
    cursor = 0
    for match in _SENTENCE_END.finditer(text):
        end = match.end()
        start, end = strip_span(text, cursor, end)
        if start < end:
            out.append((start, end, text[start:end]))
        cursor = match.end()
    start, end = strip_span(text, cursor, len(text))
    if start < end:
        out.append((start, end, text[start:end]))
    return out
