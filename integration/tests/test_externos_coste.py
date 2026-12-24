"""Proveedores externos compatibles con OpenAI (NVIDIA y otros): límite de coste obligatorio.

Solo servidor local simulado: ninguna llamada externa real ni clave real."""
from __future__ import annotations

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from s9k_integracion.credenciales import AlmacenCredenciales, ENV_CLAVE_MAESTRA
from s9k_integracion.errores import CosteAgotado, ProveedorNoDisponible
from s9k_integracion.externos import LimiteCoste, OpenAICompatibleGenerativo
from s9k_integracion.politica import PoliticaSalida
from s9k_integracion.proveedores import construir_proveedores

from boveda_prueba import autorizadas, en_boveda  # noqa: F401

#: Los envíos a externos de este módulo llevan material de una bóveda declarada y autorizada.
pytestmark = pytest.mark.usefixtures("en_boveda")

CLAVE = "nvapi-" + "q" * 30
AUT = autorizadas("nim")
PRECIOS = {"coste_max_eur": 1.0, "precio_entrada_eur_mtok": 1.0, "precio_salida_eur_mtok": 2.0}


def _cfg(params=None, **kw):
    return ProviderConfig.model_validate(dict(provider_id="nim", kind="openai_compatible", local=False,
                                              capabilities=["generacion"], model="m",
                                              params={"timeout_s": 5, **(params or {})}, **kw))


def _chat(entrada=11, salida=3):
    return {"model": "m", "choices": [{"message": {"content": "hola"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": entrada, "completion_tokens": salida}}


def _req(texto="texto", privacy=PrivacyClass.publico):
    return GenerationRequest(prompt=texto, max_tokens=64, privacy=privacy)


def test_externo_sin_limite_de_coste_o_sin_habilitar_no_se_usa(ollama):
    abierta = PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT)
    with pytest.raises(ProveedorNoDisponible, match="sin límite de coste declarado"):
        construir_proveedores([_cfg()], endpoints={"nim": ollama.url}, politica=abierta)
    with pytest.raises(ProveedorNoDisponible):                        # por defecto el despliegue no habilita externos
        construir_proveedores([_cfg(PRECIOS)], endpoints={"nim": ollama.url})
    ps = construir_proveedores([_cfg(PRECIOS)], endpoints={"nim": ollama.url}, politica=abierta)
    ollama.programar(_chat())
    assert ps.generation.generate(_req()).finish_reason == FinishReason.stop and len(ollama.peticiones) == 1


def test_tope_de_coste_rechaza_antes_de_enviar_y_se_conserva(ollama, tmp_path):
    libro = tmp_path / "coste-nim.json"
    # Estimación pesimista: 5 bytes = 5 tokens a 1 EUR/Mtok + 64 de salida a 2 EUR/Mtok = 0,000133 EUR.
    coste = LimiteCoste(0.000200, 1.0, 2.0, libro=libro)
    g = OpenAICompatibleGenerativo(_cfg(PRECIOS), base_url=ollama.url, politica=PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT),
                                   timeout_s=5, coste=coste)
    ollama.programar(_chat(11, 3))
    assert g.generate(_req()).finish_reason == FinishReason.stop
    assert coste.gastado_eur == pytest.approx((11 * 1.0 + 3 * 2.0) / 1e6)     # se cobra lo real, no lo estimado
    ollama.programar(_chat(40, 30))
    g.generate(_req())
    assert coste.gastado_eur == pytest.approx((11 + 6 + 40 + 60) / 1e6)
    ollama.programar(_chat())
    with pytest.raises(CosteAgotado, match="tope de coste"):                   # 0,000117 + 0,000133 > 0,000200
        g.generate(_req())
    assert len(ollama.peticiones) == 2
    assert LimiteCoste(0.000200, 1.0, 2.0, libro=libro).gastado_eur == pytest.approx(coste.gastado_eur)


def test_errores_en_castellano_y_sin_la_clave(ollama, tmp_path):
    almacen = AlmacenCredenciales(tmp_path / "cred.json", env={ENV_CLAVE_MAESTRA: "m" * 40})
    almacen.guardar("nvidia-clave", CLAVE, ollama.url)
    g = OpenAICompatibleGenerativo(_cfg(PRECIOS, secret_ref="nvidia-clave"), base_url=ollama.url, credenciales=almacen,
                                   politica=PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT), timeout_s=5,
                                   coste=LimiteCoste(1.0, 1.0, 2.0))
    ollama.programar({"error": f"clave no válida: {CLAVE}"}, estado=401)        # el servicio devuelve la clave
    r = g.generate(_req())
    assert r.finish_reason == FinishReason.error and g.ultimo_error.startswith("modelo_no_disponible: autenticacion_rechazada")
    assert CLAVE not in g.ultimo_error + repr(r) + repr(g)
    assert ollama.cabeceras[0]["Authorization"] == f"Bearer {CLAVE}"            # la clave solo viaja en la cabecera
