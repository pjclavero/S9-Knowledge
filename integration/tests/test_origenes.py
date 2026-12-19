"""§10 (ronda 2): identidad de bóvedas y documentos independiente del servidor; desconexión ≠ borrado.

Dos «servidores» simulados con directorios locales en rutas distintas.
"""
from __future__ import annotations

import shutil
from datetime import datetime, timezone

import pytest

from s9k_contrato.ids import config_id, derive_id

from s9k_integracion.documentos import leer_fuente
from s9k_integracion.errores import ConfiguracionInvalida
from s9k_integracion.fragmentacion import fragmentar
from s9k_integracion.origenes import (ConexionDocumental, EstadoDocumento, Inventario, OrigenLocal,
                                      reconciliar)

DOCS = {"mundo-a/historia/cronica.txt": "Ana fundó Roma en el año 12.\n\nLuego partió.",
        "mundo-a/mapa.md": "# Mapa\n\nRoma está al sur.",
        "mundo-b/notas.txt": "Otra bóveda."}


def _servidor(base, raiz):
    r = base / raiz
    for rel, txt in DOCS.items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(txt, encoding="utf-8")
    return r


def _chunk_ids(origen, vault, rel):
    datos = origen.leer(vault, rel)
    doc = leer_fuente(datos, nombre=rel)
    e = next(x for x in origen.listar(vault) if x.ruta_relativa == rel)
    return [c.chunk_id for c in fragmentar(doc, vault_id=vault, vault_path=rel, source_hash=e.source_hash,
                                           document_revision=1, run_id=derive_id("run", vault, "r"),
                                           job_id=derive_id("job", vault, "j"), config_snapshot_id=config_id("c"),
                                           max_caracteres=20, created_at=datetime(2026, 12, 19, tzinfo=timezone.utc))]


def test_identidad_no_depende_del_servidor_ni_de_la_raiz(tmp_path):
    a = OrigenLocal(_servidor(tmp_path, "servidor-uno/datos"), nombre="uno")
    b = OrigenLocal(_servidor(tmp_path, "otro/montaje/rol"), nombre="dos")
    c1 = ConexionDocumental("Nextcloud A", "https://nube-a.example/remote.php/dav/files/lector", "lector", "nube-a", "datos")
    c2 = ConexionDocumental("Nextcloud B", "http://nube-b.example:8080/dav", "otro", "nube-b", "/montaje/rol/")
    assert c2.raiz == "montaje/rol" and "example" not in repr(c1)
    assert a.listar_bovedas() == b.listar_bovedas() == ["mundo-a", "mundo-b"]
    for v in ("mundo-a", "mundo-b"):
        assert a.listar(v) == b.listar(v)
    assert _chunk_ids(a, "mundo-a", "historia/cronica.txt") == _chunk_ids(b, "mundo-a", "historia/cronica.txt")
    _, inv = reconciliar(Inventario(), a)
    texto = repr(inv.documentos) + repr(a.listar("mundo-a"))
    assert all(x not in texto for x in ("servidor-uno", "nube-a", str(tmp_path)))
    assert reconciliar(Inventario(), b)[1].huella() == inv.huella()


def test_desconexion_no_es_borrado(tmp_path):
    raiz = _servidor(tmp_path, "srv")
    origen = OrigenLocal(raiz)
    _, inv = reconciliar(Inventario(), origen)
    (raiz / "mundo-a/mapa.md").write_text("# Mapa\n\nRoma está al norte.", encoding="utf-8")
    (raiz / "mundo-a/historia/cronica.txt").unlink()
    cambios, inv2 = reconciliar(inv, origen)
    est = {c.ruta_relativa: c.estado for c in cambios}
    assert est == {"mapa.md": EstadoDocumento.modificado, "historia/cronica.txt": EstadoDocumento.borrado,
                   "notas.txt": EstadoDocumento.sin_cambios}
    mapa = next(c for c in cambios if c.ruta_relativa == "mapa.md")
    assert mapa.document_id == next(d for d, t in inv.documentos.items() if t[1] == "mapa.md")   # mismo id, otra versión
    shutil.rmtree(raiz / "mundo-b")                       # la bóveda deja de aparecer: no prueba borrado
    cambios, inv3 = reconciliar(inv2, origen)
    assert {c.ruta_relativa: c.estado for c in cambios} == {"mapa.md": EstadoDocumento.sin_cambios,
                                                             "notas.txt": EstadoDocumento.no_disponible}
    raiz.rename(tmp_path / "desmontado")                  # y después el origen entero desaparece
    cambios, inv3 = reconciliar(inv3, origen)
    assert {c.estado for c in cambios} == {EstadoDocumento.no_disponible}
    assert inv3.documentos == inv2.documentos


@pytest.mark.parametrize("kw", [dict(url_webdav="https://lector:clave@nube.example/dav"),
                                dict(credencial_ref="Clave Secreta"),
                                dict(credencial_ref="nvapi-" + "a" * 30),
                                dict(raiz="../fuera")])
def test_conexion_rechaza_credenciales_y_rutas_fuera(kw):
    base = dict(nombre="N", url_webdav="https://nube.example/dav", usuario="lector", credencial_ref="nube", raiz="")
    with pytest.raises(ConfiguracionInvalida):
        ConexionDocumental(**(base | kw))
