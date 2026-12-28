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
- un documento que una persona dio de baja y vuelve, con el mismo contenido o con otro, NO se repone ni se procesa:
  queda señalado (`regreso`) hasta que una persona lo readmita o mantenga la baja (`decisiones`);
- revisión (la `document_revision` del escritor): sube en cada cambio de contenido y al readmitir un documento
  dado de baja; va en la clave del trabajo y del checkpoint (A→B→A se reprocesa);
- movimientos resueltos por hash ANTES de escribir nada: cadenas (cap1→cap2→cap3) e intercambios (a↔b)
  conservan cada id; un documento cuya ruta ocupa otro queda señalado, nunca hereda el id ajeno;
- una bóveda vacía o desaparecida, o la raíz vacía, es un AVISO de montaje: no señala nada como desaparecido;
- una entrada ilegible (permisos, nombre no UTF-8) se omite y se dice, sin abortar la bóveda ni las demás;
  un formato que no se lee se dice una vez (`omitido`);
- el id de bóveda sale del nombre de la carpeta sin colisiones: si el nombre no es ya un id válido, se
  normaliza y se le añade una huella del nombre exacto («Casa Uno» y «casa-uno» son dos bóvedas);
- los renombrados se comunican al escritor (`cambiar_ruta`); si no está disponible, quedan pendientes y se reintentan
  en cada pasada; si los rechaza o falla, se dice (suceso `aviso`);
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
import json
import os
import re
import sqlite3
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator, Protocol

from s9k_contrato.ids import VAULT_ID_PATTERN, derive_id

from .documentos import MIME_IMAGEN
from .errores import ConfiguracionInvalida, es_pasajero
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
    revision INTEGER NOT NULL DEFAULT 1,
    inodo INTEGER NOT NULL DEFAULT -1,
    regreso_hash TEXT,
    regreso_pendiente INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (vault_id, ruta)
);
CREATE TABLE IF NOT EXISTS pendientes_escritor (
    vault_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    accion TEXT NOT NULL,
    ruta TEXT,
    intentos INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (vault_id, document_id, accion)
);
CREATE TABLE IF NOT EXISTS omitidos (
    vault_id TEXT NOT NULL,
    ruta TEXT NOT NULL,
    motivo TEXT NOT NULL,
    PRIMARY KEY (vault_id, ruta, motivo)
);
CREATE TABLE IF NOT EXISTS ultima_pasada (
    uno INTEGER PRIMARY KEY CHECK (uno = 1),
    acabada REAL NOT NULL,
    avisos_json TEXT NOT NULL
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
    tipo: str                 # alta | cambio | renombrado | desaparecido | reaparecido | regreso | omitido | aviso
    vault_id: str
    ruta: str
    source_hash: str | None = None
    ruta_anterior: str | None = None
    motivo: str | None = None
    job_id: str | None = None
    document_id: str | None = None
    revision: int | None = None


@dataclass(frozen=True)
class DocumentoPublicado:
    document_id: str
    vault_path: str
    source_hash: str
    revision: int = 1
    #: Ámbito y nivel vigentes: los publicados, no los que tuviera al ingerirse. `ambito_y_nivel` da la cadena completa.
    ambito_id: str | None = None
    nivel: str | None = None
    #: Su fuente está retirada (baja confirmada): si el fichero vuelve, lo decide una persona.
    retirado: bool = False


class LectorPublicado(Protocol):
    """Lo que el escritor sabe de una bóveda: los documentos con conocimiento publicado, con su ruta, su
    hash y su revisión vigentes; los de fuente retirada, marcados. Lo implementa el escritor (B06); aquí se prueba con un doble."""

    def documentos_publicados(self, vault_id: str) -> Iterable[DocumentoPublicado]: ...


def vault_id_de(nombre: str) -> str | None:
    """El nombre tal cual si ya es un id válido; si no, normalizado y con una huella del nombre EXACTO, para que
    dos carpetas distintas nunca compartan id (ni hereden documentos al borrarse una)."""
    if re.fullmatch(VAULT_ID_PATTERN, nombre):
        return nombre
    v = re.sub(r"[^a-z0-9_-]+", "-", nombre.lower()).strip("-_")[:54].strip("-_")
    if not v:
        return None
    huella = hashlib.sha256(nombre.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    v = f"{v}-{huella}"
    return v if re.fullmatch(VAULT_ID_PATTERN, v) else None


def visible(nombre: str) -> str:
    """Nombre mostrable aunque no sea UTF-8 válido (los bytes malos se sustituyen)."""
    return nombre.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


#: Marca de una fila cuyo documento perdió su ruta (otro documento la ocupa ahora): ruta opaca, la real queda
#: en `ruta_anterior`.
DESPLAZADO = "\x00"


def _inodo(st: os.stat_result) -> int:
    """El inodo, con signo. Un montaje de red puede dar números de 64 bits sin signo y SQLite solo guarda con signo: se
    guarda y se compara la misma cuenta, sin perder ningún bit."""
    return st.st_ino - (1 << 64) if st.st_ino >= 1 << 63 else st.st_ino


def excluido(nombre: str) -> bool:
    return nombre.startswith(".") or bool(_TEMPORAL.search(nombre))


class LectorBovedas:
    def __init__(self, raiz: str | Path, inventario: str | Path, cola=None, *, estable_s: float = 120.0,
                 reloj: Callable[[], float] = time.time, escritor=None) -> None:
        self.raiz = Path(raiz).resolve()
        self.inventario = Path(inventario).resolve()
        if self.raiz == self.inventario or self.raiz in self.inventario.parents:
            raise ValueError("el inventario no puede vivir dentro de la raíz de bóvedas (solo lectura)")
        self.cola, self.estable_s, self.reloj, self.escritor = cola, estable_s, reloj, escritor
        self.inventario.parent.mkdir(parents=True, exist_ok=True)
        with self._con() as c:
            c.executescript(ESQUEMA)
            hay = {f[1] for f in c.execute("PRAGMA table_info(documentos)")}
            for col, tipo in (("revision", "INTEGER NOT NULL DEFAULT 1"), ("inodo", "INTEGER NOT NULL DEFAULT -1"),
                              ("regreso_hash", "TEXT"), ("regreso_pendiente", "INTEGER NOT NULL DEFAULT 0")):
                if col not in hay:
                    c.execute(f"ALTER TABLE documentos ADD COLUMN {col} {tipo}")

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
            entradas = list(it)
        for e in entradas:
            try:
                if excluido(e.name) or not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                avisos.append(Suceso("omitido", "", visible(e.name), motivo="entrada_ilegible"))
                continue
            v = vault_id_de(e.name)
            if v is None:
                avisos.append(Suceso("omitido", "", visible(e.name), motivo="nombre_de_boveda_invalido"))
                continue
            vistas.setdefault(v, []).append(e.name)
        out = {}
        for v, dirs in vistas.items():
            if len(dirs) > 1:
                avisos += [Suceso("omitido", v, visible(d), motivo="id_de_boveda_repetido") for d in sorted(dirs)]
            else:
                out[v] = dirs[0]
        return out, avisos

    def _ficheros(self, base: Path, rel: str, malos: list[tuple[str, str]]
                  ) -> Iterator[tuple[str, os.stat_result]]:
        """Ficheros legibles con formato soportado. Lo demás va a `malos` como (ruta, motivo), sin abortar."""
        try:
            with os.scandir(base / rel if rel else base) as it:
                entradas = sorted(it, key=lambda e: e.name)
        except OSError:
            if rel:
                malos.append((visible(rel), "carpeta_ilegible"))
                return
            raise                                       # la raíz de la bóveda: lo decide quien llama
        for e in entradas:
            r = f"{rel}/{e.name}" if rel else e.name
            try:
                r.encode("utf-8")
            except UnicodeEncodeError:
                malos.append((visible(r), "nombre_no_utf8"))
                continue
            if excluido(e.name):
                continue
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name.lower() not in CARPETAS_PLANTILLA:
                        yield from self._ficheros(base, r, malos)
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue
                if Path(e.name).suffix.lower() not in EXTENSIONES:
                    malos.append((r, "formato_no_soportado"))
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                malos.append((r, "entrada_ilegible"))
                continue
            yield r, st

    @staticmethod
    def _hash(ruta: Path) -> str:
        h = hashlib.sha256()
        with open(ruta, "rb") as f:
            for bloque in iter(lambda: f.read(1 << 20), b""):
                h.update(bloque)
        return "sha256:" + h.hexdigest()

    # ------------------------------------------------------------------ pasada
    def pasada(self) -> list[Suceso]:
        """Una pasada, que deja dicho cuándo acabó y con qué avisos (`ultima_pasada`)."""
        sucesos = self._pasada()
        avisos = [{"vault_id": s.vault_id, "motivo": s.motivo} for s in sucesos if s.tipo == "aviso"]
        with self._con() as c:
            c.execute("INSERT OR REPLACE INTO ultima_pasada VALUES (1,?,?)", (self.reloj(), json.dumps(avisos)))
        return sucesos

    def ultima_pasada(self) -> dict | None:
        """`acabada` (segundos desde 1970) y `avisos` (`vault_id` y `motivo`); `None` si aún no ha habido ninguna."""
        with self._con() as c:
            f = c.execute("SELECT acabada, avisos_json FROM ultima_pasada").fetchone()
        return None if f is None else {"acabada": f["acabada"], "avisos": json.loads(f["avisos_json"])}

    def _pasada(self) -> list[Suceso]:
        ahora = self.reloj()
        try:
            bovedas, sucesos = self.bovedas()
        except OSError:
            return [Suceso("aviso", "", "", motivo="raiz_no_disponible")]
        with self._con() as c:
            conocidas = {f[0] for f in c.execute("SELECT DISTINCT vault_id FROM documentos WHERE estado='vigente'")}
            if not bovedas and conocidas:
                # Raíz sin ninguna bóveda y un inventario con documentos: montaje caído, no un borrado masivo.
                return sucesos + [Suceso("aviso", "", "", motivo="raiz_vacia_posible_montaje_caido")]
            for v in sorted(conocidas - set(bovedas)):
                sucesos.append(Suceso("aviso", v, "", motivo="boveda_desaparecida_posible_montaje_caido"))
            for vault_id, directorio in sorted(bovedas.items()):
                c.execute("SAVEPOINT boveda")
                try:
                    sucesos += self._boveda(c, vault_id, directorio, ahora)
                    c.execute("RELEASE boveda")
                except (OSError, sqlite3.Error):
                    c.execute("ROLLBACK TO boveda")
                    c.execute("RELEASE boveda")
                    sucesos.append(Suceso("aviso", vault_id, "", motivo="boveda_ilegible"))
            sucesos += self._reintentar_escritor(c)
        return sucesos

    # ------------------------------------------------------------------ escritor (con reintento)
    def _al_escritor(self, c: sqlite3.Connection, accion: str, vault_id: str, document_id: str,
                     ruta: str | None) -> list[Suceso]:
        """`cambiar_ruta` en el escritor. Si no está o no responde, o falla su código: pendiente, se reintenta (y se dice en
        `_reintentar_escritor`). Si lo rechaza con su código, no se reintenta sin fin: se dice aquí."""
        if self.escritor is None:          # lector aislado (sin escritor configurado): nada que comunicar
            return []
        rechazo = []
        try:
            if accion == "cambiar_ruta":   # reponer una fuente lo decide una persona: lo que quedara pendiente de antes se olvida
                self.escritor.cambiar_ruta(vault_id, document_id, ruta)
        except Exception as exc:  # noqa: BLE001
            codigo = getattr(exc, "codigo", None)
            if es_pasajero(exc) or not isinstance(codigo, str):
                c.execute("INSERT INTO pendientes_escritor (vault_id, document_id, accion, ruta, intentos) VALUES"
                          " (?,?,?,?,1) ON CONFLICT(vault_id, document_id, accion) DO UPDATE SET ruta=excluded.ruta,"
                          " intentos=intentos+1", (vault_id, document_id, accion, ruta))
                return []
            if codigo != "FUENTE_NO_PUBLICADA":         # aún no se ha publicado: no hay ruta que cambiar
                rechazo = [Suceso("aviso", vault_id, ruta or "", motivo=f"{accion}_rechazado_por_el_escritor",
                                  document_id=document_id)]
        c.execute("DELETE FROM pendientes_escritor WHERE vault_id=? AND document_id=? AND accion=?",
                  (vault_id, document_id, accion))
        return rechazo

    def _reintentar_escritor(self, c: sqlite3.Connection) -> list[Suceso]:
        out = []
        for f in c.execute("SELECT * FROM pendientes_escritor ORDER BY vault_id, document_id, accion").fetchall():
            out += self._al_escritor(c, f["accion"], f["vault_id"], f["document_id"], f["ruta"])
            if c.execute("SELECT 1 FROM pendientes_escritor WHERE vault_id=? AND document_id=? AND accion=?",
                         (f["vault_id"], f["document_id"], f["accion"])).fetchone():
                out.append(Suceso("aviso", f["vault_id"], f["ruta"] or "", motivo=f"{f['accion']}_pendiente_en_escritor",
                                  document_id=f["document_id"]))
        return out

    def pendientes_escritor(self) -> list[dict]:
        with self._con() as c:
            return [dict(f) for f in c.execute("SELECT * FROM pendientes_escritor ORDER BY vault_id, document_id")]

    # ------------------------------------------------------------------ una bóveda
    def _boveda(self, c: sqlite3.Connection, vault_id: str, directorio: str, ahora: float) -> list[Suceso]:
        base = self.raiz / directorio
        previos = {f["ruta"]: dict(f) for f in c.execute("SELECT * FROM documentos WHERE vault_id=?", (vault_id,))}
        observados = {f["ruta"]: (f["tamano"], f["mtime_ns"])
                      for f in c.execute("SELECT * FROM observados WHERE vault_id=?", (vault_id,))}
        malos: list[tuple[str, str]] = []
        vistos = list(self._ficheros(base, "", malos))
        if not vistos and any(p["estado"] == "vigente" for p in previos.values()):
            # Bóveda vacía con documentos vigentes: posible montaje caído. Nada se señala ni se olvida.
            return [Suceso("aviso", vault_id, "", motivo="boveda_vacia_posible_montaje_caido")]
        sucesos: list[Suceso] = self._omitidos(c, vault_id, malos)
        c.execute("DELETE FROM observados WHERE vault_id=?", (vault_id,))
        presentes: set[str] = set()
        estables: dict[str, tuple[str, os.stat_result]] = {}
        for ruta, st in vistos:
            presentes.add(ruta)
            c.execute("INSERT INTO observados VALUES (?,?,?,?)", (vault_id, ruta, st.st_size, st.st_mtime_ns))
            p = previos.get(ruta)
            # Sin cambios: mismo tamaño, mtime e inodo (un renombrado en cadena conserva mtime y puede conservar el
            # tamaño; el inodo de la ruta cambia).
            if p is not None and (p["estado"] == "vigente" or p["regreso_hash"]) and \
                    (p["tamano"], p["mtime_ns"], p["inodo"]) == (st.st_size, st.st_mtime_ns, _inodo(st)):
                continue
            if observados.get(ruta) != (st.st_size, st.st_mtime_ns) or ahora - st.st_mtime_ns / 1e9 < self.estable_s:
                continue                                                   # a medio copiar o recién tocado
            try:
                h = self._hash(base / ruta)
                st2 = os.stat(base / ruta, follow_symlinks=False)
            except OSError:
                sucesos += self._omitidos(c, vault_id, [(ruta, "entrada_ilegible")], limpiar=False)
                continue
            if (st2.st_size, st2.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
                continue                                                   # cambió mientras se leía
            estables[ruta] = (h, st)

        # 1) Plan de movimientos por hash, ANTES de escribir. Origen posible: un documento (no dado de baja) cuya
        # ruta ya no está, cuya ruta tiene ahora otro contenido, o que perdió su ruta en una pasada anterior
        # (desplazado: su contenido puede aparecer después en otra ruta, p. ej. el final de una cadena de
        # renombrados que aún no era estable). Destino: una ruta estable cuyo contenido no es el del documento
        # que vivía en ella.
        cambiadas = {r for r, (h, _) in estables.items()
                     if r in previos and previos[r]["source_hash"] != h}
        origenes: dict[str, list[str]] = {}
        for r, p in sorted(previos.items()):
            if p["estado"] != "baja" and (r.startswith(DESPLAZADO) or r not in presentes or r in cambiadas):
                origenes.setdefault(p["source_hash"], []).append(r)
        destinos = [r for r in estables if r not in previos or previos[r]["estado"] == "baja" or r in cambiadas]
        movimientos: dict[str, str] = {}                                   # destino -> origen
        usados: set[str] = set()
        for r in sorted(destinos, key=lambda r: (r in previos, r)):         # rutas nuevas primero
            cand = [o for o in origenes.get(estables[r][0], []) if o != r and o not in usados]
            if cand:
                movimientos[r] = cand[0]
                usados.add(cand[0])
        # 2) Aplicación en dos fases (ninguna ruta pisa a otra a medias): primero se apartan los que se mueven y
        # los que pierden su ruta; después cada movido ocupa su destino.
        movidos = {o: previos[o]["document_id"] for o in movimientos.values()}
        for o, doc in movidos.items():
            c.execute("UPDATE documentos SET ruta=? WHERE vault_id=? AND document_id=?", (DESPLAZADO + doc, vault_id, doc))
        desplazados = []
        for r in movimientos:
            p = previos.get(r)
            if p is not None and r not in movidos:                         # su ruta la ocupa otro documento
                c.execute("UPDATE documentos SET ruta=?, ruta_anterior=?, estado=CASE WHEN estado='baja' THEN 'baja'"
                          " ELSE 'desaparecido' END, actualizado=?, regreso_hash=NULL, regreso_pendiente=0"
                          " WHERE vault_id=? AND document_id=?",
                          (DESPLAZADO + p["document_id"], r, ahora, vault_id, p["document_id"]))
                if p["estado"] == "vigente":
                    desplazados.append(p)
        for r, o in sorted(movimientos.items()):
            h, st = estables[r]
            doc = movidos[o]
            anterior = previos[o]["ruta_anterior"] if o.startswith(DESPLAZADO) else o     # la ruta real
            c.execute("UPDATE documentos SET ruta=?, ruta_anterior=?, tamano=?, mtime_ns=?, inodo=?, actualizado=?,"
                      " estado='vigente' WHERE vault_id=? AND document_id=?",
                      (r, anterior, st.st_size, st.st_mtime_ns, _inodo(st), ahora, vault_id, doc))
            if self.cola is not None:
                self.cola.actualizar_ruta(vault_id, doc, r, h, previos[o]["revision"])
            sucesos.append(Suceso("renombrado", vault_id, r, h, ruta_anterior=anterior, document_id=doc,
                                  revision=previos[o]["revision"]))
            sucesos += self._al_escritor(c, "cambiar_ruta", vault_id, doc, r)
        # 3) Lo que no es un movimiento: tocado, reaparecido, regreso tras una baja, cambio o alta.
        for ruta in sorted(r for r in estables if r not in movimientos):
            h, st = estables[ruta]
            p = c.execute("SELECT * FROM documentos WHERE vault_id=? AND ruta=?", (vault_id, ruta)).fetchone()
            if p is not None and p["source_hash"] == h and p["estado"] != "baja":
                c.execute("UPDATE documentos SET tamano=?, mtime_ns=?, inodo=?, actualizado=?, estado='vigente'"
                          " WHERE vault_id=? AND ruta=?", (st.st_size, st.st_mtime_ns, _inodo(st), ahora, vault_id, ruta))
                if p["estado"] != "vigente":
                    sucesos.append(Suceso("reaparecido", vault_id, ruta, h, document_id=p["document_id"],
                                          revision=p["revision"]))
                continue                                                   # tocado sin cambiar el contenido
            if p is not None and p["estado"] == "baja":                    # la dio una persona: ni se repone ni se procesa
                c.execute("UPDATE documentos SET tamano=?, mtime_ns=?, inodo=?, regreso_hash=?, regreso_pendiente=CASE WHEN"
                          " regreso_hash=? THEN regreso_pendiente ELSE 1 END, actualizado=? WHERE vault_id=? AND ruta=?",
                          (st.st_size, st.st_mtime_ns, _inodo(st), h, h, ahora, vault_id, ruta))
                if p["regreso_hash"] != h:
                    sucesos.append(Suceso("regreso", vault_id, ruta, h, document_id=p["document_id"], revision=p["revision"],
                                          motivo="mismo_contenido" if h == p["source_hash"] else "otro_contenido"))
                continue
            if p is None:
                tipo, doc, revision = "alta", self._id_nuevo(c, vault_id, ruta, h), 1
                c.execute("INSERT INTO documentos (vault_id, directorio, ruta, source_hash, tamano, mtime_ns, estado,"
                          " actualizado, document_id, revision, inodo) VALUES (?,?,?,?,?,?,'vigente',?,?,?,?)",
                          (vault_id, directorio, ruta, h, st.st_size, st.st_mtime_ns, ahora, doc, revision, _inodo(st)))
            else:
                tipo, doc, revision = "cambio", p["document_id"], int(p["revision"]) + 1     # mismo id, revisión nueva
                c.execute("UPDATE documentos SET source_hash=?, tamano=?, mtime_ns=?, inodo=?, estado='vigente',"
                          " actualizado=?, revision=? WHERE vault_id=? AND ruta=?",
                          (h, st.st_size, st.st_mtime_ns, _inodo(st), ahora, revision, vault_id, ruta))
            job = (self.cola.encolar(vault_id, directorio, ruta, h, document_id=doc, revision=revision)
                   if self.cola is not None else None)
            sucesos.append(Suceso(tipo, vault_id, ruta, h, job_id=job, document_id=doc, revision=revision))
        # 4) Desaparecidos: vigentes cuya ruta ya no está y que no se movieron. Señalados, nunca borrados.
        for ruta, p in sorted(previos.items()):
            if p["regreso_hash"] and ruta not in presentes:                # volvió y se ha vuelto a ir: nada que decidir
                c.execute("UPDATE documentos SET regreso_hash=NULL, regreso_pendiente=0 WHERE vault_id=? AND document_id=?",
                          (vault_id, p["document_id"]))
            if p["estado"] == "vigente" and ruta not in presentes and ruta not in movidos:
                c.execute("UPDATE documentos SET estado='desaparecido', actualizado=? WHERE vault_id=? AND ruta=?",
                          (ahora, vault_id, ruta))
                sucesos.append(Suceso("desaparecido", vault_id, ruta, p["source_hash"], motivo="ausente_del_origen",
                                      document_id=p["document_id"]))
        for p in desplazados:
            sucesos.append(Suceso("desaparecido", vault_id, p["ruta"], p["source_hash"], motivo="ruta_ocupada_por_otro",
                                  document_id=p["document_id"]))
        return sucesos

    @staticmethod
    def _omitidos(c: sqlite3.Connection, vault_id: str, malos: list[tuple[str, str]], limpiar: bool = True
                  ) -> list[Suceso]:
        """Cada entrada omitida se dice UNA vez (y otra vez si deja de estarlo y vuelve)."""
        previos = {(f["ruta"], f["motivo"]) for f in c.execute("SELECT * FROM omitidos WHERE vault_id=?", (vault_id,))}
        ahora = set(malos)
        if limpiar:
            for r, m in previos - ahora:
                c.execute("DELETE FROM omitidos WHERE vault_id=? AND ruta=? AND motivo=?", (vault_id, r, m))
        out = []
        for r, m in sorted(ahora - previos):
            c.execute("INSERT OR IGNORE INTO omitidos VALUES (?,?,?)", (vault_id, r, m))
            out.append(Suceso("omitido", vault_id, r, motivo=m))
        return out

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
        """Rehace el inventario perdido de cada bóveda desde lo publicado: mismos `document_id` y revisiones, sin
        encolar nada. Solo para bóvedas sin inventario (nunca mezcla dos fuentes de verdad). La pasada siguiente
        compara por hash: lo igual no genera sucesos, lo movido es un renombrado con su id y lo ausente queda
        señalado. Lo retirado vuelve como baja; si hoy otro documento ocupa su ruta, sin ruta propia."""
        bovedas, _ = self.bovedas()
        hechos: dict[str, int] = {}
        ahora = self.reloj()
        with self._con() as c:
            for vault_id, directorio in sorted(bovedas.items()):
                if c.execute("SELECT 1 FROM documentos WHERE vault_id=? LIMIT 1", (vault_id,)).fetchone():
                    continue
                n = 0
                ocupadas: set[str] = set()
                for d in sorted(publicado.documentos_publicados(vault_id), key=lambda d: d.retirado):     # lo vigente, primero
                    if not d.document_id.startswith(f"doc:{vault_id}:"):
                        raise ConfiguracionInvalida(f"{vault_id}: lo publicado trae un documento de otra bóveda")
                    # tamaño y mtime desconocidos (-1): la pasada siguiente vuelve a calcular el hash.
                    sin_ruta = d.retirado and d.vault_path in ocupadas
                    ocupadas.add(d.vault_path)
                    c.execute("INSERT OR IGNORE INTO documentos (vault_id, directorio, ruta, ruta_anterior, source_hash, tamano,"
                              " mtime_ns, estado, actualizado, document_id, revision) VALUES (?,?,?,?,?,-1,-1,?,?,?,?)",
                              (vault_id, directorio, DESPLAZADO + d.document_id if sin_ruta else d.vault_path,
                               d.vault_path if sin_ruta else None, d.source_hash, "baja" if d.retirado else "vigente", ahora,
                               d.document_id, int(getattr(d, "revision", 1) or 1)))
                    n += c.execute("SELECT changes()").fetchone()[0]
                hechos[vault_id] = n
        return hechos

    def documentos(self, vault_id: str) -> dict[str, dict]:
        with self._con() as c:
            return {f["ruta"]: dict(f) for f in c.execute("SELECT * FROM documentos WHERE vault_id=?", (vault_id,))}

    def omitidos(self, vault_id: str) -> list[dict]:
        """Los ficheros y carpetas que la última pasada no pudo leer, con su motivo: `ruta` y `motivo`."""
        with self._con() as c:
            return [dict(f) for f in c.execute("SELECT ruta, motivo FROM omitidos WHERE vault_id=? ORDER BY motivo, ruta", (vault_id,))]

    def leido(self, vault_id: str, ruta: str, source_hash: str) -> dict | None:
        """Su entrada del inventario, si lo último que se leyó de él fue ese contenido. No mira el disco."""
        d = self.documentos(vault_id).get(ruta)
        return d if d is not None and d["estado"] == "vigente" and d["source_hash"] == source_hash else None

    def copiar_leido(self, vault_id: str, ruta: str, source_hash: str, destino: BinaryIO, maximo: int) -> bool:
        """Copia el fichero si sigue siendo el que se leyó con ese contenido. Se abre UNA vez, sin seguir enlaces en ningún tramo, y se
        comprueba lo que se ha abierto (tamaño y fecha, los del inventario), antes y después de copiarlo. No vuelve a calcular su hash."""
        d, directorio = self.leido(vault_id, ruta, source_hash), self.bovedas()[0].get(vault_id)
        tramos = ruta.split("/")
        if d is None or directorio is None or d["tamano"] > maximo or {"", ".", ".."} & set(tramos):
            return False

        def el_mismo(fd: int) -> bool:
            st = os.fstat(fd)
            return stat.S_ISREG(st.st_mode) and (st.st_size, st.st_mtime_ns) == (d["tamano"], d["mtime_ns"])
        fd = os.open(self.raiz, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for i, tramo in enumerate([directorio, *tramos]):
                ultimo = i == len(tramos)
                siguiente = os.open(tramo, os.O_RDONLY | os.O_NOFOLLOW | (os.O_NONBLOCK if ultimo else os.O_DIRECTORY), dir_fd=fd)
                os.close(fd)
                fd = siguiente
            if not el_mismo(fd):
                return False
            quedan = d["tamano"]
            while quedan and (trozo := os.read(fd, min(quedan, 1 << 20))):
                destino.write(trozo)
                quedan -= len(trozo)
            return not quedan and el_mismo(fd)
        finally:
            os.close(fd)

    def hash_en_disco(self, vault_id: str, ruta: str) -> str | None:
        """El del fichero que hay ahora en esa ruta de la bóveda; `None` si no está o no se puede leer."""
        directorio = self.bovedas()[0].get(vault_id)
        try:
            return self._hash(self.raiz / directorio / ruta) if directorio is not None else None
        except OSError:
            return None

    def en_disco(self, vault_id: str, document_id: str) -> str:
        """Para confirmar una baja: 'ausente' (el montaje responde y el documento no está en su ruta), 'presente'
        o 'montaje_no_disponible' (la bóveda no se ve o está vacía: no se puede afirmar nada)."""
        bovedas, _ = self.bovedas()
        directorio = bovedas.get(vault_id)
        if directorio is None:
            return "montaje_no_disponible"
        base = self.raiz / directorio
        try:
            with os.scandir(base) as it:
                if not any(True for _ in it):
                    return "montaje_no_disponible"
        except OSError:
            return "montaje_no_disponible"
        with self._con() as c:
            f = c.execute("SELECT ruta, ruta_anterior, source_hash FROM documentos WHERE vault_id=? AND document_id=?",
                          (vault_id, document_id)).fetchone()
        if f is None:
            return "ausente"
        ruta = f["ruta_anterior"] if f["ruta"].startswith(DESPLAZADO) else f["ruta"]
        p = base / ruta
        try:
            return "presente" if p.is_file() and self._hash(p) == f["source_hash"] else "ausente"
        except OSError:
            return "montaje_no_disponible"
