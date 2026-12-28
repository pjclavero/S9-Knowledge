"""T01 (parte B): EmbeddingModel en proceso y CandidateLookup acotado a la bóveda."""
from __future__ import annotations

import pytest

from s9k_contrato.comun import Etiqueta, PrivacyClass
from s9k_contrato.conocimiento import Alias
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityCandidate
from s9k_contrato.proveedores import ProviderConfig

from s9k_integracion import embeddings as emb_mod
from s9k_integracion.busqueda import BusquedaCandidatos, PerfilConsulta
from s9k_integracion.embeddings import ConfigEmbeddings, EmbeddingsLocales
from s9k_integracion.errores import AislamientoBoveda, EntradaDemasiadoLarga

from conftest import SentenceTransformerSimulado

PERSONA = Etiqueta(code="persona", label_es="Persona")
LUGAR = Etiqueta(code="lugar", label_es="Lugar")
PROV = ProviderConfig(provider_id="st-local", kind="local_en_proceso", local=True, capabilities=["embeddings"],
                      model="intfloat/multilingual-e5-small")


def _cand(vault, nombre, tipo=PERSONA, desc=None, alias=()):
    eid = derive_id("ent", vault, nombre, desc or "")
    al = [Alias(text=a, kind="alias", evidence_ids=[derive_id("evd", vault, a)]) for a in alias]
    return EntityCandidate(entity_id=eid, preferred_label=nombre, entity_type=tipo, description_es=desc, aliases=al,
                           nivel_visibilidad="general")


def _emb(modelo=None):
    m = modelo or SentenceTransformerSimulado()
    return EmbeddingsLocales(PROV, ConfigEmbeddings(ruta_local="<dir_modelos>/e5", revision="rev"), fabrica=lambda c: m), m


def test_fabrica_real_sin_red_ni_codigo_remoto(monkeypatch):
    import sentence_transformers

    llamadas = {}

    class Falso(SentenceTransformerSimulado):
        def __init__(self, ruta, **kw):
            llamadas.update(kw, ruta=ruta)
            super().__init__()

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", Falso)
    e = EmbeddingsLocales(PROV, ConfigEmbeddings(ruta_local="modelos/e5", revision="rev"))
    r = e.embed(["Rodrigo"], PrivacyClass.reservado)
    assert llamadas == {"ruta": "modelos/e5", "device": "cpu", "local_files_only": True, "trust_remote_code": False}
    assert r.dimension == 64 and len(r.vectors[0]) == 64 and r.model.digest == "rev"
    assert e.recurso().dimension == 64


def test_prefijo_e5_y_sin_truncamiento_silencioso():
    e, m = _emb(SentenceTransformerSimulado(max_seq_length=6))
    e.embed(["capitán Rodrigo"], PrivacyClass.privado)
    assert m.codificados[-1] == ["query: capitán Rodrigo"]
    with pytest.raises(EntradaDemasiadoLarga):
        e.embed(["una frase con demasiadas palabras para el límite"], PrivacyClass.privado)


def test_una_ficha_larga_no_deja_sin_busqueda_a_la_boveda(caplog):
    """Lo que no cabe en el modelo se compara por nombre y tipo; ni tumba la búsqueda ni se trunca callando."""
    e, m = _emb(SentenceTransformerSimulado(max_seq_length=14))
    lk = BusquedaCandidatos(e)
    larga = _cand("boveda-a", "Rodrigo", desc="capitán " * 40)
    corta = _cand("boveda-a", "Toledo", LUGAR, "ciudad")
    lk.registrar("boveda-a", [larga, corta])
    perfil = PerfilConsulta(name="don Rodrigo", entity_type="Persona", context=["una cita muy larga " * 20])
    r = lk.find_contextual("boveda-a", perfil, limit=2)
    assert {c.entity_id for c in r} == {larga.entity_id, corta.entity_id}
    codificado = [t for lote in m.codificados for t in lote]
    assert "query: nombre: Rodrigo; tipo: Persona" in codificado and "query: nombre: don Rodrigo" in codificado
    assert "query: nombre: Toledo; tipo: Lugar; descripción: ciudad" in codificado
    assert "no cabe en el modelo" in caplog.text and "Rodrigo" not in caplog.text


def test_filtra_por_boveda_antes_de_buscar():
    e, m = _emb()
    lk = BusquedaCandidatos(e)
    a = [_cand("boveda-a", "Felipe", desc="rey de Aragón"), _cand("boveda-a", "Toledo", LUGAR, "ciudad")]
    b = [_cand("boveda-b", "Felipe", desc="rey de Castilla")]
    lk.registrar("boveda-a", a)
    lk.registrar("boveda-b", b)
    r = lk.find("boveda-b", ["Felipe", "Toledo"], limit=5)
    assert [c.entity_id for c in r] == [b[0].entity_id]
    # Lo único codificado hasta ahora: el corpus de b y la consulta. Nada de la bóveda a.
    codificado = [t for lote in m.codificados for t in lote]
    assert not any("Aragón" in t or "ciudad" in t for t in codificado)
    assert lk.find("boveda-c", ["Felipe"]) == []
    with pytest.raises(AislamientoBoveda):
        lk.registrar("boveda-a", b)


def test_textual_no_se_pierde_y_semantica_ordena():
    e, _ = _emb()
    lk = BusquedaCandidatos(e)
    rey = _cand("boveda-a", "Felipe", desc="rey de Castilla", alias=["el Rey"])
    criado = _cand("boveda-a", "Felipe", desc="criado de un mercader en Toledo")
    capitan = _cand("boveda-a", "Rodrigo", desc="capitán enviado a Toledo")
    lk.registrar("boveda-a", [capitan, rey, criado])
    # Alias exacto (sin depender de la puntuación) y homónimos: ambos Felipe vuelven, ninguno se fusiona.
    assert lk.find("boveda-a", ["el rey"], limit=1)[0].entity_id == rey.entity_id
    homonimos = lk.find("boveda-a", ["Felipe"], limit=10)
    assert {c.entity_id for c in homonimos[:2]} == {rey.entity_id, criado.entity_id}
    perfil = PerfilConsulta(name="el criado", entity_type="Persona", description="criado de un mercader",
                            context=["vivía en Toledo"])
    aciertos = lk.buscar("boveda-a", ["el criado"], "nombre: el criado; descripción: criado de un mercader en Toledo", 3)
    assert aciertos[0].candidato.entity_id == criado.entity_id and aciertos[0].via == "semantica"
    assert lk.find_contextual("boveda-a", perfil, limit=3)[0].entity_id == criado.entity_id
    assert lk.get("boveda-b", [rey.entity_id]) == []


@pytest.mark.modelos_reales
def test_e5_real_local_si_existe():
    """Comprobación opcional con los pesos aprobados (no corre en CI): S9K_PRUEBAS_MODELOS_REALES=1 y S9K_E5_DIR."""
    import os

    ruta = os.environ.get("S9K_E5_DIR")
    if not ruta:
        pytest.skip("S9K_E5_DIR no definido: sin pesos locales")
    e = EmbeddingsLocales(PROV, ConfigEmbeddings(ruta_local=ruta, revision="614241f622f53c4eeff9890bdc4f31cfecc418b3"))
    lk = BusquedaCandidatos(e)
    rey = _cand("boveda-a", "Felipe", desc="rey de Castilla")
    criado = _cand("boveda-a", "Felipe", desc="criado de un mercader en Toledo")
    lk.registrar("boveda-a", [rey, criado])
    r = lk.buscar("boveda-a", ["el sirviente"], "nombre: el sirviente; descripción: sirviente de un comerciante", 2)
    assert e.dimension == 384 and e.max_tokens == 512
    assert r[0].candidato.entity_id == criado.entity_id


def test_alcance_filtra_por_ambito_y_nivel_antes_de_buscar():
    """1.2.0: solo la cadena de ámbitos del lote (nunca una partida hermana) y nada más restrictivo que el
    lote; sin alcance, solo la raíz y general; lo no clasificado nunca. Se filtra antes de la vía semántica."""
    from s9k_contrato.ids import ambito_raiz
    from s9k_contrato.motor import AlcanceConsulta
    v = "boveda-a"
    raiz, campana = ambito_raiz(v), derive_id("amb", v, "c")
    p1, p2 = derive_id("amb", v, "p1"), derive_id("amb", v, "p2")
    def cand(nombre, ambito, nivel):
        return EntityCandidate.model_validate({**_cand(v, nombre).model_dump(), "ambito_id": ambito,
                                               "nivel_visibilidad": nivel})
    general = cand("Ana", raiz, "general")
    de_p1 = cand("Ana de la uno", p1, "partida")
    de_p2 = cand("Ana de la dos", p2, "partida")
    secreto = cand("Ana secreta", p1, "secreto")
    sin_clasificar = cand("Ana sin clase", raiz, None)
    emb, _ = _emb()
    lk = BusquedaCandidatos(emb)
    lk.registrar(v, [general, de_p1, de_p2, secreto, sin_clasificar], {general.entity_id: "privado"})
    a1 = AlcanceConsulta(vault_id=v, ambito_id=p1, cadena=[raiz, campana], nivel_lote="partida")
    nombres = ["Ana", "Ana de la uno", "Ana de la dos", "Ana secreta", "Ana sin clase"]
    ids = lambda r: {c.entity_id for c in r}
    assert ids(lk.find(v, nombres, alcance=a1)) == {general.entity_id, de_p1.entity_id}
    sem = lk.find_contextual(v, PerfilConsulta(name="alguien llamado Ana"), limit=10, alcance=a1)
    assert ids(sem) <= {general.entity_id, de_p1.entity_id} and sem
    director = a1.model_copy(update={"nivel_lote": "secreto"})
    assert secreto.entity_id in ids(lk.find(v, nombres, alcance=director))
    assert de_p2.entity_id not in ids(lk.find(v, nombres, alcance=director))
    assert ids(lk.find(v, nombres)) == {general.entity_id}                   # sin alcance
    cuarentena = a1.model_copy(update={"nivel_lote": None})
    assert ids(lk.find(v, nombres, alcance=cuarentena)) == {general.entity_id}
    assert ids(lk.get(v, [de_p2.entity_id, de_p1.entity_id], alcance=a1)) == {de_p1.entity_id}
    (r,) = [c for c in lk.find(v, ["Ana"], alcance=a1) if c.entity_id == general.entity_id]
    assert r.ambito_id == raiz and r.nivel_visibilidad.value == "general" and r.privacy.value == "privado"
    with pytest.raises(AislamientoBoveda):
        lk.find(v, nombres, alcance=AlcanceConsulta(vault_id="boveda-b", ambito_id=ambito_raiz("boveda-b")))
