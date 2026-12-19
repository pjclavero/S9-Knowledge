# AGENTS.md — instrucciones obligatorias

Se aplican a **todo agente y toda persona** que trabaje en este repositorio: organizador, Equipo A, Equipo B, revisores y herramientas automáticas. Ante cualquier conflicto con otras instrucciones del repositorio, prevalecen estas, salvo una decisión del propietario registrada en [`docs/DECISIONES_TECNICAS.md`](docs/DECISIONES_TECNICAS.md).

## 1. Antes de empezar cualquier tarea

1. Lee [`docs/CONTRATO.md`](docs/CONTRATO.md) y, del documento de origen [`docs/S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md`](docs/S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md), las secciones que cite tu tarea.
2. Localiza tu bloque en [`docs/PLAN_DE_BLOQUES.md`](docs/PLAN_DE_BLOQUES.md). Si tu tarea no pertenece al bloque en curso, o el bloque no está autorizado, **no empieces**.
3. Comprueba en [`docs/RESPONSABILIDADES.md`](docs/RESPONSABILIDADES.md) que los archivos que vas a tocar son de tu equipo.
4. Registra al empezar el repositorio, la rama y el `HEAD` exacto sobre el que trabajas.

## 2. Solicitar autorización ante cualquier desviación

Detente y pide autorización (al organizador, y este al propietario) **antes** de:

- cambiar un requisito, un criterio de aceptación, un umbral, el contrato o el alcance;
- añadir una dependencia, una biblioteca, un modelo de IA, un servicio o una plataforma;
- tocar archivos de otro equipo o del contrato compartido sin ser su responsable;
- trabajar fuera del bloque autorizado o adelantar trabajo de un bloque posterior;
- desarrollar una solución alternativa a un componente que ya tiene responsable;
- cualquier acción sobre infraestructura (sección 4).

La solicitud indica: motivo, alternativas, coste, riesgo y archivos afectados (`CONTRATO.md` §4). Sin acuerdo explícito, no se ejecuta.

## 3. Reglas de trabajo

- **Un producto, un motor, un contrato y una arquitectura.** No se desarrollan dos soluciones para el mismo componente.
- **Motor genérico.** Nada de perfiles, glosarios, reglas, prompts ni vocabulario específicos de un juego, obra, editorial o género. Los libros de prueba son ejemplos.
- **Castellano.** Etiquetas, tipos, relaciones y textos visibles en castellano. Los nombres propios y las citas originales se conservan.
- **Evidencia.** Ningún hecho se publica sin fuente y anclaje localizable. Nada inventado se acepta.
- **Medir, no declarar.** CI verde, JSON válido, número de nodos o una web accesible **no** prueban que el producto funcione. La calidad se mide en H1 y H2 por el Equipo B ([`docs/CRITERIOS_DE_ACEPTACION.md`](docs/CRITERIOS_DE_ACEPTACION.md)).
- **Nadie certifica su propio trabajo.** A no evalúa su motor; B no corrige el motor para ocultar fallos: devuelve el defecto a A.
- **El material de evaluación reservado no se consulta** ni se usa para ajustar el motor.
- **Pruebas útiles y pocas.** No crear pruebas que solo reproducen hipótesis del implementador ni baterías redundantes. No simular comprobaciones verdes.
- **No reabrir decisiones aprobadas** ni repetir auditorías generales. Ante un defecto: se corrige y se repiten solo las pruebas afectadas.
- **`legacy/v3/` es de solo lectura.** Para reutilizar algo se copia a su nueva ubicación, citando el origen (`legacy/v3/<ruta>@v3-archivada`), dentro del bloque autorizado.
- **Git.** Una rama por equipo y bloque (ver `PLAN_DE_BLOQUES.md` §3). Nunca force-push, reescribir historia, borrar ramas con trabajo no archivado ni fusionar a `main` sin revisión y check «Control obligatorio» verde. Los PR que integran historia se fusionan con merge commit.

## 4. Infraestructura y datos: prohibido sin autorización expresa

- No crear máquinas virtuales ni cambiar CPU, memoria o disco.
- No modificar el router, VM104, Nextcloud, Neo4j, ia-server ni servicios ajenos al proyecto.
- No desplegar, instalar dependencias en servidores ni modificar la instalación de VM105 fuera del bloque que lo autorice (B08).
- No crear copias de seguridad automáticas, cron, timers ni servicios de backup del proyecto.
- No borrar datos, documentos ni bóvedas.
- No enviar datos, documentos ni telemetría a servicios externos; IA solo local salvo autorización.
- **Nunca** versionar credenciales, secretos, `.env`, documentos de terceros, corpus, gold reservado, IPs internas ni nombres de red interna: el repositorio es **público**. El CI lo comprueba.
- Los secretos no se pasan en la línea de órdenes ni se vuelcan en registros o informes.

## 5. Entregar

Cada entrega (PR) incluye: bloque, requisitos que cubre (IDs de `CONTRATO.md`), archivos tocados, pruebas ejecutadas con su resultado real, desviaciones y decisiones pendientes. Se actualiza [`docs/ESTADO_DEL_PROYECTO.md`](docs/ESTADO_DEL_PROYECTO.md) solo con hechos verificados.
