"""Interfaz del juez de equivalencia semántica (DP-16, PLAN_DE_PRUEBAS §5.1).

El comparador resuelve por regla lo que puede. Lo que la regla no resuelve
(un predicado fuera de los equivalentes, un tipo fuera de los grupos, un valor
con otra redacción…) se consulta a un juez. Aquí solo está la INTERFAZ: no se
implementa con ningún modelo concreto (eso requiere autorización). Reglas:

- El juez no puede ser el modelo del motor evaluado (`comprobar_independencia`).
- Todo veredicto queda registrado en el informe (`RegistroJuez`).
- Sin juez, el caso queda «pendiente de juez» y NO cuenta como coincidencia.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Iterable, Literal, Mapping, Protocol, runtime_checkable

from .normalizacion import norm

TipoConsulta = Literal["predicado", "tipo", "atributo", "valor", "entidad", "evento", "soporte", "vigencia", "calificador"]


@dataclass(frozen=True)
class ConsultaJuez:
    tipo: TipoConsulta
    prediccion: str
    gold: str
    boveda: str
    ref_prediccion: str = ""
    ref_gold: str = ""
    contexto: str | None = None


@dataclass(frozen=True)
class VeredictoJuez:
    equivalente: bool | None  # None = el juez no decide
    juez_id: str
    motivo: str = ""


@runtime_checkable
class JuezEquivalencia(Protocol):
    juez_id: str
    #: Modelo que usa el juez (None si es una persona o un registro de decisiones).
    modelo: str | None

    def decidir(self, consulta: ConsultaJuez) -> VeredictoJuez: ...


class JuezNoIndependiente(ValueError):
    """El juez coincide con un modelo del motor evaluado."""


class JuezNulo:
    """Sin juez: nada se decide; todo queda pendiente."""

    juez_id = "sin-juez"
    modelo = None

    def decidir(self, consulta: ConsultaJuez) -> VeredictoJuez:
        return VeredictoJuez(None, self.juez_id, "sin juez configurado")


class JuezRegistrado:
    """Decisiones ya tomadas (p. ej. por una persona en la adjudicación), por
    (tipo, predicción, gold) normalizados. Lo no registrado queda sin decidir."""

    modelo = None

    def __init__(self, decisiones: Mapping[tuple[str, str, str], bool], juez_id: str = "registro") -> None:
        self.juez_id = juez_id
        self._d = {(t, norm(p), norm(g)): v for (t, p, g), v in decisiones.items()}

    def decidir(self, consulta: ConsultaJuez) -> VeredictoJuez:
        v = self._d.get((consulta.tipo, norm(consulta.prediccion), norm(consulta.gold)))
        return VeredictoJuez(v, self.juez_id, "decisión registrada" if v is not None else "no registrada")


def comprobar_independencia(juez: JuezEquivalencia, modelos_motor: Iterable[str]) -> None:
    """Rechaza un juez cuyo modelo es (o contiene el nombre de) un modelo del motor."""
    if not juez.modelo:
        return
    mj = norm(juez.modelo)
    for m in modelos_motor:
        mm = norm(m)
        if mm and (mm in mj or mj in mm):
            raise JuezNoIndependiente(f"el juez usa '{juez.modelo}', que es un modelo del motor evaluado ('{m}')")


@dataclass
class RegistroJuez:
    """Envoltorio que consulta al juez una vez por caso y guarda cada veredicto."""

    juez: JuezEquivalencia
    veredictos: list[dict] = field(default_factory=list)
    _cache: dict = field(default_factory=dict)

    def equivalente(self, consulta: ConsultaJuez) -> bool:
        clave = (consulta.tipo, norm(consulta.prediccion), norm(consulta.gold), consulta.boveda)
        if clave not in self._cache:
            v = self.juez.decidir(consulta)
            self._cache[clave] = v
            self.veredictos.append({**asdict(consulta), "equivalente": v.equivalente,
                                    "juez_id": v.juez_id, "motivo": v.motivo})
        return self._cache[clave].equivalente is True

    def pendientes(self) -> list[dict]:
        return [v for v in self.veredictos if v["equivalente"] is None]
