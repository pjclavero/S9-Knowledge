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
6. Un REDESPLIEGUE sobre la bóveda que ya monta el usuario de servicio (FUSE sin
   allow_other: root recibe EACCES en el punto) da PROCEED en 2e y 5c: lo que
   debe verse como el servicio se mira como él, «montado» sale de la tabla de
   montajes y root solo toca el directorio subyacente tras desmontar.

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


def _sin_comentarios(tramo: str) -> str:
    return "\n".join(l for l in tramo.splitlines() if not l.lstrip().startswith("#"))


def test_deploy_monta_la_boveda_en_el_paso_5c_y_para_si_falla():
    t = DEPLOY_SH.read_text(encoding="utf-8")
    a, b = t.index("# Paso 5c: "), t.index("# --- fin del paso 5c ---")
    assert t.index("# --- fin del paso 5b ---") < a < b < t.index("# Paso 6: validar viewer.env"), "PASO_5C fuera de sitio"
    tramo = _sin_comentarios(t[a:b])
    assert "if ! montar_boveda_como_servicio " in tramo and "    die " in tramo, "PASO_5C sin die: %s" % tramo


def test_si_5c_falla_visor_y_worker_vuelven_a_la_release_anterior_antes_del_die():
    t = DEPLOY_SH.read_text(encoding="utf-8")
    tramo = _sin_comentarios(t[t.index("# Paso 5c: "):t.index("# --- fin del paso 5c ---")])
    assert "reanudar_servicios_tras_fallo_de_boveda " in tramo, "SIN_REANUDAR: 5c no rearranca visor y worker"
    assert tramo.index("reanudar_servicios_tras_fallo_de_boveda ") < tramo.index("    die "), "SIN_REANUDAR: despues del die"
    llamada = tramo[tramo.index("reanudar_servicios_tras_fallo_de_boveda "):].splitlines()[0]
    assert '"${VIEWER_UNIT_NAME}"' in llamada and '"${WORKER_UNIT_NAME}"' in llamada, "SIN_REANUDAR: %s" % llamada


def test_la_validacion_previa_va_antes_de_parar_nada_y_para_con_die():
    t = DEPLOY_SH.read_text(encoding="utf-8")
    a, b = t.index("# Paso 2e: "), t.index("# --- fin del paso 2e ---")
    tramo = _sin_comentarios(t[a:b])
    assert "validar_boveda_antes_de_parar " in tramo and "|| die" in tramo, (
        "VALIDACION_PREVIA_SALTADA: 2e no valida o no para: %s" % tramo)
    llamada = tramo[tramo.index("validar_boveda_antes_de_parar "):].splitlines()[0]
    assert llamada.rstrip(" \\").endswith(" 0"), "VALIDACION_PREVIA_SALTADA: 2e en modo prueba: %s" % llamada
    assert b < t.index("# Paso 3b "), "VALIDACION_PREVIA_SALTADA: 2e despues de parar visor y worker"
    primera_parada = min(i for i in (t.find("parar_y_verificar_servicios "), t.find("systemctl stop")) if i >= 0)
    assert b < primera_parada, "VALIDACION_PREVIA_SALTADA: algo se para antes de 2e"


def test_el_dry_run_ejecuta_5c_en_modo_generar_y_validar():
    t = DEPLOY_SH.read_text(encoding="utf-8")
    a = t.index('if [ "${DRY_RUN}" -eq 1 ]; then\n    log "--- PLAN')
    b = t.index("    exit 0\nfi", a)
    tramo = _sin_comentarios(t[a:b])
    llamadas = [l for l in tramo.splitlines() if "validar_boveda_antes_de_parar " in l]
    assert llamadas and llamadas[0].rstrip().endswith(" 1; then"), "DRY_RUN_SIN_5C: %s" % llamadas
    assert "montar_boveda_como_servicio" not in tramo, "el dry-run no puede aplicar 5c"


def test_el_montaje_pide_la_identidad_a_la_autoridad():
    lib = LIB_SH.read_text(encoding="utf-8")
    leer = _cuerpo_bash(lib, "_boveda_leer")
    assert 'BOVEDA_USER="$(servicio_cifra service_user)"' in leer, "IDENTIDAD_REPETIDA"
    assert 'BOVEDA_GRUPO="$(servicio_cifra service_group)"' in leer, "IDENTIDAD_REPETIDA"
    generar = _cuerpo_bash(lib, "_boveda_generar")
    assert '--usuario "${BOVEDA_USER}" --grupo "${BOVEDA_GRUPO}"' in generar, "IDENTIDAD_REPETIDA"
    for funcion in ("_boveda_leer", "_boveda_generar", "_boveda_aplicar", "montar_boveda_como_servicio",
                    "validar_boveda_antes_de_parar"):
        assert "allow-other" not in _cuerpo_bash(lib, funcion), "ALLOW_OTHER en %s" % funcion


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


# ===========================================================================
# 6. Rutas del administrador: --log-file se retira; lo desconocido FALLA CERRADO
#    (medido en el host: `--log-file` root:root 0640 hacía morir a rclone como el
#    servicio, «Failed to open log file: permission denied»)
# ===========================================================================

@pytest.mark.parametrize("forma", ["--log-file /var/log/rclone-boveda.log", "--log-file=/var/log/rclone-boveda.log"],
                         ids=["separado", "con-igual"])
def test_el_log_file_de_root_no_pasa_al_servicio(forma):
    texto = _unidad(sustituir=[("--read-only", "--read-only " + forma)])
    try:
        dropin = _generar(texto)
    except bm.MontajeInvalido as exc:
        pytest.fail("LOG_FILE_CONSERVADO: la unidad con --log-file no se pudo pasar al servicio: %s" % exc)
    args = _exec_start(dropin)
    assert not [a for a in args if a.partition("=")[0] == "--log-file"], "LOG_FILE_CONSERVADO: %s" % args
    assert "/var/log/rclone-boveda.log" not in dropin, "LOG_FILE_CONSERVADO: la ruta de root sigue en el drop-in"
    assert bm.validar(dropin, usuario=USUARIO, grupo=GRUPO, punto=PUNTO) == [], "LOG_FILE_CONSERVADO"


def test_validar_rechaza_un_dropin_con_log_file():
    dropin = _generar(_unidad()).replace("--read-only", "--read-only --log-file /var/log/x.log")
    violaciones = bm.validar(dropin, usuario=USUARIO, grupo=GRUPO, punto=PUNTO)
    assert any(v.startswith("LOG_FILE_AJENO") for v in violaciones), "DROPIN_MALO_ACEPTADO: %s" % violaciones


@pytest.mark.parametrize("extra", [
    "--password-command 'cat /root/clave'", "--rc", "--rc-addr localhost:5572", "--rc-files /srv/web",
    "--temp-dir /root/tmp", "--bandera-nueva /root/algo", "--bandera-nueva=/root/algo", "--otra ~/algo",
], ids=["password-command", "rc", "rc-addr", "rc-files", "temp-dir", "ruta-separada", "ruta-con-igual", "virgulilla"])
def test_una_bandera_de_ruta_desconocida_falla_cerrado(extra):
    try:
        _generar(_unidad(sustituir=[("--read-only", "--read-only " + extra)]))
        obtenido = None
    except bm.MontajeInvalido as exc:
        obtenido = str(exc)
    assert obtenido is not None and obtenido.startswith("BANDERA_DE_RUTA_NO_SOPORTADA"), (
        "PASADA AL SERVICIO: %r -> %r" % (extra, obtenido))


def test_las_banderas_sin_ruta_se_conservan():
    args = _exec_start(_generar(_unidad(sustituir=[("--read-only", "--read-only --vfs-cache-max-age 1h --dir-cache-time 5m")])))
    assert "--vfs-cache-max-age" in args and "1h" in args and "--dir-cache-time" in args, args


def test_datos_de_ejecucion_son_el_binario_y_el_remoto_de_la_unidad():
    assert bm.datos_de_ejecucion(_unidad(), punto=PUNTO) == ("/usr/bin/rclone", "remoto:")


# ===========================================================================
# 7. Validación previa (paso 2e y dry-run), POR EFECTO y sin parar nada
# ===========================================================================

RCLONE_FALSO = """\
printf '%s\\n' "$*" >> "${FAKE_RCLONE_LOG}"
case "$1" in
    version) exit "${FAKE_VERSION_RC:-0}" ;;
    lsd) exit "${FAKE_LSD_RC:-0}" ;;
esac
exit 3
"""


class _Banco:
    """Un host de mentira en tmp_path: unidad, credencial, punto, FUSE y binarios falsos."""

    def __init__(self, tmp: Path, *, unidad_extra: str = ""):
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        _falso(self.bin, "rclone", RCLONE_FALSO)
        _falso(self.bin, "fusermount3", "exit 0")
        (self.bin / "fusermount3").chmod(0o4755)
        self.setuid = bool((self.bin / "fusermount3").stat().st_mode & stat.S_ISUID)
        self.cfg = tmp / "etc"
        self.cfg.mkdir()
        self.origen = tmp / "rclone-del-administrador.conf"
        self.origen.write_text("[remoto]\ntype = webdav\n", encoding="utf-8")
        self.punto = tmp / "boveda"
        self.punto.mkdir()
        self.fuse = tmp / "fuse"
        self.fuse.write_text("", encoding="utf-8")
        self.systemd = tmp / "systemd"
        self.systemd.mkdir()
        self.montado = tmp / "MONTADO"
        self.registro = tmp / "systemctl.log"
        self.registro.write_text("", encoding="utf-8")
        self.rclone_log = tmp / "rclone.log"
        self.rclone_log.write_text("", encoding="utf-8")
        self.unidad = tmp / "rclone-boveda.service"
        self.unidad.write_text(
            "[Service]\nExecStart=%s mount remoto:rol %s --config /root/rclone.conf --read-only "
            "--log-file /var/log/rclone-boveda.log --vfs-cache-mode full %s\n"
            % (self.bin / "rclone", self.punto, unidad_extra), encoding="utf-8")
        self.decl = tmp / "boveda-montaje.env"
        self.decl.write_text(
            "S9K_VAULT_MOUNT_UNIT=rclone-boveda.service\nS9K_VAULT_RCLONE_CONFIG_SRC=%s\n"
            "S9K_VAULT_ROOT=%s\nS9K_VAULT_CACHE_DIR=%s\n" % (self.origen, self.punto, tmp / "cache"),
            encoding="utf-8")
        self.dropin = self.systemd / "rclone-boveda.service.d" / "s9-knowledge-usuario-de-servicio.conf"
        # FUSE del usuario de servicio (sin allow_other): con la MARCA puesta, montar
        # deja el punto como un enlace a VISTA, que solo existe mientras corre una
        # orden como el servicio (runuser); el resto del tiempo esta en OCULTA. Asi,
        # como root el punto no es un directorio y `stat` falla (lo que da EACCES en
        # el host) y como el servicio es un directorio con los juegos.
        self.marca_fuse = tmp / "FUSE_DEL_SERVICIO"
        self.vista = tmp / "vista-del-servicio"
        self.oculta = tmp / "vista-del-servicio.oculta"

    def fuse_del_servicio(self) -> None:
        """El estado que deja 5c: la bóveda ya montada por el usuario de servicio."""
        self.marca_fuse.touch()
        (self.oculta / "juego-1").mkdir(parents=True)
        self.punto.rmdir()
        self.punto.symlink_to(self.vista)
        self.montado.touch()

    def correr(self, orden: str, entorno: dict | None = None):
        q = shlex.quote
        prologo = "\n".join([
            "source %s" % q(str(LIB_SH)),
            "BOVEDA_SYSTEMD_DIR=%s" % q(str(self.systemd)),
            "BOVEDA_DISPOSITIVO_FUSE=%s" % q(str(self.fuse)),
            # systemd, FUSE y la identidad, de mentira; lo demas (install, stat, cmp,
            # python3, timeout y el rclone falso) es real.
            'systemctl() { printf "%%s\\n" "$*" >> %s;' % q(str(self.registro)),
            '  case "$1 ${3:-}" in',
            '    "show FragmentPath") printf "%%s\\n" %s ;;' % q(str(self.unidad)),
            '    "show MainPID") printf "%s\\n" "${FAKE_PID}" ;;',
            "  esac",
            '  case "$1" in',
            "    start) touch %s;" % q(str(self.montado)),
            "      if [ -e %s ] && [ ! -L %s ]; then rmdir %s && ln -s %s %s; fi" % (
                q(str(self.marca_fuse)), q(str(self.punto)), q(str(self.punto)), q(str(self.vista)),
                q(str(self.punto))),
            '      return "${FAKE_START_RC:-0}" ;;',
            "    stop) rm -f %s;" % q(str(self.montado)),
            "      if [ -L %s ]; then rm -f %s && mkdir %s; fi ;;" % (
                q(str(self.punto)), q(str(self.punto)), q(str(self.punto))),
            "  esac; return 0; }",
            # Como root: `mountpoint` hace stat del punto (falla con el FUSE del
            # servicio); la tabla de montajes (findmnt) no lo toca.
            "mountpoint() { [ -d %s ] && [ -e %s ]; }" % (q(str(self.punto)), q(str(self.montado))),
            'findmnt() { [ -e %s ] || return 1; printf "%%s\\n" "${FAKE_OPTS:-ro,nosuid}"; }'
            % q(str(self.montado)),
            'id() { printf "%s\\n" "${FAKE_UID}"; }',
            'runuser() { while [ "$1" != "--" ]; do shift; done; shift;',
            '  if [ "$1" = test ] && [ -n "${FAKE_NIEGA:-}" ]; then',
            '    for a in "$@"; do case "$a" in *"${FAKE_NIEGA}") return 1 ;; esac; done; fi',
            # El servicio ve su FUSE: VISTA existe solo mientras corre su orden.
            '  local rc=0; if [ -d %s ]; then mv %s %s; fi' % (q(str(self.oculta)), q(str(self.oculta)),
                                                                q(str(self.vista))),
            '  "$@" || rc=$?',
            '  if [ -d %s ]; then mv %s %s; fi; return "${rc}"; }' % (q(str(self.vista)), q(str(self.vista)),
                                                                      q(str(self.oculta))),
            'chown() { printf "chown %s\\n" "$*" >> %s; }' % ("%s", q(str(self.registro))),
            "chgrp() { :; }",
            "sleep() { :; }",
        ])
        env = {k: v for k, v in os.environ.items() if not k.startswith("S9K_")}
        env.update({"PATH": "%s:%s" % (self.bin, os.environ.get("PATH", "")),
                    "FAKE_RCLONE_LOG": str(self.rclone_log), "FAKE_PID": str(os.getpid()),
                    "FAKE_UID": str(os.getuid())})
        env.update(entorno or {})
        return subprocess.run(["bash", "-c", prologo + "\n" + orden + " && echo rc=0 || echo rc=$?"],
                              capture_output=True, text=True, env=env)

    def validar(self, dry: int = 1, entorno: dict | None = None):
        return self.correr("validar_boveda_antes_de_parar %s %s %d" % (self.decl, self.cfg, dry), entorno)

    def montar(self, entorno: dict | None = None):
        return self.correr("montar_boveda_como_servicio %s %s" % (self.decl, self.cfg), entorno)


def _exigir_setuid(banco: _Banco):
    if not banco.setuid:
        # Sin skip: un modulo critico no puede saltarse pruebas. Si el temporal no
        # conserva el setuid, se dice aqui, no se oculta.
        pytest.fail("BANCO: el sistema de ficheros temporal no conserva el bit setuid del fusermount3 falso")


def test_la_validacion_previa_da_PROCEED_con_la_unidad_del_host_y_no_escribe_nada(tmp_path):
    banco = _Banco(tmp_path)
    _exigir_setuid(banco)
    r = banco.validar()
    assert "rc=0" in r.stdout and "5c BÓVEDA: PROCEED" in r.stdout, "VALIDACION_PREVIA: %s %s" % (r.stdout, r.stderr)
    assert not (banco.cfg / "secrets").exists(), "VALIDACION_PREVIA: el dry-run escribio la credencial"
    assert not (tmp_path / "cache").exists(), "VALIDACION_PREVIA: el dry-run creo la cache"
    assert banco.registro.read_text(encoding="utf-8").count("stop") == 0, "VALIDACION_PREVIA: paro algo"
    llamadas = banco.rclone_log.read_text(encoding="utf-8").splitlines()
    assert llamadas[0] == "version", llamadas
    lsd = llamadas[1].split()
    assert lsd[:2] == ["lsd", "remoto:"] and "--max-depth" in lsd, "VALIDACION_PREVIA: %s" % lsd
    assert lsd[lsd.index("--config") + 1] != str(banco.origen), "VALIDACION_PREVIA: probo la credencial de root"
    assert "webdav" not in llamadas[1], "SECRETO EN ARGV"
    assert "--log-file" not in llamadas[1], "LOG_FILE_CONSERVADO"


@pytest.mark.parametrize("entorno,codigo", [
    ({"FAKE_LSD_RC": "1"}, "REMOTO_INACCESIBLE"),
    ({"FAKE_VERSION_RC": "126"}, "RCLONE_NO_EJECUTA"),
    ({"FAKE_NIEGA": "rclone-boveda.conf"}, "CONFIG_ILEGIBLE"),
    ({"FAKE_NIEGA": "/cache"}, "CACHE_NO_ESCRIBIBLE"),
    ({"FAKE_NIEGA": "/fuse"}, "SIN_FUSE"),
], ids=["lsd-falla", "rclone-no-ejecuta", "config-ilegible", "cache-no-escribible", "sin-fuse"])
def test_la_validacion_previa_da_BLOCK_con_su_causa_y_no_para_nada(tmp_path, entorno, codigo):
    banco = _Banco(tmp_path)
    _exigir_setuid(banco)
    r = banco.validar(entorno=entorno)
    assert "rc=1" in r.stdout and codigo in r.stderr and "5c BÓVEDA: BLOCK" in r.stderr, (
        "VALIDACION_PREVIA: se esperaba BLOCK %s: %s %s" % (codigo, r.stdout, r.stderr))
    assert "stop" not in banco.registro.read_text(encoding="utf-8"), "VALIDACION_PREVIA: paro algo"


def test_la_validacion_previa_bloquea_una_bandera_de_ruta_desconocida(tmp_path):
    banco = _Banco(tmp_path, unidad_extra="--temp-dir /root/tmp")
    r = banco.validar()
    assert "rc=1" in r.stdout and "BANDERA_DE_RUTA_NO_SOPORTADA" in r.stderr, "VALIDACION_PREVIA: %s" % r.stderr


def test_la_validacion_previa_bloquea_un_fusermount_sin_setuid(tmp_path):
    banco = _Banco(tmp_path)
    (banco.bin / "fusermount3").chmod(0o755)
    r = banco.validar()
    assert "rc=1" in r.stdout and "FUSERMOUNT_SIN_SETUID" in r.stderr, "VALIDACION_PREVIA: %s" % r.stderr


def test_sin_declaracion_la_validacion_previa_no_toca_nada(tmp_path):
    banco = _Banco(tmp_path)
    banco.decl.unlink()
    r = banco.validar(dry=0)
    assert "rc=0" in r.stdout and "PROCEED" in r.stdout and banco.registro.read_text(encoding="utf-8") == ""


# ===========================================================================
# 8. Aplicación (paso 5c): si falla, VUELTA ATRÁS
# ===========================================================================

def _llamadas(banco: _Banco) -> list:
    return [l for l in banco.registro.read_text(encoding="utf-8").splitlines() if not l.startswith("show ")]


def test_5c_monta_como_el_servicio_si_todo_va_bien(tmp_path):
    banco = _Banco(tmp_path)
    banco.montado.touch()
    r = banco.montar()
    assert "rc=0" in r.stdout, "APLICACION: %s %s" % (r.stdout, r.stderr)
    texto = banco.dropin.read_text(encoding="utf-8")
    assert "User=%s" % USUARIO in texto and "--log-file" not in texto, texto
    assert _llamadas(banco) == ["stop rclone-boveda.service", "chown %s:%s %s" % (USUARIO, GRUPO, banco.punto),
                                "daemon-reload", "start rclone-boveda.service"], _llamadas(banco)


@pytest.mark.parametrize("previo", [None, "# drop-in anterior del despliegue previo\n[Service]\n"],
                         ids=["sin-dropin-previo", "con-dropin-previo"])
@pytest.mark.parametrize("fallo", [{"FAKE_OPTS": "rw,nosuid"}, {"FAKE_START_RC": "1"}],
                         ids=["montaje-rw", "rclone-no-arranca"])
def test_si_5c_falla_aplicando_la_unidad_vuelve_a_como_estaba(tmp_path, previo, fallo):
    banco = _Banco(tmp_path)
    banco.montado.touch()
    if previo is not None:
        banco.dropin.parent.mkdir(parents=True)
        banco.dropin.write_text(previo, encoding="utf-8")
    dueno = "%d:%d" % (banco.punto.stat().st_uid, banco.punto.stat().st_gid)
    r = banco.montar(entorno=fallo)
    assert "rc=1" in r.stdout, "SIN_VUELTA_ATRAS: 5c no fallo: %s" % r.stdout
    assert "VUELTA ATRÁS" in r.stderr, "SIN_VUELTA_ATRAS: %s" % r.stderr
    if previo is None:
        assert not banco.dropin.exists(), "SIN_VUELTA_ATRAS: el drop-in nuevo se quedo instalado"
    else:
        assert banco.dropin.read_text(encoding="utf-8") == previo, "SIN_VUELTA_ATRAS: no se restauro el drop-in"
    llamadas = _llamadas(banco)
    assert llamadas[-3:] == ["chown %s %s" % (dueno, banco.punto), "daemon-reload", "start rclone-boveda.service"], (
        "SIN_VUELTA_ATRAS: la unidad no se devolvio a como estaba: %s" % llamadas)
    assert llamadas.count("daemon-reload") == 2, "SIN_VUELTA_ATRAS: %s" % llamadas


def test_reanudar_rearranca_visor_y_worker_si_hay_release_anterior(tmp_path):
    banco = _Banco(tmp_path)
    raiz = tmp_path / "opt"
    raiz.mkdir()
    (raiz / "current").symlink_to(tmp_path)
    r = banco.correr("reanudar_servicios_tras_fallo_de_boveda visor.service worker.service",
                     {"S9K_ROOT": str(raiz)})
    assert "rc=0" in r.stdout
    assert _llamadas(banco) == ["start visor.service", "start worker.service"], "SIN_REANUDAR: %s" % _llamadas(banco)
    (raiz / "current").unlink()
    banco.registro.write_text("", encoding="utf-8")
    r = banco.correr("reanudar_servicios_tras_fallo_de_boveda visor.service worker.service",
                     {"S9K_ROOT": str(raiz)})
    assert "rc=0" in r.stdout and _llamadas(banco) == [], "instalacion nueva: no hay release a la que volver"


# ===========================================================================
# 9. Redespliegue sobre la bóveda que YA monta el usuario de servicio
# ===========================================================================
# Medido en producción: tras el primer 5c, rclone corre como el servicio y sin
# allow_other; como root, `stat` del punto da EACCES y `[ -d ]` es falso. El
# instalador daba «5c BÓVEDA: BLOCK ... PUNTO_AUSENTE» y no podía redesplegar
# sobre lo que él mismo deja. El banco reproduce esa asimetría (_Banco.fuse_del_servicio).

def _banco_con_fuse_del_servicio(tmp_path: Path) -> _Banco:
    banco = _Banco(tmp_path)
    banco.fuse_del_servicio()
    # Sin esto el testigo no probaría nada: como root el punto NO es un directorio
    # ni un montaje visible por stat, y como el servicio sí, con los juegos dentro.
    # (`stat -L`: el punto del banco es un enlace y el stat sin -L lo resolvería
    # con lstat; el EACCES del host lo modela seguir el enlace.)
    q = shlex.quote
    p = q(str(banco.punto))
    r = banco.correr("[ ! -d %s ] && ! stat -L %s >/dev/null 2>&1 && ! mountpoint -q %s"
                     " && runuser -u s -- test -d %s && runuser -u s -- ls %s" % (p, p, p, p, p))
    assert "rc=0" in r.stdout and "juego-1" in r.stdout, "BANCO: no reproduce el FUSE del servicio: %s %s" % (
        r.stdout, r.stderr)
    return banco


def test_el_redespliegue_sobre_la_boveda_montada_por_el_servicio_da_PROCEED_en_2e(tmp_path):
    banco = _banco_con_fuse_del_servicio(tmp_path)
    _exigir_setuid(banco)
    r = banco.validar()
    assert "rc=0" in r.stdout and "5c BÓVEDA: PROCEED" in r.stdout and "PUNTO_AUSENTE" not in r.stderr, (
        "BOVEDA_MONTADA_BLOQUEA: root mira el punto del FUSE del servicio: %s %s" % (r.stdout, r.stderr))
    assert "es de ?" not in r.stdout + r.stderr, "BOVEDA_MONTADA_STAT_DE_ROOT: %s" % r.stdout
    assert "stop" not in banco.registro.read_text(encoding="utf-8"), "VALIDACION_PREVIA: paro algo"


@pytest.mark.parametrize("dropin", ["igual", "anterior"])
def test_el_redespliegue_sobre_la_boveda_montada_por_el_servicio_da_PROCEED_en_5c(tmp_path, dropin):
    banco = _banco_con_fuse_del_servicio(tmp_path)
    banco.dropin.parent.mkdir(parents=True)
    if dropin == "igual":
        r = banco.correr("_boveda_leer %s %s && _boveda_generar %s"
                         % (banco.decl, banco.cfg, shlex.quote(str(banco.dropin))))
        assert "rc=0" in r.stdout, "BANCO: %s %s" % (r.stdout, r.stderr)
    else:
        banco.dropin.write_text("# drop-in del despliegue anterior\n[Service]\n", encoding="utf-8")
    banco.registro.write_text("", encoding="utf-8")
    r = banco.montar()
    assert "rc=0" in r.stdout, "BOVEDA_MONTADA_BLOQUEA_5C: %s %s" % (r.stdout, r.stderr)
    assert "VUELTA ATRÁS" not in r.stderr, "BOVEDA_MONTADA_BLOQUEA_5C: %s" % r.stderr
    if dropin == "igual":
        assert _llamadas(banco) == [], "5c toco una bóveda ya correcta: %s" % _llamadas(banco)
    else:
        assert _llamadas(banco) == ["stop rclone-boveda.service", "chown %s:%s %s" % (USUARIO, GRUPO, banco.punto),
                                    "daemon-reload", "start rclone-boveda.service"], _llamadas(banco)
        assert "User=%s" % USUARIO in banco.dropin.read_text(encoding="utf-8")
    assert banco.punto.is_symlink(), "el montaje del servicio no quedó en pie"


@pytest.mark.parametrize("caso,codigo", [
    ("punto-inexistente", "PUNTO_AUSENTE"),
    ("montado-y-nadie-lo-ve", "PUNTO_AUSENTE"),
    ("servicio-no-atraviesa", "PUNTO_INACCESIBLE"),
])
def test_el_punto_sigue_fallando_cerrado(tmp_path, caso, codigo):
    banco = _Banco(tmp_path)
    _exigir_setuid(banco)
    entorno = {}
    if caso == "punto-inexistente":
        banco.punto.rmdir()
    else:
        banco.fuse_del_servicio()
        entorno["FAKE_NIEGA"] = "/boveda" if caso == "montado-y-nadie-lo-ve" else "/" + tmp_path.name
    r = banco.validar(entorno=entorno)
    assert "rc=1" in r.stdout and codigo in r.stderr and "5c BÓVEDA: BLOCK" in r.stderr, (
        "PUNTO_FAIL_OPEN: se esperaba BLOCK %s: %s %s" % (codigo, r.stdout, r.stderr))
    assert "stop" not in banco.registro.read_text(encoding="utf-8"), "VALIDACION_PREVIA: paro algo"
