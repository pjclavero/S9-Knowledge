"""Pruebas mínimas de compatibilidad del contrato v1 (PLAN_DE_PRUEBAS T01).

Cada caso inválido parte de un ejemplo válido y le introduce UN defecto: la
prueba comprueba que el contrato lo rechaza con el código esperado.
"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

from s9k_contrato import JobProgress, KnowledgeBatch, SourceChunk, validar_lote
from s9k_contrato.comun import PrivacyClass
from s9k_contrato.errores import CodigoError
from s9k_contrato.ids import derive_id, vault_de
from s9k_contrato.proveedores import ProviderConfig, puede_enviar
from s9k_contrato.publicacion import clave_logica_afirmacion

RAIZ = Path(__file__).resolve().parents[1]
EJ = RAIZ / "ejemplos" / "v1"
ESQ = RAIZ / "esquemas" / "v1"


def cargar(nombre: str) -> dict:
    return json.loads((EJ / f"{nombre}.json").read_text(encoding="utf-8"))


def chunks() -> dict[str, SourceChunk]:
    out = {}
    for n in ("source_chunk_texto", "source_chunk_ocr", "source_chunk_diagrama"):
        c = SourceChunk.model_validate(cargar(n))
        out[c.chunk_id] = c
    return out


def codigos(datos: dict) -> set[CodigoError]:
    return {x.code for x in validar_lote(KnowledgeBatch.model_validate(datos), chunks())}


# --------------------------------------------------------------- sincronía
@pytest.mark.parametrize("herramienta", ["exportar_esquemas", "generar_ejemplos"])
def test_artefactos_sincronizados(herramienta):
    r = subprocess.run([sys.executable, "-m", f"herramientas.{herramienta}", "--comprobar"],
                       cwd=RAIZ, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("ejemplo,esquema,modelo", [
    ("source_chunk_texto", "source_chunk", SourceChunk),
    ("source_chunk_ocr", "source_chunk", SourceChunk),
    ("source_chunk_diagrama", "source_chunk", SourceChunk),
    ("knowledge_batch_basico", "knowledge_batch", KnowledgeBatch),
    ("knowledge_batch_diagrama", "knowledge_batch", KnowledgeBatch),
    ("job_progress_parcial", "job_progress", JobProgress),
    ("source_chunk_partida", "source_chunk", SourceChunk),
])
def test_ejemplo_valido_en_modelo_y_esquema(ejemplo, esquema, modelo):
    datos = cargar(ejemplo)
    modelo.model_validate(datos)
    jsonschema.Draft202012Validator(json.loads((ESQ / f"{esquema}.schema.json").read_text())).validate(datos)


@pytest.mark.parametrize("ejemplo", ["knowledge_batch_basico", "knowledge_batch_diagrama"])
def test_lotes_de_ejemplo_sin_violaciones(ejemplo):
    assert codigos(cargar(ejemplo)) == set()


# --------------------------------------------------------------- lote: defectos semánticos
def _lote():
    return copy.deepcopy(cargar("knowledge_batch_basico"))


def test_rechaza_id_de_otra_boveda():
    d = _lote()
    d["claims"][0]["object_entity_id"] = derive_id("ent", "otra-boveda", "consejo")
    d["referenced_entity_ids"] = [d["claims"][0]["object_entity_id"]]
    assert CodigoError.AISLAMIENTO_BOVEDA in codigos(d)


def test_rechaza_hecho_sustentado_sin_evidencia():
    d = _lote()
    d["claims"][0]["evidence_ids"] = []
    assert CodigoError.EVIDENCIA_INSUFICIENTE in codigos(d)


def test_cita_presente_no_basta_sin_soporte_comprobado():
    d = _lote()
    d["claims"][0]["decision"]["support"] = {"method": "no_comprobado", "verdict": "no_comprobado"}
    assert CodigoError.SOPORTE_NO_COMPROBADO in codigos(d)


def test_rechaza_anclaje_que_no_coincide_con_el_texto():
    d = _lote()
    ev = d["evidences"][0]
    ev["quote"] = "En 1644, Clara dejó el consejo"
    assert CodigoError.ANCLAJE_INEXACTO in codigos(d)


def test_rechaza_etiqueta_visible_en_ingles():
    d = _lote()
    d["claims"][0]["predicate"]["label_es"] = "LEAVES"
    assert CodigoError.ETIQUETA_NO_CASTELLANO in codigos(d)


def test_rechaza_completo_con_fragmentos_pendientes():
    d = _lote()
    pendiente = derive_id("chk", "boveda-ejemplo", "otro")
    d["chunk_ids_pending"] = [pendiente]
    d["metrics"]["chunks_pending"] = 1
    d["metrics"]["chunks_received"] = 2
    assert CodigoError.ESTADO_INCOHERENTE in codigos(d)


def test_rechaza_aceptacion_automatica_de_lo_no_sustentado():
    d = _lote()
    d["claims"][3]["decision"]["auto_accepted"] = True
    assert CodigoError.ACEPTACION_INDEBIDA in codigos(d)


def test_rechaza_referencia_a_entidad_inexistente():
    d = _lote()
    d["claims"][0]["object_entity_id"] = derive_id("ent", "boveda-ejemplo", "fantasma")
    assert CodigoError.REFERENCIA_ROTA in codigos(d)


# --------------------------------------------------------------- lote: defectos de esquema
@pytest.mark.parametrize("mutar,motivo", [
    (lambda d: d["claims"][0]["predicate"].update(code="relacionado_con"), "PREDICADO_GENERICO"),
    (lambda d: d["claims"][0].update(object_value={"kind": "texto", "original_text": "x"}), "OBJETO_AMBIGUO"),
    (lambda d: d["mentions"][0].pop("entity_id"), "RESOLUCION_INCOHERENTE"),
    (lambda d: d.update(campo_libre=1), "extra"),
])
def test_esquema_rechaza(mutar, motivo):
    d = _lote()
    mutar(d)
    with pytest.raises(ValidationError) as e:
        KnowledgeBatch.model_validate(d)
    assert motivo in str(e.value) or motivo == "extra"


def test_fragmento_con_id_de_otra_boveda():
    d = cargar("source_chunk_texto")
    d["job_id"] = derive_id("job", "otra-boveda", "x")
    with pytest.raises(ValidationError, match="AISLAMIENTO_BOVEDA"):
        SourceChunk.model_validate(d)


def test_fragmento_con_ruta_absoluta():
    d = cargar("source_chunk_texto")
    d["source_ref"]["vault_path"] = "/srv/nextcloud/datos/clara.txt"
    with pytest.raises(ValidationError):
        SourceChunk.model_validate(d)


# --------------------------------------------------------------- progreso honesto
def test_trabajo_completo_con_pendientes_es_invalido():
    d = cargar("job_progress_parcial")
    d["state"] = "completo"
    with pytest.raises(ValidationError, match="ESTADO_INCOHERENTE"):
        JobProgress.model_validate(d)


# --------------------------------------------------------------- privacidad y proveedores
def test_reservado_nunca_sale_a_proveedor_externo():
    externo = ProviderConfig(provider_id="externo", kind="openai_compatible", local=False,
                             capabilities=["generacion"], model="m", allows_private_data=True)
    local = ProviderConfig(provider_id="ollama-local", kind="ollama", local=True, capabilities=["generacion"], model="qwen2.5:7b")
    assert not puede_enviar(PrivacyClass.reservado, externo)
    assert puede_enviar(PrivacyClass.privado, externo)
    assert puede_enviar(PrivacyClass.reservado, local)


# --------------------------------------------------------------- identificadores e idempotencia
def test_ids_deterministas_y_con_boveda():
    a = derive_id("ent", "boveda-a", "clara")
    assert a == derive_id("ent", "boveda-a", "clara")
    assert a != derive_id("ent", "boveda-b", "clara")
    assert vault_de(a) == "boveda-a"


def test_clave_logica_idempotente_e_independiente_de_la_evidencia():
    b = KnowledgeBatch.model_validate(_lote())
    c = b.claims[0]
    Claim = type(c)
    otra = Claim.model_validate({**c.model_dump(), "claim_id": derive_id("clm", "boveda-ejemplo", "otro"), "evidence_ids": []})
    assert clave_logica_afirmacion(c) == clave_logica_afirmacion(otra)
    negada = Claim.model_validate({**c.model_dump(), "polarity": "negativa"})
    assert clave_logica_afirmacion(c) != clave_logica_afirmacion(negada)


# --------------------------------------------------------------- hallazgos de la revisión de B01
OTRA = "otra-boveda"


@pytest.mark.parametrize("mutar,codigo", [
    # aislamiento en referencias secundarias
    (lambda d: d["claims"][3]["attribution"].update(speaker_entity_id=derive_id("ent", OTRA, "x")), CodigoError.AISLAMIENTO_BOVEDA),
    (lambda d: d["claims"][0]["valid_time"].update(precision="relativa", relation="antes",
                                                    relative_to_id=derive_id("clm", OTRA, "x")), CodigoError.AISLAMIENTO_BOVEDA),
    # anclaje: documento ajeno, hash distinto, mención desplazada, fragmento ausente
    (lambda d: d["evidences"][0].update(document_id=derive_id("doc", "boveda-ejemplo", "otro")), CodigoError.ANCLAJE_INEXACTO),
    (lambda d: d["evidences"][0].update(source_hash="sha256:" + "0" * 64), CodigoError.ANCLAJE_INEXACTO),
    (lambda d: d["mentions"][0].update(text="Zeus"), CodigoError.ANCLAJE_INEXACTO),
    # identidad: misma mención en dos entidades; fusión publicable sin soporte
    (lambda d: d["identity_operations"][0].update(evidence_ids=[]), CodigoError.EVIDENCIA_INSUFICIENTE),
    # extremo no publicable
    (lambda d: d["entities"][1]["decision"].update(status="rechazado", auto_accepted=False), CodigoError.EXTREMO_NO_PUBLICABLE),
    # aceptación automática que no marca el motor
    (lambda d: d["claims"][0]["decision"].update(decided_by="humano"), CodigoError.ACEPTACION_INDEBIDA),
    # contador de recibidos incoherente; lote fallido sin fallidos
    (lambda d: d["metrics"].update(chunks_received=5), CodigoError.ESTADO_INCOHERENTE),
    (lambda d: d.update(outcome="fallido"), CodigoError.ESTADO_INCOHERENTE),
    # etiquetas: camelCase y frase inglesa con palabra funcional
    (lambda d: d["claims"][2]["predicate"].update(label_es="movesTo"), CodigoError.ETIQUETA_NO_CASTELLANO),
    (lambda d: d["claims"][2]["predicate"].update(label_es="located in"), CodigoError.ETIQUETA_NO_CASTELLANO),
])
def test_defectos_detectados(mutar, codigo):
    d = _lote()
    mutar(d)
    assert codigo in codigos(d)


def test_fragmento_citado_ausente_no_se_omite():
    b = KnowledgeBatch.model_validate(_lote())
    v = validar_lote(b, {})
    assert any(x.code == CodigoError.ANCLAJE_INEXACTO and x.path.startswith("evidences") for x in v)


def test_mencion_en_dos_entidades():
    d = _lote()
    d["entities"][3]["mention_ids"].append(d["mentions"][0]["mention_id"])
    v = validar_lote(KnowledgeBatch.model_validate(d), chunks())
    assert any(x.code == CodigoError.RESOLUCION_INCOHERENTE and x.path == "entities.mention_ids" for x in v)


def test_evidencia_visual_inexacta_se_rechaza():
    d = copy.deepcopy(cargar("knowledge_batch_diagrama"))
    d["evidences"][0]["quote"] = "Niebla"
    assert CodigoError.ANCLAJE_INEXACTO in codigos(d)


def test_predicado_generico_por_raiz():
    d = _lote()
    d["claims"][0]["predicate"]["code"] = "se_relaciona_con"
    with pytest.raises(ValidationError, match="PREDICADO_GENERICO"):
        KnowledgeBatch.model_validate(d)


def test_soporte_contradictorio_rechazado():
    d = _lote()
    d["claims"][0]["decision"]["support"] = {"method": "no_comprobado", "verdict": "sustenta"}
    with pytest.raises(ValidationError, match="SOPORTE_NO_COMPROBADO"):
        KnowledgeBatch.model_validate(d)


def test_trabajo_completo_con_documentos_sin_completar():
    d = cargar("job_progress_parcial")
    d.update(state="completo", chunks_processed=40, chunks_pending=0, documents_completed=2)
    with pytest.raises(ValidationError, match="ESTADO_INCOHERENTE"):
        JobProgress.model_validate(d)


def test_clave_logica_simetrica_y_sin_texto_libre():
    """Clave v2 (1.2.0): simetría por ámbito; la redacción de un tiempo con datos estructurados
    no cuenta, pero una expresión vaga sin datos estructurados sí (no colisiona)."""
    from s9k_contrato.ids import ambito_raiz
    b = KnowledgeBatch.model_validate(_lote())
    Claim = type(b.claims[0])
    base = b.claims[2].model_dump()
    sim = Claim.model_validate({**base, "symmetric": True})
    inv = Claim.model_validate({**base, "symmetric": True, "subject_id": base["object_entity_id"],
                                "object_entity_id": base["subject_id"]})
    partida = derive_id("amb", "boveda-ejemplo", "partida")
    assert clave_logica_afirmacion(sim) == clave_logica_afirmacion(inv) == clave_logica_afirmacion(sim, ambito_raiz("boveda-ejemplo"))
    assert clave_logica_afirmacion(sim, partida) == clave_logica_afirmacion(inv, partida) != clave_logica_afirmacion(sim)
    otra_redaccion = Claim.model_validate({**base, "valid_time": {**base["valid_time"], "original_text": "el año 1643"}})
    assert clave_logica_afirmacion(b.claims[2]) == clave_logica_afirmacion(otra_redaccion)
    vaga = {"precision": "aproximada", "calendar": "desconocido", "original_text": "hace mucho"}
    otra_vaga = Claim.model_validate({**base, "valid_time": {**vaga, "original_text": "en otra época"}})
    assert clave_logica_afirmacion(Claim.model_validate({**base, "valid_time": vaga})) != clave_logica_afirmacion(otra_vaga)


def test_publicacion_exige_aceptacion_o_humano():
    from s9k_contrato.conocimiento import es_publicable
    b = KnowledgeBatch.model_validate(_lote())
    d = b.claims[0].decision
    assert es_publicable(d)
    assert not es_publicable(d.model_copy(update={"auto_accepted": False}))


@pytest.mark.parametrize("mutar,codigo", [
    (lambda d: d.update(schema_version="2.0.0"), CodigoError.VERSION_INCOMPATIBLE),
    (lambda d: d.pop("metrics"), CodigoError.ESQUEMA_INVALIDO),
])
def test_carga_con_codigos_del_contrato(mutar, codigo):
    from s9k_contrato.errores import ContratoInvalido
    from s9k_contrato.validacion import cargar_lote
    d = _lote()
    mutar(d)
    with pytest.raises(ContratoInvalido) as e:
        cargar_lote(d)
    assert {x.code for x in e.value.violaciones} == {codigo}


# --------------------------------------------------------------- 1.1.0: identidad contextual y manifiesto (propuesta A)
def test_candidato_con_evidencia_verificable_y_perfil_contextual():
    from s9k_contrato.motor import EntityCandidate, EntityProfile
    b = KnowledgeBatch.model_validate(_lote())
    ent, ev = b.entities[0], b.evidences[0]
    cand = EntityCandidate(entity_id=ent.entity_id, preferred_label=ent.preferred_label, entity_type=ent.entity_type,
                           evidences=[ev], retrieved_by=["nombre_exacto", "semantica"], similarity=0.8)
    assert cand.evidences[0].quote == ev.quote
    # Sin evidencias sigue siendo válido (1.0.0), y la privacidad del perfil es obligatoria.
    EntityCandidate(entity_id=ent.entity_id, preferred_label="x", entity_type=ent.entity_type)
    with pytest.raises(ValidationError):
        EntityProfile(name="Clara")
    with pytest.raises(ValidationError):
        EntityProfile(name="Clara", privacy="privado", puntuacion=1)


def test_lote_registra_varias_bibliotecas_sin_romper_1_0():
    d = _lote()
    d["engine"]["libraries"] = [{"name": "stanza", "version": "1.15.1"}, {"name": "langextract", "version": "1.7.2"}]
    assert codigos(d) == set()
    assert KnowledgeBatch.model_validate(_lote()).engine.libraries == []
