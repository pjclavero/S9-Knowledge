# Decisiones técnicas

**Única fuente normativa** de las decisiones y los cambios aprobados (`CONTRATO.md` §1 y §4). Estados: **Aprobada** (decisión del propietario), **Propuesta** (pendiente de aprobación; no rige hasta aprobarse), **Pendiente** (se necesita decisión), **Rechazada** o **Sustituida**.

## 1. Decisiones de partida del propietario

| ID | Decisión | Fecha | Estado |
|---|---|---|---|
| DO-01 | Dejar de reparar indefinidamente el motor V3 y sustituir su núcleo, conservando los componentes aprovechables | 19-12-2026 (encargo) | Aprobada |
| DO-02 | Dos equipos complementarios, A (motor) y B (integración y aceptación), coordinados por un organizador | 19-12-2026 | Aprobada |
| DO-03 | Graphiti como candidato principal, condicionado a una prueba real (H1); LangExtract y LightRAG solo como referencias | 19-12-2026 | **Sustituida por DO-10** |
| DO-04 | Instalación definitiva en VM105; sin VMs nuevas, sin cambios de recursos, router ni servicios ajenos; sin backups automáticos | 19-12-2026 | Aprobada; la ubicación (VM105), **sustituida por DO-13**; el resto sigue vigente |
| DO-05 | Empezar exclusivamente por B00 | 19-12-2026 | Aprobada |
| DO-06 | No se acepta subir la precisión a costa del recobrado; los criterios no se tocan | 17-12-2026 (orden de requisitos del motor genérico) | Aprobada |
| DO-07 | Aprobación de B00 (PR #321, merge commit `9cf0e98`) y de sus decisiones DT-01 a DT-09; orden de ejecutar B01 | 19-12-2026 | Aprobada |
| DO-08 | Criterios de aceptación ratificados y congelados, con la aceptación automática ≥ 98 % y las métricas separadas por etapa (`CRITERIOS_DE_ACEPTACION.md`) | 19-12-2026 | Aprobada |
| DO-09 | Configuración inicial de IA: Ollama local con Qwen 2.5 7B, 8 vCPU, 7200 s por trabajo; es configuración, no dependencia de la arquitectura | 19-12-2026 | Aprobada |
| DO-10 | Estrategia del motor: un único motor construido sobre **una o dos bibliotecas complementarias** (dos como máximo sin autorización expresa), con una sola arquitectura, contrato, canalización, escritor canónico, grafo publicado, aplicación e instalación. **Primero seleccionar (B02.1-B02.3), después implementar una sola vez (B02.4) y finalmente verificar (H1).** Ninguna adaptación antes de aprobar B02.3. H1 no es otra ronda de selección | 19-12-2026 (aprobación de B01) | Aprobada; el límite de dos bibliotecas, sustituido por DO-12 |
| DO-11 | Aprobación de B01 (PR #323, merge commit `ddc60b6`) y de DT-10, DT-11, DT-12, DT-14, DT-15 y DT-16; DT-13 modificada | 19-12-2026 | Aprobada |
| DO-12 | **Arquitectura del motor: Stanza + LangExtract + Sentence Transformers** en un único motor integrado (especificación: [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md)). Sustituye la propuesta de LangExtract como única biblioteca y el límite de dos bibliotecas principales de DO-10, que en lo demás sigue vigente (un motor, una canalización, un contrato, un escritor canónico, un grafo). No se incorporan LinkTransformer, FreeLing, Graphiti ni otras plataformas GraphRAG. Se permiten varias pasadas sobre un mismo documento si cada una tiene una responsabilidad distinta. **B02.3 queda cerrado**; no hay otra ronda de selección. B02.4 autorizado dentro de las restricciones vigentes | 19-12-2026 | Aprobada |
| DO-13 | **Reorganización de la infraestructura: VM110, renombrada «S9-Knowledge», es la única máquina del proyecto** (desarrollo, pruebas, evaluación e instalación definitiva). Ollama sigue en ia-server (VM102), Nextcloud en NextS9 y el proxy en VM104; VM105 deja de alojar S9-Knowledge. Producto independiente de máquinas concretas, proveedores de IA configurables desde la web con política de privacidad, instalador portable e intervención humana mínima. Detalle en §7. Sustituye la ubicación de DO-04 y las instrucciones anteriores que fijaban VM105 como ubicación definitiva | 19-12-2026 | Aprobada |
| DO-14 | **Hardware fijo y optimización obligatoria.** No se contemplan cambios ni ampliaciones de hardware: ni GPU, ni memoria, ni CPU, ni máquinas virtuales nuevas. VM110 se queda en 6 vCPU, 8 GB de RAM y 80 GB de disco, e ia-server con sus recursos actuales. El rendimiento se resuelve optimizando el motor. **El OCR es obligatorio y está autorizado desde el principio**: el PDF con texto, escaneado o mixto y las imágenes con texto nunca se declaran «no aplicables» por falta de preparación del entorno. Solo se aplaza la interpretación semántica de imágenes y dibujos que requiera un modelo de visión. Detalle en §8 | 20-12-2026 | Aprobada |
| DO-15 | **Contrato común 1.2.0 (MINOR)**: una única modificación que corrige la clave lógica de afirmación (v2: ámbito, valor canónico, unidad, vigencia explícita, atribución con postura y calificadores; sin visibilidad), amplía la temporalidad a cinco dimensiones independientes (tiempo del mundo, vigencia, sesión de origen, revelación por destinatario y registro), añade ámbitos opcionales de organización, separa la visibilidad del conocimiento de la privacidad documental y modela revelaciones y concesiones por destinatario. El motor transporta y propone; solo el escritor de B concede, por revelación autorizada o por la regla determinista de sesión compartida (solo propuesta hasta que la detección de comunicación inequívoca tenga precisión medida ≥ 98 %). Decisiones D1-D5 resueltas por el organizador conforme a la orden, con las objeciones de A y B incorporadas. Diseño: [`PROPUESTA_CONTRATO_1_2.md`](PROPUESTA_CONTRATO_1_2.md) | 20-12-2026 (orden del propietario) | Aprobada y materializada: #334, merge commit `feeee62` (23-12-2026) |
| DO-16 | **Validación con el modelo real en espera y desarrollo en paralelo.** Sin Qwen, Stanza ni OCR pesado hasta que infraestructura confirme condiciones adecuadas. Mientras tanto se termina lo que no necesita inferencia: evidencias, calificadores, identidad y relaciones (A); formularios escaneados, relectura de OCR y protección de recursos (B); proveedores externos conforme a la arquitectura; y la parte de los bloques posteriores que no depende de B02.4. `er9` queda congelado como referencia de la próxima medición. No cierra B02.4 ni H1 y no reduce criterios. **Interpretación del organizador:** «preparar» B06 y B07 incluye desarrollar y probar su código en ramas, sin desplegarlo ni dar los bloques por iniciados formalmente | 23-12-2026 (orden del propietario) | Aprobada |

Casillas de v1 §10: alcance, sustitución del núcleo, umbrales, H1 con 8 vCPU y Qwen, instalación en VM105, sin infraestructura externa y reparto A/B, **aprobadas** con DO-01 a DO-09. La casilla de instalación en VM105 rige hasta el 19-12-2026; desde DO-13, la instalación definitiva es en VM110.

## 2. Decisiones del organizador en B00 (aprobadas con DO-07)

| ID | Decisión | Justificación | Estado |
|---|---|---|---|
| DT-01 | Se archiva **`abea27e`** (PR #319) y no `main` | `main` (`53fb5ec`) no contenía los 41 commits de #319; `abea27e` es la base declarada en v1 y lo instalado en VM105 | Aprobada |
| DT-02 | El archivo se hace con `git mv` en un commit de solo renombrados, y la PR se fusiona **con merge commit** | Conserva el historial completo y `git log --follow`; el squash lo cortaría | Aprobada |
| DT-03 | Etiqueta `v3-archivada` y 30 etiquetas `archivo-v3/<rama>` para las ramas con trabajo no contenido | Ningún trabajo se pierde aunque una rama se borre; no se borra ninguna. `legacy/v3` no puede ser nombre de etiqueta porque `legacy/` ya es prefijo de 80 etiquetas de V1/V2 | Aprobada |
| DT-04 | `legacy/v3/` es de solo lectura; reutilizar es **copiar** citando el origen | El archivo sigue siendo fiel a `v3-archivada` | Aprobada |
| DT-05 | #320 se incorpora fusionando su commit `8e63ee9`, sin reescribir el documento | Un solo texto del documento de origen, con su autoría; GitHub dará #320 por integrada | Aprobada |
| DT-06 | CI nuevo en cinco grupos con detección por rutas y un único check obligatorio, `Control obligatorio` | Encargo §12; ver `PLAN_DE_CI.md` | Aprobada |
| DT-07 | Estructura del producto: `contracts/`, `engine/`, `integration/`, `web/`, `deploy/` y `evaluation/` | Fronteras de equipo visibles y CI por grupos; ver DP-03 | Aprobada |
| DT-08 | Ni documentos de terceros, ni corpus, ni gold reservado en el repositorio; solo manifiestos y hashes | Repositorio público, derechos de autor e independencia de la evaluación (v1 §9) | Aprobada |
| DT-09 | `LICENSE` provisional: «todos los derechos reservados» | Refleja la situación legal actual sin elegir por el propietario; ver DP-01 | Aprobada |

## 3. Decisiones del organizador en B01 (aprobadas con DO-11)

| ID | Decisión | Justificación | Estado |
|---|---|---|---|
| DT-10 | El contrato ejecutable vive en `contracts/s9k_contrato/` (Pydantic v2). La **autoridad** son sus DTO más `validar_lote`. Los JSON Schema de `contracts/esquemas/v1/` se **generan** desde él, el CI comprueba la sincronía y son **solo estructurales**: no expresan las reglas entre campos | Una sola fuente de nombres de campo y de reglas: los dos equipos importan el mismo paquete. Pydantic y jsonschema ya eran dependencias de la V3 | Aprobada |
| DT-11 | Versionado semántico del contrato (`1.0.0`). MAJOR: cambio incompatible; MINOR: campo opcional, valor o código de error nuevo; PATCH: aclaración. Los objetos de intercambio (`SourceChunk`, `KnowledgeBatch`, `JobProgress`, `PublicationReceipt` y `Correction`) llevan `schema_version` y se rechaza un MAJOR distinto. Como los DTO prohíben campos desconocidos, un MINOR obliga a que productor y consumidor actualicen el paquete a la vez (es uno solo, en `main`) | Evita roturas silenciosas entre equipos | Aprobada |
| DT-12 | **Un único escritor canónico (B)**, que publica solo lo que cumple `es_publicable`: sustentado y aceptado automáticamente o confirmado por una persona. Lo sustentado sin aceptar queda en revisión pendiente. Si el motor usa Graphiti, su grafo es **memoria interna de candidatos del motor**, nunca conocimiento publicado. El grafo canónico usa etiquetas con prefijo `S9K` y no reutiliza las de Graphiti (`Entity`, `Episodic`, `Community`, `Saga`, `RELATES_TO`, `MENTIONS`…). El motor entrega siempre un `KnowledgeBatch` | Graphiti tiene esquema propio y muta su grafo (invalida, fusiona, resume). Dos escritores canónicos o candidatos visibles como hechos violarían v1 §5.7 | Aprobada |
| DT-13 | La arquitectura del motor es la de DO-12. Graphiti **no se incorpora**; [`VIABILIDAD_GRAPHITI.md`](VIABILIDAD_GRAPHITI.md) queda como antecedente. Ningún requisito del producto se modifica para acomodar una tecnología | Orden de aprobación de B01 §12 y decisión DO-12 | Aprobada (modificada por DO-12) |
| DT-14 | Identificadores deterministas `<prefijo>:<bóveda>:<hash>` calculados por código. La bóveda va dentro del id: una referencia ajena es detectable sin consultas | Aislamiento verificable (REQ-08) e idempotencia | Aprobada |
| DT-15 | Clases de privacidad `publico`, `privado` y `reservado`. `reservado` nunca va a un proveedor externo; `privado` solo si el proveedor lo permite expresamente. Una única función (`puede_enviar`) decide | B01 §11 | Aprobada |
| DT-16 | El material de evaluación de diciembre se reutiliza **solo tras revisión humana**, como calibración o control, **nunca como reservado**: el reservado es solo material nuevo ([`PLAN_DE_PRUEBAS.md`](PLAN_DE_PRUEBAS.md) §3.2). Ningún gold anotado por IA se usa sin revisar y ningún gold se versiona | La auditoría de B01 muestra que los 7 gold los anotó un modelo sin revisión humana, y todo ese material ya está expuesto | Aprobada |

## 4. Decisiones del propietario ya resueltas

| ID | Asunto | Resolución (19-12-2026) |
|---|---|---|
| DP-01 | Licencia | Mantener provisionalmente «todos los derechos reservados», respetando licencias y atribuciones de terceros. No adoptar una licencia abierta sin autorización |
| DP-02 | Nombres de las ramas de equipo | `equipo-a/motor` y `equipo-b/integracion` |
| DP-03 | Ubicación del motor | `engine/` |
| DP-04 | Criterios de aceptación | Ratificados y congelados (DO-08) |
| DP-05 | Ramas locales no publicadas | Se dejan intactas; no se revisan salvo necesidad concreta |
| DP-06 | PR obsoletos | Cerrados tras comprobar que su trabajo está archivado: #146, #149, #156, #188, #190, #191, #201, #202, #209 y #299, cada uno con la etiqueta `archivo-v3/<rama>` correspondiente |
| DP-07 | Historial de Git | Sin reescrituras destructivas; el CI impide nuevas publicaciones de topología |
| DP-08 | Checks obligatorios | Sustituidos por `Control obligatorio`, manteniendo PR obligatoria, conversaciones resueltas, rama actualizada, sin force-push ni borrado y aplicable también a administradores (`PLAN_DE_CI.md` §4) |
| DP-09 | Cuenta temporal de validación en VM105 | Se retira cuando corresponda (B08), sin modificar ahora VM105. *Desde DO-13, con los demás restos exclusivos de S9-Knowledge en VM105, tras verificar su sustitución en VM110 (B10)* |
| DP-10 | Custodia del material de diciembre | Se entrega a B como punto de partida, fuera del repositorio |

## 5. Decisiones del propietario resueltas con la aprobación de B01 (19-12-2026)

| ID | Asunto | Resolución |
|---|---|---|
| DP-11 | Modelo de embeddings | Autorizado `qwen3-embedding:0.6b` por Ollama **solo si la arquitectura lo necesita**. *(Desde SD-05 y DO-13, el único modelo de embeddings inicial es `intfloat/multilingual-e5-small`, en proceso con Sentence Transformers.)* Qwen 2.5 7B sigue siendo el generativo. Se registran versión, hash, dimensión, memoria y rendimiento, y si provoca recargas del generativo. Ningún otro modelo; sin cambios de CPU, RAM ni configuración del servidor de IA. Los embeddings no son requisito si la arquitectura no los necesita |
| DP-12 | Almacenamiento interno durante la selección | Almacenamiento aislado de desarrollo, con prioridad para backends embebidos, de bajo consumo, sin servicios permanentes y con interfaces oficiales. Sin actualizar Python globalmente y **nunca el Neo4j de producción de VM105**. Un servicio temporal adicional requiere autorización. En la arquitectura definitiva se admite estado interno de candidatos justificado, pero no varios grafos canónicos; el escritor único es de B |
| DP-13 | Revisión del gold | Segunda anotación independiente con otro modelo o agente, y adjudicación humana de las discrepancias relevantes y de una muestra representativa. Se reutiliza lo válido y solo se corrigen errores demostrados. Sin revisión manual masiva por el propietario. Una discrepancia relevante sin persona independiente que la resuelva queda **pendiente**; una segunda anotación automática nunca se presenta como revisión humana |
| DP-14 | Material nuevo y reservado | B localiza material de fuentes libres o debidamente autorizadas para los cuatro ámbitos y todas las modalidades, con prioridad para manuales, módulos y documentación oficial de rol disponibles legalmente. La documentación comercial se pide al propietario solo si es imprescindible. Reservado nuevo y desconocido para A. Nada de terceros ni gold en el repositorio; se registran fuentes, licencias y hashes |
| DP-15 | Acceso de A al modelo real | API de Ollama desde su entorno de desarrollo: Qwen 2.5 7B, 8 vCPU, una petición simultánea, **60 min acumulados de inferencia para todo B02** (compartidos entre las comprobaciones de B02.2 y la comprobación mínima de B02.4), fuera de la franja de copias, coordinado con B, con registro de llamadas, tokens, tiempos, errores, recursos, carga en frío y tiempo total. Sin modelos generativos externos. H1 conserva su presupuesto propio de 2 h |
| DP-16 | Juez del comparador | Otro modelo o agente independiente, priorizando herramientas ya disponibles, solo con material público y justificando cada juicio con el documento. Lo dudoso que afecte a la aceptación va a adjudicación humana independiente. Nada privado, reservado, secreto, credenciales ni infraestructura a proveedores externos. Se combinan comprobaciones deterministas, equivalencia semántica y verificación de evidencias |

## 6. Solicitudes de dependencia (AGENTS.md §2)

| ID | Dependencia | Para qué | Estado |
|---|---|---|---|
| SD-01 | `pydantic>=2.7,<3` y, solo para pruebas, `jsonschema` y `pytest` en `contracts/` | Contrato ejecutable (DT-10). Ya eran dependencias de la V3 | Aprobada |
| SD-02 | `graphiti-core==1.0.1` y sus dependencias (incluidas `openai` y `posthog`, que se instalan aunque no se usen), en un entorno virtual de `engine/` | Prueba de viabilidad de B02 (DO-03, DT-13). Con telemetría desactivada y sin clientes externos | Retirada: Graphiti no se incorpora (DO-12) |
| SD-03 | Dependencias imprescindibles de las tecnologías finalistas, en entornos virtuales aislados de desarrollo | Comprobaciones de B02.2, previa verificación de compatibilidad y licencia; versiones fijadas, telemetría desactivada, sin clientes externos por defecto ni descargas automáticas de modelos. No entran en el producto hasta aprobar B02.3; los entornos experimentales se eliminan después | Aprobada |
| SD-04 | Stanza, LangExtract, Sentence Transformers, PyTorch (CPU), Transformers y sus dependencias, en las versiones estables compatibles que fije el lock de B02.4 | Motor de DO-12. Versiones fijadas, lock reproducible, telemetría y código remoto desactivados, sin descargas automáticas | Aprobada por DO-12; el lock concreto lo revisa el organizador |
| SD-05 | Modelos nuevos imprescindibles: paquetes de Stanza para castellano, francés e inglés (recursos 1.15.0; procesadores `tokenize`, `mwt`, `pos`, `lemma`, `depparse`, `ner` y `coref`); `intfloat/multilingual-e5-small` (MIT), único modelo de embeddings inicial; y `FacebookAI/xlm-roberta-large` (MIT, revisión fijada), que necesita la correferencia de Stanza | Una única solicitud con versión, licencia, tamaño, recursos y finalidad (orden del 19-12-2026 §7) | **Aprobada** (19-12-2026). Sin descargas en ejecución: los modelos se instalan una vez, con hash, en la máquina del proyecto (DO-13) |
| SD-06 | Excepción **temporal de desarrollo** en pip-audit (grupo 5) para PYSEC-2026-4403, PYSEC-2026-4404, PYSEC-2026-4405 y PYSEC-2026-4406, que afectan a `orjson` 3.13.0, la última versión publicada, sin corrección disponible | `orjson` solo lo declara como dependencia `stanza`. Lo importan dos componentes: (1) stanza, solo para guardar y leer el diccionario del lematizador dentro de sus recursos oficiales de modelo (`models/lemma/trainer.py` y `utils/lemma/convert_lemma_dict.py`), nunca sobre documentos, usuarios, la API ni respuestas de proveedores; (2) el perfilador de PyTorch (`torch/profiler/_cuspy/trace.py`), herramienta opcional de perfilado que S9-Knowledge no usa en ejecución. Registro: [`.github/excepciones-vulnerabilidades.txt`](../.github/excepciones-vulnerabilidades.txt); el control la muestra como aviso en cada ejecución y falla pasada la fecha de revisión, **2027-01-31**. Condición de retirada: una versión de `orjson` corregida y compatible, o que stanza deje de requerirlo | **Aprobada solo para desarrollo** (19-12-2026). **No autoriza el despliegue definitivo:** antes de B08 se resuelve o se pide decisión expresa del propietario |

**Lock común de B02.4** (revisado por el organizador): `torch` 2.15.0+cpu (2.16 rechaza los recursos de stanza), `stanza` 1.15.1, `langextract` 1.7.2, `sentence-transformers` 6.3.0 y `pypdf` 7.2.0 (antes 6.21.4; se subió el 23-12-2026 por CVE-2026-150312, agotamiento de memoria con un PDF manipulado).

**Dependencia del sistema:** `pdftotext` (paquete `poppler-utils`), además de Tesseract. La lectura normal de un PDF con texto lo usa. Sin él, el texto extraído cambia y puede juntar cifras, así que el instalador (B08) debe exigirlo.

**Dependencias GPL transitivas de stanza.** `udtools` (GPL-2.0 o posterior) y `udapi` (GPL-3.0 o posterior) llegan con stanza y solo sirven a sus utilidades de evaluación. Se mantienen **provisionalmente para uso interno** (decisión del propietario, 19-12-2026). No cambian la licencia del proyecto (DP-01). Obligación real que afectaría a una futura distribución: si se distribuyera el producto con esas dependencias incluidas, habría que entregar sus licencias y su código fuente (o una oferta de él) y respetar sus condiciones sobre las obras derivadas; antes de cualquier distribución se revisa si pueden excluirse. El uso interno, sin distribución, no genera esas obligaciones.

## 7. Reorganización de la infraestructura (DO-13, orden del propietario del 19-12-2026)

Rige desde el 19-12-2026 y sustituye las instrucciones anteriores que fijaban VM105 como ubicación definitiva.

1. **VM110, renombrada «S9-Knowledge»** (6 vCPU, 8 GB de RAM, 80 GB de disco), es **la única máquina del proyecto**: backend, API, frontend, administración web, Neo4j y sus datos, worker, cola, procesamiento documental, PDF y OCR, Stanza y sus modelos (incluida la correferencia con XLM-RoBERTa Large), Sentence Transformers con `multilingual-e5-small`, LangExtract, resolución de identidades, extracción, verificación, consolidación, rclone y el montaje de Nextcloud (solo lectura, usuario de servicio, sin `--allow-other`), entornos de desarrollo y pruebas, corpus y evaluación, repositorios de trabajo de los equipos e instalación definitiva.
2. **Lo que no se traslada:**
   - **Ollama** permanece en ia-server (VM102) como servidor de IA compartido; S9-Knowledge lo usa por su API. No se traslada ni se duplica Qwen.
   - **Nextcloud** permanece en NextS9, sin cambios; solo se traslada su cliente (rclone).
   - **VM104** sigue de proxy; el destino de S9-Knowledge cambia a VM110 solo cuando la instalación esté verificada, no antes.
   - **VM105** deja de alojar S9-Knowledge y conserva sus servicios compartidos. Los restos exclusivos de S9-Knowledge se retiran tras verificar su sustitución (B10). Hasta entonces, la instalación actual sigue activa sin cambios.
3. **Independencia de la infraestructura.** S9-Knowledge no depende de un NextS9 ni de un ia-server concretos:
   - la conexión a Nextcloud y los proveedores de IA (Ollama, OpenAI, Anthropic, Gemini, NVIDIA y compatibles con OpenAI) se configuran desde la web;
   - la identidad de bóvedas y documentos no depende de IP, host, dominio, URL ni ruta de montaje.
4. **Política de privacidad de proveedores:** el material `reservado` nunca va a un proveedor externo; el `privado`, solo con autorización expresa; el `publico`, a los proveedores externos habilitados. **Sin fallback automático** a proveedores externos. Concreta DT-15.
5. **Embeddings:** `multilingual-e5-small` es el único modelo de embeddings inicial (SD-05).
6. **Instalador:** funciona en cualquier Linux compatible, sin depender del VMID 110.
7. **Bloques:** B08 = instalación definitiva en VM110; B09 = H2 solo sobre VM110; B10 = retirada final de los componentes anteriores. **La preparación de VM110 está autorizada ahora** y no adelanta el despliegue definitivo.
8. **Intervención humana mínima.**
   - **Producto:** publicación automática de lo sustentado; revisión humana solo de ambigüedades, conflictos y fusiones dudosas.
   - **Evaluación:** se automatiza y la revisión humana se concentra en los casos ambiguos y en la muestra que exige el protocolo (`PLAN_DE_PRUEBAS.md`). Una evaluación automática nunca se presenta como humana.
9. **Sin cambios:** los criterios de aceptación, el contrato y los umbrales.

## 8. Hardware fijo, optimización y OCR (DO-14, orden del propietario del 20-12-2026)

- **Infraestructura cerrada.** No se comprará GPU, no se ampliará la memoria, no se aumentarán las CPU y no se crearán máquinas virtuales. Ninguna entrega propondrá cambios de hardware como solución.
- **Antes de atribuir un problema de rendimiento al hardware** se analizan, con cifras: el número de llamadas al modelo, el tamaño de los prompts, los tokens generados, la repetición de contexto, las verificaciones redundantes, la fragmentación documental, el aprovechamiento del análisis de Stanza y de Sentence Transformers, la reutilización de resultados intermedios y el procesamiento incremental.
- **Stanza y Sentence Transformers deben reducir el trabajo del modelo generativo**, no sumarse a él. Optimizar no autoriza a sacrificar calidad, recobrado ni funcionalidades.
- **OCR:** Tesseract está instalado en VM110 y es parte del producto. Deben funcionar el PDF con texto, el escaneado y el mixto, y las imágenes con texto, conservando página, posición y procedencia, y llevando el texto al motor de conocimiento. Se reutilizan los componentes de OCR aprovechables de la V3 y se completa el gold correspondiente. El OCR (texto) no se confunde con la interpretación visual mediante un modelo generativo, que es lo único aplazado.
- **Evaluación:** los criterios no cambian. Ningún requisito obligatorio se declara «no aplicable» por falta de preparación del entorno. Las mediciones históricas de la V3 se recuperan distinguiendo las directamente comparables de las que requieren una medición nueva.
