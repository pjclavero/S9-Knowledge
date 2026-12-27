"""Decisiones humanas pendientes de la ingesta: documentos desaparecidos y trabajos que requieren decisión.

Funciones de consulta y resolución que la web expondrá después. Toda resolución exige autor y motivo y queda
en un registro de solo inserción, en la MISMA transacción que la aplica: tabla `decisiones` del inventario para
los documentos y `decisiones_cola` de la cola para los trabajos. Un intento fallido también se anota.

- `confirmar_baja`: el documento desapareció del origen y una persona confirma que se va. El escritor retira
  su fuente (puerto `RetiradaDeFuentes`); el inventario lo marca `baja`. Nunca se borra nada en el origen.
- `conservar`: el conocimiento publicado se queda aunque el documento ya no esté; deja de estar pendiente.
- `reanudar`: un trabajo parcial o fallido (parada de emergencia, reintentos agotados, sin progreso…) se continúa
  con lo que falte. Es la única vía para relanzarlo: la cola nunca lo reclama sola.
- `confirmar_baja` mira antes el disco: con el documento en su ruta o la bóveda sin montar, no hay baja.
- `readmitir` / `mantener_baja`: un documento dado de baja ha vuelto a su bóveda; hasta que alguien decida, ni se ve ni
  se procesa. Se decide sobre la `huella` que se enseñó (`source_hash` de `pendientes()["regresos"]`); si ya es otra,
  `RegresoCambiado`. «El mismo contenido» es el PUBLICADO, no el último que vio el inventario: ese pudo no publicarse.
- `levantar_parada`: tras una parada de emergencia la cola entera queda detenida; solo esto la vuelve a abrir, y solo
  si quien lo decide ha visto todas las que siguen en pie.
"""
from __future__ import annotations

import json
import time
from typing import Any, Collection, Protocol, Sequence

from s9k_contrato.ejecucion import JobState

from .cola import Cola, ParadasSinVer
from .errores import ConfiguracionInvalida, RegresoCambiado, es_pasajero
from .lector_bovedas import DESPLAZADO, LectorBovedas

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

    def retirar_fuente(self, vault_id: str, document_id: str, *, autor: str, motivo: str, lectores: Sequence[Any] | None = None) -> Any: ...

    def hash_publicado(self, vault_id: str, document_id: str) -> str | None:
        """El del contenido que volvería a verse con `reponer_fuente`; `None` si no consta."""
        ...

    def reponer_fuente(self, vault_id: str, document_id: str, *, autor: str, motivo: str) -> Any:
        """Vuelve con el mismo contenido: todo queda como antes de la baja. Idempotente."""
        ...

    def admitir_version(self, vault_id: str, document_id: str, desde_revision: int, *, autor: str, motivo: str) -> Any:
        """Vuelve con otro: admite esa versión, sin devolver nada de lo anterior. Idempotente."""
        ...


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
            desap = [{**dict(f), "ruta": f["ruta_anterior"] if f["ruta"].startswith(DESPLAZADO) else f["ruta"]}
                     for f in c.execute("SELECT vault_id, document_id, ruta, ruta_anterior, source_hash,"
                                        " actualizado AS desde FROM documentos WHERE estado='desaparecido'"
                                        " ORDER BY vault_id, ruta")]
            for d in desap:
                d.pop("ruta_anterior")
            regresos = [dict(f) for f in c.execute(
                "SELECT vault_id, document_id, ruta, regreso_hash AS source_hash,"
                " actualizado AS desde FROM documentos WHERE estado='baja' AND regreso_pendiente=1 ORDER BY vault_id, ruta")]
        for r in regresos:
            r["mismo_contenido"] = self._es_lo_publicado(r["vault_id"], r["document_id"], r["source_hash"])
        trabajos = []
        for t in self.cola.trabajos(requiere_decision=True):
            inc = json.loads(t["incidencias_json"])
            trabajos.append({"job_id": t["job_id"], "vault_id": t["vault_id"], "ruta": t["ruta"],
                             "document_id": t["document_id"], "estado": t["estado"],
                             "motivo": inc[-1]["code"] if inc else None, "desde": t["terminado"]})
        return {"desaparecidos": desap, "regresos": regresos, "trabajos": trabajos,
                "parada": self.cola.paradas(),
                "escritor": self.lector.pendientes_escritor()}

    def registro(self) -> list[dict[str, Any]]:
        """Decisiones sobre documentos (inventario) y sobre la cola, en orden de tiempo."""
        with self.lector._con() as c:
            docs = [{**dict(f), "detalle": json.loads(f["detalle"])}
                    for f in c.execute("SELECT * FROM decisiones ORDER BY n")]
        return sorted(docs + self.cola.registro_decisiones(), key=lambda d: (d["momento"], d["accion"]))

    # ------------------------------------------------------------------ resolución
    def _anotar(self, autor: str, accion: str, objeto: str, motivo: str, resultado: str, *, c=None,
                **detalle: Any) -> None:
        """Con `c`, dentro de la transacción de quien aplica la decisión (decisión y registro, juntos o ninguno)."""
        if c is None:
            with self.lector._con() as c2:
                return self._anotar(autor, accion, objeto, motivo, resultado, c=c2, **detalle)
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

    def _marcar(self, c, vault_id: str, document_id: str, estado: str) -> bool:
        return c.execute("UPDATE documentos SET estado=?, actualizado=? WHERE vault_id=? AND document_id=?"
                         " AND estado='desaparecido'", (estado, self.reloj(), vault_id, document_id)).rowcount > 0

    def confirmar_baja(self, vault_id: str, document_id: str, *, autor: str, motivo: str,
                       lectores: Sequence[Any] | None = None) -> dict[str, Any]:
        """`lectores`: con qué ojos mira quien la confirma, para el escritor. `siguen_revelados`: lo que dice su recibo de lo que alguien sigue
        leyendo porque se le reveló, de lo que ve quien la confirma; vacío si no se dan."""
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        d = self._desaparecido(vault_id, document_id)
        if self.escritor is None:
            raise ConfiguracionInvalida("confirmar una baja necesita el escritor (retirada de fuentes)")
        # Antes de retirar nada se mira el disco: con el montaje caído o el documento en su sitio, no hay baja.
        en_disco = self.lector.en_disco(vault_id, document_id)
        if en_disco != "ausente":
            raise ConfiguracionInvalida("no se confirma la baja: " + ("el documento sigue en su ruta"
                                        if en_disco == "presente" else "la bóveda no está disponible"))
        # Una sola operación, con los dos bloqueos en el mismo orden que el lector (inventario y después cola):
        # - inventario bloqueado: el lector no puede ver volver el documento entre la retirada y la marca de baja
        #   (si vuelve, lo verá después como regreso de una baja, que decide una persona);
        # - cola bloqueada y sin trabajos del documento en marcha: ninguno publica después de la retirada, y los
        #   pendientes se cancelan junto con ella.
        # Si algo falla, no queda nada a medias: ni marca de baja ni cancelaciones.
        def retirar():
            return self.escritor.retirar_fuente(vault_id, document_id, autor=autor, motivo=motivo,
                                                **({} if lectores is None else {"lectores": lectores}))
        try:
            with self.lector._con() as c:
                c.execute("BEGIN IMMEDIATE")
                if not self._marcar(c, vault_id, document_id, "baja"):
                    raise ConfiguracionInvalida("no se confirma la baja: el documento ya no está desaparecido")
                hecho, recibo = (self.cola.baja_documento(vault_id, document_id, retirar) if self.cola is not None
                                 else (True, retirar()))
                if not hecho:
                    raise ConfiguracionInvalida("no se confirma la baja: hay un trabajo del documento en marcha; "
                                                "repítela cuando termine (no se ha tocado nada)")
                self._anotar(autor, "confirmar_baja", document_id, motivo, "hecho", c=c, vault_id=vault_id,
                             ruta=d["ruta"], recibo=str(getattr(recibo, "receipt_id", recibo)))
        except ConfiguracionInvalida:
            raise
        except Exception as exc:
            # La baja no se marca: el conocimiento sigue publicado y la decisión sigue pendiente.
            self._anotar(autor, "confirmar_baja", document_id, motivo, "error", vault_id=vault_id,
                         ruta=d["ruta"], error=type(exc).__name__)
            raise
        return {"document_id": document_id, "estado": "baja",
                "siguen_revelados": {} if lectores is None else dict(getattr(recibo, "siguen_revelados", None) or {})}

    def conservar(self, vault_id: str, document_id: str, *, autor: str, motivo: str) -> dict[str, Any]:
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        d = self._desaparecido(vault_id, document_id)
        with self.lector._con() as c:            # decisión y registro en una transacción
            self._marcar(c, vault_id, document_id, "conservado")
            self._anotar(autor, "conservar", document_id, motivo, "hecho", c=c, vault_id=vault_id, ruta=d["ruta"])
        return {"document_id": document_id, "estado": "conservado"}

    def _regreso(self, vault_id: str, document_id: str) -> dict[str, Any]:
        with self.lector._con() as c:
            f = c.execute("SELECT * FROM documentos WHERE vault_id=? AND document_id=?", (vault_id, document_id)).fetchone()
        if f is None or f["estado"] != "baja" or not f["regreso_hash"]:
            raise ConfiguracionInvalida("solo se decide sobre un documento dado de baja que ha vuelto a su bóveda")
        return dict(f)

    def _es_lo_publicado(self, vault_id: str, document_id: str, huella: str) -> bool:
        """Para enseñarlo. Si no se puede saber, no se dice que sea lo mismo."""
        try:
            return self.escritor is not None and self.escritor.hash_publicado(vault_id, document_id) == huella
        except Exception as exc:  # noqa: BLE001
            if es_pasajero(exc):
                return False
            raise

    def readmitir(self, vault_id: str, document_id: str, *, autor: str, motivo: str, huella: str) -> dict[str, Any]:
        """El documento dado de baja que ha vuelto se procesa otra vez, con una revisión nueva. Con el mismo contenido, lo
        publicado antes vuelve a verse ya; con otro, solo se verá lo de la versión nueva."""
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        d = self._regreso(vault_id, document_id)
        if self.escritor is None:
            raise ConfiguracionInvalida("readmitir un documento necesita el escritor")
        if d["regreso_hash"] != huella:
            raise RegresoCambiado("el documento ha cambiado desde que se miró: no se ha hecho nada; vuelve a mirarlo")
        if self.lector.hash_en_disco(vault_id, d["ruta"]) != huella:
            raise ConfiguracionInvalida("no se readmite: el documento ya no está en su ruta o ha cambiado otra vez; "
                                        "repítelo tras la siguiente pasada")
        revision = int(d["revision"]) + 1
        try:
            with self.lector._con() as c:                    # como la baja: el inventario, el escritor y la cola, o nada
                c.execute("BEGIN IMMEDIATE")
                if not c.execute("UPDATE documentos SET estado='vigente', source_hash=regreso_hash, revision=?, actualizado=?,"
                                 " regreso_hash=NULL, regreso_pendiente=0 WHERE vault_id=? AND document_id=? AND estado='baja'"
                                 " AND regreso_hash=? AND revision=?",
                                 (revision, self.reloj(), vault_id, document_id, huella, d["revision"])).rowcount:
                    raise RegresoCambiado("el documento ha cambiado mientras se decidía: no se ha hecho nada; vuelve a mirarlo")
                mismo = self.escritor.hash_publicado(vault_id, document_id) == huella    # retirado, nada lo cambia entre medias
                if mismo:
                    self.escritor.reponer_fuente(vault_id, document_id, autor=autor, motivo=motivo)
                else:
                    self.escritor.admitir_version(vault_id, document_id, revision, autor=autor, motivo=motivo)
                job = (self.cola.encolar(vault_id, d["directorio"], d["ruta"], huella, document_id=document_id,
                                         revision=revision) if self.cola is not None else None)
                self._anotar(autor, "readmitir", document_id, motivo, "hecho", c=c, vault_id=vault_id, ruta=d["ruta"],
                             mismo_contenido=mismo, revision=revision)
        except (ConfiguracionInvalida, RegresoCambiado):
            raise
        except Exception as exc:
            self._anotar(autor, "readmitir", document_id, motivo, "error", vault_id=vault_id, ruta=d["ruta"], error=type(exc).__name__)
            raise
        return {"document_id": document_id, "estado": "vigente", "mismo_contenido": mismo, "job_id": job}

    def mantener_baja(self, vault_id: str, document_id: str, *, autor: str, motivo: str, huella: str) -> dict[str, Any]:
        """Ha vuelto, pero sigue de baja. No se pregunta otra vez mientras no cambie su contenido o se vaya y vuelva."""
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        d = self._regreso(vault_id, document_id)
        with self.lector._con() as c:
            if not c.execute("UPDATE documentos SET regreso_pendiente=0, actualizado=? WHERE vault_id=? AND document_id=?"
                             " AND estado='baja' AND regreso_hash=?", (self.reloj(), vault_id, document_id, huella)).rowcount:
                raise RegresoCambiado("el documento ha cambiado desde que se miró: no se ha hecho nada; vuelve a mirarlo")
            self._anotar(autor, "mantener_baja", document_id, motivo, "hecho", c=c, vault_id=vault_id, ruta=d["ruta"])
        return {"document_id": document_id, "estado": "baja"}

    def levantar_parada(self, *, autor: str, motivo: str, vistas: Collection[int]) -> dict[str, Any]:
        """La cola detenida por paradas de emergencia vuelve a admitir trabajo (decisión humana). `vistas`: el `n` de todas las
        de `pendientes()["parada"]` que se le enseñaron; si hay otra más nueva, no se levanta ninguna."""
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        try:
            levantadas = self.cola.levantar_parada(autor=autor, motivo=motivo, vistas=vistas)    # registradas en la misma transacción
        except ParadasSinVer as exc:
            raise ConfiguracionInvalida(str(exc)) from exc
        if not levantadas:
            raise ConfiguracionInvalida("la cola no está detenida")
        return {"paradas": [p["motivo"] for p in levantadas], "estado": "levantada"}

    def reanudar(self, job_id: str, *, autor: str, motivo: str) -> dict[str, Any]:
        autor, motivo = _texto("autor", autor, 200), _texto("motivo", motivo, 1000)
        t = self.cola.trabajo(job_id)
        if t["estado"] not in (JobState.parcial.value, JobState.fallido.value):
            raise ConfiguracionInvalida("solo se reanuda un trabajo parcial o fallido")
        if any(x["continuacion_de"] == job_id for x in self.cola.trabajos()):
            raise ConfiguracionInvalida("ese trabajo ya se reanudó")
        # Continuación, fin de la espera de decisión y registro: una sola transacción en la cola.
        nuevo = self.cola.reanudar(job_id, autor=autor, motivo=motivo)
        return {"job_id": job_id, "continuacion": nuevo}
