"""Retirar, reponer, renombrar y enumerar fuentes: lo que usan `decisiones`, `lector_bovedas` y `orden_worker`."""
from __future__ import annotations

import os

import pytest

from escritor_fabrica import P1, P2, RAIZ, V, Lote, elemento, ent, revelacion
from s9k_contrato.comun import NivelVisibilidad as N
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import AlcanceConsulta
from s9k_contrato.publicacion import Destinatario
from s9k_integracion import escritor as paquete
from s9k_integracion.cola import Cola
from s9k_integracion.decisiones import Decisiones
from s9k_integracion.errores import ConfiguracionInvalida
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.candidatas import CandidatasPublicadas
from s9k_integracion.escritor.contexto import NoAplicable, sustituir_ids
from s9k_integracion.lector_bovedas import DocumentoPublicado, LectorBovedas
from test_escritor import codigos, esc, nodo, nodos, publicar  # noqa: F401
from test_escritor_ambito import lectores, mover, traspapelado
from test_escritor_reingesta import CUERVO, OPERACIONES, lote_cuervo, mundo, reingerir  # noqa: F401

FIRMA = dict(autor="dirección", motivo="ya no está en el origen")


def otra_ejecucion(l):
    b, chunks = l.lote()
    ids = {b.run_id: derive_id("run", V, "otra")}
    return tuple(type(b).model_validate(sustituir_ids(b.model_dump(mode="json"), ids)) if x is b else
                 {i: c.model_copy(update={"run_id": ids[b.run_id]}) for i, c in x.items()} for x in (b, chunks))


def ingeridos(esc):  # noqa: F811
    return {(e, i) for e, i in esc.almacen.volcado(V)}


@pytest.mark.parametrize("nombre", ["", *OPERACIONES])
def test_retirar_es_como_no_haberla_ingerido_y_reponerla_lo_deja_como_estaba(mundo, nombre):  # noqa: F811
    sin_ella = lectores(mundo)
    l = traspapelado()
    publicar(mundo, l)
    if nombre:
        OPERACIONES[nombre](mundo, "1")
    con_ella, registros = lectores(mundo), ingeridos(mundo)
    mundo.retirar_fuente(V, l.doc, **FIRMA)
    v = lectores(mundo)
    if not nombre:
        assert v == sin_ella
    assert "la Sombra" not in str(v) and registros <= ingeridos(mundo)               # nada se borra
    antes = mundo.almacen.volcado(V)
    assert mundo.retirar_fuente(V, l.doc, **FIRMA).state == "publicado" and mundo.almacen.volcado(V) == antes
    reingerir(mundo)                                                                 # las demás fuentes no la despiertan
    mundo.reponer_fuente(V, l.doc, **FIRMA)
    assert lectores(mundo) == con_ella
    mundo.retirar_fuente(V, l.doc, **FIRMA)
    antes = mundo.almacen.volcado(V)
    for lote in (l.lote(), otra_ejecucion(l)):               # ni lo que seguía a medias ni su continuación, que es otra ejecución
        assert codigos(mundo.publish(*lote)) == {"FUENTE_RETIRADA"} and mundo.almacen.volcado(V) == antes


def test_lo_que_solo_dice_ya_una_fuente_secreta_deja_de_verse(esc):  # noqa: F811
    l = traspapelado()
    l.claims[0]["predicate_original"] = "birla"
    publicar(esc, l)
    publicar(esc, lote_cuervo("oculto", "secreto", "el Ladrón"))
    esc.ana = esc.bruno = ent("El Cuervo")
    con_ella = lectores(esc)
    assert "El Cuervo" in str(con_ella["ana P1"])
    esc.retirar_fuente(V, l.doc, **FIRMA)
    v = lectores(esc)
    assert not any(v["ana P1"].values()) and "El Cuervo" in str(v["dirige P1"]) and "la Sombra" not in str(v["dirige P1"])
    assert [e[1:3] for e in v["dirige P1"]["eventos"]] == [("", "")]                 # lugar y fecha los decía la retirada
    assert not any("birla" in r["contenido"] for r in nodos(esc, M.AFIRMACION, estado="vigente"))
    alcance = AlcanceConsulta.de_ambito(P1, "partida")
    assert CandidatasPublicadas(esc.almacen).get(V, [ent("El Cuervo")], alcance=alcance) == []
    esc.reponer_fuente(V, l.doc, **FIRMA)
    assert lectores(esc) == con_ella


def test_una_afirmacion_sin_ninguna_fuente_deja_de_ser_vigente(esc):  # noqa: F811
    publicar(esc, l := traspapelado())
    estados = lambda: {(r["estado"], r.get("motivo_estado")) for r in nodos(esc, M.AFIRMACION)}  # noqa: E731
    assert estados() == {("vigente", None)}
    esc.retirar_fuente(V, l.doc, **FIRMA)
    assert estados() == {("reemplazada", "fuente_retirada")}
    esc.reponer_fuente(V, l.doc, **FIRMA)
    assert estados() == {("vigente", None)}


def test_lo_revelado_se_ve_mientras_quede_una_fuente(mundo):  # noqa: F811
    publicar(mundo, l := lote_cuervo("traspapelado", "secreto", "la Sombra"))
    publicar(mundo, otra := lote_cuervo("otra", "secreto", "la Sombra"))
    mundo.apply_revelation(revelacion(P1, [elemento("alias", CUERVO, "la Sombra")], Destinatario(tipo="personaje", id=mundo.ana), 7))
    mundo.retirar_fuente(V, l.doc, **FIRMA)
    assert "la Sombra" in str(lectores(mundo)["ana P1"])
    mundo.retirar_fuente(V, otra.doc, **FIRMA)
    assert "la Sombra" not in str(lectores(mundo))


def test_retirada_no_vuelve_con_una_revision_anterior_ni_citada_por_otra(esc):  # noqa: F811
    """Tampoco si la que se retiró esperaba aparte por ser más reservada: cuenta la última que llegó."""
    publicar(esc, lote_cuervo("traspapelado", revision=2))
    publicar(esc, l := lote_cuervo("traspapelado", "secreto", revision=3))
    esc.retirar_fuente(V, l.doc, **FIRMA)
    antes = esc.almacen.volcado(V)
    for revision in (1, 2, 3):
        for lote in (lambda k: k.lote(), otra_ejecucion):
            r = esc.publish(*lote(lote_cuervo("traspapelado", "secreto" if revision == 3 else "partida", revision=revision)))
            assert codigos(r) == {"FUENTE_RETIRADA"} and esc.almacen.volcado(V) == antes
    k = Lote("viejo", ambito=None, nivel=None, version="1.1.0", doc="traspapelado", revision=9)
    k.entidad("El Cuervo", k.frase("El Cuervo grazna"))
    assert codigos(esc.publish(k.lote()[0])) == {"FUENTE_RETIRADA"} and esc.almacen.volcado(V) == antes   # sin versión que mirar
    esc.reponer_fuente(V, l.doc, **FIRMA)
    assert nodo(esc, M.DOCUMENTO, l.doc)["estado"] == "vigente"


def test_una_version_nueva_solo_vuelve_si_alguien_la_admite_y_sin_lo_viejo(esc):  # noqa: F811
    publicar(esc, l := traspapelado())
    esc.ana = esc.bruno = ent("El Cuervo")
    esc.retirar_fuente(V, l.doc, **FIRMA)
    nueva = lote_cuervo("traspapelado", alias="la Niebla", revision=3)
    nueva.nombre = "otra-ejecucion"
    antes = esc.almacen.volcado(V)
    assert codigos(esc.publish(*nueva.lote())) == {"FUENTE_RETIRADA"} and esc.almacen.volcado(V) == antes
    with pytest.raises(NoAplicable, match="antes de la baja"):
        esc.admitir_version(V, l.doc, 1, **FIRMA)
    esc.admitir_version(V, l.doc, 3, **FIRMA)
    antes = esc.almacen.volcado(V)
    esc.admitir_version(V, l.doc, 3, **FIRMA)
    assert codigos(esc.publish(*lote_cuervo("traspapelado", revision=2).lote())) == {"FUENTE_RETIRADA"}      # ni una anterior a la admitida
    assert esc.almacen.volcado(V) == antes and "Cuervo" not in str(lectores(esc))     # y aún no se ve nada
    publicar(esc, nueva)
    v = str(lectores(esc))
    assert "la Niebla" in v and "la Sombra" not in v and nodo(esc, M.DOCUMENTO, l.doc)["estado"] == "vigente"
    assert codigos(esc.publish(*otra_ejecucion(l))) == {"FUENTE_RETIRADA"}                   # lo que quedara a medias de la vieja
    esc.retirar_fuente(V, l.doc, **FIRMA)
    esc.reponer_fuente(V, l.doc, **FIRMA)                    # reponer la nueva tampoco trae la vieja, ni cambiarla de partida
    v = str(lectores(esc))
    assert "la Niebla" in v and "la Sombra" not in v
    mover(esc, nueva, P2)
    v = str(lectores(esc))
    assert "la Niebla" in v and "la Sombra" not in v


def test_el_worker_construye_el_lote_con_el_ambito_y_el_nivel_vigentes(esc):  # noqa: F811
    """Un documento nuevo, a la raíz y sin clasificar; una versión nueva de uno reclasificado, donde esté ahora."""
    doc = derive_id("doc", V, "suelto")
    def version(n, frase):
        ambito, nivel = esc.ambito_y_nivel(V, doc)
        l = Lote(f"v{n}", ambito=ambito, nivel=nivel.value, doc="suelto", revision=n)
        e = l.frase(frase)
        l.afirma(l.entidad("Dora", e), "canta", frase, e)
        return l
    publicar(esc, l := version(1, "Dora canta"))
    assert l.doc == doc and l.ambito.ambito_id == RAIZ.ambito_id and l.nivel == "pendiente_clasificacion"
    esc.ana = esc.bruno = ent("Dora")
    assert not any(x for v in lectores(esc).values() for x in v["afirmaciones"])
    mover(esc, l, P1, nivel=N.partida)
    assert esc.ambito_y_nivel(V, doc) == (P1, N.partida)
    publicar(esc, version(2, "Dora canta más"))
    v = lectores(esc)
    assert "Dora canta más" in str(v["ana P1"]["afirmaciones"]) and not any(v["ana P2"].values())
    assert [(d.ambito_id, d.nivel) for d in esc.documentos_publicados(V)] == [(P1.ambito_id, "partida")]
    k = Lote("v3", ambito=P1, nivel="secreto", doc="suelto", revision=3)
    k.entidad("Dora", k.frase("Dora calla"))
    publicar(esc, k)                                         # más reservada: queda aparte, y lo que falte de ella no se abre
    assert esc.ambito_y_nivel(V, doc) == (P1, N.secreto)
    with pytest.raises(NoAplicable, match="otra bóveda"):
        esc.ambito_y_nivel("otra", doc)


def test_firma_y_boveda(esc):  # noqa: F811
    publicar(esc, l := traspapelado())
    antes = esc.almacen.volcado(V)
    with pytest.raises(NoAplicable, match="se firma"):
        esc.retirar_fuente(V, l.doc, autor=" ", motivo="m")
    with pytest.raises(NoAplicable, match="otra bóveda"):
        esc.retirar_fuente("otra", l.doc, **FIRMA)
    assert esc.retirar_fuente(V, derive_id("doc", V, "nunca"), **FIRMA).state == "publicado"     # nunca publicó nada
    assert esc.almacen.volcado(V) == antes


def test_renombrar_cambia_la_ruta_y_nada_mas(mundo):  # noqa: F811
    publicar(mundo, l := traspapelado())
    antes, vista = mundo.almacen.volcado(V), lectores(mundo)
    assert mundo.cambiar_ruta(V, l.doc, "archivo/dos.txt").state == "publicado"
    despues = mundo.almacen.volcado(V)
    assert {k for k in antes if antes[k] != despues[k]} == {(M.DOCUMENTO, l.doc), (M.BOVEDA, V)} and lectores(mundo) == vista
    publicar(mundo, l)                                       # un lote atrasado trae la ruta de antes
    assert nodo(mundo, M.DOCUMENTO, l.doc)["ruta"] == "archivo/dos.txt"
    assert {d.vault_path for d in mundo.documentos_publicados(V) if d.document_id == l.doc} == {"archivo/dos.txt"}
    for mala in ("../fuera.txt", "/abs.txt", " "):
        with pytest.raises(NoAplicable, match="relativa"):
            mundo.cambiar_ruta(V, l.doc, mala)
    with pytest.raises(NoAplicable, match="no está publicado"):
        mundo.cambiar_ruta(V, derive_id("doc", V, "nunca"), "x.txt")


def test_renombrar_con_una_version_mas_reservada_pendiente(esc):  # noqa: F811
    """El nombre nuevo es el de la versión que espera nivel: el inventario lo recibe, el documento publicado no lo enseña."""
    for revision, nivel in ((1, "general"), (2, "secreto")):
        l = Lote(f"v{revision}", nivel=nivel, doc="d", revision=revision)
        l.entidad("Dora", l.frase("Dora canta"))
        publicar(esc, l)
    esc.cambiar_ruta(V, l.doc, "La traición de Dora.txt")
    assert nodo(esc, M.DOCUMENTO, l.doc)["ruta"] == "notas/uno.txt"
    assert [(d.vault_path, d.source_hash) for d in esc.documentos_publicados(V)] == [
        ("La traición de Dora.txt", next(iter(l.lote()[1].values())).source_hash)]


def test_baja_confirmada_e_inventario_rehecho_con_los_puertos_de_la_ingesta(esc, tmp_path):  # noqa: F811
    """`Decisiones` y `LectorBovedas` con el escritor de verdad, no con un doble."""
    boveda = tmp_path / "raiz" / V
    boveda.mkdir(parents=True)
    (boveda / "uno.txt").write_text("El Cuervo", encoding="utf-8")
    (boveda / "dos.txt").write_text("Dora", encoding="utf-8")
    ahora = [os.stat(boveda / "uno.txt").st_mtime + 1000]
    cola = Cola(tmp_path / "cola.db")
    lector = LectorBovedas(tmp_path / "raiz", tmp_path / "inv.db", cola, estable_s=1, reloj=lambda: ahora[0])
    lector.pasada()
    lector.pasada()
    inventario = lector.documentos(V)
    for ruta, d in inventario.items():                       # como lo publicaría el worker: id, ruta y hash del inventario
        l = Lote(ruta, nivel="general", doc=ruta)
        l.entidad(f"Quien sale en {ruta}", l.frase(f"Quien sale en {ruta} canta"))
        lote, chunks = l.lote()
        for c in chunks.values():
            c.document_id, c.source_hash = d["document_id"], d["source_hash"]
            c.source_ref.vault_path = ruta
        for e in lote.evidences:
            e.document_id, e.source_hash = d["document_id"], d["source_hash"]
        assert esc.publish(lote, chunks).state == "publicado"
    (boveda / "uno.txt").unlink()
    ahora[0] += 10
    lector.pasada()
    uno = inventario["uno.txt"]["document_id"]
    assert Decisiones(lector, cola, esc).confirmar_baja(V, uno, **FIRMA)["estado"] == "baja"
    assert nodo(esc, M.DOCUMENTO, uno)["estado"] == "retirada"

    otro = LectorBovedas(tmp_path / "raiz", tmp_path / "nuevo.db", None, estable_s=1, reloj=lambda: ahora[0])
    assert {d.document_id: d.retirado for d in esc.documentos_publicados(V)} == {
        uno: True, inventario["dos.txt"]["document_id"]: False}
    assert otro.reconstruir(esc) == {V: 2} and otro.documentos(V)["uno.txt"]["estado"] == "baja"
    otro.pasada()
    assert otro.pasada() == [] and otro.documentos(V)["dos.txt"]["document_id"] == inventario["dos.txt"]["document_id"]
    # El que se dio de baja vuelve: es el mismo documento, y sigue de baja hasta que alguien lo readmita.
    (boveda / "uno.txt").write_text("El Cuervo", encoding="utf-8")
    ahora[0] = os.stat(boveda / "uno.txt").st_mtime + 1000
    otro.pasada()
    (s,) = otro.pasada()
    assert (s.tipo, s.document_id, s.motivo) == ("regreso", uno, "mismo_contenido") and nodo(esc, M.DOCUMENTO, uno)["estado"] == "retirada"
    decisiones = Decisiones(otro, cola, esc)
    (r,) = decisiones.pendientes()["regresos"]
    assert r["mismo_contenido"] and decisiones.readmitir(V, uno, **FIRMA, huella=r["source_hash"])["estado"] == "vigente"
    assert nodo(esc, M.DOCUMENTO, uno)["estado"] == "vigente" and otro.documentos(V)["uno.txt"]["revision"] == 2


def test_el_inventario_rehecho_no_pierde_un_documento_por_un_retirado_con_su_misma_ruta(tmp_path):
    (tmp_path / "raiz" / V).mkdir(parents=True)
    viejo, nuevo = (derive_id("doc", V, x) for x in ("viejo", "nuevo"))

    class Publicado:
        def documentos_publicados(self, vault_id):
            return [DocumentoPublicado(viejo, "uno.txt", "sha256:" + "a" * 64, 4, retirado=True),
                    DocumentoPublicado(nuevo, "uno.txt", "sha256:" + "b" * 64, 2)]
    lector = LectorBovedas(tmp_path / "raiz", tmp_path / "inv.db", None)
    assert lector.reconstruir(Publicado()) == {V: 2}
    assert {(d["document_id"], d["estado"], d["revision"]) for d in lector.documentos(V).values()} == {
        (viejo, "baja", 4), (nuevo, "vigente", 2)}
    assert lector.documentos(V)["uno.txt"]["document_id"] == nuevo


def test_crear_escritor_solo_se_conecta_por_entorno(monkeypatch, tmp_path):
    monkeypatch.delenv("S9K_NEO4J_URL", raising=False)
    with pytest.raises(ConfiguracionInvalida, match="S9K_NEO4J_URL"):
        paquete.crear_escritor()
    with pytest.raises(TypeError):
        paquete.crear_escritor(url="x")
    # El worker sale con «configuración inválida», y el mensaje no repite la dirección.
    monkeypatch.setenv("S9K_NEO4J_URL", "http://alguien:de-prueba@127.0.0.1:1")
    with pytest.raises(ConfiguracionInvalida) as e:
        paquete.crear_escritor()
    assert "de-prueba" not in str(e.value)
    monkeypatch.setenv("S9K_NEO4J_CLAVE_FICHERO", str(tmp_path / "no-existe"))
    with pytest.raises(ConfiguracionInvalida, match="no se puede leer"):
        paquete.crear_escritor()
