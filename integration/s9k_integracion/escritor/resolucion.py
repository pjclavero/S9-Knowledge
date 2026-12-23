"""Resolución única de la reingesta: de la identidad CON QUE SE INGIRIÓ algo al registro que hoy lo representa.

Una fusión, una separación, una edición o una migración cambian el titular, el sujeto o la clave de lo
publicado, pero no lo que dice la fuente: volverá a llegar con los ids y las claves de entonces. Regla
única: todo se busca primero por su identidad de ingesta (los ids del lote, sin resolver fusiones) y solo
después por la actual.

- Nombres, descripciones, eventos y participaciones: guardan los ids de ingesta (casi todos, en su propio
  id) y no cambian nunca; `titular_id`, `entidad_id`… son la proyección actual.
- Afirmaciones: `clave_logica` es la clave actual y cada clave anterior queda en `S9KClaveHistorica`,
  que lleva a su registro. `sustituida` = una persona cambió ese contenido: ni reaparece ni lo sostiene.

Nada se borra: lo que creó una corrección deshecha queda `anulada`, que aquí equivale a no publicado.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable
from typing import Any

from s9k_contrato import VERSION_CLAVE_LOGICA
from s9k_contrato.comun import ElementoRef
from s9k_contrato.conocimiento import Claim
from s9k_contrato.web import ids_referidos

from . import modelo as M
from .estado import Borrador, Registro

ANULADA = "anulada"


def publicado(b: Borrador, etiqueta: str, ident: str | None) -> Registro | None:
    r = b.nodo(etiqueta, ident)
    return None if r is None or r.get("estado") == ANULADA else r


# ----------------------------------------------------------------- nombres, descripciones y eventos
def id_elemento(clase: str, ref: ElementoRef, ambito_id: str) -> str:
    """Id de un nombre o una descripción. `ref.id` es la entidad con que se ingirió."""
    return M.huella(clase, f"{ref.tipo.value}|{ref.id}|{ref.subclave or ''}", ambito_id)


def nombre(b: Borrador, ref: ElementoRef, titular: str, ambito_id: str) -> Registro | None:
    """Por su ingesta o, si no, el mismo texto que ya nombra hoy a esa entidad en ese ámbito."""
    r = publicado(b, M.NOMBRE, id_elemento("nombre", ref, ambito_id))
    if r is not None:
        return r
    fin = f"|{ref.subclave}"
    return next((n for n in b.buscar(M.NOMBRE, "titular_id", [titular])
                 if n["ambito_id"] == ambito_id and n["estado"] != ANULADA
                 and n["elemento_clave"].startswith(f"{ref.tipo.value}|") and n["elemento_clave"].endswith(fin)), None)


def descripcion(b: Borrador, ref: ElementoRef, ambito_id: str) -> Registro | None:
    return publicado(b, M.DESCRIPCION, id_elemento("descripcion", ref, ambito_id))


def evento(b: Borrador, event_id: str, entidad_actual: str) -> Registro | None:
    r = publicado(b, M.EVENTO, event_id)
    if r is not None:
        return r
    return next((e for e in b.buscar(M.EVENTO, "entidad_id", [entidad_actual])
                 if not e.get("detalle_de") and e["estado"] != ANULADA), None)


def participacion(b: Borrador, evento_id: str, de_ingesta: str, rol: str, afirmacion_id: str) -> Registro | None:
    """Solo por la entidad con que se ingirió: si la fuente nombra a otra que hoy es la misma, es otro registro (al
    deshacer la fusión cada uno vuelve a lo suyo) y `participantes_para` los junta. La afirmación, la vigente."""
    iguales = [p for p in b.buscar(M.PARTICIPACION, "evento_id", [evento_id]) if p["rol_codigo"] == rol and
               afirmacion_id in (p["afirmacion_id"], seguir(b, b.nodo(M.AFIRMACION, p["afirmacion_id"]))["id"])]  # type: ignore[arg-type]
    return next((p for p in iguales if p["entidad_ingesta"] == de_ingesta), None)


def contradiccion(b: Borrador, clase: str, afirmaciones: list[str]) -> Registro | None:
    """La misma contradicción aunque alguna de sus afirmaciones se haya unido después a otra."""
    def actuales(r: Registro) -> set[str]:
        return {seguir(b, b.nodo(M.AFIRMACION, i))["id"] for i in r["afirmaciones"]}      # type: ignore[arg-type]
    return next((r for r in b.buscar(M.CONTRADICCION, "afirmaciones", con_unidas(b, afirmaciones))
                 if r["clase"] == clase and actuales(r) == set(afirmaciones)), None)


def con_unidas(b: Borrador, afirmaciones: Iterable[str]) -> list[str]:
    """Esas afirmaciones y todas las que se unieron a ellas."""
    todas = nuevas = set(afirmaciones)
    while nuevas:
        nuevas = {r["id"] for r in b.buscar(M.AFIRMACION, "unida_a", nuevas)} - todas
        todas = todas | nuevas
    return sorted(todas)


# ----------------------------------------------------------------- afirmaciones
@dataclass(frozen=True)
class Hallazgo:
    ingesta: Registro                                        # el que se publicó con esa clave
    vigente: Registro                                        # el que lo representa hoy (tras las uniones)
    sustituida: bool = False


def seguir(b: Borrador, r: Registro) -> Registro:
    while r["estado"] == "unida":
        r = b.nodo(M.AFIRMACION, r["unida_a"])                # type: ignore[assignment]
    return r


def afirmacion(b: Borrador, *claves: str) -> Hallazgo | None:
    """Claves de la más antigua (la de ingesta) a la actual."""
    for clave in dict.fromkeys(claves):
        actual = b.buscar(M.AFIRMACION, "clave_logica", [clave])
        if actual:
            return Hallazgo(actual[0], actual[0])
        h = b.nodo(M.CLAVE_HISTORICA, clave)
        if h is not None and h["estado"] == "vigente":
            r = b.nodo(M.AFIRMACION, h["registro_id"])
            return Hallazgo(r, seguir(b, r), h["sustituida"])  # type: ignore[arg-type]
    return None


def referidos_de(c: Claim) -> list[str]:
    """Todo id del que depende mostrar una afirmación (regla única del contrato)."""
    extra = ids_referidos(c.attribution, c.qualifiers, c.valid_time, c.vigencia, object_value=c.object_value)
    return sorted({c.subject_id, *([c.object_entity_id] if c.object_entity_id else []), *extra})


def recordar(b: Borrador, clave: str, registro_id: str, contenido: str, ambito_id: str, revision: int, *,
             sustituida: bool = False) -> None:
    """La clave deja de ser (o nunca fue) la actual del registro, pero la ingesta puede volver a traerla."""
    ya = b.nodo(M.CLAVE_HISTORICA, clave)
    props: dict[str, Any] = dict(
        registro_id=registro_id, contenido=contenido, referidos=referidos_de(Claim.model_validate_json(contenido)),
        ambito_id=ambito_id, sustituida=sustituida, estado="vigente", clave_logica_version=VERSION_CLAVE_LOGICA)
    if ya is None:
        b.crear(M.CLAVE_HISTORICA, clave, revision=revision, **props)
    elif ya["estado"] != "vigente":
        b.cambiar(M.CLAVE_HISTORICA, clave, revision=revision, **props)
    elif not ya["sustituida"]:                               # lo que decidió una persona no se pierde
        b.cambiar(M.CLAVE_HISTORICA, clave, registro_id=registro_id, sustituida=sustituida)
