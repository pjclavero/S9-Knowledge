# S9-Knowledge

S9-Knowledge transforma documentación real almacenada en Nextcloud (textos, PDF, escaneados, imágenes y dibujos) en conocimiento estructurado y verificable: entidades, identidades, relaciones, atributos, eventos y cronología, cada hecho con su evidencia documental. Lo escribe en Neo4j por bóvedas aisladas y lo muestra en castellano en una web con árbol y grafo, administrable íntegramente desde la propia web.

Es genérico para cuatro ámbitos: **cualquier juego de rol, novelas de cualquier género, documentación histórica y documentación de mundos reales o ficticios**. Las obras usadas en las pruebas son solo ejemplos.

## Estado

**Nuevo desarrollo en preparación.** El motor anterior (V3) no alcanzó la calidad exigida: F1 de entidades 63,2 % y de relaciones 7,3 % en la última validación real. Por eso se sustituye su núcleo y se conservan los componentes aprovechables. Toda la versión anterior está archivada en [`legacy/v3/`](legacy/v3/LEEME_ARCHIVO.md) y no se ejecuta.

Motor en implementación (B02.4): Stanza + LangExtract + Sentence Transformers (DO-12). Desde el 19-12-2026 el proyecto entero (desarrollo, pruebas, evaluación e instalación definitiva) vive en una única máquina dedicada, VM110; la IA generativa se consume por API del servidor de IA compartido y Nextcloud se lee en solo lectura (DO-13). El producto no depende de máquinas concretas: Nextcloud y los proveedores de IA se configuran desde la web.

Estado real y bloque en curso: [`docs/ESTADO_DEL_PROYECTO.md`](docs/ESTADO_DEL_PROYECTO.md).

## Antes de trabajar en este repositorio

Toda persona o agente lee primero [`AGENTS.md`](AGENTS.md). Es obligatorio.

## Documentación

**Documento de origen** (íntegro, aprobado como referencia):
- [`docs/S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md`](docs/S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md): hoja de ruta, contrato técnico y mandato de los dos equipos, v1.

**Normativos.** Cada requisito tiene una sola fuente; el mapa de fuentes está en `CONTRATO.md` §1.
- [`docs/CONTRATO.md`](docs/CONTRATO.md): requisitos obligatorios, jerarquía normativa y control de cambios.
- [`docs/CRITERIOS_DE_ACEPTACION.md`](docs/CRITERIOS_DE_ACEPTACION.md): métricas, umbrales y condiciones de H1 y H2.
- [`docs/RESPONSABILIDADES.md`](docs/RESPONSABILIDADES.md): propiedad de componentes, archivos y directorios.
- [`docs/DECISIONES_TECNICAS.md`](docs/DECISIONES_TECNICAS.md): decisiones aprobadas, propuestas y pendientes.
- [`contracts/README.md`](contracts/README.md): contrato técnico ejecutable v1 (DTO, esquemas, interfaces, validación y errores).

**Planificación**
- [`docs/HOJA_DE_RUTA.md`](docs/HOJA_DE_RUTA.md): fases, hitos y dependencias.
- [`docs/PLAN_DE_BLOQUES.md`](docs/PLAN_DE_BLOQUES.md): bloques B00-B10, fichas y revisiones.
- [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md): diseño, flujo de datos, estructura del repositorio y distribución en máquinas (DO-13).

**Equipos**
- [`docs/GUIA_EQUIPO_A.md`](docs/GUIA_EQUIPO_A.md): Equipo A, motor de conocimiento.
- [`docs/GUIA_EQUIPO_B.md`](docs/GUIA_EQUIPO_B.md): Equipo B, integración, operación y evaluación independiente.
- [`docs/ENCARGO_EQUIPO_A_B02.md`](docs/ENCARGO_EQUIPO_A_B02.md): encargo ejecutable del Equipo A para B02.
- [`docs/ENCARGO_EQUIPO_B_B02.md`](docs/ENCARGO_EQUIPO_B_B02.md): encargo ejecutable del Equipo B, en paralelo a B02.
- [`docs/IMPLEMENTACION_MOTOR_INTEGRADO.md`](docs/IMPLEMENTACION_MOTOR_INTEGRADO.md): **especificación de implementación del motor** (Stanza + LangExtract + Sentence Transformers).
- [`docs/SELECCION_MOTOR.md`](docs/SELECCION_MOTOR.md): arquitectura seleccionada (B02.3 cerrado) y antecedentes de la selección.
- [`docs/VIABILIDAD_GRAPHITI.md`](docs/VIABILIDAD_GRAPHITI.md): ficha de Graphiti (antecedente; no se incorpora).

**Calidad**
- [`docs/PLAN_DE_PRUEBAS.md`](docs/PLAN_DE_PRUEBAS.md): niveles de prueba y metodología de evaluación: corpus, gold, equivalencia y comparador.
- [`evaluation/BASELINE.md`](evaluation/BASELINE.md): línea base preservada de la versión anterior.
- [`docs/PLAN_DE_CI.md`](docs/PLAN_DE_CI.md): CI nuevo, revisión del anterior y protecciones de `main`.

**Partida**
- [`docs/INVENTARIO_REUTILIZACION.md`](docs/INVENTARIO_REUTILIZACION.md): componentes de la V3 que se conservan, adaptan, sustituyen o descartan.
- [`docs/ESTADO_DEL_PROYECTO.md`](docs/ESTADO_DEL_PROYECTO.md): estado real de ejecución.

## Estructura

```text
S9-Knowledge/
├── README.md            este índice
├── LICENSE              todos los derechos reservados, provisional (DP-01)
├── AGENTS.md            instrucciones obligatorias para todos los agentes
├── .github/             CI nuevo (cinco grupos y un control obligatorio)
├── contracts/           contrato técnico ejecutable v1 (compartido)
├── evaluation/          línea base y, después, evaluador independiente (B)
├── docs/                documentación normativa y de planificación
└── legacy/v3/           versión anterior archivada e inerte
```

`engine/` (A), `integration/`, `web/` y `deploy/` (B) se crean en sus bloques, según [`docs/ARQUITECTURA.md`](docs/ARQUITECTURA.md) §4.

## Licencia

Ver [`LICENSE`](LICENSE).
