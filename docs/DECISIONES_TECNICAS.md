# Decisiones técnicas

**Única fuente normativa** de las decisiones y los cambios aprobados (`CONTRATO.md` §1 y §4). Estados: **Aprobada** (decisión del propietario), **Propuesta** (pendiente de aprobación; no rige hasta aprobarse), **Pendiente** (se necesita decisión), **Rechazada** o **Sustituida**.

## 1. Decisiones de partida del propietario

| ID | Decisión | Fecha | Estado |
|---|---|---|---|
| DO-01 | Dejar de reparar indefinidamente el motor V3 y sustituir su núcleo, conservando los componentes aprovechables | 19-12-2026 (encargo) | Aprobada |
| DO-02 | Dos equipos complementarios, A (motor) y B (integración y aceptación), coordinados por un organizador | 19-12-2026 | Aprobada |
| DO-03 | Graphiti como candidato principal, condicionado a una prueba real (H1); LangExtract y LightRAG solo como referencias | 19-12-2026 | Aprobada como propuesta; Graphiti **no** está adjudicado |
| DO-04 | Instalación definitiva en VM105; sin VMs nuevas, sin cambios de recursos, router ni servicios ajenos; sin backups automáticos | 19-12-2026 | Aprobada |
| DO-05 | Empezar exclusivamente por B00 | 19-12-2026 | Aprobada |
| DO-06 | No se acepta subir la precisión a costa del recobrado; los criterios no se tocan | 17-12-2026 (orden de requisitos del motor genérico) | Aprobada |

Las casillas de v1 §10 (alcance, sustitución, umbrales, H1 con 8 vCPU y Qwen, VM105, sin infraestructura externa, reparto A/B) se marcan aquí cuando el propietario las apruebe en B00 y B01.

## 2. Decisiones del organizador en B00 (propuestas; rigen al aprobarse B00)

| ID | Decisión | Justificación | Estado |
|---|---|---|---|
| DT-01 | Se archiva **`abea27e`** (PR #319) y no `main` | `main` (`53fb5ec`) no contenía los 41 commits de #319; `abea27e` es la base declarada en v1 y lo instalado en VM105 | Propuesta |
| DT-02 | El archivo se hace con `git mv` en un commit de solo renombrados, y la PR se fusiona **con merge commit** | Conserva el historial completo y `git log --follow`; el squash lo cortaría | Propuesta |
| DT-03 | Etiqueta `v3-archivada` y 30 etiquetas `archivo-v3/<rama>` para las ramas con trabajo no contenido | Ningún trabajo se pierde aunque una rama se borre; no se borra ninguna. `legacy/v3` no puede ser nombre de etiqueta porque `legacy/` ya es prefijo de 80 etiquetas de V1/V2 | Propuesta (etiquetas ya publicadas; son aditivas) |
| DT-04 | `legacy/v3/` es de solo lectura; reutilizar es **copiar** citando el origen | El archivo sigue siendo fiel a `v3-archivada` | Propuesta |
| DT-05 | #320 se incorpora fusionando su commit `8e63ee9`, sin reescribir el documento | Un solo texto del documento de origen, con su autoría; GitHub dará #320 por integrada | Propuesta |
| DT-06 | CI nuevo en cinco grupos con detección por rutas y un único check obligatorio, `Control obligatorio` | Encargo §12; ver `PLAN_DE_CI.md` | Propuesta |
| DT-07 | Estructura del producto: `contracts/`, `engine/`, `integration/`, `web/`, `deploy/` y `evaluation/` | Fronteras de equipo visibles y CI por grupos; ver DP-03 | Propuesta; se ratifica en B01 |
| DT-08 | Ni documentos de terceros, ni corpus, ni gold reservado en el repositorio; solo manifiestos y hashes | Repositorio público, derechos de autor e independencia de la evaluación (v1 §9) | Propuesta |
| DT-09 | `LICENSE` provisional: «todos los derechos reservados» | Refleja la situación legal actual sin elegir por el propietario; ver DP-01 | Propuesta |

## 3. Decisiones pendientes del propietario

| ID | Asunto | Opciones | Recomendación del organizador | Necesaria para |
|---|---|---|---|---|
| DP-01 | Licencia del repositorio | Mantener «todos los derechos reservados» / elegir una licencia abierta | Decisión del propietario | Sin urgencia |
| DP-02 | Nombres de las ramas de equipo: el encargo dice `equipo-a/motor` y `equipo-b/integracion`; v1 §6.3, `motor-nuevo` e `integracion-motor` | Una u otra | Las del encargo, que es posterior y más explícito | B01 |
| DP-03 | Ubicación del motor: v1 §6.1 propone `data-engine/app/knowledge_engine/` (estructura de la V3, ya archivada) | `engine/` en la raíz (DT-07) / recrear `data-engine/` | `engine/` | B01 |
| DP-04 | Ratificar los criterios de aceptación, incluidos los tres puntos de `CRITERIOS_DE_ACEPTACION.md` §3 (aceptación automática ≥ 0,98, tamaño mínimo de muestra y referencias históricas) | Ratificar / ajustar **antes** de congelar el corpus | Ratificar con los tres puntos | B01, antes de congelar el corpus |
| DP-05 | 75 ramas locales con commits no publicados en el clon de trabajo del organizador (listado en el manifiesto y en el informe de B00) | Dejarlas como están / revisarlas y publicar las que tengan valor / desecharlas | Dejarlas intactas; revisar solo si alguna resulta necesaria. No publicarlas sin revisar (repositorio público) | Sin urgencia |
| DP-06 | PR abiertos tras B00: #319 quedará como fusionada al integrarse B00 (su commit entra en `main`, archivado); los 7 de Dependabot de la V3, #146, #149 y #299 quedan obsoletos | Cerrar con referencia a `archivo-v3/<rama>` / mantener | Cerrar tras fusionar B00 | Después de B00 |
| DP-07 | IPs privadas y nombres de máquina ya publicados en el historial | Aceptarlo / purgar el historial (reescritura, prohibida en B00) | Aceptarlo; el CI impide nuevas publicaciones | Sin urgencia |
| DP-08 | Sustituir los 17 checks obligatorios por `Control obligatorio` y, opcionalmente, exigir revisión en las PR | Procedimiento de `PLAN_DE_CI.md` §4 | Aprobar la sustitución; revisión obligatoria solo si los equipos usan otra cuenta | Para fusionar B00 |
| DP-09 | Restos de la validación del 17-18 de diciembre en VM105: cuenta web temporal «validacion», utilidades auxiliares y su fichero de contraseña | Retirarlos ya (requiere autorización) / en B08 / en B10 | En B08, dentro de la instalación autorizada | B08 |
| DP-10 | Custodia del corpus, el gold y las evaluaciones de diciembre (hoy fuera del repositorio, en el equipo de trabajo del organizador) | Entregárselos a B como punto de partida de B01 | Entregárselos a B | B01 |
| DP-11 | Modelo de embeddings para Graphiti, si no hay uno adecuado instalado | Autorizar la descarga con su coste estimado / no | Decidir en B01 con el inventario de A | B02 |
