#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""H-06 + H-08 (USABLE-V1) — arnés de calibración del usuario de servicio y el estado privado.

Una garantía no cuenta hasta que hay una prueba CAPAZ DE PONERSE ROJA, y roja
POR SU CAUSA. Cada mutación reintroduce UN defecto real de H-06/H-08 sobre el
código commiteado, corre las pruebas nombradas de sus testigos y exige:

  - PYTEST_RC != 0 y cada prueba nombrada en rojo con su FRAGMENTO de causa en
    la línea `FAILED ... - <mensaje>`;
  - que el testigo se ejecutó de verdad: `collected > 0`, `skipped == 0`,
    `errors == 0`, en la base, en cada mutación y tras restaurar;
  - restauración verificada: árbol tracked limpio y PYTEST_RC post = 0.

Testigos (cada uno en su PROPIO proceso de pytest: visor y motor publican dos
paquetes `app` y no se mezclan):
  deploy/tests/test_h06_h08_servicio_y_estado.py     (unidades, Ansible, migrar_estado, deploy.sh)
  deploy/tests/test_h06_h08_inventario_escrituras.py (inventario estructural de escrituras)
  deploy/tests/test_c1_revision_deploy.py            (regresión de C1)
  deploy/tests/test_h06_h08_autoridad_y_worker.py
  viewer/tests/test_h06_h08_estado_privado.py

Mutaciones (M1–M12 del contrato §17 + refuerzo M13–M15 + fase 2 M16–M18):

  M1  el visor vuelve a correr como root (unidad sin/otro `User=`)
  M2  el worker vuelve a `www-data`
  M3  `auth.db` nace 0644 (modo del código del producto)
  M4  `review.sqlite3` vuelve a 0660
  M5  el state dir se deja 0755 (la migración deja de fijar el modo de directorios)
  M6  el healthcheck vuelve a root
  M7  la CLI de auth deja de rechazar a root (escribe estado como root)
  M8  `decisions.jsonl` vuelve a caer en la release
  M9  se elimina la comprobación de PROPIETARIO del estado
  M10 el upgrade omite chown/chmod (la migración no corrige nada)
  M11 `deploy.sh` no para si la migración falla (`|| die` -> `|| warn`)
  M12 segunda autoridad: Ansible declara otra identidad que la unidad/autoridad
  M13 (refuerzo) una escritura persistente nueva sin declarar en el inventario
  M14 (refuerzo) el visor deja de ejecutar la comprobación de arranque
  M15 (refuerzo) el rollback vuelve a restaurar una unidad de identidad anterior
  M16–M18 (fase 2) validación opcional · SECRET 0644 · backup dentro del state

RONDA 2 (tras la revisión NO APTO): M19–M24 H-1 (CLIs/escritores como root y modos de la
umask; M24 = R14), M25–M28 H-2 (bóveda: modo, apropiación, respaldo, huérfanos), M29–M41
C-1…C-7 (M39 = R8, M40 = R13, M38 = la línea duplicada de M1) y M42–M45 los mutantes
supervivientes del revisor (R2, R3, R10, R12). M1/M2/M6 usan `mutar_clave_unidad`: una
clave de identidad DUPLICADA en la unidad es DETECTOR ROTO, no «la primera».

Testigos de la ronda 2 (cada uno en su proceso): deploy/tests/test_h06_h08_cli_root.py,
deploy/tests/test_h06_h08_ronda2_contrato.py, viewer/tests/test_h06_h08_vault_no_escribible.py.

LOCALIZADORES: Python con `localizadores.mutar_en_funcion` (AST, ancla única
DENTRO de la función); bash, unidades y YAML con `mutar_unico` (ancla ÚNICA en
el fichero; no tienen AST que usar aquí) y `bash -n` sobre el resultado. Ancla
ausente o ambigua = DETECTOR ROTO, nunca «la primera». Nada de `.replace(...,1)`
ni de orden de texto.

REGLAS DE USO (memoria del programa): NO en la máquina de orquestación (ia-server);
EN SERIE (nunca dos calibradores a la vez sobre el mismo árbol); con el árbol
COMMITEADO (la restauración escribe sobre el fichero). `--solo-aplicar` comprueba
SOLO que las anclas (45) se aplican (sin ejecutar pytest): es lo único que se
ejecuta en la máquina de orquestación.

BÓVEDA POR RCLONE COMO EL USUARIO DE SERVICIO y SILVERBULLET RETIRADO: MB-1..MB-7, testigo
deploy/tests/test_boveda_montaje_servicio.py (drop-in sin --allow-other, --read-only obligatorio,
User= de la autoridad, sin NoNewPrivileges, verificación por efecto, paso 5c con die, aviso).
MB-8..MB-13 (fallo medido en el host: --log-file de root): --log-file conservado, validación
previa (2e) saltada, sin `rclone lsd`, dry-run sin 5c, sin vuelta atrás y sin reanudar visor/worker.

CRITERIOS DEL OPERADOR (bóveda externa, 2026-11-15): M56–M64 (M61–M64 = B-1: sandbox del healthcheck, UNMEASURABLE, STATE_RUNTIME/VALIDATION), testigos
viewer/tests/test_h06_h08_vault_criterios.py y deploy/tests/test_h06_h08_vault_state.py.

TECHO: no ejerce systemd ni root reales; muta por sustitución de texto exacto y no
ve una segunda copia de la lógica fuera del fichero mutado.

Uso: python3 scripts/calibracion/mutaciones_h06_h08_servicio_y_estado.py [--solo-aplicar]
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from localizadores import mutar_en_funcion, mutar_unico, python_sigue_siendo_valido  # noqa: E402

RAIZ = Path(__file__).resolve().parents[2]

T_DEPLOY = "deploy/tests/test_h06_h08_servicio_y_estado.py"
T_INV = "deploy/tests/test_h06_h08_inventario_escrituras.py"
T_C1 = "deploy/tests/test_c1_revision_deploy.py"
T_DE = "deploy/tests/test_h06_h08_autoridad_y_worker.py"
T_VIEWER = "viewer/tests/test_h06_h08_estado_privado.py"
# ronda 2
T_CLI = "deploy/tests/test_h06_h08_cli_root.py"
T_R2 = "deploy/tests/test_h06_h08_ronda2_contrato.py"
T_VAULT = "viewer/tests/test_h06_h08_vault_no_escribible.py"
T_RESP = "viewer/tests/test_h06_h08_vault_respaldo.py"
T_CRIT = "viewer/tests/test_h06_h08_vault_criterios.py"
T_VSTATE = "deploy/tests/test_h06_h08_vault_state.py"
# Equipo de deudas P2/P3 (B2): D-8 (restos `.migrando-*`) y D-2 (declaracion del sandbox).
T_B2_D8 = "deploy/tests/test_b2_d8_restos_de_migracion.py"
T_B2_D2 = "deploy/tests/test_b2_d2_declaracion_sandbox.py"
T_B2_SEC = "deploy/tests/test_b2_secretos_politica_unica.py"
T_RC106 = "deploy/tests/test_rc1_06_parada_en_bucle.py"
T_RC105 = "deploy/tests/test_rc1_05_block_antes_de_parar.py"
T_RC10304 = "deploy/tests/test_rc1_03_04_validar_antes_de_parar.py"
DRIVER_NEO4J = "data-engine/app/knowledge_v3/driver_neo4j.py"
T_D1 = "viewer/tests/test_salud_d1_carrera_state_runtime.py"
T_D4 = "viewer/tests/test_salud_d4_boveda_limite.py"
# Bóveda por rclone como el usuario de servicio + aviso de SilverBullet (MB-1..MB-7).
T_BOVEDA = "deploy/tests/test_boveda_montaje_servicio.py"
# Copia automática instalada por el despliegue (MC-1..MC-9).
T_COPIA = "deploy/tests/test_copia_automatica.py"
T_RET = "deploy/tests/test_backup_retencion_propuesta.py"
TESTIGOS = [T_DEPLOY, T_INV, T_C1, T_DE, T_VIEWER, T_CLI, T_R2, T_VAULT, T_RESP, T_CRIT, T_VSTATE, T_B2_D8, T_B2_D2, T_B2_SEC,
            T_D1, T_D4, T_RC106, T_RC105, T_RC10304, T_BOVEDA, T_COPIA, T_RET]
BACKUP_SH = "deploy/scripts/backup.sh"
BACKUP_PY = "deploy/scripts/backup_s9k.py"
BACKUP_TIMER = "deploy/backup/s9-knowledge-backup.timer"

U_VISOR = "viewer/systemd/s9-knowledge-viewer.service"
U_WORKER = "data-engine/systemd/s9-knowledge-worker.service"
U_HEALTH = "viewer/systemd/s9-knowledge-healthcheck.service"
AUTH_DB = "viewer/app/auth/db.py"
REVIEW_STORE = "deploy/scripts/review_store.py"
MIGRAR = "deploy/scripts/migrar_estado.py"
CLI_AUTH = "viewer/app/cli/auth.py"
V3_REVIEW = "viewer/app/services/v3_review.py"
SERVICE_STATE = "data-engine/app/knowledge_v3/service_state.py"
DEPLOY_SH = "deploy/scripts/deploy.sh"
GROUP_VARS = "deploy/ansible/group_vars/all.yml"
HEALTH_STORAGE = "viewer/app/health/storage.py"
MAIN_VISOR = "viewer/app/main.py"
LIB_SH = "deploy/scripts/lib.sh"
CLI_HEALTH = "viewer/app/cli/health.py"
CLI_JOBS = "data-engine/app/cli/jobs.py"
GLOSSARY_STORE = "data-engine/app/glossary/glossary_store.py"
VAULT_WRITER = "viewer/app/vault_writer.py"
HEALTH_CHECKS = "viewer/app/health/checks.py"
BOVEDA_PY = "deploy/scripts/boveda_montaje.py"


def _sh(cmd: list) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=RAIZ, capture_output=True, text=True)


def _purgar_pycache() -> None:
    for d in RAIZ.rglob("__pycache__"):
        if ".claude" in d.relative_to(RAIZ).parts:
            continue
        shutil.rmtree(d, ignore_errors=True)


def _arbol_limpio_tracked() -> bool:
    r = _sh(["git", "status", "--porcelain", "--untracked-files=no"])
    return r.returncode == 0 and r.stdout.strip() == ""


def _correr(testigo: str, nombres: list | None = None):
    _purgar_pycache()
    cmd = [sys.executable, "-m", "pytest", testigo, "-q", "--no-header", "--color=no",
           "-p", "no:randomly", "-p", "no:cacheprovider", "-rfs"]
    if nombres:
        cmd += ["-k", " or ".join(sorted({n.split("[")[0] for n in nombres}))]
    r = subprocess.run(cmd, cwd=RAIZ, capture_output=True, text=True,
                       env={**os.environ, "COLUMNS": "4000", "PYTHONDONTWRITEBYTECODE": "1"})
    return r.returncode, r.stdout + r.stderr


def _recuento(salida: str) -> dict:
    cifras: dict = {}
    for linea in salida.splitlines()[::-1]:
        if " in " in linea and ("passed" in linea or "failed" in linea or "error" in linea):
            for n, clave in re.findall(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed|deselected)", linea):
                cifras[clave.rstrip("s") if clave.startswith("error") else clave] = int(n)
            break
    return cifras


def _ejecutado_de_verdad(cifras: dict, permite_skip: bool = False) -> bool:
    recogidas = sum(cifras.get(k, 0) for k in ("passed", "failed", "skipped", "error"))
    return recogidas > 0 and (permite_skip or cifras.get("skipped", 0) == 0) and cifras.get("error", 0) == 0


def _fallos(salida: str) -> dict:
    fallos: dict = {}
    for linea in salida.splitlines():
        if not linea.startswith("FAILED "):
            continue
        ident, _, mensaje = linea[len("FAILED "):].partition(" - ")
        fallos[ident.split("::")[-1].strip()] = mensaje
    return fallos


def _valido(fichero: str, texto: str) -> bool:
    if fichero.endswith(".py"):
        return python_sigue_siendo_valido(texto)
    if fichero.endswith(".sh"):
        r = subprocess.run(["bash", "-n"], input=texto, capture_output=True, text=True)
        return r.returncode == 0
    if fichero.endswith((".yml", ".yaml")):
        try:
            import yaml  # noqa: PLC0415
            yaml.safe_load(texto)
            return True
        except Exception:  # noqa: BLE001
            return False
    return True


# ---------------------------------------------------------------------------
# Mutaciones
# ---------------------------------------------------------------------------

def _clave_de_linea(linea: str):
    s = linea.strip()
    if not s or s[0] in "#;" or "=" not in s:
        return None
    return s.split("=", 1)[0].strip()


def mutar_clave_unidad(texto: str, clave: str, nueva_linea, *, insertar_despues: bool = False):
    """Localizador ESTRUCTURAL de unidades systemd (ronda 2, C-7): la ÚNICA línea de
    ``[Service]`` cuya clave (con la semántica de systemd: espacios alrededor de ``=``) es
    ``clave``. Cero o MÁS de una -> ``None`` (DETECTOR ROTO): una línea de identidad
    duplicada YA es un defecto, y mutar "la primera" sería medir la equivocada (el
    revisor plantó ``User=`` dos veces y el localizador por subcadena no lo vio).
    ``nueva_linea=None`` borra la línea; ``insertar_despues`` añade ``nueva_linea`` tras ella.
    """
    lineas = texto.splitlines(keepends=True)
    seccion, sitios = None, []
    for i, l in enumerate(lineas):
        s = l.strip()
        if s.startswith("[") and s.endswith("]"):
            seccion = s[1:-1]
            continue
        if seccion == "Service" and _clave_de_linea(l) == clave:
            sitios.append(i)
    if len(sitios) != 1:
        return None
    i = sitios[0]
    if insertar_despues:
        lineas.insert(i + 1, nueva_linea + "\n")
    elif nueva_linea is None:
        del lineas[i]
    else:
        lineas[i] = nueva_linea + "\n"
    return "".join(lineas)


def _m1_visor_root(t):
    return mutar_clave_unidad(t, "User", "User=root")


def _m2_worker_www_data(t):
    return mutar_clave_unidad(t, "User", "User=www-data")


def _m3_auth_db_0644(t):
    return mutar_en_funcion(t, "_crear_privado_si_falta",
                            "    service_identity.create_private_file(path)\n",
                            "    os.close(os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644))\n")


def _m4_review_0660(t):
    return mutar_en_funcion(t, "_crear", "        os.chmod(db, ss.FILE_MODE)\n",
                            "        os.chmod(db, 0o660)\n")


def _m5_state_dir_0755(t):
    return mutar_en_funcion(t, "_corregir",
                            "            modo = _ss().DIR_MODE if es_dir else _ss().FILE_MODE\n",
                            "            modo = 0o755 if es_dir else _ss().FILE_MODE\n")


def _m6_health_root(t):
    return mutar_clave_unidad(t, "User", "User=root")


def _m7_cli_root(t):
    return mutar_en_funcion(t, "rechazar_si_root",
                            '    return service_identity.service_state().cli_root_rejection("auth")\n',
                            "    return None\n")


def _m8_decisions_en_release(t):
    return mutar_en_funcion(t, "default_decisions_path",
                            "    if derivada is not None:\n",
                            "    if derivada is not None and False:\n")


def _m9_sin_comprobacion_de_owner(t):
    return mutar_en_funcion(
        t, "_revisar_entrada",
        "    if (uid is not None and st.st_uid != uid) or (gid is not None and st.st_gid != gid):\n",
        "    if False:\n")


def _m10_upgrade_sin_chown_chmod(t):
    paso1 = mutar_en_funcion(t, "_corregir", "    arreglar(raiz, True)\n", "    pass\n")
    if paso1 is None:
        return None
    return mutar_en_funcion(paso1, "_corregir", "            arreglar(e.path, es_dir)\n",
                            "            pass\n")


def _m11_deploy_afirma_exito(t):
    return mutar_unico(
        t, '|| die "migración del estado a ${SERVICE_USER} PARADA (causa arriba)',
        '|| warn "migración del estado a ${SERVICE_USER} PARADA (causa arriba)')


def _m12_segunda_autoridad(t):
    return mutar_unico(t, "s9k_service_user: s9knowledge\n", "s9k_service_user: www-data\n")


def _m13_escritura_sin_declarar(t):
    return mutar_en_funcion(
        t, "load_last",
        "    if not path.exists():\n        return None\n",
        "    open('/tmp/h06-escritura-nueva', 'w').close()\n    if not path.exists():\n        return None\n")


def _m14_visor_sin_comprobacion_de_arranque(t):
    return mutar_unico(t, "    service_identity.service_state().enforce(\"viewer\")\n",
                       "    pass\n")


def _m15_rollback_restaura_identidad_anterior(t):
    return mutar_unico(
        t, '    if [ -f "${respaldo}" ] && ! _unidad_con_identidad_vigente "${respaldo}"; then\n',
        '    if [ -f "${respaldo}" ] && false; then\n')


def _m16_validacion_opcional(t):
    return mutar_en_funcion(t, "enforce", "    if exception_declared(env):\n",
                            "    if exception_declared(env) or not env.get(STATE_ROOT_ENV):\n")


def _m17_secreto_0644(t):
    return mutar_en_funcion(t, "inspect_secret",
                            "    if stat.S_IMODE(st.st_mode) & ~SECRET_FILE_MAX_MODE:\n",
                            "    if stat.S_IMODE(st.st_mode) & ~0o644:\n")


def _m18_backup_dentro_del_state(t):
    return mutar_en_funcion(t, "inspect_backup_root",
                            "    if br == sr or _bajo(br, sr) or _bajo(sr, br):\n",
                            "    if False:\n")


# --- ronda 2: H-1 (CLIs y escritores) -----------------------------------------

def _m19_cli_salud_sin_guarda(t):
    return mutar_en_funcion(t, "main",
                            '    rechazo = service_identity.service_state().cli_root_rejection("health")\n',
                            "    rechazo = None\n")


def _m20_cli_jobs_sin_guarda(t):
    return mutar_unico(t, "    reject_root_cli('jobs')\n", "    pass\n")


def _m21_glosario_con_la_umask(t):
    return mutar_en_funcion(t, "__init__", "        service_state.create_private_file(self.db_path)\n",
                            "        pass\n")


def _m22_sin_estrangulamiento_root(t):
    return mutar_en_funcion(t, "refuse_root_state_write",
                            "    if euid == 0 and _bajo_state_root(ruta, env):\n", "    if False:\n")


def _m23_directorios_con_la_umask(t):
    paso = mutar_en_funcion(t, "ensure_private_dir", "            os.mkdir(d, DIR_MODE)\n",
                            "            os.mkdir(d, 0o755)\n")
    if paso is None:
        return None
    return mutar_en_funcion(paso, "ensure_private_dir", "        os.chmod(d, DIR_MODE)\n", "        pass\n")


def _m24_health_tmp_con_la_umask(t):
    return mutar_en_funcion(t, "save_report",
                            "    fd = service_identity.service_state().open_private_write(tmp)\n",
                            "    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)\n")


# --- ronda 2: H-2 (boveda) ----------------------------------------------------

def _m25_reemplazo_no_conserva_el_modo(t):
    return mutar_en_funcion(t, "_reemplazo_atomico_propio",
                            "            os.fchmod(fd, stat.S_IMODE(st_previo.st_mode))\n",
                            "            pass\n")


def _m26_se_apropia_del_perfil_ajeno(t):
    return mutar_en_funcion(t, "_escribir_atomico",
                            "    if st is not None and not _es_del_proceso(st):\n", "    if False:\n")


def _m27_no_restaura_el_respaldo(t):
    return mutar_en_funcion(t, "_preparar_escritura", "    resolver_respaldo_pendiente(ruta)\n",
                            "    pass\n")


def _m28_no_limpia_huerfanos(t):
    return mutar_en_funcion(t, "_preparar_escritura", "    limpiar_efimeros_huerfanos(ruta.parent)\n",
                            "    pass\n")


# --- ronda 2: C-1 ... C-7 -----------------------------------------------------

def _m29_validate_env_ignora_backups_en_el_state(t):
    return mutar_en_funcion(t, "main", "            viol += inspect_legacy_backups(args.state_root)\n",
                            "            pass\n")


def _m30_alias_backup_root_ignorado(t):
    return mutar_unico(t, 'BACKUP_ENVS = ("S9K_BACKUP_ROOT", _BACKUP_ENV)\n', "BACKUP_ENVS = (_BACKUP_ENV,)\n")


def _m31_sin_preescaneo(t):
    return mutar_en_funcion(t, "_mover_legacy", "    _preescanear_legacy(rutas, fuentes, res)\n",
                            "    pass\n")


def _m32_duplicado_legacy_distinto_aceptado(t):
    return mutar_en_funcion(t, "_preescanear_legacy", "                if contenido_otro != contenido:\n",
                            "                if False:\n")


def _m33_migracion_sin_state_root_dedicado(t):
    return mutar_en_funcion(t, "aplicar",
                            "        no_dedicado = ss.inspect_dedicated_state_root(state_root, rutas)\n",
                            "        no_dedicado = []\n")


def _m34_sticky_no_se_ve(t):
    return mutar_en_funcion(t, "inspect_dedicated_state_root", "    if modo & stat.S_ISVTX:\n",
                            "    if False:\n")


def _m35_rollback_sin_puerta_de_identidad(t):
    return mutar_unico(t, '    if release_entiende_la_identidad "${prev}"; then\n', "    if true; then\n")


def _m36_deploy_ignora_drop_ins(t):
    return mutar_unico(
        t, "            if grep -vE '^[[:space:]]*[#;]' \"${f}\" | grep -qE 'S9K_STATE_(VALIDATION|ENFORCE)'; then\n"
           "                err \"${unit}: el drop-in",
        "            if false; then\n                err \"${unit}: el drop-in")


def _m37_health_ignora_el_entorno_de_la_unidad(t):
    return mutar_en_funcion(t, "check_state_validation", '                if (v + "=") in env:\n',
                            "                if False:\n")


def _m38_identidad_duplicada_no_se_ve(t):
    return mutar_en_funcion(t, "inspect_unit_identity", "        if n > 1:\n", "        if False:\n")


def _m39_visor_con_ambient_capabilities(t):
    return mutar_clave_unidad(t, "NoNewPrivileges", "AmbientCapabilities=CAP_DAC_READ_SEARCH",
                              insertar_despues=True)


def _m40_worker_no_new_privileges_false(t):
    return mutar_clave_unidad(t, "NoNewPrivileges", "NoNewPrivileges=false")


def _m41_prefijo_mas_aceptado(t):
    return mutar_en_funcion(t, "inspect_unit_identity", '            if "+" in prefijo or "!" in prefijo:\n',
                            "            if False:\n")


# --- ronda 2: testigos de los mutantes del revisor que sobrevivieron ------------

def _m42_r2_la_parada_no_para_el_worker(t):
    return mutar_unico(
        t, '    for unit in "${HEALTH_TIMER_NAME}" "${HEALTH_UNIT_NAME}" "${WORKER_UNIT_NAME_LIB}" "${VIEWER_UNIT_NAME}"; do\n'
           '        # Una unidad que no existe',
        '    for unit in "${HEALTH_TIMER_NAME}" "${HEALTH_UNIT_NAME}" "${VIEWER_UNIT_NAME}"; do\n'
           '        # Una unidad que no existe')


def _m43_r3_chmod_sin_chown(t):
    return mutar_en_funcion(t, "arreglar", "                os.lchown(ruta, uid, gid)\n", "                pass\n")


def _m44_r10_probe_denied_no_anota_ficheros(t):
    return mutar_en_funcion(
        t, "probe_denied",
        '                out.append(Violation(MODE, candidato, "%s: un usuario ajeno LEE esta "\n',
        '                (Violation(MODE, candidato, "%s: un usuario ajeno LEE esta "\n')


def _m45_r12_acl_ignorada(t):
    return mutar_en_funcion(t, "_revisar_entrada", "    if _acl_presente(path):\n", "    if False:\n")


# --- ronda 2b: respaldo de la boveda (H-R2-1) y mutantes X* del revisor --------

def _m46_x2_no_restaura_tras_error(t):
    return mutar_en_funcion(t, "_escribir_en_el_sitio", "                _volcar(fd, original)\n",
                            "                pass\n")


def _m47_x6_respaldo_de_otro_usuario(t):
    return mutar_en_funcion(t, "resolver_respaldo_pendiente", "    if not _respaldo_es_propio(st_r):\n",
                            "    if False:\n")


def _m48_x3_preescaneo_primer_nivel(t):
    return mutar_en_funcion(
        t, "_contenido_legacy",
        "    for carpeta, subdirs, ficheros in os.walk(origen, followlinks=False, onerror=_ilegible):\n",
        "    for carpeta, subdirs, ficheros in [next(os.walk(origen, followlinks=False, onerror=_ilegible))]:\n")


def _m49_x4_release_sin_unidad(t):
    return mutar_unico(
        t, '    validate_viewer_unit "${dir}/viewer/systemd/s9-knowledge-viewer.service" "${current}" || return 1\n',
        '    [ -f "${dir}/viewer/systemd/s9-knowledge-viewer.service" ] || return 0\n'
        '    validate_viewer_unit "${dir}/viewer/systemd/s9-knowledge-viewer.service" "${current}" || return 1\n')


def _m50_restauracion_a_ciegas(t):
    return mutar_en_funcion(t, "resolver_respaldo_pendiente",
                            '        elif (_es_resto_de_esta_escritura(actual, sobre["nuevo"])\n',
                            "        elif (True\n")


def _m52_y1_sha_original_no_se_comprueba(t):
    return mutar_en_funcion(
        t, "_leer_sobre",
        '    if _sha(original) != sobre.get("sha_original") or _sha(nuevo) != sobre.get("sha_nuevo"):\n',
        '    if _sha(nuevo) != sobre.get("sha_nuevo"):\n')


def _m53_y2_prefijo_degradado(t):
    return mutar_en_funcion(t, "_es_resto_de_esta_escritura",
                            "    return len(actual) < len(nuevo) and nuevo[:len(actual)] == actual\n",
                            "    return len(actual) < len(nuevo)\n")


def _m54_y3_limpieza_sin_dueno(t):
    return mutar_en_funcion(t, "limpiar_efimeros_huerfanos",
                            "        if st.st_uid != os.geteuid() or not stat.S_ISREG(st.st_mode):\n",
                            "        if not stat.S_ISREG(st.st_mode):\n")


def _m55_no_reintenta_la_restauracion(t):
    return mutar_en_funcion(t, "resolver_respaldo_pendiente",
                            '              or _es_resto_de_una_restauracion(actual, sobre["original"])):\n',
                            "              or False):\n")


# ---- criterios del operador para la boveda externa (2026-11-15) -------------
def _m56_read_only_como_available(t):
    return mutar_en_funcion(
        t, "_estado_carpeta_de_juego",
        '        return VAULT_READ_ONLY, "%s no es escribible por el usuario del proceso" % nombre_perfil\n',
        '        return VAULT_AVAILABLE, "%s no es escribible por el usuario del proceso" % nombre_perfil\n')


def _m57_unavailable_tumba_la_salud(t):
    return mutar_en_funcion(t, "check_vault", "        status = HealthStatus.DEGRADED\n",
                            "        status = HealthStatus.UNHEALTHY\n")


def _m58_boveda_como_ruta_de_estado(t):
    return mutar_unico(t, '    "S9K_EXTERNAL_AI_CACHE_DIR": ("dir", "external_ai_cache"),\n}\n',
                       '    "S9K_EXTERNAL_AI_CACHE_DIR": ("dir", "external_ai_cache"),\n'
                       '    "S9K_VAULT_ROOT": ("dir", "vault"),\n}\n')


def _m59_backup_no_declara_la_boveda(t):
    return mutar_en_funcion_bash(t, "copiar",
                                 '        echo "boveda_externa=NO_INCLUIDA (S9K_VAULT_ROOT es contenido del '
                                 'operador; su copia es del administrador)"\n', "")


def _m60_la_aplicacion_repara_la_carpeta(t):
    return mutar_en_funcion(t, "_preparar_escritura", "    limpiar_efimeros_huerfanos(ruta.parent)\n",
                            "    os.chmod(str(ruta.parent), 0o777)\n    limpiar_efimeros_huerfanos(ruta.parent)\n")


def _m61_el_check_ignora_el_sandbox(t):
    return mutar_en_funcion(t, "check_vault",
                            "    if os.environ.get(VAULT_MEDICION_ENV) == VAULT_MEDICION_SANDBOX:\n",
                            "    if False:\n")


def _m62_la_unidad_no_declara_el_sandbox(t):
    return mutar_unico(t, "Environment=S9K_HEALTH_VAULT_MEDICION=no-medible-sandbox\n", "")


def _m63_state_runtime_no_medido_como_ok(t):
    return mutar_en_funcion(t, "check_state_runtime",
                            "            if uid is None or os.geteuid() != uid:\n",
                            "            if False:\n")


def _m64_state_validation_como_inspeccion(t):
    return mutar_en_funcion(t, "check_state_validation",
                            '                   "STATE_VALIDATION OK: la validacion de arranque del state root esta activa "\n',
                            '                   "STATE OK: estado inspeccionado "\n')


def _m65_d1_enoent_del_stat_es_hallazgo(t):
    return mutar_en_funcion(t, "inspect_state",
                            "            except FileNotFoundError:\n                # D-1 (TOCTOU): entrada ya listada",
                            "            except ZeroDivisionError:\n                # D-1 (TOCTOU): entrada ya listada")


def _m66_d1_subdirectorio_desaparecido_es_hallazgo(t):
    return mutar_en_funcion(t, "inspect_state",
                            "        except FileNotFoundError as exc:\n            # D-1: un subdirectorio",
                            "        except ZeroDivisionError as exc:\n            # D-1: un subdirectorio")


def _m67_d4_sin_tiempo_maximo(t):
    return mutar_en_funcion(t, "_sondear_con_limite", "    hilo.join(timeout)\n", "    hilo.join()\n")


def _m68_d4_un_sondeo_por_peticion(t):
    return mutar_en_funcion(t, "_sondear_con_limite",
                            "        if previo is not None and previo.is_alive():\n",
                            "        if False:\n")


def _m69_d4_available_afirma_escritura(t):
    return mutar_en_funcion(
        t, "_sondear_boveda",
        '                estado, motivo = VAULT_AVAILABLE, "todos los perfiles escribibles segun permisos (os.access); no se ha probado una escritura real"\n',
        '                estado, motivo = VAULT_AVAILABLE, "todos los perfiles escribibles"\n')


def _mv1_contrato_ignorado(t):
    return mutar_en_funcion(t, "check_vault",
                            "    elif estado == VAULT_READ_ONLY and por_contrato:\n",
                            "    elif False:\n")


def _mv2_todo_read_only_es_contrato(t):
    return mutar_en_funcion(t, "_sondear_boveda",
                            "    por_contrato = solo_lectura and estado == VAULT_READ_ONLY\n",
                            "    por_contrato = estado == VAULT_READ_ONLY\n")


def _mv3_contrato_por_permiso(t):
    return mutar_en_funcion(t, "_fs_solo_lectura",
                            "        return bool(os.statvfs(str(p)).f_flag & os.ST_RDONLY)\n",
                            "        return not os.access(str(p), os.W_OK)\n")


def mutar_en_funcion_bash(texto: str, nombre: str, viejo: str, nuevo: str):
    """Como `mutar_unico`, pero el ancla tiene que ser UNICA y estar DENTRO de `nombre() {...}`."""
    m = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(nombre), texto, re.S | re.M)
    if not m or texto.count(viejo) != 1 or m.group(0).count(viejo) != 1:
        return None
    return texto[:m.start()] + m.group(0).replace(viejo, nuevo) + texto[m.end():]


# --- Copia automática (deploy/backup, backup.sh, backup_s9k.py, paso 16a) ----------

def _mc1_timer_en_la_ventana(t):
    return mutar_unico(t, "OnCalendar=*-*-* 04:30:00 Europe/Madrid\n",
                       "OnCalendar=*-*-* 03:30:00 Europe/Madrid\n")


def _mc2_sqlite_como_root(t):
    return mutar_en_funcion_bash(t, "copiar_sqlite",
                                 'runuser -u "${SVC_USER}" -- python3 "${AYUDANTE}" sqlite',
                                 'python3 "${AYUDANTE}" sqlite')


def _mc3_dump_vacio_aceptado(t):
    return mutar_en_funcion_bash(t, "copiar", " -name neo4j.dump -size +0 ", " -name neo4j.dump ")


def _mc4_ficheros_sin_0600(t):
    return mutar_en_funcion_bash(t, "asegurar_permisos",
                                 '    find "${TMP}" -type f -exec chmod 0600 {} +\n', "")


def _mc5_retencion_sin_cota(t):
    return mutar_en_funcion(t, "cuotas_validas",
                            "    return all(0 <= c <= CUOTA_MAXIMA for c in cuotas)\n",
                            "    return True\n")


def _mc6_la_mas_reciente_no_se_protege(t):
    return mutar_en_funcion(t, "seleccionar", "    conservar.add(items[0][1])\n", "")


def _mc7_timer_instalado_sin_habilitar(t):
    return mutar_en_funcion_bash(
        t, "instalar_copia_automatica",
        '    systemctl enable --now "${BACKUP_TIMER_NAME}" || { err "no se pudo habilitar ${BACKUP_TIMER_NAME}"; return 1; }\n',
        "")


def _mc8_despliegue_traga_el_fallo(t):
    return mutar_unico(t, '    || die "la copia automática NO quedó programada',
                       '    || warn "la copia automática NO quedó programada')


def _mc9_fallo_deja_el_temporal(t):
    return mutar_en_funcion_bash(t, "limpiar_si_falla", '        rm -rf -- "${TMP}"\n', "")


def _m51_lost_found_cualquiera(t):
    return mutar_en_funcion(
        t, "es_lost_found_del_fs",
        "            and st.st_uid == 0 and st.st_gid == 0 and stat.S_IMODE(st.st_mode) == 0o700)\n",
        "            )\n")


#: (nombre, fichero mutado, mutador, testigo, {prueba: fragmento de la causa})

# --- B2 (deudas P2/P3): D-8 y D-2 -----------------------------------------------
def _mb2_1_resto_sin_demostrar(t):
    return mutar_en_funcion(t, "_tratar_restos_de_migracion",
                            '        if prueba is None:\n            raise Parada("RESTO_DE_MIGRACION", "%s parece',
                            '        if False:\n            raise Parada("RESTO_DE_MIGRACION", "%s parece')


def _mb2_2_sin_tratar_restos(t):
    return mutar_en_funcion(t, "aplicar",
                            "        _tratar_restos_de_migracion(state_root, rutas, fuentes, uid, ss.ADMIN_SUBTREES, res)\n",
                            "        pass\n")


def _mb2_3_ignora_otra_migracion_viva(t):
    return mutar_en_funcion(t, "_tratar_restos_de_migracion",
                            "        if _pid_vivo_migrando(pid) and pid != os.getpid():\n",
                            "        if False:\n")


def _mb2_4_ignora_el_dueno(t):
    return mutar_en_funcion(t, "_tratar_restos_de_migracion",
                            "        if st.st_uid not in (0, uid):\n", "        if False:\n")


def _mb2_5_prefijo_siempre_cierto(t):
    return mutar_en_funcion(t, "_es_prefijo_de",
                            "                if b.read(len(x)) != x:\n                    return False\n",
                            "                if False:\n                    return False\n")


def _mb2_6_arranque_sin_pista_del_resto(t):
    return mutar_en_funcion(t, "format_violations",
                            "        if pista:\n", "        if False:\n")


def _mb2_7_validate_env_ignora_la_declaracion(t):
    return mutar_en_funcion(t, "inspect_vault_declaration_env",
                            '    if (env.get(var) or "").strip():\n', "    if False:\n")


def _mb2_8_unidad_de_visor_pasa_como_healthcheck(t):
    return mutar_en_funcion(t, "inspect_unit_vault_declaration",
                            '    if rol in ("viewer", "worker"):\n', "    if False:\n")


def _mb2_9_sandbox_siempre_vacio(t):
    return mutar_en_funcion(t, "sandbox_de_ficheros", "    return vistas\n", "    return []\n")


def _mb2_10_envfile_compartido_permitido(t):
    return mutar_unico(
        t, "            if grep -vE '^[[:space:]]*#' \"${f}\" | grep -qE \"^[[:space:]]*(export[[:space:]]+)?${decl_var}=\"; then\n",
        "            if false; then\n")


def _mb2_11_sin_exigir_sandbox_efectivo(t):
    return mutar_unico(t, '        if [ "${es_salud}" -eq 1 ] && [ "${declarada}" -eq 1 ]; then\n',
                       "        if false; then\n")


def _mb2_12_todo_es_healthcheck(t):
    return mutar_unico(t, '        es_salud=0; [ "${unit}" = "${HEALTH_UNIT_NAME}" ] && es_salud=1\n',
                       "        es_salud=1\n")


def _mb2_13_validate_deploy_sin_rol(t):
    return mutar_unico(t, '    [ -z "${rol}" ] || rol_arg=(--rol "${rol}")\n', "    :\n")


def _mb2_s1_rechaza_0640(t):
    return mutar_en_funcion(t, "secret_read_violations", "    if m & 0o007:\n", "    if m & 0o077:\n")


def _mb2_s2_acepta_escritura_de_grupo(t):
    return mutar_en_funcion(t, "secret_read_violations", "    if m & 0o020:\n", "    if False:\n")


def _mb2_s3_acepta_grupo_ajeno(t):
    return mutar_en_funcion(t, "secret_read_violations",
                            "        if uid != 0 or service_gid is None or gid != service_gid:\n",
                            "        if False:\n")


def _mb2_s4_lector_con_su_propia_cifra(t):
    return mutar_en_funcion(
        t, "read_secret",
        "    incumplimientos = service_state.inspect_secret_for_reading(ruta)\n",
        "    incumplimientos = ([service_state.Violation('MODE', 'x', 'grupo')]"
        " if ruta.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO) else [])\n")


def _mb2_s5_acepta_vacio(t):
    return mutar_en_funcion(t, "secret_read_violations", "    if size == 0:\n", "    if False:\n")


# --- RC1 (B3): validar y parar antes de tocar -----------------------------------

def _rc1_m1_stop_solo_si_is_active(t):
    return mutar_unico(
        t, '        log "    parando ${unit}"\n        systemctl stop "${unit}"',
        '        systemctl is-active --quiet "${unit}" 2>/dev/null || continue\n'
        '        log "    parando ${unit}"\n        systemctl stop "${unit}"')


def _rc1_m2_sin_gate_de_decision_antes_de_parar(t):
    return mutar_unico(
        t, 'exigir_decision_de_estado "${STATE_JSON}" " \u2014 nada se ha parado ni tocado: visor y worker siguen en marcha"\n',
        "")


def _rc1_m3_2c_despues_de_3b(t):
    ini, fin, ancla = "# Paso 2c ", "# --- fin del paso 2c ---\n", "# --- fin del paso 3b ---\n"
    if t.count(ini) != 1 or t.count(fin) != 1 or t.count(ancla) != 1:
        return None
    a = t.index(ini)
    b = t.index(fin) + len(fin)
    bloque = t[a:b]
    t2 = t[:a] + t[b:]
    return t2.replace(ancla, ancla + bloque)


# ---- Bóveda por rclone como el usuario de servicio + aviso de SilverBullet ----
def _mb1_allow_other_aceptado(t):
    return mutar_en_funcion(
        t, "_comprobar_banderas",
        '            raise MontajeInvalido("ALLOW_OTHER_PROHIBIDO: %s abre el montaje a otros usuarios" % a)\n',
        '            pass\n')


def _mb2_read_only_opcional(t):
    return mutar_en_funcion(
        t, "_comprobar_banderas",
        '    if "--read-only" not in args and "--read-only=true" not in args:\n',
        '    if False:\n')


def _mb3_dropin_como_root(t):
    return mutar_en_funcion(t, "generar", '        + "User=%s\\n" % usuario\n', '        + "User=root\\n"\n')


def _mb4_no_new_privileges(t):
    return mutar_en_funcion(t, "generar", '        + "NoNewPrivileges=no\\n"\n', '        + "NoNewPrivileges=yes\\n"\n')


def _mb5_montaje_rw_aceptado(t):
    return mutar_en_funcion_bash(t, "verificar_boveda_por_efecto", "        *,ro,*) ;;\n", "        *) ;;\n")


def _mb6_silverbullet_sin_aviso(t):
    return mutar_en_funcion_bash(
        t, "avisar_restos_de_silverbullet",
        '            if [ -n "${linea}" ]; then restos+=("contenedor ${linea}"); fi\n', "            :\n")


def _mb7_paso_5c_sin_die(t):
    return mutar_unico(
        t,
        '    die "la bóveda externa no quedó montada como',
        '    warn "la bóveda externa no quedó montada como')


# ---- 5c con validación previa y vuelta atrás (fallo medido en el host: --log-file de root) ----
def _mb8_log_file_conservado(t):
    """El generador vuelve a conservar --log-file (y no lo cuenta como ruta del administrador)."""
    t = mutar_en_funcion(t, "reescribir", '    nuevos = _sin_opcion(nuevos, "--log-file")\n', "")
    if t is None:
        return None
    return mutar_en_funcion(t, "rutas_desconocidas", "            continue\n",
                            '            continue\n        if a.startswith("--log-file") or args[i - 1] == "--log-file":\n'
                            "            continue\n")


def _mb9_validacion_previa_saltada(t):
    return mutar_unico(
        t,
        'validar_boveda_antes_de_parar "${S9K_CONFIG_ROOT}/boveda-montaje.env" "${S9K_CONFIG_ROOT}" 0 \\\n',
        ': "${S9K_CONFIG_ROOT}/boveda-montaje.env" "${S9K_CONFIG_ROOT}" 0 \\\n')


def _mb10_sin_lsd(t):
    return mutar_en_funcion_bash(
        t, "_boveda_comprobar_como_servicio",
        '    if ! _boveda_como_servicio timeout 60 "${BOVEDA_RCLONE}" lsd',
        '    if false && ! _boveda_como_servicio timeout 60 "${BOVEDA_RCLONE}" lsd')


def _mb11_dry_run_sin_5c(t):
    return mutar_unico(
        t,
        '    if ! validar_boveda_antes_de_parar "${S9K_CONFIG_ROOT}/boveda-montaje.env" "${S9K_CONFIG_ROOT}" 1; then\n',
        "    if false; then\n")


def _mb12_sin_vuelta_atras(t):
    return mutar_en_funcion_bash(
        t, "_boveda_aplicar",
        '        _boveda_vuelta_atras "${previo}" "${dueno}"\n', "        :\n")


def _mb13_sin_reanudar(t):
    return mutar_unico(
        t,
        '    reanudar_servicios_tras_fallo_de_boveda "${VIEWER_UNIT_NAME}" "${WORKER_UNIT_NAME}"\n',
        "    :\n")



MUTACIONES = [
    ("M1 — el visor vuelve a correr como root (User=root)",
     U_VISOR, _m1_visor_root, T_DEPLOY,
     {"test_N7_N8_N9_las_unidades_declaran_la_identidad_de_la_autoridad[visor]": "'root'"}),
    ("M2 — el worker vuelve a www-data",
     U_WORKER, _m2_worker_www_data, T_DEPLOY,
     {"test_N7_N8_N9_las_unidades_declaran_la_identidad_de_la_autoridad[worker]": "'www-data'"}),
    ("M3 — auth.db nace 0644",
     AUTH_DB, _m3_auth_db_0644, T_VIEWER,
     {"test_auth_db_nace_0600_en_directorio_0700_con_umask_022": "0o644"}),
    ("M4 — review.sqlite3 vuelve a 0660",
     REVIEW_STORE, _m4_review_0660, T_DEPLOY,
     {"test_C1_review_store_crea_0600_en_directorio_0700_con_umask_022": "0o660"}),
    ("M5 — la migración deja los directorios del estado en 0755",
     MIGRAR, _m5_state_dir_0755, T_DEPLOY,
     {"test_P9_upgrade_legacy_conserva_el_estado_y_lo_deja_privado": "0755"}),
    ("M6 — el healthcheck vuelve a root",
     U_HEALTH, _m6_health_root, T_DEPLOY,
     {"test_N7_N8_N9_las_unidades_declaran_la_identidad_de_la_autoridad[health]": "'root'"}),
    ("M7 — la CLI de auth deja de rechazar a root (escribiría estado como root:root)",
     CLI_AUTH, _m7_cli_root, T_VIEWER,
     {"test_N10_la_cli_rechaza_root_y_muestra_el_comando_canonico": "None",
      "test_N10b_root_no_llega_a_crear_estado": "== 4"}),
    ("M8 — decisions.jsonl vuelve a caer en la release",
     V3_REVIEW, _m8_decisions_en_release, T_VIEWER,
     {"test_decisions_jsonl_ya_no_cae_en_la_release_si_el_despliegue_declara_review_db": "decisions.jsonl"}),
    ("M9 — se elimina la comprobación de propietario",
     SERVICE_STATE, _m9_sin_comprobacion_de_owner, T_DE,
     {"test_N2_owner_distinto_del_esperado_dice_owner_real_y_esperado": "OWNER",
      "test_enforce_N2_owner_incorrecto_dice_esperado_s9knowledge": "esperado s9knowledge"}),
    ("M10 — el upgrade omite chown/chmod",
     MIGRAR, _m10_upgrade_sin_chown_chmod, T_DEPLOY,
     {"test_P9_upgrade_legacy_conserva_el_estado_y_lo_deja_privado": "MODE",
      "test_P11_un_reinicio_con_modos_degradados_se_corrige": "MODE"}),
    ("M11 — deploy.sh sigue adelante (avisa) si la migración falla",
     DEPLOY_SH, _m11_deploy_afirma_exito, T_DEPLOY,
     {"test_N12_cada_paso_de_la_migracion_falla_con_die_y_nunca_afirma_exito": "MIGRACION SIN DIE"}),
    ("M12 — segunda autoridad: Ansible declara otra identidad que unidades y autoridad",
     GROUP_VARS, _m12_segunda_autoridad, T_DEPLOY,
     {"test_M12_ansible_declara_la_misma_identidad_una_sola_vez": "www-data"}),
    ("M13 — escritura persistente nueva sin declarar en el inventario",
     HEALTH_STORAGE, _m13_escritura_sin_declarar, T_INV,
     {"test_ninguna_escritura_persistente_nueva_fuera_de_lo_declarado": "ESCRITURA PERSISTENTE NUEVA"}),
    ("M14 — el visor no ejecuta la comprobación de arranque (fail-open)",
     MAIN_VISOR, _m14_visor_sin_comprobacion_de_arranque, T_VIEWER,
     {"test_el_startup_del_visor_llama_a_la_comprobacion_antes_de_abrir_la_auth_db": "pass"}),
    ("M15 — el rollback vuelve a restaurar una unidad de identidad anterior a H-06",
     LIB_SH, _m15_rollback_restaura_identidad_anterior, T_DEPLOY,
     {"test_ROLLBACK_efecto_no_restaura_una_unidad_de_identidad_anterior[www-data]": "ROLLBACK RESTAURA IDENTIDAD ANTERIOR"}),
    ("M16 — (fase 2 §12) la validacion de arranque vuelve a ser opcional (fail-open sin configuracion)",
     SERVICE_STATE, _m16_validacion_opcional, T_DE,
     {"test_enforce_N17_sin_state_root_declarado_usa_el_default_y_falla_si_no_es_el_del_estado": "DID NOT RAISE"}),
    ("M17 — (fase 2 §9) la politica SECRET admite 0644",
     SERVICE_STATE, _m17_secreto_0644, T_DE,
     {"test_secret_modo_y_propietario": "0o644"}),
    ("M18 — (fase 2 §10) el backup puede vivir dentro del state root",
     SERVICE_STATE, _m18_backup_dentro_del_state, T_DE,
     {"test_backup_root_separado_del_state": "IndexError"}),
    # ---- ronda 2 · H-1 -------------------------------------------------------
    ("M19 — (H-1) la CLI de salud deja de rechazar a root (health.json root:root)",
     CLI_HEALTH, _m19_cli_salud_sin_guarda, T_VIEWER,
     {"test_N10_la_cli_de_salud_rechaza_root_sin_crear_health_json": "['check']"}),
    ("M20 — (H-1) una CLI del motor (jobs) pierde la guarda de root",
     CLI_JOBS, _m20_cli_jobs_sin_guarda, T_CLI,
     {"test_toda_cli_que_alcanza_estado_llama_a_la_guarda_canonica": "CLI SIN GUARDA",
      "test_N10_cada_cli_como_root_sale_con_4_sin_crear_nada[jobs]": "('jobs'"}),
    ("M21 — (H-1) glossary.db vuelve a nacer con la umask (0644)",
     GLOSSARY_STORE, _m21_glosario_con_la_umask, T_CLI,
     {"test_P8_glossary_por_el_camino_correcto_con_umask_022_crea_0700_0600": "0o644"}),
    ("M22 — (H-1) los escritores dejan de rechazar a root bajo el state root",
     SERVICE_STATE, _m22_sin_estrangulamiento_root, T_CLI,
     {"test_refuse_root_state_write_solo_actua_como_root_y_bajo_el_state_root": "DID NOT RAISE"}),
    ("M23 — (H-1) los directorios de estado vuelven a nacer con la umask (0755)",
     SERVICE_STATE, _m23_directorios_con_la_umask, T_CLI,
     {"test_ensure_private_dir_crea_cada_componente_0700_y_no_toca_lo_existente": "0o755"}),
    ("M24 — (R14) el temporal de health.json nace con la umask (0644) antes de publicarse",
     HEALTH_STORAGE, _m24_health_tmp_con_la_umask, T_VIEWER,
     {"test_R14_health_json_es_0600_ANTES_de_publicarse_con_umask_022": "0o644"}),
    # ---- ronda 2 · H-2 -------------------------------------------------------
    ("M25 — (H-2a) el reemplazo atomico endurece el perfil propio a 0600",
     VAULT_WRITER, _m25_reemplazo_no_conserva_el_modo, T_VAULT,
     {"test_H2a_perfil_propio_conserva_su_modo_y_grupo": "0o600"}),
    ("M26 — (H-2b) vuelve a apropiarse del perfil ajeno (rename en vez de en el sitio)",
     VAULT_WRITER, _m26_se_apropia_del_perfil_ajeno, T_VAULT,
     {"test_H2b_perfil_de_otro_dueno_escribible_se_escribe_en_el_sitio": "inodo/dueño/grupo/modo cambiaron"}),
    ("M27 — (H-2b) la siguiente escritura no restaura el respaldo de un SIGKILL",
     VAULT_WRITER, _m27_no_restaura_el_respaldo, T_RESP,
     {"test_SIGKILL_en_cada_punto_y_la_siguiente_escritura_converge[mitad]": "EscrituraRechazadaError"}),
    ("M28 — (H-2) los efimeros huerfanos de un SIGKILL no se limpian",
     VAULT_WRITER, _m28_no_limpia_huerfanos, T_VAULT,
     {"test_H2_los_efimeros_huerfanos_de_un_SIGKILL_se_limpian_en_la_siguiente_escritura": ".s9k-probe-"}),
    # ---- ronda 2 · C-1 ... C-7 -------------------------------------------------
    ("M29 — (C-1) <state>/backups con contenido ya no para en las precondiciones",
     SERVICE_STATE, _m29_validate_env_ignora_backups_en_el_state, T_R2,
     {"test_C1_backups_con_contenido_en_el_state_PARA_en_las_precondiciones": "OK"}),
    ("M30 — (C-1) S9K_BACKUP_ROOT dentro del state no se valida (solo el alias antiguo)",
     SERVICE_STATE, _m30_alias_backup_root_ignorado, T_R2,
     {"test_C1_la_raiz_de_backups_dentro_del_state_PARA_por_cualquiera_de_sus_dos_nombres[S9K_BACKUP_ROOT]": "OK"}),
    ("M31 — (C-2) sin pre-escaneo: se mueve antes de ver el symlink legacy",
     MIGRAR, _m31_sin_preescaneo, T_R2,
     {"test_C2_un_symlink_legacy_PARA_sin_mover_el_primer_fichero": "MOVIO ANTES DEL PRE-ESCANEO"}),
    ("M32 — (C-3) estado legacy en dos sitios con contenido DISTINTO se acepta en silencio",
     MIGRAR, _m32_duplicado_legacy_distinto_aceptado, T_R2,
     {"test_C3_estado_legacy_en_dos_sitios_con_contenido_distinto_PARA": "OK"}),
    ("M33 — (C-5) la migracion se apropia de un state root no dedicado (1777, ajeno)",
     MIGRAR, _m33_migracion_sin_state_root_dedicado, T_R2,
     {"test_C5_senuelo_del_revisor_raiz_1777_con_ficheros_ajenos_PARA_sin_tocar_nada": "C5 NO DEDICADO NO VISTO"}),
    ("M34 — (C-5) un state root con sticky bit pasa por dedicado",
     SERVICE_STATE, _m34_sticky_no_se_ve, T_DE,
     {"test_C5_inspect_dedicated_state_root_sticky_y_otros": "C5: sticky no visto"}),
    ("M35 — (C-4) el rollback automatico reactiva una release anterior a H-06",
     LIB_SH, _m35_rollback_sin_puerta_de_identidad, T_R2,
     {"test_C4_rollback_a_una_release_anterior_a_H06_NO_se_reactiva_y_para_los_servicios": "RC=0"}),
    ("M36 — (C-6) deploy no mira los drop-ins (la excepcion de tests entra por la puerta de atras)",
     LIB_SH, _m36_deploy_ignora_drop_ins, T_R2,
     {"test_C6_la_excepcion_en_un_drop_in_PARA": "RC=0"}),
    ("M37 — (C-6) el healthcheck no mira el Environment efectivo de las unidades",
     HEALTH_CHECKS, _m37_health_ignora_el_entorno_de_la_unidad, T_VIEWER,
     {"test_C6_el_healthcheck_es_UNHEALTHY_si_la_excepcion_esta_en_el_entorno_de_una_unidad": "HEALTHY"}),
    ("M38 — (C-7) una clave de identidad duplicada pasa el gate (M1 de linea duplicada)",
     SERVICE_STATE, _m38_identidad_duplicada_no_se_ve, T_R2,
     {"test_C7_el_gate_rechaza_identidad_y_privilegios_con_semantica_de_ultimo_valor[visor-dup-user]": "AssertionError: []"}),
    ("M39 — (R8) la unidad del visor gana AmbientCapabilities",
     U_VISOR, _m39_visor_con_ambient_capabilities, T_R2,
     {"test_C7_R8_R13_las_unidades_reales_no_tienen_hallazgos_de_identidad[visor]": "AmbientCapabilities"}),
    ("M40 — (R13) la unidad del worker con NoNewPrivileges=false",
     U_WORKER, _m40_worker_no_new_privileges_false, T_R2,
     {"test_C7_R8_R13_las_unidades_reales_no_tienen_hallazgos_de_identidad[worker]": "NoNewPrivileges"}),
    ("M41 — (C-7) ExecStart con prefijo '+' (privilegios completos) pasa el gate",
     SERVICE_STATE, _m41_prefijo_mas_aceptado, T_R2,
     {"test_C7_el_gate_rechaza_identidad_y_privilegios_con_semantica_de_ultimo_valor[visor-plus]": "AssertionError: []"}),
    # ---- ronda 2 · testigos de los mutantes supervivientes del revisor ---------
    ("M42 — (R2) la parada previa a migrar no para el worker",
     LIB_SH, _m42_r2_la_parada_no_para_el_worker, T_R2,
     {"test_R2_la_parada_para_visor_worker_y_healthcheck_y_lo_verifica": "PARADA NO VERIFICADA"}),
    ("M43 — (R3) la migracion aplica chmod pero no chown",
     MIGRAR, _m43_r3_chmod_sin_chown, T_R2,
     {"test_R3_la_migracion_hace_chown_de_cada_entrada_ajena_no_solo_chmod": "LCHOWN NO LLAMADO"}),
    ("M44 — (R10) probe_denied deja de anotar los ficheros legibles por otro usuario",
     SERVICE_STATE, _m44_r10_probe_denied_no_anota_ficheros, T_DE,
     {"test_R10_probe_denied_nombra_CADA_fichero_legible_no_solo_la_raiz": "R10: probe_denied no nombra"}),
    ("M45 — (R12) una ACL POSIX presente deja de ser un hallazgo",
     SERVICE_STATE, _m45_r12_acl_ignorada, T_DE,
     {"test_R12_una_ACL_presente_es_un_hallazgo_aunque_el_modo_sea_0600": "R12: ACL no detectada"}),
    # ---- ronda 2b · respaldo de la boveda (H-R2-1) y X* del revisor ------------
    ("M46 — (X2) el caso (b) no restaura el original tras un error a mitad",
     VAULT_WRITER, _m46_x2_no_restaura_tras_error, T_RESP,
     {"test_X2_un_error_a_mitad_de_escribir_restaura_el_original_en_el_sitio": "X2: EL ORIGINAL NO SE RESTAURO"}),
    ("M47 — (X6) se acepta un respaldo pendiente de OTRO usuario",
     VAULT_WRITER, _m47_x6_respaldo_de_otro_usuario, T_RESP,
     {"test_un_respaldo_no_fiable_NUNCA_se_restaura[de_otro_usuario]": "RESTAURACION A CIEGAS"}),
    ("M48 — (X3) el pre-escaneo de la migracion solo mira el primer nivel",
     MIGRAR, _m48_x3_preescaneo_primer_nivel, T_R2,
     {"test_X3_un_symlink_PROFUNDO_dentro_de_un_directorio_legacy_PARA_sin_mover_nada": "X3: MOVIO ANTES"}),
    ("M49 — (X4) release_entiende_la_identidad acepta una release sin unidad",
     "deploy/scripts/validate_deploy.sh", _m49_x4_release_sin_unidad, T_R2,
     {"test_X4_rollback_a_una_release_SIN_unidad_del_visor_NO_se_reactiva": "X4: SE REACTIVA"}),
    ("M50 — (H-R2-1) restauracion A CIEGAS: un perfil editado por el operador vuelve al respaldo",
     VAULT_WRITER, _m50_restauracion_a_ciegas, T_RESP,
     {"test_una_edicion_del_operador_tras_el_corte_NO_se_pierde[escrito]": "EDICION DEL OPERADOR PERDIDA",
      "test_un_respaldo_no_fiable_NUNCA_se_restaura[obsoleto_propio]": "RESTAURACION A CIEGAS"}),
    ("M51 — (C-5 2b) cualquier `lost+found` (otro dueño/modo) pasa por entrada del FS",
     SERVICE_STATE, _m51_lost_found_cualquiera, T_R2,
     {"test_C5_lost_found_solo_con_sus_atributos_exactos[lost+found-st1-False]": "assert True is False"}),
    # ---- ronda 2b (observaciones de la revision acotada) ------------------------
    ("M52 — (Y1) se acepta un sobre cuyo sha_original no cuadra",
     VAULT_WRITER, _m52_y1_sha_original_no_se_comprueba, T_RESP,
     {"test_Y1_un_sobre_cuyo_sha_original_no_cuadra_no_se_restaura": "Y1: SE RESTAURO UN SOBRE CON SHA FALSO"}),
    ("M53 — (Y2) «prefijo» degradado a «cualquier contenido mas corto»",
     VAULT_WRITER, _m53_y2_prefijo_degradado, T_RESP,
     {"test_Y2_una_edicion_del_operador_que_ACORTA_el_perfil_tras_un_corte_se_conserva": "Y2: EDICION CORTA DEL OPERADOR PERDIDA"}),
    ("M54 — (Y3) la limpieza de efimeros no mira el dueño",
     VAULT_WRITER, _m54_y3_limpieza_sin_dueno, T_RESP,
     {"test_Y3_la_limpieza_no_borra_un_efimero_AJENO_aunque_su_PID_este_muerto": "Y3: SE BORRO UN EFIMERO AJENO"}),
    ("M55 — (H-R2b-1) un corte DURANTE la restauracion deja la boveda en 409 permanente",
     VAULT_WRITER, _m55_no_reintenta_la_restauracion, T_RESP,
     {"test_H_R2b_1_un_SIGKILL_DURANTE_la_restauracion_no_deja_la_boveda_en_409_permanente": "H-R2b-1: 409 PERMANENTE"}),
    # ---- criterios del operador para la boveda externa (2026-11-15) -------------
    ("M56 — (criterio 7) VAULT READ_ONLY se reporta como AVAILABLE",
     HEALTH_CHECKS, _m56_read_only_como_available, T_CRIT,
     {"test_V7_READ_ONLY_existe_y_legible_pero_no_escribible[perfil]": "V7: READ_ONLY REPORTADO COMO AVAILABLE",
      "test_V7_STATE_y_VAULT_son_independientes[False-True]": "AVAILABLE"}),
    ("M57 — (criterio 7) VAULT UNAVAILABLE/READ_ONLY tumba la salud global (UNHEALTHY)",
     HEALTH_CHECKS, _m57_unavailable_tumba_la_salud, T_CRIT,
     {"test_V7_la_boveda_no_pone_UNHEALTHY_la_salud_global[inexistente]": "V7: LA BOVEDA TUMBA LA SALUD GLOBAL",
      "test_V7_la_boveda_no_pone_UNHEALTHY_la_salud_global[read_only]": "V7: LA BOVEDA TUMBA LA SALUD GLOBAL"}),
    ("M58 — (criterio 5) la boveda pasa a ser una ruta de estado de la autoridad",
     SERVICE_STATE, _m58_boveda_como_ruta_de_estado, T_VSTATE,
     {"test_V5_la_boveda_no_es_una_ruta_de_estado_de_la_autoridad": "V5: LA BOVEDA ES RUTA DE ESTADO"}),
    ("M59 — (criterio 6) la copia deja de declarar que NO incluye la boveda",
     "deploy/scripts/backup.sh", _m59_backup_no_declara_la_boveda, T_VSTATE,
     {"test_V6_la_propuesta_de_backup_lo_declara_y_no_lee_la_boveda": "V6: LOS METADATOS DE LA COPIA NO LO DICEN"}),
    ("M60 — (criterio 8) la aplicacion «repara» la carpeta de la boveda (chmod)",
     VAULT_WRITER, _m60_la_aplicacion_repara_la_carpeta, T_CRIT,
     {"test_V8_tras_cada_caso_la_boveda_conserva_dueno_grupo_modo_e_inodo[escribible]":
      "V8: LA APLICACION CAMBIO PERMISOS",
      "test_V8_el_escritor_de_la_boveda_no_tiene_camino_hacia_root": "chmod"}),
    # ---- B-1 (revision acotada n.º 3): el healthcheck mide desde un sandbox ------
    ("M61 — (B-1) el check de la boveda ignora la declaracion del sandbox (falso READ_ONLY)",
     HEALTH_CHECKS, _m61_el_check_ignora_el_sandbox, T_CRIT,
     {"test_B1_con_la_declaracion_del_sandbox_NUNCA_afirma_READ_ONLY_ni_UNAVAILABLE[perfil_0444]":
      "B-1: FALSO READ_ONLY DESDE EL SANDBOX",
      "test_B1_con_la_declaracion_del_sandbox_NUNCA_afirma_READ_ONLY_ni_UNAVAILABLE[inexistente]":
      "B-1: FALSO UNAVAILABLE DESDE EL SANDBOX",
      "test_B1_los_cuatro_estados_de_VAULT_HEALTH[UNMEASURABLE]": "B-1: UNMEASURABLE REPORTADO COMO READ_ONLY"}),
    ("M62 — (B-1) la unidad del healthcheck tiene sandbox pero no lo declara",
     U_HEALTH, _m62_la_unidad_no_declara_el_sandbox, T_CRIT,
     {"test_B1_la_declaracion_va_atada_al_sandbox_de_la_unidad_canonica_y_el_visor_no_la_hereda":
      "B-1: SANDBOX"}),
    ("M63 — (B-1) STATE_RUNTIME no medido (otra identidad) se presenta como medido",
     HEALTH_CHECKS, _m63_state_runtime_no_medido_como_ok, T_CRIT,
     {"test_B1_STATE_RUNTIME_sin_la_identidad_del_servicio_es_UNKNOWN_nunca_OK":
      "B-1: STATE_RUNTIME NO MEDIDO PRESENTADO COMO"}),
    ("M64 — (B-1) STATE_VALIDATION vuelve a presentarse como «STATE OK» (inspeccion)",
     HEALTH_CHECKS, _m64_state_validation_como_inspeccion, T_CRIT,
     {"test_B1_STATE_VALIDATION_no_se_presenta_como_inspeccion_completa": "STATE OK: estado inspeccionado"}),
    # ---- B2 (deudas P2/P3): D-8 restos `.migrando-*` y D-2 declaracion del sandbox --------
    ("MB2-1 — (D-8) un resto no demostrable se retira igualmente (podria ser el unico ejemplar)",
     MIGRAR, _mb2_1_resto_sin_demostrar, T_B2_D8,
     {"test_D8_resto_con_contenido_que_no_se_demuestra_redundante_PARA_y_no_se_toca": "NO PARO"}),
    ("MB2-2 — (D-8) la migracion no mira los restos de una ejecucion interrumpida",
     MIGRAR, _mb2_2_sin_tratar_restos, T_B2_D8,
     {"test_D8_SIGKILL_real_deja_un_resto_y_la_siguiente_ejecucion_lo_retira_y_lo_dice": "SIN LINEA RESTO",
      "test_D8_resto_con_contenido_que_no_se_demuestra_redundante_PARA_y_no_se_toca": "NO PARO"}),
    ("MB2-3 — (D-8) otra migracion VIVA dueña del temporal se ignora",
     MIGRAR, _mb2_3_ignora_otra_migracion_viva, T_B2_D8,
     {"test_D8_otra_migracion_viva_dueña_del_resto_PARA": "NO PARO"}),
    ("MB2-4 — (D-8) un temporal de dueño ajeno se retira",
     MIGRAR, _mb2_4_ignora_el_dueno, T_B2_D8,
     {"test_D8_resto_de_dueno_ajeno_PARA": "NO PARO"}),
    ("MB2-5 — (D-8) «es prefijo» siempre cierto: se retira contenido que NO es copia",
     MIGRAR, _mb2_5_prefijo_siempre_cierto, T_B2_D8,
     {"test_D8_resto_con_contenido_que_no_se_demuestra_redundante_PARA_y_no_se_toca": "NO PARO",
      "test_D8_el_stop_no_revela_contenido_del_resto": "NO PARO"}),
    ("MB2-6 — (D-8) el arranque deja de nombrar el resto de migracion en su diagnostico",
     SERVICE_STATE, _mb2_6_arranque_sin_pista_del_resto, T_B2_D8,
     {"test_D8_el_diagnostico_de_arranque_nombra_el_resto": "resto de una migracion interrumpida"}),
    ("MB2-7 — (D-2) validate-env deja pasar la declaracion del sandbox en viewer.env/worker.env",
     SERVICE_STATE, _mb2_7_validate_env_ignora_la_declaracion, T_B2_D2,
     {"test_D2_validate_env_rechaza_la_declaracion_y_nombra_variable_y_donde_se_permite[viewer]": "NO RECHAZA la declaracion",
      "test_D2_validate_env_rechaza_la_declaracion_y_nombra_variable_y_donde_se_permite[worker]": "NO RECHAZA la declaracion"}),
    ("MB2-8 — (D-2) la unidad del visor/worker se trata como la del healthcheck",
     SERVICE_STATE, _mb2_8_unidad_de_visor_pasa_como_healthcheck, T_B2_D2,
     {"test_D2_una_unidad_de_visor_o_worker_con_la_declaracion_se_rechaza[viewer-unidad0]": "NO dice que solo es legitima",
      "test_D2_una_unidad_de_visor_o_worker_con_la_declaracion_se_rechaza[worker-unidad1]": "NO dice que solo es legitima"}),
    ("MB2-9 — (D-2) el sandbox de ficheros nunca se detecta",
     SERVICE_STATE, _mb2_9_sandbox_siempre_vacio, T_B2_D2,
     {"test_D2_las_unidades_canonicas_cumplen": "NO tiene sandbox",
      "test_D2_efectivo_la_unidad_del_healthcheck_con_declaracion_y_sandbox_pasa": "RC=1"}),
    ("MB2-10 — (D-2) un EnvironmentFile compartido puede llevar la declaracion",
     LIB_SH, _mb2_10_envfile_compartido_permitido, T_B2_D2,
     {"test_D2_efectivo_EnvironmentFile_compartido_con_la_declaracion_PARA_tambien_en_el_healthcheck": "RC=0"}),
    ("MB2-11 — (D-2) la declaracion del healthcheck ya no exige sandbox efectivo",
     LIB_SH, _mb2_11_sin_exigir_sandbox_efectivo, T_B2_D2,
     {"test_D2_efectivo_healthcheck_con_declaracion_y_sin_sandbox_efectivo_PARA": "RC=0"}),
    ("MB2-12 — (D-2) toda unidad se trata como la del healthcheck (Environment efectivo)",
     LIB_SH, _mb2_12_todo_es_healthcheck, T_B2_D2,
     {"test_D2_efectivo_Environment_de_visor_o_worker_con_la_declaracion_PARA[s9-knowledge-viewer.service]": "RC=0",
      "test_D2_efectivo_Environment_de_visor_o_worker_con_la_declaracion_PARA[s9-knowledge-worker.service]": "RC=0"}),
    ("MB2-13 — (D-2) validate_deploy.sh no pasa el rol a la autoridad",
     "deploy/scripts/validate_deploy.sh", _mb2_13_validate_deploy_sin_rol, T_B2_D2,
     {"test_D2_validate_deploy_sh_pasa_el_rol_a_la_autoridad": "(0,"}),
    # ---- secretos: UNA politica de lectura (autoridad) ------------------------------------
    ("MB2-S1 — (SECRETO) se vuelve a rechazar el 0640 root:s9knowledge que deja el despliegue",
     SERVICE_STATE, _mb2_s1_rechaza_0640, T_B2_SEC,
     {"test_politica_acepta[416-0-4242]": "OTROS", "test_COSTURA_el_modo_y_el_dueno_que_deja_preparar_secretos_los_acepta_el_lector": "OTROS",
      "test_read_secret_acepta_root_grupo_de_servicio_0640": "OTROS"}),
    ("MB2-S2 — (SECRETO) la politica acepta que el grupo ESCRIBA el secreto",
     SERVICE_STATE, _mb2_s2_acepta_escritura_de_grupo, T_B2_SEC,
     {"test_politica_rechaza[432-0-4242-ESCRIBIR]": "no detecta ESCRIBIR"}),
    ("MB2-S3 — (SECRETO) la politica acepta un grupo ajeno con bits de grupo",
     SERVICE_STATE, _mb2_s3_acepta_grupo_ajeno, T_B2_SEC,
     {"test_politica_rechaza[416-0-4343-root:s9knowledge]": "no detecta root:s9knowledge"}),
    ("MB2-S4 — (SECRETO) el lector recupera su propia cifra (rechaza todo bit de grupo)",
     DRIVER_NEO4J, _mb2_s4_lector_con_su_propia_cifra, T_B2_SEC,
     {"test_read_secret_acepta_root_grupo_de_servicio_0640": "grupo",
      "test_COSTURA_el_lector_no_conserva_su_propia_cifra_de_modos": "S_IRWXG"}),
    ("MB2-S5 — (SECRETO) la politica acepta un secreto vacio",
     SERVICE_STATE, _mb2_s5_acepta_vacio, T_B2_SEC,
     {"test_politica_rechaza_vacio_y_no_regular": "no detecta vacio"}),
    # ---- RC1 (B3): parar siempre / validar antes de parar ------------------------
    ("RC1-M1 — (RC1-06) el stop vuelve a depender de is-active",
     LIB_SH, _rc1_m1_stop_solo_si_is_active, T_RC106,
     {"test_RC106_B1_unidad_en_bucle_se_para_aunque_no_este_is_active": "RC1-06: NO SE EMITIO STOP"}),
    ("RC1-M2 — (RC1-05) el BLOCK de detect_state no se aplica antes de parar",
     DEPLOY_SH, _rc1_m2_sin_gate_de_decision_antes_de_parar, T_RC105,
     {"test_RC105_B1_block_de_fresh_sobre_instalacion_con_usuarios_no_para_nada": "RC1-05: LA PARADA OCURRIO ANTES DEL BLOCK"}),
    ("RC1-M3 — (RC1-03/04) el bloque 2c se ejecuta despues de parar (3b)",
     DEPLOY_SH, _rc1_m3_2c_despues_de_3b, T_RC10304,
     {"test_RC103_O1_el_orden_global_de_deploy_sh": "RC1-03/04: ORDEN GLOBAL ROTO"}),
    # ---- deudas de salud (carril b1-salud) ----------------------------------------
    ("M65 — (D-1) ENOENT al inspeccionar una entrada ya listada vuelve a ser hallazgo (falso UNHEALTHY)",
     SERVICE_STATE, _m65_d1_enoent_del_stat_es_hallazgo, T_D1,
     {"test_D1_sidecar_desaparecido_entre_scandir_y_stat_no_es_hallazgo": "D-1: FALSO HALLAZGO POR FICHERO EFIMERO",
      "test_D1_check_state_runtime_con_carrera_es_HEALTHY_y_con_modo_malo_sigue_UNHEALTHY":
      "D-1: STATE_RUNTIME FALSO UNHEALTHY"}),
    ("M66 — (D-1) un subdirectorio que desaparece antes de abrirlo vuelve a ser hallazgo",
     SERVICE_STATE, _m66_d1_subdirectorio_desaparecido_es_hallazgo, T_D1,
     {"test_D1_subdirectorio_desaparecido_antes_de_abrirlo_no_es_hallazgo": "D-1: FALSO HALLAZGO POR SUBDIRECTORIO"}),
    ("M67 — (D-4a) el sondeo de la boveda pierde su tiempo maximo (un NFS caido cuelga el health)",
     HEALTH_CHECKS, _m67_d4_sin_tiempo_maximo, T_D4,
     {"test_D4a_un_montaje_colgado_no_cuelga_el_health_y_dice_sin_respuesta": "D-4: EL SONDEO DE LA BOVEDA COLGO"}),
    ("M68 — (D-4a) cada peticion lanza su propio sondeo aunque el anterior siga colgado (fuga de hilos)",
     HEALTH_CHECKS, _m68_d4_un_sondeo_por_peticion, T_D4,
     {"test_D4a_no_se_acumulan_hilos_mientras_el_montaje_sigue_colgado": "D-4: SE LANZO OTRO SONDEO"}),
    ("M69 — (D-4b) AVAILABLE vuelve a afirmar escritura sin decir que solo son permisos",
     HEALTH_CHECKS, _m69_d4_available_afirma_escritura, T_D4,
     {"test_D4b_AVAILABLE_no_afirma_una_escritura_que_no_se_ha_probado": "D-4: AVAILABLE AFIRMA MAS DE LO MEDIDO"}),
    # ---- bóveda por rclone como el usuario de servicio + SilverBullet retirado ----
    ("MB-1 — (BÓVEDA) una unidad con --allow-other se pasa al servicio",
     BOVEDA_PY, _mb1_allow_other_aceptado, T_BOVEDA,
     {"test_una_unidad_que_el_contrato_prohibe_no_se_pasa_al_servicio[allow-other]": "PASADA AL SERVICIO",
      "test_validar_rechaza_un_dropin_que_rompe_el_contrato[allow-other]": "DROPIN_MALO_ACEPTADO"}),
    ("MB-2 — (BÓVEDA) --read-only deja de ser obligatorio",
     BOVEDA_PY, _mb2_read_only_opcional, T_BOVEDA,
     {"test_una_unidad_que_el_contrato_prohibe_no_se_pasa_al_servicio[sin-read-only]": "PASADA AL SERVICIO",
      "test_validar_rechaza_un_dropin_que_rompe_el_contrato[sin-read-only]": "DROPIN_MALO_ACEPTADO"}),
    ("MB-3 — (BÓVEDA) el drop-in vuelve a montar como root (User=root)",
     BOVEDA_PY, _mb3_dropin_como_root, T_BOVEDA,
     {"test_el_dropin_hace_el_mismo_montaje_como_el_usuario_de_servicio": "MISMO_MONTAJE"}),
    ("MB-4 — (BÓVEDA) el drop-in pone NoNewPrivileges=yes (fusermount3 setuid no funcionaria)",
     BOVEDA_PY, _mb4_no_new_privileges, T_BOVEDA,
     {"test_el_dropin_hace_el_mismo_montaje_como_el_usuario_de_servicio": "MISMO_MONTAJE"}),
    ("MB-5 — (BÓVEDA) la verificacion por efecto acepta un montaje rw",
     LIB_SH, _mb5_montaje_rw_aceptado, T_BOVEDA,
     {"test_la_verificacion_por_efecto_falla_con_su_causa[rw]": "BOVEDA_MAL_VERIFICADA"}),
    ("MB-6 — (SILVERBULLET) un contenedor de SilverBullet deja de avisarse",
     LIB_SH, _mb6_silverbullet_sin_aviso, T_BOVEDA,
     {"test_los_restos_de_silverbullet_se_avisan_sin_bloquear": "SILVERBULLET_SIN_AVISO"}),
    ("MB-7 — (BÓVEDA) el paso 5c de deploy.sh deja de parar si el montaje falla",
     DEPLOY_SH, _mb7_paso_5c_sin_die, T_BOVEDA,
     {"test_deploy_monta_la_boveda_en_el_paso_5c_y_para_si_falla": "PASO_5C"}),
    ("MB-8 — (BÓVEDA 5c) el drop-in vuelve a conservar el --log-file de root (rclone muere como el servicio)",
     BOVEDA_PY, _mb8_log_file_conservado, T_BOVEDA,
     {"test_el_log_file_de_root_no_pasa_al_servicio[separado]": "LOG_FILE_CONSERVADO",
      "test_el_log_file_de_root_no_pasa_al_servicio[con-igual]": "LOG_FILE_CONSERVADO"}),
    ("MB-9 — (BÓVEDA 5c) deploy.sh se salta la validación previa del paso 2e",
     DEPLOY_SH, _mb9_validacion_previa_saltada, T_BOVEDA,
     {"test_la_validacion_previa_va_antes_de_parar_nada_y_para_con_die": "VALIDACION_PREVIA_SALTADA"}),
    ("MB-10 — (BÓVEDA 5c) la validación previa deja de probar `rclone lsd` como el servicio",
     LIB_SH, _mb10_sin_lsd, T_BOVEDA,
     {"test_la_validacion_previa_da_BLOCK_con_su_causa_y_no_para_nada[lsd-falla]": "VALIDACION_PREVIA"}),
    ("MB-11 — (BÓVEDA 5c) el dry-run deja de ejecutar 5c en modo generar y validar",
     DEPLOY_SH, _mb11_dry_run_sin_5c, T_BOVEDA,
     {"test_el_dry_run_ejecuta_5c_en_modo_generar_y_validar": "DRY_RUN_SIN_5C"}),
    ("MB-12 — (BÓVEDA 5c) un fallo aplicando ya no devuelve la unidad a como estaba",
     LIB_SH, _mb12_sin_vuelta_atras, T_BOVEDA,
     {"test_si_5c_falla_aplicando_la_unidad_vuelve_a_como_estaba[montaje-rw-sin-dropin-previo]": "SIN_VUELTA_ATRAS",
      "test_si_5c_falla_aplicando_la_unidad_vuelve_a_como_estaba[rclone-no-arranca-con-dropin-previo]":
          "SIN_VUELTA_ATRAS"}),
    ("MB-13 — (BÓVEDA 5c) si 5c falla, visor y worker no vuelven a la release anterior",
     DEPLOY_SH, _mb13_sin_reanudar, T_BOVEDA,
     {"test_si_5c_falla_visor_y_worker_vuelven_a_la_release_anterior_antes_del_die": "SIN_REANUDAR"}),
    # ---- bóveda de solo lectura POR CONTRATO (5c): HEALTHY con nota ------------------
    ("MV-1 — el contrato de solo lectura se ignora: la bóveda 5c sana sale DEGRADED",
     HEALTH_CHECKS, _mv1_contrato_ignorado, T_CRIT,
     {"test_V7_solo_lectura_por_contrato_es_HEALTHY_con_la_nota": "V7: SOLO LECTURA POR CONTRATO DEGRADADA",
      "test_V7_solo_lectura_por_contrato_sin_juegos_tambien_es_HEALTHY":
          "V7: SOLO LECTURA POR CONTRATO DEGRADADA"}),
    ("MV-2 — cualquier READ_ONLY cuenta como contrato (una avería de permisos sale HEALTHY)",
     HEALTH_CHECKS, _mv2_todo_read_only_es_contrato, T_CRIT,
     {"test_V7_READ_ONLY_por_permisos_en_un_FS_escribible_sigue_DEGRADED[perfil]":
          "V7: READ_ONLY POR PERMISOS TAPADO COMO CONTRATO",
      "test_V7_READ_ONLY_por_permisos_en_un_FS_escribible_sigue_DEGRADED[carpeta]":
          "V7: READ_ONLY POR PERMISOS TAPADO COMO CONTRATO"}),
    ("MV-3 — el contrato se deduce del permiso, no de la marca del montaje",
     HEALTH_CHECKS, _mv3_contrato_por_permiso, T_CRIT,
     {"test_V7_el_contrato_es_la_marca_del_montaje_no_un_permiso":
          "V7: UN PERMISO CONFUNDIDO CON EL CONTRATO DEL MONTAJE"}),
    # --- Copia automática instalada por el despliegue ---------------------------
    ("MC-1 — el timer de la copia cae dentro de la ventana 01:30-03:45 del hipervisor",
     BACKUP_TIMER, _mc1_timer_en_la_ventana, T_COPIA,
     {"test_el_timer_cae_fuera_de_la_ventana_del_hipervisor": "TIMER EN LA VENTANA"}),
    ("MC-2 — la copia abre las bases SQLite vivas como root (sin runuser, TD-H06-01)",
     BACKUP_SH, _mc2_sqlite_como_root, T_COPIA,
     {"test_las_bases_las_abre_el_usuario_de_servicio": "BASES COPIADAS SIN RUNUSER"}),
    ("MC-3 — un neo4j.dump vacío se publica como copia completa",
     BACKUP_SH, _mc3_dump_vacio_aceptado, T_COPIA,
     {"test_sin_dump_de_neo4j_no_se_publica_nada[vacio]": "COPIA SIN NEO4J PUBLICADA COMO COMPLETA"}),
    ("MC-4 — los ficheros de la copia no se dejan en 0600 (el dump de docker queda 0644)",
     BACKUP_SH, _mc4_ficheros_sin_0600, T_COPIA,
     {"test_dueno_el_usuario_de_servicio_directorios_0700_y_ficheros_0600": "PERMISOS DE LA COPIA"}),
    ("MC-5 — la retención acepta cualquier cuota (sin cota)",
     BACKUP_PY, _mc5_retencion_sin_cota, T_COPIA,
     {"test_una_cuota_absurda_falla_sin_borrar_y_con_la_copia_publicada": "RETENCION SIN COTA"}),
    ("MC-6 — la retención deja de proteger la copia más reciente",
     BACKUP_PY, _mc6_la_mas_reciente_no_se_protege, T_RET,
     {"test_conserva_siempre_la_copia_mas_reciente_aunque_las_cuotas_sean_cero":
          "RETENCION BORRA LA MAS RECIENTE"}),
    ("MC-7 — el paso 16a instala las unidades pero no habilita el timer",
     LIB_SH, _mc7_timer_instalado_sin_habilitar, T_COPIA,
     {"test_el_despliegue_instala_y_habilita_el_timer": "TIMER NO HABILITADO"}),
    ("MC-8 — el despliegue traga que el timer no quede programado",
     DEPLOY_SH, _mc8_despliegue_traga_el_fallo, T_COPIA,
     {"test_un_timer_que_no_queda_habilitado_hace_fallar_el_despliegue":
          "TIMER NO HABILITADO DADO POR BUENO"}),
    ("MC-9 — un fallo a medias deja el temporal en la raíz de copias",
     BACKUP_SH, _mc9_fallo_deja_el_temporal, T_COPIA,
     {"test_sin_dump_de_neo4j_no_se_publica_nada[sin_dump]": "TEMPORAL ABANDONADO"}),
]


def _seleccion() -> tuple:
    """`--solo PREFIJO`: solo las mutaciones cuyo nombre empieza asi (y los testigos que usan)."""
    args = sys.argv[1:]
    if "--solo" not in args:
        return MUTACIONES, TESTIGOS
    prefijo = args[args.index("--solo") + 1]
    muts = [m for m in MUTACIONES if m[0].startswith(prefijo)]
    testigos = [t for t in TESTIGOS if any(m[3] == t for m in muts)]
    return muts, testigos


def main() -> int:
    if "--solo-aplicar" in sys.argv[1:]:
        return _solo_aplicar()
    mutaciones, testigos = _seleccion()
    inicio = time.monotonic()
    if not _arbol_limpio_tracked():
        print("ABORTA: el árbol tracked no está limpio. Commitea antes de calibrar "
              "(la restauración escribe sobre el fichero).")
        return 2

    # Base: cada testigo en su propio proceso. Se admiten skips (setfacl, root...) pero
    # tiene que haberse EJECUTADO algo y sin errores ni rojos.
    for testigo in testigos:
        rc, salida = _correr(testigo)
        cifras = _recuento(salida)
        if rc != 0 or not _ejecutado_de_verdad(cifras, permite_skip=True):
            print("ABORTA: el testigo %s no está verde y ejecutado en la base "
                  "(PYTEST_RC=%s, cifras=%s)" % (testigo, rc, cifras))
            print(salida[-3000:])
            return 2
        print("BASE %-62s PYTEST_RC=%s cifras=%s" % (testigo, rc, cifras))
    print()

    veredictos = []
    for nombre, fichero, mutador, testigo, esperadas in mutaciones:
        f = RAIZ / fichero
        original = f.read_text(encoding="utf-8")
        mutado = mutador(original)
        if mutado is None or mutado == original or not _valido(fichero, mutado):
            print("### %s\n  DETECTOR ROTO: la mutación no se pudo aplicar sobre %s "
                  "(ancla ausente/ambigua o resultado inválido). Un verde aquí "
                  "sería FALSO.\n" % (nombre, fichero))
            veredictos.append((nombre, "DETECTOR ROTO"))
            continue
        try:
            f.write_text(mutado, encoding="utf-8")
            rc_mut, salida_mut = _correr(testigo, list(esperadas))
        finally:
            f.write_text(original, encoding="utf-8")
            _purgar_pycache()
        cifras_mut = _recuento(salida_mut)
        fallos = _fallos(salida_mut)
        causas = {p: (p in fallos and frag in fallos[p]) for p, frag in esperadas.items()}
        limpio = _arbol_limpio_tracked()
        rc_post, salida_post = _correr(testigo, list(esperadas))
        cifras_post = _recuento(salida_post)

        print("### %s" % nombre)
        print("  fichero              : %s" % fichero)
        print("  testigo              : %s" % testigo)
        print("  PYTEST_RC mutado     : %s  (esperado != 0)" % rc_mut)
        print("  cifras mutado        : %s  (errores esperados 0)" % cifras_mut)
        print("  pruebas en rojo      : %s" % sorted(fallos))
        for p, ok in causas.items():
            print("  causa %s %s: esperado %r -> %r" % (
                "OK " if ok else "MAL", p, esperadas[p], fallos.get(p, "(no falló)")[:300]))
        print("  restaurado (tracked limpio): %s" % limpio)
        print("  restaurado (PYTEST_RC post): %s, cifras %s" % (rc_post, cifras_post))
        ok = (rc_mut != 0 and _ejecutado_de_verdad(cifras_mut, permite_skip=True)
              and cifras_mut.get("error", 0) == 0 and all(causas.values())
              and limpio and rc_post == 0 and _ejecutado_de_verdad(cifras_post, permite_skip=True))
        print("  VEREDICTO            : %s\n" % ("CALIBRADA" if ok else "NO CALIBRADA"))
        veredictos.append((nombre, "CALIBRADA" if ok else "NO CALIBRADA"))

    print("=" * 70)
    for nombre, v in veredictos:
        print("  %-14s %s" % (v, nombre))
    total = sum(1 for _, v in veredictos if v == "CALIBRADA")
    print("  TOTAL: %d/%d  (%.0f s)" % (total, len(mutaciones), time.monotonic() - inicio))
    return 0 if total == len(mutaciones) else 1


def _solo_aplicar() -> int:
    """Comprueba SOLO que cada ancla se aplica y deja un fichero válido (sin pytest)."""
    malas = []
    for nombre, fichero, mutador, _testigo, _esperadas in MUTACIONES:
        original = (RAIZ / fichero).read_text(encoding="utf-8")
        mutado = mutador(original)
        bien = mutado is not None and mutado != original and _valido(fichero, mutado)
        print("%-14s %s" % ("APLICA" if bien else "DETECTOR ROTO", nombre))
        if not bien:
            malas.append(nombre)
    print("TOTAL: %d/%d anclas aplicables" % (len(MUTACIONES) - len(malas), len(MUTACIONES)))
    return 0 if not malas else 1


if __name__ == "__main__":
    sys.exit(main())
