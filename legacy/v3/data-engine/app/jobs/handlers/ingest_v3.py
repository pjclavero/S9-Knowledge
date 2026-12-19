"""Handler `ingest_v3`: la ingesta V3 de verdad, dentro de la cola que YA existe.

UNA SOLA INGESTA, Y SE DEMUESTRA
--------------------------------
Este handler llama a `knowledge_v3.pipeline.ingest_cli.run_ingest`, que es
EXACTAMENTE la misma funcion que invoca `main()` del CLI. No lanza `ingest_cli`
por shell, no construye un `argparse.Namespace` y no reimplementa ni un paso de
la cadena.

El reparto queda asi, y es el que pedia el encargo:

    run_ingest()                 <- EL NUCLEO. Unico.
      ^                 ^
      |                 |
    ingest_cli.main()   este handler
    (adaptador CLI)     (adaptador cola)

`run_ingest` ya era invocable sin argparse —recibe argumentos por palabra clave
y devuelve el informe— asi que no ha hecho falta extraer nada: la convergencia
se comprueba por AST en `viewer/tests/test_panel_operations_alta_fuente.py`
(`test_no_hay_dos_ingestas`), que exige que el unico llamante del nucleo aqui
sea `run_ingest` y que en este modulo no haya `subprocess`, `os.system` ni
`ingest_cli.main`.

QUE HACE Y QUE NO
-----------------
DRY-RUN DE ESCRITURA, OBSERVACION REAL DE LECTURA (Slice 2 · Corte 5).

No escribe en el grafo y no aplica nada: `apply=False` va literal mas abajo y
es lo UNICO que gobierna la escritura (`run_ingest` pasa
`writer_driver=driver if apply else None`, de modo que con `apply=False` el
writer no recibe driver ni aunque exista la conexion). `rollback` sigue siendo
de otro corte.

SI abre driver de Neo4j, y eso es nuevo. Hasta este corte pasaba `driver=None`
LITERAL, y esa linea era el final del camino del producto: sin driver, el
snapshot del motor sale de `bridge.entities_from_catalog` --entidades
DECLARADAS en un fichero-- y ninguna de sus anclas lleva `observed=True`. El
unico productor de `observed=True` en todo el motor es
`pipeline/graph_catalog.snapshot_entities`, alcanzable SOLO con driver. La
consecuencia, medida de punta a punta: el sobre de la corrida salia con las
anclas en `observed: false` y el sellado omitia toda proyeccion con
`PROJECTION_ANCHOR_NOT_OBSERVED`. La capacidad de proyectar existia, era
correcta, y el producto no la alcanzaba.

Y la negativa a proyectar era CORRECTA, no un atajo que se pueda saltar:
`SnapshotEntity.of` DERIVA `state_hash` de `{entity_id, entity_type, version}`,
asi que el hash de un catalogo en fichero es reconstruible sin haber mirado el
grafo --un valor plausible y falso--. Copiarlo a `expected_hash` seria presumir
el estado en vez de observarlo. Por eso lo que este corte cambia NO es el
sellado: es que la corrida MIRE el grafo de verdad.

LEER NO ES ESCRIBIR, Y AQUI SE DICE POR SEPARADO
------------------------------------------------
El driver que se construye aqui se usa para UNA cosa: la consulta de solo
lectura del catalogo del workspace (`graph_catalog.catalog_rows`). La escritura
la gobierna `apply`, que sigue en `False`. Son dos decisiones distintas y se
declaran en dos sitios distintos a proposito.

FALLO CERRADO, SIN RUTA DE REPUESTO
-----------------------------------
Si la conexion no esta declarada, o el grafo no responde, el job NO se completa
en silencio con una corrida sin observar. Se emite `GRAPH_OBSERVATION_*` y el
job queda en ERROR. Degradar a `driver=None` seria exactamente la ruta de
repuesto silenciosa que este corte viene a cerrar: produciria una corrida que
parece exitosa y cuyo plan no puede proyectar nada, sin decirselo a nadie.

ERRORES: CODIGO ESTABLE, NUNCA UNA RUTA (salvo la de la credencial)
-------------------------------------------------------------------
Excepcion deliberada, RC1-G02: `GRAPH_CREDENTIAL_UNUSABLE` anade la ruta del
fichero del secreto y el motivo, porque sin ellos el operador no puede
arreglarlo. Nunca el contenido ni la longitud del secreto.

`worker.process_one` guarda `str(exc)` como `error_message` del job. Por eso
todo lo que sale de aqui hacia arriba es un `IngestV3Error`, cuyo `str()` es
`CODIGO: frase accionable` y NADA MAS. La ruta concreta, el mensaje original y
la traza van al log del servidor (`log.exception`), que es donde tienen que
estar. Un `PipelineError` con la ruta dentro —el caso medido, `f"{path}:
fichero vacio"`— se captura y se traduce; no se deja propagar.
"""
from __future__ import annotations

import errno
import importlib.util
import logging
import os
import re
from pathlib import Path
from typing import Any, Optional

# EL NUCLEO. Es el mismo simbolo que usa `ingest_cli.main()`; importarlo es lo
# que impide que existan dos ingestas.
from knowledge_v3.multimodal.agrupacion import CARACTERES_POR_EPISODIO
from knowledge_v3.pipeline.ingest_cli import run_ingest
from knowledge_v3.review_paths import default_proposals_dir

# P4. El vocabulario de visibilidad inicial que el writer admite. Se importa
# de su UNICO sitio: una lista propia aqui podria divergir sin que nada lo
# viera.
from knowledge_v3.writer.visibility import NIVELES_INICIALES

# LA FABRICA DE CONEXION DEL PRODUCTO, NO UNA SEGUNDA. `knowledge_v3.
# driver_neo4j` es el unico modulo del motor que conoce el controlador de
# Neo4j, y ya impone las reglas que este handler necesita y no va a reescribir:
# la contrasena se lee de un fichero privado (nunca de `argv`, nunca de una
# variable con el secreto dentro), no hay URI por defecto, y la fabrica no
# conecta al construirse.
from knowledge_v3.driver_neo4j import (
    STDIN_SENTINEL,
    DriverConfigError,
    build_driver_factory,
    read_secret,
    resolve_config,
)

# PLAZO Y TOPE DE MEMORIA DE LA CORRIDA (P2-1): la corrida va en un proceso hijo.
from jobs import job_store, limites

# EL EXTRACTOR SEMANTICO (Ollama), SOLO SI EL WORKER LO DECLARA. Ver `jobs/semantica.py`.
from jobs import semantica

log = logging.getLogger("jobs.handlers.ingest_v3")

__all__ = ["IngestV3Error", "handle_ingest_v3", "JOB_TYPE", "CODIGOS"]

#: Tipo de job de la cola generica que atiende este handler.
JOB_TYPE = "ingest_v3"

#: Codigos que este handler puede emitir. Mismo vocabulario que el catalogo del
#: visor (`app.panel_errors.CATALOGO`): un codigo que el panel no sepa pintar
#: seria un mensaje mudo para el operador, y la suite lo comprueba cruzando las
#: dos tablas.
CODIGOS = {
    "SOURCE_PACKAGE_INVALID": "El paquete de la fuente no es valido.",
    # M-1 / N-4. El juego del trabajo ya no es un juego de la boveda cuando el
    # worker lo recoge: el perfil declara otro juego, o dos carpetas declaran
    # el mismo y ninguna se usa. Se revalida aqui, antes de ingerir.
    "JUEGO_NO_DISPONIBLE": (
        "El juego de esta ingesta ya no esta disponible en la boveda: o ya no "
        "existe, o hay dos carpetas que declaran el mismo juego y ninguna se "
        "usa hasta que quede una sola. No se ha ingerido nada."
    ),
    # Encargo D (PRIVATE_CONTENT_STAYS_LOCAL). La fuente es RESERVADA y ningun
    # proveedor de IA LOCAL esta activo y admitido para ella: no se manda a un
    # remoto ni como recambio. Lo arregla una persona en la web.
    "IA_RESERVADO_SIN_PROVEEDOR_LOCAL": (
        "Esta fuente es material reservado y no hay ningun proveedor de IA local "
        "disponible para ella. El material reservado nunca se envia a un "
        "proveedor externo, asi que no se ha ingerido nada. Activa o da de alta "
        "un proveedor local en «Proveedores de IA»."
    ),
    # Reservado + servidor local bajo carga tras la espera: se reintenta mas
    # tarde, nunca se deriva fuera.
    "IA_LOCAL_BAJO_CARGA_RESERVADO": (
        "Esta fuente es material reservado y el servidor de IA local esta bajo "
        "carga. El material reservado nunca se envia a un proveedor externo, asi "
        "que la ingesta se reintentara cuando baje la carga. No se ha ingerido nada."
    ),
    # La fuente esta en una carpeta de partida, asi que la ingesta es de ambito
    # partida, y el motor exige la SESION DE REVELACION para ese ambito. No se
    # deriva de `sesion-NN`: el nombre de una carpeta es contrato de ENTRADA, no
    # una declaracion de que se revelo ni a quien. Derivarla seria conceder
    # conocimiento por inferencia de directorio, que es justo lo prohibido.
    "PARTIDA_SIN_SESION_DECLARADA": (
        "Esta fuente pertenece a una partida, y para ingerir material de una "
        "partida hay que declarar en que sesion se revelo. La carpeta no puede "
        "decirlo por ti."
    ),
    # P4 (A20/H-07). La sesion de revelacion SI viene declarada, pero no es un
    # numero de sesion valido (entero, 0 o mayor). El panel ya lo valida antes
    # de encolar; esto cubre un trabajo que llegue a la cola por otra via.
    "SESION_DE_REVELACION_INVALIDA": (
        "La sesion de revelacion indicada no es valida: tiene que ser un "
        "numero entero, 0 si los personajes lo conocen desde el principio o el "
        "numero de la sesion en que se revela."
    ),
    # P4 (A20/H-07). Sesion declarada para material de TODO EL JUEGO: el motor
    # la rechazaria (`PLAN_SESION_SIN_AMBITO`) y antes salia como «paquete
    # invalido», que manda a mirar un fichero que esta bien.
    "SESION_DE_REVELACION_SIN_PARTIDA": (
        "Se ha indicado una sesion de revelacion para una fuente que es de todo "
        "el juego, no de una partida. El material de todo el juego no depende "
        "de las sesiones de ninguna partida. Vuelve a solicitar la ingesta con "
        "el campo de la sesion vacio."
    ),
    "INGEST_FAILED": (
        "La ingesta no ha terminado correctamente. El detalle queda registrado "
        "en el servidor para quien lo administra."
    ),
    # --- PDF (P2) ---
    #
    # Las dos dicen QUE le pasa al fichero y que NO es cosa del servidor: un
    # PDF escaneado no se arregla reintentando ni avisando a nadie, y un
    # «la ingesta no ha terminado correctamente» mandaria a buscar en el log
    # una causa que esta en el propio documento.
    "PDF_SIN_TEXTO_EXTRAIBLE": (
        "Este PDF no tiene texto extraible en ninguna pagina, y el OCR "
        "tampoco ha podido leer texto impreso en ellas: parecen paginas en "
        "blanco, dibujos o fotografias sin texto. No se ha ingerido nada. Si "
        "tienes una version del documento con texto seleccionable o un escaneo "
        "mas nitido, sube esa."
    ),
    # --- imagenes y OCR local (F-1, F-3, F-5) ---
    "OCR_NO_DISPONIBLE": (
        "Esta fuente necesita OCR para leer su texto, y el OCR local "
        "(Tesseract con el idioma espanol, y poppler-utils para los PDF) no "
        "esta instalado en el servidor. No se ha ingerido nada. Avisa a quien "
        "administra el servicio; la pantalla de salud dice que falta."
    ),
    "IMAGEN_SIN_TEXTO": (
        "El OCR no ha leido texto impreso en esta imagen. Si es una foto, una "
        "captura o un escaneo con texto, prueba con una imagen mas nitida. Si "
        "es un dibujo, un mapa o un diagrama, este tipo de imagen necesita "
        "interpretacion visual, que no esta configurada. No se ha ingerido nada."
    ),
    "IMAGEN_ILEGIBLE": (
        "Este fichero no se puede abrir como imagen: esta danado o no es del "
        "formato que dice su extension. No se ha ingerido nada. Prueba a "
        "guardarlo de nuevo como PNG o JPEG."
    ),
    "OCR_TEMPORAL_NO_DISPONIBLE": (
        "El directorio temporal que el servidor usa para leer con OCR "
        "(S9K_OCR_TMPDIR) no existe o no se puede escribir. No es un problema "
        "de esta fuente: es la configuracion del servidor. No se ha ingerido "
        "nada. Avisa a quien administra el servicio; la pantalla de salud lo dice."
    ),
    "IMAGEN_DEMASIADO_GRANDE": (
        "Esta imagen es demasiado grande para leerla con OCR (pasa del tamano "
        "maximo en pixeles que acepta el servidor). No se ha ingerido nada. "
        "Prueba a reducirla o a escanearla a menos resolucion."
    ),
    "OCR_FALLIDO": (
        "El OCR del servidor ha fallado al leer esta fuente (se ha roto o ha "
        "tardado mas de lo permitido en alguna pagina). No es que no tenga "
        "texto: no se ha podido leer. No se ha ingerido nada. Si se repite con "
        "el mismo fichero, avisa a quien administra el servicio."
    ),
    "INTERPRETACION_VISUAL_NO_CONFIGURADA": (
        "Este tipo de imagen (dibujo, mapa, diagrama o manuscrito) necesita "
        "interpretacion visual, que no esta configurada: no tiene texto "
        "impreso que el OCR pueda leer. No se ha ingerido nada."
    ),
    "PROVEEDOR_EXTERNO_NO_PERMITIDO": (
        "El reconocimiento configurado para esta fuente es un proveedor "
        "externo, y esta fuente solo se puede procesar en el propio servidor. "
        "No se ha enviado nada fuera ni se ha ingerido nada. Avisa a quien "
        "administra el servicio."
    ),
    "PDF_ILEGIBLE": (
        "Este PDF no se puede leer: esta danado o incompleto, o ninguna de sus "
        "paginas se puede abrir. No se ha ingerido nada. Prueba a guardar o "
        "exportar de nuevo el documento como PDF."
    ),
    "PDF_CON_CONTRASENA": (
        "Este PDF esta protegido con una contrasena de apertura, y la ingesta "
        "no tiene esa contrasena. No se ha ingerido nada. Guarda una copia del "
        "documento sin contrasena de apertura y sube esa."
    ),
    "PDF_CIFRADO_NO_SOPORTADO": (
        "Este PDF esta protegido con un cifrado que el servidor no sabe abrir "
        "(por ejemplo, por certificado o con proteccion de derechos, DRM). No "
        "es que el fichero este danado. No se ha ingerido nada. Si tienes una "
        "copia del documento sin esa proteccion, sube esa."
    ),
    "PDF_TEXTO_SOLO_EN_ANOTACIONES": (
        "Las paginas de este PDF no tienen texto propio: el unico texto esta en "
        "anotaciones o en campos de formulario, que esta ingesta no lee. No se "
        "ha ingerido nada. El OCR tampoco ha leido texto impreso en sus "
        "paginas."
    ),
    "FUENTE_DEMASIADO_GRANDE": (
        "Esta fuente supera el tamano maximo que este servicio acepta para una "
        "ingesta, asi que no se ha ingerido nada. Dividela en partes mas "
        "pequenas o pide a quien administra el servicio que amplie el limite "
        "(S9K_INGEST_MAX_FILE_MB)."
    ),
    # --- limites de la corrida (P2-1): fallos del SERVIDOR, no del documento ---
    "INGEST_TIEMPO_AGOTADO": (
        "La ingesta ha superado el tiempo maximo permitido para un trabajo y se "
        "ha detenido, asi que no se ha ingerido nada; la cola sigue atendiendo "
        "los demas trabajos. Si la fuente es muy grande, dividela en partes, o "
        "pide a quien administra el servicio que amplie el limite "
        "(S9K_INGEST_MAX_SECONDS)."
    ),
    "INGEST_RECURSOS_AGOTADOS": (
        "El servidor se ha quedado sin memoria (o ha agotado un limite interno) "
        "procesando esta fuente, y la ingesta se ha detenido. No es un defecto "
        "demostrado del documento. No se ha ingerido nada. Avisa a quien "
        "administra el servicio: puede hacer falta mas memoria para el trabajo "
        "(S9K_INGEST_MAX_MEMORY_MB) o dividir la fuente."
    ),
    # --- observacion del grafo (Slice 2 - Corte 5) ---
    "GRAPH_OBSERVATION_UNCONFIGURED": (
        "Este despliegue no tiene declarada la conexion al grafo, asi que la "
        "ingesta no puede comprobar contra el que existe lo que va a "
        "proponer. No se ha ingerido nada. Avisa a quien administra el "
        "servicio."
    ),
    "GRAPH_OBSERVATION_UNAVAILABLE": (
        "No se ha podido consultar el grafo, asi que la ingesta no puede "
        "comprobar contra el que existe lo que va a proponer. No se ha "
        "ingerido nada; puedes volver a intentarlo cuando el grafo responda."
    ),
    # La conexion SI esta declarada; lo que no sirve es el fichero de la
    # credencial (ausente, ilegible, vacio, enlace, modo no admitido). Es otra
    # causa y otro arreglo que `..._UNCONFIGURED`: quien lea «no esta declarada»
    # revisaria una configuracion que esta bien. La causa concreta (ruta del
    # fichero y motivo, nunca el contenido) va detras de esta frase.
    "GRAPH_CREDENTIAL_UNUSABLE": (
        "La conexion al grafo esta declarada, pero el fichero con su "
        "credencial no se puede usar, asi que la ingesta no puede comprobar "
        "contra el grafo lo que va a proponer. No se ha ingerido nada. Avisa "
        "a quien administra el servicio."
    ),
    # --- almacen de decisiones humanas (C1 · H-18) ---
    #
    # Sin saber que decidio el humano, el motor volveria a proponer lo ya
    # resuelto: una ingesta «correcta» que ignora las decisiones. Por eso se
    # falla ANTES de gastar la corrida y sin publicar ningun paquete.
    "REVIEW_STORE_UNAVAILABLE": (
        "El almacen de decisiones humanas de revision no esta disponible "
        "(no existe, no es valido o la ruta declarada es incorrecta), asi que "
        "la ingesta no puede respetar lo que ya se ha decidido. No se ha "
        "ingerido nada. Avisa a quien administra el servicio."
    ),
    "REVIEW_STORE_PERMISSIONS": (
        "El worker no tiene PERMISOS sobre el almacen de decisiones humanas "
        "de revision, asi que la ingesta no puede respetar lo que ya se ha "
        "decidido. No se ha ingerido nada. Avisa a quien administra el "
        "servicio."
    ),
}


#: Codigos cuyo fallo NO puede cambiar reintentando. Una fuente invalida lo
#: seguira siendo en el segundo intento, asi que reintentarla solo retrasa el
#: ERROR que el operador esta esperando ver.
#:
#: `GRAPH_OBSERVATION_UNCONFIGURED` entra aqui por la misma razon: una conexion
#: que NADIE HA DECLARADO no aparece sola entre dos intentos. Su hermana
#: `GRAPH_OBSERVATION_UNAVAILABLE` se queda fuera a proposito --un grafo que no
#: responde ahora puede responder en el reintento--, y esa es exactamente la
#: distincion que el worker no puede hacer por su cuenta.
#:
#: `PARTIDA_SIN_SESION_DECLARADA` es permanente por el mismo criterio: la sesion
#: de revelacion la declara una PERSONA, y no va a aparecer sola entre dos
#: intentos. Reintentarla solo retrasa el error que el operador espera ver.
PERMANENTES = frozenset({
    "SOURCE_PACKAGE_INVALID",
    # Encargo D: sin proveedor local para lo reservado no se arregla solo.
    "IA_RESERVADO_SIN_PROVEEDOR_LOCAL",
    # Dos carpetas con el mismo juego no se arreglan solas entre dos intentos.
    "JUEGO_NO_DISPONIBLE",
    "GRAPH_OBSERVATION_UNCONFIGURED",
    # Un fichero de credencial ausente o con mal modo no se arregla solo.
    "GRAPH_CREDENTIAL_UNUSABLE",
    "PARTIDA_SIN_SESION_DECLARADA",
    "SESION_DE_REVELACION_INVALIDA",
    "SESION_DE_REVELACION_SIN_PARTIDA",
    # Un PDF escaneado o danado lo sigue siendo en el segundo intento.
    "PDF_SIN_TEXTO_EXTRAIBLE",
    "PDF_ILEGIBLE",
    "PDF_CON_CONTRASENA",
    "PDF_CIFRADO_NO_SOPORTADO",
    "PDF_TEXTO_SOLO_EN_ANOTACIONES",
    # F-1/F-3/F-5. Ni una imagen sin texto lo gana al reintentar, ni el OCR se
    # instala solo entre dos intentos, ni el proveedor cambia de clase.
    "OCR_NO_DISPONIBLE",
    "IMAGEN_SIN_TEXTO",
    "IMAGEN_ILEGIBLE",
    # Una imagen que pasa del tope de pixeles lo sigue haciendo; un OCR que
    # falla o agota su plazo en la misma pagina volveria a hacerlo, y cada
    # intento son minutos de CPU en una VM compartida.
    "IMAGEN_DEMASIADO_GRANDE",
    "OCR_TEMPORAL_NO_DISPONIBLE",
    "OCR_FALLIDO",
    "INTERPRETACION_VISUAL_NO_CONFIGURADA",
    "PROVEEDOR_EXTERNO_NO_PERMITIDO",
    "FUENTE_DEMASIADO_GRANDE",
    # LOS LIMITES TAMPOCO SE REINTENTAN SOLOS. El mismo trabajo volveria a
    # agotar el mismo plazo o la misma memoria, y en una VM compartida con
    # Neo4j tres intentos seguidos de un trabajo que agota la memoria es
    # castigar tres veces al resto. Relanzarlo es una decision de una persona.
    "INGEST_TIEMPO_AGOTADO",
    "INGEST_RECURSOS_AGOTADOS",
    # Una ruta mal declarada o un permiso mal puesto no se arreglan solos entre
    # dos intentos.
    "REVIEW_STORE_UNAVAILABLE",
    "REVIEW_STORE_PERMISSIONS",
})

#: Los codigos que `run_ingest` puede poner en `PipelineError.code` para un PDF
#: y que este handler publica tal cual (los dos estan en `CODIGOS`).
_CODIGOS_PDF = frozenset({
    "PDF_SIN_TEXTO_EXTRAIBLE", "PDF_ILEGIBLE", "PDF_CON_CONTRASENA",
    "PDF_CIFRADO_NO_SOPORTADO",
    "PDF_TEXTO_SOLO_EN_ANOTACIONES",
})

#: F-1/F-3/F-5. Los codigos de la via de imagen y OCR que `run_ingest` pone en
#: `PipelineError.code`. Mismo trato que los del PDF: se publican tal cual.
_CODIGOS_OCR = frozenset({
    "OCR_NO_DISPONIBLE", "IMAGEN_SIN_TEXTO", "IMAGEN_ILEGIBLE",
    "INTERPRETACION_VISUAL_NO_CONFIGURADA", "PROVEEDOR_EXTERNO_NO_PERMITIDO",
    "OCR_FALLIDO", "IMAGEN_DEMASIADO_GRANDE", "OCR_TEMPORAL_NO_DISPONIBLE",
})


def _exigir_almacen_de_decisiones() -> None:
    """Falla cerrado, con codigo, si el almacen de decisiones no es utilizable."""
    from knowledge_v3 import review_decisions  # noqa: PLC0415

    try:
        review_decisions.verify_decisions_store()
    except review_decisions.ReviewDecisionsError as exc:
        log.error("almacen de decisiones humanas inutilizable: %s (causa=%s)",
                  exc, getattr(exc, "causa", None))
        if getattr(exc, "causa", None) == "SIN_PERMISOS":
            raise IngestV3Error("REVIEW_STORE_PERMISSIONS") from exc
        raise IngestV3Error("REVIEW_STORE_UNAVAILABLE") from exc


class IngestV3Error(RuntimeError):
    """Fallo de ingesta EXPRESADO PARA UN OPERADOR.

    `str(self)` es lo que `worker.process_one` guarda en el job y lo que el
    panel acaba ensenando. Por eso no admite detalle tecnico: no hay campo
    donde meterlo.

    `retryable` es la declaracion que `worker.process_one` consulta para decidir
    si devuelve el job a la cola. No es una politica nueva del worker: es el
    handler diciendo lo unico que el worker no puede saber.
    """

    def __init__(self, code: str, detail: Optional[str] = None):
        self.code = code
        #: Lo que el worker vuelca en la columna `error_code` del job.
        self.error_code = code
        self.message = CODIGOS[code]
        self.retryable = code not in PERMANENTES
        #: Causa concreta, SOLO para los codigos que la necesitan (hoy, la
        #: credencial). Nunca lleva el contenido del secreto ni su longitud.
        self.detail = detail
        texto = f"{code}: {self.message}"
        if detail:
            texto += f" Causa: {detail}"
        super().__init__(texto)


def _ruta(valor: Any, *, campo: str) -> Path:
    if not valor:
        raise IngestV3Error("SOURCE_PACKAGE_INVALID")
    try:
        return Path(str(valor))
    except (TypeError, ValueError) as exc:
        log.error("payload invalido en %s", campo, exc_info=exc)
        raise IngestV3Error("SOURCE_PACKAGE_INVALID") from exc


def _clasificar(exc: BaseException) -> str:
    """DECLARACION o INDISPONIBILIDAD. La diferencia es el consejo que se da.

    `GRAPH_OBSERVATION_UNAVAILABLE` es REINTENTABLE y su frase dice "puedes
    volver a intentarlo cuando el grafo responda". Darsela a un defecto que no
    puede cambiar es un consejo FALSO, y ademas gasta los tres intentos del
    worker mientras la pantalla dice que el trabajo sigue en la cola.

    Dos defectos que salian mal clasificados y son PERMANENTES:

    * `ConfigurationError` -- una URI con un esquema que el controlador no
      soporta (`http://`, medido). Nadie la va a corregir entre dos intentos.
    * `AuthError` -- usuario o contrasena que el servidor rechaza. El grafo
      responde perfectamente; lo que esta mal es lo declarado.

    Todo lo demas --`ServiceUnavailable`, tiempos de espera, DNS, el
    controlador ausente-- se queda reintentable, que es lo correcto cuando no
    se puede afirmar que el defecto sea permanente.

    Se compara por CLASE, no por el texto del mensaje: un mensaje cambia entre
    versiones del controlador y un `in` sobre el texto daria falsos negativos
    silenciosos. Si `neo4j` no esta instalado no hay nada que clasificar y la
    respuesta honesta es la reintentable.
    """
    try:
        from neo4j.exceptions import AuthError, ConfigurationError
    except Exception:  # noqa: BLE001 - sin controlador no hay clases que mirar
        return "GRAPH_OBSERVATION_UNAVAILABLE"
    if isinstance(exc, (AuthError, ConfigurationError)):
        return "GRAPH_OBSERVATION_UNCONFIGURED"
    return "GRAPH_OBSERVATION_UNAVAILABLE"


#: Errores de E/S que SI son de configuracion del fichero de credencial: no se
#: arreglan solos entre dos intentos. Cualquier otro `errno` (EIO, ESTALE,
#: ETIMEDOUT, EAGAIN...) es transitorio y sigue siendo lo que era antes de
#: RC1-G02: `GRAPH_OBSERVATION_UNAVAILABLE`, reintentable.
_ERRNO_DE_CONFIGURACION = frozenset({
    errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM, errno.EISDIR,
    errno.ELOOP,
})


def _leer_secreto_salvo_transitorio(ruta: str) -> None:
    """`read_secret`, pero un `OSError` TRANSITORIO sale como reintentable.

    El lector envuelve el fallo del `stat` en `DriverConfigError` (con el
    `OSError` como causa) y deja escapar tal cual el de la lectura; en los dos
    casos se mira el `errno`, no el texto.
    """
    try:
        read_secret(ruta)
    except (DriverConfigError, OSError) as exc:
        causa = exc if isinstance(exc, OSError) else exc.__cause__
        if isinstance(causa, OSError) and causa.errno not in _ERRNO_DE_CONFIGURACION:
            log.warning("lectura de la credencial del grafo fallida (transitorio, "
                        "errno=%s); se reintentara", causa.errno)
            raise IngestV3Error("GRAPH_OBSERVATION_UNAVAILABLE") from exc
        raise


def _exigir_credencial_utilizable(config: Any) -> None:
    """Comprueba el fichero del secreto ANTES de abrir el driver, con su causa.

    Sin esto, un fallo de LECTURA (`PermissionError` tras pasar el `stat`, o un
    contenido que no es UTF-8) saldria de la fabrica como excepcion generica y
    `_clasificar` lo tomaria por «el grafo no responde»: reintentable y con un
    consejo falso. El secreto se lee para comprobar que sirve y se descarta; no
    se registra, no se guarda y no entra en ningun mensaje.

    El texto de `DriverConfigError` es el del lector (ruta y motivo, nunca el
    secreto), asi que si el lector cambia de criterio el mensaje sigue siendo
    veraz sin que este modulo reimplemente sus reglas.

    Un `OSError` transitorio (ver `_ERRNO_DE_CONFIGURACION`) NO es un defecto
    del fichero: sale como `GRAPH_OBSERVATION_UNAVAILABLE`, reintentable.
    """
    ruta = config.password_file
    if ruta == STDIN_SENTINEL:  # stdin no se puede leer dos veces
        return
    try:
        _leer_secreto_salvo_transitorio(ruta)
    except DriverConfigError as exc:
        log.error("credencial del grafo inutilizable: %s", exc)
        raise IngestV3Error("GRAPH_CREDENTIAL_UNUSABLE", str(exc)) from exc
    except UnicodeDecodeError as exc:
        # NO se usa `str(exc)`: un UnicodeDecodeError cita los bytes del fichero.
        log.error("credencial del grafo inutilizable: no es texto UTF-8")
        raise IngestV3Error(
            "GRAPH_CREDENTIAL_UNUSABLE",
            f"el fichero de contrasena {ruta!r} no es texto UTF-8 legible",
        ) from exc
    except OSError as exc:
        log.error("credencial del grafo inutilizable: %s", exc)
        raise IngestV3Error(
            "GRAPH_CREDENTIAL_UNUSABLE",
            f"no se pudo leer el fichero de contrasena {ruta!r}: "
            f"{exc.strerror or type(exc).__name__}",
        ) from exc


def _driver_de_observacion() -> Any:
    """Abre la conexion de SOLO LECTURA con la que la corrida observa el grafo.

    FALLO CERRADO EN DOS TRAMOS, y son dos cosas distintas:

    * la conexion NO ESTA DECLARADA -> `GRAPH_OBSERVATION_UNCONFIGURED`, y es
      permanente: nadie la va a declarar entre el primer intento y el tercero.
    * la conexion esta declarada y el grafo NO RESPONDE ->
      `GRAPH_OBSERVATION_UNAVAILABLE`, y es reintentable.

    Lo que NO hay es un tercer tramo que devuelva `None` y siga adelante. Esa
    era la ruta de repuesto silenciosa: una corrida sin observar que termina
    `complete` y cuyo plan no puede proyectar ni una arista, sin que el
    operador vea nada raro.

    La credencial la resuelve `driver_neo4j`, que exige fichero privado; si el
    fichero es legible por el grupo o por otros, la excepcion que sale de ahi
    es tambien `DriverConfigError` y cae en el tramo permanente, que es lo
    correcto: unos permisos flojos no se arreglan reintentando.
    """
    try:
        config = resolve_config()
    except DriverConfigError as exc:
        log.error("conexion al grafo no declarada para la observacion: %s", exc)
        raise IngestV3Error("GRAPH_OBSERVATION_UNCONFIGURED") from exc
    _exigir_credencial_utilizable(config)
    try:
        driver = build_driver_factory(config)()
    except DriverConfigError as exc:
        # El secreto se resuelve al invocar la fabrica, no al construirla: un
        # fichero ausente o con permisos flojos aparece AQUI. La conexion SI
        # esta declarada, asi que NO es `..._UNCONFIGURED`: es la credencial.
        log.error("credencial del grafo inutilizable: %s", exc)
        raise IngestV3Error("GRAPH_CREDENTIAL_UNUSABLE", str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - controlador ausente o caido
        log.exception("no se pudo abrir la conexion de observacion al grafo")
        raise IngestV3Error(_clasificar(exc)) from exc
    try:
        # SE COMPRUEBA ANTES DE EXTRAER. Sin esto, un grafo inalcanzable no se
        # notaria hasta la consulta del catalogo, ya gastada la extraccion
        # entera; y el fallo de ahi sale del `except` de abajo como
        # `INGEST_FAILED` (MEDIDO: `ServiceUnavailable` no esta en la lista de
        # traduccion, asi que cae en el generico). Es decir, el operador leeria
        # "la ingesta no ha terminado correctamente" cuando lo que pasa es que
        # el grafo no responde, y no sabria que reintentar sirve. Un rojo por
        # la causa equivocada.
        driver.verify_connectivity()
    except Exception as exc:  # noqa: BLE001
        log.exception("el grafo no respondio a la comprobacion de conectividad")
        try:
            driver.close()
        except Exception:  # noqa: BLE001 - cerrar no puede tapar el motivo real
            log.warning("no se pudo cerrar el driver tras el fallo", exc_info=True)
        raise IngestV3Error(_clasificar(exc)) from exc
    return driver


#: Forma de un codigo de carencia del motor. Se publica el CODIGO, nunca el
#: `detail`: `CADENA_DETENIDA` lleva `run.stop_reason` dentro y
#: `graph_catalog.carencias` mete identificadores del grafo, asi que el texto
#: del motor es material interno. El codigo es ASCII cerrado y el visor lo
#: convierte en una frase para una persona.
_CODIGO_DE_CARENCIA = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")


#: Las carencias que explican POR QUE una corrida no dejo nada que revisar.
#:
#: NO estan todas: `SIN_ESCRITURA` (y el resto de lo que `describe_outcome`
#: anexa) habla del dry-run, se emite SIEMPRE y en toda corrida sana, asi que
#: incluirla convertiria a cualquier ingesta correcta en sospechosa. Estas seis
#: son las que el motor emite cuando la COSECHA se quedo corta.
CARENCIAS_DE_COSECHA = frozenset({
    "SIN_GLOSARIO",
    "SIN_MENCIONES",
    "SIN_CLAIMS",
    "CADENA_DETENIDA",
    "SIN_PLAN",
    "PLAN_NO_APROBADO",
})


def _carencias_publicables(report: dict) -> list[str]:
    """Los codigos de carencia que el motor YA declara, para el operador.

    EL MOTOR NO SE INVENTA NADA AQUI. `ingest_report._carencias` produce
    `SIN_GLOSARIO`, `SIN_MENCIONES`, `SIN_CLAIMS`, `CADENA_DETENIDA`,
    `SIN_PLAN`, `PLAN_NO_APROBADO`... y el CLI del mismo motor las imprime bajo
    «## CARENCIAS declaradas · No se rellena con ceros que parezcan datos».
    El producto no las consumia: la pantalla se quedaba con `menciones: 0` y
    `cadena_detenida_en` pelado, es decir con los ceros y sin el motivo.

    Se filtra por FORMA, no por lista blanca de codigos: una carencia nueva del
    motor tiene que seguir llegando (dejarla fuera seria volver a convertir una
    ausencia en silencio), pero nada que no sea un codigo estable pasa.
    """
    faltas = report.get("carencias")
    if not isinstance(faltas, list):
        return []
    codigos: list[str] = []
    for falta in faltas:
        if not isinstance(falta, dict):
            continue
        codigo = str(falta.get("code") or "")
        if _CODIGO_DE_CARENCIA.match(codigo) and codigo not in codigos:
            codigos.append(codigo)
    return codigos


def _resumen(report: dict) -> dict:
    """Lo que el operador puede ver del informe. Curado, no el informe entero.

    El informe trae `run.source_path` (ruta del servidor), `procedencia_paquete`
    y los documentos completos del plan. Nada de eso se copia: este resumen se
    construye por LISTA BLANCA, de modo que un campo nuevo del informe no se
    publica solo por aparecer.
    """
    totales = report.get("totals") or {}
    corrida = report.get("run") or {}
    por_veredicto = totales.get("decisions_by_outcome") or {}
    cola = report.get("cola_de_revision")
    return {
        "episodios": totales.get("episodes"),
        "menciones": totales.get("mentions"),
        "afirmaciones": totales.get("assertions"),
        "claims": totales.get("claims"),
        "enlaces_a_entidades_existentes": totales.get("link_existing"),
        "altas_de_entidad_pendientes": totales.get("create_entity"),
        # EL VEREDICTO `REVIEW` REAL, no otra cosa que se le parece.
        #
        # Hasta el Corte 4 `en_revision` mapeaba `review_identity`, que es la
        # revision DE IDENTIDAD de una mencion: otro hecho, otro numero. El
        # operador leia «terminado correctamente · en revision: 0» con
        # `REVIEW=2` y cuatro propuestas escritas, y no abria la consola de
        # revision. El dato de identidad no se pierde: se nombra por lo que es.
        "en_revision": int(por_veredicto.get("REVIEW") or 0),
        "revision_de_identidad": totales.get("review_identity"),
        # CUANTAS PROPUESTAS REVISABLES DEJO ESTA CORRIDA. `None` es "no se
        # exporto cola", que no es lo mismo que cero.
        "propuestas_de_revision": None if cola is None else cola.get("propuestas"),
        "por_veredicto": por_veredicto,
        "operaciones_planificadas": totales.get("plan_operations"),
        # Senal, no ruta: si la cadena se paro antes de tiempo el operador tiene
        # que saberlo, pero el motivo interno se queda en el log.
        "cadena_detenida_en": corrida.get("stopped_at"),
        "formato_detectado": corrida.get("source_kind"),
        "escritura": "NO (simulacion)",
        # LAS DOS MITADES, DICHAS POR SEPARADO. Antes solo se publicaba
        # `escritura`, y el operador no tenia forma de distinguir una corrida
        # que miro el grafo de una que se lo imagino a partir de un fichero.
        # Son la diferencia entre un plan que puede proyectar y uno que no.
        "observacion": "SI (grafo, solo lectura)",
        **_recortes_de_la_corrida(report),
        **_consumo_del_modelo(report),
        **_paginas_del_pdf(report),
        **_lectura_de_imagen(report),
    }


def _consumo_del_modelo(report: dict) -> dict:
    """Lo que costo el modelo y lo que el extractor descarto, por CODIGO.

    Solo recuentos (`extraction.uso`): el bloque nace sin texto del documento ni
    direcciones, y de los diagnosticos se publica el codigo y cuantas veces,
    nunca su `detail`. Sin carril semantico no hay claves.
    """
    salida: dict = {}
    if isinstance(report.get("uso_del_modelo"), dict):
        salida["uso_del_modelo"] = dict(report["uso_del_modelo"])
    if isinstance(report.get("diagnosticos_por_codigo"), dict):
        salida["diagnosticos_por_codigo"] = {
            codigo: n for codigo, n in report["diagnosticos_por_codigo"].items()
            if _CODIGO_DE_CARENCIA.match(str(codigo))}
    return salida


def _recortes_de_la_corrida(report: dict) -> dict:
    """F-2. Cuantas regiones citadas se quedaron SIN recorte por el tope.

    Solo si las hay: una corrida sin regiones (o con todas recortadas) no gana
    claves. Sale del bloque `recortes` del informe (`ingest_cli`).
    """
    bloque = report.get("recortes")
    if not isinstance(bloque, dict):
        return {}
    fuera = bloque.get("fuera_de_tope")
    if isinstance(fuera, int) and not isinstance(fuera, bool) and fuera > 0:
        return {"regiones_sin_recorte_por_tope": fuera}
    return {}


def _lectura_de_imagen(report: dict) -> dict:
    """F-1. Que se leyo de una IMAGEN y que no. Solo para imagenes.

    Sale del informe del NORMALIZADOR (`visual_*`, que pone el adaptador de
    imagen). `regiones_leidas_por_ocr` son las regiones con texto; las
    peticiones pendientes son las de interpretacion visual (descripcion), que
    ningun proveedor configurado atiende: se cuentan, no se callan.
    """
    norma = report.get("normalization_report") or {}
    if not isinstance(norma, dict) or "visual_regions" not in norma:
        return {}
    modos = norma.get("visual_modes") or []
    pendientes = norma.get("visual_pending_requests")
    sin_texto = norma.get("visual_ocr_without_text")
    fallidas = norma.get("visual_ocr_failed")
    no_textual = norma.get("visual_non_text_content")
    ocr = report.get("ocr") if isinstance(report.get("ocr"), dict) else {}
    fuera = ocr.get("paginas_fuera_de_tope")
    resumen = {
        "regiones_de_la_imagen": norma.get("visual_regions"),
        "lectura_ocr": "OCR" in modos,
        "peticiones_visuales_sin_proveedor": (
            pendientes if isinstance(pendientes, int) else None
        ),
    }
    # Solo si las hay: el resumen de una imagen leida entera no cambia. Un
    # FALLO no se cuenta como «sin texto», y lo de cada pagina va con su codigo.
    if isinstance(sin_texto, list) and sin_texto:
        resumen["paginas_de_la_imagen_sin_texto"] = len(sin_texto)
    if isinstance(fallidas, dict) and fallidas:
        resumen["paginas_de_la_imagen_con_fallo_de_ocr"] = dict(fallidas)
    if isinstance(fuera, list) and fuera:
        resumen["paginas_de_la_imagen_fuera_de_tope"] = len(fuera)
    if isinstance(no_textual, list) and no_textual:
        resumen["paginas_con_contenido_visual"] = len(no_textual)
    return resumen


def _paginas_del_pdf(report: dict) -> dict:
    """Cuantas paginas tenia el PDF y cuantas se han podido leer. Solo para PDF.

    Sale del informe del NORMALIZADOR (`pdf_pages`, `pdf_pages_with_native_text`
    y `pdf_pages_pending_recognition`, que pone el propio adaptador), no se
    recalcula. Para cualquier otra fuente devuelve `{}`: el resumen de un
    Markdown no gana claves que no significan nada para el.

    Las paginas sin texto NO se han leido (necesitarian OCR). Si no se dijera,
    un manual con la mitad de las paginas escaneadas pareceria ingerido entero.
    """
    norma = report.get("normalization_report") or {}
    if not isinstance(norma, dict) or "pdf_pages" not in norma:
        return {}
    pendientes = norma.get("pdf_pages_pending_recognition")
    ilegibles = norma.get("pdf_pages_unreadable")
    # F-3. Las pendientes se reparten por CAUSA: un fallo del OCR y una pagina
    # que paso del tope no son «paginas sin texto».
    fallidas = norma.get("pdf_pages_ocr_failed")
    fallidas = dict(fallidas) if isinstance(fallidas, dict) else {}
    fuera = norma.get("pdf_pages_ocr_over_limit")
    fuera = list(fuera) if isinstance(fuera, list) else []
    sin_ocr = norma.get("pdf_pages_image_without_ocr")
    sin_ocr = list(sin_ocr) if isinstance(sin_ocr, list) else []
    sin_texto = None
    if isinstance(pendientes, list):
        sin_texto = len([p for p in pendientes
                         if str(p) not in fallidas and p not in fuera])
    extra: dict = {}
    if fallidas:
        extra["paginas_con_fallo_de_ocr"] = fallidas
    if fuera:
        extra["paginas_ocr_fuera_de_tope"] = len(fuera)
    if sin_ocr:
        extra["paginas_de_imagen_sin_ocr"] = len(sin_ocr)
    # F-3: paginas con imagen grande y texto nativo propio que se han tratado
    # como ILUSTRACION (se lee su texto nativo, no se pasan por el OCR). Si un
    # escaneo cayera aqui por error, la pantalla lo dice: no se calla.
    ilustradas = norma.get("pdf_pages_illustrated")
    if isinstance(ilustradas, list) and ilustradas:
        extra["paginas_tratadas_como_ilustracion"] = len(ilustradas)
    return {
        **extra,
        "paginas_del_pdf": norma.get("pdf_pages"),
        "paginas_con_texto": norma.get("pdf_pages_with_native_text"),
        "paginas_sin_texto_no_leidas": sin_texto,
        # P2-4: una pagina que pypdf no puede leer se salta y se CUENTA aqui,
        # igual que las escaneadas; el resto del libro sigue.
        "paginas_ilegibles_no_leidas": (
            len(ilegibles) if isinstance(ilegibles, list) else None
        ),
        # F-3: las paginas escaneadas que SI se han leido, con el OCR local.
        # `None` = en esta corrida no habia OCR (o no hacia falta).
        "paginas_leidas_por_ocr": (
            len(norma["pdf_pages_ocr"])
            if isinstance(norma.get("pdf_pages_ocr"), list) else None
        ),
    }


def _desenlace(resumen: dict, carencias: list, *, semantico_activo: bool = False) -> tuple:
    """El codigo y la frase del acuse. FUNCION PURA: cinco ramas, sin huecos.

    VIVE APARTE POR UNA RAZON MEDIDA. Cuando esto era un `if/elif` dentro del
    manejador, una de las ramas --la corrida SANA-- se quedo sin asignar
    `mensaje` y habria reventado con `UnboundLocalError` en produccion. La
    suite seguia verde: el corpus de ejemplo no produce ese caso. Lo destapo
    una MUTACION, no una lectura. Aqui cada rama devuelve la pareja completa y
    se pueden enumerar sin fabricar una fuente para cada una.

    UNA SOLA AUTORIDAD SOBRE «HAY ALGO QUE REVISAR»: LA COLA.
    ------------------------------------------------------
    Habia DOS en desacuerdo, y de ahi salia una pantalla que se contradecia a
    si misma. MEDIDO contra el motor, con una sola frase del propio fichero de
    ejemplo del repo ("Sela Marrec es miembro de la Cofradia de Ambar y vive en
    Vado Alto."):

        by_outcome = {'ABSTAIN': 2}        <- NI UN SOLO `REVIEW`
        cola.propuestas = 2                <- y aun asi DOS propuestas revisables

    `resumen["en_revision"]` cuenta SOLO el veredicto `REVIEW` --decision
    deliberada y documentada del Corte 4, que lo separo de la revision de
    IDENTIDAD-- mientras que la cola exporta `REVIEW`, `ABSTAIN` y
    `REJECT_INVALID` (`review_export.EXPORTED_DECISIONS`). Con ABSTAIN y sin
    REVIEW el acuse decia «no ha dejado nada en revision» MIENTRAS su propio
    bloque de enlace ofrecia «esta corrida dejo 2 propuestas revisables» y
    enlazaba a ellas.

    EL CONTADOR NO SE TOCA: `en_revision` significa lo que el Corte 4 decidio
    que significara, se ensena en pantalla con ese nombre y hay un testigo que
    lo ata al veredicto real. Lo que se corrige es QUE se pregunta: la decision
    cuelga ahora de `propuestas_de_revision`, que es lo que la consola contiene
    de verdad y lo que el bloque de enlace del mismo acuse ya usaba. El
    veredicto `REVIEW` sigue mandando en la REDACCION, porque es lo que el
    operador tiene que saber cuando lo hay.

    `PLAN_REVISION_SIN_OPERACIONES` NO es carencia de cosecha, y el motivo es
    MAS FUERTE QUE EL QUE SE ESCRIBIO PRIMERO. Aquel decia que el corpus
    estandar --sano, con 4 propuestas en cola-- la emite, y que incluirla lo
    clasificaria de esteril. Eso era cierto con el ORDEN DE RAMAS ANTERIOR;
    con el de ahora la rama 1 gana antes y el corpus estandar ya ni llega a la
    de carencias de cosecha. El motivo de hoy: su condicion en el motor es
    `en_revision > 0` --contando REVIEW **o** ABSTAIN--, y a la rama 4 solo se
    llega con `propuestas == 0`, es decir con la cola VACIA. Esa carencia NO
    PUEDE dispararse ahi, asi que incluirla seria CODIGO MUERTO: una linea que
    aparenta cubrir un caso que no existe. Se publica en pantalla como las
    demas, que es donde si sirve.
    """
    propuestas = resumen["propuestas_de_revision"]
    pendientes = resumen["en_revision"]

    # 1. LA COLA TIENE ALGO. Conduce, pase lo que pase con los veredictos.
    if propuestas:
        if pendientes:
            return "INGEST_OK", (
                f"La ingesta ha terminado correctamente y ha dejado {pendientes} "
                f"{'decision' if pendientes == 1 else 'decisiones'} en REVIEW, "
                f"y {propuestas} "
                f"{'propuesta revisable' if propuestas == 1 else 'propuestas revisables'} "
                "en total. No esta todo resuelto: hay que revisarlas."
            )
        # ABSTAIN (o RECHAZO) SIN NI UN `REVIEW`. La cola SI tiene trabajo.
        return "INGEST_OK", (
            f"La ingesta ha terminado y ha dejado {propuestas} "
            f"{'propuesta revisable' if propuestas == 1 else 'propuestas revisables'}, "
            "aunque ninguna decision quedo en REVIEW: el motor se abstuvo en vez "
            "de proponer. Hay que revisarlas igualmente."
        )

    # 2. NO SE SABE CUANTAS. `None` es «no se exporto cola», que NO es cero:
    #    afirmar aqui que no quedo nada seria inventar el dato que falta.
    if propuestas is None:
        return "INGEST_OK", (
            "La ingesta ha terminado, pero esta corrida no ha declarado cuantas "
            "propuestas revisables deja, asi que esta pantalla no puede decir si "
            "queda algo por revisar. Compruebalo en la consola de revision."
        )

    # 3. NI UNA MENCION NI UNA AFIRMACION: no se extrajo nada, y se dice.
    if not resumen["menciones"] and not resumen["afirmaciones"]:
        return "INGEST_SIN_EXTRACCION", (
            "La ingesta ha terminado, pero el motor NO ha extraido nada de esta "
            "fuente: ni una mencion ni una afirmacion. La cola de revision se "
            "queda vacia porque no hay nada que revisar, no porque estuviera "
            "todo claro. El motivo esta abajo."
        )

    # 4. SE COSECHO ALGO Y AUN ASI LA COLA ESTA VACIA. No se afirma que no se
    #    extrajo nada --seria el error SIMETRICO, y mandaria al operador a
    #    revisar un glosario que funciona-- y no se tranquiliza: el motor sabe
    #    por que no llego.
    #
    #    CON EL EXTRACTOR SEMANTICO ACTIVO, `SIN_GLOSARIO` NO EXPLICA NADA: el
    #    semantico propone menciones sin glosario. Se sigue publicando (lo dice
    #    `carencias`), pero no decide esta rama.
    cosecha = (CARENCIAS_DE_COSECHA - {"SIN_GLOSARIO"} if semantico_activo
               else CARENCIAS_DE_COSECHA)
    if any(c in cosecha for c in carencias):
        menciones = resumen["menciones"]
        return "INGEST_OK", (
            f"La ingesta ha terminado y ha reconocido {menciones} "
            f"{'mencion' if menciones == 1 else 'menciones'}, pero ninguna "
            "propuesta ha llegado a la consola de revision, y no es porque "
            "estuviera todo claro: el motor declara abajo que le falto para "
            "llegar a una propuesta."
        )

    # 5. LA UNICA RAMA EN LA QUE LA FRASE TRANQUILIZADORA ES VERDAD: se cosecho,
    #    la cola esta vacia porque no quedo nada que decidir, y el motor no
    #    declara ninguna carencia de cosecha.
    return "INGEST_OK", (
        "La ingesta ha terminado correctamente y no ha dejado nada en revision."
    )


#: P4. De MENOS a MAS restrictivo. Cuando lo que dice el trabajo y lo que dice
#: la ruta no coinciden, gana el mayor: ante la duda, restringir (docs/89 §2).
_RESTRICCION = {"player": 0, "reference": 1, "narrator": 2, "secret": 3}

#: La autoridad de la clasificacion ruta -> ambito es UNA: `vault_scope.py`
#: (docs/90 §2). Se carga POR RUTA, igual que la carga el preflight del ensayo
#: (docs/90 §6 bis): es un modulo puro, sin dependencias del visor.
_VAULT_SCOPE = (
    Path(__file__).resolve().parents[4] / "viewer" / "app" / "vault_scope.py"
)
_NOMBRE_VAULT_SCOPE = "s9k_vault_scope_para_el_worker"


def _clasificador() -> Any:
    """`vault_scope.clasificar`, o `None` si el modulo no esta en este despliegue."""
    import importlib.util  # noqa: PLC0415
    import sys  # noqa: PLC0415

    modulo = sys.modules.get(_NOMBRE_VAULT_SCOPE)
    if modulo is None:
        if not _VAULT_SCOPE.is_file():
            return None
        spec = importlib.util.spec_from_file_location(_NOMBRE_VAULT_SCOPE, _VAULT_SCOPE)
        if spec is None or spec.loader is None:  # pragma: no cover - instalacion rota
            return None
        modulo = importlib.util.module_from_spec(spec)
        # Registrado ANTES de ejecutar: `@dataclass` busca su modulo ahi.
        sys.modules[_NOMBRE_VAULT_SCOPE] = modulo
        try:
            spec.loader.exec_module(modulo)
        except Exception:  # noqa: BLE001 - un modulo a medias no se queda
            del sys.modules[_NOMBRE_VAULT_SCOPE]
            log.exception("no se pudo cargar la clasificacion de la boveda")
            return None
    return getattr(modulo, "clasificar", None)


#: Raiz DECLARADA del arbol de bovedas. La misma variable que el visor
#: (`sources_catalog.ENV_RAIZ_BOVEDAS`). Con perfil no hace falta (la raiz es
#: el abuelo del perfil); SIN perfil es la unica forma de saber de que carpeta
#: de juego es la fuente: no se deduce de la propia fuente.
ENV_RAIZ_BOVEDAS = "S9K_VAULT_ROOT"


def _raiz_declarada() -> Optional[Path]:
    crudo = (os.environ.get(ENV_RAIZ_BOVEDAS) or "").strip()
    return Path(crudo) if crudo else None


def _raiz_de_bovedas(perfil: Optional[Path]) -> Optional[Path]:
    """Raiz contra la que se clasifica la ruta de la fuente.

    Con perfil, su abuelo (`<raiz>/<juego>/perfil-operador.json`), como
    siempre. Sin perfil (carpeta de juego sin perfil, `docs/89` §2), la raiz
    DECLARADA (`S9K_VAULT_ROOT`); sin ella, `None` y quien llama falla cerrado.
    """
    if perfil is not None:
        return perfil.parent.parent
    return _raiz_declarada()


def _visibilidad_de_la_ruta(fuente: Path, perfil: Optional[Path]) -> str:
    """La visibilidad que la TABLA de la boveda da a `fuente`, recalculada aqui.

    La ruta relativa se toma contra `_raiz_de_bovedas`. Lo que no se puede
    clasificar (fuera de la boveda, ruta que la tabla no cubre, clasificador
    ausente, sin raiz) no se adivina: `secret`.
    """
    clasificar = _clasificador()
    if clasificar is None:
        log.error("sin clasificacion de boveda en este despliegue: se escribira `secret`")
        return "secret"
    raiz = _raiz_de_bovedas(perfil)
    if raiz is None:
        log.error("trabajo sin perfil y sin %s: la ruta no se puede clasificar, "
                  "se escribira `secret`", ENV_RAIZ_BOVEDAS)
        return "secret"
    try:
        relativa = fuente.relative_to(raiz).as_posix()
        return str(clasificar(relativa).visibility)
    except Exception:  # noqa: BLE001 - NoIngerible, fuera de la boveda, etc.
        log.warning("la ruta de la fuente no se pudo clasificar: se escribira `secret`")
        return "secret"


def _visibilidad_inicial(valor: Any, fuente: Path, perfil: Optional[Path]) -> Optional[str]:
    """La visibilidad que la carpeta asigno a la fuente, o `None` si no vale.

    FAIL-CLOSED POR CONSTRUCCION: solo pasa un nivel del vocabulario cerrado
    del writer (`player`, `narrator`, `secret`, `reference`). Ausente, vacia o
    desconocida se trata como NO DECLARADA, y entonces el writer estampa
    `secret` con `visibility_source=default_fail_closed`, como hasta hoy. Un
    valor raro nunca se convierte en algo mas visible que `secret`.

    Y NO SE CONFIA EN EL TRABAJO: la visibilidad declarada se contrasta con la
    que la tabla de la boveda da a la RUTA de la fuente, con la misma
    autoridad que uso el catalogo. Si no coinciden, gana la mas restrictiva.
    """
    if valor is None:
        return None
    if not (isinstance(valor, str) and valor in NIVELES_INICIALES):
        log.warning("visibilidad inicial desconocida en el trabajo (%r): se trata "
                    "como no declarada y se escribira `secret`", valor)
        return None
    de_la_ruta = _visibilidad_de_la_ruta(fuente, perfil)
    if de_la_ruta == valor:
        return valor
    mas_restrictiva = max((valor, de_la_ruta), key=lambda v: _RESTRICCION.get(v, 3))
    log.warning("el trabajo declara la visibilidad %r y la ruta de la fuente da %r: "
                "se escribira la mas restrictiva, %r", valor, de_la_ruta, mas_restrictiva)
    return mas_restrictiva


def _sesion_de_revelacion(valor: Any, partida_id: Optional[str]) -> Optional[int]:
    """La sesion de revelacion DECLARADA, validada. Nunca se deduce.

    * Sin sesion: `None`, tal cual. Con partida, el NUCLEO la exige y falla
      cerrado (`PLAN_SESION_NO_DECLARADA` -> `PARTIDA_SIN_SESION_DECLARADA`).
      No se adelanta aqui a proposito: que ese rojo lo dé el motor es lo que
      demuestra que la partida LLEGA al motor (si no llegara, la ingesta
      terminaria «bien» en capa juego). La carpeta `sesion-NN` es
      procedencia, no revelacion (docs/90 §7 ter), y aqui no se mira.
    * Con un valor que no es un entero >= 0 (un booleano tampoco lo es):
      `SESION_DE_REVELACION_INVALIDA`, antes de abrir el grafo.
    * Sesion valida SIN partida: `SESION_DE_REVELACION_SIN_PARTIDA`. No se
      descarta en silencio (quien la escribio creeria que cuenta) ni sale como
      «paquete invalido».
    """
    if valor is None:
        return None
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        log.error("sesion de revelacion invalida en el trabajo: %r", valor)
        raise IngestV3Error("SESION_DE_REVELACION_INVALIDA")
    if partida_id is None:
        raise IngestV3Error("SESION_DE_REVELACION_SIN_PARTIDA")
    return valor


#: La regla UNICA de «que carpeta es un juego y cual esta repetido» vive en el
#: visor (`viewer/app/boveda_juegos.py`, solo biblioteca estandar). El worker
#: no tiene el visor instalado, asi que la carga POR RUTA, desde la misma
#: release; no la copia, que seria una segunda regla.
_BOVEDA_JUEGOS = (
    Path(__file__).resolve().parents[4] / "viewer" / "app" / "boveda_juegos.py"
)


def _boveda_juegos():
    spec = importlib.util.spec_from_file_location("_s9k_boveda_juegos", _BOVEDA_JUEGOS)
    if spec is None or spec.loader is None:
        raise ImportError(str(_BOVEDA_JUEGOS))
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _revalidar_juego(fuente: Path, perfil: Optional[Path], workspace: Optional[str]) -> None:
    """M-1 / N-4: el juego del trabajo sigue siendo un juego de la boveda.

    Entre que el panel encola y el worker recoge pueden pasar cosas: que el
    perfil cambie de juego, que la carpeta deje de ser de juego o que otra
    carpeta pase a declarar el mismo (N-4). Se revalida SIEMPRE, sin depender
    de que el worker tenga `S9K_VAULT_ROOT` en su entorno (en un despliegue
    estandar no lo tiene): la raiz se DERIVA de las rutas del trabajo.

    * El perfil tiene que declarar EXACTAMENTE el juego del trabajo.
    * Boveda PLANA (la fuente esta junto al perfil, `S9K_INGEST_SOURCES_DIR`):
      un solo perfil, no hay carpetas que puedan repetir juego.
    * Arbol de bovedas (cualquier otro caso): EL JUEGO LO DA EL PERFIL. La
      carpeta del perfil tiene que ser una carpeta de juego
      (`boveda_juegos.es_carpeta_de_juego`), y su juego no puede estar repetido
      en la raiz, que es `perfil.parent.parent`. Donde este la FUENTE no
      decide el juego: decide su visibilidad, y una fuente que la tabla de la
      boveda no clasifica (fuera de la carpeta del juego, por ejemplo) se
      ingiere como `secret` (P4, `_visibilidad_de_la_ruta`), no se rechaza.
    * Si no se puede decidir (la regla no se puede cargar), falla CERRADO:
      `JUEGO_NO_DISPONIBLE`, y lo dice en el log.
    * SIN PERFIL (carpeta de juego sin perfil, `docs/89` §2: un juego es su
      carpeta): ver `_revalidar_juego_sin_perfil`. La raiz ya no se puede
      derivar del perfil: se usa la DECLARADA (`S9K_VAULT_ROOT`).

    Un trabajo sin juego declarado sigue el camino de siempre (lo rechaza el
    motor). Un perfil que no declara juego tambien: no se adelanta aqui el
    rechazo del motor (`SOURCE_PACKAGE_INVALID`), que sigue ocurriendo y con
    su codigo; se deja escrito en el log por que no se revalida.
    """
    if not workspace:
        return
    try:
        boveda = _boveda_juegos()
    except Exception as exc:  # noqa: BLE001 - sin la regla no se puede revalidar
        log.error("no se pudo cargar la regla de juegos de la boveda: %s",
                  type(exc).__name__)
        raise IngestV3Error("JUEGO_NO_DISPONIBLE") from exc
    if perfil is None:
        _revalidar_juego_sin_perfil(boveda, fuente, workspace)
        return
    try:
        declarado = boveda.workspace_declarado(perfil)
    except (OSError, ValueError):
        log.warning("el perfil no declara juego: lo rechaza el motor con su codigo")
        return
    if declarado != workspace:
        log.error("el perfil declara otro juego que el del trabajo")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")

    carpeta = perfil.parent
    if fuente.parent == carpeta:
        # Boveda plana: un solo perfil y sus fuentes al lado.
        return
    if not boveda.es_carpeta_de_juego(carpeta):
        log.error("la carpeta del perfil no es una carpeta de juego (empieza por "
                  "«_» o «.», o es un enlace simbolico)")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")
    if workspace in boveda.repetidos(carpeta.parent):
        log.error("dos carpetas de la boveda declaran el juego del trabajo")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")


def _revalidar_juego_sin_perfil(boveda: Any, fuente: Path, workspace: str) -> None:
    """El juego de un trabajo SIN perfil: el de la carpeta de la fuente.

    * La raiz es la DECLARADA (`S9K_VAULT_ROOT`); sin ella no se sabe de que
      carpeta de juego es la fuente y se falla cerrado.
    * La fuente tiene que colgar de una carpeta de juego de esa raiz
      (`boveda_juegos.es_carpeta_de_juego`: ni `_plantilla`, ni ocultas, ni
      enlaces).
    * Esa carpeta tiene que seguir SIN perfil (si ahora lo tiene, manda el
      perfil y el trabajo se encolo sin el: se vuelve a encolar) y su nombre
      tiene que ser exactamente el juego del trabajo
      (`boveda_juegos.workspace_de_carpeta`).
    * N-4: el juego no puede estar repetido en la raiz.
    """
    raiz = _raiz_declarada()
    if raiz is None:
        log.error("trabajo sin perfil y sin %s en el entorno del worker: no se "
                  "puede saber de que carpeta de juego es la fuente", ENV_RAIZ_BOVEDAS)
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")
    try:
        relativa = fuente.relative_to(raiz)
    except ValueError:
        log.error("trabajo sin perfil con la fuente fuera de la raiz de bovedas")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE") from None
    if len(relativa.parts) < 2:
        log.error("trabajo sin perfil con la fuente fuera de una carpeta de juego")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")
    carpeta = raiz / relativa.parts[0]
    if not boveda.es_carpeta_de_juego(raiz / carpeta.name):
        log.error("la carpeta de la fuente no es una carpeta de juego (empieza por "
                  "«_» o «.», o es un enlace simbolico)")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")
    if boveda.tiene_perfil(carpeta):
        log.error("la carpeta de la fuente tiene ahora perfil y el trabajo se encolo "
                  "sin el: manda el perfil, hay que volver a encolarlo")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")
    try:
        declarado = boveda.workspace_de_carpeta(carpeta)
    except (OSError, ValueError):
        log.error("la carpeta de la fuente no declara juego")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE") from None
    if workspace != declarado:
        log.error("la carpeta de la fuente es otro juego que el del trabajo")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")
    if workspace in boveda.repetidos(raiz):
        log.error("dos carpetas de la boveda declaran el juego del trabajo")
        raise IngestV3Error("JUEGO_NO_DISPONIBLE")


def handle_ingest_v3(payload: dict, *, job_id: Optional[str] = None,
                     cola: Optional[str] = None) -> dict:
    """Ejecuta una ingesta V3 en dry-run y devuelve el resultado, ya resumido.

    `cola` (la pone el worker: su `jobs.db`) activa, con carril semantico, la
    ESCRITURA PROGRESIVA por fragmentos (`jobs.progreso`,
    `knowledge_v3.pipeline.por_lotes`). Sin ella, la corrida de siempre.

    `payload` lo construye el panel al encolar, no el operador:

        source_path   ruta de la fuente resuelta por el catalogo del servidor
        profile_path  perfil del workspace. AUSENTE (o `None`) en una carpeta
                      de juego SIN perfil (`docs/89` §2): el juego es el
                      nombre de la carpeta y el motor recibe el perfil neutro
                      por defecto (`boveda_juegos.perfil_por_defecto`).
        catalog_path  catalogo de entidades (opcional)
        workspace     ambito, derivado del perfil de la boveda
        partida_id    partida, DERIVADA DE LA RUTA por la clasificacion de la
                      boveda. Viaja explicita: no se codifica dentro de
                      `collection_id` ni se adivina aqui.
        visibility    visibilidad INICIAL propuesta por la carpeta (docs/89 §3).
                      P4: llega hasta el writer, que la estampa en todo lo que
                      escribe. NO es `known_by` y no concede nada. Ausente o
                      desconocida -> no declarada -> `secret`.
        known_from_session
                      sesion de REVELACION que declaro una persona en el
                      formulario (A20/H-07). Obligatoria con partida; nunca se
                      deriva de la carpeta `sesion-NN`.
        source_title  nombre humano de la fuente, para el acuse del panel
    """
    payload = payload or {}
    fuente = _ruta(payload.get("source_path"), campo="source_path")
    perfil_crudo = payload.get("profile_path")
    perfil: Optional[Path] = (
        _ruta(perfil_crudo, campo="profile_path") if perfil_crudo else None)
    catalogo_crudo = payload.get("catalog_path")
    catalogo = Path(str(catalogo_crudo)) if catalogo_crudo else None
    workspace: Optional[str] = payload.get("workspace") or None
    # LA PARTIDA LLEGA HASTA EL MOTOR. `run_ingest` ya la aceptaba
    # (`partida_id=...`); lo que faltaba era que el alta de producto la
    # trajera. Un payload sin partida sigue siendo capa juego, como hasta hoy.
    partida_id: Optional[str] = payload.get("partida_id") or None
    # A20/H-07. LA SESION DE REVELACION, tal y como la declaro una persona en
    # el formulario. Un valor que no es una sesion, o una sesion sin partida,
    # se rechaza ya; su AUSENCIA con partida la rechaza el motor (ver
    # `_sesion_de_revelacion`).
    known_from_session = _sesion_de_revelacion(
        payload.get("known_from_session"), partida_id)

    # FALLO CERRADO ANTES DE EMPEZAR: una fuente que no esta, o que no es un
    # fichero, es un paquete invalido. Se dice con el codigo estable; la ruta
    # que no existe se queda en el log.
    if not fuente.is_file():
        log.error("fuente ausente o no es un fichero: %s", fuente)
        raise IngestV3Error("SOURCE_PACKAGE_INVALID")
    if perfil is None and not workspace:
        # Sin perfil, el juego solo puede venir del trabajo (y se revalida
        # contra la carpeta). Sin ninguno de los dos no hay paquete.
        log.error("trabajo sin perfil y sin juego declarado")
        raise IngestV3Error("SOURCE_PACKAGE_INVALID")
    if perfil is not None and not perfil.is_file():
        log.error("perfil ausente o no es un fichero: %s", perfil)
        raise IngestV3Error("SOURCE_PACKAGE_INVALID")
    # M-1 / N-4: el juego del trabajo se REVALIDA antes de ingerir: puede haber
    # dejado de ser un juego de la boveda desde que el panel lo encolo.
    _revalidar_juego(fuente, perfil, workspace)

    # P4. LA VISIBILIDAD DE LA CARPETA LLEGA AL MOTOR. Antes se quedaba en el
    # payload y todo se escribia `secret`. Ausente o desconocida se trata como
    # NO DECLARADA (`secret`), y la declarada se contrasta con la ruta: gana la
    # mas restrictiva. Fail-closed en los dos sentidos.
    visibility = _visibilidad_inicial(payload.get("visibility"), fuente, perfil)
    # ACEPTACION AUTOMATICA: lo DECLARADO por el trabajo y lo que da la TABLA de
    # la ruta, para que la politica exija que coincidan. Solo se informa en el
    # resultado; no cambia lo que se escribe.
    declarada = payload.get("visibility") if isinstance(payload.get("visibility"), str) else None
    visibilidad_verificada = {
        "declarada": declarada,
        "ruta": _visibilidad_de_la_ruta(fuente, perfil) if declarada is not None else None,
        "aplicada": visibility,
    }

    # EL ALMACEN DE DECISIONES HUMANAS, ANTES DE GASTAR NADA (C1 · H-18).
    #
    # Con la ruta declarada, un almacen ausente / sin permisos / corrupto / ajeno
    # termina la corrida FAILED con un codigo y SIN publicar paquete: seguir
    # volveria a proponer lo que una persona ya resolvio, y el job saldria
    # «completo». La causa concreta (sin rutas) se registra en el log.
    _exigir_almacen_de_decisiones()

    # TAMANO MAXIMO (P2-1). El catalogo ya no ofrece una fuente mas grande, pero
    # el fichero puede crecer entre el listado y la corrida: se vuelve a mirar.
    _exigir_tamano_maximo(fuente)

    # LA CORRIDA, EN UN PROCESO HIJO CON PLAZO Y TOPE DE MEMORIA (P2-1). Ver
    # `jobs/limites.py`: si el hijo se cuelga --incluso en codigo nativo-- el
    # padre lo mata al vencer el plazo y la cola sigue; si agota la memoria, el
    # fallo es del servidor y se dice asi, no como un defecto del documento.
    segundos = limites.max_segundos()
    memoria_mb = limites.max_memoria_mb()
    raiz = _raiz(payload, job_id)
    antes = (_fragmentos_registrados(cola, raiz) if cola and job_id else 0)
    try:
        tipo, carga = limites.ejecutar_aislado(
            lambda: _ingerir_en_el_hijo(
                fuente, perfil, catalogo, workspace, partida_id, payload, job_id,
                known_from_session, visibility, cola=cola,
                visibilidad_verificada=visibilidad_verificada),
            segundos=segundos,
            memoria_mb=memoria_mb,
            # Lo que el hijo deja a medias si lo paran (`review_export` escribe
            # el paquete en un `.review-<pid>-*.tmp` y lo renombra): el padre
            # retira SOLO los que llevan el pid de SU hijo. `{pid}` lo rellena
            # `limites` con el del hijo; nunca toca el de otro exportador.
            temporales=[(default_proposals_dir(), ".review-{pid}-*.tmp")],
        )
    except limites.TiempoAgotado as exc:
        log.error("ingesta detenida por tiempo para %s: %s", fuente, exc)
        detalle = f"limite de {exc.segundos} segundos"
        # LO HECHO NO SE PIERDE. Si el hijo dejo fragmentos terminados antes de
        # que lo pararan (ya entregados a la aceptacion automatica), el
        # documento CONTINUA en otro trabajo que salta esos fragmentos. Sin
        # avance no se encola nada: seria un bucle.
        if cola and job_id and _fragmentos_registrados(cola, raiz) > antes:
            siguiente = _encolar_continuacion(
                cola, _workspace_de_la_cola(cola, job_id, workspace), payload, raiz)
            if siguiente:
                detalle += "; lo hecho se conserva y el resto continua en otro trabajo"
        raise IngestV3Error("INGEST_TIEMPO_AGOTADO", detalle) from exc
    except limites.RecursosAgotados as exc:
        log.error("ingesta sin recursos para %s: %s (tope %s MB)", fuente, exc,
                  memoria_mb)
        raise IngestV3Error("INGEST_RECURSOS_AGOTADOS") from exc
    except limites.FalloDelHijo as exc:
        log.error("ingesta fallida para %s: %s", fuente, exc)
        raise IngestV3Error("INGEST_FAILED") from exc
    if tipo == "fallo":
        codigo, detalle = carga
        raise IngestV3Error(codigo, detalle)
    if isinstance(carga, dict):
        carga = {**carga, "visibilidad": visibilidad_verificada}
    return carga


#: Tamano maximo de una fuente, en MB. MISMA variable y MISMO defecto que el
#: catalogo del visor (`viewer/app/sources_catalog.py`); una prueba compara los
#: dos defectos. Un valor invalido usa el defecto: el tope no se apaga.
ENV_MAX_FICHERO_MB = "S9K_INGEST_MAX_FILE_MB"
DEFECTO_MAX_FICHERO_MB = 256


def max_fichero_mb() -> int:
    crudo = os.environ.get(ENV_MAX_FICHERO_MB)
    try:
        valor = int(str(crudo).strip()) if crudo is not None else 0
    except ValueError:
        valor = 0
    return valor if valor > 0 else DEFECTO_MAX_FICHERO_MB


def _exigir_tamano_maximo(fuente: Path) -> None:
    tope = max_fichero_mb()
    try:
        tamano = fuente.stat().st_size
    except OSError as exc:
        log.error("no se pudo medir la fuente %s", fuente, exc_info=exc)
        raise IngestV3Error("SOURCE_PACKAGE_INVALID") from exc
    if tamano > tope * 1024 * 1024:
        log.error("fuente %s de %s bytes por encima del tope de %s MB", fuente,
                  tamano, tope)
        raise IngestV3Error(
            "FUENTE_DEMASIADO_GRANDE",
            f"pesa {tamano // (1024 * 1024)} MB y el maximo es {tope} MB",
        )


def _perfil_por_defecto(workspace: Optional[str]) -> dict:
    """`boveda_juegos.perfil_por_defecto`, la MISMA plantilla que el alta."""
    try:
        return _boveda_juegos().perfil_por_defecto(workspace)
    except Exception as exc:  # noqa: BLE001 - sin la regla no hay perfil
        log.error("no se pudo cargar el perfil por defecto: %s", type(exc).__name__)
        raise IngestV3Error("JUEGO_NO_DISPONIBLE") from None


def _carril_semantico(fuente: Path, visibility: Optional[str], *,
                      fraccion: Optional[float] = None):
    """El carril semantico de ESTA corrida, desde el almacen de proveedores.

    `fraccion`: la parte del plazo del trabajo que pueden gastar las llamadas
    (defecto `semantica.FRACCION_DEL_PLAZO`; 1.0 por fragmentos, donde la
    parada limpia entre fragmentos ya reserva el margen final).

    Lo RESERVADO (visibilidad no publica o no declarada) sin proveedor local
    admisible falla con `IA_RESERVADO_SIN_PROVEEDOR_LOCAL`, y con el local bajo
    carga tras la espera con `IA_LOCAL_BAJO_CARGA_RESERVADO` (reintentable): en
    ningun caso se degrada a un proveedor remoto.
    """
    from knowledge_v3.providers import cadena  # noqa: PLC0415

    try:
        tamano = fuente.stat().st_size
    except OSError:
        tamano = None
    try:
        return semantica.carril_para_la_ingesta(
            presupuesto_s=limites.max_segundos() * (
                semantica.FRACCION_DEL_PLAZO if fraccion is None else float(fraccion)),
            visibilidad=visibility, tamano_bytes=tamano)
    except cadena.SinProveedorLocal:
        log.error("contenido reservado sin proveedor local admisible: no se envia fuera")
        raise IngestV3Error("IA_RESERVADO_SIN_PROVEEDOR_LOCAL") from None
    except cadena.LocalBajoCargaReservado:
        log.warning("contenido reservado con el servidor local bajo carga: se reintentara")
        raise IngestV3Error("IA_LOCAL_BAJO_CARGA_RESERVADO") from None


#: Tope de trabajos de CONTINUACION de un mismo documento (corta un bucle que
#: no avanza). Variable del worker; invalido o <= 0 = defecto.
ENV_MAX_CONTINUACIONES = "S9K_INGEST_MAX_CONTINUACIONES"
DEFECTO_MAX_CONTINUACIONES = 20


def max_continuaciones() -> int:
    crudo = os.environ.get(ENV_MAX_CONTINUACIONES)
    try:
        valor = int(str(crudo).strip()) if crudo is not None else 0
    except ValueError:
        valor = 0
    return valor if valor > 0 else DEFECTO_MAX_CONTINUACIONES


def _fragmentos_registrados(cola: str, raiz: str) -> int:
    from jobs.progreso import fragmentos_registrados  # noqa: PLC0415

    return fragmentos_registrados(cola, raiz)


def _raiz(payload: dict, job_id: Optional[str]) -> str:
    """La identidad del DOCUMENTO a traves de sus continuaciones."""
    raiz = payload.get("raiz")
    return str(raiz) if isinstance(raiz, str) and raiz.strip() else str(job_id or "")


def _workspace_de_la_cola(cola: str, job_id: str, respaldo: Optional[str]) -> str:
    try:
        fila = job_store.get_job(job_id, db_path=cola) or {}
    except Exception:  # noqa: BLE001
        fila = {}
    return str(fila.get("workspace") or respaldo or "")


def _encolar_continuacion(cola: Optional[str], workspace: str, payload: dict,
                          raiz: str) -> Optional[str]:
    """Encola el trabajo que CONTINUA un documento a medias, o `None`.

    Mismo payload (los fragmentos hechos se saltan por su marca) mas `raiz` y
    el numero de continuacion; pasado el tope no se encola (se dice en el log
    y en el acuse).
    """
    if not cola or not workspace:
        return None
    numero = int(payload.get("continuacion") or 0) + 1
    if numero > max_continuaciones():
        log.error("documento %s: tope de %s continuaciones alcanzado; no se encola otra",
                  raiz, max_continuaciones())
        return None
    try:
        return job_store.create_job(
            workspace, job_type=JOB_TYPE,
            payload={**payload, "raiz": raiz, "continuacion": numero},
            source_path=payload.get("source_path"), db_path=cola)
    except Exception:  # noqa: BLE001 - se dice en el acuse; el trabajo no se pierde
        log.exception("no se pudo encolar la continuacion de %s", raiz)
        return None


def _control_de_fragmentos(cola: str, job_id: str, payload: dict,
                           workspace: Optional[str], carril: Any, fuente: Path,
                           visibilidad_verificada: dict):
    """El control de `por_lotes` para ESTE trabajo (ver `jobs.progreso`)."""
    from knowledge_v3.pipeline.por_lotes import episodios_por_lote  # noqa: PLC0415

    from jobs.progreso import ControlDeLaCola  # noqa: PLC0415

    cliente = getattr(carril, "cliente", None)
    proveedor = getattr(cliente, "provider", None)
    proveedor = getattr(proveedor, "value", proveedor) or "ollama"
    modelo = (getattr(cliente, "model", None)
              or getattr(getattr(cliente, "config", None), "model", None))
    titulo = payload.get("source_title") or None

    def _de_un_lote(informe: dict, lote_id: str, numero: int, total: int) -> dict:
        resultado = _resultado(informe, carril, payload, lote_id, fuente, registrar=False)
        resultado["visibilidad"] = dict(visibilidad_verificada)
        if titulo:
            resultado["source_title"] = "%s · fragmento %d/%d" % (titulo, numero, total)
        return resultado

    return ControlDeLaCola(
        cola=cola, job_id=job_id, raiz=_raiz(payload, job_id),
        workspace=_workspace_de_la_cola(cola, job_id, workspace),
        payload=payload, plazo_s=limites.max_segundos(),
        episodios_por_lote=episodios_por_lote(), resultado_de_un_lote=_de_un_lote,
        proveedor=str(proveedor), modelo=str(modelo) if modelo else None)


def _ingerir_en_el_hijo(fuente, perfil, catalogo, workspace, partida_id, payload,
                        job_id, known_from_session, visibility, cola=None,
                        visibilidad_verificada=None) -> tuple:
    """Lo que corre en el hijo. Devuelve algo PEQUENO y serializable.

    `("ok", resultado)` o `("fallo", (codigo, detalle))`. El informe entero de
    la corrida no cruza al padre: solo el resultado ya resumido.
    """
    try:
        return ("ok", _ingerir(fuente, perfil, catalogo, workspace, partida_id,
                               payload, job_id, known_from_session, visibility,
                               cola=cola, visibilidad_verificada=visibilidad_verificada))
    except IngestV3Error as exc:
        return ("fallo", (exc.code, exc.detail))


def _ingerir(fuente: Path, perfil: Path, catalogo: Optional[Path],
             workspace: Optional[str], partida_id: Optional[str], payload: dict,
             job_id: Optional[str], known_from_session: Optional[int],
             visibility: Optional[str], cola: Optional[str] = None,
             visibilidad_verificada: Optional[dict] = None) -> dict:
    """La corrida y su resumen. Se ejecuta en el proceso hijo de `limites`.

    `known_from_session` y `visibility` llegan YA VALIDADOS por el padre
    (`_sesion_de_revelacion`, `_visibilidad_inicial`, P4): el hijo no vuelve
    a leer el payload para ellos.
    """
    # LA OBSERVACION SE ABRE ANTES DE EXTRAER, Y FALLA CERRADO.
    #
    # Va aqui, despues de validar el paquete de la fuente y antes de gastar una
    # corrida: si el grafo no se puede mirar, esta ingesta no puede producir un
    # plan proyectable y no tiene sentido empezarla.
    # EL EXTRACTOR SEMANTICO, DESDE EL ALMACEN DE PROVEEDORES (Encargo D). Se
    # construye AQUI, en el hijo: su presupuesto de tiempo cuenta desde el
    # arranque de la corrida y es una fraccion del plazo del trabajo. La
    # configuracion es la de la web (sembrada una vez desde `S9K_OLLAMA_*`), y la
    # VISIBILIDAD del trabajo viaja hasta el resolver: lo reservado no sale a un
    # remoto ni como recambio ni bajo carga. Si falla cerrado, la conexion de
    # observacion se cierra antes de propagar el codigo.
    driver_lectura = _driver_de_observacion()
    # ESCRITURA PROGRESIVA (carril B): con la cola del worker, la identidad del
    # trabajo y el carril semantico, la corrida va POR FRAGMENTOS
    # (`por_lotes`): cada uno se acepta y escribe mientras el resto sigue, y el
    # semantico puede usar el plazo ENTERO (la parada limpia entre fragmentos
    # deja el margen final). Sin cola (llamada directa, pruebas, CLI) o sin
    # carril, la corrida es la de siempre.
    por_fragmentos = bool(cola and job_id)
    try:
        carril = _carril_semantico(fuente, visibility,
                                   fraccion=1.0 if por_fragmentos else None)
    except IngestV3Error:
        driver_lectura.close()
        raise
    control = None
    if por_fragmentos and carril is not None:
        control = _control_de_fragmentos(
            cola, job_id, payload, workspace, carril, fuente,
            visibilidad_verificada or {})
    try:
        report = run_ingest(
            fuente,
            profile_path=perfil,
            # SIN PERFIL (carpeta de juego sin perfil): el perfil NEUTRO por
            # defecto, solo identificador y plantilla; ningun dato de juego.
            # Solo viaja cuando hace falta: con perfil la llamada es la de
            # siempre.
            **({"profile_doc": _perfil_por_defecto(workspace)} if perfil is None else {}),
            # Igual que el perfil: el cliente SOLO viaja si hay carril. Sin
            # `S9K_OLLAMA_URL` la llamada al nucleo es la de siempre.
            **({"ollama_client": carril.cliente} if carril is not None else {}),
            # Con carril, los parrafos viajan AGRUPADOS: cada episodio cuesta
            # una llamada al modelo (`multimodal.agrupacion`).
            **({"caracteres_por_episodio": CARACTERES_POR_EPISODIO}
               if carril is not None else {}),
            # Igual: los fragmentos SOLO viajan si hay control (ver arriba).
            **({"lotes": control} if control is not None else {}),
            catalog_path=catalogo,
            workspace=workspace,
            partida_id=partida_id,
            known_from_session=known_from_session,
            visibility=visibility,
            # DRY-RUN EXPLICITO. `apply=False` es el defecto de `run_ingest`,
            # y aun asi se escribe: el corte que active la escritura tendra que
            # cambiar esta linea, que es donde se mira.
            #
            # Y es la UNICA linea que gobierna la escritura. `run_ingest` hace
            # `writer_driver=driver if apply else None`: con `apply=False` el
            # writer no ve el driver de abajo, por mucho que la conexion exista.
            apply=False,
            # SOLO LECTURA. Este driver entra para UNA cosa --la consulta del
            # catalogo del workspace-- y es lo que pone `observed=True` en las
            # anclas del sobre. No es una autorizacion de escritura y no la
            # concede: la escritura la decide `apply`, en la linea de arriba.
            driver=driver_lectura,
            # La identidad de la corrida, tal y como la puso la cola (NO el
            # payload). Es lo que ata las propuestas exportadas a ESTE job.
            job_id=job_id or None,
        )
    except IngestV3Error:
        # YA TRADUCIDA. Si `run_ingest` deja salir un codigo de este handler
        # --hoy no lo hace, pero la rama de abajo lo convertiria en
        # `INGEST_FAILED`-- se respeta tal cual: volver a traducirlo cambiaria
        # un motivo exacto por uno generico, que es el rojo por la causa
        # equivocada del que este corte va.
        raise
    except (MemoryError, RecursionError):
        # FALLO DEL SERVIDOR, NO DEL DOCUMENTO (P3-1). Sube sin traducir hasta
        # `limites`, que lo devuelve como `INGEST_RECURSOS_AGOTADOS`. Si cayera
        # en la rama de abajo saldria `INGEST_FAILED`, o peor, `PDF_ILEGIBLE`:
        # un defecto permanente del fichero que nadie ha demostrado.
        raise
    except Exception as exc:
        # TODA excepcion del nucleo se traduce. `PipelineError` en particular
        # trae la ruta del fichero dentro del mensaje (medido:
        # `f"{path}: fichero vacio; no hay fuente que ingerir"`), asi que
        # dejarla propagar la escribiria en `error_message` del job, de donde
        # el panel podria acabar sacandola.
        log.exception("ingesta fallida para %s", fuente)
        nombre = type(exc).__name__
        # DIAGNOSTICO EXACTO, no "paquete invalido". El motor falla cerrado con
        # `PLAN_SESION_NO_DECLARADA` cuando el ambito es de partida y no hay
        # sesion de revelacion. Traducirlo a SOURCE_PACKAGE_INVALID mandaria al
        # operador a revisar un fichero que esta perfectamente bien.
        if nombre == "ReviewDecisionsError":
            # Defensa en profundidad: lo normal es que lo cace la comprobacion
            # previa; esto cubre una carrera (el almacen se rompe a mitad).
            if getattr(exc, "causa", None) == "SIN_PERMISOS":
                raise IngestV3Error("REVIEW_STORE_PERMISSIONS") from exc
            raise IngestV3Error("REVIEW_STORE_UNAVAILABLE") from exc
        if nombre == "PipelineError" and "PLAN_SESION_NO_DECLARADA" in str(exc):
            raise IngestV3Error("PARTIDA_SIN_SESION_DECLARADA") from exc
        # EL PDF, POR SU CODIGO Y NO POR SU PROSA. `run_ingest` lo declara en
        # `PipelineError.code` (la prosa lleva el nombre del fichero). Sin esta
        # rama caeria en `SOURCE_PACKAGE_INVALID`, que manda a revisar el
        # perfil y el catalogo cuando lo que falla es el documento.
        codigo_pdf = getattr(exc, "code", None)
        if nombre == "PipelineError" and codigo_pdf in _CODIGOS_PDF:
            raise IngestV3Error(codigo_pdf) from exc
        # F-1/F-3/F-5: imagen, OCR e interpretacion visual, por su CODIGO.
        if nombre == "PipelineError" and codigo_pdf in _CODIGOS_OCR:
            raise IngestV3Error(codigo_pdf) from exc
        # La politica de proveedores de la via visual, dicha por el adaptador
        # (comprobacion posterior al resultado): mismo codigo que la previa.
        if (nombre == "NormalizationError"
                and getattr(exc, "reason_code", None) == "EXTERNAL_PROVIDER_NOT_ALLOWED"):
            raise IngestV3Error("PROVEEDOR_EXTERNO_NO_PERMITIDO") from exc
        # El ADAPTADOR (no la comprobacion previa) dice que el PDF no se puede
        # abrir o que no se puede leer ninguna pagina. Una pagina rota suelta ya
        # no llega aqui (P2-4: se marca y el libro sigue). Es el mismo defecto
        # del fichero, no un fallo generico del servidor.
        motivo = getattr(exc, "reason_code", None)
        if nombre == "NormalizationError" and fuente.suffix.lower() == ".pdf":
            if motivo == "PASSWORD_REQUIRED":
                raise IngestV3Error("PDF_CON_CONTRASENA") from exc
            if motivo == "ENCRYPTION_UNSUPPORTED":
                raise IngestV3Error("PDF_CIFRADO_NO_SOPORTADO") from exc
            if motivo in {"CORRUPT_SOURCE", "EMPTY_SOURCE"}:
                raise IngestV3Error("PDF_ILEGIBLE") from exc
        if nombre in {"PipelineError", "FileNotFoundError", "ValueError",
                      "UnicodeDecodeError", "JSONDecodeError"}:
            raise IngestV3Error("SOURCE_PACKAGE_INVALID") from exc
        raise IngestV3Error("INGEST_FAILED") from exc
    finally:
        # LA CONEXION SE CIERRA PASE LO QUE PASE. Un job que falla no puede
        # dejar una sesion abierta contra el grafo: el worker es un proceso
        # largo y las iria acumulando corrida a corrida.
        try:
            driver_lectura.close()
        except Exception:  # noqa: BLE001 - cerrar no puede tapar el desenlace
            log.warning("no se pudo cerrar el driver de observacion",
                        exc_info=True)

    resultado = _resultado(report, carril, payload, job_id, fuente)
    por_lotes = report.get("por_lotes")
    if control is not None and isinstance(por_lotes, dict):
        # LO QUE SE HIZO POR FRAGMENTOS, Y SI QUEDA ALGO: el agregado de este
        # intento, el progreso publicado y, si el plazo no dio para todo, el
        # trabajo que CONTINUA (los fragmentos hechos no se rehacen).
        resultado["por_lotes"] = dict(por_lotes)
        resultado["progreso"] = control.ultimo_estado
        if por_lotes.get("estado") == "PARCIAL":
            siguiente = _encolar_continuacion(cola, control.workspace, payload, control.raiz)
            resultado["continuacion"] = siguiente
            resultado["message"] = (
                "Procesados %s de %s fragmentos; lo hecho ya se ha entregado a la "
                "aceptacion automatica. %s " % (
                    por_lotes.get("hechos"), por_lotes.get("total"),
                    "El resto continua en otro trabajo de la cola." if siguiente else
                    "NO se ha podido encolar la continuacion: reintenta este trabajo "
                    "(los fragmentos hechos no se repiten).")
                + resultado["message"])
    return resultado


def _resultado(report: dict, carril: Any, payload: dict, job_id: Optional[str],
               fuente: Path, *, registrar: bool = True) -> dict:
    """El resultado publicable de UN informe: el del trabajo o el de un fragmento.

    `registrar=False` (un fragmento): las decisiones de enrutado se registran
    una vez, con el trabajo, no por fragmento.
    """
    resumen = _resumen(report)
    log.info(
        "ingesta completada: %s claims=%s assertions=%s",
        fuente, resumen.get("claims"), resumen.get("afirmaciones"),
    )
    # EL DESENLACE SE DICE ENTERO, Y CONDUCE.
    #
    # «La ingesta ha terminado correctamente» con `REVIEW=2` es cierto y
    # ENGANOSO: el operador cierra la pantalla. Cuando hay revision real, el
    # acuse lo dice en la misma frase y ofrece el enlace a SU revision — no a
    # la cola entera, sino a las propuestas de ESTA corrida.
    # EL DESENLACE, EN UNA SOLA FUNCION Y SIN HUECOS. Ver `_desenlace`.
    carencias = _carencias_publicables(report)
    # PDF CON PAGINAS ESCANEADAS: lo que no se ha leido tambien se dice, con
    # codigo estable y frase en el panel (`panel_errors.CARENCIAS`).
    if resumen.get("paginas_sin_texto_no_leidas"):
        carencias.append("PDF_PAGINAS_SIN_TEXTO")
    if resumen.get("paginas_ilegibles_no_leidas"):
        carencias.append("PDF_PAGINAS_ILEGIBLES")
    # F-3: si quedan paginas sin texto y el OCR NO estaba instalado, la causa
    # no es la pagina: es el servidor. Se dice aparte.
    ocr = report.get("ocr") if isinstance(report.get("ocr"), dict) else {}
    if ((resumen.get("paginas_sin_texto_no_leidas")
         or resumen.get("paginas_de_imagen_sin_ocr"))
            and ocr.get("disponible") is False):
        carencias.append("PDF_PAGINAS_SIN_OCR")
    # Lo que el OCR NO leyo por un FALLO, y lo que no se leyo por el tope:
    # cada uno con su codigo, nunca como «sin texto».
    if resumen.get("paginas_con_fallo_de_ocr"):
        carencias.append("PDF_PAGINAS_OCR_FALLIDO")
    if resumen.get("paginas_ocr_fuera_de_tope"):
        carencias.append("PDF_PAGINAS_OCR_FUERA_DE_TOPE")
    if resumen.get("paginas_tratadas_como_ilustracion"):
        carencias.append("PDF_PAGINAS_TRATADAS_COMO_ILUSTRACION")
    # F-2: regiones que se quedaron sin recorte porque la corrida paso del tope.
    if resumen.get("regiones_sin_recorte_por_tope"):
        carencias.append("RECORTES_FUERA_DE_TOPE")
    if resumen.get("paginas_de_la_imagen_sin_texto"):
        carencias.append("IMAGEN_PAGINAS_SIN_TEXTO")
    if resumen.get("paginas_de_la_imagen_con_fallo_de_ocr"):
        carencias.append("IMAGEN_PAGINAS_OCR_FALLIDO")
    if resumen.get("paginas_de_la_imagen_fuera_de_tope"):
        carencias.append("IMAGEN_PAGINAS_FUERA_DE_TOPE")
    # F-1/F-5, P3: «hay un dibujo sin interpretar» SOLO si el proveedor ha
    # MEDIDO contenido que no es el texto leido. Si no, la frase neutra: solo
    # se ha leido el texto impreso, sin afirmar que haya algo mas.
    if resumen.get("paginas_con_contenido_visual"):
        carencias.append("IMAGEN_SIN_INTERPRETACION_VISUAL")
    elif resumen.get("peticiones_visuales_sin_proveedor"):
        carencias.append("IMAGEN_SOLO_TEXTO_IMPRESO")
    if carril is not None:
        # QUIEN PROPUSO Y SI CONTESTO. El informe del motor ya cuenta, por su
        # `provider_trace`, que proveedor y modelo produjo cada mencion y cada
        # claim; aqui se publica, junto a lo que el propio carril observo.
        resumen["extractor_semantico"] = carril.declaracion()
        # Un MAPA (proveedor · modelo · extractor -> cuantas), que es lo que el
        # acuse del panel sabe pintar como `clave=valor`.
        resumen["origen_de_las_propuestas"] = {
            "%s · %s · %s" % (fila.get("proveedor") or "sin proveedor",
                              fila.get("modelo") or "sin modelo",
                              fila.get("extractor") or "sin extractor"):
            "%s menciones, %s claims" % (fila.get("menciones", 0), fila.get("claims", 0))
            for fila in (report.get("origen_de_las_propuestas") or [])
            if isinstance(fila, dict)
        }
        # Si el carril vio caer a Ollama, se dice AUNQUE el informe no lo
        # hubiera declarado: el circuito es un hecho observado aqui.
        if carril.caido is not None and "OLLAMA_NO_DISPONIBLE" not in carencias:
            carencias.append("OLLAMA_NO_DISPONIBLE")
        # ENCARGO D: CADA DECISION DE ENRUTADO (proveedor elegido y motivo), en el
        # acuse del trabajo y en el almacen de proveedores (visible en la web).
        resumen["enrutado_ia"] = carril.decisiones()
        if carril.caido == "LOCAL_BAJO_CARGA" and "IA_LOCAL_BAJO_CARGA" not in carencias:
            carencias.append("IA_LOCAL_BAJO_CARGA")
        if registrar:
            carril.registrar(job_id)
    codigo, mensaje = _desenlace(resumen, carencias,
                                 semantico_activo=carril is not None)
    cola = report.get("cola_de_revision")
    return {
        "ok": True,
        "handler": JOB_TYPE,
        "code": codigo,
        "message": mensaje,
        # LO QUE EL MOTOR YA SABIA Y NO LLEGABA A NADIE. Cada codigo es una cosa
        # que esta corrida NO pudo hacer, dicha como tal. `[]` aqui significa
        # «el motor no declaro ninguna», no «no se miro»: si el informe no trae
        # el bloque, `_carencias_publicables` devuelve lista vacia y la pantalla
        # no pinta el apartado.
        "carencias": carencias,
        "source_title": payload.get("source_title") or None,
        "resumen": resumen,
        # El enlace se construye con la identidad de ESTA corrida. Sin
        # `job_id` no se ofrece enlace filtrado: mandar al operador a la cola
        # entera diciendole que son "sus" propuestas seria otra vez lo mismo.
        "revision": None if not cola else {
            "job_id": cola.get("job_id"),
            "workspace": cola.get("workspace"),
            "propuestas": cola.get("propuestas"),
            "proposal_ids": cola.get("proposal_ids") or [],
        },
    }
