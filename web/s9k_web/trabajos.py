"""Cola de ingesta y documentos desaparecidos, con el mismo filtro que lo demás.

Un trabajo cubre fragmentos que aún nadie ha clasificado: su nombre, su avance y sus errores pueden delatar
algo oculto (también en un documento público con un fragmento secreto). Por eso solo lo ve quien vería algo
SIN CLASIFICAR en ese ámbito, según `decidir_visibilidad`, y además ve el documento si ya está publicado.
Los demás ven los documentos publicados y sus fragmentos visibles (`Consultas.documentos`)."""
from __future__ import annotations

from collections import Counter
from typing import Any, Collection

from s9k_contrato.ejecucion import JobState
from s9k_contrato.ids import ambito_raiz
from s9k_integracion.cola import Cola
from s9k_integracion.control_worker import ControlWorker
from s9k_integracion.decisiones import Decisiones, RetiradaDeFuentes
from s9k_integracion.escritor import modelo as M
from s9k_integracion.lector_bovedas import DESPLAZADO, LectorBovedas

from .instantanea import Instantanea
from .proyeccion import Proyeccion
from .textos import LEVANTAR_PARADA, REGRESO_DISTINTO, REGRESO_IGUAL
from .vistas import (DesaparecidoView, IncidenciaView, OmitidoView, ParadasView, ParadaView, PausaView, ProgresoBovedaView, ProgresoDocumentoView,
                     RegresoView, TrabajoView)

#: Más de las que caben: se piden todas y se corta después de filtrar, o faltarían tantas como hay ocultas.
_TODAS = 2**31


class Trabajos:
    def __init__(self, cola: Cola, lector: LectorBovedas, escritor: RetiradaDeFuentes, historial: Any = None, espera_s: float = 60.0) -> None:
        """`historial`: el de uso de los proveedores, para que `metricas` lleve tokens y coste. `espera_s`: lo que
        descansa el worker entre dos pasadas."""
        self._silencio_s = max(300.0, 3 * espera_s)
        self.cola, self.lector, self.decisiones = cola, lector, Decisiones(lector, cola, escritor)
        self.control = ControlWorker(lector, cola, historial)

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

    def _inventario(self, b: Instantanea, p: Proyeccion) -> dict[str, str]:
        """{document_id: ruta} de los documentos del origen que puede ver, estén o no publicados."""
        res = {}
        for d in self.lector.documentos(b.vault_id).values():
            ruta = d["ruta_anterior"] if d["ruta"].startswith(DESPLAZADO) else d["ruta"]
            if self._visible(b, p, ruta, d["document_id"])[0]:
                res[d["document_id"]] = ruta
        return res

    @staticmethod
    def _progreso(d: dict[str, Any], ruta: str, vigente: bool) -> ProgresoDocumentoView:
        return ProgresoDocumentoView(ruta=ruta, vigente=vigente, **{k: d[k] for k in ProgresoDocumentoView.model_fields if k not in ("ruta", "vigente")})

    def progreso_documento(self, b: Instantanea, p: Proyeccion, document_id: str) -> ProgresoDocumentoView | None:
        ruta = self._inventario(b, p).get(document_id)
        d = self.control.progreso_documento(b.vault_id, document_id) if ruta is not None else None
        return None if d is None else self._progreso(d, ruta, d["inventario"] == "vigente" and not d["ruta"].startswith(DESPLAZADO))

    def progreso_boveda(self, b: Instantanea, p: Proyeccion) -> ProgresoBovedaView:
        """Los totales se suman aquí: los del control cuentan también lo que este lector no ve."""
        r, vistos = self.control.progreso_boveda(b.vault_id), self._inventario(b, p)
        docs = [self._progreso(d, vistos[d["document_id"]], True) for d in r["por_documento"] if d["document_id"] in vistos]
        hechos = [d for d in docs if d.fragmentos_total is not None]
        return ProgresoBovedaView(
            en_pausa=r["en_pausa"], documentos=len(docs), por_estado=dict(Counter(d.estado for d in docs)),
            requieren_decision=sum(d.requiere_decision for d in docs), documentos_sin_fragmentar=len(docs) - len(hechos),
            **{k: sum(getattr(d, k) or 0 for d in hechos)
               for k in ("fragmentos_total", "fragmentos_confirmados", "fragmentos_fallidos", "fragmentos_pendientes")}, por_documento=docs)

    def incidencias(self, b: Instantanea, p: Proyeccion, codigo: str | None, desde: float | None, hasta: float | None,
                    limite: int) -> list[IncidenciaView]:
        res = []
        for x in self.cola.incidencias(vault_id=b.vault_id, codigo=codigo, desde=desde, hasta=hasta, limite=_TODAS):
            ve, doc = self._visible(b, p, x["ruta"], x["document_id"])
            if ve:
                res.append(IncidenciaView(job_id=x["job_id"], document_id=doc, ruta=x["ruta"], estado=x["estado"],
                                          requiere_decision=x["requiere_decision"], codigo=x["code"], severidad=x["severidad"],
                                          mensaje_es=x["message_es"], instante=x["actualizado"]))
        return res[:limite]

    def pausas(self, vault_id: str | None) -> list[PausaView]:
        """Sin bóveda, todas; con ella, la suya y la de toda la cola, de la que no se dice quién ni por qué."""
        return [PausaView(vault_id=x["vault_id"], desde=x["momento"],
                          **({} if vault_id is not None and x["vault_id"] is None else {"autor": x["autor"], "motivo": x["motivo"]}))
                for x in self.cola.pausas() if vault_id is None or x["vault_id"] in (None, vault_id)]

    def desaparecidos(self, b: Instantanea, p: Proyeccion) -> list[DesaparecidoView]:
        """Ausentes del origen sobre los que nadie ha decidido. Su conocimiento sigue publicado."""
        res = []
        for d in self.lector.documentos(b.vault_id).values():
            ruta = d["ruta_anterior"] if d["ruta"].startswith(DESPLAZADO) else d["ruta"]      # otro documento ocupa la suya
            if d["estado"] == "desaparecido" and self._visible(b, p, ruta, d["document_id"])[0]:
                res.append(DesaparecidoView(ruta=ruta, document_id=d["document_id"]))
        return sorted(res, key=lambda v: (v.ruta, v.document_id))

    def omitidos(self, b: Instantanea, p: Proyeccion) -> list[OmitidoView]:
        """Lo que no se puede leer de su carpeta. Su nombre puede contar algo: el mismo filtro que la cola."""
        return [OmitidoView(**x) for x in self.lector.omitidos(b.vault_id) if self._visible(b, p, x["ruta"])[0]]

    def carpetas_omitidas(self) -> list[OmitidoView]:
        """Las carpetas que no pueden ser una bóveda. Lanza `OSError` si el montaje no contesta."""
        return [OmitidoView(ruta=x.ruta, motivo=x.motivo) for x in self.lector.bovedas()[1]]

    def salud(self) -> dict[str, Any]:
        """Del worker. Mientras lee un documento largo no hay pasadas: entonces cuenta su latido. Con una parada en pie sigue dando señales, porque
        el sistema lo arranca cada minuto y vuelve a salir: eso no es estar en marcha. Al levantarla, lo está cuando da una señal posterior."""
        paradas, pasada, marcha = self.cola.paradas(), self.lector.ultima_pasada(), self.cola.trabajos(estado=JobState.ejecutando)
        senal = max([*([pasada["acabada"]] if pasada else []), *(t["latido"] for t in marcha if t["latido"] is not None),
                     *(x["momento"] for x in paradas)], default=None)       # la parada la puso él: también es una señal
        levantada = max((x["momento"] for x in self.cola.registro_decisiones() if x["accion"] == "levantar_parada"), default=None)

        def hace_poco(momento: float | None) -> bool:
            return momento is not None and self.cola.reloj() - momento <= self._silencio_s
        volviendo = hace_poco(levantada) and (senal is None or senal <= levantada)
        return {"ultima_senal": senal, "worker_vivo": hace_poco(senal), "detenido": "parada" if paradas else "volviendo" if volviendo else None,
                "leyendo": len(marcha), "ultima_pasada": pasada["acabada"] if pasada else None,
                "avisos": [OmitidoView(ruta=x["vault_id"], motivo=x["motivo"]) for x in pasada["avisos"]] if pasada else []}

    def carpetas(self) -> str:
        """Cómo está la carpeta de las bóvedas. Sin el servidor de ficheros puede tardar mucho. Vacía no es que se lea bien: así se queda el
        punto de montaje cuando no hay nada montado en él."""
        try:
            return "se_lee" if self.lector.bovedas()[0] else "vacia"
        except OSError:
            return "no_se_lee"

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
        """`huella`: el contenido que se le enseñó. Se compara en la transacción que lo decide: `RegresoCambiado`."""
        hacer = self.decisiones.readmitir if readmitir else self.decisiones.mantener_baja
        hacer(vault_id, v.document_id, autor=autor, motivo=motivo, huella=v.huella)

    def descartar(self, v: TrabajoView, autor: str, motivo: str) -> None:
        """No continuarlo. Lo que ya publicó se queda."""
        self.cola.resolver_decision(v.progreso.job_id, autor=autor, motivo=motivo)


#: Un trabajo se puede reanudar si terminó a medias, y cancelar si no ha terminado.
REANUDABLES = frozenset({JobState.parcial, JobState.fallido})
CANCELABLES = frozenset({JobState.pendiente, JobState.ejecutando})
