"""Control del worker para la web: procesar un documento o una bóveda, progreso real y pausa.

Une el inventario del lector de bóvedas (qué documentos hay y en qué revisión) con la cola (qué se ha hecho). No lee
las bóvedas ni las escribe: trabaja sobre el inventario de la última pasada, que es lo que el lector ya vio ESTABLE.

- procesar un documento o una bóveda entera encola solo lo que no tiene trabajo para su revisión vigente (lo nuevo
  o cambiado): repetir la petición no duplica nada (`Cola.encolar_documento`). Un documento desaparecido o dado de
  baja no se procesa: eso lo decide una persona (`decisiones`);
- el progreso es el del checkpoint de la cola (fragmentos confirmados por el escritor), por documento y por bóveda;
  lo que no se sabe todavía (sin fragmentar) se dice como desconocido (None), nunca como cero;
- la pausa (global o por bóveda) es de la cola (`Cola.pausar` / `Cola.quitar_pausa`) y es distinta de la parada de
  emergencia, que sigue igual;
- métricas (`metricas`): las de la cola (estados, errores y avisos por código, duraciones, fragmentos) y, con el
  historial de uso de los proveedores, tokens y coste de la misma bóveda y el mismo periodo.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

from .cola import Cola
from .lector_bovedas import DESPLAZADO, LectorBovedas

EN_COLA = {"pendiente", "ejecutando"}


class ControlWorker:
    def __init__(self, lector: LectorBovedas, cola: Cola, historial: Any = None) -> None:
        """`historial`: el de uso de los proveedores (`AdministracionProveedores.historial`), para tokens y coste."""
        self.lector, self.cola, self.historial = lector, cola, historial

    def metricas(self, vault_id: str | None = None, *, desde: float | None = None,
                 hasta: float | None = None) -> dict[str, Any]:
        """`Cola.metricas` y, si hay historial, `uso`: totales y por proveedor (llamadas enviadas, con error y no
        enviadas, tokens y coste) de la misma bóveda (todas si None) y periodo (segundos desde 1970, UTC)."""
        m = self.cola.metricas(vault_id=vault_id, desde=desde, hasta=hasta)
        if self.historial is None:
            return {**m, "uso": None}

        def iso(t: float | None) -> str | None:
            return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")
        por = self.historial.resumen(por="proveedor_id", vault_id=vault_id, desde=iso(desde), hasta=iso(hasta))
        claves = ("enviadas", "errores", "no_enviadas", "tokens_entrada", "tokens_salida", "coste_eur")
        return {**m, "uso": {"totales": {k: sum(x[k] or 0 for x in por.values()) for k in claves}, "por_proveedor": por}}

    def _vigentes(self, vault_id: str) -> dict[str, dict[str, Any]]:
        """{document_id: fila del inventario} de los documentos vigentes de la bóveda."""
        return {d["document_id"]: d for d in self.lector.documentos(vault_id).values()
                if d["estado"] == "vigente" and not d["ruta"].startswith(DESPLAZADO)}

    def _encolar(self, vault_id: str, d: dict[str, Any], reabrir_cancelado: bool = True) -> tuple[str, bool]:
        return self.cola.encolar_documento(vault_id, d["directorio"], d["ruta"], d["source_hash"],
                                           document_id=d["document_id"], revision=int(d["revision"]),
                                           reabrir_cancelado=reabrir_cancelado)

    def procesar_documento(self, vault_id: str, document_id: str) -> dict[str, Any]:
        """Encola la revisión vigente del documento si aún no tiene trabajo. `resultado`: `encolado`, `ya_en_cola`,
        `ya_procesado` (su último trabajo terminó; se dice su `estado`), `no_vigente` (desaparecido o de baja) o
        `desconocido`."""
        inventario = {d["document_id"]: d for d in self.lector.documentos(vault_id).values()}
        d = inventario.get(document_id)
        base = {"vault_id": vault_id, "document_id": document_id, "en_pausa": self.cola.en_pausa(vault_id)}
        if d is None:
            return {**base, "resultado": "desconocido", "job_id": None, "estado": None}
        if d["estado"] != "vigente" or d["ruta"].startswith(DESPLAZADO):
            return {**base, "resultado": "no_vigente", "job_id": None, "estado": d["estado"]}
        job, nuevo = self._encolar(vault_id, d)
        estado = self.cola.trabajo(job)["estado"]
        resultado = "encolado" if nuevo else ("ya_en_cola" if estado in EN_COLA else "ya_procesado")
        return {**base, "resultado": resultado, "job_id": job, "estado": estado}

    def procesar_boveda(self, vault_id: str, *, incluir_cancelados: bool = False,
                        puede_ver: Callable[[str], bool] | None = None) -> dict[str, Any]:
        """Encola, de una vez, cada documento vigente de la bóveda cuya revisión aún no tiene trabajo. Devuelve los
        encolados y cuántos ya estaban en cola o procesados. Lo que una persona canceló no revive salvo con
        `incluir_cancelados=True`: se omite y consta en `omitidos_cancelados`, documento a documento y sin
        recuento. `puede_ver(document_id)`: si se da, `omitidos_cancelados` solo lleva los que quien pide puede ver
        (de los demás no queda ni el número)."""
        encolados: list[dict[str, str]] = []
        omitidos: list[dict[str, str]] = []
        ya: Counter = Counter()
        for doc_id, d in sorted(self._vigentes(vault_id).items()):
            job, nuevo = self._encolar(vault_id, d, reabrir_cancelado=incluir_cancelados)
            if nuevo:
                encolados.append({"document_id": doc_id, "job_id": job})
                continue
            estado = self.cola.trabajo(job)["estado"]
            if estado == "cancelado":
                if puede_ver is None or puede_ver(doc_id):
                    omitidos.append({"document_id": doc_id, "job_id": job})
            else:
                ya["ya_en_cola" if estado in EN_COLA else "ya_procesados"] += 1
        return {"vault_id": vault_id, "encolados": encolados, "ya_en_cola": ya["ya_en_cola"],
                "ya_procesados": ya["ya_procesados"], "omitidos_cancelados": omitidos,
                "en_pausa": self.cola.en_pausa(vault_id)}

    @staticmethod
    def _sin_trabajo(d: dict[str, Any]) -> dict[str, Any]:
        return {"document_id": d["document_id"], "source_hash": d["source_hash"], "revision": int(d["revision"]),
                "job_id": None, "ruta": d["ruta"], "estado": "sin_trabajo", "etapa": None, "requiere_decision": False,
                "ultima_incidencia": None, "trabajos": 0, "fragmentos_total": None, "fragmentos_confirmados": 0,
                "fragmentos_fallidos": None, "fragmentos_pendientes": None}

    def progreso_documento(self, vault_id: str, document_id: str) -> dict[str, Any] | None:
        """Progreso de la revisión vigente del documento (None si el inventario no lo conoce)."""
        d = {x["document_id"]: x for x in self.lector.documentos(vault_id).values()}.get(document_id)
        if d is None:
            return None
        r = self.cola.resumenes(vault_id, document_id).get((document_id, d["source_hash"], int(d["revision"])))
        return {**(r or self._sin_trabajo(d)), "ruta": d["ruta"], "inventario": d["estado"],
                "en_pausa": self.cola.en_pausa(vault_id)}

    def progreso_boveda(self, vault_id: str) -> dict[str, Any]:
        """Progreso de la bóveda: uno por documento vigente (su revisión vigente) y los totales. Los fragmentos
        suman solo los documentos ya fragmentados; `documentos_sin_fragmentar` dice cuántos faltan por saber."""
        inventario = list(self.lector.documentos(vault_id).values())
        resumenes = self.cola.resumenes(vault_id)
        docs = []
        for d in sorted(self._vigentes(vault_id).values(), key=lambda x: x["ruta"]):
            r = resumenes.get((d["document_id"], d["source_hash"], int(d["revision"])))
            docs.append({**(r or self._sin_trabajo(d)), "ruta": d["ruta"]})
        fragmentados = [x for x in docs if x["fragmentos_total"] is not None]
        return {
            "vault_id": vault_id, "en_pausa": self.cola.en_pausa(vault_id), "documentos": len(docs),
            "por_estado": dict(Counter(x["estado"] for x in docs)),
            "requieren_decision": sum(x["requiere_decision"] for x in docs),
            "desaparecidos": sum(d["estado"] == "desaparecido" for d in inventario),
            "de_baja": sum(d["estado"] == "baja" for d in inventario),
            "documentos_sin_fragmentar": len(docs) - len(fragmentados),
            "fragmentos_total": sum(x["fragmentos_total"] for x in fragmentados),
            "fragmentos_confirmados": sum(x["fragmentos_confirmados"] for x in fragmentados),
            "fragmentos_fallidos": sum(x["fragmentos_fallidos"] for x in fragmentados),
            "fragmentos_pendientes": sum(x["fragmentos_pendientes"] for x in fragmentados),
            "por_documento": docs,
        }
