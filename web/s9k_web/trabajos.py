"""Cola de ingesta y documentos desaparecidos, con el mismo filtro que lo demás.

Un trabajo cubre fragmentos que aún nadie ha clasificado: su nombre, su avance y sus errores pueden delatar
algo oculto (también en un documento público con un fragmento secreto). Por eso solo lo ve quien vería algo
SIN CLASIFICAR en ese ámbito, según `decidir_visibilidad`, y además ve el documento si ya está publicado.
Los demás ven los documentos publicados y sus fragmentos visibles (`Consultas.documentos`)."""
from __future__ import annotations

from s9k_contrato.ejecucion import JobState
from s9k_contrato.ids import ambito_raiz
from s9k_integracion.cola import Cola
from s9k_integracion.decisiones import Decisiones, RetiradaDeFuentes
from s9k_integracion.escritor import modelo as M
from s9k_integracion.lector_bovedas import DESPLAZADO, LectorBovedas

from .errores import OrdenNoAplicable
from .instantanea import Instantanea
from .proyeccion import Proyeccion
from .textos import LEVANTAR_PARADA
from .vistas import DesaparecidoView, ParadaView, TrabajoView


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
        ve = all(i in p.fuentes and p.sin_clasificar_visible(b.vault_id, d["ambito_id"]) for i, d in docs.items())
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

    def parada(self) -> ParadaView | None:
        p = self.cola.parada()
        return ParadaView(desde=p["momento"], motivo=p["motivo"], aviso_es=LEVANTAR_PARADA) if p else None

    def levantar(self, desde: float, autor: str, motivo: str) -> None:
        """Solo la parada que empezó en `desde`."""
        # PENDIENTE de `cola.py`: comparar `desde` en la transacción que la levanta. Hasta entonces, entre esta comprobación y
        # el borrado podría entrar otra parada. Al llegar la función nueva, se le pasa `desde` y se quita la comprobación.
        p = self.cola.parada()
        if p is None or p["momento"] != desde:
            raise OrdenNoAplicable
        self.decisiones.levantar_parada(autor=autor, motivo=motivo)

    # ------------------------------------------------------------- decisiones (ya autorizadas por `ordenes`)
    def reanudar(self, v: TrabajoView, autor: str, motivo: str) -> None:
        self.decisiones.reanudar(v.progreso.job_id, autor=autor, motivo=motivo)

    def descartar(self, v: TrabajoView, autor: str, motivo: str) -> None:
        """No continuarlo. Lo que ya publicó se queda."""
        self.cola.resolver_decision(v.progreso.job_id, autor=autor, motivo=motivo)


#: Un trabajo se puede reanudar si terminó a medias, y cancelar si no ha terminado.
REANUDABLES = frozenset({JobState.parcial, JobState.fallido})
CANCELABLES = frozenset({JobState.pendiente, JobState.ejecutando})
