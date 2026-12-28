#!/usr/bin/env bash
# Una orden del producto, con el usuario y el entorno del servicio:  sudo deploy/orden.sh MODULO [ARGUMENTOS…]
# p. ej.  sudo /opt/s9-knowledge/actual/deploy/orden.sh s9k_integracion.recursos estado
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Hace falta ser root." >&2; exit 2; }
[[ $# -ge 1 ]] || { sed -n '2,3p' "$0" >&2; exit 2; }
# El entorno no lleva secretos: solo rutas y direcciones.
mapfile -t entorno < <(grep -E '^[A-Z][A-Z0-9_]*=' "${S9K_PRODUCTO_ENV:-/etc/s9-knowledge/producto.env}")
[[ ${#entorno[@]} -gt 0 ]] || { echo "No hay instalación: falta producto.env." >&2; exit 2; }
cd /
exec runuser -u s9knowledge -- /usr/bin/env -i PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 HOME=/var/lib/s9-knowledge/producto TERM="${TERM:-dumb}" \
  "${entorno[@]}" "${S9K_VENV:-/opt/s9-knowledge/actual/venv}/bin/python" -m "$@"
