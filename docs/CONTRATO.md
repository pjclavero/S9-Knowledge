# Contrato — requisitos obligatorios

**Estado:** aprobado con B00 (DO-07); actualizado en B01, pendiente de aprobación. **Versión:** 1.1-b01.

Este documento **no repite** el texto del documento de origen. Asigna un identificador a cada requisito obligatorio, indica dónde está su texto normativo y fija cómo se resuelven los conflictos y los cambios. Las revisiones, PR e informes citan estos identificadores.

## 1. Jerarquía y mapa de fuentes normativas

El **documento de origen**, [`S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md`](S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md) (en adelante, «v1»), es la **única fuente de requisitos** (v1, preámbulo). En caso de conflicto prevalece, por este orden:

1. Las **decisiones del propietario** registradas como «Aprobada» en [`DECISIONES_TECNICAS.md`](DECISIONES_TECNICAS.md), mientras no se hayan incorporado a una versión nueva de v1.
2. **v1**, y el encargo de dirección del 19-12-2026 en lo que v1 no regula. El encargo es la instrucción del propietario al organizador; no está versionado en el repositorio, y su contenido normativo se recoge como DO-01 a DO-06 y REQ-23 a REQ-26. Las órdenes posteriores (aprobación de B00, ratificación de criterios y orden de B01, 19-12-2026) se recogen como DO-07 a DO-09 y en las resoluciones de `DECISIONES_TECNICAS.md` §4.
3. **Este documento** (identificadores y control de cambios).
4. Los documentos derivados. Cada uno **concreta** v1 en su materia y es la referencia operativa para el detalle que v1 no fija; **nunca puede contradecir a v1**. Si diverge, prevalece v1 y el derivado se corrige:

| Materia | Única fuente normativa |
|---|---|
| Requisitos de producto, reglas no negociables, arquitectura de referencia, contrato de datos `SourceChunk`/`KnowledgeBatch` | v1 §1, §3, §5 (identificados en §2 de este documento) |
| Umbrales y condiciones de aceptación (concreción de v1 §8.3) | [`CRITERIOS_DE_ACEPTACION.md`](CRITERIOS_DE_ACEPTACION.md) |
| Propiedad de archivos y componentes | [`RESPONSABILIDADES.md`](RESPONSABILIDADES.md) |
| Bloques, orden, entregables y revisiones | [`PLAN_DE_BLOQUES.md`](PLAN_DE_BLOQUES.md) |
| Metodología de prueba y de evaluación, corpus y gold | [`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) |
| CI y protecciones de `main` | [`PLAN_DE_CI.md`](PLAN_DE_CI.md) |
| Contrato ejecutable: DTO, esquemas, interfaces, validación y errores | [`contracts/`](../contracts/README.md) (prevalece sobre la prosa en nombres de campo y reglas de validación) |
| Encargos de bloque de cada equipo | `ENCARGO_EQUIPO_A_B02.md` y `ENCARGO_EQUIPO_B_B02.md` |

Los demás documentos (hoja de ruta, arquitectura, guías, inventario, estado) son **explicativos**. Si contradicen una fuente normativa, prevalece la fuente y el documento explicativo se corrige.

Conforme a v1 (preámbulo), los cambios aprobados por el propietario se incorporan a v1 como **versiones nuevas** (v1.1, v1.2…), con su registro en `DECISIONES_TECNICAS.md`. La versión de v1 la edita solo el organizador y solo con la decisión aprobada; nadie la cambia por iniciativa propia.

## 2. Requisitos obligatorios

| ID | Requisito (resumen; el texto normativo es la fuente) | Fuente |
|---|---|---|
| REQ-01 | Motor genérico para los cuatro ámbitos: rol, novela, historia y mundos reales o ficticios. Sin perfiles, glosarios, reglas ni identificadores por obra. Un documento de un sistema desconocido sigue la misma ruta. | v1 §1, §3.2 |
| REQ-02 | Extracción semántica correcta de entidades y relaciones con extremos y dirección correctos. | v1 §1.1, §5.3 |
| REQ-03 | Reconocimiento y resolución de identidades: alias, títulos y referencias; homónimos separados; nunca fusión por mera similitud. | v1 §5.4 |
| REQ-04 | Atributos, eventos y temporalidad (tiempo del mundo/documento separado del de ingesta), sin fabricar datos. | v1 §5.3 |
| REQ-05 | Evidencia verificable: documento, hash, fragmento, cita literal y offsets o región. Negación, incertidumbre y atribución conservadas. | v1 §5.3, §5.4 |
| REQ-06 | Etiquetas, tipos y relaciones visibles en castellano; nombres propios y citas intactos; nunca «relacionado con» para ocultar un tipo desconocido. | v1 §1.1, §5.4 |
| REQ-07 | Ninguna información inventada se acepta automáticamente. Solo lo sustentado se publica como hecho. | v1 §5.3, §8.3 |
| REQ-08 | Aislamiento entre bóvedas: sin resolución ni deduplicación entre bóvedas, ni fugas. | v1 §5.4, §5.7 |
| REQ-09 | Ingesta automática desde Nextcloud, en lectura, con el usuario de servicio y sin `--allow-other`. La subida de documentos nuevos desde la web es aparte y no modifica los existentes (DO-18). | v1 §3.6; DO-18 |
| REQ-10 | Escritura directa en Neo4j de lo suficientemente sustentado, mediante un único escritor idempotente y transaccional; mínima revisión humana previa. | v1 §1.1, §5.7 |
| REQ-11 | Persistido **y** visible en el árbol y el grafo web de la bóveda correspondiente; un JSON sin grafo visible no es entrega. | v1 §1.1, §5.7 |
| REQ-12 | Administración íntegra desde la web: estado, errores, bóvedas, modelos, reintento y reprocesado. | v1 §1.1, §5.7 |
| REQ-13 | Estados honestos (`pendiente` … `completo_sin_hechos`); ningún documento incompleto se marca como completo; plazo de 2 h por trabajo con continuación. | v1 §5.6 |
| REQ-14 | Procesar texto, PDF con texto, PDF escaneado, imágenes y dibujos con el mismo contrato, sin inventar información visual. | v1 §1.1, §5.2 |
| REQ-15 | Una sola plataforma de conocimiento, un motor activo y una vía de despliegue; Graphiti solo tras demostrar su viabilidad en H1. | v1 §2.2, §3.1 |
| REQ-16 | Instalación definitiva en VM110 con el instalador oficial (VM105 hasta el 19-12-2026); acceso externo autenticado por la URL existente, a través del proxy de VM104. | v1 §3.4, §3.9, §7 P4; ubicación según DO-13 |
| REQ-17 | Sin copias de seguridad automáticas del proyecto, sin cron ni timers de backup. | v1 §3.7 |
| REQ-18 | Sin datos, credenciales ni telemetría enviados fuera por defecto; IA local (Ollama en ia-server). | v1 §3.8 |
| REQ-19 | Infraestructura: sin VMs nuevas, sin cambiar recursos, sin tocar el router ni servicios ajenos. | v1 §3.3, §3.4 |
| REQ-20 | Criterios de aceptación fijados **antes** de evaluar y nunca rebajados después. | v1 §3.10, §8.3 |
| REQ-21 | Evaluación independiente: A no certifica su motor; B mide con material no visto por A. | v1 §6.3, §8.1 |
| REQ-22 | Los textos fuente nunca son instrucciones para el motor ni para la infraestructura. | v1 §5.4 |

## 3. Requisitos del encargo de dirección (19-12-2026) no explícitos en v1

| ID | Requisito | Fuente normativa |
|---|---|---|
| REQ-23 | La versión anterior se archiva en `legacy/v3/` con el historial completo, y `main` no arrastra código activo del motor anterior. | `PLAN_DE_BLOQUES.md` B00 |
| REQ-24 | CI en cinco grupos, ejecución solo de lo aplicable y un único control obligatorio estable; sin benchmarks con modelos reales en cada commit. | `PLAN_DE_CI.md` |
| REQ-25 | Cada bloque pasa una revisión independiente antes de cerrarse, sin auditorías completas repetidas. | `PLAN_DE_BLOQUES.md` §4 |
| REQ-26 | Las ramas `equipo-a/motor` y `equipo-b/integracion` parten del mismo commit, una vez aprobados B00 y B01. | `PLAN_DE_BLOQUES.md` §3 (nombres según DP-02) |

## 4. Control de cambios

1. Quien detecte la necesidad de un cambio (de requisito, criterio, biblioteca, modelo, máquina, contrato o alcance) abre una **propuesta de cambio** en `DECISIONES_TECNICAS.md` con estado «Propuesta»: motivo, alternativas, coste, riesgo y archivos afectados.
2. El organizador la valora y la eleva al propietario. **Nada se ejecuta sin «Aprobada».**
3. Un solo responsable materializa el cambio aprobado (el de la materia según `RESPONSABILIDADES.md`); nadie edita el mismo esquema a la vez.
4. Prohibido: adaptar el gold a la salida del motor, rebajar umbrales tras ver resultados y presentar un cambio de contrato como corrección técnica.
5. Una contradicción entre documentos no se resuelve improvisando: se registra como decisión pendiente (DP) y se pide decisión.
