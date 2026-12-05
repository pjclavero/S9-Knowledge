# Batería de navegador contra una instalación real (RC-E2E, regresión 15)

Pruebas Playwright (Python, pytest, Chromium headless) que recorren la interfaz
web de una instalación **ya desplegada** del producto: nginx con TLS y CA
propia, visor, worker y —cuando lo haya— Neo4j. No arrancan el producto ni
importan su código.

No es la suite de `viewer/tests/browser`: aquélla corre en la CI contra la
aplicación arrancada **en el mismo proceso** con el proveedor de datos de
muestra, y prueba contratos de la interfaz. Ésta mide una instalación real y
sirve de evidencia de una RC-E2E.

## Qué significa el código de salida (léelo antes de fiarte de un verde)

La batería **sobrescribe** el código de pytest. Un `0` significa «todo lo
seleccionado se ejecutó y pasó», y nada más:

| rc | Significado |
|---|---|
| **0** | todas las pruebas seleccionadas, ejecutadas y en verde |
| **1** | alguna prueba ejecutada falló |
| **75** | nada falló, pero alguna prueba quedó `PENDING` o `BLOCKED`: **no está todo medido** |
| **76** | una prueba se saltó sin motivo declarado (`PENDING[…]` / `BLOCKED[…]`) |
| **77** | la evidencia contenía un secreto conocido |
| **78** | lo juzgado no coincide con lo seleccionado (tanda cortada) |
| 2, 3, 4, 5 | los de pytest: interrumpido o error de colección, error interno, error de uso o de configuración, ninguna prueba recolectada. No hay veredicto |

Lo no ejecutado **nunca cuenta como verde**:

- `PENDING[D1]` — necesita Neo4j (marcador `necesita_grafo`) y no se declaró `grafo`.
- `BLOCKED[config]` — falta configuración del ensayo o un dato que hay que declarar.
- `BLOCKED[fase]` — es una fase (inactividad, reinicio, ventana del flujo) que esta tanda no pidió.
- `BLOCKED[corrida]` / `BLOCKED[estado]` — la tanda no declara corrida, o el estado guardado es de otra corrida, de otra instalación, ha caducado, o el paso del que depende no consta como pasado en esta corrida.
- `BLOCKED[medida]` — no se dan las condiciones para medir (no ha pasado el plazo, no se puede leer el fichero cuyo efecto hay que comprobar…).
- `BLOCKED[infra]` — el navegador no arranca, la instalación no responde o la cadena TLS no verifica. No es un fallo del producto.

El estado de cada prueba, las pruebas seleccionadas, el HEAD de la batería y
las versiones de Python, pytest y Playwright quedan en `resultado.json`.

## No corre en la CI, y por qué eso es correcto

- El directorio no está en los `testpaths` del `pytest.ini` de la raíz y
  ningún job de `.github/workflows/ci.yml` lo invoca. El inventario de suites
  (`.github/suite-inventario.json`) se deriva de esas dos fuentes, así que no
  lo contiene y sus controles por raíz (silenciado, desaparición, recuento) no
  lo vigilan: **ningún gate protege esta batería de un borrado o de un
  silenciado**. Y `pytest tests/` desde la raíz aborta, porque el `conftest`
  exige su parametrización.
- Tiene su propio `pytest.ini`: al apuntar pytest a este directorio, lo toma
  como raíz y no carga los `conftest.py` del producto.
- **El `conftest.py` marca pruebas en ejecución** (`add_marker(skip)` para las
  que la instalación no puede ejecutar), que es lo que el control A6 de
  `check_suite_inventory.py` prohíbe en todo el repositorio. No lo rodea: tiene
  una **excepción nominal declarada en el propio gate** (`EXENTOS_DE_A6`),
  válida sólo mientras este directorio no lo recorra ningún job de CI ni esté
  en `testpaths`. Si eso cambia, el gate se pone rojo; el calibrador del
  inventario lo comprueba, y comprueba que el mismo patrón en otro `conftest`
  no queda exento.
- Lo que sí corre en CI es el testigo del instrumento:
  `tests/integration/test_rc_navegador_autoprueba.py` invoca
  `rc_paso.py --autoprueba`, que comprueba con dobles locales (sin navegador,
  sin red, sin instalación) que el enganche no da PASS con un resultado
  rancio, una ejecución parcial, un pytest que murió al configurarse, un
  estado de otra corrida o un salto sin motivo declarado.
- Playwright es obligatorio para importar la batería: si falta el paquete,
  pytest falla al arrancar (rc 4). Si lo que falta es el navegador o sus
  bibliotecas, las pruebas quedan `BLOCKED[infra]` y la tanda sale con 75.

## Qué necesita

En la máquina desde la que se lanza (la de la propia instalación sirve):

```
python3 -m venv <venv propio>
<venv>/bin/pip install -r tests/rc_navegador/requisitos.txt
<venv>/bin/python -m playwright install --only-shell chromium
```

más las bibliotecas de sistema de Chromium (`playwright install-deps
chromium`, o el subconjunto que `ldd` del binario dé como ausente).
`requisitos.txt` fija pytest en el rango del producto y Playwright en una
versión exacta.

## Parametrización (todo por entorno; ningún secreto en el repo ni en argv)

| Variable | Obligatoria | Qué es |
|---|---|---|
| `S9K_RC_NAV_BASE_URL` | sí | URL pública `https://…` de la instalación |
| `S9K_RC_NAV_CA_FILE` | sí | CA (PEM) con la que se verifica la cadena TLS |
| `S9K_RC_NAV_CREDENCIALES` | sí | fichero JSON **0600 y fuera del repo** con las cuentas de prueba |
| `S9K_RC_NAV_SALIDA` | sí | directorio de evidencia, **fuera del repo** |
| `S9K_RC_NAV_CORRIDA` | para todo paso con estado | identificador de la corrida (letras, cifras, `.`, `-`, `_`). Sin él, flujo de E8, inactividad y reinicio quedan `BLOCKED[corrida]` |
| `S9K_RC_NAV_CAPACIDADES` | no | lo que la instalación tiene (lista separada por comas; ver abajo) |
| `S9K_RC_NAV_ESTADO_DIR` | no | dónde guardar el estado entre tandas (por defecto, junto a las credenciales) |
| `S9K_RC_NAV_ESTADO_TTL_S` | no (21600) | caducidad del estado entre tandas, en segundos |
| `S9K_RC_NAV_IDLE_MINUTOS` | para inactividad | valor de `S9K_SESSION_IDLE_MINUTES` de la instalación |
| `S9K_RC_NAV_FASE_INACTIVIDAD` | para inactividad | `sembrar`, `tocar` o `comprobar` |
| `S9K_RC_NAV_FASE_PERSISTENCIA` | para 7.M3 / 14.M2a | `sembrar` antes del reinicio, `comprobar` después |
| `S9K_RC_NAV_REINICIO_UTC` | para 7.M3 / 14.M2a | cuándo se reinició (`AAAA-MM-DDTHH:MM:SSZ`); lo declara quien reinició |
| `S9K_RC_NAV_MAX_INTENTOS` | no (5) | valor de `S9K_AUTH_MAX_FAILED_ATTEMPTS` |
| `S9K_RC_NAV_WORKSPACE`, `S9K_RC_NAV_OTRO_WORKSPACE` | según prueba | workspace del ensayo y otro que no lo sea |
| `S9K_RC_NAV_FUENTE`, `S9K_RC_NAV_TERMINO` | no | fuente a ingerir y término de búsqueda del flujo |
| `S9K_RC_NAV_ESPERA_WORKER_S` | no (300) | espera máxima al worker |
| `S9K_RC_NAV_FLUJO_DESDE`, `S9K_RC_NAV_FLUJO_HASTA` | no | ventana del flujo completo |
| `S9K_RC_NAV_JOB_SELLADO`, `S9K_RC_NAV_JOB_CREDENCIAL` | según prueba | trabajos preparados de antemano |
| `S9K_RC_NAV_PARTIDA_A`, `S9K_RC_NAV_PARTIDA_B` | según prueba | las dos partidas del aislamiento entre lectores |
| `S9K_RC_NAV_PERFIL_BOVEDA` | para 10.M1 y 10.M2 | ruta del perfil de la bóveda, legible desde donde corre la batería: el criterio incluye el efecto en disco |
| `S9K_RC_NAV_ELEMENTOS` | para 2.M3 / 14.M2a | JSON `{"/ruta": ["texto", …]}` con lo que debe verse; vacío no vale |
| `S9K_RC_NAV_URL_SETUP_ROTO` | para 12.M5 / 12.08.6 | dirección del montaje temporal por el que la cookie no vuelve |
| `S9K_RC_NAV_SIN_TRAZA` | no | `1` para no guardar trazas de Playwright (`rc_paso.py` lo pone siempre) |
| `S9K_RC_NAV_CLI` | sólo `usuarios_de_prueba.py` | ruta absoluta del `deploy/scripts/s9k-cli.sh` de la release activa |
| `S9K_RC_NAV_ADMIN_DEL_EJECUTOR` | sólo `rc_paso.py` | `1` para que la cuenta `admin` sea la de `RC_NAV_CRED_FILE` (7.B1) |

Sin las cuatro obligatorias la batería se niega a arrancar (rc 4) y dice cuál falta.

### Capacidades

`grafo`, `panel_b`, `panel_c`, `panel_f`, `panel_g`, `resultado`, `boveda`,
`boveda_solo_lectura`, `boveda_inexistente`, `ingesta`, `apply`, `aislamiento`,
`job_credencial`, `partidas`, `setup_abierto`, `setup_roto`, `montaje_colgado`,
`elementos_esperados` (su significado exacto está en `soporte.py`). La
declaración se contrasta con la instalación: hay pruebas que fallan si un
panel declarado no responde o si uno no declarado sí responde.

## Estado entre tandas: E8, inactividad y reinicio

Los pasos del flujo de E8 (8.M2 → 8.M8, y el aislamiento 8.M9) **no son
independientes**: cada uno necesita lo que dejó el anterior, y eso se guarda en
un fichero de estado (`flujo.json`; `inactividad.json` y `persistencia.json`
para las medidas por fases), 0600 y fuera del repo. Ese estado:

- está ligado al identificador de **corrida**, a la **instalación** (un
  identificador leído de ella: su nombre, la clave del certificado que sirve y
  el alta de su cuenta más antigua) y a un **plazo**;
- lo crea **vacío** el primer paso, al empezar;
- anota cada paso que pasa; un paso que depende de otro que no consta como
  pasado en esta corrida queda `BLOCKED[estado]`.

Ningún paso da su veredicto leyendo ese fichero: de él sólo salen
identificadores y direcciones; el veredicto sale de la pantalla.

## Cuentas de prueba

`herramientas/usuarios_de_prueba.py crear` crea las cuentas por la CLI
canónica del producto (`s9k-cli.sh auth …`), genera sus contraseñas y las
guarda en el fichero 0600; las contraseñas viajan por la entrada estándar.
`retirar` las desactiva (la CLI no borra usuarios). **Hay que ejecutar `crear`
antes de cada tanda completa**: repone la obligación de cambiar la contraseña
de la cuenta `cambio` y desbloquea las demás. No lo lances entre las fases de
una medida de inactividad o de reinicio.

El guion sólo toca cuentas cuyo usuario empieza por `rc3nav_`, y sólo ejecuta
como root un `deploy/scripts/s9k-cli.sh` propiedad de root y no escribible por
nadie más. Mientras no se lance `retirar`, la instalación tiene una cuenta de
administrador de prueba (`rc3nav_admin`).

Cada cuenta tiene un solo uso, porque el producto revoca las sesiones
anteriores de un usuario cada vez que entra.

## Ejecución

```
cd <clon>
export S9K_RC_NAV_BASE_URL=… S9K_RC_NAV_CA_FILE=… S9K_RC_NAV_CREDENCIALES=… \
       S9K_RC_NAV_SALIDA=… S9K_RC_NAV_CORRIDA=…
python -m pytest tests/rc_navegador -p no:randomly; echo RC_BATERIA=$?
```

Una sola instancia de Chromium y un solo proceso. Con `--paso <id>` se
ejecutan sólo las pruebas que cubren ese paso del contrato. La caducidad por
inactividad va en tres tandas cortas separadas en el tiempo
(`test_nav_02_inactividad.py` explica cuándo lanzar cada una).

## Enganche con el ejecutor de la RC-E2E

```
<python del venv> tests/rc_navegador/rc_paso.py --paso <id del contrato>
<python>          tests/rc_navegador/rc_paso.py --autoprueba
```

`--paso` ejecuta las pruebas cuyo `cubre(...)` nombra ese paso y sale con
**0** (PASS), **75** (BLOCKED) u otro valor (FAIL). Sólo da PASS si pytest
terminó su recorrido, el resultado es de este paso y de esta invocación, las
pruebas juzgadas son exactamente las seleccionadas y todas pasaron.

Lee del ejecutor `RC_NAV_BASE_URL`, `RC_NAV_CA_FILE`, `RC_NAV_EVIDENCIA`,
`RC_NAV_CORRIDA`, `RC_NAV_WORKSPACE`, `RC_NAV_WORKSPACE_AJENO`,
`RC_NAV_SUJETO` (lo anota) y, sólo si se pide, `RC_NAV_CRED_FILE`. Lo propio
de la batería (cuentas, capacidades, dónde está el navegador) lo toma de
`tests/rc_navegador/.entorno-local`, que no se versiona.

Deja en `RC_NAV_EVIDENCIA`: `<id>.resultado.json`, `<id>.png`, `<id>.txt`,
`<id>.pytest.txt` (la salida de pytest, redactada) y un directorio nuevo por
invocación, `bateria-<id>-<marca>/`, con las capturas y el HTML de cada prueba.
En este modo no se guardan trazas de Playwright. El detalle está en la cabecera
de `rc_paso.py`.

## Evidencia

Por prueba, en `S9K_RC_NAV_SALIDA/<módulo>/<prueba>/`: captura de pantalla y
HTML de cada paso, `pasos.json` y la traza de Playwright de cada contexto
(`traza-*.zip`, se abre con `playwright show-trace`). En la raíz de la salida:
`resultado.json` y `resultado.md` (estado declarado de cada prueba) y
`tls.json` (certificado servido y huellas).

**Secretos.** Contraseñas, cookies y testigos CSRF se sustituyen antes de
escribir, en todas sus formas (literal, URL-codificada, escapada en JSON o en
HTML), y al terminar se recorre la salida entera buscándolos: si aparece uno,
la tanda termina con 77. La salida de pytest no vuelca los valores que
comparan los asertos (`--assert=plain`, `--tb=short`). Límite: las capturas
PNG no se pueden examinar así; los campos de contraseña del producto son de
tipo `password` y el navegador los pinta enmascarados.

## TLS

Antes de abrir el navegador se hace un handshake estricto con la CA declarada
(cadena y nombre). A Chromium se le pasa la huella de la clave pública de esa
cadena (`--ignore-certificate-errors-spki-list`), de modo que acepta ese
certificado y ningún otro; no se navega con los errores de certificado
desactivados.
