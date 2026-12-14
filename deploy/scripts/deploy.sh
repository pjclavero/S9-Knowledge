#!/usr/bin/env bash
# deploy.sh — despliegue reproducible de S9 Knowledge con CONTINUIDAD DE ESTADO.
#
# Uso: deploy.sh --environment <lab|production> --release-ref <commit|tag|branch>
#                [--confirm | --confirm-production] [--dry-run]
#                [--mode upgrade|fresh] [--autorizar-creacion-review-db]
#
# Por defecto: DRY-RUN. Sin --confirm (lab) o --confirm-production (producción)
# no se aplica ningún cambio: 0 archivos, 0 migraciones, 0 cambios de symlink,
# 0 daemon-reload, 0 reinicios.
#
# Orden de activación (obligatorio, corrección RC1):
#   1 lock - 2 verificar release (2b/2c: precondiciones y configuración, ANTES de parar) -
#   3 detectar layout (y aplicar su BLOCK) - 4 migrar/validar estado -
#   5 validar continuidad - 6 validar viewer.env y worker.env - 7 validar unidades -
#   8 respaldar unidad instalada - 9 instalar unidad nueva - 10 systemd-analyze -
#   11 daemon-reload solo si cambió - 12 current atómico - 13 reiniciar afectados -
#   14 comprobar commit ejecutado - 15 comprobar admin y jobs - 16 healthcheck -
#   17 liberar lock.
#
# NO despliega automáticamente. NO contiene secretos (van en /etc/s9-knowledge/*.env).
# shellcheck shell=bash
set -Eeuo pipefail

# S9K_VALIDACION_PREVIA es de USO INTERNO (la fija el paso 2c sólo para la llamada a
# `validar_configuracion_antes_de_parar`). Si el operador la tuviera exportada, el paso 6 se
# saltaría la comprobación del MODO del secreto: se descarta aquí, antes de cargar nada.
unset S9K_VALIDACION_PREVIA

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/scripts/lib.sh
source "${HERE}/lib.sh"
# shellcheck source=deploy/scripts/validate_deploy.sh
source "${HERE}/validate_deploy.sh"

# ---------------------------------------------------------------------------
# Valores por defecto
# ---------------------------------------------------------------------------
ENVIRONMENT=""
RELEASE_REF=""
DRY_RUN=1
MODE="upgrade"
# C1 · H-04/H-18: excepcion EXPLICITA para un UPGRADE sin almacen de revision
# (instalacion que nunca abrio la revision). NO es un --force: solo vale con el
# almacen realmente AUSENTE y sin candidata legacy con decisiones. Ver
# `review_store.py` y deploy/README.md.
AUTORIZAR_CREACION_REVIEW_DB=0
_CLEANUP_TMPDIR=""

# Rutas del layout LEGACY (solo lectura; nunca se modifican).
LEGACY_ROOT="/opt/knowledge-services/s9-knowledge-repo"
LEGACY_AUTH_DB="${S9K_LEGACY_AUTH_DB:-${LEGACY_ROOT}/viewer/state/auth.db}"
LEGACY_JOBS_DB="${S9K_LEGACY_JOBS_DB:-${LEGACY_ROOT}/viewer/state/jobs.db}"
NEW_AUTH_DB="${S9K_STATE_ROOT}/auth/auth.db"
# B3 · H-37: la ruta de `jobs.db` del despliegue la decide `job_store` (UNA
# autoridad), no un literal de este guion. Solo stdlib: no necesita venv.
JOB_STORE_PY="${HERE}/../../data-engine/app/jobs/job_store.py"
NEW_JOBS_DB="$(python3 "${JOB_STORE_PY}" --ruta-despliegue --state-root "${S9K_STATE_ROOT}")" \
    || die "job_store no resolvió la ruta de jobs.db del despliegue"
VIEWER_ENV="${S9K_CONFIG_ROOT}/viewer.env"
UNIT_DEST="/etc/systemd/system/s9-knowledge-viewer.service"
# B3 · H-02: el worker de la cola, como SERVICIO. Una sola plantilla de unidad
# (data-engine/systemd/), la misma que instala el rol Ansible `systemd`.
WORKER_UNIT_NAME="s9-knowledge-worker.service"
WORKER_UNIT_DEST="/etc/systemd/system/${WORKER_UNIT_NAME}"
# H-06 + H-08: el healthcheck también corre como el usuario de servicio. Su
# unidad la instala el rol Ansible `healthchecks`; si YA está instalada, este
# guion la mantiene alineada con la release (misma identidad) en los pasos 8-9.
HEALTH_UNIT_DEST="/etc/systemd/system/${HEALTH_UNIT_NAME}"
# H-06 + H-08: UNA autoridad de identidad (service_state.py). Ni www-data, ni
# root, ni una cifra repetida aquí: se PIDE.
SERVICE_USER="$(servicio_cifra service_user)" || die "la autoridad de identidad (service_state.py) no respondió"
SERVICE_GROUP="$(servicio_cifra service_group)" || die "la autoridad de identidad (service_state.py) no respondió"

usage() {
    cat <<USAGE
uso: deploy.sh --environment <lab|production> --release-ref <ref>
               [--confirm | --confirm-production] [--dry-run] [--mode upgrade|fresh]
               [--autorizar-creacion-review-db]
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --environment)        ENVIRONMENT="$2"; shift 2 ;;
        --release-ref)        RELEASE_REF="$2"; shift 2 ;;
        --mode)               MODE="$2"; shift 2 ;;
        --confirm)            DRY_RUN=0; shift ;;
        --confirm-production) DRY_RUN=0; shift ;;
        --dry-run)            DRY_RUN=1; shift ;;
        --autorizar-creacion-review-db) AUTORIZAR_CREACION_REVIEW_DB=1; shift ;;
        -h|--help)            usage; exit 0 ;;
        *) die "argumento desconocido: $1" ;;
    esac
done

[ -n "${ENVIRONMENT}" ] || { usage; die "--environment es obligatorio"; }
[ -n "${RELEASE_REF}" ] || { usage; die "--release-ref es obligatorio"; }
case "${ENVIRONMENT}" in lab|production) ;; *) die "entorno inválido: '${ENVIRONMENT}'";; esac
case "${MODE}" in upgrade|fresh) ;; *) die "modo inválido: '${MODE}'";; esac
export S9K_ENVIRONMENT="${ENVIRONMENT}"

_trap_cleanup() {
    local exit_code=$?
    if [ -n "${_CLEANUP_TMPDIR}" ] && [ -d "${_CLEANUP_TMPDIR}" ]; then
        rm -rf "${_CLEANUP_TMPDIR}"
    fi
    [ "${exit_code}" -ne 0 ] && err "deploy.sh salió con código ${exit_code}"
    return 0
}
trap '_trap_cleanup' EXIT

# En dry-run, `run` solo describe; en apply, ejecuta.
run() {
    if [ "${DRY_RUN}" -eq 0 ]; then log "- $*"; "$@"; else info "(dry-run) $*"; fi
}

log "=== DEPLOY S9 Knowledge (continuidad de estado) ==="
log "    entorno=${ENVIRONMENT} ref=${RELEASE_REF} modo=${MODE} $([ "${DRY_RUN}" -eq 1 ] && echo DRY-RUN || echo APLICAR)"
[ "${DRY_RUN}" -eq 1 ] && warn "DRY-RUN: no se modificará nada."

# En lab se admiten branches como ref; en producción solo tags deploy-* o SHA.
ALLOW_BRANCH_ARGS=()
[ "${ENVIRONMENT}" = "lab" ] && ALLOW_BRANCH_ARGS=(--allow-branch)

# Resolver commit + release id (sin efectos secundarios). La resolución
# definitiva (con fetch) ocurre en el paso 2 sobre la copia nueva; aquí solo se
# intenta resolver en LOCAL para nombrar la release. resolve_release_commit
# emite EXCLUSIVAMENTE un SHA en stdout (o nada + rc!=0): nunca duplica el ref.
RESOLVED_COMMIT="${RELEASE_REF}"
SHORT_COMMIT="${RELEASE_REF:0:7}"
if [ -d "${S9K_ROOT}/current/.git" ] || [ -d "${S9K_ROOT}/.git" ]; then
    _git_dir="${S9K_ROOT}/current"; [ -d "${_git_dir}/.git" ] || _git_dir="${S9K_ROOT}"
    if _resolved="$(resolve_release_commit "${RELEASE_REF}" --work-dir "${_git_dir}" "${ALLOW_BRANCH_ARGS[@]}" 2>/dev/null)"; then
        RESOLVED_COMMIT="${_resolved}"
        SHORT_COMMIT="${_resolved:0:7}"
    fi
fi
TS="$(date -u '+%Y%m%d-%H%M%S')"
RELEASE_ID="${SHORT_COMMIT}-${TS}"
RELEASE_DIR="${S9K_ROOT}/releases/${RELEASE_ID}"
log "    release_id=${RELEASE_ID} commit=${RESOLVED_COMMIT}"

# ---------------------------------------------------------------------------
# PLAN (dry-run): describe el orden y las comprobaciones, sin tocar nada.
# ---------------------------------------------------------------------------
detect_layout_report() {
    python3 "${HERE}/detect_state.py" \
        --legacy-auth "${LEGACY_AUTH_DB}" --legacy-jobs "${LEGACY_JOBS_DB}" \
        --new-auth "${NEW_AUTH_DB}" --new-jobs "${NEW_JOBS_DB}" --mode "${MODE}"
}

if [ "${DRY_RUN}" -eq 1 ]; then
    log "--- PLAN (17 pasos; 0 cambios) ---"
    info "  3. Detectar layout/estado:"
    set +e
    detect_layout_report
    detect_rc=$?
    set -e
    if [ "${detect_rc}" -eq 3 ]; then
        warn "  -> En APLICAR, el estado BLOQUEARÍA el despliegue (ver 'decision: BLOCK')."
    fi
    # H-06 + H-08: lo que APLICAR haría con la identidad y el estado (SOLO LECTURA).
    info "  3b/5b. Identidad de servicio ${SERVICE_USER}:${SERVICE_GROUP}; parada de visor y worker; estado a 0700/0600:"
    if getent passwd "${SERVICE_USER}" >/dev/null 2>&1; then
        info "         el usuario ${SERVICE_USER} ya existe"
    else
        info "         el usuario ${SERVICE_USER} NO existe: APLICAR lo crea (sistema, nologin, sin sudo)"
    fi
    if [ -d "${S9K_STATE_ROOT}" ] && [ -f "${VIEWER_ENV}" ]; then
        if ! python3 "${S9K_SERVICE_STATE_PY}" check --state-root "${S9K_STATE_ROOT}" --env-file "${VIEWER_ENV}"; then
            warn "  -> hallazgos de propietario/modos/ubicación (arriba): APLICAR los migra o PARA"
        fi
    fi
    # C1: el almacén de revisión, SOLO LECTURA (no se crea nada en dry-run).
    if [ -f "${VIEWER_ENV}" ]; then
        info "  6. Almacén de revisión (review.sqlite3), solo lectura:"
        REVIEW_AUTORIZAR_DRY=()
        [ "${AUTORIZAR_CREACION_REVIEW_DB}" -eq 1 ] && REVIEW_AUTORIZAR_DRY=(--autorizar-creacion-review-db)
        _review_actual="$(readlink -f "${S9K_ROOT}/current" 2>/dev/null || true)"
        set +e
        python3 "${HERE}/review_store.py" preparar --modo "${MODE}" --solo-lectura \
            --db "$(_env_value "${VIEWER_ENV}" S9K_V3_REVIEW_DATABASE_PATH)" \
            --candidata "${_review_actual}/viewer/output/reviews-v3/review.sqlite3" \
            --candidata "${LEGACY_ROOT}/viewer/output/reviews-v3/review.sqlite3" \
            "${REVIEW_AUTORIZAR_DRY[@]}"
        [ $? -eq 3 ] && warn "  -> En APLICAR, el almacén de revisión BLOQUEARÍA el despliegue."
        set -e
    fi
    # 2e/5c: la bóveda externa, GENERAR y VALIDAR por efecto como el usuario de
    # servicio (copias de prueba temporales; no para, instala ni monta nada).
    info "  2e/5c. Bóveda externa montada como ${SERVICE_USER}:"
    if ! validar_boveda_antes_de_parar "${S9K_CONFIG_ROOT}/boveda-montaje.env" "${S9K_CONFIG_ROOT}" 1; then
        warn "  -> En APLICAR, la bóveda BLOQUEARÍA el despliegue en el paso 2e (antes de parar nada)."
    fi
    # 16a: la copia automática, SOLO LECTURA (qué se instalaría y dónde copiaría).
    _backup_dry="$(_env_value "${VIEWER_ENV}" S9K_BACKUP_ROOT)"
    [ -n "${_backup_dry}" ] || _backup_dry="$(_env_value "${VIEWER_ENV}" S9K_BACKUP_DIR)"
    if [ -n "${_backup_dry}" ]; then
        info "  16a. Copia automática: APLICAR instala y habilita ${BACKUP_TIMER_NAME} (diaria 04:30 Europe/Madrid) con copias en ${_backup_dry}"
    else
        warn "  16a. Copia automática: viewer.env no declara S9K_BACKUP_ROOT/S9K_BACKUP_DIR; APLICAR NO la instalaría"
    fi
    log "=== DRY-RUN completado. 0 archivos, 0 migraciones, 0 symlink, 0 daemon-reload, 0 reinicios. ==="
    exit 0
fi

# ===========================================================================
# MODO APLICAR
# ===========================================================================
# Paso 1: lock
log "--- 1. lock de concurrencia"
lock_deploy

# Paso 2: verificar release (construir + manifiesto + integridad)
log "--- 2. verificar/construir release"
[ -d "${RELEASE_DIR}" ] && die "release ${RELEASE_ID} ya existe"
mkdir -p "${S9K_ROOT}/releases" "${RELEASE_DIR}"
_CLEANUP_TMPDIR="${RELEASE_DIR}"
if [ -f "${S9K_CONFIG_ROOT}/deploy.env" ]; then set +u; . "${S9K_CONFIG_ROOT}/deploy.env" 2>/dev/null || true; set -u; fi
S9K_REPO_URL="${S9K_REPO_URL:-}"
REPO_URL_ARGS=()
[ -n "${S9K_REPO_URL}" ] && REPO_URL_ARGS=(--repo-url "${S9K_REPO_URL}")
if [ -d "${S9K_ROOT}/current/.git" ]; then
    git clone --local --no-hardlinks "${S9K_ROOT}/current" "${RELEASE_DIR}" 2>/dev/null \
        || git clone --no-local "${S9K_ROOT}/current" "${RELEASE_DIR}"
    # Resolución definitiva del commit objetivo DENTRO de la copia nueva (nunca
    # en `current`: un fetch ahí invalidaría su checksum, que cubre .git). Un
    # commit posterior a la release activa no está en su object store; en ese
    # caso resolve_release_commit hace un fetch seguro desde S9K_REPO_URL. La
    # función emite SOLO un SHA (nunca duplica el ref) y falla con rc!=0.
    if ! RESOLVED_COMMIT="$(resolve_release_commit "${RELEASE_REF}" \
            --work-dir "${RELEASE_DIR}" "${REPO_URL_ARGS[@]}" "${ALLOW_BRANCH_ARGS[@]}")"; then
        die "commit ${RELEASE_REF} no resoluble a un commit (¿deploy hacia delante sin S9K_REPO_URL?)"
    fi
    git -C "${RELEASE_DIR}" checkout --detach "${RESOLVED_COMMIT}"
elif [ -n "${S9K_REPO_URL}" ] || [ -d "${S9K_ROOT}/.repo-cache/.git" ]; then
    # PRIMERA release (B2, H-01): sin `current` todavía, el origen es
    # S9K_REPO_URL (deploy.env) o, si no se declaró, la copia de referencia
    # que el rol Ansible `data_engine` deja en ${S9K_ROOT}/.repo-cache.
    git clone --no-local "${S9K_REPO_URL:-${S9K_ROOT}/.repo-cache}" "${RELEASE_DIR}"
    if ! RESOLVED_COMMIT="$(resolve_release_commit "${RELEASE_REF}" \
            --work-dir "${RELEASE_DIR}" "${REPO_URL_ARGS[@]}" "${ALLOW_BRANCH_ARGS[@]}")"; then
        die "commit ${RELEASE_REF} no resoluble a un commit desde ${S9K_REPO_URL:-${S9K_ROOT}/.repo-cache}"
    fi
    git -C "${RELEASE_DIR}" checkout --detach "${RESOLVED_COMMIT}"
else
    die "sin origen de repo (S9K_REPO_URL, ${S9K_ROOT}/current/.git o ${S9K_ROOT}/.repo-cache)"
fi
[ -f "${RELEASE_DIR}/viewer/.env" ] && { warn "eliminando .env de la release (secretos van en ${S9K_CONFIG_ROOT})"; rm -f "${RELEASE_DIR}/viewer/.env"; }
python3 -m venv "${RELEASE_DIR}/viewer/.venv"
"${RELEASE_DIR}/viewer/.venv/bin/pip" install --quiet --upgrade pip
"${RELEASE_DIR}/viewer/.venv/bin/pip" install --quiet -r "${RELEASE_DIR}/viewer/requirements.txt"
# B3 · H-02 (deuda heredada de B2): el venv del MOTOR, que es el intérprete de
# la unidad del worker. Nadie lo creaba: `run-jobs-worker.sh` buscaba un venv
# que no existía y caía al python del sistema, sin las dependencias bloqueadas.
python3 -m venv "${RELEASE_DIR}/data-engine/.venv"
"${RELEASE_DIR}/data-engine/.venv/bin/pip" install --quiet --upgrade pip
"${RELEASE_DIR}/data-engine/.venv/bin/pip" install --quiet -r "${RELEASE_DIR}/data-engine/requirements.lock"
create_manifest "${RELEASE_DIR}" "${RELEASE_ID}" "${RESOLVED_COMMIT}" "${ENVIRONMENT}"
validate_manifest "${RELEASE_DIR}/manifest.json" || die "manifiesto inválido"

# Paso 2b (H-06 + H-08): precondiciones PURAS del estado del servicio, ANTES de
# parar nada. Un viewer.env sin S9K_STATE_ROOT, o con una ruta de estado en la
# release, no puede dejar el servicio parado a mitad de despliegue: se rechaza
# aquí, con los servicios todavía en marcha. (Solo lectura.)
# Ronda 2: también las precondiciones del DISCO (`validate-env --role viewer`):
#   C-1 `<state>/backups` con contenido o S9K_BACKUP_ROOT/S9K_BACKUP_DIR dentro del
#       state root -> STOP con receta;
#   C-5 state root NO dedicado (`/`, un directorio del sistema, sticky o escribible
#       por otros, entradas de primer nivel ajenas al servicio) -> STOP.
# Nada de eso puede descubrirse con visor y worker ya parados.
log "--- 2b. precondiciones del estado del servicio (antes de parar nada)"
validate_viewer_env "${VIEWER_ENV}" || die "viewer.env inválido/incompleto (nada se ha parado ni tocado)"
validate_state_paths "${VIEWER_ENV}" viewer || die "rutas de estado de viewer.env fuera del contrato (nada se ha parado ni tocado)"
if [ -f "${S9K_WORKER_ENV:-${S9K_CONFIG_ROOT}/worker.env}" ]; then
    validate_state_paths "${S9K_WORKER_ENV:-${S9K_CONFIG_ROOT}/worker.env}" worker \
        || die "rutas de estado de worker.env fuera del contrato (nada se ha parado ni tocado)"
fi
# --- fin del paso 2b ---

# Paso 2c (RC1-03 + RC1-04): TODO lo que se puede decidir sin tocar el sistema se
# decide ANTES de parar visor y worker. Antes estas comprobaciones vivían sólo en
# el paso 6, después de 3b (parada) y 5b (migración del estado): un viewer.env sin
# URL pública, un secreto vacío o un upgrade sin almacén de revisión dejaban el
# servicio PARADO por un error que ya se conocía al empezar. El paso 6 se conserva
# idéntico como segunda barrera.
#   RC1-03: configuración (secretos, worker.env, contrato HTTPS) con las MISMAS
#           funciones validate_* del paso 6 (`validar_configuracion_antes_de_parar`).
#           Sólo se difiere el MODO del fichero de secreto, que el paso 5b
#           normaliza (preparar_secretos_del_servicio) y el paso 6 vuelve a exigir.
#   RC1-04: el almacén de revisión (review_store.py --solo-lectura = la misma
#           autoridad que decide en el paso 6). Es una decisión del operador
#           (--autorizar-creacion-review-db) y se conoce al principio. El paso 5b
#           no crea, mueve ni borra review.sqlite3 ni las candidatas legacy, así
#           que la decisión no cambia entre aquí y el paso 6.
#   Queda en el paso 6/7 lo que depende de lo que 5b deja hecho (secretos 0640
#   root:grupo, review.sqlite3 con su dueño) o de la unidad nueva (paso 7).
log "--- 2c. configuración y almacén de revisión (antes de parar nada)"
validar_configuracion_antes_de_parar "${VIEWER_ENV}" "${S9K_WORKER_ENV:-${S9K_CONFIG_ROOT}/worker.env}" "${ENVIRONMENT}" \
    || die "configuración inválida (causa arriba): NADA se ha parado ni tocado, visor y worker siguen en marcha. Corrija ${VIEWER_ENV} / worker.env (ver deploy/README.md) y repita"
# RC2-02 (N9): la credencial de esquema/administración en secrets/ se detecta
# AQUÍ, en sólo lectura; el paso 5b llama a la misma función (segunda barrera).
credenciales_prohibidas_en_secretos "${S9K_CONFIG_ROOT}" \
    || die "credencial de esquema o de administración en ${S9K_CONFIG_ROOT}/secrets (causa arriba): NADA se ha parado ni tocado, visor y worker siguen en marcha. Retírela (deploy/README.md, «Las tres identidades») y repita"
_rev2c_autorizar=()
[ "${AUTORIZAR_CREACION_REVIEW_DB}" -eq 1 ] && _rev2c_autorizar=(--autorizar-creacion-review-db)
_rev2c_actual="$(readlink -f "${S9K_ROOT}/current" 2>/dev/null || true)"
python3 "${HERE}/review_store.py" preparar --modo "${MODE}" --solo-lectura \
    --db "$(_env_value "${VIEWER_ENV}" S9K_V3_REVIEW_DATABASE_PATH)" \
    --candidata "${_rev2c_actual}/viewer/output/reviews-v3/review.sqlite3" \
    --candidata "${LEGACY_ROOT}/viewer/output/reviews-v3/review.sqlite3" \
    "${_rev2c_autorizar[@]}" \
    || die "almacén de revisión (review.sqlite3) no preparable: STOP antes de parar nada (causa arriba); visor y worker siguen en marcha y el estado está intacto"
# --- fin del paso 2c ---

# Paso 2d: SilverBullet se ha retirado (S9-Knowledge lo sustituye). Sólo AVISA
# si quedan restos (contenedor o unidad con ese nombre); no bloquea ni toca nada.
log "--- 2d. restos de SilverBullet (sólo aviso)"
avisar_restos_de_silverbullet

# Paso 2e: bóveda externa, VALIDACIÓN PREVIA del paso 5c SIN PARAR NADA. Genera el
# drop-in y prueba POR EFECTO, como el usuario de servicio, lo que rclone usará:
# leer la credencial (ya copiada a la ruta SECRET), escribir la cache, el punto,
# FUSE, `rclone version` y `rclone lsd <remoto>:`. Un BLOCK para AQUÍ, con visor,
# worker y el montaje como estaban (medido en el host: un `--log-file` de root
# habría hecho morir a rclone en 5c con todo ya parado).
log "--- 2e. bóveda externa: validación previa como ${SERVICE_USER} (sin parar nada)"
validar_boveda_antes_de_parar "${S9K_CONFIG_ROOT}/boveda-montaje.env" "${S9K_CONFIG_ROOT}" 0 \
    || die "la bóveda externa no se podría montar como ${SERVICE_USER} (causa arriba): NADA se ha parado; visor, worker y el montaje siguen como estaban"
# --- fin del paso 2e ---

# Paso 3: detectar layout/estado
log "--- 3. detectar layout/estado"
STATE_JSON="$(detect_layout_report || true)"
# `global_state` es INFORMATIVO (B2, H-43): solo se registra. Quien decide si
# se puede seguir es `decision`, y lo aplica el paso 4.
GLOBAL_STATE="$(_campo_json "${STATE_JSON}" global_state)"
DECISION="$(_campo_json "${STATE_JSON}" decision)"
PRIMER_ADMIN_PENDIENTE="$(_campo_json "${STATE_JSON}" primer_admin_pendiente)"
log "    auth=$(_campo_json "${STATE_JSON}" per_kind auth state) jobs=$(_campo_json "${STATE_JSON}" per_kind jobs state) modo=${MODE} decision=${DECISION} (global informativo=${GLOBAL_STATE})"

# RC1-05: el veredicto de detect_state se APLICA aquí, antes de parar nada: un
# BLOCK de pura detección (fresh sobre una instalación con usuarios, base
# corrupta, legacy y nueva divergentes...) no necesita visor ni worker parados
# para conocerse. El paso 4 lo vuelve a aplicar (misma función, segunda barrera).
exigir_decision_de_estado "${STATE_JSON}" " — nada se ha parado ni tocado: visor y worker siguen en marcha"

# Paso 3b (H-06 + H-08, §8 pasos 3-5 y §10): identidad de servicio y PARADA
# REAL de visor y worker, verificada, ANTES de tocar un solo fichero de estado.
# Si algo falla, el despliegue PARA con los servicios en el estado en que
# estén (no se «arrancan de nuevo a ciegas»): ver deploy/README.md, rollback.
log "--- 3b. identidad de servicio (${SERVICE_USER}) y parada verificada de visor y worker"
asegurar_identidad_de_servicio || die "identidad de servicio no asegurada (causa arriba): STOP, no se toca el estado"
parar_y_verificar_servicios || die "los servicios no pararon (causa arriba): STOP, no se toca el estado"
# --- fin del paso 3b ---

# Paso 4: migrar o validar estado. UNA autoridad: `decision` (lib.sh).
log "--- 4. migrar o validar estado"
paso4_migrar_o_validar_estado "${STATE_JSON}"
# --- fin del paso 4 ---

# Paso 5: validar continuidad (re-detección con el MISMO modo: en upgrade exige
# >=1 admin; en fresh, que la máquina siga limpia)
log "--- 5. validar continuidad"
set +e
detect_layout_report >/dev/null
cont_rc=$?
set -e
[ "${cont_rc}" -eq 0 ] || die "validación de continuidad BLOQUEA (rc=${cont_rc})"

# Paso 5b (H-06 + H-08, §8 pasos 6-11): estado del servicio. Con visor y worker
# PARADOS: inspeccionar, sacar de la release el estado mutable legacy
# (copia + hash + sólo entonces retirar el original), propietario s9knowledge,
# modos 0700/0600 y verificación POR EFECTO. Va ANTES del paso 6 a propósito:
# el paso 6 pregunta «¿lo escribe el usuario del servicio?» y la respuesta
# tiene que ser verdad ya (una sola política, no «el paso 6 se queja y el 13
# arregla»). Cualquier fallo -> STOP; la release NO se activa.
log "--- 5b. estado del servicio: migrar, propietario, modos y verificación por efecto"
_migrar_args=()
_release_activa="$(readlink -f "${S9K_ROOT}/current" 2>/dev/null || true)"
[ -n "${_release_activa}" ] && [ -d "${_release_activa}" ] && _migrar_args+=(--release-dir "${_release_activa}")
[ -d "${LEGACY_ROOT}" ] && _migrar_args+=(--legacy-root "${LEGACY_ROOT}")
python3 "${HERE}/migrar_estado.py" aplicar --state-root "${S9K_STATE_ROOT}" \
    --env-file "${VIEWER_ENV}" --release-id "${RELEASE_ID}" "${_migrar_args[@]}" \
    || die "migración del estado a ${SERVICE_USER} PARADA (causa arriba). Visor y worker siguen PARADOS, la release NO se activa y el estado original se conserva; ver deploy/README.md (recuperación)"
# SECRET (§9) y BACKUP (§10): políticas propias, fuera del state root.
preparar_secretos_del_servicio "${S9K_CONFIG_ROOT}" \
    || die "los secretos de ${S9K_CONFIG_ROOT}/secrets no cumplen la política SECRET (root:${SERVICE_GROUP} 0640; causa arriba)"
# C-1: la raiz de backups por cualquiera de sus dos nombres (el healthcheck acepta ambos).
_backup_dir="$(_env_value "${VIEWER_ENV}" S9K_BACKUP_ROOT)"
[ -n "${_backup_dir}" ] || _backup_dir="$(_env_value "${VIEWER_ENV}" S9K_BACKUP_DIR)"
[ -z "${_backup_dir}" ] || preparar_raiz_de_backups "${_backup_dir}" \
    || die "raíz de backups inválida: ${_backup_dir}"
verificar_estado_por_efecto "${S9K_STATE_ROOT}" "${VIEWER_ENV}" viewer \
    || die "verificación por efecto del estado FALLÓ (causa arriba): servicios parados, release NO activada"
# --- fin del paso 5b ---

# Paso 5c: bóveda externa por FUSE (rclone) montada como el USUARIO DE SERVICIO.
# Sólo si el administrador la declara en boveda-montaje.env (deploy/README.md,
# «Bóveda externa»). El MISMO montaje, con la MISMA credencial copiada a la ruta
# SECRET, User=/Group= de la autoridad, --read-only y sin --allow-other; se
# verifica POR EFECTO (montaje ro, el usuario la lista, rclone corre como él).
# Lo que puede fallar sin tocar nada ya se probó en el paso 2e; si aun así falla
# aplicando, la VUELTA ATRÁS deja el montaje como estaba y visor y worker vuelven
# a arrancar en la release anterior (`current` no se ha movido) antes de parar.
log "--- 5c. bóveda externa montada como ${SERVICE_USER}"
if ! montar_boveda_como_servicio "${S9K_CONFIG_ROOT}/boveda-montaje.env" "${S9K_CONFIG_ROOT}"; then
    reanudar_servicios_tras_fallo_de_boveda "${VIEWER_UNIT_NAME}" "${WORKER_UNIT_NAME}"
    die "la bóveda externa no quedó montada como ${SERVICE_USER} (causa arriba): montaje devuelto a como estaba, release NO activada"
fi
# --- fin del paso 5c ---

# Paso 6: validar viewer.env (bloquea si faltan variables críticas o el secreto
# CSRF / fichero de contraseña son inseguros; nunca se imprime el valor)
log "--- 6. validar viewer.env"
validate_viewer_env "${VIEWER_ENV}" || die "viewer.env inválido/incompleto"
validate_viewer_secrets "${VIEWER_ENV}" || die "viewer.env: secretos inválidos (CSRF/fichero)"
# C1 · USABLE-V1 (H-04 + H-18): EL DESPLIEGUE ES LA AUTORIDAD sobre el almacén de
# decisiones humanas (`review.sqlite3`). Lo decide y lo prepara AQUÍ; el visor
# y el motor sólo lo CONSUMEN y lo VERIFICAN (nunca lo crean con la ruta
# declarada). fresh: lo crea y lo verifica por efecto. upgrade: exige uno
# válido y lo preserva (UPGRADE SIN ALMACÉN -> STOP, salvo
# --autorizar-creacion-review-db y sólo con ausencia real). Las candidatas
# legacy se miran para no dejar huérfanas decisiones ya tomadas.
# H-06 + H-08: el dueño del almacén es el de la AUTORIDAD (s9knowledge), no el
# que diga una unidad ni «quien ejecuta deploy.sh».
REVIEW_USER="${SERVICE_USER}"
REVIEW_GROUP="${SERVICE_GROUP}"
REVIEW_ACTUAL="$(readlink -f "${S9K_ROOT}/current" 2>/dev/null || true)"
REVIEW_AUTORIZAR=()
[ "${AUTORIZAR_CREACION_REVIEW_DB}" -eq 1 ] && REVIEW_AUTORIZAR=(--autorizar-creacion-review-db)
python3 "${HERE}/review_store.py" preparar --modo "${MODE}" \
    --db "$(_env_value "${VIEWER_ENV}" S9K_V3_REVIEW_DATABASE_PATH)" \
    --usuario "${REVIEW_USER}" --grupo "${REVIEW_GROUP}" \
    --candidata "${REVIEW_ACTUAL}/viewer/output/reviews-v3/review.sqlite3" \
    --candidata "${LEGACY_ROOT}/viewer/output/reviews-v3/review.sqlite3" \
    "${REVIEW_AUTORIZAR[@]}" \
    || die "almacén de revisión (review.sqlite3) no preparado: STOP (causa arriba). Nunca se sobrescribe una base existente"
# B2 · USABLE-V1 (H-04/H-18, LADO DEPLOY): el estado de revisión V3 tiene que
# vivir FUERA de la release y lo tienen que resolver igual visor y motor. No se
# reimplementa: es el MISMO guion del ensayo RC, restringido a su grupo de
# comprobaciones de despliegue y leyendo el EnvironmentFile del visor.
python3 "${HERE}/preflight_ensayo_rc.py" --grupo despliegue \
    --modo "${MODE}" --usuario-servicio "${REVIEW_USER}" --grupo-servicio "${REVIEW_GROUP}" \
    --env-file "${VIEWER_ENV}" --state-root "${S9K_STATE_ROOT}" \
    || die "estado de revisión V3 no persistente o no compartido (causa arriba): un redespliegue lo perdería"
# Slice 2 · Corte 5 + B3 · H-02: el entorno del WORKER. Desde B3 este guion
# instala y arranca el worker como servicio, así que `worker.env` (su
# EnvironmentFile) es OBLIGATORIO, y su cola y su almacén de propuestas tienen
# que ser los MISMOS que los del visor.
WORKER_ENV="${S9K_WORKER_ENV:-${S9K_CONFIG_ROOT}/worker.env}"
validate_worker_env "${WORKER_ENV}" "${VIEWER_ENV}" || die "worker.env ausente o inválido (causa arriba)"
validate_state_paths "${WORKER_ENV}" worker || die "rutas de estado de worker.env fuera del contrato (causa arriba)"
# PR-3 · USABLE-V1: mitad ESTÁTICA del contrato de la vía HTTPS. En
# `production` bloquea; en `lab` avisa. La mitad POR EFECTO va en el paso 16b,
# cuando ya hay un servicio al que preguntar.
validate_https_contract "${VIEWER_ENV}" "${ENVIRONMENT}" \
    || die "contrato HTTPS no satisfecho: la instalación NO está completa"
# --- fin del paso 6 ---

# Paso 7: validar unidad nueva (antes de instalarla)
log "--- 7. validar unidad systemd nueva"
UNIT_SRC="${RELEASE_DIR}/viewer/systemd/s9-knowledge-viewer.service"
validate_viewer_unit "${UNIT_SRC}" "${S9K_ROOT}/current" "${VIEWER_ENV:-}" || die "unit nueva inválida"
# H-06 + H-08: el healthcheck, con la misma identidad y sin privilegios.
HEALTH_UNIT_SRC="${RELEASE_DIR}/viewer/systemd/${HEALTH_UNIT_NAME}"
validate_healthcheck_unit "${HEALTH_UNIT_SRC}" || die "unidad del healthcheck inválida (causa arriba)"
# B3 · H-02: la unidad del worker, POR EFECTO: su intérprete y su script tienen
# que existir en la release que se va a activar, y su secreto ser el de
# worker.env. El usuario del servicio se lee de la unidad (una sola fuente).
WORKER_UNIT_SRC="${RELEASE_DIR}/data-engine/systemd/${WORKER_UNIT_NAME}"
validate_worker_unit "${WORKER_UNIT_SRC}" "${S9K_ROOT}/current" "${RELEASE_DIR}" "${WORKER_ENV}" \
    || die "unidad del worker inválida (causa arriba)"
WORKER_USER="$(_unit_value "${WORKER_UNIT_SRC}" User)"
WORKER_GROUP="$(_unit_value "${WORKER_UNIT_SRC}" Group)"
# --- fin del paso 7 ---

# Paso 8-9: respaldar unidad instalada + instalar nueva (solo si difiere)
UNIT_CHANGED=0
_pares_unidades=("${UNIT_SRC}|${UNIT_DEST}" "${WORKER_UNIT_SRC}|${WORKER_UNIT_DEST}")
# El healthcheck: solo si ya está instalado (lo instala el rol `healthchecks`);
# así deja de correr como root en el mismo despliegue que migra el estado.
[ -f "${HEALTH_UNIT_DEST}" ] && _pares_unidades+=("${HEALTH_UNIT_SRC}|${HEALTH_UNIT_DEST}")
for _par in "${_pares_unidades[@]}"; do
    _src="${_par%%|*}"; _dst="${_par##*|}"
    if ! diff -q "${_src}" "${_dst}" >/dev/null 2>&1; then
        log "--- 8. respaldar unidad instalada ($(basename "${_dst}"))"
        [ -f "${_dst}" ] && cp -a "${_dst}" "${_dst}.bak-${RELEASE_ID}"
        log "--- 9. instalar unidad nueva ($(basename "${_dst}"))"
        cp "${_src}" "${_dst}"
        UNIT_CHANGED=1
    else
        log "--- 8-9. unidad sin cambios ($(basename "${_dst}"))"
    fi
done

# Paso 10: systemd-analyze verify
log "--- 10. systemd-analyze verify"
if command -v systemd-analyze >/dev/null 2>&1; then
    # Las unidades apuntan a `${S9K_ROOT}/current/...`, que en una instalación FRESH (y en un
    # upgrade, a la release ANTERIOR) todavía no es la release nueva: `current` se activa en el
    # paso 12. Se verifican copias con `current` sustituido por la release que SE VA A ACTIVAR,
    # es decir, los binarios que de verdad ejecutará la unidad (hallado en VM112: sin esto un
    # fresh real moría aquí con «uvicorn is not executable»).
    _verif_dir="$(mktemp -d)"
    for _u in "${UNIT_DEST}" "${WORKER_UNIT_DEST}"; do
        sed "s#${S9K_ROOT}/current#${RELEASE_DIR}#g" "${_u}" > "${_verif_dir}/$(basename "${_u}")"
        systemd-analyze verify "${_verif_dir}/$(basename "${_u}")" \
            || { rm -rf "${_verif_dir}"; die "systemd-analyze verify falló ($(basename "${_u}"))"; }
    done
    rm -rf "${_verif_dir}"
else
    warn "systemd-analyze no disponible; omitido"
fi

# Paso 11: daemon-reload solo si cambió
if [ "${UNIT_CHANGED}" -eq 1 ]; then
    log "--- 11. daemon-reload (unidad cambió)"
    systemctl daemon-reload
else
    log "--- 11. sin daemon-reload (unidad no cambió)"
fi

# Paso 11b: el contenido de la release debe seguir siendo el validado.
# Va ANTES de activar `current`: detecta cualquier deriva entre la construcción
# y el cutover. Las cachés de bytecode y demás derivados quedan fuera del
# checksum, así que importar módulos o pasar tests no lo invalida.
log "--- 11b. verificar checksum de la release"
verify_release_checksum "${RELEASE_DIR}" || die "checksum de release no coincide: release alterada tras su validación"

# Paso 12: cambiar current atómicamente
log "--- 12. activar release (symlink atómico)"
PREV_RELEASE_DIR=""; [ -L "${S9K_ROOT}/current" ] && PREV_RELEASE_DIR="$(readlink -f "${S9K_ROOT}/current" 2>/dev/null || true)"
atomic_symlink "${RELEASE_DIR}" "${S9K_ROOT}/current"
_CLEANUP_TMPDIR=""

# Paso 12b: registrar el estado del despliegue (atómico, fail-open para no bloquear)
log "--- 12b. registrar deployment-state.json"
PREV_RELEASE_ID=""; [ -n "${PREV_RELEASE_DIR}" ] && PREV_RELEASE_ID="$(basename "${PREV_RELEASE_DIR}")"
PREV_COMMIT=""; [ -n "${PREV_RELEASE_DIR}" ] && [ -f "${PREV_RELEASE_DIR}/manifest.json" ] && \
    PREV_COMMIT="$(manifest_field "${PREV_RELEASE_DIR}/manifest.json" git_commit 2>/dev/null || true)"
write_deployment_state \
    "${RELEASE_ID}" \
    "${RESOLVED_COMMIT}" \
    "${PREV_RELEASE_ID:--}" \
    "${PREV_COMMIT:--}" \
    "${RELEASE_ID}"

# Paso 13: reiniciar solo servicios afectados
log "--- 13. reiniciar servicios (worker y visor)"
# H-06 + H-08: el estado que COMPARTEN visor y worker (cola, propuestas,
# decisiones) es de s9knowledge 0700/0600 desde el paso 5b. Esta llamada es la
# RE-COMPROBACIÓN idempotente justo antes de arrancar (cubre lo que el paso 6
# haya creado: p. ej. `review.sqlite3` en fresh), con los modos de la AUTORIDAD.
preparar_estado_del_worker "${WORKER_USER}" "${WORKER_GROUP}" "${NEW_JOBS_DB}" \
    "$(_env_value "${WORKER_ENV}" S9K_V3_REVIEW_PROPOSALS_DIR)" \
    "$(_env_value "${WORKER_ENV}" S9K_V3_REVIEW_DATABASE_PATH)" \
    || die "no se pudo preparar el estado compartido del worker"
# C1: VERIFICACIÓN POR EFECTO del almacén de decisiones ya con su dueño final:
# existe, abre, tiene `human_decisions` y lo ESCRIBE el usuario del servicio.
python3 "${HERE}/review_store.py" verificar \
    --db "$(_env_value "${VIEWER_ENV}" S9K_V3_REVIEW_DATABASE_PATH)" \
    --usuario "${WORKER_USER}" --grupo "${WORKER_GROUP}" \
    || die "el almacén de revisión no verifica para el usuario del servicio (causa arriba)"
# El worker se HABILITA siempre, no solo en fresh: hasta B3 no existía ninguna
# unidad de worker, así que todo upgrade es también su primera instalación.
systemctl enable "${WORKER_UNIT_NAME}" || die "no se pudo habilitar el worker"
systemctl restart "${WORKER_UNIT_NAME}" || die "no se pudo reiniciar el worker"
if [ "${MODE}" = "fresh" ]; then
    # Primera release: la unidad acaba de instalarse y nadie la ha habilitado;
    # sin esto el visor no volvería tras reiniciar la máquina (B2, H-01).
    systemctl enable s9-knowledge-viewer.service || die "no se pudo habilitar el visor"
fi
systemctl restart s9-knowledge-viewer.service || die "no se pudo reiniciar el visor"
reanudar_timer_de_salud
sleep 3
# --- fin del paso 13 ---

# Paso 14: comprobar commit ejecutado (proceso vivo, no solo el symlink)
log "--- 14. verificar identidad de la release ejecutada"
python3 "${HERE}/verify_release_identity.py" --root "${S9K_ROOT}" \
    --expected-release "${RELEASE_ID}" --expected-commit "${RESOLVED_COMMIT}" \
    --unit s9-knowledge-viewer.service || {
        err "el proceso vivo NO ejecuta la release autorizada — rollback"
        [ -n "${PREV_RELEASE_DIR}" ] && [ -d "${PREV_RELEASE_DIR}" ] && rollback_permitido "${PREV_RELEASE_DIR}" && {
            atomic_symlink "${PREV_RELEASE_DIR}" "${S9K_ROOT}/current"
            revertir_worker "${PREV_RELEASE_DIR}" "${WORKER_UNIT_NAME}" "${WORKER_UNIT_DEST}" "${RELEASE_ID}" || true
            systemctl restart s9-knowledge-viewer.service || true
        }
        die "activación no verificable; ${S9K_ROLLBACK_RESULTADO}"
    }
# Paso 14a (H-06 + H-08, N8): los procesos VIVOS corren como el usuario de
# servicio, no como root (se lee /proc, no la unidad: una ruta alternativa de
# arranque no pasaría).
log "--- 14a. procesos del visor y del worker como ${SERVICE_USER}"
if ! verificar_procesos_no_root "${VIEWER_UNIT_NAME}" "${WORKER_UNIT_NAME}"; then
    err "algún proceso NO corre como ${SERVICE_USER} — rollback"
    [ -n "${PREV_RELEASE_DIR}" ] && [ -d "${PREV_RELEASE_DIR}" ] && rollback_permitido "${PREV_RELEASE_DIR}" && {
        atomic_symlink "${PREV_RELEASE_DIR}" "${S9K_ROOT}/current"
        revertir_worker "${PREV_RELEASE_DIR}" "${WORKER_UNIT_NAME}" "${WORKER_UNIT_DEST}" "${RELEASE_ID}" || true
        systemctl restart s9-knowledge-viewer.service || true
    }
    die "identidad de los procesos no verificada; ${S9K_ROLLBACK_RESULTADO}"
fi
# C-6 (ronda 2, §12 «sin fail-open silencioso»): la excepción de tests no entra por
# un drop-in, un EnvironmentFile extra ni el entorno heredado. Se mira el entorno
# EFECTIVO de las tres unidades y el de los procesos VIVOS. Si aparece, se PARA
# (no hay rollback que lo arregle: no es de la release, es de la configuración).
if ! verificar_entorno_efectivo "${VIEWER_UNIT_NAME}" "${WORKER_UNIT_NAME}" "${HEALTH_UNIT_NAME}"; then
    systemctl stop "${VIEWER_UNIT_NAME}" || true
    systemctl stop "${WORKER_UNIT_NAME}" || true
    die "el entorno EFECTIVO es inválido (causa arriba): la excepción de tests/laboratorio (S9K_STATE_VALIDATION/S9K_STATE_ENFORCE) o la declaración del sandbox del healthcheck fuera de su unidad (o sin sandbox): visor y worker PARADOS. Quite el drop-in/EnvironmentFile/Environment= y repita el despliegue"
fi

# Paso 14b (B3 · H-02): el worker tiene que estar VIVO, no solo instalado. Con
# `Restart=always` una unidad rota no se queda en `failed` de inmediato: entra
# en bucle de reinicios, así que se exige `active` en varias lecturas.
log "--- 14b. verificar que el worker está activo"
if ! worker_activo "${WORKER_UNIT_NAME}"; then
    err "el worker no está activo tras el arranque — rollback"
    [ -n "${PREV_RELEASE_DIR}" ] && [ -d "${PREV_RELEASE_DIR}" ] && rollback_permitido "${PREV_RELEASE_DIR}" && {
        atomic_symlink "${PREV_RELEASE_DIR}" "${S9K_ROOT}/current"
        revertir_worker "${PREV_RELEASE_DIR}" "${WORKER_UNIT_NAME}" "${WORKER_UNIT_DEST}" "${RELEASE_ID}" || true
        systemctl restart s9-knowledge-viewer.service || true
    }
    # Sin release previa no hay a donde volver, pero un worker roto y habilitado
    # se quedaria en bucle de reinicios: se deshabilita (F3 de la revision).
    # (un PREV_RELEASE_DIR con valor pero sin directorio cuenta como «sin previa»)
    { [ -n "${PREV_RELEASE_DIR}" ] && [ -d "${PREV_RELEASE_DIR}" ]; } \
        || revertir_worker "" "${WORKER_UNIT_NAME}" "${WORKER_UNIT_DEST}" "${RELEASE_ID}" || true
    die "worker no activo (journalctl -u ${WORKER_UNIT_NAME}); ${S9K_ROLLBACK_RESULTADO}"
fi

# Paso 15: comprobar admin y jobs preservados
log "--- 15. comprobar admin y jobs"
python3 "${HERE}/detect_state.py" --new-auth "${NEW_AUTH_DB}" --new-jobs "${NEW_JOBS_DB}" --mode "${MODE}" >/dev/null \
    || warn "conteos post-activación con avisos (revisar)"

# Paso 16: healthcheck funcional
log "--- 16. healthcheck"
set +e
"${HERE}/verify-deployment.sh" --expected-release "${RELEASE_ID}"
verify_rc=$?
set -e
# Fail-closed: cualquier resultado != 0 (FAILED o BLOCKED) activa rollback.
# Antes solo se comprobaba verify_rc==1, dejando pasar BLOCKED (rc=2) como verde.
if [ "${verify_rc}" -ne 0 ]; then
    err "healthcheck FALLIDO (rc=${verify_rc}) — rollback"
    [ -n "${PREV_RELEASE_DIR}" ] && [ -d "${PREV_RELEASE_DIR}" ] && rollback_permitido "${PREV_RELEASE_DIR}" && {
        atomic_symlink "${PREV_RELEASE_DIR}" "${S9K_ROOT}/current"
        revertir_worker "${PREV_RELEASE_DIR}" "${WORKER_UNIT_NAME}" "${WORKER_UNIT_DEST}" "${RELEASE_ID}" || true
        systemctl restart s9-knowledge-viewer.service || true
    }
    die "despliegue FALLIDO tras healthcheck (verify_rc=${verify_rc}); ${S9K_ROLLBACK_RESULTADO}"
fi

# Paso 16a: COPIA AUTOMÁTICA. Instala y habilita s9-knowledge-backup.timer
# (deploy/backup/): copia diaria a las 04:30 Europe/Madrid, FUERA de la ventana
# 01:30-03:45 (copia del hipervisor), en la raíz de copias que declara
# viewer.env (la misma que valida el control de salud: menos de 48 h, dueño el
# usuario de servicio, 0700/0600). Va DESPUÉS del healthcheck del paso 16: la
# unidad ejecuta `current`, que ya es esta release verificada. Sin raíz
# declarada no se instala y se dice (el control de salud tampoco la miraría).
# NO hay rollback aquí: la release activa es correcta; lo que falta es la copia,
# y el guion se niega a terminar callándolo.
log "--- 16a. copia automática (${BACKUP_TIMER_NAME})"
instalar_copia_automatica "${RELEASE_DIR}/deploy/backup" "${_backup_dir:-}" \
    || die "la copia automática NO quedó programada (la release está activa y verificada): revise ${BACKUP_TIMER_NAME}"
# --- fin del paso 16a ---

# Paso 16b: vía HTTPS, VERIFICADA POR EFECTO. No que la configuración esté
# escrita: que el endpoint HTTPS declarado verifique certificado y nombre y
# CONTESTE. Si falla, la instalación NO está completa (decisión D3) y este
# guion NO llega a la línea de estado final.
#
# NO hay rollback aquí a propósito: la release activada es correcta --el paso
# 14 lo verificó contra el proceso vivo-- y lo que falta es el terminador TLS,
# que no pertenece a la release. Volver atrás no lo arreglaría y sí perdería
# una activación válida. Lo que sí se hace es NEGARSE a llamar completa a la
# instalación.
log "--- 16b. vía HTTPS (por efecto)"
set +e
python3 "${HERE}/preflight_https.py" --env-file "${VIEWER_ENV}"
https_rc=$?
set -e
if [ "${https_rc}" -ne 0 ]; then
    if [ "${ENVIRONMENT}" = "lab" ]; then
        warn "vía HTTPS no verificada (rc=${https_rc}); en laboratorio no bloquea,"
        warn "pero una instalación productiva con esto NO está completada."
    else
        die "vía HTTPS no verificada (rc=${https_rc}): INSTALACIÓN NO COMPLETA. La release está activa y verificada, pero sin HTTPS no se puede crear el primer administrador."
    fi
fi

# Paso 16c (B2 · USABLE-V1): GATE A, solo con el primer administrador
# PENDIENTE (estado del producto: sin usuarios y sin sello). Un POST
# deliberadamente INVÁLIDO con el CSRF correcto tiene que devolver la
# validación EXACTA (400): demuestra que el CSRF funciona sobre la vía HTTPS
# declarada sin crear nada. NO crea el administrador: eso exige una contraseña
# que elige una persona (GATE B, ver deploy/README.md).
REGISTRO_INSTALACION="${S9K_STATE_ROOT}/deploy/instalacion.json"
https_ok=false; [ "${https_rc}" -eq 0 ] && https_ok=true
# El registro se REINICIA en CADA despliegue, upgrade incluido (corrección
# R2-a de #271): la evidencia de los gates pertenece a la release que la
# observó. Sin esto, un upgrade heredaba la evidencia de GATE A y GATE B de
# otra release y declaraba INSTALLATION_COMPLETE sin haber observado nada. En
# upgrade el GATE A no corre (el setup está sellado), así que la línea final
# se queda en lo observado aquí: DEPLOY_OK.
REGISTRO_ARGS=(--registro "${REGISTRO_INSTALACION}" --reiniciar --anotar deploy_ok=true --anotar "https_verificado=${https_ok}")
python3 "${HERE}/estado_instalacion.py" "${REGISTRO_ARGS[@]}" >/dev/null \
    || warn "no se pudo anotar la evidencia de instalación en ${REGISTRO_INSTALACION}"
if [ "${PRIMER_ADMIN_PENDIENTE}" = "true" ] && [ "${https_rc}" -eq 0 ]; then
    log "--- 16c. GATE A: CSRF funcional en /setup/admin (no escribe)"
    set +e
    python3 "${HERE}/preflight_setup_admin.py" --env-file "${VIEWER_ENV}" --modo gate-a \
        --registro "${REGISTRO_INSTALACION}"
    gate_a_rc=$?
    set -e
    if [ "${gate_a_rc}" -ne 0 ]; then
        if [ "${ENVIRONMENT}" = "lab" ]; then
            warn "GATE A no pasa (rc=${gate_a_rc}); en laboratorio no bloquea, pero el primer administrador NO se podría crear."
        else
            die "GATE A no pasa (rc=${gate_a_rc}): el primer administrador NO se podría crear. INSTALACIÓN NO COMPLETA."
        fi
    fi
fi

# Retention fail-closed: activa borrado real solo tras deploy verificado
S9K_RETENTION_APPLY=1 cleanup_old_releases

# Paso 17: liberar lock (implícito al cerrar el FD/proceso)
log "--- 17. liberar lock"
# «deploy.sh terminó» NO es «instalación completa». Dos líneas (O-A):
# ESTADO_OBSERVADO = lo que vio ESTA ejecución (nunca anota evidencia de gates
# que no observó); ESTADO_DEL_PRODUCTO = lo que la auth DB dice de sí misma
# (sello + admins), sin mirar el registro.
log "=== DEPLOY terminado === release=${RELEASE_ID} modo=${MODE} decision=${DECISION}"
python3 "${HERE}/estado_instalacion.py" --registro "${REGISTRO_INSTALACION}" --auth-db "${NEW_AUTH_DB}" \
    | while IFS= read -r _linea_estado; do log "    ${_linea_estado}"; done
if [ "${PRIMER_ADMIN_PENDIENTE}" != "true" ]; then
    log "    (upgrade: ESTADO_OBSERVADO es solo lo observado en ESTA ejecución; la"
    log "    instalación ya sellada no re-ejecuta GATE A/B. Su estado real lo da"
    log "    ESTADO_DEL_PRODUCTO, leído de la auth DB, no heredado del registro)"
fi
if [ "${PRIMER_ADMIN_PENDIENTE}" = "true" ]; then
    log "    Siguiente: crear el primer administrador en /setup/admin y ejecutar el GATE B"
    log "    (preflight_setup_admin.py --modo bootstrap|persistencia --registro ${REGISTRO_INSTALACION})."
    log "    INSTALLATION_COMPLETE solo tras el GATE B --modo persistencia DESPUÉS de un reinicio."
fi
