"""Migración de claves lógicas (PROPUESTA §4.3): cuando cambia la fórmula (`VERSION_CLAVE_LOGICA`).

Solo toca lo persistido con otra versión. Los apoyos de cada afirmación se agrupan por su clave nueva:

- 1:1: se reescribe la clave;
- separación: el id queda en el grupo del apoyo registrado antes; cada otro grupo recibe un id nuevo
  determinista y `separada_de`, con el nivel y el estado de la original y una réplica de sus
  concesiones efectivas (nunca más);
- unión: `identidad.unir`, la misma regla de las fusiones, que no amplía nada.

Aquí solo se planifica y se verifica. `EscritorCanonico.migrar_claves` simula por defecto y, para
ejecutar, exige la huella de la simulación: si el resultado ya no es el simulado, no se escribe.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from pydantic import ValidationError

from s9k_contrato import VERSION_CLAVE_LOGICA
from s9k_contrato.comun import ElementoRef, NivelVisibilidad as N, TipoElemento as T
from s9k_contrato.conocimiento import Claim
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Concesion, OrigenClasificacion, concesion_id

from . import modelo as M, resolucion
from .contexto import Contexto, NoAplicable
from .estado import Registro
from .identidad import enlazar_precision, orden_apoyo, props_afirmacion, unir
from .lectura import efectivas
from .niveles import asentar, los_que_abre, palabras
from .revelaciones import guardar_concesion

NO_VERIFICADA = "MIGRACION_NO_VERIFICADA"
#: Se heredan de la original en una separación.
_HEREDADO = ("estado", "motivo_estado", "corregida", "nivel_humano", "nivel_propio", "nivel_abierto", "instrucciones_version",
             "decidida_por", "auto_aceptada", "lote_id")


@dataclass
class InformeMigracion:
    simulada: bool
    version_destino: int = VERSION_CLAVE_LOGICA
    afirmaciones: int = 0
    reescritas: int = 0
    separadas: int = 0
    unidas: int = 0
    concesiones_replicadas: int = 0
    claves_historicas: int = 0
    apoyos: int = 0
    #: apoyo -> clave nueva. Es lo que se compara entre la simulación y la ejecución.
    manifiesto: dict[str, str] = field(default_factory=dict)

    @property
    def huella(self) -> str:
        datos = {k: v for k, v in self.__dict__.items() if k != "simulada"}
        return hashlib.sha256(json.dumps(datos, sort_keys=True).encode("utf-8")).hexdigest()

    @property
    def vacia(self) -> bool:
        return not self.afirmaciones and not self.claves_historicas


def planificar_migracion(cx: Contexto, *, simulada: bool) -> InformeMigracion:
    """Modifica el borrador (o solo lo recorre, si nadie ejecuta su plan)."""
    inf, anteriores = InformeMigracion(simulada), list(range(VERSION_CLAVE_LOGICA))
    b = cx.b
    de_antes = b.buscar(M.AFIRMACION, "clave_logica_version", anteriores)
    for r in de_antes:
        if r["estado"] == resolucion.ANULADA:                # no está publicada: sin clave hasta que vuelva a nacer
            b.cambiar(M.AFIRMACION, r["id"], clave_logica=None, clave_logica_version=VERSION_CLAVE_LOGICA)
    pendientes = [r for r in de_antes if r["estado"] not in ("unida", resolucion.ANULADA)]
    antes = {a["id"]: a for a in b.buscar(M.APOYO, "afirmacion_id", [r["id"] for r in pendientes])}
    inf.afirmaciones, inf.apoyos = len(pendientes), len(antes)
    # Primero se liberan todas las claves antiguas; después se asignan. Así el resultado no depende del orden.
    partes: list[tuple[str, Registro]] = []
    for r in sorted(pendientes, key=lambda r: r["id"]):
        partes += _regrupar(cx, r, inf)
    for ident, props in partes:
        b.cambiar(M.AFIRMACION, ident, clave_logica=None)
    for ident, props in partes:
        otra = next(iter(b.buscar(M.AFIRMACION, "clave_logica", [props["clave_logica"]])), None)
        b.cambiar(M.AFIRMACION, ident, **{**props, "clave_logica": None if otra else props["clave_logica"]},
                  clave_logica_version=VERSION_CLAVE_LOGICA, precisa_a=None)
        if otra is not None:
            unir(cx, ident, otra["id"], props["clave_logica"])
            inf.unidas += 1
    for ident, _ in partes:
        if b.nodo(M.AFIRMACION, ident)["estado"] != "unida":
            enlazar_precision(b, ident)
        asentar(cx, M.AFIRMACION, ident, tambien_cerrar=True)       # cada una, con los apoyos que le han quedado
    _historicas(cx, anteriores, inf, {i for i, _ in partes})
    _verificar(cx, antes, inf)
    return inf


def _regrupar(cx: Contexto, r: Registro, inf: InformeMigracion) -> list[tuple[str, Registro]]:
    """(id, propiedades con la clave nueva) de cada parte en que queda la afirmación."""
    grupos: dict[str, tuple[Registro, list[Registro]]] = {}
    for a in sorted(cx.b.buscar(M.APOYO, "afirmacion_id", [r["id"]]), key=orden_apoyo):
        props = props_afirmacion(_contenido(a, r["id"]), r["ambito_id"], r.get("nota_de"))
        grupos.setdefault(props["clave_logica"], (props, []))[1].append(a)
    if not grupos:                                           # sin apoyos (no debería): se conserva su contenido
        props = props_afirmacion(_contenido(r, r["id"]), r["ambito_id"], r.get("nota_de"))
        grupos[props["clave_logica"]] = (props, [])
    primero, *resto = grupos.items()                         # orden de registro: el primero conserva el id
    claves = {*(r.get("claves_anteriores") or []), r["clave_logica"]} - {next(iter(grupos))}
    cx.b.cambiar(M.AFIRMACION, r["id"], claves_anteriores=sorted(claves))
    partes = [(r["id"], primero[1][0])]
    inf.reescritas += not resto
    for clave, (_, apoyos) in resto:
        nueva = derive_id("clm", cx.vault, "separada", r["id"], clave)
        props = props_afirmacion(_contenido(apoyos[0], nueva), r["ambito_id"], r.get("nota_de"))
        ref = ElementoRef(tipo=T.afirmacion, id=nueva)
        cx.crear_elemento(M.AFIRMACION, nueva, ref, r["ambito_id"], N(r["nivel"]), [N(x) for x in r["niveles_origen"]],
                          origen=OrigenClasificacion.humano if r["nivel_humano"] else OrigenClasificacion.fuente,
                          **props | {"clave_logica": None}, separada_de=r["id"], claves_anteriores=[r["clave_logica"]],
                          clave_logica_version=VERSION_CLAVE_LOGICA, revision=cx.revision + 1)
        cx.b.cambiar(M.AFIRMACION, nueva, **{k: r.get(k) for k in _HEREDADO})
        for a in apoyos:
            origen = nueva if a["afirmacion_origen_id"] == r["id"] else a["afirmacion_origen_id"]
            cx.b.cambiar(M.APOYO, a["id"], afirmacion_id=nueva, afirmacion_origen_id=origen)
        for c in efectivas(cx.b, cx.b.buscar(M.CONCESION, "elemento_clave", [r["elemento_clave"]])):
            abria = [x.split()[1] for x in (cx.b.nodo(M.CONCESION, c.concesion_id) or {}).get("niveles") or [] if x.split()[0] == r["id"]]
            suya = cx.b.nodo(M.AFIRMACION, nueva)
            guardar_concesion(cx, Concesion.model_validate({
                **c.model_dump(), "elemento": ref, "registrada_en": cx.ahora,
                "concesion_id": concesion_id(c.revelacion_id, ref, c.beneficiario)}),
                niveles=[f"{nueva} {n}" for n in abria], revision=(cx.b.nodo(M.CONCESION, c.concesion_id) or {}).get("revision"),
                dichas=next((dice for n in abria if (dice := palabras(cx.b, suya, los_que_abre(cx.b, suya, n)))), None))   # type: ignore[arg-type]
            inf.concesiones_replicadas += 1
        partes.append((nueva, props))
        inf.separadas += 1
    return partes


def _contenido(r: Registro, ident: str) -> Claim:
    try:
        return Claim.model_validate_json(r["contenido"]).model_copy(update={"claim_id": ident})
    except ValidationError as e:
        raise NoAplicable(NO_VERIFICADA, "un contenido persistido no cumple el contrato actual: no se migra nada", r["id"]) from e


def _historicas(cx: Contexto, anteriores: list[int], inf: InformeMigracion, migradas: set[str]) -> None:
    """Las claves por las que la ingesta conoce una afirmación también se recalculan: si no, la reingesta
    duplicaría lo fusionado o separado y resucitaría lo corregido. Si la afirmación se partió, cada clave sigue a los
    apoyos que se ingirieron con ella: buscar quién tiene hoy la clave daría con otra afirmación."""
    de_ingesta: dict[tuple[str, str], str] = {}              # (registro de antes, clave de ingesta) -> su parte
    for i in sorted(migradas):
        r = cx.b.nodo(M.AFIRMACION, i)
        original = r["separada_de"] if r.get("separada_de") in migradas and r["revision"] == cx.revision + 1 else i
        for a in cx.b.buscar(M.APOYO, "afirmacion_origen_id", [i]):
            c = _contenido({"id": a["id"], "contenido": a["contenido_ingesta"]}, i)
            de_ingesta.setdefault((original, props_afirmacion(c, r["ambito_id"], r.get("nota_de"))["clave_logica"]), i)
    for h in cx.b.buscar(M.CLAVE_HISTORICA, "clave_logica_version", anteriores):
        clave = props_afirmacion(_contenido(h, h["registro_id"]), h["ambito_id"], h.get("nota_de"))["clave_logica"]
        destino = h["registro_id"] if h["sustituida"] else de_ingesta.get((h["registro_id"], clave), h["registro_id"])
        if clave == h["id"]:                                 # la fórmula nueva no la cambia: sigue valiendo
            cx.b.cambiar(M.CLAVE_HISTORICA, h["id"], clave_logica_version=VERSION_CLAVE_LOGICA, registro_id=destino)
        else:
            if h["estado"] == "vigente":
                resolucion.recordar(cx.b, clave, destino, h["contenido"], h["ambito_id"], cx.revision + 1, sustituida=h["sustituida"],
                                    nota=h.get("nota_de"))
            cx.b.cambiar(M.CLAVE_HISTORICA, h["id"], clave_logica_version=VERSION_CLAVE_LOGICA, estado="migrada")
        inf.claves_historicas += 1


def _verificar(cx: Contexto, antes: dict[str, Registro], inf: InformeMigracion) -> None:
    """Ningún apoyo se pierde ni cambia de evidencia, y cada uno está en una sola afirmación, con su clave."""
    cx.b.precargar(M.APOYO, antes)
    for i, previo in sorted(antes.items()):
        a = cx.b.nodo(M.APOYO, i)
        f = cx.b.nodo(M.AFIRMACION, a["afirmacion_id"])
        clave = props_afirmacion(_contenido(a, a["afirmacion_id"]), f["ambito_id"], f.get("nota_de"))["clave_logica"]
        if a["evidencia_id"] != previo["evidencia_id"] or f["estado"] == "unida" or f.get("clave_logica") != clave:
            raise NoAplicable(NO_VERIFICADA, "un apoyo no queda en la afirmación de su clave: no se migra nada", i)
        inf.manifiesto[i] = clave
