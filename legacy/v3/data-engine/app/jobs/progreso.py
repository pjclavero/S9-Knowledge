"""Progreso real de una ingesta por fragmentos, y su marca de hecho (carril B).

Es el `ControlDeLotes` que `knowledge_v3.pipeline.por_lotes` usa desde el
proceso hijo de la ingesta (`jobs.limites`). Hace tres cosas, todas contra la
cola (`jobs.db`, la que el worker declaro: `cola`):

1. DEJA CADA FRAGMENTO TERMINADO COMO UN TRABAJO PROPIO. Una fila
   `ingest_v3` en estado `complete`, con `finished_at`, el mismo payload que
   el trabajo (mas `lote_de`/`lote`/`lotes`) y un resultado con la forma del
   de una ingesta (incluido el bloque `visibilidad` que exige C4). La
   aceptacion automatica del visor la recoge en su siguiente pasada (20 s) y
   escribe en Neo4j lo que pasa C1-C6 mientras el siguiente fragmento se
   extrae. Su `job_id` es DETERMINISTA (`por_lotes.id_de_lote`): es la MARCA
   DE HECHO. Reanudar (continuacion o reintento) salta los fragmentos cuya
   fila existe; una fila no se sobrescribe nunca (clave primaria).
2. PUBLICA EL PROGRESO en el trabajo (`progress` 0..1 y `progress_json`).
3. DICE SI CABE OTRO FRAGMENTO en el plazo (`queda_tiempo`): mejor parar
   limpio y continuar en otro trabajo que morir a mitad de uno.

FORMATO DE `progress_json` (version 1)
--------------------------------------
::

    {
      "version": 1,
      "estado": "EN_CURSO" | "PARCIAL" | "COMPLETO",
      "raiz": "<job_id del trabajo original>",
      "fragmentos": {"hechos": n, "total": n, "en_este_intento": n},
      "episodios": {"hechos": n, "total": n, "recortados_para_el_modelo": n},
      "entidades": {"propuestas": n, "aplicadas": n|null,
                    "en_revision_de_identidad": n},
      "relaciones": {"propuestas": n, "aplicadas": n|null, "en_revision": n|null},
      "proveedor": "<proveedor>" | null, "modelo": "<modelo>" | null,
      "segundos_por_fragmento": {"ultimo": s|null, "medio": s|null},
      "uso_del_modelo": {"llamadas": n, "tokens_prompt_evaluados": n, ...} | null,
      "ultimo_fragmento": "<job_id del fragmento>" | null,
      "lote_ids": ["<job_id>", ...],
      "aceptacion": {"fragmentos_procesados": n} | null,
      "actualizado": "<ISO-8601 UTC>"
    }

* `propuestas` cuenta lo que ESTE intento propuso (altas de entidad; claims
  no abstenidos). `aplicadas` y `en_revision` salen del ACTA de la aceptacion
  automatica (`aceptacion_corridas`, en `review.sqlite3`, leida en SOLO
  LECTURA) para TODOS los fragmentos del documento: altas escritas y
  afirmaciones escritas, y propuestas que la politica dejo a una persona.
  `null` = el acta no se pudo leer (no «cero»).
* `recortados_para_el_modelo`: episodios (p. ej. paginas de OCR muy densas)
  cuyo texto pasa del tope que el prompt semantico envia al modelo
  (`ontology_prompt.DEFAULT_MAX_CHARS`); el resto lo ve solo el determinista.
* `uso_del_modelo`: lo que ha costado el modelo en ESTE intento (llamadas,
  tokens, contexto enviado, tiempos, fallos y recortes), con la forma y las
  advertencias de `knowledge_v3.extraction.uso`. Cada fragmento lleva el suyo en
  `result.resumen.uso_del_modelo`, junto a `diagnosticos_por_codigo`.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from jobs import job_store

log = logging.getLogger(__name__)

VERSION = 1
JOB_TYPE = "ingest_v3"

#: Lo que se reserva al final del plazo para agregar, resumir y devolver.
MARGEN_FINAL_MIN_S = 120.0
FRACCION_MARGEN_FINAL = 0.05
#: Un fragmento se empieza solo si cabe su estimacion con este margen.
HOLGURA_DE_LA_ESTIMACION = 1.25


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def aplicado_en_el_acta(workspace: str, job_ids: list) -> Optional[dict]:
    """Lo que la aceptacion automatica hizo con ESTOS fragmentos, o `None`.

    SOLO LECTURA (`mode=ro`): este modulo no escribe en `review.sqlite3`. Sin
    almacen, sin la tabla o con un error: `None` (desconocido, no cero).
    """
    if not job_ids:
        return {"entidades": 0, "relaciones": 0, "en_revision": 0, "procesados": 0}
    try:
        from knowledge_v3 import review_paths  # noqa: PLC0415

        ruta = review_paths.resolve_review_db().path
        if not ruta.is_file():
            return None
        conexion = sqlite3.connect(review_paths.sqlite_uri(ruta, "ro"), uri=True, timeout=2)
        try:
            marcas = ",".join("?" * len(job_ids))
            filas = conexion.execute(
                "SELECT estado, resumen_json FROM aceptacion_corridas "
                "WHERE workspace = ? AND job_id IN (%s)" % marcas,
                [workspace, *job_ids]).fetchall()
        finally:
            conexion.close()
    except Exception:  # noqa: BLE001 - el progreso no tumba la ingesta
        log.debug("acta de aceptacion no legible", exc_info=True)
        return None
    total = {"entidades": 0, "relaciones": 0, "en_revision": 0, "procesados": 0}
    for estado, crudo in filas:
        try:
            resumen = json.loads(crudo or "{}")
        except ValueError:
            resumen = {}
        if not isinstance(resumen, dict):
            resumen = {}
        total["procesados"] += 1
        total["en_revision"] += int(resumen.get("revisar") or 0)
        if estado == "aplicada":
            total["entidades"] += len(resumen.get("altas") or ())
            total["relaciones"] += int(resumen.get("afirmaciones_escritas") or 0)
    return total


class ControlDeLaCola:
    """`por_lotes.ControlDeLotes` sobre `jobs.db`. Vive en el proceso hijo."""

    def __init__(
        self,
        *,
        cola: str,
        job_id: str,
        raiz: str,
        workspace: str,
        payload: dict,
        plazo_s: float,
        episodios_por_lote: int,
        resultado_de_un_lote: Callable[[dict, str, int, int], dict],
        proveedor: Optional[str] = None,
        modelo: Optional[str] = None,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cola = cola
        self.job_id = job_id
        self.raiz = raiz
        self.workspace = workspace
        self.payload = dict(payload)
        self.episodios_por_lote = int(episodios_por_lote)
        self._resultado = resultado_de_un_lote
        self.proveedor = proveedor
        self.modelo = modelo
        self._reloj = reloj
        margen = max(MARGEN_FINAL_MIN_S, float(plazo_s) * FRACCION_MARGEN_FINAL)
        self._limite = reloj() + max(0.0, float(plazo_s) - margen)
        self._inicio_iso = _ahora_iso()
        #: Fragmentos registrados en ESTE intento (para el padre y las pruebas).
        self.registrados: list = []
        self.ultimo_estado: Optional[dict] = None

    # -- ControlDeLotes ------------------------------------------------------
    def hecho(self, lote_id: str) -> bool:
        try:
            return job_store.get_job(lote_id, db_path=self.cola) is not None
        except Exception:  # noqa: BLE001 - sin cola legible, se rehace (idempotente)
            log.warning("no se pudo mirar la marca del fragmento %s", lote_id)
            return False

    def queda_tiempo(self, estimado_s: Optional[float]) -> bool:
        restante = self._limite - self._reloj()
        if estimado_s is None:
            return restante > 0
        return restante > float(estimado_s) * HOLGURA_DE_LA_ESTIMACION

    def registrar_lote(self, lote_id: str, numero: int, total: int, informe: dict,
                       segundos: float) -> None:
        resultado = self._resultado(informe, lote_id, numero, total)
        resultado = {**resultado, "fragmento": {
            "de": self.raiz, "numero": numero, "total": total,
            "segundos": round(float(segundos), 1)}}
        titulo = self.payload.get("source_title") or self.payload.get("source_path") or ""
        ahora = _ahora_iso()
        job_store.create_job(
            self.workspace,
            job_type=JOB_TYPE,
            payload={**self.payload, "lote_de": self.raiz, "lote": numero, "lotes": total},
            source_path=self.payload.get("source_path"),
            db_path=self.cola,
            max_attempts=1,
            job_id=lote_id,
            status="complete",
            source_title="%s · fragmento %d/%d" % (str(titulo)[:180], numero, total),
            result_json=json.dumps(resultado, ensure_ascii=False),
            started_at=self._inicio_iso,
            finished_at=ahora,
            progress=1.0,
        )
        self._inicio_iso = ahora
        self.registrados.append(lote_id)

    def progreso(self, estado: dict) -> None:
        doc = dict(estado)
        doc["version"] = VERSION
        doc["proveedor"] = self.proveedor
        doc["modelo"] = self.modelo
        acta = aplicado_en_el_acta(self.workspace, list(doc.get("lote_ids") or ()))
        entidades = dict(doc.get("entidades") or {})
        relaciones = dict(doc.get("relaciones") or {})
        entidades["aplicadas"] = None if acta is None else acta["entidades"]
        relaciones["aplicadas"] = None if acta is None else acta["relaciones"]
        relaciones["en_revision"] = None if acta is None else acta["en_revision"]
        doc["entidades"], doc["relaciones"] = entidades, relaciones
        doc["aceptacion"] = None if acta is None else {
            "fragmentos_procesados": acta["procesados"]}
        doc["actualizado"] = _ahora_iso()
        fr = doc.get("fragmentos") or {}
        fraccion = (float(fr.get("hechos") or 0) / float(fr["total"])
                    if fr.get("total") else 0.0)
        self.ultimo_estado = doc
        try:
            job_store.update_job(
                self.job_id, db_path=self.cola, progress=round(min(1.0, fraccion), 4),
                progress_json=json.dumps(doc, ensure_ascii=False))
        except Exception:  # noqa: BLE001 - el progreso no tumba la ingesta
            log.warning("no se pudo publicar el progreso de %s", self.job_id, exc_info=True)


def fragmentos_registrados(cola: str, raiz: str) -> int:
    """Cuantas filas de fragmento de `raiz` hay ya en la cola (para el padre)."""
    try:
        filas = job_store.list_jobs(job_type=JOB_TYPE, db_path=cola)
    except Exception:  # noqa: BLE001
        return 0
    prefijo = "%s-l" % raiz
    return sum(1 for f in filas if str(f.get("job_id") or "").startswith(prefijo))


__all__ = [
    "ControlDeLaCola", "VERSION", "aplicado_en_el_acta", "fragmentos_registrados",
]
