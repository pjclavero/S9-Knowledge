"""Estado publicado que lee la planificación, borrador con los cambios y plan resultante.

La planificación solo depende de `LecturaEstado` (lecturas en bloque): con el mismo
estado y las mismas entradas produce el mismo plan. No conoce Neo4j.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Protocol, Sequence

from .modelo import AVISO, BOVEDA, BUSQUEDAS, CORRECCION, MIGRACION, REFERENCIAS, REVOCACION, SOLO_SE_ANADEN, UNICAS

Registro = dict[str, Any]
SOLO_POR_ORDEN = frozenset({CORRECCION, MIGRACION, REVOCACION})     # los deja una orden, nunca un lote que solo añade
NO_SE_PUBLICAN = frozenset({AVISO, BOVEDA})                  # cambiarlos no cambia lo que ve nadie que juegue


class LecturaEstado(Protocol):
    """Lectura del estado publicado de UNA bóveda."""

    vault_id: str

    def leer(self, etiqueta: str, ids: Sequence[str]) -> list[Registro]: ...

    def buscar(self, etiqueta: str, campo: str, valores: Sequence[str]) -> list[Registro]: ...

    def listar(self, etiqueta: str) -> list[Registro]:
        """Todos los registros de una etiqueta. Para quien proyecta la bóveda entera (B07) dentro de `leer_con` y
        para la reclasificación de un documento; publicar un lote no la usa."""
        ...


@dataclass(frozen=True)
class Enlace:
    tipo: str
    de_etiqueta: str
    de: str
    a_etiqueta: str
    a: str


@dataclass
class Plan:
    """Operaciones de una transacción. `antes` permite deshacer una corrección."""

    vault_id: str
    crear: dict[str, list[Registro]] = field(default_factory=dict)
    cambiar: dict[str, list[tuple[str, Registro]]] = field(default_factory=dict)   # (id, propiedades; None = quitar)
    antes: dict[str, dict[str, Registro]] = field(default_factory=dict)
    enlazar: list[Enlace] = field(default_factory=list)
    desenlazar: list[Enlace] = field(default_factory=list)

    @property
    def vacio(self) -> bool:
        return not self.crear and not self.cambiar

    @property
    def solo_anade(self) -> bool:
        """¿Todo lo que ya se veía sigue igual? Lo contrario ante la duda: solo vale nacer, ganar respaldo o avisar."""
        def solo_suma(etiqueta: str, i: str, props: Registro) -> bool:
            antes = self.antes[etiqueta][i]
            return all((k in ("evidencias", "tipo_apoyos") and set(antes.get(k) or []) <= set(v or [])) or (k == "confirmado" and v)
                       for k, v in props.items())
        return (not self.desenlazar and not SOLO_POR_ORDEN & set(self.crear)
                and not any(r.get("hereda_de") or r.get("cautela_de") for rs in self.crear.values() for r in rs)
                and all(solo_suma(e, i, p) for e, rs in self.cambiar.items() if e not in NO_SE_PUBLICAN for i, p in rs))


def _limpio(props: Mapping[str, Any]) -> Registro:
    """Neo4j no guarda nulos: una propiedad nula es una propiedad ausente."""
    return {k: v for k, v in props.items() if v is not None}


def _enlaces(etiqueta: str, r: Registro) -> set[Enlace]:
    res: set[Enlace] = set()
    for campo, (tipo, destino) in REFERENCIAS.get(etiqueta, {}).items():
        v = r.get(campo)
        for x in (v if isinstance(v, list) else [v] if v else []):
            res.add(Enlace(tipo, etiqueta, r["id"], destino, x))
    return res


class Borrador:
    """Estado publicado más los cambios aún no ejecutados (se lee lo que ya se ha planificado).

    Vale para UNA transacción: lo publicado no cambia mientras dura (al escribir, la bóveda está bloqueada), así que
    cada cosa se pide al almacén una sola vez. Con Neo4j cada petición es un viaje de red."""

    def __init__(self, lectura: LecturaEstado) -> None:
        self._lectura = lectura
        self.vault_id = lectura.vault_id
        self._base: dict[tuple[str, str], Registro | None] = {}
        self._actual: dict[tuple[str, str], Registro] = {}
        self._ids: dict[str, set[str]] = defaultdict(set)    # etiqueta -> los que existen, publicados o planificados
        self._pedidos: set[tuple[str, str, str]] = set()     # (etiqueta, campo, valor) ya buscados
        self._completas: set[str] = set()                    # etiquetas ya leídas enteras

    def publicado(self) -> "Borrador":
        """Lo mismo, sin los cambios de este."""
        return Borrador(self._lectura)

    # ------------------------------------------------------------- lectura
    def _anotar(self, etiqueta: str, r: Mapping[str, Any]) -> None:
        r = _limpio(r)
        if r.get("vault_id") != self.vault_id:
            raise ValueError(f"AISLAMIENTO_BOVEDA: el almacén devolvió un registro de otra bóveda: {r.get('id')}")
        if self._base.setdefault((etiqueta, r["id"]), r) is not None:
            self._ids[etiqueta].add(r["id"])

    def precargar(self, etiqueta: str, ids: Iterable[str]) -> None:
        faltan = sorted({i for i in ids if (etiqueta, i) not in self._base})
        if not faltan:
            return
        for r in self._lectura.leer(etiqueta, faltan) if etiqueta not in self._completas else ():
            self._anotar(etiqueta, r)
        for i in faltan:
            self._base.setdefault((etiqueta, i), None)

    def nodo(self, etiqueta: str, ident: str | None) -> Registro | None:
        if ident is None:
            return None
        if (etiqueta, ident) in self._actual:
            return self._actual[(etiqueta, ident)]
        self.precargar(etiqueta, [ident])
        return self._base[(etiqueta, ident)]

    def buscar(self, etiqueta: str, campo: str, valores: Iterable[str]) -> list[Registro]:
        es_lista = BUSQUEDAS[etiqueta][campo]
        buscados = sorted(set(valores))
        if not buscados:
            return []
        nuevos = [v for v in buscados if (etiqueta, campo, v) not in self._pedidos] if etiqueta not in self._completas else []
        if nuevos:
            for r in self._lectura.buscar(etiqueta, campo, nuevos):
                self._anotar(etiqueta, r)
            self._pedidos.update((etiqueta, campo, v) for v in nuevos)
        conjunto = set(buscados)
        res = []
        for i in sorted(self._ids[etiqueta]):
            r = self.nodo(etiqueta, i)
            v = r.get(campo)                                           # type: ignore[union-attr]
            if (set(v or []) & conjunto) if es_lista else (v in conjunto):
                res.append(r)
        return res                                                     # type: ignore[return-value]

    # ------------------------------------------------------------- cambios
    def crear(self, etiqueta: str, ident: str, **props: Any) -> Registro:
        if self.nodo(etiqueta, ident) is not None:
            raise ValueError(f"{etiqueta} {ident} ya existe")
        r = _limpio({"id": ident, "vault_id": self.vault_id, **props})
        self._actual[(etiqueta, ident)] = r
        self._ids[etiqueta].add(ident)
        return r

    def cambiar(self, etiqueta: str, ident: str, **props: Any) -> Registro:
        previo = self.nodo(etiqueta, ident)
        if previo is None:
            raise ValueError(f"{etiqueta} {ident} no existe")
        nuevo = _limpio({**previo, **props})
        if nuevo == previo:
            return previo
        if etiqueta in SOLO_SE_ANADEN:
            raise ValueError(f"{etiqueta} solo se añade: el historial no se modifica")
        self._actual[(etiqueta, ident)] = nuevo
        return nuevo

    def listar(self, etiqueta: str) -> list[Registro]:
        if etiqueta not in self._completas:
            for r in self._lectura.listar(etiqueta):
                self._anotar(etiqueta, r)
            self._completas.add(etiqueta)
        return [self.nodo(etiqueta, i) for i in sorted(self._ids[etiqueta])]        # type: ignore[misc]

    # ------------------------------------------------------------- resultado
    def unicidad_violada(self) -> str | None:
        """Id de un registro cambiado cuya clave única ya tiene otro, si lo hay."""
        for (etiqueta, ident), r in list(self._actual.items()):
            for campos in UNICAS.get(etiqueta, ()):
                if all(c in r for c in campos) and any(
                        o["id"] != ident and all(o.get(c) == r[c] for c in campos)
                        for o in self.buscar(etiqueta, campos[0], [r[campos[0]]])):
                    return ident
        return None

    def plan(self) -> Plan:
        p = Plan(self.vault_id)
        for (etiqueta, ident), r in self._actual.items():
            base = self._base.get((etiqueta, ident))
            nuevos, viejos = _enlaces(etiqueta, r), set()
            if base is None:
                p.crear.setdefault(etiqueta, []).append(r)
            else:
                claves = [k for k in sorted(set(base) | set(r)) if base.get(k) != r.get(k)]
                if not claves:
                    continue
                p.cambiar.setdefault(etiqueta, []).append((ident, {k: r.get(k) for k in claves}))
                p.antes.setdefault(etiqueta, {})[ident] = {k: base.get(k) for k in claves}
                viejos = _enlaces(etiqueta, base)
            orden = (lambda e: (e.tipo, e.de, e.a))
            p.enlazar += sorted(nuevos - viejos, key=orden)
            p.desenlazar += sorted(viejos - nuevos, key=orden)
        return p
