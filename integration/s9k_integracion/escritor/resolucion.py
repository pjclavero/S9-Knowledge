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
from typing import Any, Iterable

from s9k_contrato import VERSION_CLAVE_LOGICA
from s9k_contrato.comun import ElementoRef
from s9k_contrato.conocimiento import Claim, KnowledgeBatch
from s9k_contrato.ids import derive_id, prefijo_de
from s9k_contrato.web import ids_referidos

from . import modelo as M
from .estado import Borrador, Registro

ANULADA = "anulada"
#: Estado de un documento, sus fragmentos y sus citas cuando una persona confirma que la fuente se fue (`fuentes`).
RETIRADA = "retirada"
#: Motivo de lo que se retiró de un ámbito porque su documento pasó a otro.
RECLASIFICADO = "documento_reclasificado"


def sustituir_ids(valor: Any, mapa: dict[str, str]) -> Any:
    """Copia de un JSON con los ids sustituidos (solo cadenas idénticas a un id del mapa)."""
    if isinstance(valor, dict):
        return {k: sustituir_ids(v, mapa) for k, v in valor.items()}
    if isinstance(valor, list):
        return [sustituir_ids(v, mapa) for v in valor]
    return mapa.get(valor, valor) if isinstance(valor, str) else valor


def publicado(b: Borrador, etiqueta: str, ident: str | None) -> Registro | None:
    r = b.nodo(etiqueta, ident)
    return None if r is None or r.get("estado") == ANULADA else r


# ----------------------------------------------------------------- documentos que cambiaron de ámbito
def id_reclasificado(vault_id: str, ident: str, destino: str) -> str:
    return derive_id(prefijo_de(ident), vault_id, "reclasificado", destino, ident)


def traducir(b: Borrador, lote: KnowledgeBatch, cadena: list[str], *, creando: bool = False) -> tuple[KnowledgeBatch, dict[str, str]]:
    """El lote con los ids que tiene en SU ámbito lo que se reclasificó. Una entidad que el ámbito no puede ver, o que se
    retiró con su documento, tiene allí otro id; igual lo que el lote trae con un id ya usado en otro ámbito. Fuera de
    una reclasificación (`creando`) solo se traducen entidades que ya tienen ese otro id: lo ajeno se sigue rechazando."""
    destino, mapa = cadena[-1], {}
    entidades = {*(e.entity_id for e in lote.entities), *lote.referenced_entity_ids}
    b.precargar(M.ENTIDAD, entidades)
    for i in sorted(entidades):
        r = b.nodo(M.ENTIDAD, i)
        while r is not None and r["estado"] == "fusionada":
            r = b.nodo(M.ENTIDAD, r["fusionada_en"])
        if r is None or (r["ambito_id"] in cadena and r["estado"] != ANULADA):
            continue
        otro = id_reclasificado(b.vault_id, i, destino)
        if creando or publicado(b, M.ENTIDAD, otro) is not None:
            mapa[i] = otro
    for etiqueta, ids in ((M.AFIRMACION, [c.claim_id for c in lote.claims]),
                          (M.EQUIVALENCIA, [o.op_id for o in lote.identity_operations])):
        b.precargar(etiqueta, ids)
        for i in ids:
            r = b.nodo(etiqueta, i)
            if r is not None and (r["ambito_id"] != destino or r.get("motivo_estado") == RECLASIFICADO):
                mapa[i] = id_reclasificado(b.vault_id, i, destino)
    if not mapa:
        return lote, {}
    return type(lote).model_validate(sustituir_ids(lote.model_dump(mode="json"), mapa)), mapa


# ----------------------------------------------------------------- nombres, descripciones y eventos
def id_elemento(clase: str, ref: ElementoRef, ambito_id: str, texto: str | None = None) -> str:
    """Id de un nombre o una descripción. `ref.id` es la entidad con que se ingirió; `texto`, el de la descripción."""
    return M.huella(clase, f"{ref.tipo.value}|{ref.id}|{ref.subclave or ''}", ambito_id, *([] if texto is None else [texto]))


def nombre(b: Borrador, ref: ElementoRef, titular: str, ambito_id: str) -> Registro | None:
    """Por su ingesta o, si no, el mismo texto que ya nombra hoy a esa entidad en ese ámbito."""
    r = publicado(b, M.NOMBRE, id_elemento("nombre", ref, ambito_id))
    if r is not None:
        return r
    fin = f"|{ref.subclave}"
    return next((n for n in b.buscar(M.NOMBRE, "titular_id", [titular])
                 if n["ambito_id"] == ambito_id and n["estado"] != ANULADA
                 and n["elemento_clave"].startswith(f"{ref.tipo.value}|") and n["elemento_clave"].endswith(fin)), None)


def descripcion(b: Borrador, ref: ElementoRef, titular: str, ambito_id: str, texto: str, citas: Iterable[str]) -> Registro | None:
    """La misma frase con las mismas citas, aunque una persona les haya cambiado después el nivel; si no la hay, con el mismo nivel."""
    r = publicado(b, M.DESCRIPCION, id_elemento("descripcion", ref, ambito_id, texto))
    if r is not None and set(citas) <= set(r.get("evidencias") or []):
        return r
    de_ella = f"{ref.tipo.value}|{ref.id}|"
    return next((x for x in sorted(b.buscar(M.DESCRIPCION, "titular_id", [titular]), key=lambda x: x["id"])
                 if x["elemento_clave"].startswith(de_ella) and (x["ambito_id"], x["texto"]) == (ambito_id, texto)
                 and set(citas) <= set(x.get("evidencias") or []) and x["estado"] != ANULADA), r)


def evento(b: Borrador, event_id: str) -> Registro | None:
    """El de la entidad que nombra la fuente, aunque hoy sea parte de otra que también tiene el suyo: así queda igual que si la fuente
    hubiera llegado antes de fundirlas, y al deshacerlo cada una vuelve con lo que se dijo de ella."""
    return publicado(b, M.EVENTO, event_id)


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
    """Claves de la más antigua (la de ingesta) a la actual. Lo que una clave FUE manda sobre lo que hoy la tiene: tras
    corregir una afirmación, una fusión puede dar su clave antigua a otra, y su fuente no debe acabar sosteniéndola."""
    for clave in dict.fromkeys(claves):
        h = b.nodo(M.CLAVE_HISTORICA, clave)
        if h is not None and h["estado"] == "vigente":
            r = b.nodo(M.AFIRMACION, h["registro_id"])
            return Hallazgo(r, seguir(b, r), h["sustituida"])  # type: ignore[arg-type]
        actual = b.buscar(M.AFIRMACION, "clave_logica", [clave])
        if actual:
            return Hallazgo(actual[0], actual[0])
    return None


def referidos_de(c: Claim) -> list[str]:
    """Todo id del que depende mostrar una afirmación (regla única del contrato)."""
    extra = ids_referidos(c.attribution, c.qualifiers, c.valid_time, c.vigencia, object_value=c.object_value)
    return sorted({c.subject_id, *([c.object_entity_id] if c.object_entity_id else []), *extra})


def nota_de(b: Borrador, citas: Iterable[tuple[str, str]]) -> list[str] | None:
    """Los documentos de esas citas (documento, fragmento) que son notas personales. Lo son los fragmentos que NACIERON con el nivel
    de quien las escribe; no lo que una persona cierra después hasta ese nivel, ni deja de serlo la nota que alguien abre."""
    return sorted({d for d, f in citas if (b.nodo(M.FRAGMENTO, f) or {}).get("personal")}) or None


def recordar(b: Borrador, clave: str, registro_id: str, contenido: str, ambito_id: str, revision: int, *,
             sustituida: bool = False, nota: list[str] | None = None) -> None:
    """La clave deja de ser (o nunca fue) la actual del registro, pero la ingesta puede volver a traerla."""
    ya = b.nodo(M.CLAVE_HISTORICA, clave)
    props: dict[str, Any] = dict(
        registro_id=registro_id, contenido=contenido, referidos=referidos_de(Claim.model_validate_json(contenido)),
        ambito_id=ambito_id, sustituida=sustituida, estado="vigente", clave_logica_version=VERSION_CLAVE_LOGICA,
        nota_de=nota)
    if ya is None:
        b.crear(M.CLAVE_HISTORICA, clave, revision=revision, **props)
    elif ya["estado"] != "vigente":
        b.cambiar(M.CLAVE_HISTORICA, clave, revision=revision, **props)
    elif not ya["sustituida"]:                               # lo que decidió una persona no se pierde
        b.cambiar(M.CLAVE_HISTORICA, clave, registro_id=registro_id, sustituida=sustituida)
