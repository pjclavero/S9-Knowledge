"""Cola de ingesta y documentos desaparecidos, con el mismo filtro que lo demás.

Un trabajo cubre fragmentos que aún nadie ha clasificado: su nombre, su avance y sus errores pueden delatar
algo oculto (también en un documento público con un fragmento secreto). Por eso solo lo ve quien vería algo
SIN CLASIFICAR en ese ámbito, según `decidir_visibilidad`, y además ve el documento si ya está publicado.
Los demás ven los documentos publicados y sus fragmentos visibles (`Consultas.documentos`)."""
from __future__ import annotations

import sqlite3

from s9k_contrato.ejecucion import JobState
from s9k_contrato.ids import ambito_raiz
from s9k_integracion.cola import Cola
from s9k_integracion.escritor import modelo as M
from s9k_integracion.lector_bovedas import LectorBovedas

from .base import Base
from .instantanea import Instantanea
from .proyeccion import Proyeccion
from .vistas import DesaparecidoView, TrabajoView


class Trabajos:
    def __init__(self, cola: Cola, lector: LectorBovedas, base: Base) -> None:
        self.cola, self.lector, self.base = cola, lector, base

    # ------------------------------------------------------------- filtro
    @staticmethod
    def _visible(b: Instantanea, p: Proyeccion, ruta: str, document_id: str | None = None) -> tuple[bool, str | None]:
        """(si puede verlo, id del documento si está publicado). Lo que no está publicado aún no tiene ámbito:
        cuenta como sin clasificar en la raíz."""
        docs = {d["id"]: d for d in [b.nodo(M.DOCUMENTO, document_id), *b.por_ruta(ruta)] if d is not None}
        if not docs:
            return p.sin_clasificar_visible(b.vault_id, ambito_raiz(b.vault_id)), None
        ve = all(i in p.fuentes and p.sin_clasificar_visible(b.vault_id, d["ambito_id"]) for i, d in docs.items())
        return ve, document_id if document_id in docs else min(docs)

    # ------------------------------------------------------------- vistas
    def trabajos(self, b: Instantanea, p: Proyeccion) -> list[TrabajoView]:
        with self.cola._con() as c:
            filas = [dict(f) for f in c.execute("SELECT * FROM trabajos WHERE vault_id=? ORDER BY creado, job_id", (b.vault_id,))]
        continuados = {f["continuacion_de"] for f in filas}
        res = []
        for f in filas:
            ve, doc = self._visible(b, p, f["ruta"], f["document_id"])
            if ve:
                res.append(TrabajoView(ruta=f["ruta"], document_id=doc, progreso=self.cola.progreso(f["job_id"]),
                                       requiere_decision=bool(f["requiere_decision"]) and f["job_id"] not in continuados))
        return res

    def desaparecidos(self, b: Instantanea, p: Proyeccion) -> list[DesaparecidoView]:
        """Ausentes del origen sobre los que nadie ha decidido. Su conocimiento sigue publicado."""
        with self.base.leer() as c:
            resueltos = {(r["ruta"], r["source_hash"]) for r in c.execute(
                "SELECT ruta, source_hash FROM desaparecidos WHERE vault_id=?", (b.vault_id,))}
        res = []
        for ruta, d in sorted(self.lector.documentos(b.vault_id).items()):
            if d["estado"] == "desaparecido" and (ruta, d["source_hash"]) not in resueltos:
                ve, doc = self._visible(b, p, ruta)
                if ve:
                    res.append(DesaparecidoView(ruta=ruta, document_id=doc))
        return res

    def resolver_desaparecido(self, c: sqlite3.Connection, vault_id: str, ruta: str, decision: str) -> None:
        d = self.lector.documentos(vault_id)[ruta]
        c.execute("INSERT OR IGNORE INTO desaparecidos VALUES (?,?,?,?)", (vault_id, ruta, d["source_hash"], decision))


#: Un trabajo se puede reanudar si terminó a medias, y cancelar si no ha terminado.
REANUDABLES = frozenset({JobState.parcial, JobState.fallido})
CANCELABLES = frozenset({JobState.pendiente, JobState.ejecutando})
