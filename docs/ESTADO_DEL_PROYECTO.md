# Estado del proyecto

Solo hechos verificados, con fecha. Lo mantiene el organizador. Última actualización: **2026-12-19**.

## 1. Bloque en curso

| Bloque | Estado | PR | Revisión |
|---|---|---|---|
| B00 — Archivo, documentación y CI | **Aprobado** (DO-07) | #321, merge commit `9cf0e98` | Independiente: 19 hallazgos, corregidos |
| B01 — Contrato técnico común | **Aprobado** (DO-11) | #323, merge commit `ddc60b6` | Independiente única: 25 hallazgos, corregidos |
| B02.1-B02.3 — Selección de la arquitectura | **En curso** (A); corpus en paralelo (B) | Ramas `equipo-a/motor` y `equipo-b/integracion` | — |
| B02.4-B10 | No iniciados | — | — |

## 2. Repositorio (verificado el 19-12-2026)

- `main`: B00 integrado en `9cf0e98` y B01 en `ddc60b6` (merge commits). Contiene `abea27e` (#319) y `8e63ee9` (#320). El CI de `main` está en verde. El commit de partida de las ramas de los equipos se registra al crearlas (ver más abajo).
- Archivo: etiqueta `v3-archivada` y 30 etiquetas `archivo-v3/*`. Ninguna rama se ha borrado. Detalle: [`legacy/v3/MANIFIESTO_ARCHIVO.md`](../legacy/v3/MANIFIESTO_ARCHIVO.md).
- PR cerrados por obsoletos tras comprobar que su commit coincide con su etiqueta `archivo-v3/<rama>`: #146, #149, #156, #188, #190, #191, #201, #202, #209 y #299 (DP-06). Sigue abierta #322 (Dependabot del CI nuevo, `actions/checkout` 4→7), a revisar aparte.
- Protección de `main` (DP-08):
  - único check obligatorio: `Control obligatorio`;
  - `strict` y `enforce_admins` activos;
  - PR obligatoria y conversaciones resueltas;
  - sin force-push ni borrado.
- Contrato ejecutable v1 en `contracts/`: 50 pruebas T01 en verde y 20 mutaciones detectadas.
- CI: un grupo sin código es «no aplicable» (nunca «pasó»); con código, la falta de pruebas lo pone en rojo.

## 3. Línea de partida medida (validación integral del 17-18 de diciembre de 2026)

Fuente: informe final de la validación integral (fuera del repositorio, DP-10), verificado por el organizador el 19-12-2026.

- Instalada en VM105: `abea27e`, release `abea27e-20261218-001555`, verificación del instalador correcta.
- Recorrido real: web → worker → Qwen 2.5 7B → Neo4j → árbol, con lo de la web igual a lo de Neo4j en las 7 bóvedas; 25 documentos; 263 entidades y 98 relaciones persistidas.
- **Global, entidades:** P 85,5 %, R 50,1 % → **F1 63,2 %**. **Relaciones:** P 21,7 %, R 4,4 % → **F1 7,3 %**. 6 relaciones inventadas y 29 erróneas aceptadas automáticamente.
- Veredicto de entonces: **NO CONFORME**.
- Estas cifras son la referencia de la última evaluación real. Solo son comparables con resultados futuros que usen el mismo corpus, modelo y método (`CRITERIOS_DE_ACEPTACION.md` §4). La auditoría de B01 encontró que ese gold lo anotó un modelo sin revisión humana (`PLAN_DE_PRUEBAS.md` §3.1), así que su recobrado es aproximado. Línea base sellada: `evaluation/BASELINE.md`.

## 4. Infraestructura

**Ni B00 ni B01 han modificado infraestructura alguna.** No se han tocado VMs, VM105, VM104, Nextcloud, Neo4j, el servidor de IA ni el router. No se han instalado dependencias en servidores, ni descargado modelos, ni creado backups.

B01 solo ha hecho lecturas:

- consulta de inventario a la API de Ollama (`/api/version` y `/api/tags`);
- comprobación de los hashes del material de diciembre, que sigue fuera del repositorio.

Sigue pendiente retirar los restos de la validación de diciembre en VM105, en B08 (DP-09).

## 5. Próximo paso

Selección de la arquitectura (B02.1-B02.3) por A, con el corpus preparado en paralelo por B. **Parada obligatoria** en la aprobación de B02.3; ninguna implementación antes.
