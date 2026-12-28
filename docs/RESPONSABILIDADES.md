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
| `docs/SELECCION_MOTOR.md` | **A** | Organizador | Única excepción a la propiedad de `docs/`: el resultado de la selección (B02.1-B02.3) |
| `.github/` (CI, scripts, dependabot) | Organizador | El equipo afectado | Cada equipo puede proponer pasos de su grupo |
| `contracts/s9k_contrato/conocimiento.py`, `motor.py` y `validacion.py` (salida semántica, interfaz del motor y validación común) | **A** | B | Un único materializador por cambio (`CONTRATO.md` §4) |
| `contracts/s9k_contrato/fuente.py`, `ejecucion.py`, `publicacion.py`, `proveedores.py` y `web.py` (entrada, ejecución, escritor, proveedores y vistas) | **B** | A | |
| `contracts/s9k_contrato/version.py`, `ids.py`, `comun.py`, `errores.py`, `__init__.py`, `contracts/herramientas/`, `contracts/tests/`, `contracts/README.md`, `pyproject.toml`, `requirements.txt` y `pytest.ini` | Organizador | A y B | Lo común. `esquemas/` y `ejemplos/` se generan; nadie los edita a mano |
| `engine/` | **A** | Organizador; B en la interfaz | Incluye el manifiesto de dependencias, las pruebas unitarias del motor y sus informes de bloque |
| `integration/` (lectura, multimodal, normalización, worker, cola, puerto IA, escritor, ledger, migraciones) | **B** | Organizador; A en el adaptador del motor | |
| `web/` | **B** | Organizador | |
| `deploy/` | **B** | Organizador | |
| `evaluation/` (evaluador, formato del gold, manifiestos, hashes, `BASELINE.md` e informes) | **B** | Organizador | A no accede al material reservado. `BASELINE.md` y `manifiestos/linea-base-2026-12-17.sha256` los creó el organizador en B01 y pasan a B |
| Material de evaluación reservado (fuera del repo) | **B** | — | Nunca se versiona ni se entrega a A |
| `legacy/v3/` | Organizador | — | Solo lectura; nadie lo edita |

## 3. Matriz por bloque

R = responsable de ejecutar · A = aprueba · C = consultado · I = informado

| Bloque | Organizador | Equipo A | Equipo B | Propietario |
|---|---|---|---|---|
| B00 | R | I | I | A |
| B01 | R (por orden del propietario) | I | I | A |
| Preparación paralela a B02 | Revisa | — | R | I |
| B02 | Revisa | R | C (interfaz) | I |
| B03 / H1 | Revisa | C (diagnóstico) | R | A |
| B04, B05 | Revisa | R | C | I |
| B06, B07 | Revisa | C (adaptador) | R | I |
| B08 | Revisa | C | R | A (autoriza la instalación en VM110 y el cambio del proxy; DO-13) |
| B09 / H2 | Revisa | C | R | A |
| B10 | Revisa | R (documentación del núcleo) | R (retirada, incluidos los restos exclusivos en VM105) | A |

## 4. Accesos por equipo (inventario de accesos, v1 §7 P1)

Ningún acceso implica credenciales en el repositorio. Las credenciales se entregan fuera de él y nunca por la línea de órdenes.

| Recurso | Equipo A | Equipo B | Organizador |
|---|---|---|---|
| Repositorio | Su rama y su worktree | Su rama y su worktree | `main` por PR, protecciones y etiquetas |
| VM110, máquina del proyecto (DO-13) | Su propio usuario: desarrollo y pruebas; entorno común y modelos en solo lectura; **sin acceso por permisos** al material reservado | Su propio usuario: desarrollo, pruebas, evaluación y custodia del reservado; instalación definitiva solo en B08, con autorización | Preparación de la máquina (autorizada el 19-12-2026) y coordinación del cerrojo de tareas pesadas |
| API de Ollama (ia-server) | Solo consumo, con presupuesto (DP-15) | Solo consumo | Lectura de inventario |
| Material de calibración | Como `SourceChunk` entregados por B | Completo | Completo |
| Material reservado, gold y emparejamientos de diciembre | **Ninguno** | Custodia | Lectura para auditar |
| VM105 (instalación anterior y Neo4j de producción) | Ninguno | Ninguno; en B10, retirada de los restos exclusivos de S9-Knowledge con autorización. *Hasta el 19-12-2026: lectura hasta B08 y escritura con autorización en B08 y B10* | Ninguno sin autorización |
| Nextcloud (NextS9) | Ninguno | Lectura con el usuario de servicio (rclone en solo lectura, sin `--allow-other`, montado en VM110). Escritura: solo crear ficheros nuevos al subirlos desde la web (DO-18) | Ninguno |
| Router, VM104 e hipervisor | Ninguno | Ninguno; en B08, cambio del destino de S9-Knowledge en el proxy de VM104 con autorización | Ninguno |
