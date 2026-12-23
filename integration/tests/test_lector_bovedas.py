"""Lector de bóvedas sobre un árbol temporal de solo lectura (nunca las bóvedas reales)."""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest

from s9k_integracion.cola import Cola
from s9k_integracion.lector_bovedas import LectorBovedas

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
    assert _pasada_sin_escribir(raiz, lector)[0] == []                 # primera vista: aún no consta estable
    tipos, s = _pasada_sin_escribir(raiz, lector)
    assert tipos == [("alta", "b.txt"), ("alta", "notas/a.md")]          # ni plantilla, ni ocultos, ni temporales
    assert {x.vault_id for x in s} == {"b-veda-uno"} and all(cola.trabajo(x.job_id)["estado"] == "pendiente" for x in s)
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
    assert lector.documentos("b-veda-uno")["c.txt"]["estado"] == "vigente" and "b.txt" not in lector.documentos("b-veda-uno")
    assert s[0].ruta_anterior == "b.txt" and s[0].job_id is None and s[1].job_id        # mismo contenido: no se reprocesa
    (base / "notas" / "a.md").unlink()
    tipos, s = _pasada_sin_escribir(raiz, lector)
    assert tipos == [("desaparecido", "notas/a.md")]
    inv = lector.documentos("b-veda-uno")
    assert inv["notas/a.md"]["estado"] == "desaparecido"                # señalado, no borrado
    assert _pasada_sin_escribir(raiz, lector)[0] == []                 # se señala una vez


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
