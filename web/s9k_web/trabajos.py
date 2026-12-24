"""Cola de ingesta y documentos desaparecidos, con el mismo filtro que lo demás.

Un trabajo cubre fragmentos que aún nadie ha clasificado: su nombre, su avance y sus errores pueden delatar
algo oculto (también en un documento público con un fragmento secreto). Por eso solo lo ve quien vería algo
SIN CLASIFICAR en ese ámbito, según `decidir_visibilidad`, y además ve el documento si ya está publicado.
Los demás ven los documentos publicados y sus fragmentos visibles (`Consultas.documentos`)."""
from __future__ import annotations

import inspect
from typing import Collection

from s9k_contrato.ejecucion import JobState
from s9k_contrato.ids import ambito_raiz
from s9k_integracion.cola import Cola
from s9k_integracion.decisiones import Decisiones, RetiradaDeFuentes
from s9k_integracion.escritor import modelo as M
from s9k_integracion.lector_bovedas import DESPLAZADO, LectorBovedas

from .instantanea import Instantanea
from .proyeccion import Proyeccion
from .textos import LEVANTAR_PARADA, REGRESO_DISTINTO, REGRESO_IGUAL
from .vistas import DesaparecidoView, ParadasView, ParadaView, RegresoView, TrabajoView


class Trabajos:
    def __init__(self, cola: Cola, lector: LectorBovedas, escritor: RetiradaDeFuentes) -> None:
        self.cola, self.lector, self.decisiones = cola, lector, Decisiones(lector, cola, escritor)

    # ------------------------------------------------------------- filtro
    @staticmethod
    def _visible(b: Instantanea, p: Proyeccion, ruta: str, document_id: str | None = None) -> tuple[bool, str | None]:
        """(si puede verlo, id del documento si está publicado). Lo que no está publicado aún no tiene ámbito:
        cuenta como sin clasificar en la raíz."""
        docs = {d["id"]: d for d in [b.nodo(M.DOCUMENTO, document_id), *b.por_ruta(ruta)] if d is not None}
        if not docs:
            return p.sin_clasificar_visible(b.vault_id, ambito_raiz(b.vault_id)), None
        ve = all(p.veria_documento(i) and p.sin_clasificar_visible(b.vault_id, d["ambito_id"]) for i, d in docs.items())
        return ve, document_id if document_id in docs else min(docs)

    # ------------------------------------------------------------- vistas
    def trabajos(self, b: Instantanea, p: Proyeccion) -> list[TrabajoView]:
        res = []
        for f in self.cola.trabajos():
            ve, doc = self._visible(b, p, f["ruta"], f["document_id"]) if f["vault_id"] == b.vault_id else (False, None)
            if ve:
                res.append(TrabajoView(ruta=f["ruta"], document_id=doc, progreso=self.cola.progreso(f["job_id"]),
                                       requiere_decision=bool(f["requiere_decision"])))
        return res

    def desaparecidos(self, b: Instantanea, p: Proyeccion) -> list[DesaparecidoView]:
        """Ausentes del origen sobre los que nadie ha decidido. Su conocimiento sigue publicado."""
        res = []
        for d in self.lector.documentos(b.vault_id).values():
            ruta = d["ruta_anterior"] if d["ruta"].startswith(DESPLAZADO) else d["ruta"]      # otro documento ocupa la suya
            if d["estado"] == "desaparecido" and self._visible(b, p, ruta, d["document_id"])[0]:
                res.append(DesaparecidoView(ruta=ruta, document_id=d["document_id"]))
        return sorted(res, key=lambda v: (v.ruta, v.document_id))

    def regresos(self, b: Instantanea, p: Proyeccion) -> list[RegresoView]:
        """Dados de baja que han vuelto. Lo que traen aún no lo ha clasificado nadie: el mismo filtro que la cola."""
        res = []
        for r in self.decisiones.pendientes()["regresos"]:
            if r["vault_id"] == b.vault_id and self._visible(b, p, r["ruta"], r["document_id"])[0]:
                d = b.nodo(M.DOCUMENTO, r["document_id"])
                res.append(RegresoView(ruta=r["ruta"], document_id=r["document_id"], huella=r["source_hash"], mismo_contenido=r["mismo_contenido"],
                                       ambito_id=d["ambito_id"] if d is not None else ambito_raiz(b.vault_id),
                                       aviso_es=REGRESO_IGUAL if r["mismo_contenido"] else REGRESO_DISTINTO))
        return res

    def paradas(self) -> ParadasView | None:
        ps = self.decisiones.pendientes()["parada"]
        return ParadasView(paradas=[ParadaView(n=x["n"], motivo=x["motivo"], job_id=x["job_id"], desde=x["momento"]) for x in ps],
                           aviso_es=LEVANTAR_PARADA) if ps else None

    def levantar(self, vistas: Collection[int], autor: str, motivo: str) -> None:
        """La cola comprueba, en la transacción que las levanta, que `vistas` son todas las que siguen en pie."""
        self.decisiones.levantar_parada(autor=autor, motivo=motivo, vistas=vistas)

    # ------------------------------------------------------------- decisiones (ya autorizadas por `ordenes`)
    def reanudar(self, v: TrabajoView, autor: str, motivo: str) -> None:
        self.decisiones.reanudar(v.progreso.job_id, autor=autor, motivo=motivo)

    def resolver_regreso(self, vault_id: str, v: RegresoView, readmitir: bool, autor: str, motivo: str) -> None:
        """`huella`: el contenido que se le enseñó, para que se compare en la transacción que lo decide. Mientras la integración no
        la admita, solo vale la comparación previa de `ordenes`."""
        hacer = self.decisiones.readmitir if readmitir else self.decisiones.mantener_baja
        visto = {"huella": v.huella} if "huella" in inspect.signature(hacer).parameters else {}
        hacer(vault_id, v.document_id, autor=autor, motivo=motivo, **visto)

    def descartar(self, v: TrabajoView, autor: str, motivo: str) -> None:
        """No continuarlo. Lo que ya publicó se queda."""
        self.cola.resolver_decision(v.progreso.job_id, autor=autor, motivo=motivo)


#: Un trabajo se puede reanudar si terminó a medias, y cancelar si no ha terminado.
REANUDABLES = frozenset({JobState.parcial, JobState.fallido})
CANCELABLES = frozenset({JobState.pendiente, JobState.ejecutando})
