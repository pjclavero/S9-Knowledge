"""Lo que una persona ocultó sigue a su TEXTO de una versión del documento a las siguientes.

Cada versión trae fragmentos y citas con otros ids, y quizá con otros límites. Lo ocultado se reconoce por sus palabras
(sin contar espacios, mayúsculas ni puntuación), en trozos de `TROZO` palabras que se buscan en el texto nuevo:

- lo que contiene un trozo de lo ocultado hereda la ocultación (`hereda_de`);
- si algo de lo ocultado ya no aparece (lo han retocado o borrado: no se distingue), todo lo que no estuviera idéntico y a
  la vista en una versión anterior queda igual de restringido y con aviso (`cautela_de`), hasta que decida una persona;
- lo que ya estaba idéntico y a la vista sigue a la vista.

Solo una persona vuelve a abrir (`Contexto.clasificar_humano` pasa esas listas a `decidido_de` y `decidido_cautela`). Del
fragmento publicado no se guarda el texto, solo las huellas de sus trozos (`S9KTexto`). Sin el texto de TODA la versión, lo que no
aparece en lo recibido cuenta como desaparecido: ante la duda, cerrado.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from s9k_contrato.comun import NivelVisibilidad as N, comparar_restriccion
from s9k_contrato.conocimiento import Evidence
from s9k_contrato.fuente import SourceChunk

from . import modelo as M
from .estado import Borrador, Registro
from .resolucion import ANULADA

#: Palabras de cada trozo: menos confundirían frases hechas con lo ocultado; más, no verían un pasaje partido.
TROZO = 6
SIN_TEXTO = "·"                                              # con esto se sustituye el texto en los lotes guardados
_PALABRA = re.compile(r"(?:[^\W_]|[\u0300-\u036f])+")


# ----------------------------------------------------------------- texto y huellas
def _palabras_en(texto: str) -> list[tuple[str, int, int]]:
    if not texto.strip(SIN_TEXTO):
        return []
    halladas = list(_PALABRA.finditer(texto)) or list(re.finditer(r"\S+", texto))
    return [(unicodedata.normalize("NFC", unicodedata.normalize("NFC", m.group()).casefold()), m.start(), m.end()) for m in halladas]


def palabras(texto: str) -> list[str]:
    return [p for p, _, _ in _palabras_en(texto)]


def _trozo(ps: Sequence[str]) -> str:
    return f"{len(ps)}:{M.huella(*ps)[:12]}"


def trozos(ps: Sequence[str]) -> list[str]:
    """Todos los tramos de `TROZO` palabras seguidas, uno por palabra en que empiezan (si no llega, el texto entero)."""
    n = min(len(ps), TROZO)
    return [_trozo(ps[i:i + n]) for i in range(len(ps) - n + 1)] if n else []


def _bordes(ps: Sequence[str]) -> tuple[list[str], list[str]]:
    """Las primeras y las últimas 1, 2… palabras: con ellas se ve si dos textos se solapan por menos de un trozo."""
    tamanos = range(1, min(len(ps), TROZO - 1) + 1)
    return [_trozo(ps[:n]) for n in tamanos], [_trozo(ps[-n:]) for n in tamanos]


def _contiene(ps: Sequence[str], buscados: set[str]) -> bool:
    return any(_trozo(ps[i:i + n]) in buscados for n in {int(t.split(":")[0]) for t in buscados} for i in range(len(ps) - n + 1))


def _partes(ch: SourceChunk) -> list[tuple[str | None, str]]:
    """El texto del fragmento y, aparte, el de sus regiones visuales que no esté ya en él."""
    regiones = [(r.region_id, " ".join(t for t in (r.extracted_text, r.description) if t and t not in ch.text)) for r in ch.visual_regions]
    return [(None, ch.text), *((i, t) for i, t in regiones if t)]


def huella_de(ch: SourceChunk) -> str | None:
    """La del texto entero: sirve para saber si dos fragmentos dicen lo mismo."""
    todas = [p for _, t in _partes(ch) for p in palabras(t)]
    return M.huella(*todas) if todas else None


def texto_de(ch: SourceChunk) -> dict[str, list[str] | None] | None:
    """Contenido del registro `S9KTexto` de un fragmento: con qué comparar su texto, sin guardarlo. Va aparte porque ocupa
    y solo hace falta cuando hay algo oculto."""
    partes = [palabras(t) for _, t in _partes(ch)]
    todas = [p for ps in partes for p in ps]
    principio, fin = _bordes(todas)
    return {"trozos": sorted({t for ps in partes for t in trozos(ps)}), "principio": principio, "fin": fin,
            "palabras": _sueltas(todas) if len(todas) < TROZO else None} if todas else None


# ----------------------------------------------------------------- lo ocultado
@dataclass(frozen=True)
class _Oculto:
    id: str                                                  # el del registro, o «afirmación@cita»
    etiqueta: str
    nivel: N
    revision: int                                            # la última versión en que consta ese texto
    trozos: tuple[str, ...]
    palabras: tuple[str, ...] = ()                           # vacío si es un fragmento: solo hay huellas


@dataclass
class Herencia:
    niveles: list[N] = field(default_factory=list)
    hereda_de: set[str] = field(default_factory=set)
    cautela_de: set[str] = field(default_factory=set)
    ya_visible: bool = False                                 # idéntico y a la vista en una versión anterior
    con_aviso: bool = False

    def __bool__(self) -> bool:
        return bool(self.niveles)

    def marcas(self) -> dict[str, object]:
        """Es la decisión de una persona, aunque sobre el texto anterior: la ingesta no la cambia."""
        return {"nivel_humano": True, "hereda_de": sorted(self.hereda_de) or None, "cautela_de": sorted(self.cautela_de) or None}

    def anadir(self, o: _Oculto, entero: bool) -> None:
        self.niveles.append(o.nivel)
        (self.hereda_de if entero else self.cautela_de).add(o.id)


def heredado(r: Registro) -> bool:
    """¿Su nivel viene de otra versión, sin que nadie lo haya decidido sobre este registro?"""
    return bool(r.get("hereda_de") or r.get("cautela_de"))


def restringe(nivel: N, declarado: N) -> bool:
    """¿Es más de lo que ya restringe la fuente? Sin clasificar, lo que se oculta a parte de quien juega la partida."""
    referencia = N.partida if declarado == N.pendiente_clasificacion else declarado
    return nivel != declarado and comparar_restriccion(nivel, referencia) not in ("menor", "igual")


def _se_solapan(a: Sequence[str], b: Sequence[str]) -> bool:
    """Dos textos conocidos: uno dentro de otro, tres palabras seguidas en común o el final de uno al principio del otro."""
    def ternas(ps: Sequence[str]) -> set[tuple[str, ...]]:
        return {tuple(ps[i:i + 3]) for i in range(len(ps) - 2)}

    def dentro(x: Sequence[str], y: Sequence[str]) -> bool:
        return any(tuple(y[i:i + len(x)]) == tuple(x) for i in range(len(y) - len(x) + 1))
    return bool(ternas(a) & ternas(b)) or dentro(a, b) or dentro(b, a) or any(
        tuple(x[-n:]) == tuple(y[:n]) for x, y in ((a, b), (b, a)) for n in range(1, min(len(x), len(y), 3)))


def _sueltas(ps: Iterable[str]) -> list[str]:
    return sorted({_trozo([p]) for p in ps})


def _podria_ser(ps: Sequence[str], sueltas: Iterable[str]) -> bool:
    """Un texto oculto de menos de `TROZO` palabras no tiene trozos que comparar, y retocado no se reconoce: basta con que
    la cita tenga la mitad de sus palabras, o con que sea tan corta que podría ser justo lo retocado."""
    sueltas = set(sueltas)
    return len(ps) < TROZO or 2 * len(sueltas & set(_sueltas(ps))) >= len(sueltas)


def _dice(ps: Sequence[str], oculto: Registro | None, suyo: Registro | None) -> bool | None:
    """¿Dice esa cita algo del fragmento oculto, del que solo hay huellas? `suyo`: las del fragmento de la cita. `None`:
    no se puede descartar."""
    if oculto is None or suyo is None:                       # publicado sin ellas
        return None
    ocultos, suyos = set(oculto["trozos"]), set(suyo["trozos"])
    principio, fin = _bordes(ps)
    if _contiene(ps, ocultos) or set(principio) & set(oculto["fin"]) or set(fin) & set(oculto["principio"]):
        return True
    if oculto.get("palabras"):                               # el fragmento oculto no llega a un trozo
        return None if _podria_ser(ps, oculto["palabras"]) else False
    en_comun = ocultos & suyos
    if not en_comun and not any(t.startswith(f"{n}:") for t in suyos for n in range(1, TROZO)) and not (
            set(suyo["principio"]) & set(oculto["fin"]) or set(suyo["fin"]) & set(oculto["principio"])):
        return False                                         # su fragmento no lo contiene ni se solapa con él
    # Entero en su fragmento, una cita larga que no comparte ningún trozo ni borde está fuera de él.
    return False if en_comun == ocultos and len(ps) >= TROZO else None


def en_otras_versiones(b: Borrador, etiqueta: str, r: Registro) -> list[tuple[str, str, bool]]:
    """(etiqueta, id, si es seguro) de los fragmentos y citas de otras versiones del documento que dicen lo de este fragmento
    o esta cita, o de los que no se puede descartar: ocultarlo solo en una lo dejaría a la vista en las demás. Lo que en
    ESTA versión sigue a la vista con las mismas palabras no es lo que se ha ocultado."""
    fragmentos = {f["id"]: f for f in b.buscar(M.FRAGMENTO, "document_id", [r["document_id"]])}
    suyo = r["id"] if etiqueta == M.FRAGMENTO else r["chunk_id"]
    aqui = fragmentos[suyo].get("revision_documento")

    def ajena(e: Registro) -> bool:
        return fragmentos[e["chunk_id"]].get("revision_documento") != aqui
    citas = {e["id"]: (e, palabras(e["cita"])) for e in b.buscar(M.EVIDENCIA, "document_id", [r["document_id"]])}
    ocultas = {r["id"]} if etiqueta == M.EVIDENCIA else {i for i, (e, _) in citas.items() if e["chunk_id"] == suyo}
    textos = {tuple(citas[i][1]) for i in ocultas}
    a_la_vista = {tuple(ps) for i, (e, ps) in citas.items() if i not in ocultas and not ajena(e) and
                  restringe(N(r["nivel"]), N(e["nivel"]))} - textos
    iguales = {i for i, f in fragmentos.items() if etiqueta == M.FRAGMENTO and i != suyo and
               f.get("texto_huella") and f["texto_huella"] == r.get("texto_huella")}
    res = [(M.FRAGMENTO, i, True) for i in sorted(iguales)]
    for i, (e, ps) in citas.items():
        if not ajena(e):
            continue
        if e["chunk_id"] in iguales or any(_se_solapan(ps, t) for t in textos if tuple(ps) not in a_la_vista):
            res.append((M.EVIDENCIA, i, True))
        elif tuple(ps) in a_la_vista:
            continue
        elif etiqueta == M.EVIDENCIA:
            if any(len(t) < TROZO and _podria_ser(ps, _sueltas(t)) for t in textos):
                res.append((M.EVIDENCIA, i, False))
        else:
            dice = _dice(ps, b.nodo(M.TEXTO, suyo), b.nodo(M.TEXTO, e["chunk_id"]))
            if dice is not False:
                res.append((M.EVIDENCIA, i, bool(dice)))
    return res


class Seguimiento:
    """Lo que se ocultó en las versiones anteriores de un documento, buscado en el texto de la que llega."""

    def __init__(self, b: Borrador, documento_id: str, revision: int, version: Iterable[SourceChunk]) -> None:
        self.b, self.documento_id, self.revision = b, documento_id, revision
        fragmentos = b.buscar(M.FRAGMENTO, "document_id", [documento_id])
        self._rev = {f["id"]: f.get("revision_documento") or 0 for f in fragmentos}
        self.fragmentos = [f for f in fragmentos if self._rev[f["id"]] < revision]
        self.ocultos: list[_Oculto] = []
        if not self.fragmentos:                              # la primera versión no sigue a nada
            self.citas: list[Registro] = []
            return
        citas = b.buscar(M.EVIDENCIA, "document_id", [documento_id])
        self.citas = [e for e in citas if self._revision(e) < revision]
        self.ocultos = [o for o in self._ocultos() if not self._reabierto(o)]
        self._indexar(version if self.ocultos else ())
        aqui = {i for r in [*fragmentos, *citas] if self._revision(r) == revision for i in r.get("hereda_de") or []}
        self._sitios = {o.id: self._buscar(o) for o in self.ocultos}
        self.enteros = {o.id for o in self.ocultos if o.id in aqui or
                        (bool(o.trozos) and all(self._sitios[o.id].values()))}
        self.ausentes = [o for o in self.ocultos if self._ausente(o.id)]

    def _revision(self, r: Registro) -> int:
        return self._rev.get(r.get("chunk_id") or r["id"], 0)

    # ------------------------------------------------------------- qué se ocultó
    def _ocultos(self) -> list[_Oculto]:
        b, por_id = self.b, {e["id"]: e for e in self.citas}

        def humano(r: Registro) -> bool:
            return bool(r.get("nivel_humano")) and not heredado(r) and r["estado"] != ANULADA

        def de_texto(ident: str, etiqueta: str, r: Registro, revision: int, texto: str) -> _Oculto:
            ps = palabras(texto)
            return _Oculto(ident, etiqueta, N(r["nivel"]), revision, tuple(trozos(ps)), tuple(ps))
        res = []
        for f in filter(humano, self.fragmentos):
            suyos = (b.nodo(M.TEXTO, f["id"]) or {}).get("trozos") or [t for e in self.citas if e["chunk_id"] == f["id"]
                                              for t in trozos(palabras(e["cita"]))]
            res.append(_Oculto(f["id"], M.FRAGMENTO, N(f["nivel"]), self._revision(f), tuple(suyos)))
        res += [de_texto(e["id"], M.EVIDENCIA, e, self._revision(e), e["cita"]) for e in filter(humano, self.citas)]
        for a in b.buscar(M.APOYO, "document_id", [self.documento_id]):
            if a["evidencia_id"] not in por_id:
                continue
            for i in sorted({a["afirmacion_id"], a["afirmacion_origen_id"]}):
                r, e = b.nodo(M.AFIRMACION, i), por_id[a["evidencia_id"]]
                if r is not None and humano(r):
                    res.append(de_texto(f"{i}@{e['id']}", M.AFIRMACION, r, self._revision(e), e["cita"]))
        for n in filter(humano, b.buscar(M.NOMBRE, "evidencias", list(por_id))):
            ultima = max(self._revision(por_id[i]) for i in n["evidencias"] if i in por_id)
            res.append(de_texto(n["id"], M.NOMBRE, n, ultima, n["texto"]))
        return res

    def _reabierto(self, o: _Oculto) -> bool:
        """Una persona ya decidió, en una versión posterior, sobre todo lo que lo contenía entero."""
        if o.etiqueta not in (M.FRAGMENTO, M.EVIDENCIA):
            return False                                     # el registro es el mismo en todas las versiones: se abre él
        registros = self.fragmentos if o.etiqueta == M.FRAGMENTO else self.citas
        decididos = [self._revision(r) for r in registros if o.id in (r.get("decidido_de") or [])]
        pendientes = [self._revision(r) for r in registros if o.id in (r.get("hereda_de") or [])]
        return bool(decididos) and max(decididos) > max(pendientes, default=-1)

    def _ausente(self, ident: str) -> bool:
        """No aparece entero y nadie lo ha decidido aún. Aunque reaparezca: mientras haya algo por decidir, sigue igual."""
        por_decidir = [self._revision(f) for f in self.fragmentos if ident in (f.get("cautela_de") or [])]
        decidido = [self._revision(f) for f in self.fragmentos if ident in (f.get("decidido_cautela") or [])]
        entero = [self._revision(r) for r in [*self.fragmentos, *self.citas] if ident in [*(r.get("hereda_de") or []), *(r.get("decidido_de") or [])]]
        if max(por_decidir, default=-1) >= max([*decidido, *entero, 0]):
            return True
        return ident not in self.enteros and max(decidido, default=-1) <= max(entero, default=-1)

    # ------------------------------------------------------------- dónde está en el texto nuevo
    def _indexar(self, version: Iterable[SourceChunk]) -> None:
        """Una corriente de palabras con todo el texto de la versión, en orden, y otra por cada región visual."""
        self._corrientes: dict[tuple[str, str] | None, list[tuple[str, int, int]]] = {None: []}
        hasta = -1
        for ch in sorted(version, key=lambda c: (c.char_start, c.chunk_id)):
            for region, texto in _partes(ch):
                ps = _palabras_en(texto)
                if region is not None:
                    self._corrientes[(ch.chunk_id, region)] = ps
                    continue
                nuevas = [(p, ch.char_start + i, ch.char_start + f) for p, i, f in ps if ch.char_start + i >= hasta]
                self._corrientes[None] += nuevas
                hasta = nuevas[-1][2] if nuevas else hasta
        self._finales = [f for _, _, f in self._corrientes[None]]
        self._ventanas: dict[int, dict[str, list[tuple[tuple[str, str] | None, int]]]] = {}

    def _donde(self, trozo: str) -> list[tuple[tuple[str, str] | None, int]]:
        n = int(trozo.split(":")[0])
        if n not in self._ventanas:
            indice = self._ventanas[n] = {}
            for clave, ps in self._corrientes.items():
                solas = [p for p, _, _ in ps]
                for i in range(len(solas) - n + 1):
                    indice.setdefault(_trozo(solas[i:i + n]), []).append((clave, i))
        return self._ventanas[n].get(trozo, [])

    def _buscar(self, o: _Oculto) -> dict[str, list[tuple[tuple[str, str] | None, int, int]]]:
        """Por trozo, los tramos (corriente, desde, hasta) en que aparece; en el texto, por posiciones del documento."""
        res = {}
        for t in o.trozos:
            n, res[t] = int(t.split(":")[0]), []
            for clave, i in self._donde(t):
                ps = self._corrientes[clave]
                res[t].append((clave, ps[i][1], ps[i + n - 1][2]))
        return res

    def _toca(self, o: _Oculto, clave: tuple[str, str] | None, desde: int, hasta: int) -> bool:
        return any(c == clave and i < hasta and desde < f for sitios in self._sitios[o.id].values() for c, i, f in sitios)

    # ------------------------------------------------------------- qué hereda cada pieza nueva
    def _anterior(self, iguales: list[Registro], declarado: N) -> tuple[Herencia, int]:
        """Lo que se sabe de ese mismo texto por la última versión que lo traía, y qué versión era si estaba a la vista."""
        h = Herencia()
        ultima = max(map(self._revision, iguales), default=-1)
        ultimos = [r for r in iguales if self._revision(r) == ultima]
        for r in ultimos:
            if r["nivel_humano"] and restringe(N(r["nivel"]), declarado):
                h.niveles.append(N(r["nivel"]))
                h.hereda_de |= {*(r.get("hereda_de") or []), *([] if heredado(r) else [r["id"]])}
                h.cautela_de |= {*(r.get("cautela_de") or [])}
        h.ya_visible = bool(ultimos) and not any(restringe(N(r["nivel"]), declarado) for r in ultimos)
        return h, ultima if h.ya_visible else -1

    def _heredar(self, h: Herencia, desde: int, declarado: N, contiene: Callable[[_Oculto], bool]) -> None:
        for o in self.ocultos:
            if o.revision <= desde or not restringe(o.nivel, declarado) or not contiene(o):
                continue
            if o.id in self.enteros:
                h.anadir(o, True)
                h.con_aviso |= o.etiqueta != M.FRAGMENTO     # solo una parte es lo ocultado: que alguien lo mire
            elif any(x.id == o.id for x in self.ausentes):   # de lo que alguien ya decidió no se vuelve a preguntar
                h.anadir(o, False)
        h.ya_visible = h.ya_visible and not h

    def fragmento(self, ch: SourceChunk, declarado: N) -> Herencia:
        if not self.fragmentos:
            return Herencia()
        huella = huella_de(ch)
        h, desde = self._anterior([f for f in self.fragmentos if huella and f.get("texto_huella") == huella], declarado)
        regiones = [(ch.chunk_id, r.region_id) for r in ch.visual_regions]
        self._heredar(h, desde, declarado, lambda o: self._toca(o, None, ch.char_start, ch.char_end) or any(
            self._toca(o, r, 0, 1 << 60) for r in regiones))
        if not h.ya_visible:
            for o in self.ausentes:
                if o.id not in h.hereda_de and restringe(o.nivel, declarado):
                    h.anadir(o, False)
        h.con_aviso |= bool(h.cautela_de)
        return h

    def _en_cita(self, o: _Oculto, e: Evidence) -> bool:
        if e.region_id and (e.chunk_id, e.region_id) in self._corrientes:
            return self._toca(o, (e.chunk_id, e.region_id), 0, 1 << 60)
        if e.char_start is not None and e.char_end is not None:
            n = bisect_left(self._finales, e.char_start + 1)
            if n < len(self._finales) and self._corrientes[None][n][1] < e.char_end:
                return self._toca(o, None, e.char_start, e.char_end)
        # Sin el texto de la versión (un lote guardado): lo que dice la propia cita.
        ps = palabras(e.quote)
        return _contiene(ps, set(o.trozos)) or bool(ps) and any(
            list(o.palabras[i:i + len(ps)]) == ps for i in range(len(o.palabras) - len(ps) + 1))

    def cita(self, e: Evidence, declarado: N) -> Herencia:
        """Lo propio de la cita; de lo que restrinja a su fragmento entero responde el fragmento."""
        if not self.fragmentos:
            return Herencia()
        ps = palabras(e.quote)
        h, desde = self._anterior([x for x in self.citas if palabras(x["cita"]) == ps], declarado)
        self._heredar(h, desde, declarado, lambda o: self._en_cita(o, e))
        return h

    def afirmacion(self, cita: Evidence, nivel: N) -> Herencia:
        """Una afirmación nueva sacada del texto de otra que alguien ocultó, aunque la cita estuviera a la vista."""
        h = Herencia()
        for o in self.ocultos:
            if o.etiqueta == M.AFIRMACION and restringe(o.nivel, nivel) and self._en_cita(o, cita):
                h.anadir(o, True)
        return h
