"""`herramientas/medir_fragmentos.py` corta como el worker y cuenta bien lo que sigue igual."""
import importlib.util
import random
from pathlib import Path

import pytest

from escritor_fabrica import V
from s9k_contrato.ids import config_id, derive_id
from s9k_integracion.documentos import leer_texto
from s9k_integracion.fragmentacion import fragmentar

_spec = importlib.util.spec_from_file_location("medir_fragmentos", Path(__file__).resolve().parents[1] / "herramientas" / "medir_fragmentos.py")
medir = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(medir)


@pytest.mark.parametrize("forma", medir.FORMAS)
def test_corta_como_el_worker_y_cuenta_lo_que_cambia(forma):
    m, azar = medir.Medida(100, forma), random.Random(1)
    nombre, separa = medir.FORMAS[forma]
    chunks = fragmentar(leer_texto(separa.join(b.texto for b in m.bloques).encode(), nombre=nombre), vault_id=V, vault_path=nombre,
                        source_hash="sha256:" + "a" * 64, document_revision=1, run_id=derive_id("run", V, "1"), job_id=derive_id("job", V, "1"),
                        config_snapshot_id=config_id("prueba", "1"))
    assert m.textos == [c.text for c in chunks] and len(chunks) > 5
    assert m.con({}, azar) == {"fragmentos": len(chunks), "rehechos": 0, "tocados": 0}
    ultimo = m.con({m.prosa[-1]: "cambiar"}, azar)           # lo de delante no se mueve
    assert ultimo["tocados"] == 1 and 1 <= ultimo["rehechos"] <= 2
    assert len(medir.medir(100, forma, 2)) == 11
