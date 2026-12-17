# S9 Knowledge — Visor web

Visor web (FastAPI/uvicorn) para consultar el grafo de conocimiento (Neo4j) con
**login propio, roles y sesiones**. **Desplegado en producción** (VM105) mediante
releases inmutables, servido a través del symlink `current`. En desarrollo se
ejecuta en local con un provider mock; en producción usa Neo4j real.

## Arquitectura (producción)

- **Provider Neo4j** (`app/providers/neo4j_provider.py`): consultas Cypher de solo
  lectura contra el contenedor `neo4j-knowledge` (199 nodos / 140 relaciones).
  Probado y activo en VM105.
- **Auth DB externa a la release**: `/var/lib/s9-knowledge/auth/auth.db` (usuarios,
  roles, sesiones). No vive dentro de la release; la contraseña no la gestiona el
  despliegue.
- **Jobs DB externa a la release**: `/var/lib/s9-knowledge/jobs/jobs.db`.
- **Login propio**: formulario con **submit explícito** (evita autoenvío del
  navegador y autofill del gestor), **sesiones** server-side (cookies HttpOnly/
  Secure/SameSite), **CSRF** (token HMAC double-submit) y **roles**
  `admin`/`reviewer`/`viewer`. Basic Auth del proxy **retirada**.
- **systemd**: `s9-knowledge-viewer.service` (a través de `current`) +
  `s9-knowledge-healthcheck.service`/`.timer` (healthcheck horario de solo lectura).

## Proveedores de datos

Seleccionables por entorno (`S9K_GRAPH_PROVIDER`):

- `neo4j` (producción): se conecta a Neo4j real. Activo y probado en VM105.
- `mock` (modo DEMO **explícito**): lee `examples/sample_graph.json`. Sin
  Neo4j ni red, y la propia pantalla marca inequívocamente **DEMO** (no sólo
  en un log) para que nadie confunda la muestra con su conocimiento real.
- **sin declarar, o con un valor que no es ninguno de los dos anteriores**
  (ausente del entorno y de `.env`, o una errata de tecleo): el visor NO
  sirve datos mock como si fueran producto. Todas las superficies que leen
  el grafo (`/`, `/entities`, `/sources`, `/quality`, `/status`, `/graph`, el
  panel de administración y sus API `/api/*`) quedan en un **estado vacío y
  honesto** — "base de conocimiento todavía no configurada", sin un 500 y
  sin inventar ni una entidad. PR-2 (USABLE-V1) cerró esto: antes, no
  declarar la variable caía en `mock` EN SILENCIO y una instalación recién
  hecha mostraba 11 entidades y 2 fuentes de muestra sin ninguna marca de
  que lo eran.

### Qué estoy sirviendo: una sola autoridad

El proveedor se construye **una vez por proceso** (`app.deps.get_provider` es
`@lru_cache`), igual criterio que `get_settings`: un cambio de `.env` exige
**reiniciar** para tener efecto. El aviso de pantalla (DEMO / no configurada)
se deriva de ese **proveedor vivo** (`app.providers.estado_del_proveedor_vivo`,
sobre `provider.name`), no de una segunda lectura de `S9K_GRAPH_PROVIDER`.

Por qué importa: con el aviso releyendo la declaración en cada petición y el
proveedor fijado al arrancar, retirar `S9K_GRAPH_PROVIDER` **en caliente**
dejaba la pantalla diciendo «Base de conocimiento no configurada» mientras
**seguía sirviendo** las entidades de muestra, y sin marca DEMO. Ahora el
cartel y los datos salen del mismo sitio y no pueden discrepar: lo que se
pinta describe el proveedor que atiende las lecturas, nunca una intención que
el proceso todavía no ha recogido.

Esa misma identidad es la que publican **las API que sirven datos del
proveedor**: `/api/status`, `/api/entities` y `/api/graph` traen el campo
`provider` (`neo4j` | `mock` | `not_configured`) en su **propia** respuesta,
con el mismo valor. Un consumidor de la API distingue la muestra de lo real
sin una segunda llamada; el campo es **aditivo** y no quita ninguna clave
anterior.

## Puesta en marcha en Windows (PowerShell)

```powershell
cd "E:\Projectos Esp32\S9-Knowledge\viewer"
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# H-06/H-08: la comprobación de estado del arranque es OBLIGATORIA (exige el
# usuario de servicio s9knowledge y un state root privado). En DESARROLLO local se
# declara a propósito la EXCEPCIÓN EXPLÍCITA (valor exacto; nunca en un despliegue:
# deploy.sh y el healthcheck la rechazan):
$env:S9K_STATE_VALIDATION = "disabled-explicit-for-tests"
uvicorn app.main:app --host 127.0.0.1 --port 8088 --reload
```

En Linux/macOS: `S9K_STATE_VALIDATION=disabled-explicit-for-tests uvicorn app.main:app --reload`.

Abrir en el navegador:

```
http://127.0.0.1:8088
```

`.env` no se versiona (ver `.gitignore` del repo). `S9K_GRAPH_PROVIDER=mock` en
`.env.example` deja la instalación local en modo **DEMO explícito** desde el
primer arranque: no hace falta tocar nada para probar con datos de ejemplo, y
la propia pantalla lo marca como DEMO. Quitar esa línea (o dejarla vacía) sin
poner `neo4j` en su lugar NO cae en `mock`: pasa al estado vacío y honesto
descrito arriba.

### Instalación cerrada de fábrica

Copiar `.env.example` a `.env` y arrancar, sin editar nada más, deja el visor
**con autenticación activada** (`S9K_AUTH_ENABLED=true` es el default de la
plantilla y del código). No hace falta abrir un terminal para fabricar un
secreto CSRF: si `S9K_CSRF_SECRET` está vacío, el propio proceso lo genera la
primera vez y lo persiste en disco (junto a la auth DB, en
`viewer/state/.csrf_secret` por defecto, con permisos `0600`); los arranques
siguientes reutilizan ese mismo secreto. **Ese fichero vive DENTRO del árbol
del repositorio**, aunque `state/` está en `.gitignore` y por tanto nunca
entra en un `git add`/`commit`: un `tar`, `zip` o `rsync` del directorio
completo (por ejemplo, para un backup o para mover la instalación a otra
máquina) SÍ lo incluye. Si se empaqueta el árbol para algo que no sea git,
excluir `state/` explícitamente — igual que `output/`, `logs/` o `staging/`
(ver § Seguridad del README raíz).

Con la base de autenticación recién creada y sin ningún usuario, sólo
`http://127.0.0.1:8088/setup/admin` es accesible de forma anónima: es una
única pantalla para crear el primer administrador. En cuanto se crea, esa
ruta se cierra sola (devuelve 404 para siempre, incluso por `curl`) y el
resto de la aplicación pasa a exigir login.

`S9K_AUTH_ENABLED=false` sigue existiendo como interruptor explícito para
desarrollo/laboratorio (sin login, comportamiento previo a este corte): es
una decisión deliberada de quien instala, no lo que trae la plantilla.

**Lo que `.env` gobierna, y con qué precedencia.** Para las claves que el
proceso principal del visor (`app.main:app`, vía `Settings`/`AuthSettings` o
vía `app.config.effective_env_value`) lee de configuración —`S9K_AUTH_ENABLED`
entre ellas, los cuatro `S9K_PANEL_<KEY>_ENABLED` del chasis (ver
`docs/69-chasis-de-montaje.md`) y `S9K_PANEL_RESULTADO_ENABLED`— editar
`viewer/.env` y reiniciar SE APLICA. La única variable que le gana a `.env`
es la del **entorno del proceso**: si esa misma clave existe ahí (por
`export`, por `docker run -e`, o por `EnvironmentFile=` en el `.service` de
producción), manda ella, aunque valga cadena vacía; `.env` sólo se consulta
cuando el entorno no dice nada de esa clave. La comparación de nombres de
clave es insensible a mayúsculas/minúsculas en ambos canales: misma librería
(`dotenv_values`) y misma precedencia POR CLAVE que `pydantic-settings`. Esto
NO se extiende al empate: si la MISMA clave aparece escrita dos veces con
distinta caja en el mismo `.env` (por ejemplo `S9K_AUTH_ENABLED` y
`s9k_auth_enabled` a la vez), este visor elige SIEMPRE la ortografía
canónica en mayúsculas, mientras que `pydantic-settings` toma la última
línea del fichero -no determinista frente a un reordenamiento-. Es una
elección deliberada, no un descuido: preferir la canónica es predecible con
independencia del orden de las líneas, que es justo lo que un `.env`
manualmente editado no garantiza. Esto no siempre fue así para los
interruptores de panel:
hasta el corte "el `.env` gobierna lo que dice gobernar", `S9K_PANEL_*_ENABLED`
en `.env` se ignoraba EN SILENCIO (404 sin aviso) porque se leía sólo del
entorno del proceso, nunca del fichero —ver `docs/69` §1 ter para el detalle
y la causa.

**Esta garantía es del proceso principal, no del repositorio entero.**
`viewer/app/health/runner.py` (el healthcheck, un proceso/servicio aparte,
`s9-knowledge-healthcheck.service`) lee `S9K_AUTH_ENABLED` y otras claves de
`os.environ` directamente, con el mismo defecto de clase que este corte
corrigió en el chasis y en `resultado`: `.env` no lo gobierna, sólo el
entorno del proceso del healthcheck. Es deuda conocida, fuera del alcance de
este corte (no se toca `runner.py` aquí): no asumas que editar `viewer/.env`
cambia lo que reporta el healthcheck.

**Nota sobre Safari y cookies `Secure` en loopback.** La plantilla apunta a
`http://127.0.0.1:8088` (HTTP plano) y trae `S9K_SESSION_SECURE=true`. Esto
funciona en Chrome, Firefox y Edge porque tratan `127.0.0.1`/`localhost` como
"origen potencialmente confiable" y aceptan/envían cookies `Secure` sobre
HTTP ahí (especificación W3C Secure Contexts, CIDR `127.0.0.0/8`; ver también
[MDN — Cookies: atributo Secure](https://developer.mozilla.org/en-US/docs/Web/HTTP/Cookies#secure)).
**Safari es la excepción declarada por MDN**: no aplica esa excepción de
loopback, así que un `POST /setup/admin` desde Safari sobre HTTP plano
perdería la cookie CSRF. Si se necesita soportar Safari en local, servir por
HTTPS (aunque sea con un certificado autofirmado) o poner
`S9K_SESSION_SECURE=false` a mano — una decisión explícita de quien instala,
no el default.

## Pruebas manuales (curl / PowerShell)

```powershell
curl http://127.0.0.1:8088/api/status
curl "http://127.0.0.1:8088/api/graph?workspace=leyenda&limit=100"
curl "http://127.0.0.1:8088/api/search?workspace=leyenda&q=Tamori"
```

## Tests

```powershell
cd "E:\Projectos Esp32\S9-Knowledge\viewer"
.\.venv\Scripts\activate
pytest
```

## Estructura

```
viewer/
├── app/
│   ├── main.py            · app FastAPI, rutas HTML (/, /graph, /entity/{id}, /status)
│   ├── config.py           · Settings (S9K_*), lee .env
│   ├── deps.py             · dependencias FastAPI (provider singleton)
│   ├── labels.py           · traducciones ES de tipos/relaciones/visibilidad
│   ├── serializers.py      · nodo/relación "crudo" → forma humana para API/UI
│   ├── providers/
│   │   ├── base.py         · interfaz GraphProvider (solo lectura)
│   │   ├── mock_provider.py· lee examples/sample_graph.json
│   │   └── neo4j_provider.py· consultas Cypher de solo lectura (activo en producción)
│   ├── api/                · endpoints JSON /api/*
│   ├── templates/          · Jinja2 (base/index/graph/entity/status)
│   └── static/             · CSS oscuro + graph.js (vis-network)
├── examples/sample_graph.json  · datos mock (11 nodos, 12 relaciones)
├── tests/                  · pytest
└── systemd/                · unidades (viewer + healthcheck.service/.timer), instaladas en VM105
```

## Frontend del grafo: vis-network

Se usa [vis-network](https://visjs.github.io/vis-network/) cargado por **CDN**
(`unpkg.com`) en `app/templates/graph.html`, para no complicar esta fase local
con vendoring. Antes de desplegar en un entorno sin salida a Internet (o si se
quiere evitar dependencia de CDN), descargar `vis-network.min.js` y servirlo
desde `app/static/js/vendor/`, cambiando el `<script src=...>` en `graph.html`.

## Endpoints

Páginas HTML: `GET /`, `GET /graph`, `GET /entity/{entity_id}`, `GET /status`.

JSON: `GET /api/status`, `GET /api/workspaces`, `GET /api/entity-types`,
`GET /api/graph`, `GET /api/entity/{entity_id}`, `GET /api/search`.

Añadidos del cierre 2026-12 (carril D, solo lectura):

| Ruta | Rol | Qué devuelve |
|---|---|---|
| `GET /api/entities/{entity_id}/procedencia` | reviewer | Hechos vigentes de la entidad con documento, página y cita literal del fragmento que los sostiene. Misma política que `/panel/resultado/.../hecho/...` (docs/v3/64): entidad visible, hecho sólo con todos sus extremos visibles; 404 si no es visible, 503 si el despliegue no lee procedencia. |
| `GET /api/graph?a_fecha=AAAA-MM-DD&hasta_sesion=N` (ampliada) | viewer | Navegación temporal (`app.graph_temporal`), aplicada sobre lo ya autorizado. Sin parámetros, la vista VIGENTE: lo retractado o sustituido (`status`/`valid_to` del cierre del writer) no se dibuja. `a_fecha` usa `created_at` y el cierre; `hasta_sesion`, `session_index` (lo que no declara sesión se conserva). Fecha ilegible → 400 `FECHA_NO_VALIDA`. La respuesta lleva `temporal`. |
| `GET /api/jobs/{job_id}` (ampliada) | viewer | El trabajo trae `progreso` curado (`app.jobs_progreso`): fragmentos hechos/total, entidades y relaciones propuestas/aplicadas, en revisión, proveedor, modelo, segundos por fragmento y códigos de error. Lo ausente va como `null`. |

Pantallas afectadas: `/jobs` y `/jobs/{id}` (progreso, refresco automático
mientras el trabajo está en curso, enlace al reintento J-1 si se interrumpió),
`/graph` (selector de juego, procedencia y enlaces de corrección en la ficha
del nodo), `/entities/{id}` (enlaces de corrección) y `/admin/proveedores-ia`
(«todo en local», visión con «admite imágenes»).

## Diferencias local vs producción

| | Local (desarrollo) | Producción (VM105) |
|---|---|---|
| Provider | `mock` (JSON de ejemplo) | `neo4j` (real, 199/140) |
| Auth | opcional (`S9K_AUTH_ENABLED`) | **login propio activo**, roles, sesiones, CSRF |
| Estado | efímero | auth/jobs DB externas en `/var/lib/s9-knowledge` |
| Arranque | `uvicorn --reload` | `s9-knowledge-viewer.service` vía `current` |
| Acceso | `127.0.0.1:8088` | HTTPS público (nginx VM104), sin Basic Auth |

## Qué queda incompleto

- **Acciones de revisión desde el visor** (aprobar/rechazar en UI): pendiente
  (hoy `/reviews` es de lectura).
- El visor **no escribe en Neo4j** (todas las consultas son `MATCH ... RETURN`).

## Permisos RPG y visibilidad por personaje — implementado en `main`

Esta sección decía hasta 2026-08-09 que el modelo «aún no se aplica en las
consultas del visor». **Es falso desde M5b/M5c** (PRs #147, #150–#153): la
visibilidad se aplica en el propio visor, no solo en `data-engine`.

- `viewer/app/authz/` — contexto de autorización, `filtered_provider`, ámbito,
  contrato de visibilidad y simulación.
- `viewer/app/policies/` — motor fail-closed, registro y migración de
  visibilidad.
- `viewer/app/providers/neo4j_provider.py` — las consultas proyectan y filtran
  por `visibility`, ámbito y `known_by`.

Dos matices que **no** deben perderse al citar esto:

1. **`main` no es producción.** M5b **no está desplegado en VM105**; el visor
   productivo sigue en RC5.1. Ver `docs/project-status.yaml`.
2. Sobre el **grafo legacy** de producción la resolución es **NO APPLY**: no se
   estampó visibilidad, porque `known_by` está ausente en los 199 nodos. Ver
   [docs/54](../docs/54-migracion-visibilidad-m5b.md).

## Despliegue en producción

El visor se despliega mediante el utillaje de `deploy/` (releases inmutables +
`current` + deploy-tools versionados). No se instala a mano en VM105; ver
[docs/archivados/47](../docs/archivados/47-reproducible-deployment.md),
[docs/archivados/50](../docs/archivados/50-deploy-state-continuity.md) y
[docs/archivados/02-current-state.md](../docs/archivados/02-current-state.md)
(los tres, **históricos**: describen el utillaje tal como se usó para RC5.1).
