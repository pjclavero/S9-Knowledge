"""Lo que el instalador (`deploy/`) escribe y comprueba, sin instalar nada."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from s9k_integracion.administracion_proveedores import NO_ES_EVALUACION, AdministracionProveedores
from s9k_integracion.comprobacion import NUM_CTX
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA
from s9k_integracion.orden_worker import CAMPOS, ConfiguracionInvalida, leer_config
from s9k_integracion.recursos import _morir_con_el_padre

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
if not DEPLOY.is_dir():                       # la calibración de mutaciones copia solo `integration` y `contracts`
    pytest.skip("sin deploy/", allow_module_level=True)
sys.path.insert(0, str(DEPLOY))
import comprobar_instalacion  # noqa: E402
import config_worker  # noqa: E402
import proveedor_inicial  # noqa: E402


def test_worker_json_lleva_lo_medido_y_conserva_lo_que_alguien_cambio():
    nueva, avisos = config_worker.fundir({}, "/raiz", "/estado", "")
    medidos = {"max_caracteres": 1200, "max_caracteres_ventana": 1200, "max_salida_tokens": 3072, "lote_fragmentos": 1, "plazo_s": 7200}
    assert avisos == [] and medidos.items() <= nueva.items() and set(nueva) <= CAMPOS
    assert config_worker.fundir(nueva, "/raiz", "/estado", "") == (nueva, [])           # repetir deja lo mismo
    cambiada = {**nueva, "plazo_s": 3600, "espera_s": 10}
    otra, avisos = config_worker.fundir(cambiada, "/otra", "/estado", "base")
    assert otra == {**cambiada, "raiz": "/otra", "escritor_opciones": {"base": "base"}}
    assert sorted(a.split(":")[0] for a in avisos) == ["escritor_opciones", "espera_s", "plazo_s", "raiz"]


def test_el_worker_admite_la_configuracion_que_escribe_el_instalador(tmp_path):
    f, nueva = tmp_path / "worker.json", config_worker.fundir({}, str(tmp_path / "bovedas"), str(tmp_path / "estado"), "")[0]
    (tmp_path / "bovedas").mkdir()
    f.write_text(json.dumps(nueva), encoding="utf-8")
    assert leer_config(f)["max_salida_tokens"] == 3072          # «tokens» aquí es un tope, no una credencial
    for malo in ({"max_salida_tokens": "x"}, {"token": 1}, {"escritor_opciones": {"max_salida_tokens": 1}}):
        f.write_text(json.dumps({**nueva, **malo}), encoding="utf-8")
        with pytest.raises(ConfiguracionInvalida, match="no admite secretos"):
            leer_config(f)


def test_el_proveedor_inicial_y_lo_que_se_dice_de_el(tmp_path, ollama):
    adm = AdministracionProveedores(tmp_path / "prov", env={ENV_CLAVE_MAESTRA: "m" * 40})
    env = {"S9K_OLLAMA_URL": ollama.url + "/", "S9K_MODELOS_PRODUCTO": "modelo-l"}
    with pytest.raises(AssertionError, match="ninguno activo"):
        comprobar_instalacion.proveedor_en_uso(adm, env)
    adm.alta("instalador", {"provider_id": "ollama-local", "kind": "ollama", "local": True, "model": "modelo-l",
                            "capabilities": ["generacion", "verificacion"], "params": dict(proveedor_inicial.PARAMS)},
             base_url=env["S9K_OLLAMA_URL"])
    adm.activar("instalador", "ollama-local", True)
    conexion = adm.construir(evaluacion=NO_ES_EVALUACION).generation.opciones[0].modelo.conexion
    assert (conexion.num_ctx, conexion.keep_alive, conexion.concurrencia) == (NUM_CTX, "5m", 1) and conexion.timeout_s >= 900
    assert comprobar_instalacion.NUM_CTX == NUM_CTX
    dice, mal = comprobar_instalacion.proveedor_en_uso(adm, env)
    assert mal == [] and "AVISO" not in dice and "num_ctx 8192, keep_alive 5m, timeout_s 1800, concurrencia 1" in dice
    adm.editar("yo", "ollama-local", {"params": {**proveedor_inicial.PARAMS, "keep_alive": "30m"}})
    dice, mal = comprobar_instalacion.proveedor_en_uso(adm, {"S9K_OLLAMA_URL": "http://192.0.2.1:11434", "S9K_MODELOS_PRODUCTO": "otro"})
    assert len(mal) == 2 and "keep_alive distinto de 5m" in dice


def test_se_avisa_de_un_local_compatible_que_no_pasa_por_la_guarda(tmp_path, ollama):
    adm = AdministracionProveedores(tmp_path / "prov", env={ENV_CLAVE_MAESTRA: "m" * 40})
    for pid, kind in (("ollama-local", "ollama"), ("compatible", "openai_compatible")):
        adm.alta("yo", {"provider_id": pid, "kind": kind, "local": True, "model": "m", "capabilities": ["generacion"],
                        "params": {"num_ctx": 8192}}, base_url=ollama.url)
    adm.activar("yo", "ollama-local", True)
    assert comprobar_instalacion.locales_sin_guarda(adm) == []
    adm.activar("yo", "compatible", True)
    assert comprobar_instalacion.locales_sin_guarda(adm) == ["compatible"]


@pytest.mark.parametrize("guion,dice,falla", [
    ("echo PERMITIDO; exit 0", "permite", False),
    ("echo 'DENEGADO motivos=memoria_baja'; exit 1", "AVISO.*memoria_baja", False),
    ("echo 'DENEGADO motivos=sin_respuesta'; exit 1", "no contesta", True),
    ("orden-que-no-existe", "sin decir", True),
    (None, "no puede ejecutar", True),
])
def test_una_guarda_rota_no_se_toma_por_una_que_deniega(tmp_path, guion, dice, falla):
    g = tmp_path / "guarda.sh"
    if guion is not None:
        g.write_text(f"#!/bin/sh\n{guion}\n")
        g.chmod(0o700)
    if falla:
        with pytest.raises(AssertionError, match=dice):
            comprobar_instalacion.estado_guarda(str(g), 10)
    else:
        assert re.search(dice, comprobar_instalacion.estado_guarda(str(g), 10))


def test_tras_una_parada_la_ingesta_se_arranca_sola():
    """La web lo promete: quien levanta la parada no tiene que tocar el servidor."""
    u = (DEPLOY / "systemd" / "s9-knowledge-ingesta.service").read_text(encoding="utf-8")
    assert "\nRestart=on-failure\n" in u and "\nRestartPreventExitStatus" not in u


def test_sin_memoria_cae_antes_el_hijo_que_quien_lo_lanza():
    r = subprocess.run(["cat", "/proc/self/oom_score_adj"], preexec_fn=_morir_con_el_padre, capture_output=True, text=True, timeout=10)
    assert r.stdout.strip() == "1000" and Path("/proc/self/oom_score_adj").read_text().strip() != "1000"
