# Responsabilidades y propiedad

**Única fuente normativa** de quién es dueño de cada componente, archivo y directorio (`CONTRATO.md` §1). Ningún archivo tiene dos dueños. Para modificar un archivo ajeno, se pide al dueño o al organizador.

## 1. Roles

| Rol | Responsable de | No hace |
|---|---|---|
| **Propietario** | Aprobar el contrato, los criterios, el alcance, las dependencias y los recursos; decidir en B00, B01, H1 y H2; autorizar cualquier acción sobre infraestructura | — |
| **Organizador** | Hoja de ruta, plan de bloques, documentación normativa, CI y protecciones (con aprobación), propiedad de archivos, coordinación, revisiones independientes, integración por PR e informes al propietario | Desarrollar el motor o la integración; sustituir decisiones del propietario; crear arquitecturas alternativas |
| **Equipo A — motor** | Viabilidad de Graphiti, motor semántico, extracción, identidad, alias y referencias, relaciones, atributos, eventos, cronología, evidencias, castellano, rendimiento del motor, parte semántica del contrato | Web, infraestructura, escritor canónico, evaluación oficial de su propio trabajo, corpus y gold reservados |
| **Equipo B — integración y aceptación** | Nextcloud, lectura documental, OCR e imágenes, worker y cola, conectores de IA, escritor Neo4j, aislamiento, persistencia, API, web, árbol y grafo, administración, instalador, evaluación independiente, pruebas de extremo a extremo, origen y recibo del contrato | Modificar prompts, resolución o reglas de validación del motor; crear un motor alternativo |

## 2. Propiedad de directorios y archivos

| Ruta | Dueño | Revisa | Notas |
|---|---|---|---|
| `README.md`, `AGENTS.md`, `LICENSE` | Organizador | Propietario | |
| `docs/` (todo) | Organizador | Propietario | Los equipos proponen cambios por PR; `docs/GUIA_EQUIPO_*.md` los mantiene el organizador |
| `docs/S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md` | Propietario | — | Inmutable (`CONTRATO.md` §1) |
| `.github/` (CI, scripts, dependabot) | Organizador | El equipo afectado | Cada equipo puede proponer pasos de su grupo |
| `contracts/` estructuras semánticas (menciones, entidades, afirmaciones, eventos, temporalidad, evidencia y estados) y sus validadores | **A** | B | Un único materializador por cambio |
| `contracts/` origen (`SourceChunk`) y recibo de escritura | **B** | A | |
| `engine/` | **A** | Organizador; B en la interfaz | Incluye el manifiesto de dependencias y las pruebas unitarias del motor |
| `integration/` (lectura, multimodal, normalización, worker, cola, puerto IA, escritor, ledger, migraciones) | **B** | Organizador; A en el adaptador del motor | |
| `web/` | **B** | Organizador | |
| `deploy/` | **B** | Organizador | |
| `evaluation/` (evaluador, manifiestos, hashes e informes) | **B** | Organizador | A no accede al material reservado |
| Material de evaluación reservado (fuera del repo) | **B** | — | Nunca se versiona ni se entrega a A |
| `legacy/v3/` | Organizador | — | Solo lectura; nadie lo edita |

## 3. Matriz por bloque

R = responsable de ejecutar · A = aprueba · C = consultado · I = informado

| Bloque | Organizador | Equipo A | Equipo B | Propietario |
|---|---|---|---|---|
| B00 | R | I | I | A |
| B01 | C, revisa | R (semántica) | R (origen, evaluador, línea base) | A |
| B02 | Revisa | R | C (interfaz) | I |
| B03 / H1 | Revisa | C (diagnóstico) | R | A |
| B04, B05 | Revisa | R | C | I |
| B06, B07 | Revisa | C (adaptador) | R | I |
| B08 | Revisa | C | R | A (autoriza VM105) |
| B09 / H2 | Revisa | C | R | A |
| B10 | Revisa | R (documentación del núcleo) | R (retirada) | A |
