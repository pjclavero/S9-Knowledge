# -*- coding: utf-8 -*-
"""Encargo D — la clave maestra de las credenciales de proveedores de IA.

El instalador la CREA sin pasos manuales (paso 5b de `deploy.sh`), no la rota
si ya existe, nunca la imprime, y el validador la exige con la política SECRET
y una longitud mínima. Se ejecutan las funciones REALES de `lib.sh` y
`validate_deploy.sh` (bash), sin root.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
LIB_SH = RAIZ / "deploy" / "scripts" / "lib.sh"
VALIDATE_SH = RAIZ / "deploy" / "scripts" / "validate_deploy.sh"
DEPLOY_SH = RAIZ / "deploy" / "scripts" / "deploy.sh"
README = RAIZ / "deploy" / "README.md"
PLANTILLAS = (RAIZ / "deploy" / "config" / "viewer.env.example",
              RAIZ / "deploy" / "config" / "worker.env.example")


def _entorno() -> dict:
    return {k: v for k, v in os.environ.items() if not k.startswith("S9K_")}


def _asegurar(cfg: Path) -> subprocess.CompletedProcess:
    cuerpo = "set -Eeuo pipefail\nsource %s\nasegurar_clave_de_proveedores_ia %s\n" % (
        LIB_SH, cfg)
    return subprocess.run(["bash", "-c", cuerpo], capture_output=True, text=True,
                          env=_entorno())


def _validar(fichero: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(VALIDATE_SH), "providers-key", str(fichero)],
                          capture_output=True, text=True, env=_entorno())


def test_el_instalador_crea_la_clave_sin_pasos_manuales_y_no_la_imprime(tmp_path):
    cfg = tmp_path / "etc"
    cfg.mkdir()
    r = _asegurar(cfg)
    assert r.returncode == 0, r.stderr
    clave = cfg / "secrets" / "proveedores-ia.key"
    assert clave.is_file()
    valor = clave.read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"[A-Za-z0-9]{64}", valor), "clave con formato inesperado"
    assert stat.S_IMODE(clave.stat().st_mode) & 0o077 == 0, oct(clave.stat().st_mode)
    assert valor not in r.stdout and valor not in r.stderr, "LA CLAVE SALIO POR EL LOG"
    assert list((cfg / "secrets").iterdir()) == [clave], "quedo un temporal a medias"
    assert _validar(clave).returncode == 0


def test_si_la_clave_ya_existe_no_se_rota(tmp_path):
    cfg = tmp_path / "etc"
    cfg.mkdir()
    assert _asegurar(cfg).returncode == 0
    clave = cfg / "secrets" / "proveedores-ia.key"
    antes = clave.read_bytes()
    r = _asegurar(cfg)
    assert r.returncode == 0, r.stderr
    assert clave.read_bytes() == antes, (
        "SE ROTO LA CLAVE: las credenciales guardadas quedarian ilegibles")


def test_el_validador_rechaza_una_clave_corta_o_ausente_sin_imprimirla(tmp_path):
    corta = tmp_path / "corta.key"
    corta.write_text("abcdefgh-corta\n", encoding="utf-8")
    corta.chmod(0o600)
    r = _validar(corta)
    assert r.returncode != 0 and "demasiado corta" in r.stderr, r.stderr
    assert "abcdefgh-corta" not in r.stderr
    r = _validar(tmp_path / "no-existe.key")
    assert r.returncode != 0 and "no existe" in r.stderr, r.stderr


def test_el_validador_rechaza_una_clave_legible_por_otros(tmp_path):
    abierta = tmp_path / "abierta.key"
    abierta.write_text("A" * 64 + "\n", encoding="utf-8")
    abierta.chmod(0o644)
    r = _validar(abierta)
    assert r.returncode != 0 and "permisos inseguros" in r.stderr, r.stderr


def test_deploy_crea_la_clave_antes_de_fijar_modos_y_la_valida_despues():
    t = DEPLOY_SH.read_text(encoding="utf-8")
    paso5b = t[t.index("# Paso 5b "):t.index("# --- fin del paso 5b ---")]
    crear = paso5b.index("asegurar_clave_de_proveedores_ia ")
    modos = paso5b.index("preparar_secretos_del_servicio ")
    validar = paso5b.index("validate_providers_key ")
    assert crear < modos < validar, "orden del paso 5b: crear -> modos SECRET -> validar"
    for orden in ("asegurar_clave_de_proveedores_ia ", "validate_providers_key "):
        tramo = paso5b[paso5b.index(orden):]
        sentencia = tramo[:tramo.index("\n", tramo.index("\n") + 1)]
        assert "|| die" in sentencia, "SIN DIE en: " + sentencia


def test_plantillas_y_readme_declaran_la_clave():
    for plantilla in PLANTILLAS:
        texto = plantilla.read_text(encoding="utf-8")
        assert "S9K_PROVIDERS_MASTER_KEY_FILE=/etc/s9-knowledge/secrets/proveedores-ia.key" \
            in texto, plantilla
    readme = README.read_text(encoding="utf-8")
    assert "Proveedores de IA desde la web" in readme
    assert "proveedores-ia.key" in readme and "validate_deploy.sh providers-key" in readme
