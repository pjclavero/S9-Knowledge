"""Encolar TODOS los documentos nuevos de un juego, en una orden (carril B).

El panel encola una fuente cada vez (`viewer/app/routers/chassis_operations`,
`solicitar_ingesta`). Para una boveda entera eso son decenas de clics. Esta
orden hace lo mismo para todas las fuentes de un juego que aun no se han
ingerido, con el MISMO payload que el panel construye (mismo catalogo de
fuentes del servidor, mismas reglas de ambito, visibilidad y sesion), y las
deja en la cola que ya existe. El worker es uno y procesa la cola en orden:
los documentos se procesan UNO TRAS OTRO, cada uno escribiendo segun avanza
(`jobs.progreso`).

USO (como el usuario de servicio, con el interprete del VISOR: el catalogo de
fuentes es del visor)::

    deploy/scripts/s9k-cli.sh jobs encolar-juego --workspace <juego> [--simular]
    deploy/scripts/s9k-cli.sh jobs encolar-juego --workspace <juego> \\
        --partida <partida> --sesion <N>

«NUEVO» = sin ningun trabajo `ingest_v3` previo (en cualquier estado salvo
cancelado o ignorado) de la MISMA ruta en ese juego CON LA MISMA VERSION DE
PROCESADO (`version_de_procesado`: motor, extractor, prompt del modelo y
politica de aceptacion). Un documento ya ingerido NO queda bloqueado para
siempre: cuando cambia cualquiera de esas versiones, la misma orden --y el
boton «Procesar todo el juego» de la web-- lo vuelve a poner en la cola. Lo
que esta en la cola o procesandose cuenta siempre, sea de la version que sea:
repetir la orden no lo duplica. Volver a procesar es seguro: el writer no
duplica lo que ya esta en el grafo. Lo que no se encola se
lista con su motivo: ya ingerido, material de una partida sin sesion de
revelacion declarada (la sesion la declara una persona: docs/90 §7 ter), o de
otra partida.
"""
from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

JOB_TYPE = "ingest_v3"
#: Estados de un trabajo previo que NO cuentan como «ya ingerido».
ESTADOS_QUE_NO_CUENTAN = frozenset({"cancelled", "ignored"})

YA_INGERIDA = "YA_INGERIDA"
#: Clave del payload con la version de procesado con la que se encolo.
CLAVE_VERSION = "version_de_procesado"
#: Estados de un trabajo que AUN NO HA TERMINADO: cuentan sea cual sea su version.
ESTADOS_EN_CURSO = frozenset({
    "pending", "ready", "needs_metadata", "processing", "transcribing",
    "extracting", "running",
})


def version_de_procesado() -> Optional[str]:
    """Version de lo que decide que sale de un documento, o `None` si no se sabe.

    Motor, extractor, prompt del modelo (ontologia) y politica de aceptacion:
    si cambia cualquiera, un documento ya procesado puede dar otro resultado.
    """
    try:
        from knowledge_v3.aceptacion import POLITICA_VERSION  # noqa: PLC0415
        from knowledge_v3.engine.config import ENGINE_VERSION  # noqa: PLC0415
        from knowledge_v3.extraction.base import EXTRACTOR_VERSION  # noqa: PLC0415
        from knowledge_v3.extraction.ontology_prompt import (  # noqa: PLC0415
            ONTOLOGY_PROMPT_VERSION,
        )
    except ImportError:
        return None
    return (f"motor={ENGINE_VERSION};extractor={EXTRACTOR_VERSION};"
            f"prompt={ONTOLOGY_PROMPT_VERSION};politica={POLITICA_VERSION}")
PARTIDA_SIN_SESION = "PARTIDA_SIN_SESION_DECLARADA"
OTRA_PARTIDA = "OTRA_PARTIDA"


@dataclass
class Plan:
    encolar: list = field(default_factory=list)   # [(titulo, payload)]
    omitidas: list = field(default_factory=list)  # [(titulo, motivo)]


def rutas_ya_ingeridas(trabajos: Iterable[dict], version: Optional[str] = None) -> set:
    """Rutas de fuente con algun trabajo `ingest_v3` que cuenta.

    Con `version`, un trabajo TERMINADO solo cuenta si se encolo con esa misma
    version de procesado (uno sin version es de antes: no cuenta). Uno que aun
    no ha terminado cuenta siempre. Sin `version` (no se sabe), todos cuentan.
    """
    import json  # noqa: PLC0415

    rutas = set()
    for t in trabajos:
        if t.get("job_type") != JOB_TYPE or t.get("status") in ESTADOS_QUE_NO_CUENTAN:
            continue
        try:
            payload = json.loads(t.get("payload_json") or "{}")
        except ValueError:
            continue
        ruta = payload.get("source_path") if isinstance(payload, dict) else None
        if not ruta:
            continue
        if (version is not None and t.get("status") not in ESTADOS_EN_CURSO
                and payload.get(CLAVE_VERSION) != version):
            continue  # procesado con otra version: se puede volver a procesar
        rutas.add(str(ruta))
    return rutas


def payload_de_la_fuente(fuente: Any, *, plano_regla: str, sesion: Optional[int],
                         solicitante: str) -> dict:
    """El MISMO payload que construye el panel para `fuente` (ver el router)."""
    ambito = fuente.ambito
    payload = {} if sesion is None or not ambito.partida_id else {"known_from_session": sesion}
    payload.update({
        "source_path": str(fuente.ruta),
        "profile_path": str(fuente.perfil) if fuente.perfil is not None else None,
        "catalog_path": str(fuente.catalogo) if fuente.catalogo else None,
        "workspace": str(ambito.workspace),
        "partida_id": ambito.partida_id,
        "visibility": None if ambito.regla == plano_regla else ambito.visibility,
        "scope_rule": ambito.regla,
        "source_title": fuente.titulo,
        "requested_by": solicitante,
    })
    version = version_de_procesado()
    if version is not None:
        payload[CLAVE_VERSION] = version
    return payload


def planificar(fuentes: Iterable[Any], trabajos: Iterable[dict], *, workspace: str,
               partida: Optional[str] = None, sesion: Optional[int] = None,
               plano_regla: str = "", solicitante: str = "cli:encolar-juego") -> Plan:
    """Que se encola y que no (y por que). Funcion PURA: no toca la cola."""
    hechas = rutas_ya_ingeridas(trabajos, version_de_procesado())
    plan = Plan()
    for fuente in fuentes:
        ambito = fuente.ambito
        titulo = fuente.titulo
        if str(ambito.workspace or "") != workspace:
            continue  # otro juego: ni se lista
        if str(fuente.ruta) in hechas:
            plan.omitidas.append((titulo, YA_INGERIDA))
            continue
        if ambito.partida_id:
            if partida is None or sesion is None:
                plan.omitidas.append((titulo, PARTIDA_SIN_SESION))
                continue
            if ambito.partida_id != partida:
                plan.omitidas.append((titulo, OTRA_PARTIDA))
                continue
        elif partida is not None:
            plan.omitidas.append((titulo, OTRA_PARTIDA))
            continue
        plan.encolar.append((titulo, payload_de_la_fuente(
            fuente, plano_regla=plano_regla, sesion=sesion, solicitante=solicitante)))
    return plan


def cargar_catalogo_de_fuentes(raiz_repo: Optional[Path] = None):
    """`viewer/app/sources_catalog.py` de ESTA release (como el preflight)."""
    raiz = raiz_repo or Path(__file__).resolve().parents[3]
    visor = (raiz / "viewer").resolve()
    if not (visor / "app" / "__init__.py").is_file():
        raise RuntimeError("no hay visor en esta release: el catalogo de fuentes es del visor")
    if str(visor) not in sys.path:
        sys.path.append(str(visor))
    try:
        importlib.import_module("app.config")
    except ImportError as exc:
        raise RuntimeError(
            "este interprete no puede cargar el catalogo de fuentes del visor (falta "
            "`%s`): ejecutalo con el interprete del visor" % (
                getattr(exc, "name", None) or type(exc).__name__)) from exc
    return importlib.import_module("app.sources_catalog")


def encolar_juego(*, workspace: str, db_path: str, partida: Optional[str] = None,
                  sesion: Optional[int] = None, simular: bool = False,
                  catalogo: Any = None, job_store: Any = None) -> Plan:
    """Planifica y, salvo `simular`, encola. Devuelve el plan (con los ids)."""
    if job_store is None:
        from jobs import job_store as js  # noqa: PLC0415

        job_store = js
    catalogo = catalogo or cargar_catalogo_de_fuentes()
    fuentes = catalogo.listar_fuentes()
    trabajos = job_store.list_jobs(workspace=workspace, job_type=JOB_TYPE, db_path=db_path)
    plan = planificar(fuentes, trabajos, workspace=workspace, partida=partida,
                      sesion=sesion, plano_regla=catalogo.AMBITO_PLANO.regla)
    if simular:
        return plan
    hechos = []
    for titulo, payload in plan.encolar:
        job_id = job_store.create_job(payload["workspace"], job_type=JOB_TYPE,
                                      payload=payload, db_path=db_path)
        hechos.append((titulo, payload, job_id))
    plan.encolar = hechos
    return plan


__all__ = [
    "OTRA_PARTIDA", "PARTIDA_SIN_SESION", "Plan", "YA_INGERIDA", "encolar_juego",
    "payload_de_la_fuente", "planificar", "rutas_ya_ingeridas",
    "CLAVE_VERSION", "version_de_procesado",
]
