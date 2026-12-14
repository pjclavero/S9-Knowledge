# Copia de seguridad automática

`deploy.sh` (paso **16a**, después del healthcheck del paso 16) instala
`s9-knowledge-backup.service` y `s9-knowledge-backup.timer` en
`/etc/systemd/system`, recarga systemd si cambiaron y **habilita el timer**
(`enable --now`), comprobando por efecto que queda habilitado y activo. Si
`viewer.env` no declara `S9K_BACKUP_ROOT` ni `S9K_BACKUP_DIR`, no instala nada
y lo avisa: el control de salud tampoco miraría ninguna copia.

Sustituye a la antigua propuesta no instalada (`deploy/propuestas/backup-automatico/`,
deuda TD-H06-01), que se retira.

## Cuándo: 04:30, hora de Madrid

`OnCalendar=*-*-* 04:30:00 Europe/Madrid`, con `RandomizedDelaySec=10m` y
`Persistent=true`.

- **Fuera de la ventana 01:30-03:45**, en la que corre la copia del hipervisor
  y la máquina va cargada: medir o copiar ahí degrada a ambos.
- **Franja de menor uso** del producto: la copia **PARA Neo4j** unos minutos
  (ver abajo), y a esa hora no hay nadie consultando ni ingiriendo.
- Termina con margen de sobra antes de la mañana, y el control de salud
  (aviso a las 26 h, fallo a las 48 h) la ve fresca todo el día.
- `Persistent=true`: si la máquina estaba apagada a las 04:30, la copia corre
  al arrancar. Si ese arranque cae dentro de 01:30-03:45, la copia se hace
  igual: un día sin copia es peor que una copia en mala hora.

## ATENCIÓN: la copia para Neo4j

El dump de Neo4j lo hace `scripts/backup/neo4j-backup.sh`, que **detiene el
contenedor de Neo4j**, ejecuta `neo4j-admin database dump` y lo vuelve a
arrancar (la edición community no admite copia en caliente). Durante esos
minutos el visor no puede leer el grafo y una ingesta que escriba en él
fallaría. Por eso la hora es la de menor uso. Las variables del guion
(`NEO4J_CONTAINER`, `NEO4J_DATA_DIR`, `NEO4J_IMAGE`) se declaran, si difieren
del defecto, en `/etc/s9-knowledge/backup.env`.

Si una instalación no puede permitirse la parada, `S9K_BACKUP_NEO4J=no` en
`/etc/s9-knowledge/backup.env` copia solo SQLite y lo declara en
`meta/despliegue.txt` (`neo4j=NO_INCLUIDA`). Esa copia **no** recupera el grafo.

Si el dump falla o no deja un `neo4j.dump` con contenido, **no se publica
nada** (el guion sale con error y el temporal se borra).

## Qué contiene cada copia

`<raíz>/auto-AAAAMMDD-HHMMSS/` (hora UTC):

| Fichero | Origen |
|---|---|
| `auth.db`, `jobs.db` | `S9K_AUTH_DB_PATH`, `S9K_JOBS_DB` de `viewer.env` |
| `review.db` | `S9K_V3_REVIEW_DATABASE_PATH`, si está declarada y existe |
| `neo4j/neo4j.dump` | `neo4j-backup.sh` |
| `meta/despliegue.txt` | release, fecha, qué se incluyó y qué no |
| `SHA256SUMS` | una línea `hash  fichero` por cada uno de los anteriores |

Lo que el control de salud (`check_backups`) exige, y por eso lo cumple: menos
de 48 h, `integrity_check` correcto en cada `.db`, `SHA256SUMS` que cuadra, sin
`-wal` pendiente, directorio sin permisos para terceros. Cada conjunto es del
**usuario de servicio**, con directorios `0700` y ficheros `0600`.

## Qué NO incluye

El backup/restore del STATE ROOT NO contiene la bóveda externa (`S9K_VAULT_ROOT`): la bóveda
y su `perfil-operador.json` son contenido del operador (fuera del state root) y su copia es
responsabilidad del administrador. Cada copia lo declara en `meta/despliegue.txt`
(`boveda_externa=NO_INCLUIDA`), para que un restore no la dé por recuperada.

Tampoco secretos ni `viewer.env`: se copian datos, no credenciales.

## Cómo copia

- **SQLite con la API `backup`, nunca `cp`**, y **como el usuario de servicio**
  (`runuser`, TD-H06-01): abrir la base viva como root dejaría `-wal`/`-shm` de
  root junto a ella. La copia queda en modo de diario `DELETE` (sin `-wal`) y
  se le pasa `integrity_check`; si no da `ok`, la corrida falla.
- **Publicación atómica**: se construye en `<raíz>/.tmp-auto-<id>` y se
  renombra al final. Un fallo a medias no deja nada que parezca una copia; los
  temporales de una corrida interrumpida se descartan en la siguiente.
- **Lock** (`flock` sobre `<raíz>/.backup.lock`): una segunda corrida simultánea
  sale sin hacer nada.
- **Espacio mínimo** (`S9K_BACKUP_MIN_FREE_MB`, 500 por defecto): por debajo,
  falla limpio antes de copiar.

## Retención (acotada)

Después de publicar y verificar `SHA256SUMS` de la copia nueva, nunca antes:
**7 diarias, 4 semanales, 3 mensuales** (`S9K_BACKUP_DIARIAS`,
`S9K_BACKUP_SEMANALES`, `S9K_BACKUP_MENSUALES`). La aplica
`deploy/scripts/backup_s9k.py retencion`, que:

- solo considera `auto-*`/`manual-*` **publicadas** (con `SHA256SUMS`); ignora
  temporales, enlaces y cualquier otro nombre (`pre-deploy-*` incluido);
- nunca borra la copia más reciente, aunque las cuotas sean cero;
- rechaza sin borrar nada una cuota fuera de 0-60.

## Operación

```bash
systemctl list-timers s9-knowledge-backup.timer   # próxima ejecución
systemctl start s9-knowledge-backup.service       # copia ahora (PARA Neo4j)
journalctl -u s9-knowledge-backup.service         # resultado
python3 /opt/s9-knowledge/current/deploy/scripts/backup_s9k.py retencion \
    --raiz <raíz> --simular                       # qué borraría la retención
```

Un fallo de la copia deja la unidad en `failed`; que deje de haber copias lo
delata, además, el control de salud por antigüedad (26 h aviso, 48 h fallo),
que no depende de este timer.
