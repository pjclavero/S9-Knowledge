# -*- coding: utf-8 -*-
"""RC2-02 · N1: la credencial de esquema (o de administracion) NO puede vivir
donde `preparar_secretos_del_servicio` la dejaria legible por el servicio.

`preparar_secretos_del_servicio` (paso 5b de `deploy.sh`) deja TODO fichero de
`<config>/secrets` como `root:<grupo de servicio> 0640`: legible por el proceso
del worker, que usa la cuenta LECTORA. Una credencial con DDL alli anularia la
separacion de privilegios en el siguiente despliegue. Ahora la funcion PARA si
encuentra un fichero cuyo nombre contenga `esquema`, `schema` o `admin`, y lo
hace ANTES de tocar ningun fichero.

N9: la MISMA comprobacion (`credenciales_prohibidas_en_secretos`, solo
lectura) corre antes en el paso 2c de `deploy.sh`, ANTES de parar visor y
worker; la de 5b queda como segunda barrera. Mira el nombre del fichero y cada
directorio de su ruta relativa dentro de `secrets/`.

TECHO DECLARADO: se reconoce SOLO por el nombre. Un fichero con esa credencial
y otro nombre no se detecta. Lo que lo hace cierto por construccion es que el
README ya no manda guardarla en el host (se teclea o llega por tuberia), y eso
lo comprueba el ultimo testigo.
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
LIB_SH = RAIZ / "deploy" / "scripts" / "lib.sh"
README = RAIZ / "deploy" / "README.md"
DOC_WRITER = RAIZ / "docs" / "v3" / "09-writer.md"


def _preparar(tmp_path: Path, nombres: list[str]):
    cfg = tmp_path / "etc"
    (cfg / "secrets").mkdir(parents=True)
    ficheros = []
    for n in nombres:
        f = cfg / "secrets" / n
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("abc\n")
        f.chmod(0o600)
        ficheros.append(f)
    registro = tmp_path / "chown.log"
    registro.write_text("")
    cuerpo = (
        "set -Eeuo pipefail\n"
        "source %s\n"
        # sin root: chown/chgrp se REGISTRAN; `secret-check` exige dueno root,
        # asi que se omite (lo cubre su propio test).
        'chown() { echo "$*" >> %s; }\n'
        "chgrp() { :; }\n"
        'python3() { if [ "${2:-}" = secret-check ]; then return 0; fi; command python3 "$@"; }\n'
        "preparar_secretos_del_servicio %s\n"
    ) % (LIB_SH, registro, cfg)
    r = subprocess.run(["bash", "-c", cuerpo], capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("S9K_")})
    return r, ficheros, registro.read_text()


@pytest.mark.parametrize("nombre", [
    "neo4j_esquema_password", "neo4j_schema.pass", "neo4j_ADMIN_password",
    "Esquema/clave",
], ids=["esquema", "schema", "admin-mayusculas", "directorio-esquema"])
def test_una_credencial_de_esquema_o_admin_en_secrets_para_el_despliegue(tmp_path, nombre):
    r, ficheros, chown = _preparar(tmp_path, ["neo4j_worker_password", nombre])
    assert r.returncode != 0, (
        f"CREDENCIAL EXPUESTA: preparar_secretos acepto {nombre} en secrets/ (rc=0); "
        "el despliegue la dejaria legible por el servicio"
    )
    assert nombre in r.stderr, f"el rechazo no nombra el fichero: {r.stderr}"
    assert chown == "", f"se toco algun fichero antes de rechazar: {chown}"
    for f in ficheros:
        assert stat.S_IMODE(f.stat().st_mode) == 0o600, (
            f"CREDENCIAL EXPUESTA: {f.name} cambio de modo antes del rechazo"
        )


def test_control_los_secretos_del_servicio_se_siguen_normalizando(tmp_path):
    r, ficheros, chown = _preparar(tmp_path, ["neo4j_worker_password", "neo4j_password"])
    assert r.returncode == 0, f"el gemelo legitimo se rechazo: {r.stderr}"
    assert len(chown.split("\n")) >= 2 and all(
        stat.S_IMODE(f.stat().st_mode) == 0o640 for f in ficheros
    ), "el control no normalizo los secretos legitimos: el rechazo de arriba no mediria nada"


def test_la_documentacion_no_manda_guardar_la_credencial_de_esquema_en_el_host():
    for ruta in (README, DOC_WRITER):
        texto = ruta.read_text(encoding="utf-8")
        assert "neo4j_esquema" not in texto, (
            f"{ruta.name} vuelve a nombrar un fichero de la credencial de esquema"
        )
        for linea in texto.splitlines():
            if "writer-schema ensure" in linea and "--neo4j-user" in linea:
                assert "<" not in linea.split("writer-schema ensure", 1)[1], (
                    f"{ruta.name}: el comando de ensure lee la credencial de un fichero: {linea}"
                )


# ===========================================================================
# N9 · la comprobacion corre en el paso 2c, ANTES de parar visor y worker
# ===========================================================================
def _arnes_2c():
    """El arnes REAL del paso 2c (`test_rc1_03_04_validar_antes_de_parar`)."""
    import sys  # noqa: PLC0415

    tests = str(Path(__file__).resolve().parent)
    if tests not in sys.path:
        sys.path.insert(0, tests)
    import test_rc1_03_04_validar_antes_de_parar as rc  # noqa: PLC0415

    return rc


@pytest.mark.parametrize("relativa", ["neo4j_esquema_password", "admin/clave"],
                         ids=["fichero", "directorio"])
def test_N9_credencial_prohibida_para_en_2c_con_servicios_vivos_y_estado_intacto(tmp_path, relativa):
    """Fichero prohibido en secrets/ -> STOP en 2c (texto REAL de deploy.sh), el
    proceso que hace de servicio sigue vivo con el MISMO PID y el estado no cambia."""
    rc = _arnes_2c()
    env, raiz = rc.plantilla_productiva_en(tmp_path, rc.URL)
    prohibido = tmp_path / "secrets" / relativa
    prohibido.parent.mkdir(parents=True, exist_ok=True)
    prohibido.write_text("abc\n")
    prohibido.chmod(0o600)
    servicio = subprocess.Popen(["sleep", "120"])
    try:
        pid = servicio.pid
        antes = rc._arbol(raiz)
        codigo, salida = rc._paso2c(env, raiz)
        assert codigo != 0 and "TRAMO_SUPERADO" not in salida, (
            f"N9: 2c NO PARA ante {relativa} en secrets/: {salida}"
        )
        assert str(prohibido) in salida, f"N9: el STOP de 2c no nombra el fichero: {salida}"
        assert "NADA se ha parado ni tocado" in salida, f"N9: el STOP no lo dice: {salida}"
        assert servicio.poll() is None and servicio.pid == pid, "N9: el servicio no sigue vivo"
        assert rc._arbol(raiz) == antes, "N9: 2c toco el estado"
        assert stat.S_IMODE(prohibido.stat().st_mode) == 0o600, "N9: 2c cambio el modo"
    finally:
        servicio.kill()
        servicio.wait()


def test_N9_control_sin_fichero_prohibido_2c_pasa(tmp_path):
    rc = _arnes_2c()
    env, raiz = rc.plantilla_productiva_en(tmp_path, rc.URL)
    codigo, salida = rc._paso2c(env, raiz)
    assert codigo == 0 and "TRAMO_SUPERADO" in salida, (
        f"el control de 2c no pasa: el rojo de arriba no mediria nada: {salida}"
    )


def test_N9_una_sola_lista_de_patrones_y_dos_barreras():
    """2c y 5b llaman a la MISMA funcion; los patrones viven en un solo sitio."""
    rc = _arnes_2c()
    lib = LIB_SH.read_text(encoding="utf-8")
    deploy = rc.DEPLOY_SH.read_text(encoding="utf-8")
    assert lib.count("*esquema*|*schema*|*admin*") == 1, "N9: la lista de patrones esta duplicada"
    assert "*esquema*" not in deploy, "N9: deploy.sh repite la lista de patrones"
    tramo_2c = rc._tramo(deploy, rc.MARCA_2C_INI, rc.MARCA_2C_FIN)
    assert 'credenciales_prohibidas_en_secretos "${S9K_CONFIG_ROOT}"' in tramo_2c, (
        "N9: 2c no llama a la comprobacion"
    )
    cuerpo = lib[lib.index("\npreparar_secretos_del_servicio() {"):]
    cuerpo = cuerpo[:cuerpo.index("\n}\n")]
    assert "credenciales_prohibidas_en_secretos" in cuerpo, "N9: 5b perdio la segunda barrera"
    assert deploy.index(rc.MARCA_2C_FIN) < deploy.index("parar_y_verificar_servicios ||"), (
        "N9: la comprobacion de 2c queda despues de parar"
    )
