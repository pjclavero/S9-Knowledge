"""Proceso único de modelos: carga Stanza, Sentence Transformers y el motor de A una sola vez y los reutiliza.

Desarrollo nuevo (orden del propietario del 20-12, §4). En lugar de que cada trabajo (ingesta,
evaluación, comprobación) cargue sus modelos —y varios a la vez agoten la memoria—, un único
proceso los mantiene cargados y atiende peticiones de una en una por un socket Unix local:

- antes de cargar nada pide la reserva `modelos` al coordinador (`recursos.py`) y espera en la
  cola si no cabe; la reserva vive lo que vive el proceso y se libera sola si muere;
- carga los modelos al llegar la primera petición (`fabrica`), una vez;
- se cierra tras `inactividad_s` sin peticiones, o antes (`ceder_s`) si está ocioso y hay en la
  cola una tarea que no cabe mientras él exista: cede la memoria sin intervención humana;
- el socket vive en un subdirectorio 0700 del directorio del coordinador (fuera del repositorio)
  y solo atiende al mismo usuario; el protocolo es una línea JSON de petición y una de respuesta.

Operaciones: `estado` (cargas, peticiones, pid, reserva) y las que registre la fábrica
(`procesar` en el producto: fragmentos → lote del motor).
"""
from __future__ import annotations

import json
import os
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .recursos import Coordinador, reserva_del_proceso

#: Fábrica: devuelve los modelos cargados y las operaciones que sabe atender con ellos.
Fabrica = Callable[[], tuple[Any, dict[str, Callable[[Any, dict], Any]]]]


@dataclass
class ServicioModelos:
    coordinador: Coordinador
    fabrica: Fabrica
    inactividad_s: float = 600.0
    ceder_s: float = 30.0
    tipo: str = "modelos"
    cargas: int = 0
    peticiones: int = 0
    _modelos: Any = field(default=None, repr=False)
    _operaciones: dict = field(default_factory=dict, repr=False)

    @property
    def direccion(self) -> Path:
        return self.coordinador.directorio / "modelos" / "modelos.sock"

    def _cargar(self) -> None:
        if self._modelos is None:
            self._modelos, ops = self.fabrica()
            self._operaciones = dict(ops)
            self.cargas += 1

    def _atender(self, peticion: dict, ticket: int) -> dict:
        op = peticion.get("op")
        if op == "estado":
            return {"ok": True, "pid": os.getpid(), "cargas": self.cargas, "peticiones": self.peticiones, "ticket": ticket}
        self._cargar()
        f = self._operaciones.get(op)
        if f is None:
            return {"ok": False, "error": f"operación desconocida: {op!r}"}
        try:
            return {"ok": True, "resultado": f(self._modelos, peticion)}
        except Exception as exc:  # noqa: BLE001 - el fallo de una petición no tumba el proceso de modelos
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def servir(self) -> str:
        """Bucle principal. Devuelve el motivo de cierre (`inactividad` o `cede`)."""
        # El socket va en un subdirectorio 0700 del dueño del proceso de modelos; el directorio de la
        # cola es compartido (grupo) por el worker y las evaluaciones de los equipos.
        self.direccion.parent.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.direccion.parent, 0o700)
        with self.coordinador.reservar(self.tipo, etiqueta="proceso de modelos") as ticket, \
                reserva_del_proceso(self.tipo):
            if self.direccion.exists():
                self.direccion.unlink()
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(self.direccion))
            srv.listen(8)
            srv.settimeout(1.0)
            ultima = time.monotonic()
            try:
                while True:
                    ocioso = time.monotonic() - ultima
                    if ocioso >= self.inactividad_s:
                        return "inactividad"
                    if ocioso >= self.ceder_s and self.coordinador.hay_espera_bloqueada(ticket):
                        return "cede"
                    try:
                        con, _ = srv.accept()
                    except socket.timeout:
                        continue
                    with con, con.makefile("rwb") as f:
                        linea = f.readline()
                        try:
                            peticion = json.loads(linea)
                        except ValueError:
                            respuesta = {"ok": False, "error": "petición no es JSON"}
                        else:
                            self.peticiones += 1
                            respuesta = self._atender(peticion, ticket)
                        f.write(json.dumps(respuesta, ensure_ascii=False, default=str).encode() + b"\n")
                        f.flush()
                    ultima = time.monotonic()
            finally:
                srv.close()
                with_suppress_unlink(self.direccion)


def with_suppress_unlink(ruta: Path) -> None:
    try:
        ruta.unlink()
    except FileNotFoundError:
        pass


def pedir(direccion: Path, op: str, plazo_s: float | None = None, **datos: Any) -> dict:
    """Envía una petición al proceso de modelos y devuelve su respuesta."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(plazo_s)
        s.connect(str(direccion))
        with s.makefile("rwb") as f:
            f.write(json.dumps({"op": op, **datos}, ensure_ascii=False).encode() + b"\n")
            f.flush()
            return json.loads(f.readline())


def fabrica_producto(cargar_proveedores: Callable[[], Any], motor: str = "s9k_engine:crear_motor",
                     ventana: int | None = None, crear_lookup: Callable[[Any], Any] | None = None, **opciones_motor: Any) -> Fabrica:
    """Fábrica del producto: motor de A (Stanza dentro) + proveedores (embeddings ST) + búsqueda.

    `ventana`: `max_caracteres_ventana` del motor, la del tipo de reserva (pico dentro de la reserva).
    La operación `procesar` recibe fragmentos (`SourceChunk` en JSON) de UNA bóveda y devuelve el lote,
    las violaciones de contrato y la contabilidad; registra después los candidatos publicables.
    `crear_lookup(provs)`: el `CandidateLookup` sobre lo PUBLICADO (`escritor.candidatas.CandidatasPublicadas`).
    Entonces no se registra nada: lo que el escritor no haya publicado no es un candidato.
    """
    def fabrica():
        from s9k_contrato.fuente import SourceChunk
        from s9k_contrato.motor import EngineContext, EngineSettings

        from .busqueda import BusquedaCandidatos
        from .comprobacion import NUM_CTX, candidatos_de_lote, cargar_motor, contexto_de_ambito, ejecutar

        if ventana:
            opciones_motor.setdefault("max_caracteres_ventana", ventana)
        provs = cargar_proveedores()
        m = {"motor": cargar_motor(motor, **opciones_motor), "provs": provs,
             "lookup": crear_lookup(provs) if crear_lookup else
             BusquedaCandidatos(provs.embeddings, filtrar_privacidad=provs.externos_activos)}

        def procesar(modelos: dict, p: dict) -> dict:
            chunks = [SourceChunk.model_validate(c) for c in p["chunks"]]
            if ventana and any(len(c.text) > ventana for c in chunks):
                raise ValueError(f"fragmento mayor que la ventana de la reserva ({ventana}): fragmentar antes")
            ambito, nivel_lote = contexto_de_ambito(chunks)
            ctx = EngineContext(vault_id=p["boveda"], run_id=p["run_id"], job_id=p["job_id"],
                                ambito=ambito, nivel_lote=nivel_lote,
                                config_snapshot_id=p["config_snapshot_id"], deadline_seconds=p.get("plazo_s", 7200),
                                providers=modelos["provs"], lookup=modelos["lookup"],
                                settings=EngineSettings(max_context_tokens=NUM_CTX,
                                                        max_output_tokens=p.get("max_salida_tokens", 2048)))
            # Contexto de lotes anteriores (documento partido, reanudación): se valida con él.
            previos = {c.chunk_id: c for c in (SourceChunk.model_validate(x) for x in p.get("contexto_previo", []))}
            res = ejecutar(modelos["motor"], chunks, ctx, contexto_previo=previos)
            if crear_lookup is None:
                cands, priv = candidatos_de_lote(res.batch, {c.chunk_id: c for c in chunks}, True)
                modelos["lookup"].registrar(p["boveda"], cands, priv)
            return {"batch": res.batch.model_dump(mode="json"), "contabilidad": res.contabilidad,
                    "violaciones": [v.model_dump(mode="json") for v in res.violaciones],
                    "pendientes_escritor": res.pendientes_json(), "segundos": res.segundos}

        return m, {"procesar": procesar}
    return fabrica
