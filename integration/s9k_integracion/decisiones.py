"""Decisiones humanas pendientes de la ingesta: documentos desaparecidos y trabajos que requieren decisión.

Funciones de consulta y resolución que la web expondrá después. Toda resolución exige autor y motivo y queda
en un registro de solo inserción (tabla `decisiones` del inventario), también cuando falla.

- `confirmar_baja`: el documento desapareció del origen y una persona confirma que se va. El escritor retira
  su fuente (puerto `RetiradaDeFuentes`); el inventario lo marca `baja`. Nunca se borra nada en el origen.
- `conservar`: el conocimiento publicado se queda aunque el documento ya no esté; deja de estar pendiente.
- `reanudar`: un trabajo detenido (p. ej. por una parada de emergencia) se continúa con lo que falte. Es la
  única vía para relanzarlo: la cola nunca lo reclama sola.
- `levantar_parada`: tras una parada de emergencia la cola entera queda detenida; solo esto la vuelve a abrir.
"""
from __future__ import annotations

import json
import time
from typing import Any, Protocol

from .cola import Cola
from .errores import ConfiguracionInvalida
from .lector_bovedas import LectorBovedas

ESQUEMA = """
CREATE TABLE IF NOT EXISTS decisiones (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    momento REAL NOT NULL,
    autor TEXT NOT NULL,
    accion TEXT NOT NULL,
    objeto TEXT NOT NULL,
    motivo TEXT NOT NULL,
    resultado TEXT NOT NULL,
    detalle TEXT NOT NULL DEFAULT '{}'
);
CREATE TRIGGER IF NOT EXISTS decisiones_sin_cambios BEFORE UPDATE ON decisiones
BEGIN SELECT RAISE(ABORT, 'el registro de decisiones no se modifica'); END;
CREATE TRIGGER IF NOT EXISTS decisiones_sin_borrado BEFORE DELETE ON decisiones
BEGIN SELECT RAISE(ABORT, 'el registro de decisiones no se borra'); END;
"""


class RetiradaDeFuentes(Protocol):
    """Lo implementa el escritor (B06): retira del conocimiento publicado la fuente `document_id` (sus
    evidencias dejan de sostener afirmaciones) sin tocar el documento de origen. Idempotente."""

    def retirar_fuente(self, vault_id: str, document_id: str, *, autor: str, motivo: str) -> Any: ...


def _texto(nombre: str, v: str, maximo: int) -> str:
    v = (v or "").strip()
    if not v or len(v) > maximo:
        raise ConfiguracionInvalida(f"{nombre}: obligatorio y de como mucho {maximo} caracteres")
    return v


class Decisiones:
    def __init__(self, lector: LectorBovedas, cola: Cola, escritor: RetiradaDeFuentes | None = None,
                 reloj=time.time) -> None:
        self.lector, self.cola, self.escritor, self.reloj = lector, cola, escritor, reloj
        with self.lector._con() as c:
            c.executescript(ESQUEMA)

    # ------------------------------------------------------------------ consulta
    def pendientes(self) -> dict[str, list[dict[str, Any]]]:
        with self.lector._con() as c:
            desap = [dict(f) for f in c.execute(
                "SELECT vault_id, document_id, ruta, source_hash, actualizado AS desde FROM documentos"
                " WHERE estado='desaparecido' ORDER BY vault_id, ruta")]
        trabajos = []
        for t in self.cola.trabajos(requiere_decision=True):
            inc = json.loads(t["incidencias_json"])
            trabajos.append({"job_id": t["job_id"], "vault_id": t["vault_id"], "ruta": t["ruta"],
                             "document_id": t["document_id"], "estado": t["estado"],
                             "motivo": inc[-1]["code"] if inc else None, "desde": t["terminado"]})
        return {"desaparecidos": desap, "trabajos": trabajos,
                "parada": [p] if (p := self.cola.parada()) else []}

    def registro(self) -> list[dict[str, Any]]:
        with self.lector._con() as c:
            return [{**dict(f), "detalle": json.loads(f["detalle"])}
                    for f in c.execute("SELECT * FROM decisiones ORDER BY n")]

    # ------------------------------------------------------------------ resolución
    def _anotar(self, autor: str, accion: str, objeto: str, motivo: str, resultado: str, **detalle: Any) -> None:
        with self.lector._con() as c:
            c.execute("INSERT INTO decisiones (momento, autor, accion, objeto, motivo, resultado, detalle)"
                      " VALUES (?,?,?,?,?,?,?)", (self.reloj(), autor, accion, objeto, motivo, resultado,
                                                  json.dumps(detalle, ensure_ascii=False)))

    def _desaparecido(self, vault_id: str, document_id: str) -> dict[str, Any]:
        with self.lector._con() as c:
            f = c.execute("SELECT * FROM documentos WHERE vault_id=? AND document_id=?",
                          (vault_id, document_id)).fetchone()
        if f is None or f["estado"] != "desaparecido":
            raise ConfiguracionInvalida("solo se decide sobre un documento señalado como desaparecido")
        return dict(f)

    def _marcar(self, vault_id: str, document_id: str, estado: str) -> bool:
        with self.lector._con() as c:
            return c.execute("UPDATE documentos SET estado=?, actualizado=? WHERE vault_id=? AND document_id=?"
                             " AND estado='desaparecido'", (estado, self.reloj(), vault_id, document_id)).rowcount > 0

    def confirmar_baja(self, vault_id: str, document_id: str, *, autor: str, motivo: str) -> dict[str, Any]:
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        d = self._desaparecido(vault_id, document_id)
        if self.escritor is None:
            raise ConfiguracionInvalida("confirmar una baja necesita el escritor (retirada de fuentes)")
        try:
            recibo = self.escritor.retirar_fuente(vault_id, document_id, autor=autor, motivo=motivo)
        except Exception as exc:
            # La baja no se marca: el conocimiento sigue publicado y la decisión sigue pendiente.
            self._anotar(autor, "confirmar_baja", document_id, motivo, "error", vault_id=vault_id,
                         ruta=d["ruta"], error=type(exc).__name__)
            raise
        self._marcar(vault_id, document_id, "baja")
        self._anotar(autor, "confirmar_baja", document_id, motivo, "hecho", vault_id=vault_id, ruta=d["ruta"],
                     recibo=str(getattr(recibo, "receipt_id", recibo)))
        return {"document_id": document_id, "estado": "baja"}

    def conservar(self, vault_id: str, document_id: str, *, autor: str, motivo: str) -> dict[str, Any]:
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        d = self._desaparecido(vault_id, document_id)
        self._marcar(vault_id, document_id, "conservado")
        self._anotar(autor, "conservar", document_id, motivo, "hecho", vault_id=vault_id, ruta=d["ruta"])
        return {"document_id": document_id, "estado": "conservado"}

    def levantar_parada(self, *, autor: str, motivo: str) -> dict[str, Any]:
        """La cola detenida por una parada de emergencia vuelve a admitir trabajo (decisión humana)."""
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        p = self.cola.levantar_parada(autor=autor, motivo=motivo)
        if p is None:
            raise ConfiguracionInvalida("la cola no está detenida")
        self._anotar(autor, "levantar_parada", p["job_id"] or "cola", motivo, "hecho", parada=p["motivo"])
        return {"parada": p["motivo"], "estado": "levantada"}

    def reanudar(self, job_id: str, *, autor: str, motivo: str) -> dict[str, Any]:
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        t = self.cola.trabajo(job_id)
        if not t["requiere_decision"]:
            raise ConfiguracionInvalida("ese trabajo no está pendiente de una decisión")
        # Primero la continuación (idempotente) y después se cierra la decisión: un corte entre los dos pasos
        # se repara repitiendo la orden, sin duplicar la continuación.
        nuevo = self.cola.reanudar(job_id)
        self.cola.resolver_decision(job_id)
        self._anotar(autor, "reanudar", job_id, motivo, "hecho", continuacion=nuevo)
        return {"job_id": job_id, "continuacion": nuevo}
