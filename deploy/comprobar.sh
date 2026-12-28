#!/usr/bin/env bash
# Comprueba la instalación:  sudo /opt/s9-knowledge/actual/deploy/comprobar.sh [SHA_ESPERADO]
# No cambia nada. Sale con 1 si algo falla. Que todo salga bien dice que está en marcha, no que el conocimiento extraído sea bueno.
set -uo pipefail
export LC_ALL=C.UTF-8
[[ $EUID -eq 0 ]] || { echo "Hace falta ser root." >&2; exit 2; }
AQUI=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
ACTUAL=/opt/s9-knowledge/actual
fallos=0
bien() { printf 'bien   %s\n' "$*"; }
mal() { printf 'FALLA  %s\n' "$*"; fallos=$((fallos + 1)); }

sha=$(cat "$ACTUAL/VERSION" 2>/dev/null || true)
if [[ -z $sha ]]; then mal "no hay ninguna versión en $ACTUAL"
elif [[ -n ${1:-} && $1 != "$sha" ]]; then mal "instalado $sha, y se esperaba $1"
else bien "instalado $sha ($(readlink -f "$ACTUAL"))"; fi

for s in web ingesta; do
  u=s9-knowledge-$s.service
  estado=$(systemctl is-active "$u" 2>/dev/null || true)
  if [[ $estado == active ]]; then
    bien "servicio $s: activo, $(systemctl show -p NRestarts --value "$u") reinicios"
    # Un proceso anterior al último cambio de versión sigue con la vieja.
    [[ $(date -d "$(systemctl show -p ExecMainStartTimestamp --value "$u")" +%s 2>/dev/null || echo 0) -ge $(stat -c %Y "$ACTUAL" 2>/dev/null || echo 0) ]] || mal "servicio $s: arrancó antes de instalar esta versión; reinícialo"
  elif [[ $s == ingesta && $(systemctl show -p ExecMainStatus --value "$u" 2>/dev/null) == 7 ]]; then
    mal "servicio $s: detenida por una parada de emergencia, no está rota: se levanta en la web («Procesamiento») y vuelve sola en un minuto o dos"
  else
    mal "servicio $s: ${estado:-desconocido} (journalctl -u $u)"
  fi
  systemctl is-enabled --quiet "$u" 2>/dev/null || mal "servicio $s: no arrancará con la máquina"
done

"$AQUI/orden.sh" comprobar_instalacion || fallos=$((fallos + 1))         # lo demás, con el usuario y el entorno del servicio
if [[ $fallos -gt 0 ]]; then echo "Con fallos."; exit 1; fi
echo "Todo en marcha."
