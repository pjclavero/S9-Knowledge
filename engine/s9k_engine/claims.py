"""Etapa 6 — de los hechos extraídos a borradores de `Claim`/`Event` (especificación §6.1 y §6.3).

Sin ontología cerrada: el predicado es el que propone el modelo en
castellano, con código estable derivado. Lo que el modelo omite no se completa
con los valores por defecto del contrato: una afirmación sin polaridad,
modalidad o atribución válidas se descarta con su motivo. Las fechas solo se
conservan si son literales de la cita; un calendario no se convierte.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from s9k_contrato.comun import ComparadorValor, Etiqueta, Granularidad, TemporalPrecision, TemporalValue, TipoCalendario, TypedValue, ValueKind
from s9k_contrato.conocimiento import (Attribution, AttributionKind, Modality, Polarity,
                                       es_predicado_generico)
from s9k_contrato.validacion import _etiqueta_no_castellano  # misma regla que aplica validar_lote

from .anchoring import Anclaje, EstadoAnclaje, anclar_dentro, apariciones, apariciones_tolerantes, tramos_por_flexion
from .langextract_adapter import atributo, atributo_lista

#: Palabras de enlace que no aportan significado propio a una cita (varias lenguas).
_ENLACES = frozenset({"y", "e", "o", "u", "ni", "de", "del", "la", "el", "los", "las", "con", "a", "al",
                      "and", "or", "the", "of", "with", "et", "ou", "le", "les", "des", "du", "avec"})


def slug(texto: str) -> str | None:
    t = unicodedata.normalize("NFD", texto.casefold())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")[:64].rstrip("_")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", t or ""):
        return None
    return t


def etiqueta(texto: str | None) -> Etiqueta | None:
    """Etiqueta abierta con código estable; None si no es castellano visible."""
    if not texto:
        return None
    texto = texto.strip()[:120]
    code = slug(texto)
    if code is None or _etiqueta_no_castellano(texto):
        return None
    return Etiqueta(code=code, label_es=texto, is_new=True)


def solo_nombres(cita: str, extremos: list[str]) -> bool:
    """La cita no contiene más que los nombres de los extremos y palabras de enlace."""
    resto = cita
    for e in sorted(extremos, key=len, reverse=True):
        resto = resto.replace(e, " ")
    palabras = [p for p in re.findall(r"\w+", resto.casefold()) if p not in _ENLACES]
    return not palabras


def tiempo(ex, cita: str) -> tuple[TemporalValue | None, str | None]:
    """TemporalValue literal. Devuelve (valor, motivo de bloqueo o None)."""
    original = atributo(ex, "tiempo_texto")
    if not original:
        return None, None
    if original not in cita:
        return None, "tiempo_no_literal"
    cal = atributo(ex, "tiempo_calendario") or "desconocido"
    try:
        prec = TemporalPrecision(atributo(ex, "tiempo_precision") or "desconocida")
    except ValueError:
        prec = TemporalPrecision.desconocida
    ini, fin = atributo(ex, "tiempo_inicio"), atributo(ex, "tiempo_fin")
    motivo = None
    contraste = contraste_fecha([v for v in (ini, fin) if v], original) if (ini or fin) else "sustentada"
    if contraste == "inventada":
        motivo = "fecha_no_sustentada"       # una cifra que no está en la cita = fecha inventada
    elif contraste == "aproximada":
        # Tercera revisión: la fecha está y es la escrita, con su acotación («hacia», «verano de»).
        prec = TemporalPrecision.aproximada if prec != TemporalPrecision.intervalo else prec
    elif contraste == "sin_contraste":
        # N5 (segunda revisión): «50 a. C.», «3/5/1204», «3 mai 1204»: las cifras están, pero su lectura (era,
        # orden día/mes, mes en otra lengua) no se puede contrastar. Se conserva el texto literal, sin valor
        # estructurado, y el hecho sigue su curso (no se bloquea por la fecha).
        return TemporalValue(precision=TemporalPrecision.desconocida, calendar=cal, original_text=original), None
    if not motivo and bool(ini) != bool(fin):
        # Punto 2 (24-12-2026), cronología con un solo extremo: «desde X» abre un periodo y «hasta X» lo cierra
        # (preposiciones del castellano general, ya admitidas en `_PALABRAS_DE_FECHA`). El extremo que da el modelo
        # debe ser el que marca el texto: un «intervalo» de un solo extremo sin esa marca, o con la contraria, no
        # está escrito; una fecha puntual con «desde»/«hasta» delante tampoco es un punto. Sin marca coherente se
        # conserva el texto, sin fechas; con ella, el periodo (va a `vigencia`). Sin inferir: `open_end` sigue falso.
        pal = set(re.findall(r"\w+", original.casefold()))
        abre, cierra = "desde" in pal and "hasta" not in pal, "hasta" in pal and "desde" not in pal
        marca = bool((abre and ini) or (cierra and fin))
        if prec == TemporalPrecision.intervalo and not marca:
            prec = TemporalPrecision.desconocida
        elif prec in (TemporalPrecision.exacta, TemporalPrecision.anio) and (abre or cierra):
            prec = TemporalPrecision.intervalo if marca else TemporalPrecision.desconocida
    if motivo or prec in (TemporalPrecision.desconocida, TemporalPrecision.relativa):
        # relativa sin referencia localizada: se conserva el texto, sin fechas ni orden inventado
        return TemporalValue(precision=TemporalPrecision.desconocida, calendar=cal, original_text=original), motivo
    if prec == TemporalPrecision.intervalo and not (ini or fin):
        return TemporalValue(precision=TemporalPrecision.desconocida, calendar=cal, original_text=original), None
    try:
        return TemporalValue(precision=prec, calendar=cal, start=ini, end=fin, original_text=original,
                             **forma_de_fecha(cal, ini, fin)), None
    except ValueError:
        # A1: una fecha que el contrato rechaza (1204-13-45 gregoriana): se conserva el texto, sin fechas.
        return TemporalValue(precision=TemporalPrecision.desconocida, calendar=cal, original_text=original), \
            "fecha_invalida"


#: Meses (castellano general) para comprobar el mes de una fecha ISO contra el texto literal.
_MESES = {m: i + 1 for i, m in enumerate(("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                                          "septiembre", "octubre", "noviembre", "diciembre"))}
_MESES["setiembre"] = 9
_ISO = re.compile(r"^(-?)(\d{1,6})(?:-(\d{1,2}))?(?:-(\d{1,2}))?$")


#: Palabras gramaticales de una fecha en castellano general (no de una obra): artículos, preposiciones y los
#: sustantivos «año» y «día». Cualquier otra palabra («siglo», «a. C.», un mes en otra lengua) deja la fecha
#: sin contrastar.
_PALABRAS_DE_FECHA = frozenset({"de", "del", "el", "la", "en", "a", "al", "año", "día", "y", "entre", "desde", "hasta"})
#: Tercera revisión: acotaciones generales del castellano que dicen que la fecha no es exacta o que es una parte del
#: periodo escrito («hacia 1204», «verano de 1204», «a finales de mayo de 1204»). Lista cerrada y positiva: cualquier
#: otra palabra («antes», «después», «siglo», «a. C.») sigue dejando la fecha sin contrastar.
_ACOTACIONES_DE_FECHA = frozenset({"hacia", "circa", "aproximadamente", "alrededor", "torno", "cerca", "durante",
                                   "primavera", "verano", "otoño", "invierno", "principios", "comienzos", "inicios",
                                   "mediados", "finales", "fines"})
#: Intervalo de dos años escrito con guion («1120-1175», «1120–1175»).
_INTERVALO = re.compile(r"(?<![\d/.,:-])(\d{1,6})\s*[-–]\s*(\d{1,6})(?![\d/.,:-])")


def contraste_fecha(valores: list[str], original: str) -> str:
    """N5 (segunda revisión), sobre todas las fechas del tiempo (inicio y fin) a la vez:

    - «inventada»: algún año o día no es un número completo del texto (ni siquiera unido: «1.204»), o el mes
      contradice el nombre castellano del mes escrito;
    - «sustentada»: cada componente se lee sin interpretación (año como número suelto, mes por su nombre
      castellano, día como «N de <mes>»), solo hay palabras gramaticales de fecha y ninguna cifra sin explicar
      (un día escrito puede quedar fuera de una fecha menos fina: «1204» de «3 de mayo de 1204»);
    - «aproximada» (tercera revisión): sustentada salvo por acotaciones generales («hacia 1204», «verano de 1204»):
      la fecha se conserva con precisión aproximada;
    - «sin_contraste»: lo demás (era «a. C.», número compuesto «3/5/1204», mes en otra lengua, «siglo»…).

    Un intervalo escrito con guion («1120-1175») cuenta como dos años sueltos si son el inicio y el fin, en orden."""
    bajo = original.casefold()
    iv = [(int(x.group(1)), int(x.group(2))) for x in _INTERVALO.finditer(bajo)]
    if len(iv) == 1 and len(valores) == 2 and all(_ISO.match(v.strip()) and not _ISO.match(v.strip()).group(3)
                                                  for v in valores) \
            and (int(_ISO.match(valores[0].strip()).group(2)), int(_ISO.match(valores[1].strip()).group(2))) == iv[0] \
            and iv[0][0] < iv[0][1] and not any(_ISO.match(v.strip()).group(1) for v in valores):
        bajo = _INTERVALO.sub(r"\1 a \2", bajo)
    simples = [int(n) for n in re.findall(r"\d+", bajo)]
    unidos = {int(re.sub(r"\D", "", x)) for x in re.findall(r"\d+(?:[/.,:-]\d+)+", bajo)}
    nombres_mes = {n for w, n in _MESES.items() if re.search(rf"\b{w}\b", bajo)}
    dias_escritos = [int(d) for d in re.findall(r"\b(\d{1,2})\s+de\s+(?:" + "|".join(_MESES) + r")\b", bajo)]
    resultado = "sustentada"
    explicados: list[int] = []
    for v in valores:
        m = _ISO.match(v.strip())
        if m is None:
            if not all(int(n) in simples or int(n) in unidos for n in re.findall(r"\d+", v)):
                return "inventada"
            resultado = "sin_contraste"
            continue
        anio, mes, dia = int(m.group(2)), m.group(3), m.group(4)
        for n in [anio] + ([int(dia)] if dia else []):
            if n not in simples and n not in unidos:
                return "inventada"
        if (mes is not None and nombres_mes and int(mes) not in nombres_mes) \
                or (anio in simples and simples.count(anio) - dias_escritos.count(anio) <= 0):
            return "inventada"                    # el mes contradice el escrito, o el «año» es el día escrito
        if m.group(1) or anio not in simples \
                or (mes is not None and int(mes) not in nombres_mes) or (dia is not None and int(dia) not in dias_escritos):
            resultado = "sin_contraste"
        explicados += [anio] + ([int(dia)] if dia else [])
    if resultado != "sustentada":
        return resultado
    if unidos or len(nombres_mes) > 1:
        return "sin_contraste"
    palabras = re.findall(r"[^\W\d_]+\.?", bajo)
    if any(w.endswith(".") or (w not in _PALABRAS_DE_FECHA and w not in _MESES and w not in _ACOTACIONES_DE_FECHA)
           for w in palabras):
        return "sin_contraste"
    sobrantes = list(simples)
    for n in explicados + dias_escritos:
        if n in sobrantes:
            sobrantes.remove(n)
    if sobrantes:
        return "sin_contraste"
    return "aproximada" if any(w in _ACOTACIONES_DE_FECHA for w in palabras) else "sustentada"


def fecha_sustentada(v: str, original: str) -> bool:
    """M1 (revisión independiente): cada cifra de la fecha es un NÚMERO COMPLETO del texto literal (no una
    subcadena: «120» no está en «1204», «3» no es el año de «3 de mayo de 1204») y el año está presente
    (no es solo el día del texto). El mes de una fecha ISO puede ser el nombre del mes en el texto."""
    numeros = [int(n) for n in re.findall(r"\d+", original)]
    bajo = original.casefold()
    meses = {n for m, n in _MESES.items() if re.search(rf"\b{m}\b", bajo)}
    dias = [int(d) for d in re.findall(r"\b(\d{1,2})\s+de\s+(?:" + "|".join(_MESES) + r")\b", bajo)]
    m = _ISO.match(v.strip())
    if m is None:
        return all(int(n) in numeros for n in re.findall(r"\d+", v))
    anio, mes, dia = int(m.group(2)), m.group(3), m.group(4)
    if numeros.count(anio) - dias.count(anio) <= 0:
        return False                              # el año no está (o solo es el día de «3 de mayo»)
    if mes is not None and int(mes) not in numeros and int(mes) not in meses:
        return False
    return dia is None or int(dia) in numeros


_FORMAS = ((re.compile(r"^-?\d{1,6}$"), Granularidad.anio), (re.compile(r"^-?\d{1,6}-\d{2}$"), Granularidad.mes),
           (re.compile(r"^-?\d{1,6}-\d{2}-\d{2}$"), Granularidad.dia))


def forma_de_fecha(cal: str, ini: str | None, fin: str | None) -> dict:
    """Contrato 1.2.0 (§3.1), sin inferencias: la granularidad es la forma de lo escrito (año,
    año-mes o fecha; nunca más fina) y `calendar_kind` solo se declara si el calendario es el
    gregoriano y las fechas tienen forma ISO. Lo demás queda sin declarar (None)."""
    out: dict = {}
    vals = [v.strip() for v in (ini, fin) if v]
    grans = set()
    for v in vals:
        g = next((g for r, g in _FORMAS if r.match(v)), None)
        if g is None:
            return out
        grans.add(g)
    if len(grans) == 1:
        out["granularity"] = grans.pop()
        if (cal or "").strip().casefold() == "gregoriano":
            out["calendar_kind"] = TipoCalendario.gregoriano
    return out


#: Acotaciones de un número que el castellano escribe junto a él (lengua general, no de una obra).
#: Antes del número; el orden importa («no más de» antes que «más de»).
_COMPARADOR_ANTES = (
    (re.compile(r"(?:\bno menos de|\bal menos|\bpor lo menos|\bcomo m[ií]nimo)\s*$"), ComparadorValor.al_menos),
    (re.compile(r"(?:\bno m[aá]s de|\bcomo m[aá]ximo|\ba lo sumo|\bcomo mucho)\s*$"), ComparadorValor.como_maximo),
    (re.compile(r"\bm[aá]s de\s*$"), ComparadorValor.mas_de),
    (re.compile(r"\bmenos de\s*$"), ComparadorValor.menos_de),
    (re.compile(r"(?:\bunos|\bunas|\baproximadamente|\balrededor de|\ben torno a|\bcerca de)\s*$"),
     ComparadorValor.aproximado),
    (re.compile(r"\bexactamente\s*$"), ComparadorValor.igual),
)
#: Después del número (y de su unidad, si la hay, dentro del valor).
_COMPARADOR_DESPUES = (
    (re.compile(r"^\s*(?:o m[aá]s\b|como m[ií]nimo\b|por lo menos\b|al menos\b)"), ComparadorValor.al_menos),
    (re.compile(r"^\s*(?:o menos\b|como m[aá]ximo\b|a lo sumo\b|como mucho\b)"), ComparadorValor.como_maximo),
    (re.compile(r"^\s*(?:aproximadamente\b|m[aá]s o menos\b)"), ComparadorValor.aproximado),
)
_NUMERO = re.compile(r"-?\d+(?:[.,]\d+)*")


def leer_numero(token: str) -> float | None:
    """A6 (revisión independiente): valor de un número escrito, o None si es ambiguo. «12.000» y «3,000» pueden
    ser millares o decimales según la convención de la fuente: no se elige (queda como texto). Sin ambigüedad:
    «1.500.000» (millares), «3,5» y «12.75» (decimales), «1.500,25» (millares y decimales)."""
    t = token.lstrip("-")
    signo = -1.0 if token.startswith("-") else 1.0
    if re.fullmatch(r"\d+", t):
        return signo * float(t)
    seps = set(re.findall(r"[.,]", t))
    if len(seps) == 2:
        dec = "." if t.rfind(".") > t.rfind(",") else ","
        mil = "," if dec == "." else "."
        ent, _, frac = t.rpartition(dec)
        if mil in frac or not re.fullmatch(r"\d{1,3}(?:" + re.escape(mil) + r"\d{3})+", ent):
            return None
        return signo * float(ent.replace(mil, "") + "." + frac)
    sep = seps.pop()
    grupos = t.split(sep)
    if len(grupos) == 2:
        if len(grupos[1]) == 3 and 1 <= len(grupos[0]) <= 3:
            return None                           # «12.000», «3,000»: millar o decimal, ambiguo
        return signo * float(grupos[0] + "." + grupos[1])
    if 1 <= len(grupos[0]) <= 3 and all(len(g) == 3 for g in grupos[1:]):
        return signo * float("".join(grupos))     # «1.500.000»: solo puede ser millares
    return None


def numero_acotado(original: str) -> bool:
    """B02.4: el valor es SOLO un número con su acotación literal («al menos 40», «más de 300», «12 o
    más»). Sin `tv` del modelo, es un número con su comparador: se lee del texto, no se infiere. Un
    número suelto (puede ser un año) o con más palabras (unidad, sustantivo) no se toca."""
    m = _NUMERO.search(original)
    if not m:
        return False
    antes, despues = original[:m.start()].casefold().strip(), original[m.end():].casefold().strip()
    a = next((x for r, _ in _COMPARADOR_ANTES for x in [r.search(antes)] if x and x.start() == 0), None)
    d = next((x for r, _ in _COMPARADOR_DESPUES for x in [r.search(despues)] if x and x.end() == len(despues)), None)
    return bool(antes or despues) and (not antes or a is not None) and (not despues or d is not None)


def comparador(original: str, cita: str) -> ComparadorValor | None:
    """Acotación del número tal como la escribe la fuente («al menos 12», «más de 300», «unos 40»,
    «12 o más»), buscada en el valor que devolvió el modelo y en la cita junto a él. Nada se infiere:
    sin marca literal, o con marcas distintas en apariciones distintas del valor, None (sin declarar)."""
    m = _NUMERO.search(original)
    if not m:
        return None
    encontrados = set()
    posiciones = [i for i in range(len(cita)) if cita.startswith(original, i)
                  and not (i > 0 and cita[i - 1].isdigit()) and not cita[i + len(original):][:1].isdigit()] or [None]
    for p in posiciones:
        antes = ((cita[max(0, p - 40):p] if p is not None else "") + original[:m.start()]).casefold()
        despues = (original[m.end():] + (cita[p + len(original):p + len(original) + 40] if p is not None else "")).casefold()
        hallado = next((c for r, c in _COMPARADOR_ANTES if r.search(antes)), None)
        if hallado is None:
            hallado = next((c for r, c in _COMPARADOR_DESPUES if r.search(despues)), None)
        encontrados.add(hallado)
    return encontrados.pop() if len(encontrados) == 1 else None


def texto_del_hablante(atr: AttributionKind, hablante: "Extremo | None", cita: str) -> str | None:
    """Mención literal del hablante («un guardia») para `Attribution.speaker_text`: solo en una
    atribución de personaje o de fuente y solo si está en la cita tal cual. Resuelto o no, se
    conserva; la identidad solo la usa cuando no hay entidad (atribucion_canonica)."""
    if hablante is None or atr not in (AttributionKind.personaje, AttributionKind.fuente):
        return None
    t = (hablante.literal or "").strip()
    return t if t and t in cita else None


#: N2: un número es un TOKEN numérico completo (ni «2d6», ni «1/2», ni la cola de «10-12»).
_TOKEN_NUM = re.compile(r"(?<![\w/.,-])\d+(?:[.,]\d+)*(?![\w/]|[.,-]\d)")
_CUALQUIER_CIFRA = re.compile(r"\d")


#: Artículo determinado delante de una cantidad con unidad («las 12 naves»). Solo con unidad: «a las 12» es una hora.
_ARTICULO = re.compile(r"^(?:el|la|los|las)$")


#: V4 (cuarta revisión): adjetivos que cambian la cantidad («12 medias leguas», «12 dobles raciones»): nunca se
#: saltan como intercalados, diga lo que diga la etiqueta de Stanza.
_ADJ_CUANTITATIVOS = frozenset({"medio", "media", "medios", "medias", "doble", "dobles", "triple", "triples",
                                "cuarto", "cuartos", "tercio", "tercios", "mil", "miles", "millón", "millones",
                                "cien", "ciento", "cientos", "centenar", "centenares", "docena", "docenas",
                                "decena", "decenas", "par", "pares", "veintena", "veintenas"})
#: Quinta revisión: lo que rodea a una cifra y la deja en duda. Números escritos con palabras y multiplicadores
#: («12 mil», «dos mil 300»), fracciones («12 y medio»), uniones de rango o disyunción («10 o 12», «de 10 a 12»,
#: «entre 10 y 12», «10 hasta 12»). «De», «a» e «y» solos no bastan («una flota de 12 naves», «a 12 leguas»,
#: «300 infantes y 40 jinetes»): hace falta un número al otro lado.
_MULTIPLICADORES = frozenset({"mil", "miles", "millón", "millones", "millar", "millares", "cien", "ciento", "cientos",
                              "centenar", "centenares", "docena", "docenas", "decena", "decenas", "veintena",
                              "veintenas", "par", "pares"})
_PALABRAS_NUMERO = _MULTIPLICADORES | frozenset({
    "cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce", "trece",
    "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte", "veintiuno", "veintidós",
    "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete", "veintiocho", "veintinueve", "treinta",
    "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa", "doscientos", "doscientas", "trescientos",
    "trescientas", "cuatrocientos", "cuatrocientas", "quinientos", "quinientas", "seiscientos", "seiscientas",
    "setecientos", "setecientas", "ochocientos", "ochocientas", "novecientos", "novecientas"})
_FRACCIONES = frozenset({"medio", "media", "medios", "medias", "cuarto", "cuartos", "tercio", "tercios"})
_UNIONES = frozenset({"o", "ó", "u", "y", "e", "a", "al", "hasta", "ni"})
#: Sexta revisión: artículo entre la unión y el número («entre los 10 y los 12», «de los 10 a los 12»).
_ARTICULOS = frozenset({"el", "la", "los", "las", "lo"})
#: Aproximaciones sin comparador del contrato («casi 12», «como 12 naves»): publicar 12 sería precisión inventada.
_APROXIMACIONES = frozenset({"casi", "prácticamente", "como"})
#: «a las 12», «hasta las 12»: hora del día, no cantidad.
_ANTES_DE_HORA = frozenset({"a", "hasta", "desde", "hacia", "sobre"})
_JUNTO_ANTES = re.compile(r"\d\s*[-–]\s*$|\d[.,/]$")
_JUNTO_DESPUES = re.compile(r"^\s*[-–/]\s*\d|^[.,]\d|^\s*[½¼¾⅓⅔⅛]")
_PALABRAS_ANTES = re.compile(r"(?:\w+\s+){0,4}$")
_PALABRAS_DESPUES = re.compile(r"^\s+(\w+)(?:\s+(\w+))?(?:\s+(\w+))?")


def _dos_antes(antes: str) -> tuple[str | None, str | None]:
    """Las dos palabras justo antes (separadas solo por espacios): (penúltima, última)."""
    w = _PALABRAS_ANTES.search(antes).group(0).split()
    return (w[-2] if len(w) > 1 else None), (w[-1] if w else None)


def _numero_unido_antes(antes: str) -> bool:
    """Delante de la cifra: un número pegado, o [artículo] unión [artículo] número («10 o 12», «de los 10 a los
    12», «del 10 al 12»). Solo palabras separadas por espacios."""
    w = _PALABRAS_ANTES.search(antes).group(0).split()
    if w and w[-1] in _ARTICULOS:
        w = w[:-1]
    if not w:
        return False
    if _es_numero(w[-1]):
        return True
    if w[-1] not in _UNIONES:
        return False
    w = w[:-1]
    if w and w[-1] in _ARTICULOS:
        w = w[:-1]
    return bool(w) and _es_numero(w[-1])


def _es_numero(w: str | None) -> bool:
    return bool(w) and (w.isdigit() or w in _PALABRAS_NUMERO)


def _aparicion_dudosa(cita: str, ini: int, fin: int) -> bool:
    """Quinta revisión: la cifra cita[ini:fin] está en duda por lo que la rodea (solo palabras separadas por
    espacios; una coma o un punto cortan: «en 1204, 12 naves» no duda)."""
    antes, despues = cita[:ini].casefold(), cita[fin:].casefold()
    if _JUNTO_ANTES.search(antes) or _JUNTO_DESPUES.search(despues):
        return True
    for r, _ in _COMPARADOR_ANTES:
        x = r.search(antes)
        if x:
            antes = antes[:x.start()]               # «más de 12»: lo que cuenta es lo anterior al comparador
            break
    else:
        w2, w1 = _dos_antes(antes)
        if w1 in _APROXIMACIONES or (w1 in ("la", "las") and w2 in _ANTES_DE_HORA):
            return True
    if _numero_unido_antes(antes):
        return True
    x = _PALABRAS_DESPUES.search(despues)
    d1, d2, d3 = x.groups() if x else (None, None, None)
    if _es_numero(d1) or d1 in _FRACCIONES:
        return True
    return d1 in _UNIONES and (_es_numero(d2) or d2 in _FRACCIONES or (d2 in _ARTICULOS and _es_numero(d3)))


def _previo_dudoso(cita: str, original: str, unidad: str | None = None, lema=None, categoria=None) -> bool:
    """V4 y quinta revisión: el valor está en duda si alguna de sus apariciones en la cita lo está por lo que
    la rodea, antes o después (`_aparicion_dudosa`), haya unidad o no. Si el valor aparece varias veces, vale
    solo si todas son claras y con la misma unidad (con unidad declarada, la unidad sigue a cada una; sin ella,
    la misma palabra detrás)."""
    m = _TOKEN_NUM.search(original)
    pos = [i for i in range(len(cita)) if cita.startswith(original, i)
           and not (i > 0 and cita[i - 1].isalnum()) and not cita[i + len(original):i + len(original) + 1].isalnum()]
    if m is None or not pos:
        return True
    firmas = set()
    for p in pos:
        ini, fin = p + m.start(), p + m.end()
        if _aparicion_dudosa(cita, ini, fin):
            return True
        tras = [w.rstrip(".,;:!?)»”\"'") or w for w in cita[fin:].casefold().split()]
        if unidad:
            firmas.add(_unidad_tras(tras, unidad.casefold().split(), lema, categoria) is not None)
        else:
            firmas.add(tras[0] if tras else "")
    return len(pos) > 1 and (len(firmas) > 1 or firmas == {False})


def _unidad_tras(palabras: list[str], u: list[str], lema, categoria) -> int | None:
    """Número de palabras de `palabras` que ocupan los adjetivos intercalados (según Stanza: «12 grandes naves») y la
    unidad `u` (igual o con el mismo lema). None si la unidad no sigue al número."""
    lm = lambda w: (lema(w) if lema else None) or w
    for salto in range(0, 3):
        if salto and (categoria is None or salto > len(palabras) or categoria(palabras[salto - 1]) != "ADJ"
                      or palabras[salto - 1] in _ADJ_CUANTITATIVOS):
            return None
        pal = palabras[salto:salto + len(u)]
        if len(pal) == len(u) and (pal == u or [lm(w) for w in pal] in ([lm(w) for w in u], u)):
            return salto + len(u)
    return None


def cantidad_simple(original: str, unidad: str | None, lema=None, cita: str | None = None,
                    categoria=None) -> re.Match | None:
    """N2 (segunda revisión): el tramo es exactamente [acotación] NÚMERO [unidad] [acotación], con un único
    número simple. Cualquier otra palabra o cifra (multiplicador «mil», rango «entre 40 y 50», «10-12», fracción
    «1/2», dado «2d6», «12 000») deja el valor como texto: la gramática es la del tramo, sin listas. La unidad
    debe ser la palabra que acompaña a ESE número (igual, o con el mismo lema de Stanza: «nave» ~ «naves»).

    Tercera revisión (recobrado, sin abrir N2): con unidad, se admiten un artículo delante («las 12 naves») y hasta
    dos adjetivos intercalados según Stanza («12 grandes naves»); si el valor es solo el número y la unidad viene en
    otro campo, la unidad tiene que seguir a ESE número en la cita (que aparece una sola vez)."""
    nums = list(_TOKEN_NUM.finditer(original))
    if len(nums) != 1 or len(_CUALQUIER_CIFRA.findall(original)) != len(nums[0].group(0).replace(".", "")
                                                                         .replace(",", "")):
        return None
    m = nums[0]
    if cita is not None and _previo_dudoso(cita, original, unidad, lema, categoria):
        return None                                 # V4: ante la duda, texto
    antes, despues = original[:m.start()].casefold().strip(), original[m.end():].casefold().strip()
    if unidad:
        pa = antes.split()
        if pa and _ARTICULO.match(pa[0]):
            antes = " ".join(pa[1:])
    if antes and not any((x := r.search(antes)) and x.start() == 0 for r, _ in _COMPARADOR_ANTES):
        return None
    if unidad:
        u = unidad.casefold().split()
        pal = despues.split()
        n = _unidad_tras(pal, u, lema, categoria)
        if n is None and not despues and cita is not None:
            # El valor es el número solo y la unidad está en otro campo: tiene que seguirle en la cita.
            # Quinta revisión: si aparece varias veces, la unidad sigue a todas (`_previo_dudoso` ya lo exige).
            en_cita = [x for x in _TOKEN_NUM.finditer(cita) if x.group(0) == m.group(0)]
            if not en_cita:
                return None
            for x in en_cita:
                tras = [w.rstrip(".,;:!?)»”\"'") or w for w in cita[x.end():].casefold().split()]
                if _unidad_tras(tras, u, lema, categoria) is None:
                    return None
            return m
        if n is None:
            return None
        despues = " ".join(pal[n:])
    if despues and not any((x := r.search(despues)) and x.start() == 0 and x.end() == len(despues)
                           for r, _ in _COMPARADOR_DESPUES):
        return None
    return m


def valor(ex, cita: str, lema=None, categoria=None) -> tuple[TypedValue | None, str | None]:
    original = atributo(ex, "valor")
    if not original:
        return None, "sin_objeto"
    if original not in cita:
        return None, "valor_no_literal"
    try:
        kind = ValueKind(atributo(ex, "tipo_valor") or ("numero" if numero_acotado(original) else "texto"))
    except ValueError:
        kind = ValueKind.texto
    unidad = atributo(ex, "unidad")
    if kind in (ValueKind.numero, ValueKind.cantidad):
        m = cantidad_simple(original, unidad, lema, cita, categoria)
        num = leer_numero(m.group(0)) if m else None
        if num is None:
            # A6/N2: sin número único y simple, con la unidad junto a él, o con un número ambiguo («más de
            # 12.000»): queda como texto literal, sin valor estructurado.
            return TypedValue(kind=ValueKind.texto, original_text=original), None
        if kind == ValueKind.cantidad and not unidad:
            kind = ValueKind.numero
        return TypedValue(kind=kind, original_text=original, number=num,
                          unit=unidad if kind == ValueKind.cantidad else None,
                          comparator=comparador(original, cita)), None
    if kind == ValueKind.fecha:
        t, motivo = tiempo(ex, cita)
        if t is None:
            t = TemporalValue(precision=TemporalPrecision.desconocida, original_text=original)
        return TypedValue(kind=kind, original_text=original, temporal=t), motivo
    if kind == ValueKind.booleano:
        return TypedValue(kind=ValueKind.texto, original_text=original), None
    return TypedValue(kind=kind, original_text=original), None


@dataclass
class Extremo:
    literal: str
    claves: list[tuple[str, int, int]] = field(default_factory=list)   # menciones candidatas (todas la misma superficie)
    #: Extremo ausente de la cita resuelto por la estructura de Stanza (pronombre o
    #: verbo de una cadena dentro de la cita): la cadena usada, la vía y la frase
    #: del antecedente como evidencia contextual. Nunca se fabrica una mención.
    cadena: str | None = None
    via: str | None = None                                              # "pronombre" | "verbo_en_cadena" | "nodo_vacio"
    enlace: tuple | None = None                                         # mención de la cita o (ini, fin) del verbo
    contexto: list[tuple[str, int, int]] = field(default_factory=list)  # frases literales del antecedente
    sin_estructura: bool = False                                        # ausente de la cita y sin cadena que lo sostenga
    #: Ronda 6g: la única vía es un complemento (le, lo) de otro verbo que tiene su propio sujeto explícito
    #: («los templarios le acusaron…, por lo que fue expulsado»): no se publica (pendiente).
    indirecto: bool = False
    #: Ronda 6g: objeto que el modelo dio como valor («orden») y que es una descripción de una cadena con
    #: un único nombre («la orden» → «Orden del Temple»). Si la cadena no se usa, vuelve a ser el valor, pendiente.
    de_valor: bool = False


@dataclass
class Borrador:
    """Afirmación, regla o evento pendiente de identidad y verificación."""

    clase: str
    chunk_id: str
    inicio: int
    fin: int
    cita: str
    ex: Any
    sujeto: Extremo | None = None
    objeto: Extremo | None = None
    hablante: Extremo | None = None
    participantes: list[tuple[str, Extremo]] = field(default_factory=list)
    lugar: Extremo | None = None
    motivo: str | None = None          # descarte (no se emite)
    bloqueo: str | None = None         # se emite, pero no puede publicarse
    #: Tramo literal que devolvió el modelo (`extraction_text`, ronda 4: normalmente el
    #: predicado). La cita (`inicio`-`fin`) es la frase o frases de Stanza que lo contienen.
    ext_inicio: int | None = None
    ext_fin: int | None = None
    #: B02.4: anclado sin que la cita del modelo sea literal (tramo literal de una paráfrasis, o
    #: acontecimiento cuyo disparador no está en el texto): se verifica contra el texto literal
    #: (nunca por regla) y nunca se acepta automáticamente.
    anclaje_no_literal: bool = False
    #: M8 (revisión independiente): participantes, lugar o hablante que el modelo dio y no se localizan en la
    #: cita ni en el fragmento: el hecho sigue sin ellos, pero cada uno queda como incidencia.
    no_localizados: list[str] = field(default_factory=list)
    #: M8 (segunda revisión): participantes o lugar repetidos en la cita (mismo texto, más de una aparición): no
    #: se sabe a cuál se refiere; el hecho sigue sin ellos y cada uno queda como incidencia.
    ambiguos: list[str] = field(default_factory=list)

    @property
    def texto_ext(self) -> str:
        return self.cita if self.ext_inicio is None else self.cita[self.ext_inicio - self.inicio:self.ext_fin - self.inicio]


def localizar_extremo(texto: str, literal: str | None, ini: int, fin: int,
                      registrar, referente=None, foco: tuple[int, int] | None = None) -> Extremo | None:
    """Extremo dentro de la cita. Si no está (sujeto omitido, pronombre), se busca
    apoyo estructural con `referente(literal, ini, fin)` —una cadena de Stanza con
    un pronombre o un verbo dentro de la cita y el antecedente con ese texto—. Sin
    ese apoyo se toman sus apariciones en el fragmento y el extremo queda marcado
    `sin_estructura` (no publicable). Nunca se fabrica una mención en la cita."""
    if not literal:
        return None
    e = Extremo(literal)
    a = anclar_dentro(texto, literal, ini, fin)
    if a.estado == EstadoAnclaje.ambiguo and foco is not None:
        # Repetido en la frase (mismo texto): primero, una única aparición dentro del tramo
        # que devolvió el modelo; si no, la aparición más cercana a ese tramo, solo si es
        # única. Las apariciones tienen el mismo texto: la proposición verificada no cambia,
        # solo a qué mención (y grupo de identidad) se ata el extremo.
        dentro = anclar_dentro(texto, literal, *foco)
        if dentro.estado == EstadoAnclaje.exacto:
            a = dentro
        else:
            dist = sorted((max(foco[0] - (p + len(literal)), p - foco[1], 0), p)
                          for p in (ini + q for q in apariciones(texto[ini:fin], literal)))
            if len(dist) >= 2 and dist[0][0] < dist[1][0]:
                a = Anclaje(EstadoAnclaje.exacto, dist[0][1], dist[0][1] + len(literal))
    if a.estado == EstadoAnclaje.exacto:
        e.claves.append(registrar(a.inicio, a.fin))
        return e
    if a.estado == EstadoAnclaje.ambiguo:
        return e
    if referente is not None:
        r = referente(literal, ini, fin)
        if r is not None:
            return r
    for p in apariciones(texto, literal):
        e.claves.append(registrar(p, p + len(literal)))
    e.sin_estructura = bool(e.claves)
    return e


def factualidad(ex) -> tuple[Polarity, Modality, AttributionKind, str | None, str | None] | str:
    """Polaridad, modalidad y atribución tal como las da el modelo, o el motivo de descarte."""
    try:
        pol = Polarity(atributo(ex, "polaridad") or "")
    except ValueError:
        return "polaridad_omitida_o_invalida"
    try:
        mod = Modality(atributo(ex, "modalidad") or "")
    except ValueError:
        return "modalidad_no_contractual"
    try:
        atr = AttributionKind(atributo(ex, "atribucion") or "")
    except ValueError:
        return "atribucion_omitida_o_invalida"
    hablante, verbo = atributo(ex, "hablante"), atributo(ex, "verbo_atribucion")
    if atr == AttributionKind.narrador and hablante:
        return "atribucion_incoherente"
    return pol, mod, atr, hablante, verbo


def preparar(ex, chunk_id: str, texto: str, ini: int, fin: int, registrar, referente=None,
             ext: tuple[int, int] | None = None) -> Borrador:
    """`ini`-`fin`: la cita (frase o frases); `ext`: el tramo literal devuelto por el modelo."""
    clase = ex.extraction_class
    b = Borrador(clase, chunk_id, ini, fin, texto[ini:fin], ex)
    if ext is not None:
        b.ext_inicio, b.ext_fin = ext

    def extremo(literal):
        return localizar_extremo(texto, literal, ini, fin, registrar, referente, foco=ext)

    if clase == "evento":
        for p in atributo_lista(ex, "participantes"):
            nombre, _, rol = p.partition("|")
            e = extremo(nombre.strip())
            if e and e.claves:
                b.participantes.append((rol.strip() or "participante", e))
            elif nombre.strip() and nombre.strip() not in texto[ini:fin]:
                b.no_localizados.append(f"participante «{nombre.strip()[:60]}»")
            elif nombre.strip():
                b.ambiguos.append(f"participante «{nombre.strip()[:60]}»")
        b.lugar = extremo(atributo(ex, "lugar"))
        if b.lugar is not None and not b.lugar.claves and b.lugar.literal not in texto[ini:fin]:
            b.no_localizados.append(f"lugar «{b.lugar.literal[:60]}»")
            b.lugar = None
        elif b.lugar is not None and not b.lugar.claves:
            b.ambiguos.append(f"lugar «{b.lugar.literal[:60]}»")
            b.lugar = None
        if isinstance(factualidad(ex), str):
            b.motivo = factualidad(ex)
        _bloqueo_estructura(b)
        return b
    f = factualidad(ex)
    if isinstance(f, str):
        b.motivo = f
        return b
    b.sujeto = extremo(atributo(ex, "sujeto"))
    if not b.sujeto or not b.sujeto.claves:
        b.motivo = "extremo_no_localizado"
        return b
    obj = atributo(ex, "objeto")
    if obj:
        b.objeto = extremo(obj)
        if not b.objeto or not b.objeto.claves:
            b.motivo = "extremo_no_localizado"
            return b
    elif not atributo(ex, "valor"):
        b.motivo = "sin_objeto"
        return b
    if f[3]:
        b.hablante = extremo(f[3])
        if b.hablante is not None and not b.hablante.claves and b.hablante.literal not in texto[ini:fin]:
            b.no_localizados.append(f"hablante «{b.hablante.literal[:60]}»")
            b.hablante = None
            b.bloqueo = "hablante_no_localizado"
    _bloqueo_estructura(b)
    return b


def extremos_de(b: Borrador) -> list[Extremo]:
    return [x for x in (b.sujeto, b.objeto, b.hablante, b.lugar, *(e for _, e in b.participantes)) if x]


def _bloqueo_estructura(b: Borrador) -> None:
    """Un extremo ausente de la cita sin cadena que lo sostenga no se publica."""
    if any(x.sin_estructura for x in extremos_de(b)):
        b.bloqueo = "extremo_omitido_sin_estructura"
    elif any(x.indirecto for x in extremos_de(b)):
        b.bloqueo = "referente_por_complemento_de_otro_verbo"


def literales_hecho(ex) -> list[str]:
    """Textos que el modelo dice que están en la cita de un hecho (para elegir la frase)."""
    out = [atributo(ex, k) for k in ("sujeto", "objeto", "valor", "hablante", "condicion", "lugar", "tiempo_texto")]
    out += [p.partition("|")[0].strip() for p in atributo_lista(ex, "participantes")]
    return [x for x in out if x]


def anclar_por_argumentos(texto: str, ex, frases: list[tuple[int, int]], extremos: list[str]
                          ) -> tuple[EstadoAnclaje, tuple[int, int] | None, tuple[int, int] | None]:
    """Solo acontecimientos: el disparador no es literal (el texto expresa el nacimiento con
    un paréntesis, «nació» frente a «nacido»), pero al menos un participante es literal. Cita =
    la única frase de Stanza que contiene todos los argumentos literales. El disparador queda
    como etiqueta no literal: verificación obligatoria y nunca autoaceptado (engine).
    Ninguna aparición o varias frases: ausente. No hay tramo extraído (`ext`), así que la
    factualidad no puede contrastarse con la sintaxis del predicado (ver engine)."""
    if ex.extraction_class != "evento":
        return EstadoAnclaje.ausente, None, None
    # B02.4 (orden del organizador, 23-12): un argumento que no es literal del fragmento («t»:
    # «desconocida», lugar «batalla» por «en la batalla» no cuentan) no impide anclar con los que sí lo
    # son; luego se descarta solo (`tiempo_no_literal`, extremo no localizado). Hace falta al menos un
    # participante literal y una sola frase que contenga todos los argumentos literales.
    partes = [p for p in (x.partition("|")[0].strip() for x in atributo_lista(ex, "participantes")) if p and p in texto]
    if not partes:
        return EstadoAnclaje.ausente, None, None
    todos = [x for x in extremos if x and x in texto]
    validas = [(a, b) for a, b in frases if all(x in texto[a:b] for x in todos)]
    if len(validas) != 1:
        return EstadoAnclaje.ausente, None, None
    return EstadoAnclaje.por_argumentos, validas[0], None


def anclar_hecho(texto: str, ex, frases: list[tuple[int, int]], pista: int | None
                 ) -> tuple[EstadoAnclaje, tuple[int, int] | None, tuple[int, int] | None]:
    """Ronda 4 (salida mínima): el modelo devuelve el predicado literal, no la frase.

    El código localiza sus apariciones; cada una se extiende a la(s) frase(s) de
    Stanza que la contienen y se elige la frase que contiene más extremos
    literales del hecho. Si las mejores son frases distintas, decide la pista
    del alineador si apunta a una de ellas; si no, es ambiguo (no se elige).
    Devuelve (estado, cita, tramo extraído). Nunca se reescribe el texto."""
    lit = ex.extraction_text or ""
    pos = apariciones(texto, lit)
    largo = {}
    tolerante = False
    if not pos and lit.strip():
        # Ronda 6. El modelo cambia la mayúscula inicial («ejerció como» / «Ejerció como», «murió» /
        # «Murió») o normaliza los espacios del OCR («engañáronle siempre , negándole»). B02.4: también
        # tildes, comillas y guiones. Mismas palabras y signos en el mismo orden; la cita y los
        # desplazamientos son los del documento, nunca los del modelo (`apariciones_tolerantes`).
        for a, b in apariciones_tolerantes(texto, lit, distinguir_mayusculas=False):
            pos.append(a)
            largo[a] = b - a
        tolerante = bool(pos)
    parafrasis = False
    if not pos and lit.strip():
        # B02.4 (orden del propietario, 23-12): paráfrasis por flexión o por signos que no cierran
        # frase («confiado a un caballero» / «confió a un caballero»; «partes seguía por ser nieto» /
        # «partes seguia, por ser nieto»). La evidencia es el tramo literal; si hay varios, no se ancla.
        tramos = tramos_por_flexion(texto, lit)
        if len(tramos) > 1:
            return EstadoAnclaje.ambiguo, None, None
        for a, b in tramos:
            pos.append(a)
            largo[a] = b - a
        parafrasis = bool(pos)
    extremos = literales_hecho(ex)
    if not pos:
        return anclar_por_argumentos(texto, ex, frases, extremos)

    def frase(p: int) -> tuple[int, int]:
        n = largo.get(p, len(lit))
        tocadas = [(a, b) for a, b in frases if a < p + n and p < b]
        if not tocadas:
            return p, p + n
        return min(a for a, _ in tocadas), max(b for _, b in tocadas)

    puntuadas = [(sum(1 for x in extremos if x in texto[a:b]), p, (a, b)) for p in pos for a, b in [frase(p)]]
    mejor = max(x[0] for x in puntuadas)
    cand = [(p, f) for n, p, f in puntuadas if n == mejor]
    if len({f for _, f in cand}) == 1:
        p = pista if pista in {q for q, _ in cand} else cand[0][0]
        estado = EstadoAnclaje.por_tramo_literal if parafrasis else EstadoAnclaje.tolerante if tolerante else \
            EstadoAnclaje.exacto if len(pos) == 1 else EstadoAnclaje.por_orden
    elif pista in {q for q, _ in cand}:
        p, estado = pista, EstadoAnclaje.por_pista
    else:
        return EstadoAnclaje.ambiguo, None, None
    f = next(f for q, f in cand if q == p)
    return estado, f, (p, p + largo.get(p, len(lit)))
