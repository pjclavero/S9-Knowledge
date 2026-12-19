# Estado del proyecto

Solo hechos verificados, con fecha. Lo mantiene el organizador. Última actualización: **2026-12-19**.

## 1. Bloque en curso

| Bloque | Estado | PR | Revisión |
|---|---|---|---|
| B00 — Archivo, documentación y CI | **Aprobado** (DO-07) | #321, merge commit `9cf0e98` | Independiente: 19 hallazgos, corregidos |
| B01 — Contrato técnico común | **Aprobado** (DO-11) | #323, merge commit `ddc60b6` | Independiente única: 25 hallazgos, corregidos |
| B02.1-B02.3 — Selección de la arquitectura | **Cerrado** por decisión del propietario (DO-12): Stanza + LangExtract + Sentence Transformers. La propuesta anterior de A (#327) se conserva como antecedente en `SELECCION_MOTOR.md` | #327 (antecedente), #328 (especificación) | Independiente única de #327: conforme con observaciones, 12 hallazgos corregidos |
| B02.4 — Implementación del motor integrado | **En curso** (A y B en paralelo) | Ramas `equipo-a/motor` y `equipo-b/integracion`; #325 (corpus de B) | — |
| B03-B10 | No iniciados | — | — |

## 2. Repositorio (verificado el 19-12-2026)

- `main`: B00 integrado en `9cf0e98`, B01 en `ddc60b6`, la organización de B02 en `dfd8298`, la corrección del CI para Markdown (#326) en `ef4ffe8` y la especificación del motor integrado (#328) en `c57282b` (merge commits). Contiene `abea27e` (#319) y `8e63ee9` (#320). El CI de `main` está en verde. El commit de partida de las ramas de los equipos se registra al crearlas (ver más abajo).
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

## 5. Bloqueo del servidor de IA (diagnóstico del 19-12-2026, solo lectura)

`qwen2.5:7b` no termina de cargar. Cuatro intentos fallidos:
- dos del Equipo A, de 900 s cada uno, con unos 1,5 GB cargados de 4,7 GB;
- dos del organizador con el anfitrión en reposo: 302 s, terminado sin respuesta, y 400 s, cortado.

**Datos medidos:**
- El disco virtual del servidor de IA tarda de media **unos 60 ms por lectura**. Desde el arranque, 107,2 millones de ms de lectura en 1,8 millones de operaciones (`/proc/diskstats`).
- La lectura directa secuencial de bloques grandes alcanza unos 32 MB/s. La carga del modelo avanzó a 1-2 MB/s.
- Con el anfitrión en reposo, la presión de E/S está en torno al 13 % (`/proc/pressure/io`), mientras la de memoria es casi nula (0,02 %).
- Memoria: 8,7 GiB en total y unos 7 GiB disponibles. *Swap* usada: 0,4 GiB de 7,6 GiB.
- El servicio Ollama 0.31.1 lleva activo 14 días sin reinicios ni límites de memoria. Solo está configurado `OLLAMA_HOST`: ni tiempo de carga, ni contexto, ni permanencia del modelo.
- Los pesos no se pueden leer desde la cuenta de desarrollo, así que su integridad no está comprobada. El digest del manifiesto coincide con el de la línea base.

**Causa probable** (no confirmada desde dentro del servidor):
- La carga lee los pesos con operaciones pequeñas sobre un disco con mucha latencia. Al no estar ya en la caché de páginas, no termina en el plazo de carga que Ollama aplica por defecto, de 5 min (sin verificar en su registro).
- El desarrollo de los equipos se ejecuta en el **mismo anfitrión** (agentes, entornos virtuales, clones, descargas). Eso desaloja los pesos de la caché y compite por el disco, y además choca con v1 §3.4 («sin ejecución de código en ia02: solo consumir la API del modelo autorizada»).

**Intervención que se propone al propietario** (requiere autorización, no se ha hecho nada):
1. Que el responsable de infraestructura revise el almacenamiento del disco virtual del servidor de IA en el hipervisor y el registro de Ollama.
2. Precargar el modelo una vez con una lectura secuencial y mantenerlo residente durante las campañas (`keep_alive`).
3. Decidir dónde se ejecuta el desarrollo y las pruebas pesadas de los equipos (PyTorch, Stanza y embeddings), para que no compitan con el modelo en ese anfitrión.

## 6. Próximo paso

B02.4: implementación del motor integrado por A y B según [`IMPLEMENTACION_MOTOR_INTEGRADO.md`](IMPLEMENTACION_MOTOR_INTEGRADO.md) §11, pasos 1-3. La comprobación funcional conjunta con el modelo real depende de dos autorizaciones: los modelos nuevos (SD-05) y el desbloqueo del servidor de IA.
