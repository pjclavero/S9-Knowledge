# -*- coding: utf-8 -*-
"""Bóveda externa por rclone montada como el USUARIO DE SERVICIO, y aviso de SilverBullet.

QUÉ FIJA
--------
1. `deploy/scripts/boveda_montaje.py` convierte la unidad `rclone mount` del
   administrador en un drop-in que hace el MISMO montaje como el usuario de
   servicio: `User=`/`Group=` de la autoridad, la credencial en la ruta SECRET,
   `--cache-dir` del servicio, `--read-only` obligatorio, sin `--allow-other`,
   sin `NoNewPrivileges` y con `ExecStop=fusermount3 -u <punto>`. Una unidad que
   el contrato prohíbe (`--allow-other`, sin `--read-only`, prefijo `+`/`!`,
   otro punto, otro programa) NO se pasa al servicio.
2. `validar` rechaza un drop-in ya escrito que rompa cualquiera de esas reglas.
3. `lib.sh::verificar_boveda_por_efecto` mide POR EFECTO: montaje `ro`, el
   usuario de servicio lo lista y el proceso de la unidad corre como él.
4. `deploy.sh` monta en el paso 5c (con `|| die`) y `verify-deployment.sh` lo
   comprueba; las plantillas declaran lo necesario.
5. `lib.sh::avisar_restos_de_silverbullet` AVISA de restos y nunca bloquea ni
   borra.

TECHO: no ejerce systemd, FUSE ni root reales (los binarios del sistema se
sustituyen por falsos en el PATH); el montaje real va al laboratorio.
"""
from __future__ import annotations

import importlib.util
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
SCRIPTS = RAIZ / "deploy" / "scripts"
LIB_SH = SCRIPTS / "lib.sh"
DEPLOY_SH = SCRIPTS / "deploy.sh"
VERIFY_SH = SCRIPTS / "verify-deployment.sh"
SERVICE_STATE = RAIZ / "data-engine" / "app" / "knowledge_v3" / "service_state.py"
PLANTILLA_WORKER = RAIZ / "deploy" / "config" / "worker.env.example"
PLANTILLA_MONTAJE = RAIZ / "deploy" / "config" / "boveda-montaje.env.example"


def _cargar_boveda_montaje():
    spec = importlib.util.spec_from_file_location("boveda_montaje_bajo_prueba", SCRIPTS / "boveda_montaje.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


bm = _cargar_boveda_montaje()


def _cifra(clave: str) -> str:
    return subprocess.run([sys.executable, str(SERVICE_STATE), "get", clave],
                          capture_output=True, text=True, check=True).stdout.strip()


USUARIO = _cifra("service_user")
GRUPO = _cifra("service_group")
PUNTO = "/srv/boveda"
SECRETO = "/etc/s9-knowledge/secrets/rclone-boveda.conf"
CACHE = "/var/cache/s9-knowledge/rclone-boveda"
CONFIG_DE_ROOT = "/root/.config/rclone/rclone.conf"

UNIDAD = """\
[Unit]
Description=Montaje de la boveda (ejemplo generico)

[Service]
Type=notify
ExecStart=/usr/bin/rclone mount remoto:rol {punto} \\
    --config {config} --read-only \\
    --vfs-cache-mode full --cache-dir /var/cache/rclone
Restart=on-failure

[Install]
WantedBy=multi-user.target
"""


def _unidad(**cambios) -> str:
    texto = UNIDAD.format(punto=PUNTO, config=CONFIG_DE_ROOT)
    for viejo, nuevo in cambios.get("sustituir", []):
        assert viejo in texto, "DETECTOR ROTO: %r" % viejo
        texto = texto.replace(viejo, nuevo)
    return texto


def _generar(texto: str) -> str:
    return bm.generar(texto, usuario=USUARIO, grupo=GRUPO, config_secreto=SECRETO,
                      cache_dir=CACHE, punto=PUNTO)


def _exec_start(dropin: str) -> list:
    return bm.exec_start_de_la_unidad(dropin)


# ===========================================================================
# 1. El drop-in: el MISMO montaje, como el usuario de servicio
# ===========================================================================

def test_el_dropin_hace_el_mismo_montaje_como_el_usuario_de_servicio():
    try:
        dropin = _generar(_unidad())
    except bm.MontajeInvalido as exc:
        pytest.fail("MISMO_MONTAJE: la unidad legitima se rechazo: %s" % exc)
    assert bm.validar(dropin, usuario=USUARIO, grupo=GRUPO, punto=PUNTO) == [], "MISMO_MONTAJE: el drop-in no valida"
    assert bm._valores(dropin, "Service", "User") == [USUARIO], "MISMO_MONTAJE: User= no es el de la autoridad"
    assert bm._valores(dropin, "Service", "Group") == [GRUPO], "MISMO_MONTAJE: Group= no es el de la autoridad"
    args = _exec_start(dropin)
    assert args[:4] == ["/usr/bin/rclone", "mount", "remoto:rol", PUNTO], "MISMO_MONTAJE: otro montaje: %s" % args
    assert "--read-only" in args and "--vfs-cache-mode" in args, "MISMO_MONTAJE: se perdieron banderas: %s" % args
    assert args[args.index("--config") + 1] == SECRETO and args.count("--config") == 1, (
        "MISMO_MONTAJE: la credencial no es la copia SECRET: %s" % args)
    assert CONFIG_DE_ROOT not in dropin, "MISMO_MONTAJE: sigue apuntando al config de root"
    assert args[args.index("--cache-dir") + 1] == CACHE and args.count("--cache-dir") == 1, (
        "MISMO_MONTAJE: la cache no es la del servicio: %s" % args)
    assert "--allow-other" not in dropin, "MISMO_MONTAJE: --allow-other en el drop-in"
    nnp = bm._valores(dropin, "Service", "NoNewPrivileges")
    assert nnp == ["no"], "MISMO_MONTAJE: NoNewPrivileges impide fusermount3: %s" % nnp
    assert bm._valores(dropin, "Service", "ExecStop") == ["/usr/bin/fusermount3 -u %s" % PUNTO], (
        "MISMO_MONTAJE: falta ExecStop=fusermount3 -u")


@pytest.mark.parametrize("sustituir,codigo", [
    ([("--read-only", "--read-only --allow-other")], "ALLOW_OTHER_PROHIBIDO"),
    ([("--read-only", "--read-only --allow-other=true")], "ALLOW_OTHER_PROHIBIDO"),
    ([("--read-only", "--read-only --allow-root")], "ALLOW_OTHER_PROHIBIDO"),
    ([("--read-only ", "")], "SIN_READ_ONLY"),
    ([("--read-only", "--read-only=false")], "SIN_READ_ONLY"),
    ([("ExecStart=/usr/bin/rclone", "ExecStart=+/usr/bin/rclone")], "EXECSTART_PRIVILEGIADO"),
    ([("remoto:rol /srv/boveda", "remoto:rol /srv/otra")], "PUNTO_DISTINTO"),
    ([("/usr/bin/rclone mount", "/usr/bin/sshfs mount")], "NO_ES_RCLONE_MOUNT"),
], ids=["allow-other", "allow-other-igual", "allow-root", "sin-read-only", "read-only-false",
        "prefijo-mas", "otro-punto", "otro-programa"])
def test_una_unidad_que_el_contrato_prohibe_no_se_pasa_al_servicio(sustituir, codigo):
    try:
        _generar(_unidad(sustituir=sustituir))
        obtenido = None
    except bm.MontajeInvalido as exc:
        obtenido = str(exc)
    assert obtenido is not None and obtenido.startswith(codigo), (
        "PASADA AL SERVICIO: se esperaba %s y se obtuvo %r" % (codigo, obtenido))


def test_dos_execstart_efectivos_no_se_adivinan():
    texto = _unidad().replace("Restart=on-failure", "ExecStart=/usr/bin/true\nRestart=on-failure")
    try:
        _generar(texto)
        obtenido = None
    except bm.MontajeInvalido as exc:
        obtenido = str(exc)
    assert obtenido and obtenido.startswith("EXECSTART_NO_UNICO"), "PASADA AL SERVICIO: %r" % obtenido


# ===========================================================================
# 2. validar: un drop-in escrito a mano (o corrompido) no pasa
# ===========================================================================

@pytest.mark.parametrize("viejo,nuevo,codigo", [
    ("User=%s\n", "User=root\n", "USER_DISTINTO"),
    ("Group=%s\n", "Group=root\n", "GROUP_DISTINTO"),
    ("NoNewPrivileges=no\n", "NoNewPrivileges=yes\n", "NO_NEW_PRIVILEGES"),
    ("--read-only", "--read-only --allow-other", "ALLOW_OTHER_PROHIBIDO"),
    ("--read-only ", "", "SIN_READ_ONLY"),
    ("ExecStop=/usr/bin/fusermount3", "ExecStop=/usr/bin/true", "SIN_EXECSTOP"),
], ids=["user", "group", "nnp", "allow-other", "sin-read-only", "sin-execstop"])
def test_validar_rechaza_un_dropin_que_rompe_el_contrato(viejo, nuevo, codigo):
    dropin = _generar(_unidad())
    if "%s" in viejo:
        viejo = viejo % (USUARIO if viejo.startswith("User") else GRUPO)
    assert dropin.count(viejo) == 1, "DETECTOR ROTO: %r" % viejo
    malo = dropin.replace(viejo, nuevo)
    violaciones = bm.validar(malo, usuario=USUARIO, grupo=GRUPO, punto=PUNTO)
    assert any(v.startswith(codigo) for v in violaciones), "DROPIN_MALO_ACEPTADO: %s -> %s" % (codigo, violaciones)


def test_la_cli_validar_da_rc_1_con_la_causa(tmp_path):
    f = tmp_path / "dropin.conf"
    f.write_text(_generar(_unidad()).replace("User=%s\n" % USUARIO, "User=root\n"), encoding="utf-8")
    r = subprocess.run([sys.executable, str(SCRIPTS / "boveda_montaje.py"), "validar", "--dropin", str(f),
                        "--usuario", USUARIO, "--grupo", GRUPO, "--punto", PUNTO],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "USER_DISTINTO" in r.stderr, "DROPIN_MALO_ACEPTADO: %s" % r.stderr


# ===========================================================================
# 3. verificar_boveda_por_efecto (lib.sh), con binarios falsos
# ===========================================================================

def _falso(directorio: Path, nombre: str, cuerpo: str) -> None:
    f = directorio / nombre
    f.write_text("#!/usr/bin/env bash\n" + cuerpo + "\n", encoding="utf-8")
    f.chmod(f.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _bash_con_falsos(tmp_path: Path, orden: str, falsos: dict, entorno: dict):
    binarios = tmp_path / "bin"
    binarios.mkdir(exist_ok=True)
    for nombre, cuerpo in falsos.items():
        _falso(binarios, nombre, cuerpo)
    env = {k: v for k, v in os.environ.items() if not k.startswith("S9K_")}
    env.update(entorno)
    env["PATH"] = "%s:%s" % (binarios, os.environ.get("PATH", ""))
    return subprocess.run(["bash", "-c", "source %s\n%s" % (shlex.quote(str(LIB_SH)), orden)],
                          capture_output=True, text=True, env=env)


_FALSOS_MONTAJE = {
    "findmnt": 'printf "%s\\n" "${FAKE_OPTS}"',
    "runuser": 'exit "${FAKE_RUNUSER_RC}"',
    "systemctl": 'printf "%s\\n" "${FAKE_PID}"',
    "id": 'printf "%s\\n" "${FAKE_UID}"',
}


def _verificar(tmp_path, *, opciones="ro,nosuid,nodev,relatime,user_id=1,group_id=1",
               runuser_rc=0, uid=None):
    entorno = {"FAKE_OPTS": opciones, "FAKE_RUNUSER_RC": str(runuser_rc),
               "FAKE_PID": str(os.getpid()), "FAKE_UID": str(os.getuid() if uid is None else uid)}
    return _bash_con_falsos(tmp_path, "verificar_boveda_por_efecto %s rclone-boveda.service" % PUNTO,
                            _FALSOS_MONTAJE, entorno)


def test_la_verificacion_por_efecto_pasa_con_montaje_ro_legible_y_del_servicio(tmp_path):
    r = _verificar(tmp_path)
    assert r.returncode == 0, "BOVEDA_CONTROL: el caso legitimo no pasa: %s" % r.stderr


@pytest.mark.parametrize("caso,codigo", [
    ({"opciones": "rw,nosuid,nodev"}, "BOVEDA_NO_ES_RO"),
    ({"opciones": "rw,nosuid,noatime"}, "BOVEDA_NO_ES_RO"),
    ({"opciones": ""}, "BOVEDA_NO_MONTADA"),
    ({"runuser_rc": 1}, "BOVEDA_ILEGIBLE"),
    ({"uid": os.getuid() + 1}, "BOVEDA_COMO_OTRO_USUARIO"),
], ids=["rw", "rw-sin-ro", "sin-montar", "ilegible", "otro-usuario"])
def test_la_verificacion_por_efecto_falla_con_su_causa(tmp_path, caso, codigo):
    r = _verificar(tmp_path, **caso)
    assert r.returncode != 0 and codigo in r.stderr, (
        "BOVEDA_MAL_VERIFICADA: se esperaba %s (rc=%s): %s" % (codigo, r.returncode, r.stderr))


# ===========================================================================
# 4. deploy.sh, verify-deployment.sh y plantillas
# ===========================================================================

def _cuerpo_bash(texto: str, funcion: str) -> str:
    i = texto.index("\n%s() {\n" % funcion)
    return texto[i:texto.index("\n}\n", i)]


def test_deploy_monta_la_boveda_en_el_paso_5c_y_para_si_falla():
    t = DEPLOY_SH.read_text(encoding="utf-8")
    a, b = t.index("# Paso 5c: "), t.index("# --- fin del paso 5c ---")
    assert t.index("# --- fin del paso 5b ---") < a < b < t.index("# Paso 6: validar viewer.env"), "PASO_5C fuera de sitio"
    lineas = [l for l in t[a:b].splitlines() if not l.lstrip().startswith("#")]
    tramo = "\n".join(lineas)
    assert "montar_boveda_como_servicio " in tramo and "|| die" in tramo, "PASO_5C sin || die: %s" % tramo
    assert '"${DRY_RUN}"' in tramo, "PASO_5C ignora el dry-run"


def test_el_montaje_pide_la_identidad_a_la_autoridad():
    cuerpo = _cuerpo_bash(LIB_SH.read_text(encoding="utf-8"), "montar_boveda_como_servicio")
    assert 'user="$(servicio_cifra service_user)"' in cuerpo, "IDENTIDAD_REPETIDA"
    assert 'grupo="$(servicio_cifra service_group)"' in cuerpo, "IDENTIDAD_REPETIDA"
    assert '--usuario "${user}" --grupo "${grupo}"' in cuerpo, "IDENTIDAD_REPETIDA"
    assert "allow-other" not in cuerpo, "ALLOW_OTHER en el montaje"


def test_verify_deployment_comprueba_la_boveda_por_efecto():
    t = VERIFY_SH.read_text(encoding="utf-8")
    i = t.index('_VERIFY_PHASE="check-boveda"')
    tramo = t[i:t.index("# Resumen final", i)]
    assert "verificar_boveda_por_efecto " in tramo and "mark_failed" in tramo, "VERIFY_SIN_BOVEDA"


def test_las_plantillas_declaran_la_raiz_y_el_montaje():
    worker = PLANTILLA_WORKER.read_text(encoding="utf-8").splitlines()
    assert any(l.startswith("#S9K_VAULT_ROOT=") or l.startswith("S9K_VAULT_ROOT=") for l in worker), (
        "worker.env.example no declara S9K_VAULT_ROOT")
    montaje = [l for l in PLANTILLA_MONTAJE.read_text(encoding="utf-8").splitlines()
               if l.strip() and not l.lstrip().startswith("#")]
    claves = {l.split("=", 1)[0] for l in montaje}
    assert claves == {"S9K_VAULT_MOUNT_UNIT", "S9K_VAULT_RCLONE_CONFIG_SRC", "S9K_VAULT_ROOT",
                      "S9K_VAULT_CACHE_DIR"}, claves
    assert not [l for l in montaje if "allow-other" in l]


# ===========================================================================
# 5. SilverBullet: solo aviso
# ===========================================================================

def _avisar(tmp_path, docker: str, systemctl: str):
    return _bash_con_falsos(tmp_path, "avisar_restos_de_silverbullet; echo rc=$?",
                            {"docker": docker, "systemctl": systemctl}, {})


def test_los_restos_de_silverbullet_se_avisan_sin_bloquear(tmp_path):
    r = _avisar(tmp_path,
                'printf "neo4j-knowledge\\nsilverbullet-rol\\n"',
                'printf "silverbullet-rol.service enabled enabled\\nssh.service enabled enabled\\n"')
    assert "rc=0" in r.stdout, "SILVERBULLET_BLOQUEA: %s" % r.stderr
    assert "contenedor silverbullet-rol" in r.stderr and "unidad silverbullet-rol.service" in r.stderr, (
        "SILVERBULLET_SIN_AVISO: %s" % r.stderr)
    assert "neo4j" not in r.stderr and "ssh.service" not in r.stderr, r.stderr
    assert r.stderr.count("unidad silverbullet-rol.service") == 1, r.stderr


@pytest.mark.parametrize("docker", ['printf "neo4j-knowledge\\n"', "exit 1"], ids=["sin-restos", "docker-falla"])
def test_sin_restos_de_silverbullet_no_hay_aviso(tmp_path, docker):
    r = _avisar(tmp_path, docker, 'printf "ssh.service enabled enabled\\n"')
    assert "rc=0" in r.stdout and "SilverBullet" not in r.stderr, r.stderr


def test_el_aviso_de_silverbullet_no_para_ni_borra_nada():
    cuerpo = _cuerpo_bash(LIB_SH.read_text(encoding="utf-8"), "avisar_restos_de_silverbullet")
    for prohibido in ("rm ", " stop", " kill", "prune", " disable", " mask", "return 1", "die "):
        assert prohibido not in cuerpo, "SILVERBULLET_DESTRUCTIVO: %r" % prohibido
    t = DEPLOY_SH.read_text(encoding="utf-8")
    llamada = [l for l in t.splitlines() if l.strip().startswith("avisar_restos_de_silverbullet")]
    assert llamada == ["avisar_restos_de_silverbullet"], "SILVERBULLET_BLOQUEA: %s" % llamada
    assert t.index("avisar_restos_de_silverbullet") < t.index("# Paso 3b "), "el aviso va antes de parar nada"
