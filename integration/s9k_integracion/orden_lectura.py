"""Orden de lectura por columnas a partir de cajas de línea (texto nativo y OCR por igual).

Problema medido en la ronda 3: el CER del 39 % en una página a dos columnas no era de
reconocimiento (recall de palabras 0,98) sino de ORDEN. Tesseract (`--psm 3`) y el texto
nativo de pypdf (`extract_text`, orden del flujo de contenido) recorrían las columnas de
forma distinta. Aquí las dos fuentes se ordenan con el MISMO algoritmo sobre cajas:

1. **Cabeceras y pies.** Nada sale del texto sin repetición DEMOSTRADA (revisión de ad2066d9):
   una línea de la franja superior o inferior (`FRANJA`; la línea extrema, hasta
   `FRANJA_TITULILLO`) es cabecera o pie si la misma línea aparece en al menos
   `REPETICION_MINIMA` páginas (2 en documentos cortos) con las MISMAS cifras, o con una cifra
   que sigue al número de página con un desfase constante (folio: «DE D. JAIME. 24», «Pág. 3»).
   Un número suelto solo es folio si coincide con su página (o con el desfase demostrado). Un
   título en mayúsculas con un número («CAPÍTULO 3», «LA BATALLA DE 1714»), un total al pie o
   un titular con cifras distintas en cada página se quedan. Lo retirado no se pierde: se
   conserva entero en el documento (`cabeceras_pies`) y en el informe de la página.
   Los **títulos** interiores (línea corta, centrada, aislada y en mayúsculas, p. ej. un
   encabezado de capítulo) se quedan en el texto, en su propio párrafo, y se marcan.
2. **Columnas.** Proyección de x de las líneas «estrechas» (las que no ocupan casi todo el
   ancho del contenido): un hueco interior sin tinta de al menos `HUECO_MINIMO` es un
   separador candidato si a cada lado hay suficientes líneas.
3. **Bandas.** Las líneas que cruzan un separador (título a todo el ancho, nota al pie
   larga) dividen la página en bandas horizontales; dentro de cada banda se recalculan
   los separadores (una banda puede tener otra cantidad de columnas).
4. **Tabla o columnas.** Si los dos lados de un separador tienen las líneas alineadas en
   la misma altura y las líneas no llenan su columna (celdas), es una TABLA: se lee por
   filas (y, luego x), no columna a columna.
5. Dentro de cada columna, de arriba abajo; un hueco vertical mayor que
   `SALTO_DE_PARRAFO` veces la altura mediana de línea abre párrafo.

No usa ninguna dependencia: solo cajas normalizadas 0-1 (origen arriba-izquierda).
Inspirado en el corte XY recursivo clásico, con la separación de bandas por elementos
que cruzan columnas; lo genérico (sin vocabulario de ninguna obra).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Generic, Sequence, TypeVar

from .paginas_pdf import Caja

#: Franja superior/inferior donde viven cabeceras y pies (fracción del alto).
FRANJA = 0.08
#: Franja ampliada solo para el titulillo con folio (línea extrema, corta, en mayúsculas y con número).
FRANJA_TITULILLO = 0.12
#: Una cabecera/pie (texto sin cifras) se repite en al menos estas páginas (2 en documentos cortos).
REPETICION_MINIMA = 3
#: Hueco mínimo entre columnas (fracción del ancho de la página).
HUECO_MINIMO = 0.012
#: Fracción máxima de las líneas que pueden cruzar un hueco sin anularlo (títulos, notas a todo el ancho).
CRUCES_MAXIMOS = 0.15
#: Líneas mínimas a cada lado de un separador para aceptarlo como columna.
LINEAS_POR_LADO = 3
#: Fracción mínima de la altura de la banda que deben cubrir las líneas de cada lado.
COBERTURA_VERTICAL = 0.1
#: Tabla: fracción de líneas de un lado alineadas en altura con alguna del otro...
ALINEACION_TABLA = 0.6
#: ...y llenado medio de las líneas respecto al ancho de su columna (de separador a separador) por debajo de esto.
LLENADO_TABLA = 0.7
#: ...y renglones cortos (mediana de caracteres por debajo de esto)...
CARACTERES_CELDA = 25
#: ...y no más renglones por columna que esto (un índice a columnas no es una tabla).
FILAS_MAXIMAS_TABLA = 30
#: Un hueco vertical mayor que esto × altura mediana de línea abre párrafo.
SALTO_DE_PARRAFO = 0.9
#: Separación de secciones: de borde superior a borde superior, al menos estos pasos de línea
#: (un renglón normal = 1; un párrafo con media línea en blanco ≈ 1,5), y con blanco entre medias.
CORTE_HORIZONTAL = 2.5
#: Blanco horizontal mínimo (× altura de línea) para partir una región sin medianil limpio.
BLANCO_MINIMO = 0.5
PROFUNDIDAD_MAXIMA = 12

T = TypeVar("T")
_CIFRAS = re.compile(r"\d+")


@dataclass(frozen=True)
class Elemento(Generic[T]):
    """Una línea a ordenar: su caja, su texto y lo que el llamador quiera llevar (`dato`)."""

    caja: Caja
    texto: str
    dato: T = None  # type: ignore[assignment]

    @property
    def x0(self) -> float:
        return self.caja.x

    @property
    def x1(self) -> float:
        return self.caja.x + self.caja.w

    @property
    def y0(self) -> float:
        return self.caja.y

    @property
    def y1(self) -> float:
        return self.caja.y + self.caja.h

    @property
    def yc(self) -> float:
        return self.caja.y + self.caja.h / 2


@dataclass(frozen=True)
class Repetidas:
    """Cabeceras y pies demostrados en el documento: firma -> cifras fijas, o firma -> (posición, desfase)
    de la cifra que sigue al número de página. `desfases`: los del folio (cifra − página) demostrados."""

    fijas: dict = field(default_factory=dict)
    folios: dict = field(default_factory=dict)
    desfases: frozenset = frozenset()

    def __contains__(self, firma: object) -> bool:
        return firma in self.fijas or firma in self.folios

    def __bool__(self) -> bool:
        return bool(self.fijas or self.folios)

    def retira(self, texto: str, pagina: int | None) -> bool:
        f = _firma(texto)
        cifras = _cifras(texto)
        if f in self.fijas and self.fijas[f] == cifras:
            return True
        if f in self.folios and pagina is not None:
            pos, desfase = self.folios[f]
            return len(cifras) > pos and cifras[pos] - pagina == desfase
        return False


@dataclass
class PaginaOrdenada(Generic[T]):
    """Resultado: líneas en orden de lectura, con el índice de párrafo de cada una."""

    lineas: list[Elemento[T]] = field(default_factory=list)
    parrafos: list[int] = field(default_factory=list)
    cabeceras_pies: list[Elemento[T]] = field(default_factory=list)
    #: Títulos interiores marcados (siguen en el texto, en su propio párrafo).
    titulos: list[Elemento[T]] = field(default_factory=list)
    columnas_max: int = 1
    tablas: int = 0
    bandas: int = 1
    #: Separador que va ANTES de cada línea (paralelo a `lineas`); None = el de siempre (salto o línea en blanco
    #: según el párrafo). En una tabla con rejilla fiable cada fila es un párrafo y sus celdas van en la misma
    #: línea separadas por `SEPARADOR_CELDAS`, en el orden de las columnas de la cabecera.
    separadores: list[str | None] = field(default_factory=list)
    #: Tablas leídas por celdas (rejilla fiable); el resto de `tablas` va por filas, sin separar celdas.
    tablas_por_celdas: int = 0


# ------------------------------------------------------------ cabeceras y pies
def _firma(texto: str) -> str:
    return " ".join(_CIFRAS.sub("#", texto.lower()).split())


def _cifras(texto: str) -> tuple[int, ...]:
    return tuple(int(x) for x in _CIFRAS.findall(texto))


def en_franja(e: Elemento) -> bool:
    return e.y1 <= FRANJA or e.y0 >= 1.0 - FRANJA


def en_franja_titulillo(e: Elemento) -> bool:
    return e.y1 <= FRANJA_TITULILLO or e.y0 >= 1.0 - FRANJA_TITULILLO


def es_numero_de_pagina(texto: str) -> bool:
    t = texto.strip().strip("-–—·.|").strip()
    return bool(t) and (t.isdigit() or bool(re.fullmatch(r"(?i)p[áa]g(\.|ina)?\s*\d+", t))) and len(t) <= 12


def firmas_repetidas(paginas: Sequence[Sequence[Elemento]], numeros: Sequence[int] | None = None) -> Repetidas:
    """Cabeceras y pies con repetición demostrada en el documento (`numeros`: el número de cada página;
    por defecto 1, 2, 3…). Una firma (texto sin cifras) cuenta si aparece en `minimo` páginas y sus cifras
    son siempre las mismas, o una de ellas sigue al número de página con un desfase constante (folio)."""
    numeros = list(numeros) if numeros is not None else list(range(1, len(paginas) + 1))
    vistas: dict[str, dict[int, tuple[int, ...]]] = {}
    for pagina, lineas in zip(numeros, paginas):
        for e in lineas:
            f = _firma(e.texto)
            if f and en_franja_titulillo(e):
                vistas.setdefault(f, {}).setdefault(pagina, _cifras(e.texto))
    minimo = REPETICION_MINIMA if len(paginas) >= 2 * REPETICION_MINIMA else 2
    fijas, folios = {}, {}
    for f, porp in vistas.items():
        if len(porp) < minimo:
            continue
        valores = set(porp.values())
        if len(valores) == 1:
            fijas[f] = next(iter(valores))
            continue
        largos = {len(c) for c in valores}
        if len(largos) != 1:
            continue
        n = largos.pop()
        for pos in range(n):
            desf = {c[pos] - p for p, c in porp.items()}
            resto = {c[:pos] + c[pos + 1:] for c in porp.values()}
            if len(desf) == 1 and len(resto) == 1:
                folios[f] = (pos, desf.pop())
                break
    return Repetidas(fijas, folios, frozenset(d for _, d in folios.values()))


def es_folio(texto: str, pagina: int | None, repetidas: "Repetidas | frozenset") -> bool:
    """Un número de página suelto, coherente con su página (o con el desfase demostrado del documento)."""
    if pagina is None or not es_numero_de_pagina(texto):
        return False
    n = _cifras(texto)[-1]
    return n - pagina in (getattr(repetidas, "desfases", frozenset()) | {0})


def _mayusculas(texto: str) -> float:
    letras = [c for c in texto if c.isalpha()]
    return sum(c.isupper() for c in letras) / len(letras) if len(letras) >= 3 else 0.0


def separar_cabeceras_pies(lineas: Sequence[Elemento[T]], repetidas: "Repetidas | frozenset",
                           pagina: int | None = None) -> tuple[list[Elemento[T]], list[Elemento[T]]]:
    cuerpo, fuera = [], []
    extremos = ({id(min(lineas, key=lambda x: x.y0)), id(max(lineas, key=lambda x: x.y1))} if lineas else set())
    retira = getattr(repetidas, "retira", None)
    for e in lineas:
        zona = en_franja(e) or (id(e) in extremos and en_franja_titulillo(e))
        if zona and (es_folio(e.texto, pagina, repetidas) or (retira is not None and retira(e.texto, pagina))):
            fuera.append(e)
        else:
            cuerpo.append(e)
    return cuerpo, fuera


def titulos_interiores(lineas: Sequence[Elemento[T]], h: float) -> list[Elemento[T]]:
    """Líneas cortas, centradas respecto al contenido, aisladas y en mayúsculas (encabezados)."""
    if len(lineas) < 3 or h <= 0:
        return []
    x0, x1 = min(e.x0 for e in lineas), max(e.x1 for e in lineas)
    ancho, centro = x1 - x0, (x0 + x1) / 2
    orden = sorted(lineas, key=lambda e: e.y0)
    out = []
    for i, e in enumerate(orden):
        t = e.texto.strip()
        arriba = e.y0 - orden[i - 1].y1 if i else 1.0
        abajo = orden[i + 1].y0 - e.y1 if i + 1 < len(orden) else 1.0
        if (len(t) <= 60 and e.caja.w <= 0.5 * ancho and abs((e.x0 + e.x1) / 2 - centro) <= 0.08 * ancho
                and min(arriba, abajo) >= 0.5 * h and _mayusculas(t) >= 0.7):
            out.append(e)
    return out


# ------------------------------------------------------------------ columnas
def _huecos(lineas: Sequence[Elemento], ancho_contenido: tuple[float, float]) -> list[tuple[float, float]]:
    """Medianiles: tramos interiores de la proyección en x de al menos `HUECO_MINIMO`.

    Se buscan por niveles: primero los tramos que NINGUNA línea cubre; después, subiendo el
    nivel hasta `CRUCES_MAXIMOS` de las líneas, los que solo cubren unas pocas (títulos,
    notas o una tabla a todo el ancho, que luego parten la página en bandas). Un tramo que
    se solapa con un medianil ya encontrado no se toma (al subir el nivel, una columna con
    pocas líneas no debe fundirse con sus medianiles; y una viñeta al borde de una columna no
    ensancha el medianil limpio que ya se encontró a su lado).
    """
    izq, der = ancho_contenido
    if der - izq <= HUECO_MINIMO:
        return []
    paso = HUECO_MINIMO / 4
    nb = int((der - izq) / paso) + 1
    cubierta = [0] * nb
    for e in lineas:
        for k in range(max(0, int((e.x0 - izq) / paso)), min(nb, int((e.x1 - izq) / paso) + 1)):
            cubierta[k] += 1
    tope = int(CRUCES_MAXIMOS * len(lineas))
    huecos: list[tuple[int, int]] = []
    for nivel in sorted({c for c in cubierta if c <= tope}):
        inicio = None
        for k, c in enumerate(cubierta + [nivel + 1]):
            if c <= nivel and inicio is None:
                inicio = k
            elif c > nivel and inicio is not None:
                if (inicio > 0 and k < nb and (k - inicio) * paso >= HUECO_MINIMO
                        and not any(a < k and inicio < b for a, b in huecos)):
                    huecos.append((inicio, k))
                inicio = None
    return sorted((izq + a * paso, izq + b * paso) for a, b in huecos)


def interlineado(lineas: Sequence[Elemento]) -> float | None:
    """Paso de línea típico: mediana de la distancia de borde superior a borde superior entre cada
    línea y la siguiente por debajo que se solapa con ella en x (misma columna).

    No depende de cómo se mide la altura de la caja: `pdftotext` da la caja de la fuente y
    Tesseract la de la tinta, más baja; el paso entre renglones es el mismo en las dos.
    """
    orden = sorted(lineas, key=lambda e: e.y0)
    pasos = []
    for i, e in enumerate(orden):
        for o in orden[i + 1:]:
            if o.y0 - e.y0 > 4 * max(e.caja.h, 1e-6):
                break
            solape = min(e.x1, o.x1) - max(e.x0, o.x0)
            if o.y0 > e.y0 + e.caja.h * 0.5 and solape > 0.5 * min(e.x1 - e.x0, o.x1 - o.x0):
                pasos.append(o.y0 - e.y0)
                break
    return median(pasos) if len(pasos) >= 3 else None


def _cortes_horizontales(lineas: Sequence[Elemento]) -> list[list[Elemento]]:
    """Grupos separados por un blanco horizontal a todo el ancho: hay blanco (ninguna línea lo
    ocupa) y, de borde superior a borde superior, al menos `CORTE_HORIZONTAL` pasos de línea."""
    alturas = [e.caja.h for e in lineas if e.caja.h > 0]
    if not alturas:
        return [list(lineas)]
    paso = interlineado(lineas)
    grupos: list[list[Elemento]] = []
    fondo = techo = None   # borde inferior más bajo hasta ahora y el borde superior de esa línea
    for e in sorted(lineas, key=lambda e: (e.y0, e.x0)):
        if fondo is None:
            corta = True
        elif paso is not None:
            corta = e.y0 > fondo and e.y0 - techo >= CORTE_HORIZONTAL * paso
        else:
            corta = e.y0 - fondo >= 1.5 * median(alturas)   # pocas líneas: blanco de línea y media
        if corta:
            grupos.append([])
        grupos[-1].append(e)
        if fondo is None or e.y1 > fondo:
            fondo, techo = e.y1, e.y0
    return grupos


def _partir_por_el_mayor_blanco(lineas: Sequence[Elemento]) -> list[list[Elemento]] | None:
    """Dos grupos separados por el mayor blanco horizontal (> 0) si cada uno puede tener columnas."""
    if len(lineas) < 4 * LINEAS_POR_LADO:
        return None
    orden = sorted(lineas, key=lambda e: (e.y0, e.x0))
    mejor, corte, fondo = 0.0, None, orden[0].y1
    blancos = []
    for i in range(1, len(orden)):
        blanco = orden[i].y0 - fondo
        blancos.append(max(0.0, blanco))
        if blanco > mejor and 2 * LINEAS_POR_LADO <= i <= len(orden) - 2 * LINEAS_POR_LADO:
            mejor, corte = blanco, i
        fondo = max(fondo, orden[i].y1)
    # Solo un blanco que destaca: mayor que la interlínea normal y que media línea.
    alto = median(e.caja.h for e in orden)
    if corte is None or mejor < max(BLANCO_MINIMO * alto, 3 * median(blancos)):
        return None
    return [orden[:corte], orden[corte:]]


def _cruza(e: Elemento, hueco: tuple[float, float]) -> bool:
    """La línea invade el separador (título a todo el ancho, nota larga…)."""
    return e.x0 < hueco[1] and e.x1 > hueco[0]


def _apoyado(lineas: Sequence[Elemento], hueco: tuple[float, float]) -> bool:
    """¿Hay columna de verdad a cada lado (líneas suficientes y que cubren altura)?"""
    izq = [e for e in lineas if e.x1 <= hueco[0] + 1e-9]
    der = [e for e in lineas if e.x0 >= hueco[1] - 1e-9]
    if len(izq) < LINEAS_POR_LADO or len(der) < LINEAS_POR_LADO:
        return False
    alto = max(e.y1 for e in lineas) - min(e.y0 for e in lineas)
    if alto <= 0:
        return False

    def cobertura(lado: Sequence[Elemento]) -> float:
        return (max(e.y1 for e in lado) - min(e.y0 for e in lado)) / alto

    return cobertura(izq) >= COBERTURA_VERTICAL and cobertura(der) >= COBERTURA_VERTICAL


def parece_tabla(columnas: Sequence[Sequence[Elemento]],
                 bordes: Sequence[tuple[float, float]] | None = None) -> bool:
    """Filas alineadas entre columnas y líneas que no llenan su columna: celdas de tabla.

    El ancho de cada columna va de un separador al siguiente (punto medio de los huecos,
    `bordes`): en un texto a columnas las líneas llegan casi al medianil; en una tabla
    las celdas dejan mucho blanco hasta la columna siguiente.
    """
    if len(columnas) < 2:
        return False
    alineadas = total = 0
    for i, col in enumerate(columnas):
        otras = [e for j, c in enumerate(columnas) if j != i for e in c]
        for e in col:
            total += 1
            alineadas += any(abs(e.yc - o.yc) <= max(e.caja.h, o.caja.h) * 0.5 for o in otras)
    if total == 0 or alineadas / total < ALINEACION_TABLA:
        return False
    # Listas largas a columnas (índices, glosarios) también alinean sus renglones cortos: leerlas
    # por filas las mezclaría. Más allá de `FILAS_MAXIMAS_TABLA` renglones por columna, columnas.
    if max(len(c) for c in columnas) > FILAS_MAXIMAS_TABLA:
        return False
    llenados = []
    for k, col in enumerate(columnas):
        izq = min(e.x0 for e in col) if bordes is None or k == 0 else bordes[k][0]
        der = max(e.x1 for e in col) if bordes is None or k == len(columnas) - 1 else bordes[k][1]
        ancho = der - izq
        # Viñetas y símbolos sueltos (menos de 3 letras o cifras) no cuentan: no son celdas.
        con_texto = [e for e in col if sum(ch.isalnum() for ch in e.texto) >= 3]
        if ancho > 0 and con_texto:
            llenados.append(median([min(1.0, (e.x1 - max(e.x0, izq)) / ancho) for e in con_texto]))
    # Celdas: cortas. Una columna de texto (aunque sus renglones coincidan en altura con los de
    # la vecina) tiene renglones largos: leerla por filas mezclaría dos textos, que es mucho peor
    # que leer una tabla columna a columna; ante la duda, columnas.
    # Basta una columna de texto para que no sea una tabla.
    cortas = all(median(len(e.texto) for e in c) < CARACTERES_CELDA for c in columnas)
    return bool(llenados) and min(llenados) < LLENADO_TABLA and cortas


def _filas(lineas: Sequence[Elemento]) -> list[list[Elemento]]:
    """Filas por altura (tolerancia media línea); dentro de cada una, de izquierda a derecha."""
    filas: list[list[Elemento]] = []
    for e in sorted(lineas, key=lambda e: (e.yc, e.x0)):
        if filas and abs(e.yc - median(x.yc for x in filas[-1])) <= max(e.caja.h, filas[-1][0].caja.h) * 0.5:
            filas[-1].append(e)
        else:
            filas.append([e])
    return [sorted(fila, key=lambda e: e.x0) for fila in filas]


def _por_filas(lineas: Sequence[Elemento]) -> list[Elemento]:
    """Orden de tabla: filas por altura (tolerancia media línea) y, dentro, de izquierda a derecha."""
    return [e for fila in _filas(lineas) for e in fila]


def rejilla(lineas: Sequence[Elemento], bordes: Sequence[tuple[float, float]]) -> list[list[tuple[int, Elemento]]] | None:
    """Celdas de una tabla: por fila, (columna, línea). None si la rejilla es dudosa y no se puede decir qué valor
    va con qué cabecera: menos de dos filas o columnas, una línea que invade otra columna, dos líneas en la misma
    celda (texto partido en renglones), una fila con una sola celda, una cabecera (primera fila) incompleta
    o una fila con huecos mucho más pegada a la anterior que el paso normal (fila partida en dos renglones). Las
    celdas vacías se quedan vacías: no se inventa nada."""
    if len(bordes) < 2:
        return None
    filas = _filas(lineas)
    if len(filas) < 2:
        return None
    out: list[list[tuple[int, Elemento]]] = []
    for fila in filas:
        celdas: dict[int, Elemento] = {}
        for e in fila:
            centro = (e.x0 + e.x1) / 2
            k = next((i for i, (a, b) in enumerate(bordes) if a <= centro < b), None)
            if k is None or e.x0 < bordes[k][0] - 1e-6 or e.x1 > bordes[k][1] + 1e-6 or k in celdas:
                return None
            celdas[k] = e
        if len(celdas) < 2:
            return None
        out.append(sorted(celdas.items()))
    if len(out[0]) != len(bordes):
        return None
    alturas = [median(e.yc for _, e in f) for f in out]
    pasos = [d1 - d0 for d0, d1 in zip(alturas, alturas[1:])]
    completas = [d for d, f in zip(pasos, out[1:]) if len(f) == len(bordes)]
    # Sin filas completas bajo la cabecera, el paso normal es la mediana de todos. Límite declarado: una tabla sin
    # relleno vertical (proporción 1,0) no se distingue de una fila partida.
    referencia = completas or pasos
    normal = median(referencia)
    if any(len(f) < len(bordes) and d < FILA_PEGADA * normal for d, f in zip(pasos, out[1:])):
        return None
    if any(f[0][0] != 0 for f in out[1:]):         # fila sin primera celda: continuación probable de la anterior
        return None
    return out


#: Una fila con huecos a menos de esta fracción del paso normal de la tabla es la continuación de la anterior
#: (una tabla corriente con 1 mm de relleno deja ≈0,70).
FILA_PEGADA = 0.85


#: Separador de celdas de una fila de tabla en el texto (una celda vacía deja dos separadores seguidos).
SEPARADOR_CELDAS = " | "


@dataclass
class _Estado:
    columnas_max: int = 1
    tablas: int = 0
    bandas: int = 0
    tablas_por_celdas: int = 0
    #: id de la línea -> (tabla, fila, columna) de las tablas con rejilla fiable.
    celdas: dict = field(default_factory=dict)


def _ordenar(lineas: list[Elemento], est: _Estado, prof: int = 0) -> list[list[Elemento]]:
    """Bloques (listas de líneas de una columna o una tabla) en orden de lectura."""
    if len(lineas) <= 1 or prof > PROFUNDIDAD_MAXIMA:
        return [_por_filas(lineas)] if lineas else []
    grupos = _cortes_horizontales(lineas)
    if len(grupos) > 1:
        # Un blanco horizontal a todo el ancho separa secciones: se leen de arriba abajo.
        est.bandas += len(grupos) - 1
        return [b for g in grupos for b in _ordenar(g, est, prof + 1)]
    contenido = (min(e.x0 for e in lineas), max(e.x1 for e in lineas))
    huecos = [h for h in _huecos(lineas, contenido) if _apoyado(lineas, h)]
    # 1) Medianiles limpios (ninguna línea los cruza): columnas, sin partir nada.
    limpios = [h for h in huecos if not any(_cruza(e, h) for e in lineas)]
    if limpios:
        huecos = limpios
    else:
        # 2) Sin medianil limpio en toda la región puede haberlo en una parte (columnas arriba
        # y una tabla o un recuadro a todo el ancho debajo): se parte por el mayor blanco
        # horizontal y se busca en cada mitad. Partir en horizontal nunca desordena una sola
        # columna.
        mitades = _partir_por_el_mayor_blanco(lineas)
        if mitades is not None:
            return [b for m in mitades for b in _ordenar(m, est, prof + 1)]
        if not huecos:
            return [_por_filas(lineas)]
        # 3) Si no, las pocas líneas que cruzan un medianil parten la región en bandas.
    cruzan = {id(e) for e in lineas if any(_cruza(e, h) for h in huecos)}
    if cruzan:
        # Las líneas que cruzan un separador parten la región en bandas: cada racha de líneas
        # que cruzan es un bloque a todo el ancho; cada racha de las demás, una banda que se
        # vuelve a ordenar (puede tener otras columnas).
        bloques: list[list[Elemento]] = []
        racha: list[Elemento] = []
        racha_cruza = None
        for e in sorted(lineas, key=lambda e: (e.yc, e.x0)):
            c = id(e) in cruzan
            if racha and c != racha_cruza:
                if racha_cruza:
                    bloques.append(_por_filas(racha))
                else:
                    bloques += _ordenar(racha, est, prof + 1)
                    est.bandas += 1
                racha = []
            racha.append(e)
            racha_cruza = c
        if racha_cruza:
            bloques.append(_por_filas(racha))
        else:
            bloques += _ordenar(racha, est, prof + 1)
            est.bandas += 1
        return bloques
    columnas: list[list[Elemento]] = []
    limites = [contenido[0] - 1] + [ (a + b) / 2 for a, b in huecos] + [contenido[1] + 1]
    bordes: list[tuple[float, float]] = []
    for k in range(len(limites) - 1):
        col = [e for e in lineas if limites[k] <= (e.x0 + e.x1) / 2 < limites[k + 1]]
        if col:
            columnas.append(col)
            bordes.append((limites[k], limites[k + 1]))
    if parece_tabla(columnas, bordes):
        est.tablas += 1
        celdas = rejilla(lineas, bordes)
        if celdas is None:                      # rejilla dudosa: por filas, como siempre
            return [_por_filas(lineas)]
        est.tablas_por_celdas += 1
        for r, fila in enumerate(celdas):
            for c, e in fila:
                est.celdas[id(e)] = (est.tablas, r, c)
        return [[e for fila in celdas for _, e in fila]]
    est.columnas_max = max(est.columnas_max, len(columnas))
    out: list[list[Elemento]] = []
    for col in columnas:
        out += _ordenar(col, est, prof + 1)
    return out


def ordenar_pagina(lineas: Sequence[Elemento[T]], repetidas: "Repetidas | frozenset" = frozenset(),
                   quitar_cabeceras_pies: bool = True, pagina: int | None = None) -> PaginaOrdenada[T]:
    """Orden de lectura de una página. `repetidas`: de `firmas_repetidas` sobre el documento; `pagina`: su
    número (sin él, ningún número suelto se toma por folio)."""
    cuerpo, fuera = (separar_cabeceras_pies(lineas, repetidas, pagina) if quitar_cabeceras_pies
                     else (list(lineas), []))
    est = _Estado()
    bloques = _ordenar(list(cuerpo), est)
    res = PaginaOrdenada(cabeceras_pies=fuera, columnas_max=est.columnas_max, tablas=est.tablas,
                         bandas=max(1, est.bandas), tablas_por_celdas=est.tablas_por_celdas)
    alturas = [e.caja.h for e in cuerpo if e.caja.h > 0]
    h = median(alturas) if alturas else 0.0
    res.titulos = titulos_interiores(cuerpo, h)
    ids_titulos = {id(e) for e in res.titulos}
    parrafo = -1
    for bloque in bloques:
        anterior: Elemento | None = None
        for e in bloque:
            nuevo = (anterior is None or (e.y0 - anterior.y1) > SALTO_DE_PARRAFO * h or e.y0 < anterior.y0 - h * 0.5
                     or id(e) in ids_titulos or id(anterior) in ids_titulos)
            celda = est.celdas.get(id(e))
            previa = est.celdas.get(id(anterior)) if anterior is not None else None
            sep = None
            if celda is not None:
                misma_fila = previa is not None and previa[:2] == celda[:2]
                nuevo = not misma_fila
                # Celdas vacías intermedias: un separador por cada columna saltada (no se inventa contenido).
                sep = (SEPARADOR_CELDAS * (celda[2] - previa[2]) if misma_fila
                       else "\n\n" + SEPARADOR_CELDAS * celda[2])
            elif previa is not None:
                nuevo = True                    # lo que sigue a una tabla no se pega a su última fila
            if nuevo:
                parrafo += 1
            res.lineas.append(e)
            res.parrafos.append(parrafo)
            res.separadores.append(sep)
            anterior = e
    return res


# --------------------------------------------------------------- medidas
def kendall_tau(orden_a: Sequence[int], orden_b: Sequence[int]) -> float | None:
    """Tau de Kendall entre dos ordenaciones de los mismos elementos (posiciones)."""
    n = len(orden_a)
    if n < 2 or n != len(orden_b):
        return None
    concordantes = discordantes = 0
    for i in range(n):
        for j in range(i + 1, n):
            s = (orden_a[i] - orden_a[j]) * (orden_b[i] - orden_b[j])
            concordantes += s > 0
            discordantes += s < 0
    total = concordantes + discordantes
    return round((concordantes - discordantes) / total, 4) if total else None
