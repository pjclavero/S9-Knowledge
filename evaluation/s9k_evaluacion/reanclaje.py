"""Reanclaje del gold OCR sobre el texto que produce el OCR del producto (Equipo B).

El gold de un documento escaneado, una imagen con texto o un diagrama se anota
sobre una **transcripción de referencia** (verificada contra la imagen) y no
sobre el texto del producto, que aún no existe o puede cambiar. Antes de
comparar, cada posición del gold (citas, menciones, fragmento) se traslada al
texto OCR del producto con una regla determinista, tolerante a errores de OCR
y que falla cerrada:

1. Normalización de ambos textos (`normalizar`): se unen los cortes de palabra
   (guion + salto de línea), NFKD sin diacríticos, minúsculas y solo letras y
   dígitos. Cada carácter normalizado recuerda su posición original.
2. Búsqueda aproximada (distancia de edición semiglobal, algoritmo de Myers):
   la cita se busca en la página que declara el gold (o en todo el texto si el
   producto no da páginas). Similitud = 1 − distancia / longitud normalizada.
3. Las menciones y las citas cortas se localizan por su **contexto** en la
   transcripción de referencia (±`CONTEXTO` caracteres, ceñido a su bloque) y
   después se busca el propio tramo alrededor de esa aparición, tomando la
   coincidencia más cercana a su posición relativa dentro del contexto.
4. Ambigüedad: si otra aparición no solapada queda a menos de
   `MARGEN_AMBIGUEDAD` de la mejor, se amplía el contexto; si sigue ambigua, no
   se ancla.
5. Se acepta si la similitud alcanza el umbral de su longitud
   (`umbral_para`). Lo no anclado **no se descarta**: el hecho sigue siendo
   obligatorio (si el motor no lo da, es un fallo), su evidencia queda sin
   posición y se registra `reanclaje_ocr` en sus pendientes. La mención no
   anclada queda con posición −1 y el comparador no la usa para pares de
   identidad (indulgente con la identidad; declarado en OCR_GOLD.md). Que el
   OCR del producto destroce un texto es un fallo del producto, no del gold.

Los umbrales están **medidos** (ver `evaluation/OCR_GOLD.md` §3): separan, en
el material de calibración, la similitud de la aparición verdadera de la mejor
similitud en páginas donde la cita no está.
"""
from __future__ import annotations

import copy
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable

VERSION_REANCLAJE = "1.0.0"
#: Umbral de similitud por longitud normalizada del patrón (mínimo de caracteres, umbral).
#: Medido en la calibración de OCR_GOLD.md §3; no es un criterio de aceptación del producto.
UMBRALES: tuple[tuple[int, float], ...] = ((24, 0.70), (12, 0.80), (0, 0.90))
MARGEN_AMBIGUEDAD = 0.10
CONTEXTO = 30
CONTEXTO_MAXIMO = 240
MODALIDADES_OCR = ("pdf_escaneado", "imagen", "diagrama")


def umbral_para(longitud: int) -> float:
    for minimo, u in UMBRALES:
        if longitud >= minimo:
            return u
    return UMBRALES[-1][1]


# --------------------------------------------------------------------------- normalización
def normalizar(texto: str, inicio: int = 0, fin: int | None = None) -> tuple[str, list[int]]:
    """Texto normalizado y, por carácter, su posición en `texto`."""
    # Solo se conservan alfanuméricos: los guiones y saltos de un corte de palabra,
    # la puntuación y las marcas diacríticas que deja NFKD (no alfanuméricas)
    # desaparecen sin regla aparte.
    fin = len(texto) if fin is None else fin
    out: list[str] = []
    pos: list[int] = []
    for i in range(inicio, fin):
        for d in unicodedata.normalize("NFKD", texto[i]):
            for e in d.casefold():
                if e.isalnum():
                    out.append(e)
                    pos.append(i)
    return "".join(out), pos


# --------------------------------------------------------------------------- distancia de edición
def _myers(patron: str, texto: str, anclado: bool = False) -> list[int]:
    """Distancia mínima de edición de `patron` contra una subcadena de `texto`
    que acaba en cada posición j (Myers 1999, variante de búsqueda). Con
    `anclado`, la subcadena empieza obligatoriamente en 0 (distancia global
    contra cada prefijo)."""
    m = len(patron)
    if m == 0:
        return [0] * len(texto)
    peq: dict[str, int] = {}
    for i, c in enumerate(patron):
        peq[c] = peq.get(c, 0) | (1 << i)
    todo = (1 << m) - 1
    alto = 1 << (m - 1)
    pv, mv, score = todo, 0, m
    res = []
    for c in texto:
        eq = peq.get(c, 0)
        xv = eq | mv
        xh = (((eq & pv) + pv) ^ pv) | eq
        ph = mv | (~(xh | pv) & todo)
        mh = pv & xh
        if ph & alto:
            score += 1
        elif mh & alto:
            score -= 1
        ph = ((ph << 1) | anclado) & todo
        mh = (mh << 1) & todo
        pv = mh | (~(xv | ph) & todo)
        mv = ph & xv
        res.append(score)
    return res


def distancia_semiglobal(patron: str, texto: str, anclado: bool = False) -> list[int]:
    """Referencia lenta (programación dinámica) de `_myers`, para las pruebas."""
    prev = list(range(len(patron) + 1))
    res = []
    for j, c in enumerate(texto, 1):
        cur = [j if anclado else 0]
        for i, p in enumerate(patron, 1):
            cur.append(min(prev[i] + 1, cur[i - 1] + 1, prev[i - 1] + (p != c)))
        res.append(cur[-1])
        prev = cur
    return res


def _alinear(patron: str, texto: str) -> tuple[int, list[int | None]]:
    """Alineamiento global de `patron` con todo `texto` (ventana pequeña).
    Devuelve la distancia y, por carácter del patrón, la posición del texto
    con la que se alinea (None si es una inserción)."""
    m, n = len(patron), len(texto)
    d = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        d[i][0] = i
    for j in range(1, n + 1):
        d[0][j] = j
    for i in range(1, m + 1):
        pi, fila, ant = patron[i - 1], d[i], d[i - 1]
        for j in range(1, n + 1):
            fila[j] = min(ant[j] + 1, fila[j - 1] + 1, ant[j - 1] + (pi != texto[j - 1]))
    mapa: list[int | None] = [None] * m
    i, j = m, n
    while i > 0 and j > 0:
        if d[i][j] == d[i - 1][j - 1] + (patron[i - 1] != texto[j - 1]):
            mapa[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif d[i][j] == d[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1
    return d[m][n], mapa


@dataclass
class Hallazgo:
    inicio: int                 # en el texto normalizado
    fin: int
    distancia: int
    similitud: float
    segunda: float | None       # similitud de la mejor aparición no solapada


def buscar(patron: str, texto: str) -> Hallazgo | None:
    """Mejor aparición aproximada de `patron` (normalizado) en `texto` (normalizado)."""
    m = len(patron)
    if m == 0 or not texto:
        return None
    ex = texto.find(patron)
    if ex >= 0 and texto.find(patron, ex + 1) < 0:
        return Hallazgo(ex, ex + m, 0, 1.0, _segunda_exacta(patron, texto, ex))
    dist = _myers(patron, texto)
    k = min(dist)
    fin = dist.index(k)
    ini = _inicio(patron, texto, fin, k)
    sep = max(1, m // 2)
    otros = [dist[j] for j in range(len(dist)) if abs(j - fin) > sep]
    segunda = (1 - min(otros) / m) if otros else None
    return Hallazgo(ini, fin + 1, k, 1 - k / m, segunda)


def _segunda_exacta(patron: str, texto: str, ex: int) -> float | None:
    m = len(patron)
    if len(texto) <= m:
        return None
    dist = _myers(patron, texto)
    sep = max(1, m // 2)
    otros = [dist[j] for j in range(len(dist)) if abs(j - (ex + m - 1)) > sep]
    return (1 - min(otros) / m) if otros else None


def _inicio(patron: str, texto: str, fin: int, k: int) -> int:
    """Inicio de la aparición que acaba en `fin` con distancia `k`: Myers anclado
    sobre el patrón y la ventana invertidos."""
    a = max(0, fin + 1 - len(patron) - k)
    rev = texto[a:fin + 1][::-1]
    dist = _myers(patron[::-1], rev, anclado=True)
    mejor = min(dist)
    cands = [j for j, x in enumerate(dist) if x == mejor]
    j = min(cands, key=lambda j: abs(j + 1 - len(patron)))
    return fin - j


# --------------------------------------------------------------------------- localizar un tramo
@dataclass
class Anclaje:
    inicio: int | None          # en el texto del producto (original)
    fin: int | None
    similitud: float | None
    estado: str                 # anclado | ambiguo | no_localizado | vacio
    contexto: int = 0
    similitud_interna: float | None = None


def _ventana(tramos: list[tuple[int, int, int | None]], pagina: int | None, total: int) -> tuple[int, int]:
    if pagina is None or not tramos or all(p is None for _, _, p in tramos):
        return 0, total
    sel = [(a, b) for a, b, p in tramos if p == pagina]
    if not sel:
        return 0, total
    return min(a for a, _ in sel), max(b for _, b in sel)


def candidatos(patron: str, texto: str, margen: float = MARGEN_AMBIGUEDAD) -> list[Hallazgo]:
    """Apariciones no solapadas cuya similitud queda a menos de `margen` de la mejor."""
    m = len(patron)
    if m == 0 or not texto:
        return []
    dist = _myers(patron, texto)
    k = min(dist)
    tope = int(k + margen * m)
    orden = sorted((d, j) for j, d in enumerate(dist) if d <= tope)
    out: list[Hallazgo] = []
    for d, j in orden:
        ini = _inicio(patron, texto, j, d)
        if any(not (j < h.inicio or ini >= h.fin) for h in out):
            continue
        out.append(Hallazgo(ini, j + 1, d, 1 - d / m, None))
    return out


_BORDE = " \t.,;:·'\"-\u2014()[]*"


def _aislado(prod: str, ini: int, fin: int, w0: int, w1: int) -> bool:
    """¿El tramo ocupa su propia línea (rótulo suelto) en el texto del producto?"""
    antes = prod[w0:ini].rstrip(_BORDE)
    despues = prod[fin:w1].lstrip(_BORDE)
    return (not antes or antes.endswith("\n")) and (not despues or despues.startswith("\n"))


def localizar(ref: str, a: int, b: int, prod: str, tramos_prod: list[tuple[int, int, int | None]] | None = None,
              pagina: int | None = None, contexto_inicial: int = 0, usar_contexto: bool = True,
              limites: tuple[int, int] | None = None) -> Anclaje:
    """Traslada el tramo [a, b) de la transcripción `ref` al texto `prod`.

    `limites`: bloque de la transcripción al que se ciñe el contexto (una
    página, una cartela); el orden entre bloques no se presupone.
    `usar_contexto=False` para rótulos sueltos (mapas): se busca el rótulo
    solo y, si es ambiguo, se prefiere la única aparición que ocupa su propia
    línea en el texto del producto."""
    objetivo, _ = normalizar(ref, a, b)
    if not objetivo:
        return Anclaje(None, None, None, "vacio")
    l0, l1 = limites if limites is not None else (0, len(ref))
    w0, w1 = _ventana(tramos_prod or [], pagina, len(prod))
    tn, tpos = normalizar(prod, w0, w1)
    if not tn:
        return Anclaje(None, None, None, "no_localizado")
    if not usar_contexto:
        ctx = 0
    else:
        ctx = contexto_inicial if len(objetivo) >= UMBRALES[0][0] else max(contexto_inicial, CONTEXTO)
    ultimo: Anclaje | None = None
    while True:
        ca, cb = max(l0, a - ctx), min(l1, b + ctx)
        pn, ppos = normalizar(ref, ca, cb)
        h = buscar(pn, tn)
        if h is None:
            return Anclaje(None, None, None, "no_localizado", ctx)
        u = umbral_para(len(pn))
        ambiguo = h.segunda is not None and h.segunda >= u and h.similitud - h.segunda < MARGEN_AMBIGUEDAD
        if h.similitud < u:
            return ultimo if ultimo is not None and ultimo.estado == "ambiguo" else \
                Anclaje(None, None, h.similitud, "no_localizado", ctx)
        if not ambiguo:
            return _interno(pn, ppos, a, b, tn, tpos, h, ctx)
        if not usar_contexto:
            sueltos = [c for c in candidatos(pn, tn) if c.similitud >= u
                       and _aislado(prod, tpos[c.inicio], tpos[c.fin - 1] + 1, w0, w1)]
            if len(sueltos) == 1:
                return _interno(pn, ppos, a, b, tn, tpos, sueltos[0], 0)
            return Anclaje(None, None, h.similitud, "ambiguo", 0)
        ultimo = Anclaje(None, None, h.similitud, "ambiguo", ctx)
        if ctx >= CONTEXTO_MAXIMO or (ca == l0 and cb == l1):
            return ultimo
        nuevo = max(CONTEXTO, ctx * 2)
        if nuevo <= ctx:
            return ultimo
        ctx = nuevo


def _interno(pn: str, ppos: list[int], a: int, b: int, tn: str, tpos: list[int], h: Hallazgo, ctx: int) -> Anclaje:
    idx = [i for i, p in enumerate(ppos) if a <= p < b]
    if not idx:
        return Anclaje(None, None, h.similitud, "vacio", ctx)
    if ctx == 0:
        return Anclaje(tpos[h.inicio], tpos[h.fin - 1] + 1, h.similitud, "anclado", 0, h.similitud)
    # El tramo se busca dentro de la aparición del contexto y, entre sus mejores
    # apariciones, se toma la más cercana a la posición proporcional que ocupa en
    # el contexto (no se depende del recorrido del alineamiento, que con basura
    # intercalada por el OCR puede desplazar los extremos).
    # La ventana se ensancha media longitud de contexto por cada lado: la distancia
    # semiglobal prefiere sustituir basura intercalada antes que saltarla, y la
    # aparición del contexto puede empezar después del tramo verdadero.
    obj = "".join(pn[i] for i in idx)
    esperado = h.inicio + idx[0] * (h.fin - h.inicio) / max(1, len(pn))
    v0, v1 = max(0, h.inicio - len(pn) // 2), min(len(tn), h.fin + len(pn) // 2)
    cs = candidatos(obj, tn[v0:v1], margen=0.0)
    if not cs:
        return Anclaje(None, None, h.similitud, "no_localizado", ctx)
    c = min(cs, key=lambda c: (c.distancia, abs(v0 + c.inicio - esperado)))
    a0, a1 = v0 + c.inicio, v0 + c.fin - 1
    return Anclaje(tpos[a0], tpos[a1] + 1, h.similitud, "anclado", ctx, c.similitud)


# --------------------------------------------------------------------------- gold completo
@dataclass
class Informe:
    documento: str
    anclados: int = 0
    ambiguos: int = 0
    no_localizados: int = 0
    detalle: list[dict[str, Any]] = field(default_factory=list)
    fragmento: list[list[int]] = field(default_factory=list)
    bloques_no_anclados: list[str] = field(default_factory=list)

    def anotar(self, que: str, anc: Anclaje) -> None:
        if anc.estado == "anclado":
            self.anclados += 1
        elif anc.estado == "ambiguo":
            self.ambiguos += 1
        else:
            self.no_localizados += 1
        self.detalle.append({"elemento": que, "estado": anc.estado, "similitud": anc.similitud,
                             "similitud_interna": anc.similitud_interna, "contexto": anc.contexto})

    def resumen(self) -> dict[str, Any]:
        total = self.anclados + self.ambiguos + self.no_localizados
        return {"documento": self.documento, "total": total, "anclados": self.anclados,
                "ambiguos": self.ambiguos, "no_localizados": self.no_localizados,
                "tasa_anclaje": (self.anclados / total) if total else None,
                "fragmento_producto": self.fragmento, "bloques_no_anclados": self.bloques_no_anclados}


def _pagina_ref(ocr: dict, pos: int) -> int | None:
    for p in ocr["transcripcion"]["paginas"]:
        if p["inicio"] <= pos < p["fin"]:
            return p["pagina"]
    return None


def _bloque(ocr: dict, pos: int) -> dict | None:
    for bq in ocr.get("bloques", []):
        if bq["inicio"] <= pos < bq["fin"]:
            return bq
    return None


def reanclar_documento(doc: dict, prod: str, tramos_prod: list[tuple[int, int, int | None]]) -> tuple[dict, Informe]:
    """Devuelve una copia del documento del gold en coordenadas de `prod`."""
    ocr = doc.get("ocr")
    if doc.get("modalidad") not in MODALIDADES_OCR or not ocr:
        raise ValueError(f"{doc.get('documento')}: no es un documento OCR con transcripción de referencia")
    ref = ocr["transcripcion"]["texto"]
    d = copy.deepcopy(doc)
    inf = Informe(doc["documento"])
    por_bloque: dict[str, list[tuple[int, int]]] = {}

    def anclar(a: int, b: int, pagina: int | None, ctx0: int) -> Anclaje:
        bq = _bloque(ocr, a)
        suelto = bq is not None and bq.get("clase") == "rotulos"
        lim = (bq["inicio"], bq["fin"]) if bq is not None else None
        anc = localizar(ref, a, b, prod, tramos_prod, pagina or _pagina_ref(ocr, a),
                        contexto_inicial=0 if suelto else ctx0, usar_contexto=not suelto, limites=lim)
        if anc.estado == "anclado" and bq is not None:
            por_bloque.setdefault(bq["id"], []).append((anc.inicio, anc.fin))
        return anc

    def mover(ev: dict, que: str) -> None:
        if ev.get("cita") is None or ev.get("inicio") is None:
            return
        anc = anclar(ev["inicio"], ev["fin"], ev.get("pagina"), 0)
        inf.anotar(que, anc)
        ev["inicio"], ev["fin"] = anc.inicio, anc.fin

    for e in d["entidades"]:
        for k, m in enumerate(e.get("menciones") or []):
            anc = anclar(m["inicio"], m["fin"], m.get("pagina"), CONTEXTO)
            inf.anotar(f"mencion:{e['id']}:{k}", anc)
            m["inicio"], m["fin"] = (anc.inicio, anc.fin) if anc.estado == "anclado" else (-1, -1)
        mover(e["evidencia"], f"entidad:{e['id']}")
    for col in ("relaciones", "atributos", "eventos", "cronologia", "negativos"):
        for k, x in enumerate(d.get(col) or []):
            if x.get("evidencia"):
                mover(x["evidencia"], f"{col}:{k}")
                if x["evidencia"].get("cita") is not None and x["evidencia"].get("inicio") is None and "pendientes" in x:
                    x["pendientes"] = sorted(set(x["pendientes"]) | {"reanclaje_ocr"})

    # Fragmento: páginas completas por número de página o bloques anclados por sus extremos.
    tramos_frag: list[list[int]] = []
    for bq in ocr.get("bloques", []):
        if not bq.get("en_fragmento"):
            continue
        if bq.get("pagina_completa") and any(p == bq["pagina"] for _, _, p in tramos_prod):
            tramos_frag += [[a, b] for a, b, p in tramos_prod if p == bq["pagina"]]
            continue
        if bq.get("clase") != "rotulos":
            lim = (bq["inicio"], bq["fin"])
            cab = min(bq["fin"], bq["inicio"] + 80)
            col = max(bq["inicio"], bq["fin"] - 80)
            a1 = localizar(ref, bq["inicio"], cab, prod, tramos_prod, bq.get("pagina"), limites=lim)
            a2 = localizar(ref, col, bq["fin"], prod, tramos_prod, bq.get("pagina"), limites=lim)
            if a1.estado == "anclado" and a2.estado == "anclado" and a1.inicio < a2.fin:
                tramos_frag.append([a1.inicio, a2.fin])
                continue
            inf.bloques_no_anclados.append(bq["id"])
        # Rótulos sueltos, o bloque cuyos extremos no se anclan: lo que sí se ancló dentro de él.
        tramos_frag += [[x, y] for x, y in por_bloque.get(bq["id"], [])]
    tramos_frag.sort()
    unidos: list[list[int]] = []
    for a, b in tramos_frag:
        if unidos and a <= unidos[-1][1]:
            unidos[-1][1] = max(unidos[-1][1], b)
        else:
            unidos.append([a, b])
    inf.fragmento = unidos
    fr = d["fragmento"]
    fr["tramos"] = unidos
    fr["inicio"] = unidos[0][0] if unidos else None
    fr["fin"] = unidos[-1][1] if unidos else None
    d["ocr"] = dict(ocr, reanclaje={"version": VERSION_REANCLAJE, **{k: v for k, v in inf.resumen().items() if k != "documento"}})
    return d, inf


def reanclar_gold(gold: dict, textos: dict[str, tuple[str, list[tuple[int, int, int | None]]]]) -> tuple[dict, list[Informe]]:
    """`textos`: sha256 del documento → (texto del producto, tramos (inicio, fin, página))."""
    g = copy.deepcopy(gold)
    informes = []
    for i, doc in enumerate(g["documentos"]):
        if doc.get("modalidad") in MODALIDADES_OCR and doc.get("ocr"):
            if doc["sha256"] not in textos:
                raise KeyError(f"falta el texto del producto para {doc['documento']}")
            prod, tramos = textos[doc["sha256"]]
            g["documentos"][i], inf = reanclar_documento(doc, prod, tramos)
            informes.append(inf)
    g.setdefault("notas", []).append({"estado": "reanclado sobre el texto OCR del producto (automático, no es revisión humana)",
                                      "metodo": f"s9k_evaluacion.reanclaje {VERSION_REANCLAJE}",
                                      "resumen": [x.resumen() for x in informes]})
    return g, informes


# --------------------------------------------------------------------------- calidad del OCR (diagnóstico)
def tasa_error_caracteres(ref: str, prod: str) -> float | None:
    """CER sobre texto normalizado: distancia de edición / longitud de la referencia.
    Diagnóstico: CRITERIOS no fija umbral de CER y aquí no se inventa."""
    rn, _ = normalizar(ref)
    pn, _ = normalizar(prod)
    if not rn:
        return None
    if len(rn) * len(pn) > 9_000_000:
        raise ValueError("texto demasiado largo para el CER exacto: calcúlalo por bloques")
    prev = list(range(len(pn) + 1))
    for i, c in enumerate(rn, 1):
        cur = [i]
        for j, d in enumerate(pn, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (c != d)))
        prev = cur
    return prev[-1] / len(rn)


def rotulos_encontrados(rotulos: Iterable[str], prod: str) -> tuple[int, int, list[str]]:
    """Rótulos (texto suelto de una imagen) que aparecen en el texto del producto
    con la similitud de su longitud. Diagnóstico de cobertura del OCR."""
    tn, _ = normalizar(prod)
    tot, ok, faltan = 0, 0, []
    for r in rotulos:
        rn, _ = normalizar(r)
        if not rn:
            continue
        tot += 1
        h = buscar(rn, tn)
        if h is not None and h.similitud >= umbral_para(len(rn)):
            ok += 1
        else:
            faltan.append(r)
    return ok, tot, faltan
