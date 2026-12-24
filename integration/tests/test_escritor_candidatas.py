"""`CandidateLookup` sobre lo publicado: alcance por ámbito y nivel, elemento a elemento."""
from __future__ import annotations

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import AlcanceConsulta, EntityProfile

from conftest import SentenceTransformerSimulado
from escritor_fabrica import CAMPANA, P1, P2, RAIZ, V, Lote, ent
from s9k_integracion.errores import AislamientoBoveda
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.candidatas import CandidatasPublicadas
from s9k_integracion.escritor.contexto import NoAplicable
from test_escritor import corregir, esc, nodos, publicar  # noqa: F401


class Vectores:
    """Embeddings en proceso con el modelo simulado de las pruebas; registra lo que codifica."""

    def __init__(self) -> None:
        self.modelo = SentenceTransformerSimulado()

    def vectores(self, textos):
        return self.modelo.encode(textos)


def alcance(ambito=P1, nivel="partida"):
    return AlcanceConsulta.de_ambito(ambito, nivel)


def ids(cs):
    return {c.entity_id for c in cs}


@pytest.fixture
def mundo(esc):  # noqa: F811
    """«Ana» en la bóveda (con un alias secreto), en P1, en P2, y una Ana secreta en P1."""
    l = Lote("raiz", doc="raiz")
    g, s = l.frase("Ana sirve té"), l.frase("Ana es El Cuervo", nivel="secreto")
    l.entidad("Ana", g, s, alias=[("El Cuervo", [s])], clave="raiz")
    l.entidad("Bruma", l.frase("Bruma es un puerto"))
    publicar(esc, l)
    for n, a, nivel in (("p1", P1, "partida"), ("p2", P2, "partida"), ("oculta", P1, "secreto")):
        l = Lote(n, ambito=a, nivel=nivel, doc=n)
        l.entidad("Ana", l.frase(f"Ana camina por {n}"), clave=n)
        publicar(esc, l)
    return esc


def test_solo_la_cadena_y_el_nivel_del_lote_sin_indicios_de_lo_demas(mundo):
    emb = Vectores()
    c = CandidatasPublicadas(mundo.almacen, emb)
    assert ids(c.find(V, ["Ana"], alcance=alcance())) == {ent("raiz"), ent("p1"), ent("Bruma")}   # Bruma, por la vía semántica
    assert ids(c.find(V, ["Ana"])) == {ent("raiz"), ent("Bruma")}                                 # sin alcance: raíz y general
    assert ent("oculta") in ids(c.find(V, ["Ana"], alcance=alcance(nivel="secreto")))
    assert ent("p2") not in ids(c.find(V, ["Ana"], alcance=alcance(nivel="secreto")))
    emb.modelo.codificados.clear()
    perfil = EntityProfile(name="El Cuervo", privacy=PrivacyClass.privado)
    general = CandidatasPublicadas(mundo.almacen, emb).find_contextual(V, perfil, alcance=alcance())
    assert all(a.similarity is not None for a in general)                       # el alias secreto no casa por texto
    assert "cuervo" not in str(emb.modelo.codificados[0]).lower()                # ni llega al índice
    ana = next(a for a in general if a.entity_id == ent("raiz"))
    assert (ana.aliases, [e.quote for e in ana.evidences], ana.nivel_visibilidad) == ([], ["Ana sirve té"], "general")
    secreta = next(a for a in c.get(V, [ent("raiz")], alcance=alcance(nivel="secreto")))
    assert [a.text for a in secreta.aliases] == ["El Cuervo"] and len(secreta.evidences) == 2
    assert c.get(V, [ent("p2"), ent("oculta"), derive_id("ent", V, "nada")], alcance=alcance()) == []


@pytest.mark.parametrize("nivel_lote", ["general", "partida", "secreto", None])
def test_toda_candidata_dice_su_ambito_y_el_nivel_publicado(mundo, nivel_lote):
    """El motor descarta la que no traiga los dos. El nivel es el vigente, no el de la ingesta."""
    l = Lote("campana", ambito=CAMPANA, nivel="partida", doc="campana")
    l.entidad("Ana", l.frase("Ana cruza la campaña"), clave="campana")
    publicar(mundo, l)
    corregir(mundo, "cambiar_visibilidad", [ent("p1")], {"nivel": "secreto"})
    publicados = {r["id"]: (r["ambito_id"], r["nivel"]) for r in nodos(mundo, M.ENTIDAD)}
    c, a = CandidatasPublicadas(mundo.almacen), alcance(nivel=nivel_lote)
    todas = [ent(x) for x in ("raiz", "campana", "p1", "p2", "oculta")]
    esperadas = {"general": {ent("raiz")}, "partida": {ent("raiz"), ent("campana")},
                 "secreto": {ent("raiz"), ent("campana"), ent("p1"), ent("oculta")}}
    for vistas in (c.find(V, ["Ana"], alcance=a), c.get(V, todas, alcance=a),
                   c.find_contextual(V, EntityProfile(name="Ana", privacy=PrivacyClass.privado), alcance=a)):
        assert ids(vistas) == esperadas.get(nivel_lote, {ent("raiz")})
        for x in vistas:
            assert (x.ambito_id, x.nivel_visibilidad) == publicados[x.entity_id] and x.ambito_id in {*P1.cadena, P1.ambito_id}


def test_lo_que_otra_partida_dice_de_una_entidad_comun_no_sale_de_ella(esc):  # noqa: F811
    """Ana es de toda la bóveda; su alias, su descripción y su equivalencia, solo de P2."""
    l = Lote("raiz", doc="raiz")
    ana = l.entidad("Ana", l.frase("Ana sirve té"))
    publicar(esc, l)
    l = Lote("p2", ambito=P2, nivel="partida", doc="p2")
    e = l.frase("Ana es la Traidora y es Celia")
    l.entidad("Ana", e, alias=[("la Traidora", [e])], description_es="Traiciona a todos", description_evidence_ids=[e])
    celia = l.entidad("Celia", e)
    l.opera("equivalencia", [ana, celia], e)
    publicar(esc, l)
    c = CandidatasPublicadas(esc.almacen)
    for a in (P1, P2):
        for vistas in (c.get(V, [ana, celia], alcance=alcance(a)), c.find(V, ["la Traidora", "Ana", "Celia"], alcance=alcance(a))):
            dice = [x in str([v.model_dump(mode="json") for v in vistas]) for x in ("Traidora", "Traiciona", celia)]
            assert dice == [a is P2] * 3, (a.ambito_id, dice)
            assert ids(vistas) == ({ana, celia} if a is P2 else {ana})


def test_la_cadena_es_la_del_catalogo(mundo):
    c = CandidatasPublicadas(mundo.almacen)
    for falso in (AlcanceConsulta(vault_id=V, ambito_id=P1.ambito_id, cadena=[*P1.cadena, P2.ambito_id], nivel_lote="secreto"),
                  AlcanceConsulta(vault_id=V, ambito_id=derive_id("amb", V, "nadie"), cadena=[RAIZ.ambito_id])):
        with pytest.raises(NoAplicable, match="AISLAMIENTO_AMBITO"):
            c.find(V, ["Ana"], alcance=falso)
    with pytest.raises(AislamientoBoveda):
        c.find("otra", ["Ana"], alcance=alcance())


def test_sigue_a_lo_publicado(mundo):
    """Reclasificar, fusionar o separar se nota en la siguiente consulta; lo fusionado no se redirige."""
    emb = Vectores()
    c = CandidatasPublicadas(mundo.almacen, emb)
    c.find(V, ["Ana"], alcance=alcance())
    n = len(emb.modelo.codificados)
    c.find(V, ["Ana"], alcance=alcance())
    assert len(emb.modelo.codificados) == n + 1                                 # solo la consulta: el índice se conserva
    corregir(mundo, "fusionar", [ent("p1")], {"superviviente": ent("raiz"), "revela_identidad": True})
    assert ids(c.find(V, ["Ana"], alcance=alcance())) == {ent("raiz"), ent("Bruma")}
    assert c.get(V, [ent("p1")], alcance=alcance()) == []
    corregir(mundo, "deshacer", [ent("p1")], undo_of=derive_id("cor", V, "fusionar", "1"))
    a, = c.get(V, [ent("p1")], alcance=alcance())
    # Que una persona separó dos entidades no se cuenta a quien no puede saberlo; el escritor lo aplica igual.
    assert a.blocked_merge_ids == [] and a.ambito_id == P1.ambito_id
    a, = c.get(V, [ent("p1")], alcance=alcance(nivel="secreto"))
    assert a.blocked_merge_ids == [ent("raiz")]
    r, = c.get(V, [ent("raiz")], alcance=alcance(CAMPANA, "secreto"))
    assert r.blocked_merge_ids == []                                            # ese id es de una partida: no sale
    corregir(mundo, "retractar", [ent("Bruma")])
    assert c.get(V, [ent("Bruma")], alcance=alcance()) == []
    corregir(mundo, "cambiar_visibilidad", [ent("raiz")], {"nivel": "secreto"})
    assert c.get(V, [ent("raiz")], alcance=alcance()) == []


def test_equivalencia_y_privacidad_solo_las_visibles(mundo):
    l = Lote("eq", ambito=P1, nivel="secreto", doc="eq")
    e = l.frase("Ana es la de Bruma")
    l.opera("equivalencia", [l.referir(ent("raiz")), l.referir(ent("p1"))], e)
    publicar(mundo, l)
    c = CandidatasPublicadas(mundo.almacen, filtrar_privacidad=True)
    assert c.get(V, [ent("raiz")], alcance=alcance())[0].equivalent_entity_ids == []
    secreta, = c.get(V, [ent("raiz")], alcance=alcance(nivel="secreto"))
    assert secreta.equivalent_entity_ids == [ent("p1")]
    # Con proveedores externos, una consulta pública no recibe citas de documentos privados.
    assert secreta.privacy == PrivacyClass.privado and secreta.evidences == []
    privada = c.find_contextual(V, EntityProfile(name="Ana", privacy=PrivacyClass.privado), alcance=alcance())
    assert next(x for x in privada if x.entity_id == ent("raiz")).evidences


def test_una_equivalencia_no_se_da_a_quien_no_ve_ninguna_de_sus_citas(mundo):
    """Tampoco cuando la cita se oculta después, ni porque alguien abra la equivalencia y no la cita."""
    l = Lote("eq", ambito=P1, nivel="partida", doc="eq")
    e = l.frase("Ana es la de Bruma")
    igual = l.opera("equivalencia", [l.referir(ent("raiz")), l.referir(ent("p1"))], e)
    publicar(mundo, l)
    c = CandidatasPublicadas(mundo.almacen)
    assert c.get(V, [ent("raiz")], alcance=alcance())[0].equivalent_entity_ids == [ent("p1")]
    corregir(mundo, "cambiar_visibilidad", [e], {"nivel": "secreto"})
    assert all(c.get(V, [i], alcance=alcance())[0].equivalent_entity_ids == [] for i in (ent("raiz"), ent("p1")))
    corregir(mundo, "cambiar_visibilidad", [igual], {"nivel": "partida"}, n="abre")
    assert c.get(V, [ent("raiz")], alcance=alcance())[0].equivalent_entity_ids == []
    assert c.get(V, [ent("raiz")], alcance=alcance(nivel="secreto"))[0].equivalent_entity_ids == [ent("p1")]


def test_el_motor_del_producto_consulta_lo_publicado(mundo, tmp_path):
    """Por el puerto que ya usa el motor (`EngineContext.lookup`): la fábrica lo recibe y no registra nada aparte."""
    from s9k_integracion import comprobacion
    from s9k_integracion.servicio_modelos import fabrica_producto
    from s9k_integracion.trazas import Traza

    args = comprobacion._argumentos(["--boveda", V, "--documento", "a.txt=/dev/null", "--simulado", "--resultados", str(tmp_path)])
    recibido = {}

    def crear_lookup(provs):
        recibido["lookup"] = c = CandidatasPublicadas(mundo.almacen, filtrar_privacidad=provs.externos_activos)
        original = c.find_contextual

        def espia(vault_id, perfil, *a, **kw):
            recibido["ids"] = ids(r := original(vault_id, perfil, *a, **kw))
            return r
        c.find_contextual = espia
        return c
    modelos, operaciones = fabrica_producto(lambda: comprobacion._proveedores(args, Traza(), None)[0],
                                            motor="motor_doble_b5:crear_motor", crear_lookup=crear_lookup)()
    l = Lote("nuevo", nivel="general", doc="nuevo")
    l.frase("Ana vuelve")
    _, chunks = l.lote()
    ch = next(iter(chunks.values()))
    r = operaciones["procesar"](modelos, dict(boveda=V, run_id=ch.run_id, job_id=ch.job_id, config_snapshot_id=ch.config_snapshot_id,
                                              chunks=[c.model_dump(mode="json") for c in chunks.values()]))
    assert modelos["lookup"] is recibido["lookup"] and ent("raiz") in recibido["ids"] and r["batch"]["vault_id"] == V
