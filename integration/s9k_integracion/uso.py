"""Historial de uso de los proveedores de IA y contexto de la llamada en curso (quién y para qué bóveda).

Desarrollo nuevo. Cada llamada a un proveedor (enviada, con error o rechazada por la política o el presupuesto)
deja una fila: momento, quién, bóveda, trabajo, función, tarea, proveedor, si es local, modelo, privacidad,
estado, el CÓDIGO del rechazo o del error, tokens, coste y tiempo de pared. Nunca textos: ni la entrada, ni la
salida, ni su hash, ni el mensaje de un error (podría repetir lo que devolvió el servicio). La tabla no admite
UPDATE ni DELETE.

Contexto (`con_uso`): quien procesa una bóveda (el worker) declara quién es, la bóveda y el trabajo antes de
llamar al motor. La política de salida lo usa para exigir que un proveedor externo esté autorizado para ESA
bóveda. Se guarda SOLO en una `ContextVar`: un hilo que no la herede no tiene bóveda declarada y, para un
proveedor externo, falla cerrado (sin pila ni «último contexto» del proceso, que otro hilo podría tomar prestado).
Quien abra un hilo para llamar a un proveedor le pasa el contexto con `contextvars.copy_context().run`.

`interrumpir` (opcional): lo consulta un proveedor mientras espera a que vuelva un servidor caído; devuelve el
motivo para dejar de esperar (pausa, cancelación, parada de la cola) o None. `respuestas` (opcional): el punto de
control de respuestas del trabajo (`trazas.RespuestasPersistentes`, uno por trabajo y bóveda). `incidencias`
(opcional): lista donde un proveedor deja lo que el trabajo debe contar (`anotar_incidencia`).
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, Iterator

_USO: ContextVar[dict[str, Any] | None] = ContextVar("s9k_uso_ia", default=None)


@contextlib.contextmanager
def con_uso(*, quien: str, vault_id: str | None, job_id: str | None = None,
            interrumpir: Callable[[], str | None] | None = None, respuestas: Any = None,
            incidencias: list[dict[str, Any]] | None = None) -> Iterator[None]:
    """Declara quién llama a los proveedores y con material de qué bóveda, mientras dura el bloque."""
    marca = _USO.set({"quien": str(quien), "vault_id": vault_id, "job_id": job_id, "interrumpir": interrumpir,
                      "respuestas": respuestas, "incidencias": incidencias})
    try:
        yield
    finally:
        _USO.reset(marca)


def en_curso() -> dict[str, Any] | None:
    """El contexto declarado en ESTE contexto de ejecución; en un hilo que no lo heredó, None."""
    return _USO.get()


def respuestas_en_curso() -> Any:
    """El punto de control de respuestas del trabajo en curso, o None."""
    c = _USO.get()
    return None if c is None else c.get("respuestas")


def anotar_incidencia(codigo: str, mensaje_es: str) -> None:
    """Deja una incidencia para el trabajo en curso (si lo hay). Sin texto del documento: solo código y motivo."""
    c = _USO.get()
    if c is not None and c.get("incidencias") is not None:
        c["incidencias"].append({"code": codigo, "message_es": mensaje_es})


def interrupcion() -> str | None:
    """Motivo para dejar de esperar a un proveedor caído (pausa, cancelación, parada) o None. Si la consulta
    falla, se deja de esperar: el trabajo vuelve a la cola y nada se pierde."""
    c = _USO.get()
    f = None if c is None else c.get("interrumpir")
    if f is None:
        return None
    try:
        return f()
    except Exception as exc:  # noqa: BLE001
        return f"interrupcion_no_comprobable: {type(exc).__name__}"


def boveda_en_curso() -> str | None:
    c = en_curso()
    return None if c is None else c.get("vault_id")


ESQUEMA = """
CREATE TABLE IF NOT EXISTS uso (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    momento TEXT NOT NULL,
    quien TEXT,
    vault_id TEXT,
    job_id TEXT,
    funcion TEXT NOT NULL,
    tarea TEXT NOT NULL,
    proveedor_id TEXT NOT NULL,
    local INTEGER NOT NULL,
    modelo TEXT NOT NULL,
    privacidad TEXT NOT NULL,
    estado TEXT NOT NULL,
    codigo TEXT,
    tokens_entrada INTEGER NOT NULL DEFAULT 0,
    tokens_salida INTEGER NOT NULL DEFAULT 0,
    coste_eur REAL NOT NULL DEFAULT 0,
    pared_s REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS uso_boveda ON uso (vault_id, momento);
CREATE TRIGGER IF NOT EXISTS uso_sin_cambios BEFORE UPDATE ON uso
BEGIN SELECT RAISE(ABORT, 'el historial de uso no se modifica'); END;
CREATE TRIGGER IF NOT EXISTS uso_sin_borrado BEFORE DELETE ON uso
BEGIN SELECT RAISE(ABORT, 'el historial de uso no se borra'); END;
"""
COLUMNAS = ("momento", "quien", "vault_id", "job_id", "funcion", "tarea", "proveedor_id", "local", "modelo",
            "privacidad", "estado", "codigo", "tokens_entrada", "tokens_salida", "coste_eur", "pared_s")
AGRUPABLES = frozenset({"proveedor_id", "modelo", "vault_id", "tarea", "funcion", "quien", "estado"})


def _codigo(texto: str | None) -> str | None:
    """Solo el código (lo que va antes de «:»), nunca el mensaje."""
    if not texto:
        return None
    return str(texto).split(":", 1)[0].strip()[:80] or None


def coste_de(cfg: Any, tokens_entrada: int, tokens_salida: int) -> float:
    """Con los precios declarados del externo; un local no cuesta. Sin precios legibles: 0 (el libro de coste del
    proveedor, que es el que frena, se lleva aparte)."""
    if getattr(cfg, "local", True):
        return 0.0
    from .errores import ConfiguracionInvalida
    from .externos import limite_desde_proveedor
    try:
        return float(limite_desde_proveedor(cfg).coste(tokens_entrada, tokens_salida))
    except ConfiguracionInvalida:
        return 0.0


class HistorialUso:
    def __init__(self, ruta: str | Path) -> None:
        self.ruta = Path(ruta)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        if not self.ruta.exists():                     # privado desde el primer momento
            os.close(os.open(self.ruta, os.O_WRONLY | os.O_CREAT, 0o600))
        with self._con() as c:
            c.executescript(ESQUEMA)

    @contextlib.contextmanager
    def _con(self):
        c = sqlite3.connect(self.ruta, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def registrar(self, registro: Any, cfg: Any) -> None:
        """Una llamada de la traza (`trazas.RegistroLlamada`), con el contexto declarado (`con_uso`)."""
        ctx = en_curso() or {}
        tin, tout = int(registro.tokens_entrada or 0), int(registro.tokens_salida or 0)
        self.anotar(momento=registro.momento, quien=ctx.get("quien"), vault_id=ctx.get("vault_id"),
                    job_id=ctx.get("job_id"), funcion=registro.funcion, tarea=registro.tarea,
                    proveedor_id=registro.proveedor_id, local=bool(registro.local), modelo=registro.modelo,
                    privacidad=registro.privacidad, estado=registro.estado,
                    codigo=_codigo(registro.rechazo or registro.error), tokens_entrada=tin, tokens_salida=tout,
                    coste_eur=coste_de(cfg, tin, tout) if registro.estado in ("enviada", "error") else 0.0,
                    pared_s=float(registro.pared_s or 0.0))

    def anotar(self, **campos: Any) -> None:
        ajenos = set(campos) - set(COLUMNAS)
        if ajenos:
            raise ValueError(f"campos no admitidos en el historial: {sorted(ajenos)}")
        # Solo los campos recibidos: lo que no llega toma el DEFAULT de la tabla (p. ej. 0 tokens), nunca NULL.
        fila = {k: campos[k] for k in COLUMNAS if k in campos}
        if "local" in fila:
            fila["local"] = int(bool(fila["local"]))
        if "codigo" in fila:
            fila["codigo"] = _codigo(fila["codigo"])
        cols = list(fila)
        with self._con() as c:
            c.execute(f"INSERT INTO uso ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                      [fila[k] for k in cols])

    @staticmethod
    def _filtro(vault_id, proveedor_id, quien, desde, hasta) -> tuple[str, list[Any]]:
        sql, params = " WHERE 1=1", []
        for col, v in (("vault_id", vault_id), ("proveedor_id", proveedor_id), ("quien", quien)):
            if v is not None:
                sql, params = sql + f" AND {col}=?", [*params, v]
        if desde is not None:
            sql, params = sql + " AND momento>=?", [*params, desde]
        if hasta is not None:
            sql, params = sql + " AND momento<?", [*params, hasta]
        return sql, params

    def consultar(self, *, vault_id: str | None = None, proveedor_id: str | None = None, quien: str | None = None,
                  desde: str | None = None, hasta: str | None = None, limite: int = 200) -> list[dict[str, Any]]:
        """Las últimas llamadas (la más reciente primero). `desde`/`hasta`: momentos ISO 8601 en UTC."""
        sql, params = self._filtro(vault_id, proveedor_id, quien, desde, hasta)
        with self._con() as c:
            return [{**dict(f), "local": bool(f["local"])} for f in c.execute(
                "SELECT * FROM uso" + sql + " ORDER BY n DESC LIMIT ?", [*params, max(1, int(limite))])]

    def resumen(self, *, por: str = "proveedor_id", vault_id: str | None = None, proveedor_id: str | None = None,
                desde: str | None = None, hasta: str | None = None) -> dict[str, dict[str, Any]]:
        """Totales agrupados por `por` (proveedor_id, modelo, vault_id, tarea, funcion, quien o estado): llamadas
        enviadas, con error y rechazadas, tokens, coste y tiempo de pared."""
        if por not in AGRUPABLES:
            raise ValueError(f"no se agrupa por {por!r}")
        sql, params = self._filtro(vault_id, proveedor_id, None, desde, hasta)
        with self._con() as c:
            filas = c.execute(
                f"SELECT {por} AS clave, SUM(estado='enviada') AS enviadas, SUM(estado='error') AS errores,"
                " SUM(estado NOT IN ('enviada','error')) AS no_enviadas, SUM(tokens_entrada) AS tokens_entrada,"
                " SUM(tokens_salida) AS tokens_salida, SUM(coste_eur) AS coste_eur, SUM(pared_s) AS pared_s"
                f" FROM uso{sql} GROUP BY {por} ORDER BY {por}", params).fetchall()
        return {str(f["clave"]): {k: f[k] for k in f.keys() if k != "clave"} for f in filas}
