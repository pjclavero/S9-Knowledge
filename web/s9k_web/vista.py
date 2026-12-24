"""Desde qué vista se da una orden. Mirando como otro, con un personaje o con un acceso excepcional, solo se lee: tampoco vale lo que
quien mira puede por sí mismo. No depende de que quien llama se acuerde: cada método público de una clase que da órdenes DECLARA de cuáles
es, y sin declararlo el módulo no se importa.

- `de_una_boveda`: exige `en(seleccion)`, y que esa vista admita órdenes;
- `de_lo_excepcional`: igual, pero también desde dentro de un acceso excepcional, y ahí solo sobre los propios (lo impone el método);
- `del_sistema`: de quien administra el sistema, de ninguna bóveda;
- `de_la_cuenta`: lo que cada persona hace con la suya;
- `interna`: para los demás servicios del servidor, que son quienes autorizan; no cambia nada."""
from __future__ import annotations

import copy
import functools
from typing import Any, Callable, TypeVar

from .acceso import Seleccion
from .errores import PeticionInvalida, SinSeleccion, SoloLectura

F = TypeVar("F", bound=Callable[..., Any])
C = TypeVar("C", bound=type)
D = TypeVar("D", bound="DesdeUnaVista")


class DesdeUnaVista:
    _vista: Seleccion | None = None

    def en(self: D, seleccion: Seleccion) -> D:
        """Las mismas órdenes, dadas desde esa vista. `seleccion`: la que se abrió (`Consultas.seleccion`), nunca otra: es lo único que dice si
        quien ordena está mirando como otro. Desde el panel del sistema, sin ninguna bóveda abierta, `Seleccion()`."""
        if not isinstance(seleccion, Seleccion):
            raise PeticionInvalida
        seleccion.comprobar_forma()
        otra = copy.copy(self)
        otra._vista = seleccion
        return otra


def _exige_vista(f: F, clase: str, *, desde_lo_excepcional: bool) -> F:
    """Se niega antes de mirar nada, tampoco los argumentos."""
    @functools.wraps(f)
    def orden(self: DesdeUnaVista, *args: Any, **kw: Any) -> Any:
        if self._vista is None:
            raise SinSeleccion
        if self._vista.ver_como is not None:
            raise SoloLectura
        if self._vista.personaje_id is not None:
            raise SoloLectura
        if self._vista.excepcional is not False and not desde_lo_excepcional:
            raise SoloLectura
        return f(self, *args, **kw)
    return _declarada(orden, clase)                           # type: ignore[arg-type, return-value]


def _declarada(f: F, clase: str) -> F:
    f.vista = clase                                           # type: ignore[attr-defined]
    return f


def de_una_boveda(f: F) -> F:
    return _exige_vista(f, "boveda", desde_lo_excepcional=False)


def de_lo_excepcional(f: F) -> F:
    return _exige_vista(f, "excepcional", desde_lo_excepcional=True)


def del_sistema(f: F) -> F:
    return _declarada(f, "sistema")


def de_la_cuenta(f: F) -> F:
    return _declarada(f, "cuenta")


def interna(f: F) -> F:
    return _declarada(f, "interna")


def declaradas(cls: type) -> dict[str, str | None]:
    """De qué es cada método público."""
    return {n: getattr(getattr(f, "__func__", f), "vista", None) for n, f in vars(cls).items() if not n.startswith("_")}


def todas_declaradas(cls: C) -> C:
    if faltan := [n for n, clase in declaradas(cls).items() if clase is None]:
        raise TypeError(f"sin declarar de qué son: {faltan}")
    return cls
