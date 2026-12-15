#!/usr/bin/env bash
# validate_deploy.sh — gates de validación de viewer.env y de la unit systemd para
# la corrección de continuidad de estado (RC1). Sin secretos: solo comprueba
# PRESENCIA de variables críticas, nunca imprime sus valores.
# shellcheck shell=bash
set -Eeuo pipefail

LEGACY_LAYOUT="/opt/knowledge-services/s9-knowledge-repo"

# H-06 + H-08 · la identidad y el state root los fija UNA autoridad
# (`service_state.py`); este guion las PIDE, no las repite.
_VD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_VD_SS="${S9K_SERVICE_STATE_PY:-${_VD_DIR}/../../data-engine/app/knowledge_v3/service_state.py}"

# Variables cuya ausencia BLOQUEA el despliegue (nombres verbatim del código).
# S9K_CSRF_SECRET NO va aquí: tiene su propia validación profunda (validate_csrf_secret);
# desde B2 (#248) su AUSENCIA es legítima: el visor lo autogenera 0600 junto a
# la auth DB. Lo que se bloquea es un valor explícito débil.
# B2 · H-04 (lado deploy): las dos rutas del estado de revisión V3. Sin ellas,
# visor y motor caen al defecto DENTRO de la release y el siguiente despliegue
# deja de ver decisiones humanas, planes sellados y propuestas (y el motor lo
# calla, H-18). Su coherencia profunda (absolutas, fuera de la release, bajo el
# state root, misma resolución en visor y motor) la mira
# `preflight_ensayo_rc.py --grupo despliegue` en el paso 6 de deploy.sh.
CRITICAL_ENV_VARS="S9K_VIEWER_HOST S9K_VIEWER_PORT S9K_GRAPH_PROVIDER S9K_NEO4J_URI S9K_NEO4J_USER S9K_AUTH_DB_PATH S9K_JOBS_DB S9K_AUTH_ENABLED S9K_V3_REVIEW_DATABASE_PATH S9K_V3_REVIEW_PROPOSALS_DIR"

# Placeholders prohibidos para un secreto (case-insensitive, coincidencia exacta).
CSRF_PLACEHOLDERS="change-me change-me-in-host changeme replace-me example default password secret s9k-csrf-change-me s9k-csrf-default"

# Longitud/entropía mínimas (alineadas con viewer/app/auth/security.py).
CSRF_MIN_LEN=32
CSRF_MIN_UNIQUE=8

# Rutas que NO deben contener secretos (la release es efímera/versionada).
RELEASE_PREFIXES="/opt/s9-knowledge/releases /opt/s9-knowledge/current"

# ---------------------------------------------------------------------------
# _env_value <env_file> <VAR>  -> imprime el valor (sin comillas envolventes).
#   No expone el valor por logs; solo lo devuelve por stdout para uso interno.
# ---------------------------------------------------------------------------
_env_value() {
    local env_file="${1}" var="${2}" line val
    line="$(grep -E "^[[:space:]]*${var}[[:space:]]*=" "${env_file}" 2>/dev/null | grep -vE '^[[:space:]]*#' | tail -1 || true)"
    val="${line#*=}"
    # recorta espacios de borde y comillas envolventes simples/dobles
    val="${val#"${val%%[![:space:]]*}"}"; val="${val%"${val##*[![:space:]]}"}"
    val="${val%\"}"; val="${val#\"}"; val="${val%\'}"; val="${val#\'}"
    printf '%s' "${val}"
}

# ---------------------------------------------------------------------------
# validate_csrf_secret <env_file>
#   AUSENTE/VACÍO (B2, alineado con #248 `csrf_bootstrap`): se ACEPTA si el
#   visor lo puede autogenerar, es decir si S9K_AUTH_DB_PATH es absoluta y no
#   cuelga de una release (el secreto se persiste 0600 junto a esa base). Si
#   no, BLOQUEA con la causa.
#   EXPLÍCITO: rechaza placeholder conocido; < CSRF_MIN_LEN; entropía baja
#   (< CSRF_MIN_UNIQUE caracteres distintos); igual al usuario Neo4j; secreto
#   guardado dentro de una release. NUNCA imprime el valor.
# ---------------------------------------------------------------------------
validate_csrf_secret() {
    local env_file="${1}"
    [ -f "${env_file}" ] || { printf 'BLOCK(csrf): viewer.env no existe\n' >&2; return 1; }
    local val lower ph user authdb pfx
    val="$(_env_value "${env_file}" S9K_CSRF_SECRET)"
    if [ -z "${val}" ]; then
        authdb="$(_env_value "${env_file}" S9K_AUTH_DB_PATH)"
        case "${authdb}" in
            /*) ;;
            *) printf 'BLOCK(csrf): S9K_CSRF_SECRET vacío y S9K_AUTH_DB_PATH no es absoluta: el visor no puede autogenerar el secreto\n' >&2; return 1 ;;
        esac
        for pfx in ${RELEASE_PREFIXES}; do
            case "${authdb}" in "${pfx}"*)
                printf 'BLOCK(csrf): S9K_CSRF_SECRET vacío y la auth DB cuelga de una release: el secreto autogenerado se perdería en el siguiente despliegue\n' >&2; return 1 ;;
            esac
        done
        # POR EFECTO (corrección R3-b de #271), no solo por la forma de la ruta:
        # el directorio de la auth DB tiene que estar bajo el state root y ser
        # creable/escribible. Si no, el visor no podría persistir el secreto y
        # el arranque fallaría cerrado después de que el despliegue dijera «ok».
        local state_root="${S9K_STATE_ROOT:-/var/lib/s9-knowledge}" dir ancestro authdb_norm root_norm
        # Normalizado (O-C): `/var/lib/s9-knowledge/../x` no cuenta como dentro.
        authdb_norm="$(realpath -m -- "${authdb}")"
        root_norm="$(realpath -m -- "${state_root}")"
        case "${authdb_norm}" in
            "${root_norm}"/*) ;;
            *) printf 'BLOCK(csrf): S9K_CSRF_SECRET vacío y la auth DB no está bajo el state root (%s): el secreto autogenerado no tendría un sitio persistente declarado\n' "${state_root}" >&2; return 1 ;;
        esac
        dir="$(dirname "${authdb}")"
        ancestro="${dir}"
        while [ ! -e "${ancestro}" ] && [ "${ancestro}" != "/" ]; do
            ancestro="$(dirname "${ancestro}")"
        done
        if [ ! -d "${ancestro}" ] || [ ! -w "${ancestro}" ] || [ ! -x "${ancestro}" ]; then
            printf 'BLOCK(csrf): S9K_CSRF_SECRET vacío y %s no se puede crear ni escribir: el visor no podría persistir el secreto autogenerado\n' "${dir}" >&2
            return 1
        fi
        printf 'INFO(csrf): S9K_CSRF_SECRET no declarado: el visor lo autogenera (0600) junto a la auth DB en el primer arranque (%s, comprobado escribible)\n' "${dir}" >&2
        return 0
    fi
    lower="$(printf '%s' "${val}" | tr '[:upper:]' '[:lower:]')"
    for ph in ${CSRF_PLACEHOLDERS}; do
        if [ "${lower}" = "${ph}" ]; then
            printf 'BLOCK(csrf): S9K_CSRF_SECRET es un placeholder prohibido\n' >&2; return 1
        fi
    done
    case "${lower}" in *change-me*|*changeme*|*replace-me*|*placeholder*)
        printf 'BLOCK(csrf): S9K_CSRF_SECRET contiene un placeholder\n' >&2; return 1 ;;
    esac
    if [ "${#val}" -lt "${CSRF_MIN_LEN}" ]; then
        printf 'BLOCK(csrf): S9K_CSRF_SECRET demasiado corto (< %d)\n' "${CSRF_MIN_LEN}" >&2; return 1
    fi
    local uniq
    uniq="$(printf '%s' "${val}" | fold -w1 | sort -u | wc -l)"
    if [ "${uniq}" -lt "${CSRF_MIN_UNIQUE}" ]; then
        printf 'BLOCK(csrf): S9K_CSRF_SECRET con entropía insuficiente (< %d distintos)\n' "${CSRF_MIN_UNIQUE}" >&2; return 1
    fi
    user="$(_env_value "${env_file}" S9K_NEO4J_USER)"
    if [ -n "${user}" ] && [ "${val}" = "${user}" ]; then
        printf 'BLOCK(csrf): S9K_CSRF_SECRET igual al usuario Neo4j\n' >&2; return 1
    fi
    local pfx
    for pfx in ${RELEASE_PREFIXES}; do
        case "${val}" in "${pfx}"*)
            printf 'BLOCK(csrf): el secreto apunta dentro de una release\n' >&2; return 1 ;;
        esac
    done
    return 0
}

# ---------------------------------------------------------------------------
# validate_secret_file <path>
#   Para ficheros de secreto referenciados (p. ej. S9K_NEO4J_PASSWORD_FILE):
#   debe existir, no ser symlink, tener permisos 0600 (sin lectura grupo/otros),
#   y no estar dentro de una release. NUNCA imprime el contenido.
# ---------------------------------------------------------------------------
validate_secret_file() {
    local path="${1}" pfx perms
    if [ -z "${path}" ]; then return 0; fi
    for pfx in ${RELEASE_PREFIXES}; do
        case "${path}" in "${pfx}"*)
            printf 'BLOCK(secret-file): fichero de secreto dentro de una release: %s\n' "${path}" >&2; return 1 ;;
        esac
    done
    if [ -L "${path}" ]; then
        printf 'BLOCK(secret-file): es un symlink (rechazado): %s\n' "${path}" >&2; return 1
    fi
    if [ ! -f "${path}" ]; then
        printf 'BLOCK(secret-file): no existe: %s\n' "${path}" >&2; return 1
    fi
    # B3 (revision independiente, ronda final): un fichero VACIO pasaba la
    # puerta y la ingesta fallaba despues, en ejecucion. La receta lo crea con
    # `install /dev/null`: hay que escribir el secreto antes de desplegar.
    if [ ! -s "${path}" ]; then
        printf 'BLOCK(secret-file): esta vacio (escribe el secreto en el fichero antes de desplegar): %s\n' "${path}" >&2; return 1
    fi
    # RC1-03: `deploy.sh` valida la configuracion ANTES de parar nada
    # (S9K_VALIDACION_PREVIA=1) y entonces el MODO aun no esta normalizado: lo
    # normaliza el paso 5b (`preparar_secretos_del_servicio`: root:grupo 0640) y el
    # paso 6 lo vuelve a exigir sin esta excepcion. El resto (existe, no symlink,
    # no vacio, fuera de una release) se exige en las dos fases.
    if [ "${S9K_VALIDACION_PREVIA:-0}" = "1" ]; then return 0; fi
    perms="$(stat -c '%a' "${path}" 2>/dev/null || printf '')"
    # rechaza cualquier bit de grupo/otros (perms de 3 dígitos con 2º/3er != 0)
    # H-06 + H-08 (fase 2, §9): SECRET = root:s9knowledge, 0640 o mas restrictivo: el
    # grupo de servicio LEE (bit r) y NO escribe, y otros no tienen nada. La propiedad
    # (root:s9knowledge) la comprueba `service_state.py secret-check` en el despliegue.
    case "${perms}" in
        [0-7][04]0) ;;
        *) printf 'BLOCK(secret-file): permisos inseguros (%s) en %s (maximo 0640: grupo solo lectura, otros nada)\n' "${perms}" "${path}" >&2; return 1 ;;
    esac
    return 0
}

# ---------------------------------------------------------------------------
# validate_viewer_secrets <env_file>
#   Combina CSRF + fichero de contraseña Neo4j (si se usa *_FILE).
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# validate_providers_key <fichero>
#   Encargo D. La clave maestra de las credenciales de proveedores de IA: misma
#   politica que cualquier SECRET (validate_secret_file) y, ademas, al menos 32
#   caracteres utiles. Nunca imprime el valor, solo la longitud insuficiente.
# ---------------------------------------------------------------------------
validate_providers_key() {
    local path="${1:?fichero}" n
    validate_secret_file "${path}" || return 1
    n="$(tr -d '[:space:]' < "${path}" | wc -c)"
    if [ "${n}" -lt 32 ]; then
        printf 'BLOCK(providers-key): la clave de proveedores de IA es demasiado corta (%s caracteres, minimo 32): %s\n' "${n}" "${path}" >&2
        return 1
    fi
    return 0
}

validate_viewer_secrets() {
    local env_file="${1}" rc=0 pwfile
    validate_csrf_secret "${env_file}" || rc=1
    pwfile="$(_env_value "${env_file}" S9K_NEO4J_PASSWORD_FILE)"
    validate_secret_file "${pwfile}" || rc=1
    return "${rc}"
}

# ---------------------------------------------------------------------------
# validate_worker_env <worker.env>
#   Slice 2 · Corte 5. El worker que corre `ingest_v3` OBSERVA el grafo, y sin
#   conexion declarada falla cerrado con GRAPH_OBSERVATION_UNCONFIGURED.
#
#   POR QUE ESTA VALIDACION ES PROPIA Y NO SE ANADE S9K_NEO4J_PASSWORD_FILE A
#   `CRITICAL_ENV_VARS`: aquella lista gobierna `viewer.env`, y el VISOR admite
#   a proposito las dos formas (`S9K_NEO4J_PASSWORD_FILE` o
#   `S9K_NEO4J_PASSWORD`, ver `viewer/app/config.py`). Hacerla critica alli
#   romperia una configuracion soportada del visor por un requisito que es del
#   MOTOR. El motor (`knowledge_v3/driver_neo4j.py`) solo lee la forma *_FILE.
#
#   B3 (USABLE-V1) · H-02: AUSENTE YA ES BLOQUEO. Hasta B3 un `worker.env`
#   ausente solo avisaba porque no habia ninguna unidad de worker que lo
#   usara. Desde B3 `deploy.sh` INSTALA y ARRANCA `s9-knowledge-worker.service`,
#   cuyo EnvironmentFile es este fichero: sin el, la unidad no arranca y toda
#   ingesta pedida desde la web se queda `pending` sin que nada lo diga.
#
#   ESTADO COMPARTIDO: `S9K_JOBS_DB`, `S9K_V3_REVIEW_PROPOSALS_DIR` y
#   `S9K_V3_REVIEW_DATABASE_PATH` (decisiones humanas; F5 de la revision) son
#   obligatorias y, si se da `<viewer.env>`, tienen que resolver a LA MISMA
#   ruta que en el visor (normalizada). Dos valores distintos no dan error en
#   ningun proceso: dan un visor que encola donde el worker no mira, o un
#   worker que deja propuestas donde el visor no lee.
#
#   rc=0 ok, rc=1 ausente o mal.
# ---------------------------------------------------------------------------
validate_worker_env() {
    local env_file="${1}" viewer_env="${2:-}" rc=0 var val pwfile propio ajeno
    if [ ! -f "${env_file}" ]; then
        echo "BLOCK(worker): no hay ${env_file}. Este despliegue instala el worker de" >&2
        echo "       jobs como servicio (s9-knowledge-worker.service) y ese es su" >&2
        echo "       EnvironmentFile: sin el, la ingesta pedida desde la web se queda" >&2
        echo "       'pending' (o termina en GRAPH_OBSERVATION_UNCONFIGURED). Plantilla:" >&2
        echo "       deploy/config/worker.env.example (ver deploy/README.md)." >&2
        return 1
    fi
    for var in S9K_JOBS_DB S9K_V3_REVIEW_PROPOSALS_DIR S9K_V3_REVIEW_DATABASE_PATH; do
        val="$(_env_value "${env_file}" "${var}")"
        if [ -z "${val}" ]; then
            echo "ERROR: ${env_file}: falta ${var} (estado compartido con el visor)" >&2
            rc=1
            continue
        fi
        case "${val}" in
            /*) ;;
            *) echo "ERROR: ${env_file}: ${var} no es absoluta: ${val}" >&2; rc=1; continue ;;
        esac
        if [ -n "${viewer_env}" ]; then
            ajeno="$(_env_value "${viewer_env}" "${var}")"
            propio="$(realpath -m -- "${val}")"
            if [ -z "${ajeno}" ] || [ "${propio}" != "$(realpath -m -- "${ajeno}")" ]; then
                echo "ERROR: ${var} difiere entre ${env_file} y ${viewer_env}: el worker" >&2
                echo "       y el visor no compartirian el mismo estado (cola o propuestas)." >&2
                rc=1
            fi
        fi
    done
    for var in S9K_NEO4J_URI S9K_NEO4J_USER S9K_NEO4J_PASSWORD_FILE; do
        val="$(_env_value "${env_file}" "${var}")"
        if [ -z "${val}" ]; then
            echo "ERROR: ${env_file}: falta ${var} (el worker no podra observar el grafo)" >&2
            rc=1
        fi
    done
    # EL SECRETO NO VIAJA EN UNA VARIABLE. El motor ignora esta forma, asi que
    # el worker funcionaria igual y nadie se enteraria de que el secreto esta
    # expuesto de mas. Es el error facil: copiar `viewer.env` tal cual.
    if [ -n "$(_env_value "${env_file}" S9K_NEO4J_PASSWORD)" ]; then
        echo "ERROR: ${env_file}: define S9K_NEO4J_PASSWORD. El motor solo lee" >&2
        echo "       S9K_NEO4J_PASSWORD_FILE, asi que el secreto quedaria en una" >&2
        echo "       variable de entorno sin que nada lo use ni lo avise." >&2
        rc=1
    fi
    pwfile="$(_env_value "${env_file}" S9K_NEO4J_PASSWORD_FILE)"
    validate_secret_file "${pwfile}" || rc=1
    return "${rc}"
}

# ---------------------------------------------------------------------------
# validate_https_contract <viewer.env> [<lab|production>]
#   PR-3 (USABLE-V1). Mitad ESTATICA del contrato de la via HTTPS. La mitad
#   POR EFECTO --abrir el socket TLS y exigir que el endpoint CONTESTE-- vive
#   en `deploy/scripts/preflight_https.py`, porque bash no la puede hacer.
#
#   POR QUE ESTA FUNCION ES PROPIA Y `S9K_PUBLIC_BASE_URL` NO SE ANADE A
#   `CRITICAL_ENV_VARS`: aquella lista es una comprobacion de PRESENCIA pura,
#   y aqui lo que importa es la COHERENCIA entre dos variables
#   (`S9K_PUBLIC_BASE_URL` y `S9K_SESSION_SECURE`). Meterlo alli daria el
#   mensaje equivocado -"falta una variable"- para el defecto real, que es
#   "la cookie CSRF saldra Secure y el primer administrador no se podra
#   crear". Un gate puede acertar el veredicto y no decir en que capa fallo.
#
#   EL DEFECTO MEDIDO, convertido en guardian: con S9K_SESSION_SECURE=true
#   (default seguro, que NO se degrada) y una URL publica HTTP plana, la
#   cookie CSRF de /setup/admin sale con atributo Secure, ningun cliente la
#   devuelve y el POST entra en bucle de 403.
#
#   AMBITO: en `production` BLOQUEA; en `lab` AVISA (el opt-out explicito de
#   laboratorio es S9K_SESSION_SECURE=false, y ahi HTTP plano es una decision
#   declarada, no un accidente). Sin ambito se asume `production`:
#   fail-closed.
#
#   NUNCA imprime valores de secretos. La URL publica no es un secreto: es
#   justo lo que el operador necesita leer para entender el bloqueo.
# ---------------------------------------------------------------------------
validate_https_contract() {
    local env_file="${1}" ambiente="${2:-production}" url esquema secure rc=0 _h05b_out
    if [ ! -f "${env_file}" ]; then
        printf 'BLOCK(https): viewer.env no existe: %s\n' "${env_file}" >&2
        return 1
    fi
    url="$(_env_value "${env_file}" S9K_PUBLIC_BASE_URL)"
    secure="$(_env_value "${env_file}" S9K_SESSION_SECURE | tr '[:upper:]' '[:lower:]')"
    esquema="${url%%://*}"
    esquema="$(printf '%s' "${esquema}" | tr '[:upper:]' '[:lower:]')"

    if [ -z "${url}" ]; then
        printf 'HTTPS(URL_PUBLICA_NO_DECLARADA): S9K_PUBLIC_BASE_URL ausente.\n' >&2
        printf '  Una instalacion que no dice por donde se la alcanza no se puede\n' >&2
        printf '  verificar, y sin verificar NO esta completa.\n' >&2
        rc=1
    elif [ "${esquema}" != "https" ]; then
        printf 'HTTPS(ESQUEMA_NO_HTTPS): S9K_PUBLIC_BASE_URL=%s no es https.\n' "${url}" >&2
        printf '  TLS es responsabilidad del proceso de instalacion.\n' >&2
        rc=1
        case "${secure}" in 1|true|yes|on|si)
            printf 'HTTPS(COOKIE_SECURE_SOBRE_HTTP): y S9K_SESSION_SECURE=true.\n' >&2
            printf '  La cookie CSRF de /setup/admin saldra con atributo Secure,\n' >&2
            printf '  ningun cliente la devolvera y el POST entrara en bucle de 403:\n' >&2
            printf '  NO se podra crear el primer administrador. Se resuelve\n' >&2
            printf '  entregando HTTPS, NO poniendo S9K_SESSION_SECURE=false en\n' >&2
            printf '  produccion (ese opt-out es solo de laboratorio).\n' >&2
            ;;
        esac
    fi

    # H-05 corte B: la URL tiene que ser UTILIZABLE por el visor (placeholder
    # de la plantilla, comodin, sin hostname, malformada). La interpretacion NO
    # se reimplementa aqui: es la de `viewer/app/public_endpoint.py`, la misma
    # que hace abortar el arranque del visor.
    if [ -n "${url}" ]; then
        if ! _h05b_out="$(python3 "$(dirname "${BASH_SOURCE[0]}")/preflight_https.py" \
                --solo-endpoint-publico --url "${url}" 2>&1)"; then
            printf '%s\n' "${_h05b_out}" >&2
            printf 'HTTPS(URL_PUBLICA_NO_UTILIZABLE): el visor se negaria a arrancar con ella.\n' >&2
            rc=1
        fi
    fi

    if [ "${rc}" -ne 0 ] && [ "${ambiente}" = "lab" ]; then
        printf 'AVISO(lab): lo anterior NO bloquea en laboratorio, pero una\n' >&2
        printf '  instalacion productiva con esto NO se considera completada.\n' >&2
        return 0
    fi
    return "${rc}"
}

# ---------------------------------------------------------------------------
# validar_configuracion_antes_de_parar <viewer.env> <worker.env> <lab|production>
#   RC1-03. La parte del paso 6 de deploy.sh que se puede decidir SIN tocar el
#   sistema, ejecutada ANTES de parar visor y worker (paso 2c). No reimplementa
#   nada: llama a las MISMAS funciones que el paso 6 (viewer secrets, worker.env,
#   rutas de estado del worker, contrato HTTPS). Acumula todas las causas (rc=1 si
#   alguna falla) para que el operador las vea juntas. El paso 6 sigue llamandolas
#   despues (segunda barrera, ya con los secretos normalizados por el paso 5b).
#   `validate_viewer_env` y las rutas de estado del visor ya las exige el paso 2b.
# ---------------------------------------------------------------------------
validar_configuracion_antes_de_parar() {
    local viewer_env="${1:?viewer.env}" worker_env="${2:?worker.env}" ambiente="${3:-production}" rc=0
    S9K_VALIDACION_PREVIA=1 validate_viewer_secrets "${viewer_env}" || rc=1
    if S9K_VALIDACION_PREVIA=1 validate_worker_env "${worker_env}" "${viewer_env}"; then
        validate_state_paths "${worker_env}" worker || rc=1
    else
        rc=1
    fi
    validate_https_contract "${viewer_env}" "${ambiente}" || rc=1
    return "${rc}"
}

# ---------------------------------------------------------------------------
# validate_review_db_var <env_file>
#   C1 (USABLE-V1) · H-04/H-18. El VALOR de S9K_V3_REVIEW_DATABASE_PATH, no solo
#   su presencia. `S9K_V3_REVIEW_DATABASE_PATH=""` pasa la comprobacion de
#   presencia de `validate_viewer_env` (la linea tiene caracteres) y declara...
#   nada. Vacia, solo espacios, relativa, con '#', '?', '%' o caracteres de
#   control (N19), o apuntando a un directorio existente BLOQUEA, y el mensaje
#   NOMBRA la causa real. Nunca crea nada.
#   rc=0 ok, rc=1 mal.
# ---------------------------------------------------------------------------
validate_review_db_var() {
    local env_file="${1}" val
    val="$(_env_value "${env_file}" S9K_V3_REVIEW_DATABASE_PATH)"
    if [ -z "${val//[[:space:]]/}" ]; then
        printf 'BLOCK(review): S9K_V3_REVIEW_DATABASE_PATH esta declarada pero VACIA (o solo espacios)\n' >&2
        return 1
    fi
    case "${val}" in
        /*) ;;
        *) printf 'BLOCK(review): S9K_V3_REVIEW_DATABASE_PATH es RELATIVA: dos procesos con distinto directorio de trabajo resolverian dos almacenes\n' >&2
           return 1 ;;
    esac
    # N19 (P1-2 de la revision de C1): '#', '?' y '%' los interpreta SQLite en
    # una URI `file:` (fragmento, consulta, escape) y cortarian la ruta; los de
    # control no tienen sentido en una ruta. Misma regla que
    # `review_paths.validar_declaracion`.
    case "${val}" in
        *'#'*|*'?'*|*'%'*|*[[:cntrl:]]*)
           printf 'BLOCK(review): caracter no permitido en la ruta del almacen: S9K_V3_REVIEW_DATABASE_PATH contiene #, ?, %% o un caracter de control (SQLite cortaria la ruta como URI)\n' >&2
           return 1 ;;
    esac
    if [ -d "${val}" ]; then
        printf 'BLOCK(review): S9K_V3_REVIEW_DATABASE_PATH apunta a un DIRECTORIO, no a un fichero\n' >&2
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# validate_viewer_env <viewer.env>
#   Falla (rc=1) si el fichero no existe o si falta/está vacía una variable crítica.
#   No imprime valores; solo el NOMBRE de las variables ausentes.
# ---------------------------------------------------------------------------
validate_viewer_env() {
    local env_file="${1}"
    if [ ! -f "${env_file}" ]; then
        printf 'BLOCK: viewer.env no existe: %s\n' "${env_file}" >&2
        return 1
    fi
    local missing=()
    local var
    for var in ${CRITICAL_ENV_VARS}; do
        # Línea var=valor con valor no vacío (ignora comentarios y espacios)
        if ! grep -qE "^[[:space:]]*${var}[[:space:]]*=[[:space:]]*[^[:space:]#].*$" "${env_file}"; then
            missing+=("${var}")
        fi
    done
    if [ "${#missing[@]}" -gt 0 ]; then
        printf 'BLOCK: faltan variables críticas en viewer.env: %s\n' "${missing[*]}" >&2
        return 1
    fi
    # C1: presente != declarada con sentido (vacia, espacios, relativa, directorio).
    validate_review_db_var "${env_file}" || return 1
    # Acceso LAN directo: declarada e invalida -> el visor no arrancaria.
    validate_lan_urls "${env_file}" || return 1
    return 0
}

# ---------------------------------------------------------------------------
# validate_lan_urls <viewer.env>
#   Recuperacion del acceso LAN directo (`http://<IP-LAN>:8088`) que H-05 corte B
#   corto con 400. `S9K_LAN_BASE_URLS` es OPCIONAL: ausente o vacia = ninguna y
#   no se comprueba nada. Declarada, se valida con la MISMA interpretacion que
#   aborta el arranque del visor (`viewer/app/public_endpoint.py`, cargada por
#   `preflight_https.py --solo-urls-lan`): esquema y puerto explicitos, host
#   IPv4 privada (RFC 1918) o nombre sin punto. Invalida -> BLOCK con el codigo.
# ---------------------------------------------------------------------------
validate_lan_urls() {
    local env_file="${1}" val out
    val="$(_env_value "${env_file}" S9K_LAN_BASE_URLS)"
    [ -n "${val//[[:space:]]/}" ] || return 0
    if ! out="$(python3 "$(dirname "${BASH_SOURCE[0]}")/preflight_https.py" \
            --solo-urls-lan --env-file "${env_file}" 2>&1)"; then
        printf '%s\n' "${out}" >&2
        printf 'BLOCK(lan): S9K_LAN_BASE_URLS no es valida: el visor se negaria a arrancar con ella.\n' >&2
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# validate_viewer_unit <unit_file> [<expected_current>]
#   Falla si la unit referencia el layout legacy, si WorkingDirectory/ExecStart no
#   cuelgan de current, si el venv no es de current, o si falta EnvironmentFile.
# ---------------------------------------------------------------------------
validate_viewer_unit() {
    local unit_file="${1}"
    local current_path="${2:-/opt/s9-knowledge/current}"
    if [ ! -f "${unit_file}" ]; then
        printf 'BLOCK: unit no existe: %s\n' "${unit_file}" >&2
        return 1
    fi
    local errs=()
    if grep -q "${LEGACY_LAYOUT}" "${unit_file}"; then
        errs+=("referencia layout legacy ${LEGACY_LAYOUT}")
    fi
    local wd
    wd="$(grep -E '^WorkingDirectory=' "${unit_file}" | head -1 | cut -d= -f2- || true)"
    case "${wd}" in
        "${current_path}"/*) ;;
        *) errs+=("WorkingDirectory no cuelga de ${current_path}: '${wd}'") ;;
    esac
    local exec_line
    exec_line="$(grep -E '^ExecStart=' "${unit_file}" | head -1 || true)"
    case "${exec_line}" in
        *"${current_path}/"*) ;;
        *) errs+=("ExecStart no cuelga de ${current_path}") ;;
    esac
    case "${exec_line}" in
        *"${current_path}/viewer/.venv/"*) ;;
        *) errs+=("venv no pertenece a ${current_path}") ;;
    esac
    if ! grep -qE '^EnvironmentFile=/etc/s9-knowledge/viewer\.env' "${unit_file}"; then
        errs+=("falta EnvironmentFile=/etc/s9-knowledge/viewer.env")
    fi
    # H-06 + H-08: identidad de servicio (autoridad), no root ni www-data.
    local e
    while IFS= read -r e; do [ -n "${e}" ] && errs+=("${e}"); done < <(_identidad_de_unidad_errores "${unit_file}" viewer)
    if [ "${#errs[@]}" -gt 0 ]; then
        for e in "${errs[@]}"; do printf 'BLOCK(unit): %s\n' "${e}" >&2; done
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# _identidad_de_unidad_errores <unit_file> [viewer|worker|health]
#   H-06 + H-08 (§11, N7-N9, M12). Imprime UNA linea por incumplimiento de la
#   identidad que fija la AUTORIDAD: User=/Group= (ni root, ni www-data, ni
#   otro nombre), UMask= y, con `enforce`, S9K_STATE_ENFORCE=1 (la comprobacion
#   de arranque fail-closed). Con el rol (D-2) tambien la declaracion del sandbox del
#   healthcheck: prohibida en visor/worker; en `health` solo con sandbox. Sin salida = cumple.
# ---------------------------------------------------------------------------
_identidad_de_unidad_errores() {
    local unit="${1}" rol="${2:-}" salida
    # C-7 (ronda 2): UNA implementacion con la semantica de systemd (ULTIMO valor de cada
    # clave, espacios alrededor de `=`, continuaciones), en la autoridad: User/Group/UMask
    # de la autoridad, claves de identidad sin duplicar, NoNewPrivileges=yes|true,
    # CapabilityBoundingSet= vacio, sin AmbientCapabilities/DynamicUser/PermissionsStartOnly,
    # sin grupos privilegiados y sin ExecStart* con prefijo `+`/`!` ni lanzado por sudo/su.
    # Leer la PRIMERA linea `User=` (como hacia `_unit_value`) dejaba pasar `User=root`
    # duplicado debajo: systemd usa la ultima.
    local rc=0
    local -a rol_arg=()
    [ -z "${rol}" ] || rol_arg=(--rol "${rol}")
    if salida="$(python3 "${_VD_SS}" unit-check "${unit}" ${rol_arg[@]+"${rol_arg[@]}"})"; then rc=0; else rc=$?; fi
    [ -z "${salida}" ] || printf '%s\n' "${salida}"
    # rc 0 = cumple, 3 = hallazgos (ya impresos); cualquier otro = la autoridad no pudo
    # inspeccionar: eso NO es un "cumple" (sin fail-open).
    case "${rc}" in
        0|3) ;;
        *) echo "la autoridad no pudo inspeccionar la unidad ${unit} (rc=${rc}): no se da por buena" ;;
    esac
    # La validacion de arranque es OBLIGATORIA: una unidad operativa no puede declarar la
    # excepcion de tests/laboratorio ni el interruptor retirado (tambien fuera de [Service]).
    if grep -vE '^[[:space:]]*[#;]' "${unit}" | grep -qE 'S9K_STATE_(VALIDATION|ENFORCE)'; then
        echo "la unidad declara S9K_STATE_VALIDATION/ENFORCE: la comprobacion de estado es obligatoria y no se desactiva en una unidad operativa"
    fi
    # El secreto se lee directamente de /etc (policy SECRET): nada de copiarlo a /run.
    if grep -vE '^[[:space:]]*#' "${unit}" | grep -qE '^(ExecStartPre|RuntimeDirectory)='; then
        echo "la unidad copia el secreto a /run (ExecStartPre/RuntimeDirectory): con la politica SECRET el servicio lo lee directamente de /etc/s9-knowledge/secrets"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# validate_healthcheck_unit <unit_file>
#   H-06 §2/N9. El healthcheck corre con la MISMA identidad (s9knowledge), sin
#   capabilities (CapabilityBoundingSet vacio), sin sudo/setuid.
# ---------------------------------------------------------------------------
validate_healthcheck_unit() {
    local unit_file="${1}" errs=() e
    [ -f "${unit_file}" ] || { printf 'BLOCK(health-unit): unit no existe: %s\n' "${unit_file}" >&2; return 1; }
    # Capabilities, NoNewPrivileges, AmbientCapabilities y PermissionsStartOnly: los mira la
    # MISMA funcion que a visor y worker (C-7, semantica de ultimo valor).
    while IFS= read -r e; do [ -n "${e}" ] && errs+=("${e}"); done < <(_identidad_de_unidad_errores "${unit_file}" health)
    if [ "${#errs[@]}" -gt 0 ]; then
        for e in "${errs[@]}"; do printf 'BLOCK(health-unit): %s\n' "${e}" >&2; done
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# validate_state_paths <env_file> [<role>]
#   H-06 §3/§4/§13 (N5, N6, N17, N18). Las rutas de estado EFECTIVAS (las que
#   el servicio usara, incluidas decisions.jsonl, audit.jsonl y los candidatos
#   de glosario aunque no se declaren) estan declaradas, son absolutas y
#   cuelgan del state root; nada vive en la release. Es la MISMA funcion que
#   usa el arranque del visor y del worker (`service_state.effective_paths`).
# ---------------------------------------------------------------------------
validate_state_paths() {
    python3 "${_VD_SS}" validate-env --env-file "${1:?env}" \
        --state-root "${S9K_STATE_ROOT:-$(python3 "${_VD_SS}" get state_root)}" \
        --role "${2:-viewer}"
}

# ---------------------------------------------------------------------------
# _unit_value <unit_file> <Clave>  -> valor de la PRIMERA linea `Clave=` (sin
#   comentarios). Es lectura de texto: una unidad systemd no tiene otro AST.
# ---------------------------------------------------------------------------
_unit_value() {
    grep -E "^${2}=" "${1}" 2>/dev/null | head -1 | cut -d= -f2- || true
}

# ---------------------------------------------------------------------------
# validate_worker_unit <unit_file> [<current>] [<release_dir>] [<worker.env>]
#   B3 (USABLE-V1) · H-02. La unidad canonica del worker, validada POR EFECTO
#   antes de instalarla:
#     - User=/Group= declarados y distintos de root (no repetir H-08);
#     - UMask=0077, Restart=always, EnvironmentFile=/etc/s9-knowledge/worker.env;
#     - WorkingDirectory y el script colgando de <current>;
#     - ExecStart con `--loop` y `--release-stale-seconds N` (N>0) y SIN
#       `--limit` (el camino que hacia terminar el daemon al instante);
#     - EL INTERPRETE EXISTE Y ES EJECUTABLE: la ruta de ExecStart se traduce
#       de <current> a <release_dir> (la release que se va a activar) y se
#       comprueba en disco, igual que el script del worker. Una unidad que
#       apunta a un venv que nadie creo arranca y muere en bucle con
#       Restart=always: el texto parece correcto y no corre nada;
#     - si se da <worker.env>, su S9K_NEO4J_PASSWORD_FILE es el ORIGEN que la
#       unidad copia en ExecStartPre (un unico secreto, una sola ruta).
#   rc=0 ok, rc=1 BLOCK con cada causa nombrada.
# ---------------------------------------------------------------------------
validate_worker_unit() {
    local unit_file="${1}"
    local current_path="${2:-/opt/s9-knowledge/current}"
    local release_dir="${3:-${current_path}}"
    if [ ! -f "${unit_file}" ]; then
        printf 'BLOCK(worker-unit): unit no existe: %s\n' "${unit_file}" >&2
        return 1
    fi
    local errs=() user group wd exec_line restart tok interprete script
    user="$(_unit_value "${unit_file}" User)"
    group="$(_unit_value "${unit_file}" Group)"
    case "${user}" in ""|root|0) errs+=("User= ausente o root ('${user}'): el worker no corre como root") ;; esac
    case "${group}" in ""|root|0) errs+=("Group= ausente o root ('${group}')") ;; esac
    # H-06 + H-08: la identidad no es «cualquiera que no sea root»: es la de la
    # AUTORIDAD (s9knowledge). www-data u otro nombre -> BLOCK.
    local _e
    while IFS= read -r _e; do [ -n "${_e}" ] && errs+=("${_e}"); done < <(_identidad_de_unidad_errores "${unit_file}" worker)
    restart="$(_unit_value "${unit_file}" Restart)"
    [ "${restart}" = "always" ] || errs+=("Restart distinto de always: '${restart}'")
    grep -qE '^EnvironmentFile=/etc/s9-knowledge/worker\.env$' "${unit_file}" \
        || errs+=("falta EnvironmentFile=/etc/s9-knowledge/worker.env")
    if grep -q "${LEGACY_LAYOUT}" "${unit_file}"; then
        errs+=("referencia layout legacy ${LEGACY_LAYOUT}")
    fi
    wd="$(_unit_value "${unit_file}" WorkingDirectory)"
    case "${wd}" in
        "${current_path}"/*) ;;
        *) errs+=("WorkingDirectory no cuelga de ${current_path}: '${wd}'") ;;
    esac
    exec_line="$(_unit_value "${unit_file}" ExecStart)"
    # El interprete es el primer token que no es /usr/bin/env ni VAR=valor.
    interprete=""; script=""
    for tok in ${exec_line}; do
        case "${tok}" in /usr/bin/env|*=*) continue ;; esac
        if [ -z "${interprete}" ]; then interprete="${tok}"; continue; fi
        script="${tok}"; break
    done
    case "${interprete}" in
        "${current_path}/data-engine/.venv/bin/"*) ;;
        *) errs+=("el interprete no es el venv del motor de ${current_path}: '${interprete}'") ;;
    esac
    case "${script}" in
        "${current_path}/data-engine/app/jobs/worker.py") ;;
        *) errs+=("ExecStart no ejecuta ${current_path}/data-engine/app/jobs/worker.py: '${script}'") ;;
    esac
    local en_release
    en_release="${release_dir}${interprete#"${current_path}"}"
    if [ ! -x "${en_release}" ]; then
        errs+=("el interprete de ExecStart no existe o no es ejecutable en la release: ${en_release}")
    fi
    en_release="${release_dir}${script#"${current_path}"}"
    [ -f "${en_release}" ] || errs+=("el script del worker no existe en la release: ${en_release}")
    case " ${exec_line} " in *" --loop "*) ;; *) errs+=("ExecStart sin --loop: no es un daemon") ;; esac
    case " ${exec_line} " in *" --limit "*|*" --limit="*|*" --once "*)
        errs+=("ExecStart con --limit/--once: el worker terminaria en vez de esperar trabajo") ;;
    esac
    if ! printf '%s\n' "${exec_line}" | grep -qE -- '--release-stale-seconds[ =][1-9][0-9]*( |$)'; then
        errs+=("ExecStart sin --release-stale-seconds N>0: un job huerfano no se liberaria nunca")
    fi
    if [ "${#errs[@]}" -gt 0 ]; then
        local e
        for e in "${errs[@]}"; do printf 'BLOCK(worker-unit): %s\n' "${e}" >&2; done
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# release_entiende_la_identidad <release_dir>
#   C-4 (ronda 2, §15). ¿Se puede REACTIVAR esta release con el estado actual
#   (s9knowledge 0700/0600)? Solo si SUS PROPIAS unidades (las que trae en la
#   release) declaran la identidad vigente y pasan el gate: visor
#   (validate_viewer_unit) y worker (validate_worker_unit, con su interprete y su
#   script en ESA release). Una release anterior a H-06 (visor root, worker
#   www-data, o sin unidad de worker) no puede leer el estado migrado: NO se
#   reactiva. La usan el rollback AUTOMATICO de deploy.sh y rollback-release.sh
#   (una sola comprobacion). Los BLOCK(...) salen por stderr: son el diagnostico.
# ---------------------------------------------------------------------------
release_entiende_la_identidad() {
    local dir="${1:?release}"
    local current="${S9K_ROOT:-/opt/s9-knowledge}/current"
    [ -d "${dir}" ] || { printf 'BLOCK(rollback): la release %s no existe\n' "${dir}" >&2; return 1; }
    validate_viewer_unit "${dir}/viewer/systemd/s9-knowledge-viewer.service" "${current}" || return 1
    validate_worker_unit "${dir}/data-engine/systemd/s9-knowledge-worker.service" "${current}" "${dir}" || return 1
    return 0
}

# Permite ejecutar como CLI: validate_deploy.sh env <file> | unit <file> [current]
if [ "${BASH_SOURCE[0]}" = "${0}" ]; then
    case "${1:-}" in
        env)     validate_viewer_env "${2:?falta ruta viewer.env}" ;;
        https)   validate_https_contract "${2:?falta ruta viewer.env}" "${3:-production}" ;;
        unit)    validate_viewer_unit "${2:?falta ruta unit}" "${3:-/opt/s9-knowledge/current}" "${4:-}" ;;
        health-unit) validate_healthcheck_unit "${2:?falta ruta unit}" ;;
        state-paths) validate_state_paths "${2:?falta ruta env}" "${3:-viewer}" ;;
        worker-env)  validate_worker_env "${2:?falta ruta worker.env}" "${3:-}" ;;
        worker-unit) validate_worker_unit "${2:?falta ruta unit}" "${3:-/opt/s9-knowledge/current}" "${4:-}" "${5:-}" ;;
        csrf)    validate_csrf_secret "${2:?falta ruta viewer.env}" ;;
        secrets) validate_viewer_secrets "${2:?falta ruta viewer.env}" ;;
        secret-file) validate_secret_file "${2:?falta ruta fichero}" ;;
        providers-key) validate_providers_key "${2:?falta ruta fichero}" ;;
        *) printf 'uso: validate_deploy.sh env|csrf|secrets <viewer.env> | https <viewer.env> [lab|production] | unit <unit> [current] | worker-env <worker.env> [viewer.env] | worker-unit <unit> [current] [release] [worker.env] | secret-file <path>\n' >&2; exit 2 ;;
    esac
fi
