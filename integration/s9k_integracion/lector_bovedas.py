"""Lector de bóvedas sobre un directorio montado (Nextcloud), en SOLO LECTURA.

Cada directorio de primer nivel de la raíz es una bóveda; dentro, cada fichero con un formato que
`documentos.leer_fuente` sabe leer es un documento. Una pasada compara lo que hay con el inventario de la
pasada anterior y produce sucesos: alta, cambio, renombrado y desaparecido, decididos por el hash del
contenido. Las altas y los cambios se encolan (de forma idempotente) en la cola de ingesta.

Conceptos tomados del catálogo de fuentes de la V3 (`legacy/v3/viewer/app/sources_catalog.py@v3-archivada` y
`legacy/v3/viewer/app/vault_scope.py@v3-archivada`): enumerar el árbol en vez de aceptar rutas del cliente,
no seguir enlaces, la carpeta de plantilla no se ingiere. Sin vocabulario de ningún dominio: la plantilla se
reconoce por el nombre genérico de la carpeta.

Garantías:
- nunca escribe en el origen: solo `os.scandir`, `os.stat` y `open(..., "rb")`; el inventario vive fuera de
  la raíz (se rechaza si no);
- un documento a medio copiar no se procesa: hace falta el mismo tamaño y mtime en dos pasadas, una edad
  mínima (`estable_s`) y que no cambie mientras se calcula su hash; los temporales de subida (`.part`,
  `.ocTransferId…part`) y de editores se ignoran;
- un documento que desaparece NO borra conocimiento: queda señalado como `desaparecido` en el inventario y
  en los sucesos, para que una persona decida. Si reaparece con el mismo contenido, vuelve a estar vigente;
- identidad estable (decisión del organizador, DO-16): el `document_id` lo asigna el inventario la primera vez
  que ve el documento (derivado de la ruta, como en `fragmentacion.id_documento`) y lo conserva al renombrarlo o
  moverlo dentro de su bóveda y en sus cambios de contenido; la ruta es un dato. Así las evidencias, las
  clasificaciones y las revelaciones publicadas siguen valiendo y no hay duplicados. Dos documentos con el mismo
  contenido son dos documentos. Mover a otra bóveda es una desaparición y un alta. Si el inventario se pierde,
  `reconstruir` lo rehace desde lo publicado (puerto `LectorPublicado`) sin crear duplicados.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator, Protocol

from s9k_contrato.ids import VAULT_ID_PATTERN, derive_id

from .documentos import MIME_IMAGEN
from .errores import ConfiguracionInvalida
from .fragmentacion import id_documento

EXTENSIONES = frozenset({".pdf", ".txt", ".text", ".md", ".markdown", ".note", *MIME_IMAGEN})
CARPETAS_PLANTILLA = frozenset({"_plantilla", "_plantillas", "plantilla", "plantillas", "_templates", "templates"})
# Temporales de editores y de subidas a medias (incluye las de Nextcloud: `.ocTransferIdN.part`).
_TEMPORAL = re.compile(r"(^~\$|^\.~lock\.|~$|\.(part|tmp|temp|swp|swx|crdownload|partial)$)",
                       re.IGNORECASE)
ESQUEMA = """
CREATE TABLE IF NOT EXISTS documentos (
    vault_id TEXT NOT NULL,
    directorio TEXT NOT NULL,
    ruta TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    tamano INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    estado TEXT NOT NULL,
    ruta_anterior TEXT,
    actualizado REAL NOT NULL,
    document_id TEXT NOT NULL,
    PRIMARY KEY (vault_id, ruta)
);
CREATE UNIQUE INDEX IF NOT EXISTS documentos_id ON documentos (vault_id, document_id);
CREATE TABLE IF NOT EXISTS observados (
    vault_id TEXT NOT NULL,
    ruta TEXT NOT NULL,
    tamano INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    PRIMARY KEY (vault_id, ruta)
);
"""


@dataclass(frozen=True)
class Suceso:
    tipo: str                 # alta | cambio | renombrado | desaparecido | reaparecido | omitido
    vault_id: str
    ruta: str
    source_hash: str | None = None
    ruta_anterior: str | None = None
    motivo: str | None = None
    job_id: str | None = None
    document_id: str | None = None


@dataclass(frozen=True)
class DocumentoPublicado:
    document_id: str
    vault_path: str
    source_hash: str
    #: Ámbito y nivel vigentes: los publicados, no los que tuviera al ingerirse. `ambito_y_nivel` da la cadena completa.
    ambito_id: str | None = None
    nivel: str | None = None


class LectorPublicado(Protocol):
    """Lo que el escritor sabe de una bóveda: los documentos con conocimiento publicado (fuente no retirada),
    con su ruta y su hash vigentes. Lo implementa el escritor (B06); aquí se prueba con un doble."""

    def documentos_publicados(self, vault_id: str) -> Iterable[DocumentoPublicado]: ...


def vault_id_de(nombre: str) -> str | None:
    v = re.sub(r"[^a-z0-9_-]+", "-", nombre.lower()).strip("-_")[:63]
    return v if re.fullmatch(VAULT_ID_PATTERN, v) else None


def excluido(nombre: str) -> bool:
    return nombre.startswith(".") or bool(_TEMPORAL.search(nombre))


class LectorBovedas:
    def __init__(self, raiz: str | Path, inventario: str | Path, cola=None, *, estable_s: float = 120.0,
                 reloj: Callable[[], float] = time.time) -> None:
        self.raiz = Path(raiz).resolve()
        self.inventario = Path(inventario).resolve()
        if self.raiz == self.inventario or self.raiz in self.inventario.parents:
            raise ValueError("el inventario no puede vivir dentro de la raíz de bóvedas (solo lectura)")
        self.cola, self.estable_s, self.reloj = cola, estable_s, reloj
        self.inventario.parent.mkdir(parents=True, exist_ok=True)
        with self._con() as c:
            c.executescript(ESQUEMA)

    @contextlib.contextmanager
    def _con(self):
        c = sqlite3.connect(self.inventario, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    # ------------------------------------------------------------------ enumeración (solo lectura)
    def bovedas(self) -> tuple[dict[str, str], list[Suceso]]:
        """{vault_id: directorio}. Un nombre sin id válido o dos carpetas con el mismo id se omiten y se dicen."""
        vistas: dict[str, list[str]] = {}
        avisos = []
        with os.scandir(self.raiz) as it:
            for e in it:
                if excluido(e.name) or not e.is_dir(follow_symlinks=False):
                    continue
                v = vault_id_de(e.name)
                if v is None:
                    avisos.append(Suceso("omitido", "", e.name, motivo="nombre_de_boveda_invalido"))
                    continue
                vistas.setdefault(v, []).append(e.name)
        out = {}
        for v, dirs in vistas.items():
            if len(dirs) > 1:
                avisos += [Suceso("omitido", v, d, motivo="id_de_boveda_repetido") for d in sorted(dirs)]
            else:
                out[v] = dirs[0]
        return out, avisos

    def _ficheros(self, base: Path, rel: str = "") -> Iterator[tuple[str, os.stat_result]]:
        with os.scandir(base / rel if rel else base) as it:
            entradas = sorted(it, key=lambda e: e.name)
        for e in entradas:
            if excluido(e.name) or e.is_symlink():
                continue
            r = f"{rel}/{e.name}" if rel else e.name
            if e.is_dir(follow_symlinks=False):
                if e.name.lower() not in CARPETAS_PLANTILLA:
                    yield from self._ficheros(base, r)
            elif e.is_file(follow_symlinks=False) and Path(e.name).suffix.lower() in EXTENSIONES:
                yield r, e.stat(follow_symlinks=False)

    @staticmethod
    def _hash(ruta: Path) -> str:
        h = hashlib.sha256()
        with open(ruta, "rb") as f:
            for bloque in iter(lambda: f.read(1 << 20), b""):
                h.update(bloque)
        return "sha256:" + h.hexdigest()

    # ------------------------------------------------------------------ pasada
    def pasada(self) -> list[Suceso]:
        ahora = self.reloj()
        bovedas, sucesos = self.bovedas()
        with self._con() as c:
            for vault_id, directorio in sorted(bovedas.items()):
                sucesos += self._boveda(c, vault_id, directorio, ahora)
        return sucesos

    def _boveda(self, c: sqlite3.Connection, vault_id: str, directorio: str, ahora: float) -> list[Suceso]:
        base = self.raiz / directorio
        previos = {f["ruta"]: f for f in c.execute("SELECT * FROM documentos WHERE vault_id=?", (vault_id,))}
        observados = {f["ruta"]: (f["tamano"], f["mtime_ns"])
                      for f in c.execute("SELECT * FROM observados WHERE vault_id=?", (vault_id,))}
        c.execute("DELETE FROM observados WHERE vault_id=?", (vault_id,))
        presentes: set[str] = set()
        estables: dict[str, tuple[str, os.stat_result]] = {}
        for ruta, st in self._ficheros(base):
            presentes.add(ruta)
            c.execute("INSERT INTO observados VALUES (?,?,?,?)", (vault_id, ruta, st.st_size, st.st_mtime_ns))
            p = previos.get(ruta)
            if p is not None and p["estado"] == "vigente" and (p["tamano"], p["mtime_ns"]) == (st.st_size, st.st_mtime_ns):
                continue                                                   # sin cambios
            if observados.get(ruta) != (st.st_size, st.st_mtime_ns) or ahora - st.st_mtime_ns / 1e9 < self.estable_s:
                continue                                                   # a medio copiar o recién tocado
            h = self._hash(base / ruta)
            st2 = os.stat(base / ruta, follow_symlinks=False)
            if (st2.st_size, st2.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
                continue                                                   # cambió mientras se leía
            estables[ruta] = (h, st)

        sucesos: list[Suceso] = []
        # Desaparecidos: vigentes en el inventario y ausentes ahora. Origen posible de un renombrado: cualquier
        # ruta ausente, también una ya señalada (la copia nueva tarda más en ser estable que la vieja en irse).
        idos = {r: p for r, p in previos.items() if p["estado"] == "vigente" and r not in presentes}
        por_hash: dict[str, list[str]] = {}
        for r, p in sorted(previos.items()):
            if r not in presentes and p["estado"] != "baja":
                por_hash.setdefault(p["source_hash"], []).append(r)
        # También una ruta que sigue ahí pero cambió de contenido: si su contenido anterior aparece en una ruta
        # nueva, el documento se movió (conserva su id) y en la ruta vieja hay otro documento.
        for r, (h, _) in sorted(estables.items()):
            p = previos.get(r)
            if p is not None and p["estado"] != "baja" and p["source_hash"] != h:
                por_hash.setdefault(p["source_hash"], []).append(r)
        for ruta in sorted(estables, key=lambda r: (r in previos, r)):     # rutas nuevas primero
            h, st = estables[ruta]
            p = c.execute("SELECT * FROM documentos WHERE vault_id=? AND ruta=?", (vault_id, ruta)).fetchone()
            fila = (h, st.st_size, st.st_mtime_ns, ahora, vault_id, ruta)
            if p is not None and p["source_hash"] == h and p["estado"] != "baja":
                c.execute("UPDATE documentos SET source_hash=?, tamano=?, mtime_ns=?, actualizado=?, estado='vigente'"
                          " WHERE vault_id=? AND ruta=?", fila)
                if p["estado"] != "vigente":
                    sucesos.append(Suceso("reaparecido", vault_id, ruta, h))
                continue                                                   # tocado sin cambiar el contenido
            if p is None and por_hash.get(h):
                origen = por_hash[h].pop(0)
                idos.pop(origen, None)
                c.execute("UPDATE documentos SET ruta=?, ruta_anterior=?, tamano=?, mtime_ns=?, actualizado=?,"
                          " estado='vigente'"
                          " WHERE vault_id=? AND ruta=?", (ruta, origen, st.st_size, st.st_mtime_ns, ahora,
                                                          vault_id, origen))
                sucesos.append(Suceso("renombrado", vault_id, ruta, h, ruta_anterior=origen,
                                      document_id=previos[origen]["document_id"]))
                continue
            # Alta (también la vuelta de uno dado de baja: su conocimiento se retiró) o cambio: mismo id siempre.
            tipo = "alta" if p is None or p["estado"] == "baja" else "cambio"
            doc_id = p["document_id"] if p is not None else self._id_nuevo(c, vault_id, ruta, h)
            c.execute("INSERT INTO documentos VALUES (?,?,?,?,?,?,'vigente',NULL,?,?) ON CONFLICT(vault_id, ruta) DO"
                      " UPDATE SET source_hash=excluded.source_hash, tamano=excluded.tamano,"
                      " mtime_ns=excluded.mtime_ns, estado='vigente', actualizado=excluded.actualizado",
                      (vault_id, directorio, ruta, h, st.st_size, st.st_mtime_ns, ahora, doc_id))
            job = (self.cola.encolar(vault_id, directorio, ruta, h, document_id=doc_id)
                   if self.cola is not None else None)
            sucesos.append(Suceso(tipo, vault_id, ruta, h, job_id=job, document_id=doc_id))
        for ruta, p in sorted(idos.items()):
            # Señalado, nunca borrado: el conocimiento publicado se queda hasta que una persona decida.
            c.execute("UPDATE documentos SET estado='desaparecido', actualizado=? WHERE vault_id=? AND ruta=?",
                      (ahora, vault_id, ruta))
            sucesos.append(Suceso("desaparecido", vault_id, ruta, p["source_hash"], motivo="ausente_del_origen",
                                  document_id=p["document_id"]))
        return sucesos

    @staticmethod
    def _id_nuevo(c: sqlite3.Connection, vault_id: str, ruta: str, h: str) -> str:
        """El de siempre (derivado de la ruta) salvo que ya lo tenga otro documento del inventario (p. ej. el que
        vivía en esta ruta y se renombró): entonces uno propio, determinista, que nunca colisiona."""
        candidato, n = id_documento(vault_id, ruta), 0
        while c.execute("SELECT 1 FROM documentos WHERE vault_id=? AND document_id=?", (vault_id, candidato)).fetchone():
            n += 1
            candidato = derive_id("doc", vault_id, ruta, h, str(n))
        return candidato

    def reconstruir(self, publicado: LectorPublicado) -> dict[str, int]:
        """Rehace el inventario perdido de cada bóveda desde lo publicado: mismos `document_id`, sin encolar nada.
        Solo para bóvedas sin inventario (nunca mezcla dos fuentes de verdad). La pasada siguiente compara por
        hash: lo igual no genera sucesos, lo movido es un renombrado con su id y lo ausente queda señalado."""
        bovedas, _ = self.bovedas()
        hechos: dict[str, int] = {}
        ahora = self.reloj()
        with self._con() as c:
            for vault_id, directorio in sorted(bovedas.items()):
                if c.execute("SELECT 1 FROM documentos WHERE vault_id=? LIMIT 1", (vault_id,)).fetchone():
                    continue
                n = 0
                for d in publicado.documentos_publicados(vault_id):
                    if not d.document_id.startswith(f"doc:{vault_id}:"):
                        raise ConfiguracionInvalida(f"{vault_id}: lo publicado trae un documento de otra bóveda")
                    # tamaño y mtime desconocidos (-1): la pasada siguiente vuelve a calcular el hash.
                    c.execute("INSERT OR IGNORE INTO documentos VALUES (?,?,?,?,-1,-1,'vigente',NULL,?,?)",
                              (vault_id, directorio, d.vault_path, d.source_hash, ahora, d.document_id))
                    n += c.execute("SELECT changes()").fetchone()[0]
                hechos[vault_id] = n
        return hechos

    def documentos(self, vault_id: str) -> dict[str, dict]:
        with self._con() as c:
            return {f["ruta"]: dict(f) for f in c.execute("SELECT * FROM documentos WHERE vault_id=?", (vault_id,))}
