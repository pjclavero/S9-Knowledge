"""Lo que una persona ocultó sigue a su TEXTO de una versión del documento a las siguientes.

Cada versión trae fragmentos y citas con otros ids, y quizá con otros límites. La regla no intenta adivinar dónde está
ahora lo ocultado; ante la duda, cierra y avisa:

1. lo que dice algo de ello lo hereda (`hereda_de`): un trozo de `TROZO` palabras seguidas o, si no está entero en el texto
   nuevo, una sola de sus palabras propias: las que lo distinguen (`distintivas`) y no se leen en nada que esté a la vista;
2. mientras falte algo y nadie haya dicho qué es ahora, todo texto nuevo del documento espera decisión (`cautela_de`);
3. un fragmento que ya estaba a la vista, con las mismas palabras, sigue a la vista. Una cita así conserva su nivel, pero si llega en un
   fragmento que se cierra por lo anterior no se lee hasta que se abra él (`citas`).

Solo una persona vuelve a abrir (`Contexto.clasificar_humano` pasa esas listas a `decidido_de` y `decidido_cautela`), y solo
lo que nombra: su decisión suelta los trozos que dice ESE texto (`_activos`), y una sobre un fragmento no suelta lo que se
ocultó en una cita. Del fragmento publicado no se guarda el texto, solo huellas de sus trozos y de sus palabras (`S9KTexto`).
Sin el texto de TODA la versión, lo que no aparece en lo recibido cuenta como desaparecido.

Límite: lo ocultado y reescrito por completo, sin ninguna de sus palabras propias, NO se puede reconocer. Ahí no protege la
regla 1 sino la 2: como lo ocultado falta, el texto nuevo espera a que una persona lo mire, y quien lo abra de una vez lo abre
sin que nada le diga qué es. Deshacer una orden vuelve a leer con estas reglas lo publicado después (`recalculo`).
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass, field, replace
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


#: Palabras cortas que no distinguen un texto, aunque abran la frase y vayan con mayúscula.
_GRAMATICALES = frozenset("""a al así aun aún con da de del dos e el él en era es esa ese eso fue ha han hay he la las le les lo los
    más mas me mi mí mis muy ni no nos o os por que qué se sé ser si sí sin son su sus tal tan te tu tú tus u un una uno va y ya yo""".split())


def distintivas(texto: str) -> set[str]:
    """Las que distinguen un texto: las largas, las cifras y las que van con mayúscula («Eva», «13»). Si no hay, todas."""
    todas = [(p, texto[i]) for p, i, _ in _palabras_en(texto)]
    return {p for p, inicial in todas if len(p) > 3 or any(c.isdigit() for c in p) or
            (inicial.isupper() and p not in _GRAMATICALES)} or {p for p, _ in todas}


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


def nombra(texto: str, nombre: str) -> bool:
    """¿Dice ese texto ese nombre, con todas sus palabras enteras y seguidas?"""
    ps = palabras(nombre)
    return bool(ps) and _contiene(palabras(texto), {_trozo(ps)})


def _partes(ch: SourceChunk) -> list[tuple[str | None, str]]:
    """El texto del fragmento y, aparte, el de sus regiones visuales que no esté ya en él."""
    regiones = [(r.region_id, " ".join(t for t in (r.extracted_text, r.description) if t and t.strip(SIN_TEXTO) and t not in ch.text))
                for r in ch.visual_regions]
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
            "palabras": _sueltas(todas) if len(todas) < TROZO else None,
            "propias": _sueltas(distintivas(" ".join(t for _, t in _partes(ch))))} if todas else None


# ----------------------------------------------------------------- lo ocultado
@dataclass(frozen=True)
class _Oculto:
    id: str                                                  # el del registro, o «afirmación@cita»
    etiqueta: str
    nivel: N
    revision: int                                            # la última versión en que consta ese texto
    trozos: tuple[str, ...]                                  # los que siguen ocultos (`_activos`)
    palabras: tuple[str, ...] = ()                           # vacío si es un fragmento: solo hay huellas
    chunk: str | None = None                                 # el fragmento en que estaba; un nombre no tiene sitio
    todos: frozenset[str] = frozenset()                      # sus trozos, también los que alguien ya soltó
    propias: tuple[str, ...] = ()                            # huellas de las que lo distinguen; de un fragmento, en `S9KTexto`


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

    def anadir(self, o: _Oculto, lo_dice: bool) -> None:
        self.niveles.append(o.nivel)
        (self.hereda_de if lo_dice else self.cautela_de).add(o.id)


def heredado(r: Registro) -> bool:
    """¿Su nivel viene de otra versión, sin que nadie lo haya decidido sobre este registro?"""
    return bool(r.get("hereda_de") or r.get("cautela_de"))


def expreso(r: Registro) -> bool:
    """¿Decidió alguien su nivel nombrándola a ella?"""
    return bool(r["nivel_humano"]) and not heredado(r) and not r.get("en_bloque")


def libre(r: Registro) -> bool:
    """¿Le toca el nivel de aquello en lo que se apoya? No, si alguien decidió el suyo o lo hereda de lo que alguien ocultó."""
    return not expreso(r) and not heredado(r)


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


def _se_pisan(a: Registro, b: Registro) -> bool:
    """¿Comparten texto dos piezas de la misma versión, por su posición en el documento o en la misma región visual?"""
    sitios = [a.get("inicio"), a.get("fin"), b.get("inicio"), b.get("fin")]
    if None in sitios or a.get("region_id") != b.get("region_id") or (a.get("region_id") and a["chunk_id"] != b.get("chunk_id")):
        return False
    return a["inicio"] < b["fin"] and b["inicio"] < a["fin"]


def _propias_en(b: Borrador, etiqueta: str, r: Registro, citas: Iterable[str]) -> set[str]:
    guardado = b.nodo(M.TEXTO, r["id"]) if etiqueta == M.FRAGMENTO else None
    return set((guardado or {}).get("propias") or _sueltas(p for t in citas for p in distintivas(t)))


def _en_otros_fragmentos(b: Borrador, nivel: N, suyo: Registro, ocultos: set[str], fragmentos: Iterable[Registro],
                         citas: Iterable[Registro]) -> set[str]:
    """Las palabras distintivas de los demás fragmentos de SU versión que siguen a la vista: las lee cualquiera, así que no son
    propias de lo ocultado. No cuentan los que lo pisan, dicen algo de ello o tienen dentro algo cerrado; ni, si es muy corto,
    ninguno: con solo las huellas no se sabe si lo dicen. Los de otras versiones, tampoco: podrían ser lo mismo, retocado."""
    def abierto(r: Registro) -> bool:
        return r["estado"] != ANULADA and comparar_restriccion(N(r["nivel"]), nivel) == "menor"
    if not ocultos or any(not t.startswith(f"{TROZO}:") for t in ocultos):
        return set()
    cerrado = {e["chunk_id"] for e in citas if e["estado"] != ANULADA and not abierto(e)}
    res: set[str] = set()
    for f in fragmentos:
        if f["id"] == suyo["id"] or f.get("revision_documento") != suyo.get("revision_documento") or not abierto(f) or \
                f["id"] in cerrado or _se_pisan(f, suyo):
            continue
        guardado = b.nodo(M.TEXTO, f["id"])
        if guardado is not None and not ocultos & set(guardado["trozos"]):
            res |= set(guardado.get("propias") or [])
    return res


def en_otras_versiones(b: Borrador, etiqueta: str, r: Registro) -> list[tuple[str, str, bool]]:
    """(etiqueta, id, si es seguro) de las demás citas de esta versión que pisan ese texto, y de los fragmentos y citas de
    otras versiones del documento que dicen lo de este fragmento o esta cita, o de los que no se puede descartar: ocultarlo
    solo en una lo dejaría a la vista en las demás. Lo que en ESTA versión sigue a la vista con las mismas palabras no es lo
    que se ha ocultado."""
    fragmentos = {f["id"]: f for f in b.buscar(M.FRAGMENTO, "document_id", [r["document_id"]])}
    suyo = r["id"] if etiqueta == M.FRAGMENTO else r["chunk_id"]
    aqui = fragmentos[suyo].get("revision_documento")

    def ajena(e: Registro) -> bool:
        return fragmentos[e["chunk_id"]].get("revision_documento") != aqui
    citas = {e["id"]: (e, palabras(e["cita"])) for e in b.buscar(M.EVIDENCIA, "document_id", [r["document_id"]])}
    ocultas = {r["id"]} if etiqueta == M.EVIDENCIA else {i for i, (e, _) in citas.items() if e["chunk_id"] == suyo}
    ocultas |= (encima := {i for i, (e, _) in citas.items() if i not in ocultas and not ajena(e) and _se_pisan(e, r)})
    textos = {tuple(citas[i][1]) for i in ocultas}
    a_la_vista = {tuple(ps) for i, (e, ps) in citas.items() if i not in ocultas and not ajena(e) and
                  restringe(N(r["nivel"]), N(e["nivel"]))} - textos
    b.precargar(M.TEXTO, [i for i, f in fragmentos.items() if f.get("revision_documento") == aqui])
    guardado = b.nodo(M.TEXTO, suyo) if etiqueta == M.FRAGMENTO else None
    propias = _propias_en(b, etiqueta, r, [citas[i][0]["cita"] for i in ocultas]) - set(_sueltas(p for ps in a_la_vista for p in ps))
    propias -= _en_otros_fragmentos(b, N(r["nivel"]), fragmentos[suyo], set(guardado["trozos"]) if guardado else
                                    {t for ps in textos for t in trozos(ps)}, fragmentos.values(), [e for e, _ in citas.values()])
    iguales = {i for i, f in fragmentos.items() if etiqueta == M.FRAGMENTO and i != suyo and
               f.get("texto_huella") and f["texto_huella"] == r.get("texto_huella")}
    res = [(M.FRAGMENTO, i, True) for i in sorted(iguales)] + [(M.EVIDENCIA, i, True) for i in sorted(encima)]
    for i, (e, ps) in citas.items():
        if not ajena(e):
            continue
        if e["chunk_id"] in iguales or any(_se_solapan(ps, t) for t in textos if tuple(ps) not in a_la_vista):
            res.append((M.EVIDENCIA, i, True))
        elif tuple(ps) in a_la_vista:
            continue
        elif propias & set(_sueltas(ps)):                    # retocado: dice algo que solo se leía en lo ocultado
            res.append((M.EVIDENCIA, i, False))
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

    def __init__(self, b: Borrador, documento_id: str, revision: int, version: Iterable[SourceChunk] | None) -> None:
        """`version`: el texto de la que llega. `None`: ya está publicada y se vuelve a leer por sus huellas (`releido`)."""
        self.b, self.documento_id, self.revision = b, documento_id, revision
        fragmentos = b.buscar(M.FRAGMENTO, "document_id", [documento_id])
        self._rev = {f["id"]: f.get("revision_documento") or 0 for f in fragmentos}
        citas = b.buscar(M.EVIDENCIA, "document_id", [documento_id])
        self.fragmentos = [f for f in fragmentos if self._rev[f["id"]] < revision]
        self.citas = [e for e in citas if self._revision(e) < revision]
        # Índices de lo ya publicado, para no volver a recorrerlo ni a trocearlo con cada pieza que llega.
        self._palabras: dict[str, list[str]] = {}            # cita -> las suyas, la primera vez que hacen falta
        self._por_cita: dict[object, list[Registro]] | None = None
        self._por_huella: dict[str, list[Registro]] = {}
        self._por_fragmento: dict[str, list[Registro]] = {}
        for f in self.fragmentos:
            self._por_huella.setdefault(f.get("texto_huella") or "", []).append(f)
        for e in citas:
            self._por_fragmento.setdefault(e["chunk_id"], []).append(e)
        self.ocultos: list[_Oculto] = []
        anteriores = self._ocultos()
        if anteriores or any(r["nivel_humano"] for r in [*fragmentos, *citas]):
            b.precargar(M.TEXTO, [f["id"] for f in fragmentos])
        for o in anteriores:
            activos = self._activos(o)
            if activos or not o.trozos:                      # sin ninguno, alguien decidió ya sobre todo él
                self.ocultos.append(replace(o, trozos=activos, todos=frozenset(o.trozos)))
        # Lo que se ocultó en ESTA versión, por si otro lote trae más texto del mismo sitio.
        de_esta = [o for o in self._de_la_fuente([f for f in fragmentos if self._revision(f) == revision],
                                                 [e for e in citas if self._revision(e) == revision])]
        self.ocultos += [replace(o, todos=frozenset(o.trozos)) for o in de_esta]
        self._indexar(version if self.ocultos and version is not None else ())
        self._sitios = {o.id: self._buscar(o) for o in self.ocultos}
        de_ahora = [self._trozos(f) for f in fragmentos if self.ocultos and version is None and self._revision(f) == revision]
        self.enteros = {o.id for o in self.ocultos if o.revision == revision or (bool(o.trozos) and (
            all(self._sitios[o.id].values()) if version is not None else self._repartido(o, de_ahora)))}
        self._leido = [(N(e["nivel"]), ps, set(trozos(ps)), set(_sueltas(ps))) for e in self.citas
                       if self.ocultos and e["estado"] != ANULADA for ps in [self._de_cita(e)]]
        self._faltan = {o.id for o in self.ocultos if self._falta(o)}
        #: Sin nada oculto ni heredado, si una cita es la de antes se mira letra a letra: no hace falta trocear ninguna.
        self._literal = not self.ocultos and not any(e["nivel_humano"] for e in self.citas)
        # Entero en el texto nuevo, basta con sus trozos. Sin texto (un lote guardado) no se puede saber: también sus palabras.
        hay_texto = version is None or any(self._corrientes.values())
        self._propias = {o.id: self._propias_de(o) for o in self.ocultos
                         if o.id in self._faltan or o.id not in self.enteros or not hay_texto}
        self._abiertos: dict[N, set[str]] = {}
        self._conocido: dict[N, set[tuple[tuple[str, str] | None, int]]] = {}

    @staticmethod
    def _repartido(o: _Oculto, fragmentos: list[set[str]]) -> bool:
        """Entero, aunque sea entre varios fragmentos: solo faltan los trozos que quedarían a caballo."""
        suyos = [ts for ts in fragmentos if ts & set(o.trozos)]
        return bool(suyos) and len(set(o.trozos).difference(*suyos)) <= (TROZO - 1) * (len(suyos) - 1)

    def _revision(self, r: Registro) -> int:
        return self._rev.get(r.get("chunk_id") or r["id"], 0)

    # ------------------------------------------------------------- qué se ocultó
    @staticmethod
    def _humano(r: Registro) -> bool:
        return bool(r.get("nivel_humano")) and not heredado(r) and r["estado"] != ANULADA

    def _de_texto(self, ident: str, etiqueta: str, r: Registro, revision: int, texto: str, chunk: str | None) -> _Oculto:
        ps = palabras(texto)
        return _Oculto(ident, etiqueta, N(r["nivel"]), revision, tuple(trozos(ps)), tuple(ps), chunk,
                       propias=tuple(_sueltas(distintivas(texto))))

    def _de_la_fuente(self, fragmentos: list[Registro], citas: list[Registro]) -> list[_Oculto]:
        return [_Oculto(f["id"], M.FRAGMENTO, N(f["nivel"]), self._revision(f), tuple(sorted(self._trozos(f))), chunk=f["id"])
                for f in filter(self._humano, fragmentos)] + [
            self._de_texto(e["id"], M.EVIDENCIA, e, self._revision(e), e["cita"], e["chunk_id"]) for e in filter(self._humano, citas)]

    def _ocultos(self) -> list[_Oculto]:
        b, por_id = self.b, {e["id"]: e for e in self.citas}
        res = self._de_la_fuente(self.fragmentos, self.citas)
        for a in b.buscar(M.APOYO, "document_id", [self.documento_id]):
            if a["evidencia_id"] not in por_id:
                continue
            for i in sorted({a["afirmacion_id"], a["afirmacion_origen_id"]}):
                r, e = b.nodo(M.AFIRMACION, i), por_id[a["evidencia_id"]]
                if r is not None and self._humano(r):
                    res.append(self._de_texto(f"{i}@{e['id']}", M.AFIRMACION, r, self._revision(e), e["cita"], e["chunk_id"]))
        for n in filter(self._humano, b.buscar(M.NOMBRE, "evidencias", list(por_id))):
            ultima = max(self._revision(por_id[i]) for i in n["evidencias"] if i in por_id)
            res.append(self._de_texto(n["id"], M.NOMBRE, n, ultima, n["texto"], None))
        return res

    def _citas_de(self, fragmento_id: str) -> list[Registro]:
        return self._por_fragmento.get(fragmento_id, [])

    def _de_cita(self, r: Registro) -> list[str]:
        if r["id"] not in self._palabras:
            self._palabras[r["id"]] = palabras(r["cita"])
        return self._palabras[r["id"]]

    def _iguales(self, texto: str) -> list[Registro]:
        """Las citas de versiones anteriores que dicen lo mismo."""
        if self._por_cita is None:
            self._por_cita = {}
            for e in self.citas:
                self._por_cita.setdefault(self._clave(e["cita"], e), []).append(e)
        return self._por_cita.get(self._clave(texto), [])

    def ultimas(self, texto: str) -> list[Registro]:
        """Esa misma cita, en la última versión anterior que la traía."""
        iguales = self._iguales(texto)
        ultima = max(map(self._revision, iguales), default=-1)
        return [r for r in iguales if self._revision(r) == ultima]

    def _clave(self, texto: str, r: Registro | None = None) -> object:
        return texto if self._literal else tuple(self._de_cita(r) if r is not None else palabras(texto))

    def _mismo_fragmento(self, huella: str | None) -> list[Registro]:
        return self._por_huella.get(huella, []) if huella else []

    def _trozos(self, r: Registro) -> set[str]:
        """Los de un fragmento (si se publicó sin sus huellas, los de sus citas) o los de una cita."""
        if "cita" in r:
            return set(trozos(self._de_cita(r)))
        guardado = self.b.nodo(M.TEXTO, r["id"])
        return set(guardado["trozos"]) if guardado else {t for e in self._citas_de(r["id"]) for t in trozos(self._de_cita(e))}

    def _propias_de(self, o: _Oculto) -> set[str]:
        """Las palabras que solo se leen en lo ocultado: ninguna cita más abierta las dice, sin contar las que dicen lo mismo."""
        suyas = _propias_en(self.b, o.etiqueta, {"id": o.id}, [e["cita"] for e in self._citas_de(o.id)]) \
            if o.etiqueta == M.FRAGMENTO else set(o.propias)
        ocultos = set(o.trozos)
        cortos = {t for t in ocultos if not t.startswith(f"{TROZO}:")}
        for nivel, ps, ts, sueltas in self._leido:
            if comparar_restriccion(nivel, o.nivel) == "menor" and not ts & ocultos and not (cortos and _contiene(ps, cortos)):
                suyas -= sueltas
        if o.chunk is not None:
            suyas -= _en_otros_fragmentos(self.b, o.nivel, self.b.nodo(M.FRAGMENTO, o.chunk), ocultos, self.fragmentos, self.citas)
        return suyas

    def _activos(self, o: _Oculto) -> tuple[str, ...]:
        """Los trozos que nadie ha soltado. Una persona que decide sobre una versión posterior suelta los que dice ESE texto,
        no los demás: lo que faltaba en él sigue oculto, lo haya abierto o lo haya confirmado (entonces manda su decisión). Lo
        que se ocultó en una cita lo sueltan sus citas; decidir sobre el fragmento entero no la nombra."""
        if o.etiqueta not in (M.FRAGMENTO, M.EVIDENCIA):
            return o.trozos                                  # el registro es el mismo en todas las versiones: se abre él

        def dice(r: Registro) -> set[str]:
            if "cita" in r:
                ps = self._de_cita(r)
                return {t for t in o.trozos if _contiene(ps, {t})}
            return set(o.trozos) & self._trozos(r)
        piezas: set[str] = set()
        partido: dict[int, list[set[str]]] = {}              # versión -> lo que suelta cada uno de sus fragmentos
        leidas: set[int] = set()                             # posiciones de sus palabras que alguien decidió, si es una cita
        for registros in ((self.citas,) if o.etiqueta == M.EVIDENCIA else (self.fragmentos, self.citas)):
            posteriores = [r for r in registros if self._revision(r) > o.revision]
            pendientes = [(self._revision(r), dice(r)) for r in posteriores
                          if o.id in [*(r.get("hereda_de") or []), *(r.get("cautela_de") or [])]]
            for r in posteriores:
                if o.id not in [*(r.get("decidido_de") or []), *(r.get("decidido_cautela") or [])]:
                    continue
                despues = [ts for rev, ts in pendientes if rev >= self._revision(r)]
                sueltos = dice(r).difference(*despues)
                piezas |= sueltos
                if "cita" not in r and sueltos:
                    partido.setdefault(self._revision(r), []).append(sueltos)
                elif not despues and (ps := tuple(self._de_cita(r) if "cita" in r else ())):
                    leidas |= {i + k for i in range(len(o.palabras) - len(ps) + 1) if o.palabras[i:i + len(ps)] == ps for k in range(len(ps))}
        activos = tuple(t for t in o.trozos if t not in piezas)
        if o.palabras and len(leidas) == len(o.palabras):
            return ()
        # Partido en los fragmentos de una versión y decididos todos, los trozos a caballo entre ellos ya no están en ninguno. Con
        # algo en medio serían más.
        return () if any(len(set(o.trozos).difference(*ps)) <= (TROZO - 1) * (len(ps) - 1) for ps in partido.values()) else activos

    def _responde(self, f: Registro, o: _Oculto) -> bool:
        """¿Pudo ser ese texto, ya decidido, el que sustituyó a lo oculto? No, si solo dice una parte de lo mismo."""
        corto = any(not t.startswith(f"{TROZO}:") for t in o.todos)
        return any(corto or t.startswith(f"{TROZO}:") for t in self._trozos(f) - o.todos)

    def _falta(self, o: _Oculto) -> bool:
        """No está entero y nadie ha dicho aún qué es ahora. Aunque reaparezca: mientras haya algo por decidir, sigue igual."""
        if o.chunk is None or o.revision >= self.revision:   # un nombre no tiene sitio: solo cuenta donde se lea
            return False

        def ultima(*campos: str, que=lambda f: True) -> int:
            return max((self._revision(f) for f in self.fragmentos if any(o.id in (f.get(c) or []) for c in campos) and que(f)), default=-1)
        por_decidir = ultima("cautela_de")
        decidido = ultima("decidido_de", "decidido_cautela", que=lambda f: self._responde(f, o))
        if por_decidir >= max(decidido, 0):
            return True
        return o.id not in self.enteros and decidido <= max(o.revision, ultima("hereda_de"))

    # ------------------------------------------------------------- dónde está en el texto nuevo
    def _indexar(self, version: Iterable[SourceChunk]) -> None:
        """Una corriente de palabras con todo el texto de la versión, en orden, y otra por cada región visual."""
        self._corrientes: dict[tuple[str, str] | None, list[tuple[str, int, int]]] = {None: []}
        self._rangos: dict[str, tuple[int, int]] = {}
        hasta = -1
        for ch in sorted(version, key=lambda c: (c.char_start, c.chunk_id)):
            self._rangos[ch.chunk_id] = ch.char_start, ch.char_end
            for region, texto in _partes(ch):
                ps = _palabras_en(texto)
                if region is not None:
                    self._corrientes[(ch.chunk_id, region)] = ps
                    continue
                nuevas = [(p, ch.char_start + i, ch.char_start + f) for p, i, f in ps if ch.char_start + i >= hasta]
                self._corrientes[None] += nuevas
                hasta = nuevas[-1][2] if nuevas else hasta
        self._inicios, self._finales = [i for _, i, _ in self._corrientes[None]], [f for _, _, f in self._corrientes[None]]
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

    # ------------------------------------------------------------- qué hay de nuevo
    def _trozos_leidos(self, nivel: N) -> set[str]:
        if nivel not in self._abiertos:
            self._abiertos[nivel] = {t for r in [*self.fragmentos, *self.citas] if r["estado"] != ANULADA and
                                     comparar_restriccion(N(r["nivel"]), nivel) == "menor" for t in self._trozos(r)}
        return self._abiertos[nivel]

    def _palabras_leidas(self, nivel: N) -> set[tuple[tuple[str, str] | None, int]]:
        """Las palabras del texto nuevo que ya estaban a la vista de quien no ve lo de ese nivel."""
        if nivel not in self._conocido:
            self._conocido[nivel] = {(clave, i + k) for t in self._trozos_leidos(nivel) for clave, i in self._donde(t) for k in range(int(t.split(":")[0]))}
        return self._conocido[nivel]

    def _trae_algo_nuevo(self, o: _Oculto, ch: SourceChunk) -> bool:
        desde, hasta = bisect_left(self._finales, ch.char_start + 1), bisect_left(self._inicios, ch.char_end)
        suyas = {(None, i) for i in range(desde, hasta)} | {
            (c, i) for r in ch.visual_regions for c in [(ch.chunk_id, r.region_id)] for i in range(len(self._corrientes.get(c, ())))}
        return not suyas or bool(suyas - self._palabras_leidas(o.nivel))       # sin texto con que saberlo, también

    # ------------------------------------------------------------- qué hereda cada pieza nueva
    def _anterior(self, iguales: list[Registro], declarado: N) -> tuple[Herencia, int]:
        """Lo que se sabe de ese mismo texto por la última versión que lo traía, y qué versión era si ya no hay nada más que
        preguntar: estaba a la vista, o alguien decidió expresamente sobre él."""
        h = Herencia()
        ultima = max(map(self._revision, iguales), default=-1)
        ultimos = [r for r in iguales if self._revision(r) == ultima]
        for r in ultimos:
            if r["nivel_humano"] and restringe(N(r["nivel"]), declarado):
                h.niveles.append(N(r["nivel"]))
                h.hereda_de |= {*(r.get("hereda_de") or []), *([] if heredado(r) else [r["id"]])}
                h.cautela_de |= {*(r.get("cautela_de") or [])}
        h.ya_visible = bool(ultimos) and not any(restringe(N(r["nivel"]), declarado) for r in ultimos)
        return h, ultima if h.ya_visible or (ultimos and all(map(self._humano, ultimos))) else -1

    def _retoca(self, o: _Oculto, dichas: Iterable[str]) -> bool:
        """¿Puede ser lo ocultado, retocado? Le basta una de sus palabras propias; a un nombre, dos tercios."""
        propias = self._propias.get(o.id, set())
        comunes = propias & set(dichas)
        return bool(comunes) and (o.etiqueta != M.NOMBRE or 3 * len(comunes) >= 2 * len(propias))

    def _heredar(self, iguales: list[Registro], declarado: N, dichas: Iterable[str], lo_dice: Callable[[_Oculto], bool],
                 es_nuevo: Callable[[_Oculto], bool] | None = None, ocultos: Iterable[_Oculto] | None = None) -> Herencia:
        """`es_nuevo`, solo para un fragmento: una cita no espera por sí misma, sino con el suyo."""
        dichas = set(dichas)
        h, desde = self._anterior(iguales, declarado)
        visto = h.ya_visible
        for o in self.ocultos if ocultos is None else ocultos:
            if o.revision <= desde or not restringe(o.nivel, declarado):
                continue
            literal = lo_dice(o)
            if literal or self._retoca(o, dichas):
                h.anadir(o, True)
                if es_nuevo is not None:
                    h.cautela_de |= set() if literal else {o.id}     # mientras no se decida, no se sabe qué es ahora
                    # Está entero aquí: es lo ocultado, sin más. Si solo es una parte, o quizá lo sea, que alguien lo mire.
                    h.con_aviso |= not (literal and o.id in self.enteros and o.etiqueta == M.FRAGMENTO)
            elif es_nuevo is not None and not visto and o.id in self._faltan and es_nuevo(o):
                h.anadir(o, False)
        h.ya_visible = visto and not h
        h.con_aviso |= bool(h.cautela_de)
        return h

    def fragmento(self, ch: SourceChunk, declarado: N) -> Herencia:
        iguales, regiones = self._mismo_fragmento(huella_de(ch)), [(ch.chunk_id, r.region_id) for r in ch.visual_regions]
        if not self.ocultos:
            return self._sin_ocultos(iguales, declarado)
        return self._heredar(
            iguales, declarado,
            _sueltas(p for _, t in _partes(ch) for p in palabras(t)),
            lambda o: self._toca(o, None, ch.char_start, ch.char_end) or any(self._toca(o, r, 0, 1 << 60) for r in regiones),
            lambda o: self._trae_algo_nuevo(o, ch))

    def _sin_ocultos(self, iguales: list[Registro], declarado: N) -> Herencia:
        return self._heredar(iguales, declarado, (), lambda o: False)

    def _en_cita(self, o: _Oculto, e: Evidence) -> bool:
        if e.region_id and (e.chunk_id, e.region_id) in self._corrientes:
            return self._toca(o, (e.chunk_id, e.region_id), 0, 1 << 60)
        if e.char_start is not None and e.char_end is not None:
            n = bisect_left(self._finales, e.char_start + 1)
            if n < len(self._finales) and self._corrientes[None][n][1] < e.char_end:
                return self._toca(o, None, e.char_start, e.char_end)
        return self._en_palabras(o, palabras(e.quote))       # sin el texto de la versión (un lote guardado)

    @staticmethod
    def _en_palabras(o: _Oculto, ps: list[str]) -> bool:
        return _contiene(ps, set(o.trozos)) or bool(ps) and any(
            list(o.palabras[i:i + len(ps)]) == ps for i in range(len(o.palabras) - len(ps) + 1))

    def cita(self, e: Evidence, declarado: N) -> Herencia:
        """Lo propio de la cita; de lo que restrinja a su fragmento entero responde el fragmento."""
        iguales = self._iguales(e.quote)
        if not self.ocultos:
            return self._sin_ocultos(iguales, declarado)
        return self._heredar(iguales, declarado, _sueltas(palabras(e.quote)), lambda o: self._en_cita(o, e))

    def afirmacion(self, cita: Evidence, nivel: N) -> Herencia:
        """Una afirmación nueva sacada del texto de otra que alguien ocultó, aunque la cita estuviera a la vista."""
        h = Herencia()
        for o in self.ocultos:
            if o.etiqueta == M.AFIRMACION and restringe(o.nivel, nivel) and self._en_cita(o, cita):
                h.anadir(o, True)
        return h

    def releida_afirmacion(self, afirmacion_id: str, cita: str, nivel: N) -> set[str]:
        """Las afirmaciones ocultas, de otras, que decía el texto de esa cita."""
        ps = palabras(cita)
        return {o.id for o in self.ocultos if o.etiqueta == M.AFIRMACION and not o.id.startswith(f"{afirmacion_id}@") and
                restringe(o.nivel, nivel) and self._en_palabras(o, ps)}

    # ------------------------------------------------------------- lo ya publicado, vuelto a leer (`recalculo`)
    def releido(self, etiqueta: str, r: Registro, declarado: N) -> Herencia:
        """Lo que heredaría hoy una pieza ya publicada de esta versión. De un fragmento solo hay huellas: ante la duda, más."""
        iguales = self._iguales(r["cita"]) if etiqueta == M.EVIDENCIA else self._mismo_fragmento(r.get("texto_huella"))
        if not self.ocultos:
            return self._sin_ocultos(iguales, declarado)
        if etiqueta == M.EVIDENCIA:
            ps = self._de_cita(r)
            return self._heredar(iguales, declarado, _sueltas(ps),
                                 lambda o: self._en_palabras(o, ps), None, [o for o in self.ocultos if o.id != r["id"]])
        guardado, suyos = self.b.nodo(M.TEXTO, r["id"]) or {}, self._trozos(r)
        dichas = {*(guardado.get("propias") or []), *(guardado.get("palabras") or []),
                  *_sueltas(p for e in self._citas_de(r["id"]) for p in self._de_cita(e))}
        return self._heredar(iguales, declarado, dichas,
                             lambda o: bool(set(o.trozos) & suyos), lambda o: not suyos or bool(suyos - self._trozos_leidos(o.nivel)),
                             [o for o in self.ocultos if o.revision < self.revision])


def huella_de_cita(documento_id: str, texto: str) -> str:
    """Para encontrar en un documento la misma cita, letra a letra, sin recorrerlo."""
    return M.huella("cita", documento_id, texto)


class SinOcultos(Seguimiento):
    """El mismo resultado cuando consta que en el documento no hay nada oculto (`DOCUMENTO.con_oculto`). Entonces una pieza nueva no
    hereda nada: solo se mira si ese texto exacto ya estaba a la vista, y para eso basta con buscarlo por su huella."""

    def __init__(self, b: Borrador, documento_id: str, revision: int) -> None:
        self.b, self.documento_id, self.revision = b, documento_id, revision
        self.ocultos, self._literal = [], True
        self._huellas: dict[str, str | None] = {}            # fragmento -> la de su texto, para no trocearlo dos veces

    def precargar(self, fragmentos: Iterable[SourceChunk], citas: Iterable[Evidence]) -> None:
        self._huellas |= {c.chunk_id: huella_de(c) for c in fragmentos}
        self.b.buscar(M.FRAGMENTO, "texto_huella", [h for h in self._huellas.values() if h])
        iguales = self.b.buscar(M.EVIDENCIA, "cita_huella", [huella_de_cita(self.documento_id, e.quote) for e in citas])
        self.b.precargar(M.FRAGMENTO, {e["chunk_id"] for e in iguales})

    def fragmento(self, ch: SourceChunk, declarado: N) -> Herencia:
        huella = self._huellas[ch.chunk_id] if ch.chunk_id in self._huellas else huella_de(ch)
        return self._sin_ocultos(self._mismo_fragmento(huella), declarado)

    def _revision(self, r: Registro) -> int:
        return (self.b.nodo(M.FRAGMENTO, r.get("chunk_id") or r["id"]) or {}).get("revision_documento") or 0

    def _anteriores(self, rs: Iterable[Registro]) -> list[Registro]:
        return [r for r in rs if r["document_id"] == self.documento_id and self._revision(r) < self.revision]

    def _iguales(self, texto: str) -> list[Registro]:
        return self._anteriores(self.b.buscar(M.EVIDENCIA, "cita_huella", [huella_de_cita(self.documento_id, texto)]))

    def _mismo_fragmento(self, huella: str | None) -> list[Registro]:
        return self._anteriores(self.b.buscar(M.FRAGMENTO, "texto_huella", [huella])) if huella else []
