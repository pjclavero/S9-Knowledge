"""Selección efectiva de proveedores (orden del propietario, 20-12): evaluación solo local, reservado
nunca sale, ningún externo sin configuración y autorización, NVIDIA de la V3 importable sin valores
y traza con lo que devuelve Ollama. Sin red externa ni claves reales."""
from __future__ import annotations

import json

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import (FinishReason, GenerationRequest, GenerationResult, ModelRef, ProviderConfig,
                                      Usage)

from s9k_integracion.comprobacion import _argumentos, _proveedores
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA, AlmacenCredenciales
from s9k_integracion.importacion_v3 import ID_NVIDIA, ID_OLLAMA, REF_CLAVE_NVIDIA, leer_fichero_env, proveedores_desde_v3
from s9k_integracion.politica import PoliticaSalida
from s9k_integracion.proveedores import construir_proveedores
from s9k_integracion.trazas import Traza

from boveda_prueba import autorizadas, en_boveda  # noqa: F401

#: Los envíos a externos de este módulo llevan material de una bóveda declarada y autorizada.
pytestmark = pytest.mark.usefixtures("en_boveda")

R, P, U = PrivacyClass.reservado, PrivacyClass.privado, PrivacyClass.publico
CLAVE = "nvapi-" + "z" * 40
ENV = {ENV_CLAVE_MAESTRA: "m" * 40}
FICHERO_V3 = f"""# nvidia.env de la V3 (forma; valores ficticios)
export S9K_NVIDIA_ENABLED=true
S9K_NVIDIA_API_KEY="{CLAVE}"
S9K_NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1
S9K_NVIDIA_REVIEW_MODELS=meta/llama-3.3-70b-instruct,qwen/qwen3-235b
S9K_NVIDIA_TIMEOUT_SECONDS=120
S9K_EXTERNAL_AI_ALLOW_PRIVATE_CONTENT=true
S9K_OLLAMA_URL=http://localhost:11434
S9K_OLLAMA_MODEL=qwen2.5:7b
"""


class Contador:
    """Proveedor doble: cuenta las llamadas que recibe."""

    llamadas: dict[str, int] = {}

    def __init__(self, cfg: ProviderConfig, cap) -> None:
        self.cfg = cfg
        Contador.llamadas.setdefault(cfg.provider_id, 0)

    def generate(self, req: GenerationRequest) -> GenerationResult:
        Contador.llamadas[self.cfg.provider_id] += 1
        return GenerationResult(text="{}", parsed={}, finish_reason=FinishReason.stop,
                                model=ModelRef(provider_id=self.cfg.provider_id, model=self.cfg.model, capability="generacion"),
                                usage=Usage(calls=1, prompt_tokens=1, completion_tokens=1))


@pytest.fixture
def importada(tmp_path):
    f = tmp_path / "nvidia.env"
    f.write_text(FICHERO_V3, encoding="utf-8")
    almacen = AlmacenCredenciales(tmp_path / "cred.json", env=ENV)
    return proveedores_desde_v3(leer_fichero_env(f), almacen=almacen), almacen, tmp_path


def _habilitar(cfg: ProviderConfig) -> ProviderConfig:
    """Lo que haría el administrador desde la web: habilitar NVIDIA y permitirle privados."""
    return cfg.model_copy(update={"enabled": True, "allows_private_data": True})


def test_importacion_v3_conserva_nvidia_sin_valores_y_deshabilitado(importada):
    imp, almacen, tmp = importada
    por_id = {c.provider_id: c for c in imp.configs}
    nv, ol = por_id[ID_NVIDIA], por_id[ID_OLLAMA]
    assert not nv.local and not nv.enabled and not nv.allows_private_data   # nunca automático
    assert nv.secret_ref == REF_CLAVE_NVIDIA and nv.model == "meta/llama-3.3-70b-instruct"
    assert nv.params["modelos_revision"] == ["meta/llama-3.3-70b-instruct", "qwen/qwen3-235b"]
    assert imp.endpoints[ID_NVIDIA] == "https://integrate.api.nvidia.com/v1"
    assert ol.local and ol.model == "qwen2.5:7b"
    assert "S9K_EXTERNAL_AI_ALLOW_PRIVATE_CONTENT" in imp.claves_ignoradas
    # La clave: cifrada en el almacén, nunca en la configuración, el resumen ni el repr.
    assert imp.credencial_guardada and almacen.obtener(REF_CLAVE_NVIDIA, imp.endpoints[ID_NVIDIA]) == CLAVE
    visibles = json.dumps(imp.resumen()) + repr(imp) + json.dumps([c.model_dump(mode="json") for c in imp.configs])
    assert CLAVE not in visibles and "z" * 20 not in visibles
    assert CLAVE not in (tmp / "cred.json").read_text()


def test_por_defecto_ningun_externo_recibe_nada(importada):
    imp, almacen, _ = importada
    Contador.llamadas = {}
    configs = [c if c.local else _habilitar(c) for c in imp.configs]   # aun habilitado desde la web
    provs = construir_proveedores(configs, endpoints=imp.endpoints, credenciales=almacen, traza=Traza(),
                                  fabricas={c.provider_id: Contador for c in configs})
    ids = [o.cfg.provider_id for o in provs.para_funcion("entidades").opciones]
    assert ids == [ID_OLLAMA]                     # el despliegue no habilita externos
    provs.generation.generate(GenerationRequest(prompt="x", max_tokens=8, privacy=U))
    assert Contador.llamadas.get(ID_NVIDIA, 0) == 0


def test_modo_evaluacion_fuerza_local_aunque_todo_lo_demas_lo_permita(importada):
    imp, almacen, _ = importada
    nv = _habilitar(next(c for c in imp.configs if c.provider_id == ID_NVIDIA))
    abierta = PoliticaSalida(externos_permitidos=True, privado_autorizado=frozenset({ID_NVIDIA}),
                             bovedas_autorizadas=autorizadas(ID_NVIDIA))
    evaluacion = PoliticaSalida(externos_permitidos=True, privado_autorizado=frozenset({ID_NVIDIA}),
                                modo_evaluacion=True)
    assert abierta.permite(U, nv) and abierta.permite(P, nv)
    assert not any(evaluacion.permite(p, nv) for p in (R, P, U))
    assert evaluacion.motivo_rechazo(U, nv) == "modo_evaluacion_solo_local"
    # La selección tampoco lo instancia (ni siquiera con NVIDIA preferente).
    Contador.llamadas = {}
    configs = [nv.model_copy(update={"priority": 0})] + [c for c in imp.configs if c.local]
    provs = construir_proveedores(configs, endpoints=imp.endpoints, credenciales=almacen, politica=evaluacion,
                                  traza=Traza(), fabricas={c.provider_id: Contador for c in configs})
    assert [o.cfg.provider_id for o in provs.para_funcion("entidades").opciones] == [ID_OLLAMA]
    assert not provs.externos_activos


def test_reservado_nunca_sale_aunque_el_externo_sea_preferente(importada):
    imp, almacen, _ = importada
    nv = _habilitar(next(c for c in imp.configs if c.provider_id == ID_NVIDIA)).model_copy(update={"priority": 0})
    configs = [nv] + [c for c in imp.configs if c.local]
    Contador.llamadas = {}
    abierta = PoliticaSalida(externos_permitidos=True, privado_autorizado=frozenset({ID_NVIDIA}),
                             bovedas_autorizadas=autorizadas(ID_NVIDIA))
    traza = Traza()
    provs = construir_proveedores(configs, endpoints=imp.endpoints, credenciales=almacen, politica=abierta,
                                  traza=traza, fabricas={c.provider_id: Contador for c in configs})
    provs.generation.generate(GenerationRequest(prompt="x", max_tokens=8, privacy=R))
    assert Contador.llamadas.get(ID_NVIDIA, 0) == 0 and Contador.llamadas[ID_OLLAMA] == 1
    assert any(x.proveedor_id == ID_NVIDIA and x.estado == "rechazada_por_politica" for x in traza.llamadas)


def test_externo_sin_endpoint_ni_habilitar_no_se_elige(importada):
    imp, almacen, _ = importada
    configs = list(imp.configs)                                         # NVIDIA importado: deshabilitado
    provs = construir_proveedores(configs, endpoints={ID_OLLAMA: imp.endpoints[ID_OLLAMA]}, credenciales=almacen,
                                  politica=PoliticaSalida(externos_permitidos=True), traza=Traza(),
                                  fabricas={ID_OLLAMA: Contador})
    assert [o.cfg.provider_id for o in provs.para_funcion("entidades").opciones] == [ID_OLLAMA]


def test_la_comprobacion_b5_es_siempre_evaluacion_local(tmp_path):
    a = _argumentos(["--boveda", "b5", "--documento", f"a.txt={tmp_path / 'a.txt'}", "--simulado",
                     "--resultados", str(tmp_path / "r")])
    provs, _ = _proveedores(a, Traza(), None)
    assert provs.politica.modo_evaluacion and not provs.externos_activos


def test_traza_registra_lo_que_devuelve_ollama(ollama):
    """La respuesta de Ollama se guarda tal cual (para medir la caché de prompt)."""
    from s9k_integracion.generacion import OllamaGenerativo, config_desde_proveedor
    from s9k_integracion.trazas import Opcion, ProveedorTrazado

    cfg = ProviderConfig(provider_id="ollama-ia", kind="ollama", local=True, capabilities=["generacion"],
                         model="qwen2.5:7b", params={"num_ctx": 8192, "timeout_s": 5})
    ollama.respuestas.append((200, {"model": "qwen2.5:7b", "message": {"content": "hola"}, "done": True,
                                    "done_reason": "stop", "prompt_eval_count": 7, "eval_count": 3,
                                    "prompt_eval_duration": 2_000_000, "eval_duration": 5_000_000,
                                    "load_duration": 1_000_000, "total_duration": 9_000_000}, 0, {}))
    traza = Traza()
    g = ProveedorTrazado("entidades", [Opcion(cfg, OllamaGenerativo(cfg, config_desde_proveedor(cfg, ollama.url)))],
                         politica=PoliticaSalida(modo_evaluacion=True), traza=traza)
    g.generate(GenerationRequest(prompt="x", max_tokens=16, privacy=R))
    assert traza.llamadas[-1].ollama == {"prompt_eval_count": 7, "eval_count": 3, "prompt_eval_duration": 2_000_000,
                                         "eval_duration": 5_000_000, "load_duration": 1_000_000,
                                         "total_duration": 9_000_000}
