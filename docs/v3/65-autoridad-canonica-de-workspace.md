# Autoridad canónica de workspace (corte F-2)

Estado: implementado. Base del corte: `934a45f`.

## El defecto

Había **cuatro declaraciones** de workspace y **dos autoridades efectivas
distintas**:

* el **entorno** (`S9K_DEFAULT_WORKSPACE`) gobernaba `/admin/partidas` y
  `allowed_workspaces`;
* el **perfil de la bóveda** (`perfil-operador.json`) gobernaba el ámbito de la
  fuente, el paquete de propuestas, `/v3/review`, el apply y el grafo.

Con los valores de fábrica divergían. Consecuencias medidas: conceder acceso de
partida al workspace donde está el conocimiento devolvía **400 sin aviso**, y un
revisor con `allowed_workspaces={leyenda}` leía y **mutaba** material de otro
workspace.

## La regla

> **El perfil de la bóveda es la autoridad canónica. El entorno es una
> declaración secundaria que no gobierna.**

`viewer/app/authz/autoridad_workspace.py` es el único punto que lo decide.

### Veredicto y diagnóstico son ortogonales

| estado | `resuelto` | `diverge` | significado |
|---|---|---|---|
| `WORKSPACE_AUTHORITY_PROFILE` | sí | no | manda el perfil; el entorno calla |
| `WORKSPACE_AUTHORITY_PROFILE_CONFIRMED` | sí | no | los dos dicen lo mismo |
| `WORKSPACE_AUTHORITY_DIVERGENT` | **sí** | **sí** | manda el perfil **y** se reporta que el entorno lo contradice |
| `WORKSPACE_AUTHORITY_ENV_FALLBACK` | sí | no | no hay perfil; se usa el entorno |
| `WORKSPACE_AUTHORITY_UNDETERMINED` | no | no | ausencia: no hay autoridad |
| `WORKSPACE_AUTHORITY_MULTIPLE_PROFILES` | no | no | desde M-1: varias carpetas declaran el MISMO juego y no queda ningún otro (antes: «varias bóvedas discordantes», hoy varios juegos; ver `66-varios-juegos-en-un-despliegue.md`) |
| `WORKSPACE_AUTHORITY_SEVERAL_GAMES` | sí | no | desde M-1: varios juegos y el entorno nombra uno de ellos (o ninguno) |
| `WORKSPACE_AUTHORITY_CATALOG_UNAVAILABLE` | no | no | no se pudo mirar |

Devolver «sin workspace» ante una discrepancia convertiría **un diagnóstico de
configuración en una denegación total del producto**, y no eliminaría la doble
autoridad: la disfrazaría.

**AUSENCIA NO ES DIVERGENCIA.** «No hay perfil» y «hay perfil y el entorno lo
contradice» son hechos distintos y se dicen distintos.

## La ubicación declarada

> **El material de ejemplo del repositorio no es una declaración del operador.**

`sources_catalog.ubicacion_declarada(env)` es cierto sólo si el operador declaró
`S9K_VAULT_ROOT` o `S9K_INGEST_SOURCES_DIR`. Sin eso,
`directorio_de_fuentes()` cae en `examples/ingesta-v3/`, que trae su propio
`perfil-operador.json`: sin esta regla, **el workspace de un fichero de ejemplo
gobernaría los permisos de un despliegue**.

La regla se aplica **en los dos lados del camino, con el mismo predicado**:

* **autorización** — el perfil del ejemplo no da autoridad; se cae al fallback
  del entorno, declarado como tal;
* **ingesta** — `listar_fuentes()` no deriva el ámbito de ese perfil. La fuente
  se **sigue listando** (hay material) pero **sin workspace**, de modo que el
  alta falla cerrada con `SOURCE_WORKSPACE_UNDECLARED`.

Aplicarla a un solo lado reintroducía la doble autoridad íntegra, y además
**muda**. Medido con la configuración de fábrica antes de corregirlo:

```
AUTHZ            -> 'leyenda'      (FALLBACK_ENTORNO)
listar_fuentes() -> 'ws-cofradia'  (del perfil de examples/)
```

Es coherente con el preflight, que ya trata `S9K_INGEST_SOURCES_DIR` sin
declarar como **ROJO** porque «el catálogo caería en los ejemplos del
repositorio».

## Qué NO cambia

* `allowed_workspaces` **sigue siendo un singleton** del despliegue. Lo único
  que cambia es de dónde sale su único valor. El modelo usuario → varios
  workspaces sigue diferido (`49-multipartida-diseno.md`).
  **Superado por M-1** (`66-varios-juegos-en-un-despliegue.md`): un despliegue
  tiene varios juegos y `allowed_workspaces` es ahora el JUEGO ACTIVO de cada
  usuario (sigue teniendo un elemento por petición).
* Los corpus de revisión se siguen filtrando **por partida, no por workspace**.
* Los valores por defecto **no se alinearon**: alinearlos escondería la
  divergencia en vez de eliminar la segunda autoridad.

## Coste por petición

El resolvedor corre en la dependencia de visibilidad, es decir en cada petición.
Hubo una caché por firma `stat()` y **se retiró**: se midió que ninguna firma
basada en `stat()` es fiable aquí — con `mtime`+`size` basta restaurar el mtime
(`rsync -a`, `cp -p`, `tar -x`) y con `ctime` añadido la granularidad sigue
siendo demasiado gruesa.

**La granularidad, medida** (80.000 reescrituras del mismo fichero,
`st_ctime_ns` tras cada una): **534 valores distintos, salto mínimo y mediano
de 4,0 ms** — es decir, unas 150 escrituras consecutivas comparten sello. No
es «un segundo», como decía una versión anterior de este documento por
suposición y no por medida; son 4 ms, y 4 ms bastan de sobra para que dos
reescrituras del mismo tamaño dejen la caché rancia. La conclusión no cambia,
pero en un documento cuya tesis es «medido, no supuesto» la cifra tiene que
ser la medida. Siendo la autoridad de autorización, se prefiere la garantía.
Coste medido:

| configuración | coste |
|---|---|
| sin bóveda declarada (fábrica) | **3,6 µs** — no toca el disco |
| bóveda plana declarada, un perfil | **50,9 µs** |
| árbol de bóvedas declarado, doce juegos | **584,8 µs** |

Si algún día molesta, el remedio correcto es una caché con **invalidación
explícita**, no adivinar por `stat()`.

## Inversión de capas, declarada

`authz` depende de `sources_catalog` a través de este resolvedor. Es
deliberado: es el precio de tener **una** autoridad, y la alternativa es que
authz conserve la suya, que es el defecto. La dependencia es de un solo sentido
y está acotada a un resolvedor.

## Cómo se retira la declaración del entorno

El cartel aconseja corregir la declaración del entorno **o dejarla en blanco**,
y esa segunda mitad tiene una trampa que conviene decir en voz alta: **retirar
la variable (`unset`) no basta**. El entorno habla siempre, porque cuando la
variable no está el valor sale del defecto de `Settings`. Medido:

| acción | `declaracion_de_entorno(None)` |
|---|---|
| `env -u S9K_DEFAULT_WORKSPACE` | `'leyenda'` — **sigue declarando** |
| `S9K_DEFAULT_WORKSPACE=` | `''` — deja de declarar |

`Settings` se construye una vez por proceso, así que el cambio surte efecto al
**reiniciar el servicio**, no en caliente. Un operador que haga lo intuitivo
seguirá viendo el cartel y creerá que no funciona, así que el propio cartel lo
dice. Los defectos **no se alinearon**
—eso escondería la divergencia— y el camino para silenciarla es declarar la
cadena vacía.

## Dos fallos cerrados, dos causas, dos códigos

`SOURCE_PACKAGE_INVALID` cargaba dos causas en el alta de fuente: «el perfil no
es un fichero» y «la fuente no trae workspace declarado». Los dos son
fail-closed, pero le piden al operador cosas distintas, y en configuración de
fábrica el operador recibía un código que **también** significa «el paquete
está roto» y le mandaba a mirar el fichero equivocado. El segundo caso tiene
ahora su propio código, `SOURCE_WORKSPACE_UNDECLARED`, con su traducción en
pantalla: es la misma distinción que ya se defendió en el 400 de
`/admin/partidas` —un fail-closed que dice **por qué**—, y estaba a medias.

## El ámbito de una consulta: la autoridad, y sólo la autoridad (PR #254)

La regla de arriba decía **de dónde** sale el workspace canónico. Faltaba la
otra mitad, la que se ejerce en cada petición de lectura:

> **El ámbito de una consulta lo decide la autoridad del servidor, no un valor
> que fabrique el cliente ni el entorno. Y cuando la autoridad no resuelve, la
> respuesta no puede presentarse como un workspace normal y vacío.**

El punto único donde se decide es `viewer/app/authz/ambito.py`. Antes el
criterio estaba repetido a mano en trece sitios como
`ws = workspace or settings.S9K_DEFAULT_WORKSPACE`, que es a la vez las dos
mitades del defecto: el ámbito lo elegía el **cliente** cuando mandaba el
parámetro, y el **entorno** cuando no lo mandaba.

### Dónde se aplica

| capa | qué hace |
|---|---|
| `PolicyFilteredProvider._ambito_autorizado` | reautoriza el ámbito **antes** de tocar el provider base, en `graph`, `list_entities`, `search`, `list_assertions` y los dos helpers `_visible_nodes` / `_visible_graph` (por los que pasan `entity_types`, `list_sources`, `source_detail`, `counts` y `quality_metrics`) |
| `app.authz.ambito.exigir_ambito` | decide el ámbito de cada endpoint de lectura y, sin ámbito resuelto, levanta **409** |
| `app.authz.ambito.ambito_de_la_peticion` | la misma decisión sin excepción, para las pantallas HTML, que pintan un `error.html` con **409** |

Un criterio para todos: **409**, nunca un 200 con la lista vacía. Un 200 vacío
es indistinguible de «este workspace existe y no tiene nada», que es una
afirmación falsa sobre el contenido.

### La excepción de `admin_full`, declarada aquí y no sólo en un comentario

Para un principal con `admin_full`, el parámetro `?workspace=` es un
**selector**, no una concesión. Razón: un admin ya ve todo (docs/75), así que
elegir qué workspace mirar no le amplía nada que no tuviera. Para cualquier
otro rol el parámetro **no se mira** al decidir el ámbito.

Lo que **no** es una excepción: el arranque de `/graph`. El admin arranca en el
workspace que la autoridad resolvió (`allowed_workspaces`), no en
`S9K_DEFAULT_WORKSPACE`. Leer el entorno ahí era un segundo lector fuera de la
autoridad — la misma forma del defecto que costó este corte — y era además
innecesario, porque `allowed_workspaces` ya contiene ese mismo singleton.
