# -*- coding: utf-8 -*-
"""ACEPTACION AUTOMATICA tras la ingesta. Sin revision humana de lo que cumple.

QUE HACE, POR CORRIDA
---------------------
1. Clasifica TODAS las propuestas de la corrida con la politica ya aprobada
   (`knowledge_v3.aceptacion`): `ACEPTAR_AUTO`, `REVISAR` (con grupo) o
   `DESCARTAR` (con motivo). No hay reglas nuevas aqui.
2. Registra la decision de cada `ACEPTAR_AUTO` (`APPROVE`) y de cada
   `DESCARTAR` (`REJECT`) en la MISMA autoridad de revision que usan las
   personas, con la identidad del sistema (`sistema/politica@<version>`), su
   motivo y un `request_id` determinista (repetir no duplica). Lo que una
   persona ya decidio no se toca: su decision manda.
3. Aprueba las altas de entidad que la politica da por buenas (las `CREATE_NEW`
   que nombra alguna aceptada), por el mismo metodo auditado del almacen.
4. Sella y aplica por la RUTA CANONICA (`ReviewApplyService.sellar` y
   `.aplicar`): observacion del grafo al sellar, resolucion contra lo que ya
   existe (#301/#305), plan validado contra el contrato congelado, gate del
   writer (`S9K_ALLOW_REAL_INGEST`, `S9K_WRITER_WORKSPACE`), N-4, ambito por
   juego/partida y visibilidad de la ruta (docs/89). Nada de eso se salta. El
   plan queda como cualquier otro en `sealed_plans`, asi que deshacerlo (G-1)
   funciona igual.
5. Deja el acta de la corrida y sus excepciones agrupadas en el almacen, con
   su evento en la cadena de auditoria.

CUANDO
------
Lo dispara un hilo del visor (`arrancar_bucle`) que mira cada
`S9K_ACEPTACION_AUTOMATICA_INTERVALO_SEGUNDOS` (20 por omision; `0` lo apaga)
las ingestas V3 COMPLETAS terminadas desde que la politica esta activa. Vive en
el visor porque es quien tiene la identidad de escritura del writer; el worker
solo lee el grafo.

SIN PERMISO DE ESCRITURA NO SE TOCA NADA: ni se registra ninguna decision ni se
marca la corrida, y se reintenta cuando el despliegue lo declare.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.services.v3_apply import ApplyError, ReviewApplyService, permiso_de_aplicar
from app.services.v3_review import (
    ReviewError,
    ReviewService,
    _active_decisions,
    load_proposals,
)

log = logging.getLogger("panel.aceptacion")

ENV_INTERVALO = "S9K_ACEPTACION_AUTOMATICA_INTERVALO_SEGUNDOS"
INTERVALO_POR_OMISION = 20.0

#: Tipos de trabajo cuya salida es una corrida V3 de revision.
TIPOS_DE_INGESTA = ("ingest_v3",)
#: Estados en los que el trabajo termino bien (el almacen de trabajos usa los
#: dos nombres).
ESTADOS_COMPLETOS = ("complete", "completed")

#: Desenlaces de una corrida, tal y como quedan en el acta.
ESTADO_APLICADA = "aplicada"
ESTADO_SIN_ACEPTADAS = "sin_aceptadas"
ESTADO_SIN_PROPUESTAS = "sin_propuestas"
ESTADO_ERROR = "error"

_PUENTE = threading.Lock()


def _politica():
    """`knowledge_v3.aceptacion`, por el mismo puente visor -> motor."""
    with _PUENTE:
        raiz = Path(__file__).resolve().parents[3] / "data-engine" / "app"
        if raiz.is_dir() and str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
    from knowledge_v3 import aceptacion  # noqa: PLC0415

    return aceptacion


def visibilidad_verificada(trabajo: Optional[dict], job_id: str) -> Optional[str]:
    """La visibilidad que la TABLA de la ruta da a la fuente, si se VERIFICO.

    Sale del resultado del trabajo (`ingest_v3` deja `visibilidad` con lo
    declarado, lo que da la ruta y lo aplicado). Solo vale si las tres
    coinciden. Sin trabajo, sin ese bloque o con cualquier discrepancia:
    `None`, y la politica no incorpora nada solo (C4).
    """
    if trabajo is None:
        from app import jobs_client  # noqa: PLC0415

        try:
            crudo = jobs_client.get_job(job_id)
        except Exception:  # noqa: BLE001 - sin cola no se verifica: fail-closed
            crudo = None
        trabajo = jobs_client.serialize_job(crudo) if crudo else None
    resultado = (trabajo or {}).get("result") or {}
    bloque = resultado.get("visibilidad") if isinstance(resultado, dict) else None
    if not isinstance(bloque, dict):
        return None
    declarada, ruta, aplicada = (bloque.get(k) for k in ("declarada", "ruta", "aplicada"))
    if not isinstance(ruta, str) or not ruta or not (declarada == ruta == aplicada):
        return None
    return ruta


def _ahora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AceptacionAutomatica:
    """La politica, conectada a la autoridad de revision y a la ruta de APPLY."""

    def __init__(self, review: Optional[ReviewService] = None,
                 aplicador: Optional[ReviewApplyService] = None) -> None:
        self.review = review or ReviewService()
        self.aplicador = aplicador or ReviewApplyService(self.review)

    @property
    def store(self):
        return self.review.store

    # -- interruptor -------------------------------------------------------

    def estado(self) -> dict:
        politica = _politica()
        return self.store.politica_estado(quien=politica.SISTEMA, ahora=_ahora())

    def fijar(self, *, activa: bool, quien: str) -> dict:
        return self.store.fijar_politica(activa=activa, quien=quien, ahora=_ahora())

    # -- una corrida ---------------------------------------------------------

    def procesar_corrida(self, *, workspace: str, job_id: str,
                         trabajo: Optional[dict] = None) -> dict:
        """Procesa UNA corrida. Devuelve `{estado, ...}`; no levanta por la
        corrida (el fallo queda en el acta con su codigo)."""
        politica = _politica()
        estado = self.estado()
        if not estado["activa"]:
            return {"estado": "desactivada"}
        if not permiso_de_aplicar(workspace).habilitado:
            # NI UNA ESCRITURA: ni decisiones ni marca. Se reintentara cuando
            # el despliegue declare el permiso.
            return {"estado": "no_habilitado"}
        if not self.store.reclamar_corrida(
                workspace=workspace, job_id=job_id, politica=politica.SISTEMA,
                ahora=_ahora()):
            return {"estado": "ya_procesada"}
        try:
            return self._procesar(politica, workspace, job_id, trabajo)
        except Exception as exc:  # noqa: BLE001 - se deja en el acta, no se propaga
            codigo = getattr(exc, "code", None) or type(exc).__name__
            log.exception("aceptacion automatica fallida en %s", job_id)
            resumen = {"politica": politica.SISTEMA, "codigo": str(codigo)}
            self.store.cerrar_corrida(
                workspace=workspace, job_id=job_id, estado=ESTADO_ERROR,
                resumen=resumen, excepciones=[], ahora=_ahora())
            return {"estado": ESTADO_ERROR, **resumen}

    def _procesar(self, politica, workspace: str, job_id: str,
                  trabajo: Optional[dict]) -> dict:
        try:
            todas = load_proposals(self.review.proposals_dir, incluir_aceptadas=True)
        except ReviewError as exc:
            raise ApplyError("REVIEW_STORE_UNAVAILABLE", str(exc)) from exc
        de_la_corrida = [
            p for p in todas
            if p.get("workspace") == workspace and job_id in (p.get("package_runs") or ())
        ]
        if not de_la_corrida:
            resumen = {"politica": politica.SISTEMA, "aceptadas": 0, "revisar": 0,
                       "descartadas": 0, "grupos": {}, "altas": []}
            self.store.cerrar_corrida(
                workspace=workspace, job_id=job_id, estado=ESTADO_SIN_PROPUESTAS,
                resumen=resumen, excepciones=[], ahora=_ahora())
            return {"estado": ESTADO_SIN_PROPUESTAS, **resumen}

        ruta = visibilidad_verificada(trabajo, job_id)
        resultado = politica.clasificar_corrida(
            de_la_corrida, job_id, visibilidad_de_la_ruta=ruta)
        aceptables = {c.proposal_id for c in resultado.por_veredicto(politica.ACEPTAR_AUTO)}
        if aceptables:
            # LO QUE EL GRAFO YA DICE (C6, y la contradiccion con lo vigente).
            # El motor no lo pudo mirar al extraer: otro fragmento lo escribio
            # despues. Un hecho repetido abortaria el plan entero.
            try:
                repetidas, contrarias = self.aplicador.ya_en_el_conocimiento(
                    workspace=workspace, job_id=job_id,
                    propuestas=[p for p in de_la_corrida
                                if str(p.get("proposal_id") or "") in aceptables])
            except ApplyError as exc:
                # El sellado lee el mismo grafo y falla cerrado con su codigo.
                log.warning("no se pudo mirar lo ya escrito en %s: %s", job_id, exc.code)
            else:
                if repetidas or contrarias:
                    resultado = politica.clasificar_corrida(
                        de_la_corrida, job_id, visibilidad_de_la_ruta=ruta,
                        ya_en_el_grafo=repetidas, contrarias_en_el_grafo=contrarias)
        activas = _active_decisions(self.store.decisions())
        para_registrar = de_la_corrida
        aprobadas = 0
        for clasificacion in resultado.clasificaciones:
            pid = clasificacion.proposal_id
            if pid in activas:
                # UNA PERSONA (o una pasada anterior) YA DECIDIO: manda.
                continue
            if clasificacion.veredicto == politica.ACEPTAR_AUTO:
                veredicto = "APPROVE"
            elif clasificacion.veredicto == politica.DESCARTAR:
                veredicto = "REJECT"
            else:
                continue
            self.review.record(
                proposal_id=pid,
                workspace=workspace,
                reviewer=politica.SISTEMA,
                human_decision=veredicto,
                request_id=f"{politica.SISTEMA}:{job_id}:{pid}",
                rationale=(
                    f"{politica.SISTEMA} {clasificacion.veredicto}: "
                    + (", ".join(clasificacion.motivos) or "sin reservas del motor")
                ),
                propuestas=para_registrar,
                por_politica=True,
            )
            if veredicto == "APPROVE":
                aprobadas += 1

        for entity_id, tipo in sorted(resultado.altas_aprobadas.items()):
            self.store.approve_entity_alta(
                workspace=workspace, job_id=job_id, entity_id=entity_id,
                entity_type=tipo or None, approved_by=politica.SISTEMA,
                approved_at=_ahora(),
            )

        resumen = dict(resultado.resumen())
        estado = ESTADO_SIN_ACEPTADAS
        hay_aceptadas = any(
            c.veredicto == politica.ACEPTAR_AUTO for c in resultado.clasificaciones)
        # C8: tambien se sella y se aplica con SOLO entidades sin relacion.
        if hay_aceptadas or getattr(resultado, "altas_sin_relacion", None):
            try:
                sellado = self.aplicador.sellar(workspace=workspace, job_id=job_id)
                # LA ENTIDAD YA ESTA: otro fragmento u otro documento la dio de
                # alta DESPUES de que esta corrida leyera el grafo (la ingesta
                # va por delante de este bucle). El id del alta es determinista
                # —mismo juego, mismo nombre normalizado, mismo tipo—, que es el
                # criterio con el que el resolutor la habria enlazado de haberla
                # visto. Sin este enlace la relacion se escribiria sin arista.
                # Solo para altas que ESTA politica ya aprobo en ESTA corrida.
                enlazadas = [
                    e["entity_id"]
                    for e in self.aplicador.existentes(workspace=workspace, job_id=job_id)
                    if e["enlazable"] and e["entity_id"] in resultado.altas_aprobadas
                ]
                if enlazadas:
                    for entity_id in enlazadas:
                        self.aplicador.aprobar_enlace(
                            workspace=workspace, job_id=job_id, entity_id=entity_id,
                            quien=politica.SISTEMA)
                    sellado = self.aplicador.sellar(workspace=workspace, job_id=job_id)
                resumen["enlaces"] = len(enlazadas)
                resumen["en_el_plan"] = int(sellado.get("en_el_plan") or 0)
                resumen["revision"] = sellado.get("revision")
                aplicado = self.aplicador.aplicar(
                    workspace=workspace, job_id=job_id,
                    operator_id=politica.OPERADOR_SISTEMA)
                resumen["afirmaciones_escritas"] = int(
                    aplicado.get("afirmaciones_escritas") or 0)
                resumen["notas"] = list(aplicado.get("notas") or ())
                estado = ESTADO_APLICADA
            except ApplyError as exc:
                # LO APROBADO QUEDA APROBADO Y SE DICE QUE NO SE APLICO: el
                # plan de la corrida esta en el panel de operaciones con su
                # causa, y el acta lleva el codigo. Las excepciones se
                # registran igual.
                log.error("aceptacion automatica sin aplicar en %s: %s", job_id, exc.code)
                resumen["codigo"] = exc.code
                # Solo entidades sin relacion y ninguna por escribir (ya estaban
                # en el grafo): no es un error, no habia nada que aplicar.
                estado = (ESTADO_SIN_ACEPTADAS
                          if not hay_aceptadas and exc.code == "NO_APPLICABLE_PROPOSALS"
                          else ESTADO_ERROR)
        resumen["decisiones_registradas"] = aprobadas
        excepciones = [
            (c.proposal_id, c.grupo, politica.GRUPO_ETIQUETAS.get(c.grupo, c.grupo),
             list(c.motivos))
            for c in resultado.por_veredicto(politica.REVISAR)
        ]
        self.store.cerrar_corrida(
            workspace=workspace, job_id=job_id, estado=estado, resumen=resumen,
            excepciones=excepciones, ahora=_ahora())
        return {"estado": estado, **resumen}

    # -- las corridas pendientes -------------------------------------------

    def procesar_pendientes(self, *, limite: int = 50) -> list:
        """Las ingestas V3 completas desde la activacion y aun sin procesar."""
        from app import jobs_client  # noqa: PLC0415

        estado = self.estado()
        if not estado["activa"] or not estado.get("desde"):
            return []
        hechos = []
        for job in jobs_client.list_jobs(limit=limite * 4):
            if job.get("job_type") not in TIPOS_DE_INGESTA:
                continue
            if job.get("status") not in ESTADOS_COMPLETOS:
                continue
            terminado = str(job.get("finished_at") or "")
            if not terminado or terminado < estado["desde"]:
                continue
            workspace = str(job.get("workspace") or "")
            job_id = str(job.get("job_id") or "")
            if not workspace or not job_id:
                continue
            if self.store.corrida_reclamada(workspace=workspace, job_id=job_id):
                continue
            hechos.append({"job_id": job_id, **self.procesar_corrida(
                workspace=workspace, job_id=job_id,
                trabajo=jobs_client.serialize_job(job))})
            if len(hechos) >= limite:
                break
        return hechos


# ---------------------------------------------------------------------------
# El bucle del visor
# ---------------------------------------------------------------------------

def intervalo() -> float:
    crudo = os.environ.get(ENV_INTERVALO)
    if crudo is None or not crudo.strip():
        return INTERVALO_POR_OMISION
    try:
        valor = float(crudo)
    except ValueError:
        log.error("%s no es un numero: se usa %s", ENV_INTERVALO, INTERVALO_POR_OMISION)
        return INTERVALO_POR_OMISION
    return max(valor, 0.0)


_HILO: Optional[threading.Thread] = None
_PARAR = threading.Event()


def arrancar_bucle() -> Optional[threading.Thread]:
    """Arranca el hilo que procesa las corridas. `None` si el intervalo es 0."""
    global _HILO
    segundos = intervalo()
    if segundos <= 0:
        log.info("aceptacion automatica sin bucle (%s=0)", ENV_INTERVALO)
        return None
    if _HILO is not None and _HILO.is_alive():
        return _HILO
    _PARAR.clear()

    def _vuelta() -> None:
        while not _PARAR.wait(segundos):
            try:
                AceptacionAutomatica().procesar_pendientes()
            except Exception:  # noqa: BLE001 - el bucle no muere por una vuelta
                log.exception("vuelta de aceptacion automatica fallida")

    _HILO = threading.Thread(target=_vuelta, name="aceptacion-automatica", daemon=True)
    _HILO.start()
    return _HILO


def parar_bucle() -> None:
    _PARAR.set()


__all__ = [
    "AceptacionAutomatica", "arrancar_bucle", "parar_bucle", "intervalo",
    "ENV_INTERVALO", "ESTADO_APLICADA", "ESTADO_SIN_ACEPTADAS", "ESTADO_ERROR",
]
