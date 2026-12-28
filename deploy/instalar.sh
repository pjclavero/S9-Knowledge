#!/usr/bin/env bash
# Instala o actualiza S9-Knowledge en esta máquina. Se puede repetir: con lo mismo, deja lo mismo.
#
#   sudo deploy/instalar.sh [--config /etc/s9-knowledge/instalacion.env] [--sin-arrancar] [--sustituir-version-anterior]
#
# --sin-arrancar                 lo deja todo preparado y comprobado, sin cambiar de versión ni tocar los servicios
# --sustituir-version-anterior   para y deshabilita los servicios de la versión anterior (V3). No borra nada suyo
#
# Nunca borra datos, versiones anteriores ni /opt/s9-knowledge/current. No pide ni escribe ninguna contraseña.
set -euo pipefail
umask 022
export LC_ALL=C.UTF-8

BASE=/opt/s9-knowledge
ETC=/etc/s9-knowledge
ESTADO=/var/lib/s9-knowledge/producto
SECRETOS=$ETC/secretos
USUARIO=s9knowledge
ANTERIORES=(s9-knowledge-viewer.service s9-knowledge-worker.service s9-knowledge-healthcheck.timer)
CONFIG=$ETC/instalacion.env
ARRANCAR=si
SUSTITUIR=no

paso() { printf '\n== %s\n' "$*"; }
aviso() { printf 'AVISO: %s\n' "$*" >&2; }
error() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case $1 in
    --config) [[ $# -ge 2 ]] || error "--config necesita un fichero"; CONFIG=$2; shift 2 ;;
    --sin-arrancar) ARRANCAR=no; shift ;;
    --sustituir-version-anterior) SUSTITUIR=si; shift ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) error "no conozco la opción $1" ;;
  esac
done
[[ $EUID -eq 0 ]] || error "hace falta ser root"
command -v systemctl >/dev/null || error "hace falta systemd"

# ------------------------------------------------------------------ datos de la instalación
# Se lee como texto, no se ejecuta.
declare -A C=([PROXY_RED]='' [WEB_ESCUCHA]=127.0.0.1 [WEB_PUERTO]=8088 [NEO4J_USUARIO]=neo4j [NEO4J_CLAVE_FICHERO]='' [NEO4J_BASE]='' [OLLAMA_MODELO]=qwen2.5:7b
  [E5_REVISION]='' [BOVEDAS_MONTAJE]='' [BOVEDAS_UNIDAD]='' [IA_GUARDA_CMD]='' [IA_GUARDA_CONFIG]=/etc/s9k-ia-guarda [IA_GUARDA_EMERGENCIA]='' [IA_GUARDA_AMBIGUO]=''
  [IA_GUARDA_PLAZO_S]='' [VIGILANTE_FICHERO]='' [SIN_VIGILANCIA]=suspender [INGESTA_RESERVA]=ninguna [RECURSOS_CAPACIDAD_MIB]='' [RECURSOS_MARGEN_MIB]=''
  [INGESTA_MEMORIA_ALTA]=5400M [INGESTA_MEMORIA_MAX]=6000M [WEB_MEMORIA_ALTA]=900M [WEB_MEMORIA_MAX]=1200M [PYTHON]=python3 [INSTALAR_PAQUETES]=no)
OBLIGATORIOS=(SHA ORIGEN BOVEDAS_RAIZ URL_PUBLICA NEO4J_URL OLLAMA_URL STANZA_DIR HF_HOME E5_DIR)
for k in "${OBLIGATORIOS[@]}"; do C[$k]=; done
[[ -r $CONFIG ]] || error "no se puede leer $CONFIG (parte de deploy/instalacion.env.ejemplo)"
while IFS= read -r linea || [[ -n $linea ]]; do
  linea=${linea%$'\r'}
  [[ $linea =~ ^[[:space:]]*(#|$) ]] && continue
  [[ $linea =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]] || error "línea no válida en $CONFIG (NOMBRE=valor)"
  k=${BASH_REMATCH[1]} v=${BASH_REMATCH[2]}
  [[ -v C[$k] ]] || error "$CONFIG: no conozco $k"
  # systemd interpretaría las comillas y las barras invertidas; así el valor es el mismo en todas partes.
  [[ $v != *[\"\'\\]* && $v != [[:space:]]* && $v != *[[:space:]] ]] || error "$CONFIG: $k no puede llevar comillas, barras invertidas ni espacios a los lados"
  C[$k]=$v
done < "$CONFIG"
for k in "${OBLIGATORIOS[@]}"; do [[ -n ${C[$k]} ]] || error "$CONFIG: falta $k"; done
[[ ${C[SHA]} =~ ^[0-9a-f]{40}$ && ${C[SHA]} != 0000000000000000000000000000000000000000 ]] || error "SHA: hacen falta los 40 caracteres del commit"
[[ ${C[URL_PUBLICA]} =~ ^https://[^/,]+(,https://[^/,]+)*$ ]] || error "URL_PUBLICA: https://nombre, sin barra final"
[[ ${C[NEO4J_URL]}${C[OLLAMA_URL]} != *@* ]] || error "NEO4J_URL y OLLAMA_URL no pueden llevar usuario ni contraseña"
[[ ${C[WEB_PUERTO]} =~ ^[0-9]{2,5}$ ]] || error "WEB_PUERTO no es un número"
[[ ${C[SIN_VIGILANCIA]} =~ ^(suspender|conservador)$ ]] || error "SIN_VIGILANCIA: suspender o conservador"
[[ ${C[INGESTA_RESERVA]} =~ ^(ninguna|evaluacion)$ ]] || error "INGESTA_RESERVA: ninguna o evaluacion"
for k in BOVEDAS_RAIZ BOVEDAS_MONTAJE STANZA_DIR HF_HOME E5_DIR NEO4J_CLAVE_FICHERO VIGILANTE_FICHERO; do
  [[ -z ${C[$k]} || ${C[$k]} == /* ]] || error "$k: hace falta la ruta completa"
  [[ ${C[$k]} != *[[:space:]%]* ]] || error "$k: la ruta no puede llevar espacios ni «%»"
done
GUARDA=${C[IA_GUARDA_CMD]}
case $GUARDA in
  ninguna) GUARDA= ;;
  '') if [[ -x /usr/local/bin/s9k-ia-guarda ]]; then GUARDA=/usr/local/bin/s9k-ia-guarda; fi ;;
esac

# ------------------------------------------------------------------ sistema
paso "Sistema"
PY=${C[PYTHON]}
faltan=()
for par in git:git tar:tar pdftotext:poppler-utils tesseract:tesseract-ocr runuser:util-linux mountpoint:util-linux; do
  command -v "${par%%:*}" >/dev/null || faltan+=("${par##*:}")
done
command -v "$PY" >/dev/null || faltan+=(python3)
"$PY" -c 'import ensurepip, venv' 2>/dev/null || faltan+=(python3-venv)
{ command -v tesseract >/dev/null && [[ $'\n'$(tesseract --list-langs 2>/dev/null)$'\n' == *$'\nspa\n'* ]]; } || faltan+=(tesseract-ocr-spa)
if [[ ${#faltan[@]} -gt 0 ]]; then
  if [[ ${C[INSTALAR_PAQUETES]} == si ]] && command -v apt-get >/dev/null; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${faltan[@]}"
  else
    error "faltan paquetes del sistema (nombres de Debian): ${faltan[*]}"
  fi
fi
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || error "hace falta Python 3.11 o posterior"
for u in "${ANTERIORES[@]}"; do
  if [[ $SUSTITUIR == no ]] && systemctl is-active --quiet "$u"; then
    aviso "sigue en marcha $u, de la versión anterior. Para pararlo y deshabilitarlo: --sustituir-version-anterior"
  fi
done

# ------------------------------------------------------------------ usuario, carpetas y claves
paso "Usuario y carpetas"
getent group "$USUARIO" >/dev/null || groupadd --system "$USUARIO"
id "$USUARIO" >/dev/null 2>&1 || useradd --system --gid "$USUARIO" --home-dir "$ESTADO" --no-create-home --shell /usr/sbin/nologin "$USUARIO"
if [[ -n $GUARDA && -e ${C[IA_GUARDA_CONFIG]} ]]; then
  grupo=$(stat -c %G "${C[IA_GUARDA_CONFIG]}")
  if [[ $grupo == root || $grupo == UNKNOWN ]]; then aviso "${C[IA_GUARDA_CONFIG]} es del grupo $grupo: si la guarda necesita leerlo, dale un grupo propio"
  elif [[ " $(id -nG "$USUARIO") " != *" $grupo "* ]]; then usermod -aG "$grupo" "$USUARIO"; fi
fi
for d in "$BASE" "$BASE/releases" "$BASE/entornos" "$ETC" "$(dirname "$ESTADO")"; do [[ -d $d ]] || install -d -m 0755 "$d"; done     # si ya está, no se toca
install -d -m 0700 -o "$USUARIO" -g "$USUARIO" "$ESTADO" "$ESTADO"/{ingesta,proveedores,conexiones,recursos,web}
install -d -m 0750 -o root -g "$USUARIO" "$SECRETOS"
como() { (cd / && runuser -u "$USUARIO" -- "$@"); }
for d in "$BASE" "$ETC" "$ESTADO"; do como test -x "$d" || error "el usuario $USUARIO no puede entrar en $d: revisa los permisos de esa carpeta y de las de encima"; done
como test -r "${C[BOVEDAS_RAIZ]}" -a -x "${C[BOVEDAS_RAIZ]}" || error "el usuario $USUARIO no puede leer las bóvedas. Un montaje FUSE (rclone) solo lo ve quien lo monta: móntalo con ese usuario, o con allow_other"
[[ -z ${C[BOVEDAS_MONTAJE]} ]] || como mountpoint -q "${C[BOVEDAS_MONTAJE]}" || error "BOVEDAS_MONTAJE no está montado"
for k in STANZA_DIR HF_HOME E5_DIR; do como test -r "${C[$k]}" -a -x "${C[$k]}" || error "el usuario $USUARIO no puede leer $k"; done

CLAVE_NEO4J=
if [[ -n ${C[NEO4J_CLAVE_FICHERO]} ]]; then
  CLAVE_NEO4J=$SECRETOS/neo4j.clave
  if [[ ${C[NEO4J_CLAVE_FICHERO]} != "$CLAVE_NEO4J" && -e ${C[NEO4J_CLAVE_FICHERO]} ]]; then
    install -m 0600 -o "$USUARIO" -g "$USUARIO" "${C[NEO4J_CLAVE_FICHERO]}" "$CLAVE_NEO4J"
  fi
  [[ -s $CLAVE_NEO4J ]] || error "no está el fichero de la clave de Neo4j"
  chown "$USUARIO:$USUARIO" "$CLAVE_NEO4J" && chmod 0600 "$CLAVE_NEO4J"
else
  aviso "sin NEO4J_CLAVE_FICHERO: se entra en Neo4j sin contraseña"
fi
# La de los proveedores se genera sola y no se cambia nunca: sin ella no se descifran las credenciales guardadas.
MAESTRA=$SECRETOS/proveedores.clave
if [[ ! -e $MAESTRA ]]; then
  [[ ! -e $ESTADO/proveedores/credenciales.json ]] || error "hay credenciales guardadas y falta $MAESTRA: recupérala antes de seguir"
  (umask 077 && head -c 48 /dev/urandom | base64 -w0 > "$MAESTRA.nueva")
  chown "$USUARIO:$USUARIO" "$MAESTRA.nueva" && mv "$MAESTRA.nueva" "$MAESTRA"
  echo "Generada la clave maestra de proveedores. Guárdala con tus copias."
fi

# ------------------------------------------------------------------ código
paso "Código ${C[SHA]}"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
PARTES=(contracts engine integration web deploy LICENSE README.md)
if [[ -f ${C[ORIGEN]} ]]; then
  [[ $(git get-tar-commit-id < "${C[ORIGEN]}" 2>/dev/null) == "${C[SHA]}" ]] || error "ese fichero no es un «git archive --format=tar» de ese commit"
  cp "${C[ORIGEN]}" "$TMP/codigo.tar"
else
  REPO=${C[ORIGEN]}
  if [[ $REPO == https://* ]]; then
    git init -q --bare "$TMP/repo" && git -C "$TMP/repo" fetch -q --depth 1 "$REPO" "${C[SHA]}" || error "no se puede traer ese commit"
    REPO=$TMP/repo
  fi
  G=(git -c "safe.directory=*" -C "$REPO")
  "${G[@]}" cat-file -e "${C[SHA]}^{commit}" 2>/dev/null || error "ese commit no está en ORIGEN"
  "${G[@]}" archive --format=tar "${C[SHA]}" -- "${PARTES[@]}" > "$TMP/codigo.tar" || error "no se puede extraer ese commit (¿es anterior a deploy/?)"
fi
RELEASE=
for d in "$BASE"/releases/"${C[SHA]}"-*/; do       # la misma versión, ya instalada y entera: se usa
  if [[ -f ${d}VERSION && $(<"${d}VERSION") == "${C[SHA]}" ]]; then RELEASE=${d%/}; fi
done
if [[ -z $RELEASE ]]; then
  RELEASE=$BASE/releases/${C[SHA]}-$(date +%Y%m%d-%H%M%S)
  mkdir "$RELEASE"
  tar -xf "$TMP/codigo.tar" -C "$RELEASE" --no-same-owner --no-same-permissions "${PARTES[@]}"
fi
[[ -f $RELEASE/integration/s9k_integracion/escritor/preparar_esquema.py ]] || error "esta versión no trae s9k_integracion.escritor.preparar_esquema: sin él falla la primera publicación"

# ------------------------------------------------------------------ dependencias, en un entorno que comparten las versiones con los mismos manifiestos
paso "Dependencias"
MANIFIESTOS=("$RELEASE/engine/requirements.lock" "$RELEASE/integration/requirements.txt" "$RELEASE/web/requirements.txt")
VENV=$BASE/entornos/$(cat "${MANIFIESTOS[@]}" | sha256sum | cut -c1-12)
if [[ -x $VENV/bin/python ]] && "$VENV/bin/python" -m pip check; then
  echo "Se usa el que ya hay: $VENV"
else
  [[ ! -e $VENV ]] || error "$VENV está incompleto (¿se está creando ahora mismo?): termínalo o quítalo de ahí, y repite"
  # En otro sitio y se mueve al final sería lo limpio, pero un venv lleva su ruta dentro: la marca dice si se quedó a medias.
  "$PY" -m venv "$VENV"
  "$VENV/bin/python" -m pip install --disable-pip-version-check --no-input --no-deps \
    -r "${MANIFIESTOS[0]}" -r "${MANIFIESTOS[1]}" -r "${MANIFIESTOS[2]}" || { mv "$VENV" "$VENV.fallido-$(date +%s)"; error "no se han podido instalar las dependencias"; }
  "$VENV/bin/python" -m pip check
fi
como test -x "$VENV/bin/python" || error "el usuario $USUARIO no puede usar $VENV"
ln -sfn "$VENV" "$RELEASE/venv"
"$VENV/bin/python" -m compileall -q "$RELEASE"/{contracts,engine,integration,web,deploy} || aviso "no se ha podido precompilar todo el código"
printf '%s\n' "${C[SHA]}" > "$RELEASE/VERSION"

# ------------------------------------------------------------------ configuración: se prepara aparte y se pone en su sitio cuando todo está comprobado
paso "Configuración"
codigo_en() { printf '%s/contracts:%s/engine:%s/integration:%s/web:%s/deploy' "$1" "$1" "$1" "$1" "$1"; }
entorno() {      # carpeta del código, configuración del worker
  cat <<FIN
# Lo escribe deploy/instalar.sh. No lo edites: cambia instalacion.env y vuelve a instalar. Sin secretos.
PYTHONPATH=$(codigo_en "$1")
PYTHONUNBUFFERED=1
PYTHONDONTWRITEBYTECODE=1
S9K_CONFIG_WORKER=$2
S9K_WEB_CUENTAS=$ESTADO/web/cuentas.db
S9K_WEB_ORIGENES=${C[URL_PUBLICA]}
S9K_WEB_PROXIES=${C[PROXY_RED]}
S9K_WEB_CONEXIONES=$ESTADO/conexiones
S9K_WEB_ESCUCHA=${C[WEB_ESCUCHA]}
S9K_WEB_PUERTO=${C[WEB_PUERTO]}
S9K_NEO4J_URL=${C[NEO4J_URL]}
S9K_NEO4J_USUARIO=${C[NEO4J_USUARIO]}
S9K_PROVIDERS_MASTER_KEY_FILE=$MAESTRA
S9K_OLLAMA_URL=${C[OLLAMA_URL]}
S9K_MODELOS_PRODUCTO=${C[OLLAMA_MODELO]}
S9K_STANZA_DIR=${C[STANZA_DIR]}
S9K_E5_DIR=${C[E5_DIR]}
HF_HOME=${C[HF_HOME]}
HF_HUB_OFFLINE=1
TRANSFORMERS_OFFLINE=1
HF_HUB_DISABLE_TELEMETRY=1
S9K_RECURSOS_DIR=$ESTADO/recursos
S9K_SIN_VIGILANCIA=${C[SIN_VIGILANCIA]}
S9K_MOTOR_COMMIT=${C[SHA]}
S9K_ENGINE_COMMIT=${C[SHA]}
FIN
  # Lo optativo, solo si está: vacío no es lo mismo que ausente.
  local par
  for par in "S9K_NEO4J_CLAVE_FICHERO=$CLAVE_NEO4J" "S9K_E5_REVISION=${C[E5_REVISION]}" "S9K_IA_GUARDA_CMD=$GUARDA" "S9K_VIGILANTE_FICHERO=${C[VIGILANTE_FICHERO]}" \
    "S9K_IA_GUARDA_EMERGENCIA=${C[IA_GUARDA_EMERGENCIA]}" "S9K_IA_GUARDA_AMBIGUO=${C[IA_GUARDA_AMBIGUO]}" "S9K_IA_GUARDA_PLAZO_S=${C[IA_GUARDA_PLAZO_S]}" \
    "S9K_RECURSOS_CAPACIDAD_MIB=${C[RECURSOS_CAPACIDAD_MIB]}" "S9K_RECURSOS_MARGEN_MIB=${C[RECURSOS_MARGEN_MIB]}"; do
    if [[ -n ${par#*=} ]]; then printf '%s\n' "$par"; fi
  done
}
RAIZ=${C[BOVEDAS_RAIZ]} DIR_ESTADO=$ESTADO NEO4J_BASE=${C[NEO4J_BASE]} "$PY" - > "$ETC/worker.json.nuevo" <<'FIN'
import json, os
e = os.environ
json.dump({"raiz": e["RAIZ"], "estado": e["DIR_ESTADO"] + "/ingesta", "evaluacion": "no-es-evaluacion", "motor": "s9k_engine:crear_motor",
           "proveedores": e["DIR_ESTADO"] + "/proveedores", "escritor_opciones": {"base": e["NEO4J_BASE"]} if e["NEO4J_BASE"] else {},
           "worker_id": "worker-1"}, __import__("sys").stdout, ensure_ascii=False, indent=1)
FIN
entorno "$RELEASE" "$ETC/worker.json.nuevo" > "$ETC/producto.env.nuevo"
chown "root:$USUARIO" "$ETC"/{worker.json,producto.env}.nuevo && chmod 0640 "$ETC"/{worker.json,producto.env}.nuevo

paso "Comprobación previa"
nueva() { S9K_PRODUCTO_ENV=$ETC/producto.env.nuevo S9K_VENV=$VENV bash "$RELEASE/deploy/orden.sh" "$@"; }
nueva comprobar_instalacion --previa || error "no se ha cambiado nada en marcha: corrige lo que falla y repite"
if [[ $ARRANCAR == no ]]; then
  echo; echo "Preparada en $RELEASE. No se ha cambiado de versión ni tocado Neo4j ni los servicios."
  exit 0
fi

# ------------------------------------------------------------------ cambio de versión
paso "Servicios"
if [[ $SUSTITUIR == si ]]; then
  for u in "${ANTERIORES[@]}"; do
    if systemctl cat "$u" >/dev/null 2>&1; then systemctl disable --now "$u"; echo "Parado y deshabilitado $u"; fi
  done
fi
for s in ingesta web; do
  if systemctl is-active --quiet "s9-knowledge-$s"; then systemctl stop "s9-knowledge-$s"; fi      # la ingesta termina antes el trabajo en curso: puede tardar
done
atras() {      # todavía no se ha cambiado nada de lo instalado: lo que hubiera vuelve a arrancar
  for s in ingesta web; do if [[ -e /etc/systemd/system/s9-knowledge-$s.service ]]; then systemctl start "s9-knowledge-$s" || true; fi; done
  error "$1; no se ha cambiado de versión"
}
nueva s9k_integracion.escritor.preparar_esquema || atras "no se ha podido preparar el esquema de Neo4j"
nueva proveedor_inicial || atras "no se ha podido dar de alta Ollama"

entorno "$BASE/actual" "$ETC/worker.json" > "$ETC/producto.env.nuevo"
mv "$ETC/worker.json.nuevo" "$ETC/worker.json"
mv "$ETC/producto.env.nuevo" "$ETC/producto.env"
PREVIA=$(readlink -f "$BASE/actual" 2>/dev/null || true)
ln -s "$RELEASE" "$BASE/.actual.$$" && mv -T "$BASE/.actual.$$" "$BASE/actual"

ORDEN="$BASE/actual/venv/bin/python -m s9k_integracion.orden_worker --config $ETC/worker.json --continuo"
if [[ ${C[INGESTA_RESERVA]} == evaluacion ]]; then ORDEN="$BASE/actual/venv/bin/python -m s9k_integracion.recursos ejecutar --tipo evaluacion --etiqueta ingesta -- $ORDEN"; fi
MONTAJE=
if [[ -n ${C[BOVEDAS_MONTAJE]} ]]; then MONTAJE="ExecStartPre=$(command -v mountpoint) -q ${C[BOVEDAS_MONTAJE]}"; fi
for s in ingesta web; do
  t=$(<"$RELEASE/deploy/systemd/s9-knowledge-$s.service")
  t=${t//@UNIDAD_MONTAJE@/"${C[BOVEDAS_UNIDAD]}"}
  t=${t//@COMPROBAR_MONTAJE@/"$MONTAJE"}
  t=${t//@INGESTA@/"$ORDEN"}
  for k in INGESTA_MEMORIA_ALTA INGESTA_MEMORIA_MAX WEB_MEMORIA_ALTA WEB_MEMORIA_MAX; do t=${t//"@$k@"/"${C[$k]}"}; done
  printf '%s\n' "$t" > "/etc/systemd/system/s9-knowledge-$s.service"
done
systemctl daemon-reload
systemctl enable s9-knowledge-ingesta.service s9-knowledge-web.service
systemctl restart s9-knowledge-ingesta.service

CUENTAS=$ESTADO/web/cuentas.db
if [[ ! -e $CUENTAS ]]; then
  cat <<FIN

Falta el primer administrador. Pide la contraseña por el terminal; no la pongas en la orden:

  sudo $BASE/actual/deploy/orden.sh s9k_web.primer_administrador $CUENTAS NOMBRE
  sudo systemctl start s9-knowledge-web
  sudo $BASE/actual/deploy/comprobar.sh ${C[SHA]}
FIN
  exit 0
fi
systemctl restart s9-knowledge-web.service
sleep 15
paso "Comprobación"
if ! bash "$RELEASE/deploy/comprobar.sh" "${C[SHA]}"; then
  if [[ -n $PREVIA && $PREVIA != "$RELEASE" ]]; then aviso "la versión anterior sigue en $PREVIA: para volver, pon su SHA en $CONFIG y repite"; fi
  exit 1
fi
