# Estado del proyecto

Solo hechos verificados, con fecha. Lo mantiene el organizador. Última actualización: **2026-12-28**.

## 1. Bloque en curso

| Bloque | Estado | PR | Revisión |
|---|---|---|---|
| B00 — Archivo, documentación y CI | **Aprobado** (DO-07) | #321, merge commit `9cf0e98` | Independiente: 19 hallazgos, corregidos |
| B01 — Contrato técnico común | **Aprobado** (DO-11) | #323, merge commit `ddc60b6` | Independiente única: 25 hallazgos, corregidos |
| B02.1-B02.3 — Selección de la arquitectura | **Cerrado** por decisión del propietario (DO-12): Stanza + LangExtract + Sentence Transformers. La propuesta anterior de A (#327) se conserva como antecedente en `SELECCION_MOTOR.md` | #327 (antecedente), #328 (especificación) | Independiente única de #327: conforme con observaciones, 12 hallazgos corregidos |
| B02.4 — Implementación del motor integrado | **En curso, no superado.** Código adaptado al contrato 1.2.0; falta la validación medida con el modelo real (§5.0.1) | Contrato 1.2.0 **integrado** en `main`: #334, merge commit `feeee62` (incluye la propuesta #333). Borradores: #331 (motor) y #325 (integración) | Contrato: independiente, apto. Motor e integración: pendiente |
| Preparación de VM110 (DO-13) | **Autorizada y realizada en lo descrito en §4.1**; no adelanta B08 | — | — |
| B06 y B07 — parte independiente de B02.4 | **Desarrollo en ramas** (DO-16 y DO-17). Escritor de Neo4j unido a la rama de integración (#337, `3d60573`), sin integrar en `main`; faltan correcciones de la última revisión. Web: datos, órdenes y pantallas en la rama de integración. Instalados en VM110 el 28-12-2026 por orden del propietario (§5.0), sin cerrar ningún bloque; H1 sigue siendo obligatorio | — | — |
| B03-B05 y B08-B10 | No iniciados | — | — |

## 2. Repositorio (verificado el 19-12-2026)

- `main`: B00 integrado en `9cf0e98`, B01 en `ddc60b6`, la organización de B02 en `dfd8298`, la corrección del CI para Markdown (#326) en `ef4ffe8` la especificación del motor integrado (#328) en `c57282b`, el cierre de B02.3 con la arquitectura integrada (#329) en `8e284ae` y el contrato 1.1.0 de B02.4 (#330) en `eee0f85` (merge commits). Contiene `abea27e` (#319) y `8e63ee9` (#320). El CI de `main` está en verde. El commit de partida de las ramas de los equipos se registra al crearlas (ver más abajo).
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

**Antecedente (hasta el 19-12-2026). Ni B00 ni B01 han modificado infraestructura alguna.** No se han tocado VMs, VM105, VM104, Nextcloud, Neo4j, el servidor de IA ni el router. No se han instalado dependencias en servidores, ni descargado modelos, ni creado backups.

B01 solo ha hecho lecturas:

- consulta de inventario a la API de Ollama (`/api/version` y `/api/tags`);
- comprobación de los hashes del material de diciembre, que sigue fuera del repositorio.

Sigue pendiente retirar los restos de la validación de diciembre en VM105; desde DO-13 se hace en B10, junto con los demás restos exclusivos de S9-Knowledge, tras verificar su sustitución (DP-09).

### 4.1 Reorganización: VM110 como máquina del proyecto (DO-13, verificado el 19-12-2026)

Preparación autorizada por el propietario el 19-12-2026. No es la instalación definitiva (B08).

- **Máquina:** VM110, renombrada «S9-Knowledge», encendida; 6 vCPU, 8 GB de RAM y 80 GB de disco; Debian 13 con Python 3.13.5.
- **Arranque:** reparado copiando el disco EFI desde un almacenamiento deshabilitado; los originales se conservan sin uso. El snapshot `base-limpia` **no** se restauró: solo existe en los discos antiguos, y el disco actual es esa base más restos inocuos del laboratorio.
- **Usuarios:** un usuario de servicio y usuarios separados por equipo.
- **Directorios:** la estructura del instalador V3 (`/opt/s9-knowledge`, `/etc/s9-knowledge`, `/var/lib/s9-knowledge`, `/var/log/s9-knowledge` y `/var/cache/s9-knowledge`), más un directorio de modelos compartidos y un entorno virtual común idéntico al lock.
- **Modelos (SD-05):** trasladados con los hashes verificados (65 archivos); XLM-RoBERTa Large descargado. Stanza con correferencia funciona **sin red**, con un pico de unos 4,3 GB de memoria residente.
- **Nextcloud:** montado en VM110 con el usuario de servicio, en solo lectura y sin `--allow-other`; 9 bóvedas visibles; el montaje sobrevive al reinicio.
- **IA:** la API de Ollama de ia-server es accesible desde VM110.
- **Producción:** la instalación de VM105 sigue activa y sin cambios hasta su sustitución.
- **ia-server:** la caché duplicada de modelos se eliminó tras verificar la copia en VM110.
- **Pendientes de B06-B08:** el manual de administración y el instalador nuevo todavía no existen en el árbol activo. El instalador debe funcionar en cualquier Linux compatible, sin depender del VMID.

## 5. Bloqueo del servidor de IA

### 5.0 Instalación real en la máquina del proyecto (28-12-2026)

Por orden del propietario del 28-12-2026, el producto se instala en su infraestructura definitiva antes de H1. **No declara superados B02.4, H1, B06 ni B07**, y los criterios de aceptación no cambian.

- **Instalado con el instalador oficial** (`deploy/instalar.sh`): ingesta y web nuevas en VM110, con la misma configuración, inventario, cola y Neo4j. La comprobación del propio instalador pasa entera. Los servicios de la versión anterior están parados y deshabilitados, sin borrar.
- **Esquema de Neo4j** creado por el producto; el grafo de la versión anterior no se ha tocado.
- **Detección automática sobre las bóvedas reales:** 34 documentos dados de alta y encolados en 9 bóvedas.
- **Primer defecto que solo salió con el montaje real:** los inodos de 64 bits sin signo detenían la ingesta en la primera alta. Corregido, con prueba.
- **Todavía no se ha procesado ningún documento:** la guarda del anfitrión deniega el uso del modelo. No hay calidad ni rendimiento medidos.
- **Integrado en la rama de integración:** #374 y #377, con el «Control obligatorio» en verde y revisión independiente.
- **Defecto conocido:** si un documento secreto por su fuente se baja a «partida», se revela una cita y después se sube a «director», quien la tenía revelada la sigue leyendo hasta que se le revoque.

### 5.0.1 Validación real de B02.4: cancelada (23-12-2026)

- La validación de calidad y la de reanudación **no se han hecho**. No hay precisión, recobrado ni rendimiento medidos, ni una estimación fundamentada para H1.
- Durante la preparación (análisis con Stanza, sin Qwen), otro servicio del mismo anfitrión quedó sin comunicación unos 40 s como máximo. El vigilante cortó, el análisis se abortó y no se cargó Qwen ni se consumió inferencia. El servicio afectado se recuperó.
- **Medido:** el disco que contiene la *swap* del anfitrión pasó del 2-4 % al 86-96 % de ocupación, con lecturas de unos 4 KB, mientras había unos 8 GB de memoria disponible.
- **Deducido, no demostrado:** que esas lecturas recuperaran memoria de la máquina del proyecto.
- El uso de modelos queda en espera (DO-16) hasta que infraestructura confirme condiciones adecuadas y el propietario autorice una nueva carga.

**Situación por capacidad:**

| Capacidad | Implementado | Probado con simulación | Probado con el modelo real |
|---|---|---|---|
| Contrato 1.2.0 (clave lógica v2, tiempo, ámbitos, visibilidad, revelaciones) | Sí; revisión independiente: apto | Sí: 284 pruebas | No aplica |
| Motor adaptado al contrato | Sí | Sí: 151 pruebas | Instrucciones actuales (`er9`): **no**. Con las anteriores, 3 documentos cortos |
| Ejecución con una única carga del modelo y parada definitiva ante emergencias | Sí | Sí | No |
| Interrupción y reanudación | Sí | Sí | No |
| Búsqueda de candidatas limitada por ámbito y nivel | Sí | Sí | No |
| Proveedores externos: desactivados por defecto y con límite de coste | Sí | Sí, servidor local | No; ninguna llamada externa |
| Valores de formularios PDF y calidad de página | Sí | Sí | OCR real sin medir |
| Persistencia en Neo4j según 1.2.0 | Sí, en la rama de integración | Sí: CI con Neo4j real y textos inventados | No |
| Visibilidad en la web según 1.2.0 | Datos y órdenes, sí; pantallas, no | Sí, sin navegador | No |

**Corrección:** la pérdida de elementos por anclaje, estimada antes en un 15-22 %, es del 12 % (10 de 81) sobre las respuestas grabadas con las instrucciones anteriores; 8 de las 10 son paráfrasis.

**Referencias de evaluación:** el gold de desarrollo no tiene revisión humana, así que toda cifra que produzca será provisional. Contando cada fragmento una vez hay 6 acontecimientos y 2 casos de cronología; ambos quedan por debajo de los 15 necesarios. No hay material de desarrollo para el ámbito de rol.

### 5.1 Resuelto (19-12-2026)

**Qwen 2.5 7B cargó por primera vez** tras una precarga controlada:
- lectura secuencial del modelo a la caché de la VM: 63 s, a 73,7 MB/s;
- carga: 261 s con contexto 4096; recarga con `num_ctx` 8192: 278,6 s;
- en CPU, unos 12 tok/s de entrada y unos 6,5 tok/s de salida;
- inferencia consumida: 4,5 s; **saldo de B02: unos 18,2 min** (DP-15).

**Causa:** lecturas pequeñas sobre un disco virtual de alta latencia, en un almacenamiento compartido con el hipervisor, que estaba usando unos 8 GB de *swap*. Esas lecturas superaban el plazo de carga de Ollama. La lectura secuencial previa lo evita. El desarrollo y las pruebas pesadas de los equipos se trasladan a VM110 (DO-13), así que ya no compiten con el modelo en el mismo anfitrión.

### 5.2 Antecedente: diagnóstico del 19-12-2026 (solo lectura), anterior a la resolución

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

**Intervención que se propuso al propietario** (antes de la resolución de §5.1):
1. Que el responsable de infraestructura revise el almacenamiento del disco virtual del servidor de IA en el hipervisor y el registro de Ollama.
2. Precargar el modelo una vez con una lectura secuencial y mantenerlo residente durante las campañas (`keep_alive`).
3. Decidir dónde se ejecuta el desarrollo y las pruebas pesadas de los equipos (PyTorch, Stanza y embeddings), para que no compitan con el modelo en ese anfitrión.

## 6. Próximo paso

1. Intervención de infraestructura en el anfitrión y su confirmación de que hay condiciones adecuadas.
2. Validación real de B02.4 y, con sus tiempos, estimación de H1.
3. Revisión humana del gold de desarrollo.
4. Terminar todo lo que no necesita modelos (DO-16), para que solo queden las comprobaciones con modelos en ejecución.

Pendiente antes de B08:
- resolver la excepción temporal de pip-audit para `orjson` (SD-06; revisión el 2027-01-31) o pedir decisión expresa;
- revisar, antes de cualquier distribución, las dependencias GPL transitivas de stanza (`DECISIONES_TECNICAS.md` §6).

*Antecedente:* hasta el 19-12-2026, la comprobación conjunta dependía de autorizar SD-05 y de desbloquear el servidor de IA.
