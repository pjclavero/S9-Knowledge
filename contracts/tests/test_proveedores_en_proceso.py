"""T01 (parte B, 1.1.0): proveedor local en proceso y manifiesto de recursos."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import ModelResource, ProviderConfig, ProviderKind, puede_enviar


def _emb(**kw) -> dict:
    base = dict(provider_id="st-local", kind="local_en_proceso", local=True,
                capabilities=["embeddings"], model="intfloat/multilingual-e5-small")
    base.update(kw)
    return base


def test_en_proceso_valido_y_recibe_reservado():
    cfg = ProviderConfig.model_validate(_emb())
    assert cfg.kind == ProviderKind.local_en_proceso
    assert puede_enviar(PrivacyClass.reservado, cfg)


@pytest.mark.parametrize("defecto", [
    {"local": False},                                   # en proceso es local por definición
    {"capabilities": ["generacion"]},                   # la generación va por el servidor de IA
    {"params": {"base_url": "http://ejemplo.invalid"}},  # sin URL ficticia
    {"secret_ref": "clave"},                            # sin credenciales
])
def test_en_proceso_rechaza(defecto):
    with pytest.raises(ValidationError):
        ProviderConfig.model_validate(_emb(**defecto))


def test_tipos_previos_siguen_validos():
    ProviderConfig(provider_id="ollama-local", kind="ollama", local=True, capabilities=["generacion"], model="m",
                   params={"base_url": "x"})


def test_recurso_de_modelo():
    r = ModelResource(provider_id="st-local", capability="embeddings", library="sentence-transformers",
                      library_version="6.3.0", model="intfloat/multilingual-e5-small", revision="abc",
                      files_sha256={"model.safetensors": "sha256:" + "0" * 64}, dimension=384,
                      max_input_tokens=512, license="mit")
    assert r.device == "cpu"
    with pytest.raises(ValidationError):
        ModelResource(provider_id="st-local", capability="embeddings", library="x", library_version="1",
                      model="m", files_sha256={"f": "md5:123"})
