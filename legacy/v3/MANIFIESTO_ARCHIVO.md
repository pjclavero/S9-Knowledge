# Manifiesto del archivo `legacy/v3/`

Bloque B00 · generado el 2026-12-19 · documento de registro, no normativo.

## 1. Versión archivada

| Dato | Valor |
|---|---|
| Etiqueta | `v3-archivada` (anotada) |
| Commit de origen | `abea27e561d6b9c561c69f192d16adb8d3c24733` |
| Árbol de origen | `a9be9cfa554248bc9f958336f6317ed0578ea2b8` |
| Rama de origen | `cierre/integracion` (PR #319, borrador) |
| Contiene | `main` `53fb5ec2eeccb376fb17b0868f2b24c4c3430357` (#318) más 41 commits de #319 |
| Versión instalada en VM105 | `abea27e`, release `abea27e-20261218-001555` (registro del 2026-12-18) |
| Ficheros archivados | 2209, todos con `git mv` y sin cambios de contenido (commit «B00: archivar…») |

**Por qué `abea27e` y no `main`.** `main` no contenía el último desarrollo: #319 es un avance directo sobre `main` (41 commits), es la base declarada por el documento de origen y es lo instalado. Archivar `main` habría dejado fuera ese trabajo.

## 2. Conservación del historial

- No se ha reescrito historia: los commits originales siguen siendo ancestros de esta rama.
- Para ver la historia de un fichero archivado: `git log --follow -- legacy/v3/<ruta>`.
- Para obtener el árbol exacto de antes: `git checkout v3-archivada`; para comparar: `git diff v3-archivada HEAD -M -- legacy/v3`.
- **La PR de B00 debe integrarse con merge commit, nunca con squash ni rebase**: el squash cortaría la ascendencia y `--follow` dejaría de llegar a los commits originales.

## 3. Cómo queda inerte

- Los workflows están en `legacy/v3/.github/workflows/`; GitHub solo ejecuta `.github/workflows/` de la raíz.
- Dependabot del archivo retirado: `.github/dependabot.yml` nuevo no apunta a `legacy/`.
- Ni `pytest.ini` ni `conftest.py` en la raíz: pytest no recoge el archivo.
- El CI nuevo comprueba todo lo anterior en «5 · Seguridad e instalación» (`check_repo.py legacy`).
- La instalación de VM105 **no** cambia: el instalador antiguo despliega por SHA (`--release-ref`). Para reinstalar la V3, usar la etiqueta `v3-archivada`, nunca rutas de `main`.
- Regla: `legacy/v3/` es de solo lectura. Lo que se reutilice se **copia** a su nueva ubicación indicando el origen (`legacy/v3/<ruta>@v3-archivada`) en el commit; el archivo no se edita (ver `docs/DECISIONES_TECNICAS.md`, DT-04).

## 4. Contenido

`.github/` (CI de 17 checks, scripts y fragmentos), `artifacts/`, `benchmarks/`, `contracts/`, `data-engine/` (motor V3, worker, cola, multimodal, escritor), `deploy/` y `deployments/` (instalador, Ansible, systemd), `docs/`, `examples/`, `scripts/`, `shared/`, `tests/`, `viewer/` (web), y en la raíz: `README.md`, `ROADMAP.md`, `CHANGELOG.md`, `conftest.py`, `pytest.ini`, `mutaciones.py`, `.env.example`, `.gitignore`, `.gitattributes` y dos `.docx` de diseño.

Clasificación de cada componente: [`docs/INVENTARIO_REUTILIZACION.md`](../../docs/INVENTARIO_REUTILIZACION.md).

**Datos sensibles.** No se han encontrado credenciales reales (los tokens de ejemplo en las pruebas son ficticios). Sí hay IPs privadas y nombres de máquinas en unos 45 ficheros, sobre todo de documentación y pruebas, **ya publicados** en el historial de este repositorio público. Archivarlos no aumenta la exposición; purgarlos exigiría reescribir el historial, que B00 tiene prohibido. Queda como decisión pendiente (DP-07).

## 5. Ramas con trabajo que NO está en la versión archivada

Ninguna rama se ha borrado. Recuento de las 195 ramas remotas analizadas:

| Clase | Ramas |
|---|---:|
| Contenidas en `abea27e` | 98 |
| Commits fuera, pero con parches equivalentes ya incluidos | 11 |
| Su PR se integró en main por squash | 55 |
| PR abierto | 11 |
| PR cerrado sin merge | 8 |
| Sin PR | 12 |

Las 31 de las tres últimas clases tienen trabajo no contenido en `v3-archivada`. Cada una (salvo `docs/hoja-ruta-nuevo-motor`, que entra con esta PR) queda fijada con una etiqueta anotada `archivo-v3/<rama>`, publicada en el remoto, para que su trabajo sobreviva aunque la rama se borre algún día.

| Rama | Commit | Último commit | Commits fuera | PR | Etiqueta |
|---|---|---|---:|---|---|
| `dependabot/github_actions/actions/setup-node-7` | `22df458` | 2026-09-15 | 1 | #188:OPEN | `archivo-v3/dependabot/github_actions/actions/setup-node-7` |
| `dependabot/github_actions/actions/upload-artifact-7` | `b5c5457` | 2026-09-21 | 1 | #201:OPEN | `archivo-v3/dependabot/github_actions/actions/upload-artifact-7` |
| `dependabot/pip/viewer/neo4j-gte-6.3.0-and-lt-7.0` | `e2f8dc5` | 2026-09-25 | 1 | #209:OPEN | `archivo-v3/dependabot/pip/viewer/neo4j-gte-6.3.0-and-lt-7.0` |
| `dependabot/pip/viewer/pydantic-settings-gte-2.15.0-and-lt-3.0` | `0a4f0e4` | 2026-08-16 | 1 | #190:OPEN | `archivo-v3/dependabot/pip/viewer/pydantic-settings-gte-2.15.0-and-lt-3.0` |
| `dependabot/pip/viewer/python-multipart-gte-0.0.32` | `b935925` | 2026-08-13 | 1 | #156:OPEN | `archivo-v3/dependabot/pip/viewer/python-multipart-gte-0.0.32` |
| `dependabot/pip/viewer/starlette-gte-1.6.0-and-lt-2.0` | `32f4e05` | 2026-08-16 | 1 | #191:OPEN | `archivo-v3/dependabot/pip/viewer/starlette-gte-1.6.0-and-lt-2.0` |
| `dependabot/pip/viewer/uvicorn-gte-0.52.4-and-lt-1.0` | `9f01d38` | 2026-08-23 | 1 | #202:OPEN | `archivo-v3/dependabot/pip/viewer/uvicorn-gte-0.52.4-and-lt-1.0` |
| `docs/bovedas-esquema-carpetas` | `cbb21a6` | 2026-08-07 | 7 | #149:OPEN | `archivo-v3/docs/bovedas-esquema-carpetas` |
| `docs/hoja-ruta-nuevo-motor` | `8e63ee9` | 2026-12-19 | 1 | #320:OPEN | (entra en B00) |
| `feat/m5b-fog-of-war-design` | `81ecb59` | 2026-08-06 | 1 | #146:OPEN | `archivo-v3/feat/m5b-fog-of-war-design` |
| `test/rc3-navegador-playwright` | `960761e` | 2026-12-08 | 16 | #299:OPEN | `archivo-v3/test/rc3-navegador-playwright` |
| `docs/bkp4-off-host-design` | `37d49b2` | 2026-08-11 | 2 | #162:CLOSED | `archivo-v3/docs/bkp4-off-host-design` |
| `docs/plan-c1-cierre` | `0e6eb7c` | 2026-11-01 | 1 | #280:CLOSED | `archivo-v3/docs/plan-c1-cierre` |
| `feat/aceptacion-automatica` | `ca81bb9` | 2026-12-15 | 4 | #314:CLOSED | `archivo-v3/feat/aceptacion-automatica` |
| `feat/pr4-instalacion-completa-tras-bootstrap` | `e683274` | 2026-10-10 | 6 | #267:CLOSED | `archivo-v3/feat/pr4-instalacion-completa-tras-bootstrap` |
| `feat/proveedores-ia-web` | `e6d41fb` | 2026-12-15 | 3 | #317:CLOSED | `archivo-v3/feat/proveedores-ia-web` |
| `fix/f1-ocr-imagenes` | `489c9ab` | 2026-12-15 | 19 | #309:CLOSED | `archivo-v3/fix/f1-ocr-imagenes` |
| `fix/j1-trabajos-y-deshacer` | `659958b` | 2026-12-15 | 9 | #310:CLOSED | `archivo-v3/fix/j1-trabajos-y-deshacer` |
| `fix/regresion-acceso-lan` | `c182411` | 2026-12-15 | 4 | #315:CLOSED | `archivo-v3/fix/regresion-acceso-lan` |
| `audit/data-contract-health-v1` | `b4a3477` | 2026-08-09 | 1 | — | `archivo-v3/audit/data-contract-health-v1` |
| `audit/viewer-route-contract-map` | `e0a87ca` | 2026-08-09 | 1 | — | `archivo-v3/audit/viewer-route-contract-map` |
| `chore/backup-manual-y-propuesta-timer` | `2a4cfbc` | 2026-08-06 | 3 | — | `archivo-v3/chore/backup-manual-y-propuesta-timer` |
| `chore/ci-test-branches-y-node` | `6c1a8c6` | 2026-08-09 | 1 | — | `archivo-v3/chore/ci-test-branches-y-node` |
| `chore/docs-numbering` | `1a321be` | 2026-08-09 | 1 | — | `archivo-v3/chore/docs-numbering` |
| `docs/panel-rpg-management-design` | `101cf6d` | 2026-08-08 | 1 | — | `archivo-v3/docs/panel-rpg-management-design` |
| `feat/admin-operations-dashboard` | `5742af9` | 2026-08-09 | 2 | — | `archivo-v3/feat/admin-operations-dashboard` |
| `feat/review-console-v2-readonly` | `f3b7554` | 2026-08-09 | 2 | — | `archivo-v3/feat/review-console-v2-readonly` |
| `fix/b3-m1-estable-y-e8` | `cbe175b` | 2026-11-20 | 5 | — | `archivo-v3/fix/b3-m1-estable-y-e8` |
| `fix/preflights-rc2` | `aa66277` | 2026-11-20 | 4 | — | `archivo-v3/fix/preflights-rc2` |
| `ops/v3-release-readiness` | `c0d2ee6` | 2026-08-09 | 1 | — | `archivo-v3/ops/v3-release-readiness` |
| `perf/viewer-scale-baseline-v1` | `2fced45` | 2026-08-09 | 2 | — | `archivo-v3/perf/viewer-scale-baseline-v1` |

Notas:
- #309, #310, #314, #315 y #317 figuran como cerrados sin merge, pero su contenido entró en `main` a través de #318; sus etiquetas se conservan igualmente.
- Las ramas `dependabot/*` actualizan dependencias de la V3; quedan obsoletas al archivarla (DP-06).

## 6. Ramas locales no publicadas (máquina del organizador)

En el clon de trabajo hay 75 ramas locales con commits que no están en ninguna rama remota. La mayoría parecen ramas de trabajo de PR ya integradas por squash; una es `wip/20261016-S9-Knowledge-untracked`. **No se han publicado**: el repositorio es público y podrían contener datos locales. Tampoco se han borrado. Decisión pendiente DP-05. Las más recientes:

| Rama local | Commit | Fecha | Commits no publicados |
|---|---|---|---:|
| `fix/ingesta-real-semantica-y-operacion` | `70c9be3` | 2026-12-15 | 4 |
| `fix/instalador-boveda-montada` | `a88f771` | 2026-12-15 | 3 |
| `integration/cierre-funcional-2026-12-15` | `2f8f97d` | 2026-12-15 | 8 |
| `fix/boveda-5c-validacion-previa` | `3cc575f` | 2026-12-14 | 2 |
| `fix/instalador-y-juegos-por-carpeta` | `b9ebad5` | 2026-12-14 | 4 |
| `fix/m1-varios-juegos` | `06b5c57` | 2026-12-13 | 12 |
| `r1-narrador-cont` | `efc5991` | 2026-12-13 | 9 |
| `r305-varios-juegos` | `6ce41b4` | 2026-12-13 | 9 |
| `fix/p2-pdf-desde-la-web` | `b3d93b9` | 2026-12-10 | 11 |
| `fix/r1-narrador` | `b538b4a` | 2026-12-10 | 4 |
| `fix/301-primera-carga-entidades-existentes` | `c20bcfa` | 2026-12-09 | 7 |
| `fix/p4-visibilidad-de-extremo-a-extremo` | `3f6eec8` | 2026-12-09 | 3 |
| `fix/pip-audit-pypdf-6214` | `9620f30` | 2026-11-01 | 1 |
| `fix/pip-audit-pypdf-setuptools` | `ee23d26` | 2026-10-25 | 1 |
| `ci/migracion-commons-ci` | `614a28d` | 2026-10-22 | 4 |

(… y 60 más; la lista completa se entrega en el informe de B00.)
