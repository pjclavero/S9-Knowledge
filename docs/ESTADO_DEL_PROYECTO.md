# Estado del proyecto

Solo hechos verificados, con fecha. Lo mantiene el organizador. Última actualización: **2026-12-19**.

## 1. Bloque en curso

| Bloque | Estado | PR | Revisión |
|---|---|---|---|
| B00 — Archivo, documentación y CI | **En revisión**: pendiente de aprobación del propietario y del cambio de protecciones (DP-08) | Reorganización B00 (rama `b00/reorganizacion`) | Pendiente |
| B01-B10 | No iniciados | — | — |

## 2. Repositorio (verificado el 19-12-2026)

- `main` = `53fb5ec` (#318). Versión más completa: `abea27e` (#319, borrador), 41 commits por delante de `main`; archivada como `v3-archivada`.
- 195 ramas remotas. 31 tienen trabajo no contenido en `abea27e`; 30 de ellas quedan fijadas con etiquetas `archivo-v3/*`, y la restante, #320, entra con B00. Ninguna se ha borrado. Detalle: [`legacy/v3/MANIFIESTO_ARCHIVO.md`](../legacy/v3/MANIFIESTO_ARCHIVO.md).
- PR abiertos: #320 (documento de origen; se incorpora con B00), #319 (V3 completa; queda archivada), #299, #149, #146 y 7 de Dependabot (DP-06).
- Protección de `main`: 17 checks obligatorios, `strict` y `enforce_admins` activos. **Sin cambios** hasta la aprobación (DP-08).

## 3. Línea de partida medida (validación integral del 17-18 de diciembre de 2026)

Fuente: informe final de la validación integral (fuera del repositorio, DP-10), verificado por el organizador el 19-12-2026.

- Instalada en VM105: `abea27e`, release `abea27e-20261218-001555`, verificación del instalador correcta.
- Recorrido real: web → worker → Qwen 2.5 7B → Neo4j → árbol, con lo de la web igual a lo de Neo4j en las 7 bóvedas; 25 documentos; 263 entidades y 98 relaciones persistidas.
- **Global, entidades:** P 85,5 %, R 50,1 % → **F1 63,2 %**. **Relaciones:** P 21,7 %, R 4,4 % → **F1 7,3 %**. 6 relaciones inventadas y 29 erróneas aceptadas automáticamente.
- Veredicto de entonces: **NO CONFORME**.
- Estas cifras son la referencia de la última evaluación real. Solo son comparables con resultados futuros que usen el mismo corpus, modelo y método (`CRITERIOS_DE_ACEPTACION.md` §3).

## 4. Infraestructura

**B00 no ha modificado ninguna infraestructura**: ni VMs, ni VM105, ni VM104, ni Nextcloud, ni Neo4j, ni ia-server, ni el router; no se han instalado dependencias ni se han creado backups. B00 solo ha trabajado en el repositorio de GitHub (rama, etiquetas y PR) y ha leído registros locales. Sigue pendiente la retirada de los restos de la validación de diciembre en VM105 (DP-09).

## 5. Próximo paso

Aprobación de B00 por el propietario → cambio de protecciones y fusión (`PLAN_DE_CI.md` §4) → autorización de B01.
