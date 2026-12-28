"""Lector de bóvedas sobre un árbol temporal de solo lectura (nunca las bóvedas reales)."""
from __future__ import annotations

import io
import os
import stat
import time
from pathlib import Path

import pytest

from s9k_contrato.ejecucion import JobState

from s9k_integracion.cola import Cola
from s9k_integracion.fragmentacion import id_documento
from s9k_integracion.lector_bovedas import DocumentoPublicado, LectorBovedas, vault_id_de

V1 = vault_id_de("Bóveda Uno")

VIEJO = time.time() - 3600


def _escribir(p: Path, texto: str, mtime: float = VIEJO) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(texto, encoding="utf-8")
    os.utime(p, (mtime, mtime))


def _solo_lectura(raiz: Path, si: bool) -> None:
    for d, dirs, fs in os.walk(raiz):
        for n in fs + dirs + [""]:
            p = Path(d) / n
            m = p.stat().st_mode
            p.chmod(m & ~0o222 if si else m | stat.S_IWUSR)


def _foto(raiz: Path) -> dict:
    out = {}
    for d, dirs, fs in os.walk(raiz):
        for n in dirs + fs:
            p = Path(d) / n
            st = p.lstat()
            out[str(p.relative_to(raiz))] = (st.st_mode, st.st_size, st.st_mtime_ns,
                                             p.read_bytes() if p.is_file() else None)
    return out


@pytest.fixture
def arbol(tmp_path):
    raiz = tmp_path / "montaje"
    _escribir(raiz / "Bóveda Uno" / "notas" / "a.md", "Ana vive en Roma.")
    _escribir(raiz / "Bóveda Uno" / "b.txt", "El puerto abre al alba.")
    _escribir(raiz / "Bóveda Uno" / "_plantilla" / "ficha.md", "Nombre: ___")
    _escribir(raiz / "Bóveda Uno" / ".oculto.md", "no")
    _escribir(raiz / "Bóveda Uno" / "subida.pdf.ocTransferId123.part", "%PDF-a medias")
    _escribir(raiz / "Bóveda Uno" / "~$borrador.md", "no")
    _escribir(raiz / "Bóveda Uno" / "foto.xyz", "formato que no se lee")
    _escribir(raiz / "Bóveda Uno" / "copiando.md", "recién llegado", mtime=time.time())
    cola = Cola(tmp_path / "estado" / "cola.db")
    lector = LectorBovedas(raiz, tmp_path / "estado" / "inventario.db", cola, estable_s=120)
    yield raiz, cola, lector
    _solo_lectura(raiz, False)


def _pasada_sin_escribir(raiz, lector):
    """Cada pasada sobre el árbol sin permiso de escritura y con instantánea idéntica antes y después."""
    _solo_lectura(raiz, True)
    antes = _foto(raiz)
    s = lector.pasada()
    assert _foto(raiz) == antes
    _solo_lectura(raiz, False)
    return [(x.tipo, x.ruta) for x in s], s


def test_altas_estables_y_exclusiones(arbol):
    raiz, cola, lector = arbol
    assert _pasada_sin_escribir(raiz, lector)[0] == [("omitido", "foto.xyz")]   # primera vista: aún no consta estable
    tipos, s = _pasada_sin_escribir(raiz, lector)
    assert tipos == [("alta", "b.txt"), ("alta", "notas/a.md")]          # ni plantilla, ni ocultos, ni temporales
    assert {x.vault_id for x in s} == {V1} and all(cola.trabajo(x.job_id)["estado"] == "pendiente" for x in s)
    assert _pasada_sin_escribir(raiz, lector)[0] == []                 # idempotente


def test_a_medio_copiar_no_se_procesa(arbol):
    raiz, _, lector = arbol
    for _ in range(3):
        assert "copiando.md" not in [r for _, r in _pasada_sin_escribir(raiz, lector)[0]]
    creciendo = raiz / "Bóveda Uno" / "grande.txt"
    _escribir(creciendo, "parte 1")
    _pasada_sin_escribir(raiz, lector)
    _escribir(creciendo, "parte 1 parte 2")                            # sigue creciendo entre pasadas
    assert ("alta", "grande.txt") not in _pasada_sin_escribir(raiz, lector)[0]
    assert ("alta", "grande.txt") in _pasada_sin_escribir(raiz, lector)[0]


def test_cambio_renombrado_y_desaparicion_por_hash(arbol):
    raiz, cola, lector = arbol
    _pasada_sin_escribir(raiz, lector), _pasada_sin_escribir(raiz, lector)
    base = raiz / "Bóveda Uno"
    _escribir(base / "notas" / "a.md", "Ana vive en Nápoles.", mtime=VIEJO + 60)
    (base / "b.txt").rename(base / "c.txt")
    assert _pasada_sin_escribir(raiz, lector)[0] == [("desaparecido", "b.txt")]   # c.txt aún no consta estable
    tipos, s = _pasada_sin_escribir(raiz, lector)
    assert tipos == [("renombrado", "c.txt"), ("cambio", "notas/a.md")]
    assert lector.documentos(V1)["c.txt"]["estado"] == "vigente" and "b.txt" not in lector.documentos(V1)
    assert s[0].ruta_anterior == "b.txt" and s[0].job_id is None and s[1].job_id        # mismo contenido: no se reprocesa
    (base / "notas" / "a.md").unlink()
    tipos, s = _pasada_sin_escribir(raiz, lector)
    assert tipos == [("desaparecido", "notas/a.md")]
    inv = lector.documentos(V1)
    assert inv["notas/a.md"]["estado"] == "desaparecido"                # señalado, no borrado
    assert _pasada_sin_escribir(raiz, lector)[0] == []                 # se señala una vez


def test_se_copia_el_fichero_que_se_leyo_solo_si_sigue_igual(arbol):
    raiz, _, lector = arbol
    lector.pasada()
    lector.pasada()
    suyo = lector.documentos(V1)["b.txt"]["source_hash"]
    p = raiz / "Bóveda Uno" / "b.txt"
    texto = p.read_bytes()

    def copia(ruta="b.txt", h=suyo, maximo=10_000):
        destino = io.BytesIO()
        try:
            return destino.getvalue() if lector.copiar_leido(V1, ruta, h, destino, maximo) else None
        except OSError:
            return None
    assert copia() == texto and copia(maximo=len(texto) - 1) is None
    for ruta, h in (("b.txt", "sha256:" + "0" * 64), ("no-esta.txt", suyo), ("../Bóveda Uno/b.txt", suyo)):
        assert copia(ruta, h) is None
    fuera = raiz.parent / "fuera.txt"                          # el mismo tamaño y la misma fecha, pero por un enlace
    fuera.write_bytes(b"x" * len(texto))
    st = p.stat()
    os.utime(fuera, ns=(st.st_atime_ns, st.st_mtime_ns))
    p.unlink()
    p.symlink_to(fuera)
    assert copia() is None
    p.unlink()
    assert copia() is None
    _escribir(p, "El puerto abre al alba, y cierra tarde.")
    assert copia() is None and lector.leido(V1, "b.txt", suyo)  # la entrada no cambia hasta la siguiente pasada


def test_queda_dicho_cuando_acabo_la_ultima_pasada_y_que_no_pudo_mirar(arbol):
    raiz, _, lector = arbol
    assert lector.ultima_pasada() is None
    lector.reloj = lambda: VIEJO + 1000
    lector.pasada()
    assert lector.ultima_pasada() == {"acabada": VIEJO + 1000, "avisos": []}
    raiz.rename(raiz.with_name("sin-montar"))
    lector.pasada()
    raiz.with_name("sin-montar").rename(raiz)
    assert lector.ultima_pasada()["avisos"] == [{"vault_id": "", "motivo": "raiz_no_disponible"}]


def test_el_inventario_no_puede_vivir_en_el_origen(tmp_path):
    with pytest.raises(ValueError):
        LectorBovedas(tmp_path, tmp_path / "Bov" / "inv.db")


def test_no_procesa_lo_que_cambia_mientras_se_lee(arbol, monkeypatch):
    raiz, _, lector = arbol
    lector.pasada()
    original = LectorBovedas._hash

    def hash_y_toca(ruta):
        h = original(ruta)
        os.utime(ruta, (VIEJO + 5, VIEJO + 5))                            # otro proceso escribe durante la lectura
        return h
    monkeypatch.setattr(LectorBovedas, "_hash", staticmethod(hash_y_toca))
    assert [x for x in lector.pasada() if x.tipo == "alta"] == []


def test_el_document_id_es_estable_al_renombrar_y_al_cambiar(arbol):
    raiz, cola, lector = arbol
    _pasada_sin_escribir(raiz, lector)
    alta = {x.ruta: x for x in _pasada_sin_escribir(raiz, lector)[1]}
    id_a = alta["notas/a.md"].document_id
    assert id_a == id_documento(V1, "notas/a.md") and cola.trabajo(alta["notas/a.md"].job_id)["document_id"] == id_a
    base = raiz / "Bóveda Uno"
    (base / "otra").mkdir()
    (base / "notas" / "a.md").rename(base / "otra" / "a-movido.md")             # mover dentro de la bóveda
    _escribir(base / "notas" / "a.md", "Otro documento en la ruta vieja.")       # ruta reutilizada
    _escribir(base / "copia.txt", "El puerto abre al alba.")                    # mismo contenido que b.txt
    _pasada_sin_escribir(raiz, lector)
    s = {x.ruta: x for x in _pasada_sin_escribir(raiz, lector)[1]}
    assert s["otra/a-movido.md"].tipo == "renombrado" and s["otra/a-movido.md"].document_id == id_a
    assert s["notas/a.md"].tipo == "alta" and s["notas/a.md"].document_id != id_a       # nunca un id repetido
    assert s["copia.txt"].tipo == "alta" and s["copia.txt"].document_id != alta["b.txt"].document_id
    _escribir(base / "otra" / "a-movido.md", "Ana vive ahora en Nápoles.", mtime=VIEJO + 99)
    _pasada_sin_escribir(raiz, lector)
    (c,) = _pasada_sin_escribir(raiz, lector)[1]
    assert (c.tipo, c.document_id) == ("cambio", id_a) and cola.trabajo(c.job_id)["document_id"] == id_a
    # Mover a otra bóveda: desaparición en una y alta en la otra.
    (raiz / "Otra").mkdir()
    (base / "copia.txt").rename(raiz / "Otra" / "copia.txt")
    tipos = {(x.tipo, x.vault_id, x.ruta) for _ in range(2) for x in _pasada_sin_escribir(raiz, lector)[1]}
    assert ("desaparecido", V1, "copia.txt") in tipos and ("alta", vault_id_de("Otra"), "copia.txt") in tipos


class PublicadoDoble:
    def __init__(self, docs):
        self.docs = docs

    def documentos_publicados(self, vault_id):
        return [d for v, d in self.docs if v == vault_id]


def test_inventario_perdido_se_reconstruye_desde_lo_publicado_sin_duplicados(arbol, tmp_path):
    raiz, cola, lector = arbol
    _pasada_sin_escribir(raiz, lector)
    _pasada_sin_escribir(raiz, lector)
    base = raiz / "Bóveda Uno"
    (base / "b.txt").rename(base / "b-1.txt")                                   # su id ya no sale de su ruta
    _pasada_sin_escribir(raiz, lector)
    _pasada_sin_escribir(raiz, lector)
    antes = lector.documentos(V1)
    assert antes["b-1.txt"]["document_id"] == id_documento(V1, "b.txt")
    publicado = PublicadoDoble([(V1, DocumentoPublicado(f["document_id"], r, f["source_hash"]))
                                for r, f in antes.items()])
    (base / "b-1.txt").rename(base / "b-nuevo.txt")                               # movido mientras no había inventario
    nuevo = LectorBovedas(raiz, tmp_path / "estado" / "inventario-nuevo.db", cola, estable_s=120)
    assert nuevo.reconstruir(publicado) == {V1: 2}
    assert nuevo.reconstruir(publicado) == {}                                   # nunca encima de un inventario
    trabajos = len(cola.trabajos())
    _pasada_sin_escribir(raiz, nuevo)
    tipos = [(x.tipo, x.ruta, x.document_id) for x in _pasada_sin_escribir(raiz, nuevo)[1]]
    assert tipos == [("renombrado", "b-nuevo.txt", antes["b-1.txt"]["document_id"])]   # ni altas ni trabajos nuevos
    despues = nuevo.documentos(V1)
    assert {f["document_id"] for f in despues.values()} == {f["document_id"] for f in antes.values()}
    assert len(cola.trabajos()) == trabajos



# ------------------------------------------------------------------ revisión de ad2066d9 (tanda 2)
def _dos_pasadas(raiz, lector):
    _pasada_sin_escribir(raiz, lector)
    return _pasada_sin_escribir(raiz, lector)[1]


def _mtime(p: Path, t: float) -> None:
    os.utime(p, (t, t))


def test_a_b_a_sube_la_revision_y_cada_version_es_un_trabajo(arbol):
    """(4) Volver al contenido anterior es una revisión nueva: se encola y se reprocesa."""
    raiz, cola, lector = arbol
    alta = {x.ruta: x for x in _dos_pasadas(raiz, lector)}["b.txt"]
    b = raiz / "Bóveda Uno" / "b.txt"
    vistos = [(alta.revision, alta.job_id)]
    for n, texto in enumerate(("El puerto cierra.", "El puerto abre al alba."), 1):
        _escribir(b, texto, mtime=VIEJO + 100 * n)
        (x,) = _dos_pasadas(raiz, lector)
        assert (x.tipo, x.document_id) == ("cambio", alta.document_id)
        vistos.append((x.revision, x.job_id))
    assert [r for r, _ in vistos] == [1, 2, 3] and len({j for _, j in vistos}) == 3
    assert cola.trabajo(vistos[2][1])["revision"] == 3 and cola.trabajo(vistos[2][1])["source_hash"] == alta.source_hash


def test_intercambio_y_cadena_de_renombrados_conservan_cada_id(arbol):
    """(6) Los movimientos se resuelven por hash antes de escribir: a↔b y cap1→cap2→cap3→cap4."""
    raiz, cola, lector = arbol
    base = raiz / "Bóveda Uno"
    for i in (1, 2, 3):
        _escribir(base / f"cap{i}.md", f"Capítulo {i}: texto propio del capítulo {i}.")
    ids = {x.ruta: x.document_id for x in _dos_pasadas(raiz, lector)}
    # Intercambio de contenidos entre b.txt y notas/a.md.
    a, b = base / "notas" / "a.md", base / "b.txt"
    ta, tb = a.read_bytes(), b.read_bytes()
    a.write_bytes(tb), b.write_bytes(ta)
    _mtime(a, VIEJO + 10), _mtime(b, VIEJO + 10)
    s = _dos_pasadas(raiz, lector)
    assert sorted((x.tipo, x.ruta, x.ruta_anterior, x.document_id) for x in s) == [
        ("renombrado", "b.txt", "notas/a.md", ids["notas/a.md"]),
        ("renombrado", "notas/a.md", "b.txt", ids["b.txt"])]
    # Cadena: cada capítulo pasa al número siguiente (cap1 queda libre). cap2 y cap3 se resuelven en la primera
    # pasada; cap4 es una ruta nueva y no es estable hasta la segunda: entretanto, el documento que vivía en cap3
    # queda desplazado, y en la segunda pasada sigue siendo origen de su renombrado (no un alta con id nuevo).
    for i in (3, 2, 1):
        (base / f"cap{i}.md").rename(base / f"cap{i + 1}.md")
    s = [x for _ in range(2) for x in _pasada_sin_escribir(raiz, lector)[1]]
    assert sorted((x.tipo, x.ruta, x.document_id) for x in s if x.tipo != "desaparecido") == sorted(
        ("renombrado", f"cap{i + 1}.md", ids[f"cap{i}.md"]) for i in (1, 2, 3))
    assert {x.ruta_anterior for x in s if x.tipo == "renombrado" and x.ruta == "cap4.md"} == {"cap3.md"}
    assert {d["document_id"] for r, d in lector.documentos(V1).items() if r.startswith("cap")} == {
        ids[f"cap{i}.md"] for i in (1, 2, 3)} and all(d["estado"] == "vigente" for d in lector.documentos(V1).values()
                                                    if d["document_id"] in ids.values())
    inv = lector.documentos(V1)
    for i in (1, 2, 3):                                   # el hash del inventario es el del fichero en su ruta
        assert inv[f"cap{i + 1}.md"]["source_hash"] == LectorBovedas._hash(base / f"cap{i + 1}.md")
    assert len(cola.trabajos()) == len(ids)               # ningún trabajo nuevo: el contenido no cambió


def test_un_renombrado_actualiza_la_ruta_del_trabajo_pendiente_y_avisa_al_escritor(arbol):
    """(5, A2) El trabajo en cola lee la ruta nueva; el escritor recibe `cambiar_ruta`, con reintento."""
    raiz, cola, lector = arbol
    alta = {x.ruta: x for x in _dos_pasadas(raiz, lector)}["b.txt"]

    class Escritor:
        caido, rutas = True, []

        def cambiar_ruta(self, vault_id, document_id, ruta):
            if self.caido:
                raise ConnectionError("grafo inaccesible")
            self.rutas.append((vault_id, document_id, ruta))
    esc = lector.escritor = Escritor()
    base = raiz / "Bóveda Uno"
    (base / "b.txt").rename(base / "b-2.txt")
    s = _dos_pasadas(raiz, lector)
    assert [x.tipo for x in s if x.tipo != "aviso"] == ["renombrado"]
    assert cola.trabajo(alta.job_id)["ruta"] == "b-2.txt"
    assert [(x.motivo, x.document_id) for x in s if x.tipo == "aviso"] == [
        ("cambiar_ruta_pendiente_en_escritor", alta.document_id)]
    esc.caido = False
    assert _pasada_sin_escribir(raiz, lector)[0] == []                        # reintentado y hecho
    assert esc.rutas == [(V1, alta.document_id, "b-2.txt")] and lector.pendientes_escritor() == []


def test_un_renombrado_que_el_escritor_rechaza_se_dice(arbol):
    """(H7) Rechazado con su código: suceso, y no se reintenta. Un fallo del código no es un rechazo: queda pendiente."""
    raiz, _, lector = arbol
    alta = {x.ruta: x for x in _dos_pasadas(raiz, lector)}["b.txt"]
    base = raiz / "Bóveda Uno"

    class Escritor:
        error = TypeError("programación")

        def cambiar_ruta(self, vault_id, document_id, ruta):
            raise self.error
    esc = lector.escritor = Escritor()
    (base / "b.txt").rename(base / "b-2.txt")
    assert [x.motivo for x in _dos_pasadas(raiz, lector) if x.tipo == "aviso"] == ["cambiar_ruta_pendiente_en_escritor"]
    assert [x["document_id"] for x in lector.pendientes_escritor()] == [alta.document_id]
    esc.error = RuntimeError("no")
    esc.error.codigo = "RUTA_NO_VALIDA"
    assert [(x.tipo, x.motivo, x.document_id) for x in lector.pasada()] == [
        ("aviso", "cambiar_ruta_rechazado_por_el_escritor", alta.document_id)]
    assert lector.pendientes_escritor() == [] and lector.pasada() == []
    esc.error.codigo = "FUENTE_NO_PUBLICADA"                 # aún sin publicar: no hay ruta que cambiar, ni nada que decir
    (base / "b-2.txt").rename(base / "b-3.txt")
    assert [x.tipo for x in _dos_pasadas(raiz, lector)] == ["renombrado"] and lector.pendientes_escritor() == []


def test_lo_dado_de_baja_que_vuelve_espera_a_una_persona(arbol):
    """(4, A3, H7) Ni se repone ni se encola solo. Si se vuelve a ir, no hay nada que decidir; si vuelve, se pregunta otra vez."""
    raiz, cola, lector = arbol
    alta = {x.ruta: x for x in _dos_pasadas(raiz, lector)}["b.txt"]
    b = raiz / "Bóveda Uno" / "b.txt"
    contenido = b.read_bytes()
    b.unlink()
    _dos_pasadas(raiz, lector)
    with lector._con() as c:
        c.execute("UPDATE documentos SET estado='baja' WHERE document_id=?", (alta.document_id,))

    lector.escritor, trabajos = object(), len(cola.trabajos())              # no sabe hacer nada: no se le llama
    for _ in range(2):
        b.write_bytes(contenido)
        _mtime(b, VIEJO)
        (x,) = _dos_pasadas(raiz, lector)
        assert (x.tipo, x.document_id, x.motivo, x.job_id) == ("regreso", alta.document_id, "mismo_contenido", None)
        f = lector.documentos(V1)["b.txt"]
        assert (f["estado"], f["revision"], f["regreso_pendiente"], len(cola.trabajos())) == ("baja", 1, 1, trabajos)
        assert lector.pasada() == []
        b.unlink()
        assert lector.pasada() == [] and lector.documentos(V1)["b.txt"]["regreso_pendiente"] == 0


def test_boveda_vacia_desaparecida_o_raiz_vacia_es_un_aviso_no_un_borrado(arbol):
    """(16) Montaje caído: nada se señala como desaparecido."""
    raiz, _, lector = arbol
    _dos_pasadas(raiz, lector)
    base = raiz / "Bóveda Uno"
    aparte = raiz.parent / "aparte"
    base.rename(aparte)
    base.mkdir()
    s = _pasada_sin_escribir(raiz, lector)[1]
    assert [(x.tipo, x.motivo) for x in s] == [("aviso", "boveda_vacia_posible_montaje_caido")]
    base.rmdir()
    (raiz / "Otra").mkdir()
    (raiz / "Otra" / "x.txt").write_text("otra bóveda")
    s = lector.pasada()
    assert ("aviso", V1, "boveda_desaparecida_posible_montaje_caido") in [(x.tipo, x.vault_id, x.motivo) for x in s]
    (raiz / "Otra" / "x.txt").unlink()
    (raiz / "Otra").rmdir()
    assert [(x.tipo, x.motivo) for x in lector.pasada()] == [("aviso", "raiz_vacia_posible_montaje_caido")]
    assert {f["estado"] for f in lector.documentos(V1).values()} == {"vigente"}
    aparte.rename(base)
    assert [x for x in lector.pasada() if x.tipo == "desaparecido"] == []


def test_una_entrada_ilegible_no_aborta_la_boveda_ni_las_demas(arbol):
    """(14) Carpeta sin permiso y nombre que no es UTF-8: se omiten y se dicen; lo demás sigue."""
    if os.geteuid() == 0:
        pytest.skip("root lee cualquier carpeta")
    raiz, _, lector = arbol
    base = raiz / "Bóveda Uno"
    cerrada = base / "cerrada"
    _escribir(cerrada / "dentro.md", "no se puede leer")
    _escribir(raiz / "Segunda" / "s.md", "segunda bóveda")
    malo = os.fsencode(str(base)) + b"/mal\xff.md"
    with open(malo, "wb") as f:
        f.write(b"nombre no UTF-8")
    os.utime(malo, (VIEJO, VIEJO))
    cerrada.chmod(0)
    try:
        s = lector.pasada() + lector.pasada()
    finally:
        cerrada.chmod(0o755)
    tipos = {(x.tipo, x.vault_id, x.ruta, x.motivo) for x in s}
    assert ("omitido", V1, "cerrada", "carpeta_ilegible") in tipos
    assert ("omitido", V1, "mal\ufffd.md", "nombre_no_utf8") in tipos
    dichos = [(x["motivo"], x["ruta"]) for x in lector.omitidos(V1)]
    assert dichos == [("carpeta_ilegible", "cerrada"), ("formato_no_soportado", "foto.xyz"), ("nombre_no_utf8", "mal\ufffd.md")]
    (base / "foto.xyz").unlink()
    lector.pasada()                                          # lo que ya se puede leer o ya no está deja de constar
    assert [x["ruta"] for x in lector.omitidos(V1)] == ["mal\ufffd.md"] and not lector.omitidos(vault_id_de("Segunda"))
    assert ("alta", V1, "b.txt", None) in tipos and ("alta", vault_id_de("Segunda"), "s.md", None) in tipos


def test_dos_carpetas_que_normalizan_igual_son_dos_bovedas(tmp_path):
    """(15) «Casa Uno» y «casa-uno» no comparten id; borrar una no da sus documentos a la otra."""
    raiz = tmp_path / "montaje"
    _escribir(raiz / "Casa Uno" / "a.md", "en la casa con espacio")
    _escribir(raiz / "casa-uno" / "a.md", "en la casa con guion")
    lector = LectorBovedas(raiz, tmp_path / "estado" / "inv.db", estable_s=60)
    lector.pasada()
    s = lector.pasada()
    ids = {x.vault_id for x in s if x.tipo == "alta"}
    assert len(ids) == 2 and "casa-uno" in ids
    docs = {x.vault_id: x.document_id for x in s}
    import shutil
    shutil.rmtree(raiz / "Casa Uno")
    lector.pasada()
    assert lector.documentos("casa-uno")["a.md"]["document_id"] == docs["casa-uno"]
    assert all(x.document_id != docs[vault_id_de("Casa Uno")] for x in lector.pasada())


def test_un_desplazado_que_reaparece_en_otra_ruta_recupera_su_trabajo(arbol):
    """Otro documento ocupa la ruta de A (A queda desplazado y su trabajo falla con `documento_cambiado`); el
    contenido de A aparece después en otra ruta: es un renombrado de A y su trabajo vuelve a la cola."""
    raiz, cola, lector = arbol
    s = {x.ruta: x for x in _dos_pasadas(raiz, lector)}
    a, b = s["notas/a.md"], s["b.txt"]
    base = raiz / "Bóveda Uno"
    contenido_a = (base / "notas" / "a.md").read_bytes()
    (base / "b.txt").replace(base / "notas" / "a.md")             # b ocupa la ruta de a
    _dos_pasadas(raiz, lector)
    t = cola.reclamar("w")
    while t["job_id"] != a.job_id:
        cola.terminar(t["job_id"], t["bloqueado_por"], JobState.completo_sin_hechos)
        t = cola.reclamar("w")
    cola.terminar(t["job_id"], t["bloqueado_por"], JobState.fallido,
                  incidencias=[{"code": "documento_cambiado", "message_es": "documento cambiado"}])
    (base / "c.md").write_bytes(contenido_a)
    os.utime(base / "c.md", (VIEJO, VIEJO))
    r = [x for x in _dos_pasadas(raiz, lector) if x.tipo == "renombrado"]
    assert [(x.ruta, x.ruta_anterior, x.document_id) for x in r] == [("c.md", "notas/a.md", a.document_id)]
    j = cola.trabajo(a.job_id)
    assert (j["estado"], j["ruta"]) == ("pendiente", "c.md") and b.document_id != a.document_id


def test_inodos_de_64_bits_de_un_montaje_de_red(arbol, monkeypatch):
    """Un montaje de red (FUSE) da inodos de 64 bits sin signo, que no caben tal cual en SQLite: se dan de alta igual, sin
    volver a leerse en cada pasada, y un inodo distinto se nota."""
    from types import SimpleNamespace
    raiz, cola, lector = arbol
    de_verdad, inodo = lector._ficheros, [2**64 - 5]

    def con_inodo(base, rel, malos):
        for ruta, st in de_verdad(base, rel, malos):
            yield ruta, SimpleNamespace(st_size=st.st_size, st_mtime_ns=st.st_mtime_ns, st_ino=inodo[0])

    monkeypatch.setattr(lector, "_ficheros", con_inodo)
    lector.pasada()
    assert sorted(s.ruta for s in lector.pasada() if s.tipo == "alta") == ["b.txt", "notas/a.md"]
    leidos = []
    monkeypatch.setattr(lector, "_hash", lambda p, _h=lector._hash: leidos.append(p.name) or _h(p))
    lector.pasada()
    assert leidos == []
    inodo[0] = 2**63 + 1
    lector.pasada()
    assert sorted(leidos) == ["a.md", "b.txt"]
