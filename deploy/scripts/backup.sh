#!/usr/bin/env bash
# backup.sh — copia AUTOMÁTICA de S9 Knowledge (s9-knowledge-backup.service).
#
# La instala y programa deploy.sh (paso 16a) desde deploy/backup/. Ver
# deploy/backup/README.md: qué copia, a qué hora y por qué PARA Neo4j.
#
# Un conjunto publicado es <raíz>/auto-AAAAMMDD-HHMMSS/ con:
#   auth.db, jobs.db [, review.db]   copia consistente (API backup de SQLite),
#                                    ejecutada COMO EL USUARIO DE SERVICIO
#   neo4j/neo4j.dump                 dump de Neo4j (scripts/backup/neo4j-backup.sh)
#   meta/despliegue.txt              release, fecha, qué se incluyó y qué no
#   SHA256SUMS                       una línea por fichero
# con dueño el usuario de servicio, directorios 0700 y ficheros 0600: lo mismo
# que el control de salud (check_backups) exige para darla por buena.
#
# NO incluye la bóveda externa (S9K_VAULT_ROOT): es contenido del operador, fuera del
# state root, y su copia es responsabilidad del administrador. Cada copia lo declara en
# meta/despliegue.txt (boveda_externa=NO_INCLUIDA).
#
# Publicación ATÓMICA: se construye en <raíz>/.tmp-auto-<id> y se renombra al
# final; si algo falla se borra el temporal y no se publica nada. La retención
# corre SOLO después de publicar y verificar la copia nueva. Escribe únicamente
# dentro de la raíz de copias.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../.." && pwd)"
SERVICE_STATE_PY="${S9K_SERVICE_STATE_PY:-${REPO}/data-engine/app/knowledge_v3/service_state.py}"
AYUDANTE="${HERE}/backup_s9k.py"
VIEWER_ENV="${S9K_BACKUP_VIEWER_ENV:-/etc/s9-knowledge/viewer.env}"
NEO4J_SH="${S9K_BACKUP_NEO4J_SH:-${REPO}/scripts/backup/neo4j-backup.sh}"
CON_NEO4J="${S9K_BACKUP_NEO4J:-si}"
MIN_FREE_MB="${S9K_BACKUP_MIN_FREE_MB:-500}"
DIARIAS="${S9K_BACKUP_DIARIAS:-7}"
SEMANALES="${S9K_BACKUP_SEMANALES:-4}"
MENSUALES="${S9K_BACKUP_MENSUALES:-3}"

log() { printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$*"; }
falla() { log "FALLO: $*"; exit 1; }

umask 077

leer() { python3 "${AYUDANTE}" valor --env-file "${VIEWER_ENV}" "$@"; }

[ -r "${VIEWER_ENV}" ] || falla "no se puede leer ${VIEWER_ENV}"
DEST="$(leer S9K_BACKUP_ROOT S9K_BACKUP_DIR)"
[ -n "${DEST}" ] || falla "${VIEWER_ENV} no declara S9K_BACKUP_ROOT ni S9K_BACKUP_DIR: no hay dónde copiar"
AUTH_DB="$(leer S9K_AUTH_DB_PATH)"
JOBS_DB="$(leer S9K_JOBS_DB)"
REVIEW_DB="$(leer S9K_V3_REVIEW_DATABASE_PATH)"
[ -n "${AUTH_DB}" ] || falla "${VIEWER_ENV} no declara S9K_AUTH_DB_PATH"
[ -n "${JOBS_DB}" ] || falla "${VIEWER_ENV} no declara S9K_JOBS_DB"
case "${CON_NEO4J}" in si|no) ;; *) falla "S9K_BACKUP_NEO4J tiene que ser si|no (es '${CON_NEO4J}')" ;; esac

# La identidad la dice la autoridad (service_state.py), no este guion.
SVC_USER="$(python3 "${SERVICE_STATE_PY}" get service_user)" || falla "la autoridad de estado no respondió"
SVC_GROUP="$(python3 "${SERVICE_STATE_PY}" get service_group)" || falla "la autoridad de estado no respondió"
if [ -z "${SVC_USER}" ] || [ -z "${SVC_GROUP}" ]; then falla "la autoridad de estado devolvió una identidad vacía"; fi

STAMP="$(date -u +%Y%m%d-%H%M%S)"
BACKUP_ID="auto-${STAMP}"
TMP="${DEST}/.tmp-${BACKUP_ID}"
FINAL="${DEST}/${BACKUP_ID}"
LOCK="${DEST}/.backup.lock"

# Un fallo a mitad NO debe dejar un directorio que parezca un backup válido:
# se borra el temporal, jamás una copia ya publicada.
limpiar_si_falla() {
    local rc=$?
    if [ "${rc}" -ne 0 ]; then
        log "FALLO (rc=${rc}): se descarta el temporal, no se publica nada"
        rm -rf -- "${TMP}"
    fi
    exit "${rc}"
}
trap limpiar_si_falla EXIT

# ---------------------------------------------------------------- preflight
preflight() {
    log "preflight"
    if [ ! -d "${DEST}" ] || [ -L "${DEST}" ]; then falla "la raíz de copias no existe o es un enlace: ${DEST}"; fi
    local db
    for db in "${AUTH_DB}" "${JOBS_DB}"; do
        [ -f "${db}" ] || falla "no existe la base ${db}"
    done
    local libre_mb
    libre_mb="$(df -Pm "${DEST}" | awk 'NR==2 {print $4}')"
    [ "${libre_mb}" -ge "${MIN_FREE_MB}" ] \
        || falla "espacio insuficiente en ${DEST}: ${libre_mb} MB libres, mínimo ${MIN_FREE_MB} MB"
    [ "${CON_NEO4J}" = "no" ] || [ -x "${NEO4J_SH}" ] || falla "no se puede ejecutar ${NEO4J_SH}"
}

# Restos de una corrida interrumpida (apagón, kill): nunca son copias.
limpiar_temporales_viejos() {
    local viejo
    for viejo in "${DEST}"/.tmp-auto-*; do
        [ -e "${viejo}" ] || continue
        log "temporal de una corrida anterior descartado: ${viejo##*/}"
        rm -rf -- "${viejo}"
    done
}

# Como el usuario de servicio (TD-H06-01): abrir la base viva como root dejaría
# -wal/-shm de root junto a ella y el servicio ya no podría escribir.
copiar_sqlite() {
    runuser -u "${SVC_USER}" -- python3 "${AYUDANTE}" sqlite --origen "$1" --destino "$2"
}

# ------------------------------------------------------------------- copia
copiar() {
    # El temporal es del usuario de servicio desde el principio: la copia de
    # SQLite la escribe él.
    install -d -m 0700 -o "${SVC_USER}" -g "${SVC_GROUP}" "${TMP}" "${TMP}/meta"

    log "sqlite: copia consistente como ${SVC_USER}"
    copiar_sqlite "${AUTH_DB}" "${TMP}/auth.db"
    copiar_sqlite "${JOBS_DB}" "${TMP}/jobs.db"
    local review="NO_DECLARADA"
    if [ -n "${REVIEW_DB}" ]; then
        if [ -f "${REVIEW_DB}" ]; then
            copiar_sqlite "${REVIEW_DB}" "${TMP}/review.db"
            review="INCLUIDA"
        else
            review="AUSENTE (${REVIEW_DB} no existe todavía)"
        fi
    fi

    local neo4j="NO_INCLUIDA (S9K_BACKUP_NEO4J=no)"
    if [ "${CON_NEO4J}" = "si" ]; then
        # neo4j-backup.sh PARA Neo4j durante el dump y lo vuelve a arrancar
        # (deploy/backup/README.md). Sale 0 aunque no haya dump: se comprueba
        # el EFECTO, no el código de salida.
        log "neo4j: dump (Neo4j se detiene unos minutos)"
        local trabajo="${TMP}/.neo4j-trabajo" dump
        install -d -m 0700 "${trabajo}"
        NEO4J_BACKUP_DIR="${trabajo}" "${NEO4J_SH}" || falla "neo4j-backup.sh falló"
        dump="$(find "${trabajo}" -mindepth 2 -maxdepth 2 -type f -name neo4j.dump -size +0 | head -n 1)"
        [ -n "${dump}" ] || falla "neo4j-backup.sh no dejó ningún neo4j.dump con contenido"
        install -d -m 0700 "${TMP}/neo4j"
        mv -- "${dump}" "${TMP}/neo4j/neo4j.dump"
        rm -rf -- "${trabajo}"
        neo4j="INCLUIDA (neo4j/neo4j.dump)"
    fi

    log "metadatos"
    {
        echo "backup_id=${BACKUP_ID}"
        echo "fecha_utc=$(date -u +%FT%TZ)"
        echo "release=$(readlink -f "${REPO}")"
        echo "sqlite_review=${review}"
        echo "neo4j=${neo4j}"
        echo "boveda_externa=NO_INCLUIDA (S9K_VAULT_ROOT es contenido del operador; su copia es del administrador)"
    } > "${TMP}/meta/despliegue.txt"
}

sumas() {
    log "sumas"
    # Primero la lista (lectura), después las sumas (escritura): nunca las dos
    # sobre el mismo fichero en la misma tubería.
    local -a ficheros
    mapfile -t ficheros < <(cd "${TMP}" && find . -type f ! -name SHA256SUMS -printf '%P\n' | LC_ALL=C sort)
    [ "${#ficheros[@]}" -gt 0 ] || falla "la copia no contiene ningún fichero"
    ( cd "${TMP}" && sha256sum -- "${ficheros[@]}" ) > "${TMP}/SHA256SUMS"
    [ -s "${TMP}/SHA256SUMS" ] || falla "SHA256SUMS vacío"
}

# Dueño el usuario de servicio, 0700/0600: lo que exige check_backups.
asegurar_permisos() {
    chown -R "${SVC_USER}:${SVC_GROUP}" "${TMP}"
    find "${TMP}" -type d -exec chmod 0700 {} +
    find "${TMP}" -type f -exec chmod 0600 {} +
}

verificar_publicado() {
    log "verificación de SHA256SUMS en la copia publicada"
    ( cd "${FINAL}" && sha256sum --quiet -c SHA256SUMS ) || falla "SHA256SUMS no cuadra en ${FINAL}"
}

retencion() {
    log "retención (${DIARIAS} diarias / ${SEMANALES} semanales / ${MENSUALES} mensuales)"
    python3 "${AYUDANTE}" retencion --raiz "${DEST}" \
        --diarias "${DIARIAS}" --semanales "${SEMANALES}" --mensuales "${MENSUALES}"
}

main() {
    preflight
    exec 9>"${LOCK}"
    if ! flock -n 9; then
        log "otra copia en curso: se aborta sin hacer nada"
        trap - EXIT
        exit 0
    fi
    limpiar_temporales_viejos
    copiar
    sumas
    asegurar_permisos
    mv -T -- "${TMP}" "${FINAL}"
    verificar_publicado
    retencion || falla "la retención falló (la copia ${BACKUP_ID} SÍ está publicada)"
    log "OK ${BACKUP_ID} -> ${FINAL}"
}

main "$@"
