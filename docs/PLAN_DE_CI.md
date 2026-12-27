# Plan de CI

**Única fuente normativa** del CI y de las protecciones de `main` (`CONTRATO.md` §1). Implementación: [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) y [`.github/scripts/`](../.github/scripts/).

## 1. Revisión del CI anterior

El CI de la V3 (archivado en `legacy/v3/.github/`) tenía **17 jobs, los 17 obligatorios en `main`**, en un `ci.yml` de 2267 líneas más `supply-chain.yml`.

Defectos estructurales:
- **Cada cambio se ejecutaba dos veces:** `push` a cualquier rama más `pull_request`. Se ve en la propia PR #320, que tenía cada check duplicado.
- **Sin filtros por rutas**, prohibidos a propósito por `check_ci_config.py`. Un cambio solo de documentación lanzaba todo, incluida la calibración.
- **Sin `concurrency`:** los pushes seguidos no cancelaban las ejecuciones anteriores.
- **«Calibración de gates»:** unos 50 arneses de mutación en serie, con un límite de 360 min.
- **«Data Engine Tests»** sin límite de tiempo propio (360 min por defecto).
- **Inventarios de suites** (`suite-inventario.json`, de 65 KB) y **fragmentos de recuperación** de jobs (`ci-fragments/`), síntoma de un fichero monolítico difícil de mantener.

Clasificación de cada check:

| Check obligatorio anterior | Qué garantizaba | Clasificación | Destino en el CI nuevo |
|---|---|---|---|
| Data Engine Tests | Pruebas del motor V3 y del escritor, OCR real, Neo4j real con 0 omitidas y prueba A/B de aislamiento | Sustituir | Grupo 2 (motor nuevo) y grupo 3 (T04 con Neo4j efímero). Se conserva el principio de que 0 pruebas o pruebas críticas omitidas cuentan como rojo |
| Viewer Tests | Pruebas del visor, permisos de la cuenta de solo lectura y persistencia | Sustituir | Grupo 4 |
| Authz integration (Neo4j efímero) | Autorización y aislamiento contra Neo4j real | Simplificar | Grupo 3/4 cuando exista `web/` (T04/T05) |
| Login browser contract (Playwright) | Seguridad de sesión en navegador real | Conservar (adaptado) | Grupo 4 cuando exista el login |
| Combined Test Suite | Recolección completa sin errores e inventario de suites | Consolidar | Cada grupo exige más de 0 pruebas recogidas (código de salida 5 de pytest = rojo); el inventario de suites se archiva |
| Contratos review/ingest v1 | JSON Schema del contrato V1 | Archivar | Lo sustituye T01 sobre `contracts/` |
| Contratos internos V3 | Contrato v3-internal-v1 | Archivar | Contrato retirado |
| Integridad de gates | Prohibía `paths`, `if:` distintos de `always()` y `continue-on-error`; anti-0 pruebas | Sustituir | Incompatible con el filtrado por rutas. Su garantía útil pasa al agregador (§3) y al anti-0 pruebas de cada grupo |
| Calibración de gates | Cada defecto reintroducido debía ponerse rojo | Archivar | Cada comprobación nueva lleva una autoprueba ligera que demuestra que se pone roja (`--autoprueba`); sin mutaciones de horas |
| Reproducibilidad de entorno | Lo declarado es lo instalado | Simplificar | Grupo 5 cuando existan locks (B01/B06); hoy no hay dependencias |
| Especificación JS del grafo | Pruebas JS del grafo con Node | Consolidar | Grupo 4 |
| No dangerous Unicode | Trojan Source | **Conservar** | Grupo 5, mismo script (`check_unicode.py`) |
| No hardcoded absolute paths | `sys.path` con rutas absolutas | **Conservar** (ampliado) | Grupo 5 (`check_repo.py syspath`); ahora cubre `/opt`, `/home`, `/srv`, `/root`, `/var`, `/usr` y `/mnt` |
| Deployment scripts validation | `bash -n`, shellcheck, yamllint, Ansible y grep de secretos en `deploy/` | Simplificar | Grupo 5: sintaxis y shellcheck de `deploy/`; secretos en todo el repositorio |
| Censo de rutas | Superficie HTTP declarada | Simplificar | Grupo 4 cuando exista `web/` |
| Métodos de escritura | Una escritura nunca acepta GET (tipo CSRF) | Conservar (adaptado) | Grupo 4 cuando exista `web/` |
| pip-audit | CVE en dependencias | **Conservar** | Grupo 5, sobre todos los `requirements*` fuera de `legacy/`, más ejecución semanal |

Garantías que se **añaden**: la topología interna nunca se publica (antes solo se comprobaba dentro de la calibración), secretos con forma reconocible en todo el repositorio, el archivo `legacy/v3` es inerte, y la documentación obligatoria está enlazada sin enlaces rotos.

## 2. Diseño nuevo

**Disparadores:** `pull_request` (cualquier base), `push` **solo a `main`**, `workflow_dispatch` y un `schedule` semanal. Un cambio en una PR se ejecuta una sola vez. `concurrency` cancela las ejecuciones obsoletas de la misma PR.

**Detección de grupos** (`grupos_aplicables.py`): un grupo se ejecuta si el cambio toca sus rutas o las de una dependencia **y** su componente existe. Con `workflow_dispatch` y `schedule`, todos los grupos existentes. Reglas adicionales:
- Un cambio solo en `legacy/` activa únicamente el grupo 5.
- Una ruta no clasificada (por ejemplo, un fichero nuevo en la raíz) activa todos los grupos existentes.
- Las rutas se calculan con `git diff --no-renames`: un renombrado cuenta como borrado en el origen y alta en el destino, así que mover una prueba fuera de `engine/` activa el grupo Motor.
- En una PR se compara `base...head` con el historial completo (`fetch-depth: 0`). En un push a `main` se compara con `before`; si `before` es una rama nueva (ceros), se ejecutan todos los grupos; si `before` no está disponible, la detección falla y el control obligatorio queda en rojo, nunca en verde.
- `concurrency`: en una PR, un push nuevo cancela la ejecución anterior; en `main`, cada commit tiene su propio grupo y no se cancela.

| Grupo | Job | Rutas que lo activan | Contenido actual | Al crecer el producto |
|---|---|---|---|---|
| 1 Documentación | `1 · Documentación` | `docs/`, `README.md`, `AGENTS.md`, `LICENSE`, `contracts/`, `.github/` | Documentos obligatorios, índice del README, enlaces relativos | — |
| 2 Contrato y motor | `2 · Motor` | `engine/`, `contracts/`, `.github/` | Pruebas del contrato (T01, con sincronía de esquemas y ejemplos) y, cuando exista, pytest de `engine/`; 0 pruebas = rojo | T02 y T03 |
| 3 Integración y evaluación | `3 · Integración` | `integration/`, `engine/`, `evaluation/`, `contracts/`, `.github/` | pytest de `integration/` y de `evaluation/` (calibración del comparador) en cuanto tengan código | T01, T04 (servicio Neo4j 5.26 efímero) |
| 4 Web | `4 · Web` | `web/`, `integration/`, `contracts/`, `.github/` | pytest de `web/` | T05, login en navegador, métodos de escritura, censo de rutas |
| 5 Seguridad e instalación | `5 · Seguridad e instalación` | **Siempre** (es barato y aplica a todo cambio) | Autopruebas, archivo inerte, topología, secretos, Unicode, `sys.path`, shellcheck de `deploy/`, pip-audit | Reproducibilidad de entorno con locks |

Un Markdown cambiado fuera de `legacy/`, en cualquier componente, activa además el grupo 1, porque `check_repo.py docs` comprueba sus enlaces. Un grupo existe cuando uno de sus componentes tiene **código Python** (documentos, manifiestos o hashes sueltos no cuentan): el 2, con `contracts/` o `engine/`; el 3, con `integration/` o `evaluation/`; el 4, con `web/`. Un grupo sin código se informa como «no aplicable», **nunca como superado**, y dentro de un grupo solo se ejecutan los pasos de los directorios con código (los demás figuran como omitidos). En cuanto un directorio tiene código, su paso se ejecuta y la falta de pruebas lo pone en rojo (pytest sale con 5). `grupos_aplicables.py --autoprueba` comprueba ambos casos. Los grupos 2, 3 y 4 instalan el paquete del contrato antes de sus pruebas.

Cada comprobación del grupo 5 tiene autoprueba: `check_repo.py autoprueba` (topología, incluida una IP a final de frase; secretos, incluidos una clave cifrada y un `.env` versionado; `sys.path`; documentación; archivo inerte), `grupos_aplicables.py --autoprueba` (incluido el renombrado) y un fichero con U+202E para `check_unicode.py`.

Fuera del CI, y **nunca en cada commit**: benchmarks, campañas con modelos reales y pruebas de horas. Se reservan para H1 y H2 (`PLAN_DE_PRUEBAS.md`).

## 3. Control obligatorio único

Job `Control obligatorio` (`if: always()`, depende de todos). Falla si:
- la detección de grupos no termina bien;
- un grupo **aplicable** termina en cualquier estado distinto de `success` (fallo, cancelación u omisión);
- un grupo **no aplicable** se ejecuta y termina en otro estado que `skipped` (incoherencia).

Su nombre es estable. Es el **único** check obligatorio que se propone para `main`: añadir o quitar grupos no obliga a tocar las protecciones.

## 4. Protecciones de `main`

**Estado actual**, aplicado el 19-12-2026 tras aprobarse B00 (DP-08) y verificado con `gh api`:

- único check obligatorio: `Control obligatorio`, con la rama actualizada antes de fusionar (`strict: true`);
- aplicable también a administradores (`enforce_admins: true`);
- **PR obligatoria** para entrar en `main`, con descarte de aprobaciones obsoletas; 0 aprobaciones exigidas, porque con una sola cuenta el autor no puede aprobarse a sí mismo;
- conversaciones resueltas obligatorias;
- force-push y borrado prohibidos.

`main` no estuvo desprotegida en ningún momento: la protección se sustituyó en una sola operación.

**Procedimiento de transición** (ejecutado; se conserva como registro y para la vuelta atrás):

1. Comprobar que la PR de B00 tiene `Control obligatorio` en verde sobre su último commit.
2. Sustituir la lista de checks en **una sola operación**. La protección nunca se elimina: solo se reemplaza la lista, y `main` no queda desprotegida en ningún momento.
   ```bash
   gh api -X PATCH repos/pjclavero/S9-Knowledge/branches/main/protection/required_status_checks \
     --input - <<'EOF'
   {"strict": true, "checks": [{"context": "Control obligatorio", "app_id": 15368}]}
   EOF
   ```
3. Fusionar la PR de B00 **con merge commit** (no squash ni rebase: conserva la ascendencia del historial archivado).
4. Verificar con `gh api repos/pjclavero/S9-Knowledge/branches/main/protection` que solo figura `Control obligatorio` y que `enforce_admins` sigue activo, y que el CI del push a `main` termina en verde.
5. **Vuelta atrás**, si algo falla antes del merge: restaurar la lista anterior con el mismo PATCH y estos 17 contextos: «Especificacion JS del grafo (Node obligatorio)», «Integridad de gates (cobertura de ramas, 0 tests, skips criticos)», «Calibracion de gates (cada violacion tiene que ponerse ROJA)», «Reproducibilidad de entorno (declarado == instalado)», «Combined Test Suite (no collection errors)», «Contratos internos V3 (v3-internal-v1)», «Contratos review/ingest v1 (JSON Schema)», «Data Engine Tests», «Deployment scripts validation», «Login browser contract (Playwright)», «No dangerous Unicode (Trojan Source)», «No hardcoded absolute paths in sys.path», «Viewer Tests», «pip-audit (data-engine + viewer)», «Authz integration (Neo4j efímero)», «Censo de rutas (configuracion canonica en codigo)», «Metodos de escritura (especificacion independiente del montaje)».

Si los equipos llegan a trabajar con otra cuenta, el número de aprobaciones exigidas puede subir a 1 sin tocar nada más.

## 5. Dependabot

El nuevo `.github/dependabot.yml` solo vigila `github-actions`. Cada equipo añade su directorio (`engine/`, `integration/`, `web/`) cuando declare dependencias. Los PR de Dependabot abiertos sobre la V3 (#156, #188, #190, #191, #201, #202 y #209) quedan obsoletos (DP-06).

## 6. Comprobaciones largas, aparte del CI (DO-17)

[`.github/workflows/comprobaciones.yml`](../.github/workflows/comprobaciones.yml) descarga de VM110 las comprobaciones que no necesitan modelos ni documentos reales: mutaciones, rendimiento del escritor y OCR con formularios inventados.

- **No es obligatorio.** No forma parte de `Control obligatorio` ni cambia las protecciones de `main`. Un rojo aquí se corrige, pero no lo sustituye.
- **Condiciones:** ejecutores estándar de GitHub, sin coste en un repositorio público; solo datos sintéticos; sin secretos, documentos reales, corpus, direcciones ni conexión a máquinas del proyecto.
- **Cómo se lanza:** subiendo el commit que se quiere comprobar a una rama temporal `comprobaciones/<asunto>`. El asunto elige qué corre: `escritor`, `web`, `motor`, `rendimiento`, `fragmentos` (cuántos siguen iguales al cambiar un documento), `ocr`, `conjunta` (motor, integración y web juntos) o `todo`. La rama se borra al terminar: su contenido ya está en la rama del equipo. También se puede lanzar a mano desde Actions cuando el flujo esté en `main`.
- **Reparto:** [`repartir_mutaciones.py`](../.github/scripts/repartir_mutaciones.py) divide la lista de un calibrador entre varios trabajos, sin repetir ni dejar ninguna.
- **Cuándo:** al cerrar una entrega o cambiar una garantía, no en cada commit.
