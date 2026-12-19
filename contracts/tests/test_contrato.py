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
    c = SourceChunk.model_validate(cargar("source_chunk_texto"))
    return {c.chunk_id: c}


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
    ("job_progress_parcial", "job_progress", JobProgress),
])
def test_ejemplo_valido_en_modelo_y_esquema(ejemplo, esquema, modelo):
    datos = cargar(ejemplo)
    modelo.model_validate(datos)
    jsonschema.Draft202012Validator(json.loads((ESQ / f"{esquema}.schema.json").read_text())).validate(datos)


def test_lote_de_ejemplo_sin_violaciones():
    assert codigos(cargar("knowledge_batch_basico")) == set()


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
