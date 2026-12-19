"""Errores del camino de operador: CODIGO ESTABLE + FRASE ACCIONABLE.

POR QUE EXISTE ESTE MODULO
--------------------------
El reconocimiento del Slice 2 encontro dos fugas reales en el repo, que es
PUBLICO y que ya tuvo un incidente por topologia interna:

  * `ReviewError(f"paquete corrupto: {path}")` propagado tal cual como
    `detail=str(exc)` -> la ruta del servidor acaba en el navegador;
  * `f"{type(exc).__name__}: {exc}"` en el CLI -> lo mismo por otra puerta.

Y la correccion que ya aplicaban los paneles —emitir solo
`type(exc).__name__`— no filtra nada pero tampoco DICE nada: `KeyError` no le
sirve a un operador para decidir que hacer.

LA FORMA EXIGIDA, y la unica que este modulo sabe producir:

    SOURCE_PACKAGE_INVALID
    "El paquete de la fuente no es valido."

Dos mitades con dos destinatarios distintos:

  * el CODIGO es estable y es API: no cambia al reescribir el mensaje, se puede
    buscar en la documentacion y se puede correlacionar con el log del
    servidor;
  * la FRASE es para una persona, esta en castellano y dice que hacer.

LO QUE NUNCA SALE DE AQUI HACIA EL CLIENTE
------------------------------------------
Rutas, nombres de maquina, trazas, `str(exc)` y el nombre de la clase de la
excepcion. Todo eso va al LOG DEL SERVIDOR mediante `registrar`, que es la
unica funcion que toca el detalle tecnico. La separacion no es una convencion
que haya que recordar: `OperatorError` **no tiene** ningun campo que pueda
transportar el detalle tecnico hasta la plantilla.

ALCANCE, dicho explicitamente
-----------------------------
Esto se aplica al CAMINO NUEVO del Corte 1 (alta de fuente y su ejecucion). No
es un bloque de seguridad general ni reescribe los errores del resto del visor:
es la higiene de una superficie nueva que va a ensenar errores a usuarios.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger("panel.operator")

__all__ = [
    "OperatorError",
    "CATALOGO",
    "de_codigo",
    "registrar",
    "codigos_conocidos",
    "CARENCIAS",
    "carencia",
]


@dataclass(frozen=True)
class OperatorError(Exception):
    """Lo que el operador puede ver, y NADA MAS.

    No hay campo `detail`, `path`, `exception` ni `traceback`, a proposito: si
    no existe el sitio donde meter la ruta del servidor, nadie la mete "solo
    esta vez". El detalle tecnico viaja por `registrar`, hacia el log.
    """

    code: str
    message: str

    def __str__(self) -> str:  # pragma: no cover - representacion trivial
        return f"{self.code}: {self.message}"


#: Catalogo cerrado. Un codigo que no este aqui no se puede emitir.
#:
#: Las frases estan escritas para alguien que NO conoce las tripas: no nombran
#: `plan_id`, ni `workspace`, ni rutas, ni mandos de backend. Esa es la
#: definicion de USABLE que rige el Slice 2.
CATALOGO: dict[str, str] = {
    # --- eleccion de fuente ---
    "SOURCE_NOT_SELECTED":
        "No has elegido ninguna fuente. Selecciona una de la lista y vuelve a "
        "solicitar la ingesta.",
    "SOURCE_UNKNOWN":
        "La fuente elegida ya no esta disponible. Vuelve a cargar la pantalla "
        "y eligela de la lista actualizada.",
    "SOURCE_PACKAGE_INVALID":
        "El paquete de la fuente no es valido.",
    # RONDA 5 · O1. Causa PROPIA, separada de «el paquete esta roto»: aqui el
    # paquete puede estar perfecto y lo que falta es la DECLARACION de donde
    # vive la boveda. La frase dice que hacer, y lo que hay que hacer no es
    # tocar el paquete.
    "SOURCE_WORKSPACE_UNDECLARED":
        "Esta fuente no tiene workspace declarado, asi que no se sabe a que "
        "ambito pertenece el material y no se ingiere nada. Declara donde "
        "esta tu boveda poniendo S9K_VAULT_ROOT (o, sin arbol de bovedas, "
        "S9K_INGEST_SOURCES_DIR) en tu fichero .env -o en el entorno del "
        "proceso, que manda si tambien esta puesto ahi- y escribe el "
        "workspace en su perfil de operador: nadie puede adivinarlo por el "
        "nombre de la carpeta.",
    "SOURCE_CATALOG_UNAVAILABLE":
        "No se puede consultar el catalogo de fuentes en este despliegue. "
        "Avisa a quien administra el servicio.",
    "PARTIDA_SIN_SESION_DECLARADA":
        "Esta fuente pertenece a una partida, y para ingerir material de una "
        "partida hay que declarar en qué sesión se reveló. La carpeta no puede "
        "decirlo por ti: dar por supuesta una revelación sería conceder a los "
        "personajes un conocimiento que nadie declaró. Escribe la sesión en el "
        "campo «Sesión de revelación» (0 si lo saben desde el principio) y "
        "vuelve a solicitar la ingesta.",
    # P4 (A20/H-07). El dato SI se escribio, pero no es una sesion.
    "SESION_DE_REVELACION_INVALIDA":
        "La sesión de revelación indicada no es válida: tiene que ser un "
        "número entero, 0 si los personajes lo conocen desde el principio o el "
        "número de la sesión en que se revela. No se ha solicitado nada.",
    # P4 (A20/H-07). Material de todo el juego con sesion: no se descarta en
    # silencio, porque quien la escribio creeria que cuenta.
    "SESION_DE_REVELACION_SIN_PARTIDA":
        "Has indicado una sesión de revelación para una fuente que es de todo "
        "el juego, no de una partida. El material de todo el juego no depende "
        "de las sesiones de ninguna partida, así que la sesión no se usaría. "
        "Deja el campo vacío y vuelve a solicitar la ingesta. No se ha "
        "solicitado nada.",
    # --- procesar todo un juego ---
    "GAME_NOT_SELECTED":
        "No has elegido ningún juego. Selecciona uno de la lista y vuelve a "
        "pulsar «Procesar todo el juego». No se ha encolado nada.",
    "GAME_UNKNOWN":
        "Ese juego no tiene ninguna fuente disponible en este despliegue. "
        "Vuelve a cargar la pantalla y elígelo de la lista actualizada. No se "
        "ha encolado nada.",
    # --- cola de trabajos ---
    "QUEUE_UNAVAILABLE":
        "La cola de trabajos no esta disponible en este despliegue, asi que la "
        "ingesta no se ha solicitado. Avisa a quien administra el servicio.",
    "INGEST_REQUEST_FAILED":
        "No se ha podido registrar la solicitud de ingesta. No se ha empezado "
        "nada; puedes volver a intentarlo.",
    # --- sellado y aplicacion del plan revisado (Slice 2 - Apply) ---
    # UNA sola entrada para el codigo, y su frase vale para los DOS contextos
    # que lo emiten (sellar/aplicar en el panel, e ingesta en el worker). C1
    # anadio una segunda clave literal `REVIEW_STORE_UNAVAILABLE` mas abajo y,
    # en un dict, la ultima PISA a la primera en silencio: el sellado acababa
    # diciendo «No se ha ingerido nada».
    "REVIEW_STORE_UNAVAILABLE":
        "El almacen de revision (propuestas o decisiones humanas) no esta "
        "disponible en este despliegue: no existe, no es valido o la ruta "
        "declarada es incorrecta. Sin el no se sabe que hay aprobado ni que se "
        "ha decidido, asi que no se ha preparado, aplicado ni ingerido nada. "
        "Avisa a quien administra el servicio.",
    "NO_APPROVED_PROPOSALS":
        "No hay ninguna propuesta aprobada en esta ingesta, asi que no hay nada "
        "que preparar. Aprueba primero en la pantalla de revision.",
    "NO_APPLICABLE_PROPOSALS":
        "Ninguna de las propuestas aprobadas se puede llevar al conocimiento tal "
        "como esta. No se ha preparado nada; el detalle de cada una aparece en "
        "esta misma pantalla.",
    "SEAL_CONFLICT":
        "Las decisiones han cambiado mientras se preparaba lo aprobado, asi que "
        "no se ha preparado nada. Vuelve a cargar la pantalla e intentalo otra vez.",
    "PLAN_NOT_SEALED":
        "No hay nada preparado para esta ingesta. Prepara primero lo aprobado.",
    "PLAN_ALREADY_APPLIED":
        "Lo aprobado de esta ingesta ya se anadio al conocimiento. No se ha "
        "vuelto a anadir: no se duplica nada.",
    "PLAN_APPLY_IN_FLIGHT":
        "Se empezo a anadir lo aprobado y no consta como termino, asi que no se "
        "reintenta solo: hacerlo podria duplicar conocimiento. Avisa a quien "
        "administra el servicio para que compruebe que quedo escrito.",
    "PLAN_APPLY_WAITS_ROLLBACK":
        "Ahora mismo se esta deshaciendo otra ingesta de este juego, y mientras "
        "tanto no se anade nada (lo nuevo podria apoyarse en lo que se esta "
        "quitando). No se ha anadido nada: vuelve a intentarlo en un momento.",
    "ROLLBACK_PLAN_STILL_APPLYING":
        "Lo aprobado de esta ingesta se esta anadiendo ahora mismo (el proceso "
        "que lo hace sigue dando senales). No se puede deshacer algo que aun no "
        "ha terminado: vuelve en un momento.",
    "ROLLBACK_PLAN_APPLY_ORPHANED":
        "Se empezo a anadir lo aprobado de esta ingesta y el proceso que lo hacia "
        "dejo de dar senales sin que conste como termino. Desde aqui no se "
        "deshace a ciegas: avisa a quien administra el servicio para que "
        "compruebe que quedo escrito.",
    "ROLLBACK_RESULT_AFTER_RELEASE":
        "Este intento de deshacer tardo tanto en responder que el panel lo dio "
        "por interrumpido mientras seguia. Su resultado no ha cambiado el estado "
        "del plan (para no pisar otro intento), pero ha quedado registrado: "
        "revisa el estado actual antes de volver a intentarlo.",
    "ROLLBACK_WAITS_APPLY":
        "Ahora mismo se esta anadiendo al conocimiento otra ingesta de este "
        "juego, y mientras tanto no se deshace nada (podria apoyarse en lo que "
        "quieres quitar). No se ha borrado nada: vuelve a intentarlo en un "
        "momento.",
    # --- altas de entidad (Corte de altas) ---
    "ALTA_NO_SELECCIONADA":
        "No has indicado a que entidad das el visto bueno. Elige una de la "
        "lista: cada una se aprueba por separado.",
    "ALTA_DESCONOCIDA":
        "Esa entidad no esta entre las que esta ingesta dejo pendientes. "
        "Vuelve a cargar la pantalla y elige una de la lista actualizada.",
    "ALTA_SIN_TIPO":
        "Esa entidad no dice que clase de cosa es, y eso no se puede suponer. "
        "Indica de que tipo es al darle el visto bueno.",
    # --- enlace con una entidad que ya existe (RC2-05, #301) ---
    "ENLACE_NO_SELECCIONADO":
        "No has indicado que entidad existente quieres usar. Elige una de la "
        "lista: cada una se aprueba por separado.",
    "ENLACE_DESCONOCIDO":
        "Esa entidad no esta entre las que, al preparar lo aprobado, ya "
        "estaban en el conocimiento para esta ingesta. Vuelve a preparar lo "
        "aprobado y elige una de la lista actualizada.",
    "SEAL_GRAPH_UNAVAILABLE":
        "No se ha podido comprobar el conocimiento que ya existe, asi que no "
        "se ha preparado nada: sin esa comprobacion lo preparado podria "
        "intentar crear algo que ya esta. Vuelve a intentarlo mas tarde; si "
        "sigue fallando, avisa a quien administra el servicio.",
    # Varios juegos (M-1): lo aprobado dice ser de otro juego que la ingesta.
    "SEAL_OTRO_JUEGO":
        "Lo aprobado de esta ingesta dice pertenecer a un juego distinto del "
        "de la ingesta, asi que no se ha comprobado el conocimiento ni se ha "
        "preparado nada: hacerlo mezclaria lo de dos juegos. Avisa a quien "
        "administra el servicio.",
    "AUDIT_CHAIN_BROKEN":
        "El registro de auditoria de esta revision no verifica, asi que no se "
        "ha preparado nada. Avisa a quien administra el servicio.",
    # NO SE FABRICA LA CAUSA. Al estado `superseded` se llega por TRES caminos
    # (`_supersede_sealed` desde una decision de OTRA corrida del workspace,
    # un resellado de la misma corrida, y un APPLY FALLIDO) y la frase anterior
    # --«Una decision cambio despues de preparar lo aprobado»-- solo describia
    # el primero. En el tercero ocultaba que lo que fallo fue la ESCRITURA.
    #
    # Cuando el almacen SI distingue el camino (el plan lleva notas de apply),
    # se publica `PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO`, que es el codigo de
    # abajo. Cuando no, la UI se limita a lo que el dato contiene.
    "PLAN_SUPERSEDED":
        "El plan ya no es aplicable, asi que no se ha aplicado nada. Es "
        "necesario volver a preparar lo aprobado de esta ingesta.",
    # SI SE CONOCE LA CAUSA CONCRETA, SE PUBLICA. Esta fila quedo `superseded`
    # porque un intento de aplicar FALLO --lo dicen sus notas de apply, que
    # solo escribe `finish_apply`--, no porque nadie cambiara de opinion.
    "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO":
        "El intento anterior de anadir lo aprobado al conocimiento no salio "
        "bien y no se escribio nada, asi que lo preparado dejo de valer. No es "
        "que haya cambiado ninguna decision. Vuelve a preparar lo aprobado; si "
        "vuelve a fallar, avisa a quien administra el servicio.",
    # RC2-05 (N4/N8/N9). El plan quedo `superseded` porque algo de lo que iba a
    # crear YA existia. Son TRES causas con remedios distintos, y ninguna manda
    # a quien administra: el remedio lo tiene quien revisa.
    #
    # RC2-05 (#301). La del ALTA ya no bloquea nada: preparar de nuevo LEE el
    # conocimiento y no vuelve a crear lo que ya esta. Es el remedio, y se
    # dice como tal.
    "PLAN_SUPERSEDED_YA_EXISTE":
        "El intento anterior de anadir lo aprobado no escribio nada: se iba a "
        "dar de alta una entidad nueva que, mientras tanto, ya habia entrado "
        "en el conocimiento (por ejemplo, porque la anadio otra ingesta). "
        "Vuelve a preparar lo aprobado: al preparar se comprueba lo que ya "
        "existe y esa entidad no se intentara crear otra vez. Si no la anadio "
        "esta ingesta, para anadir sus relaciones tendras que aprobar usarla en "
        "la pantalla de entidades nuevas.",
    # RC2-05 (#301). La entidad con la que choco el alta existe, pero FUERA del
    # alcance de lo que se prepara (preparar no la veria): repetir daria el
    # mismo aborto, asi que no se ofrece hasta que cambie una decision. No se
    # dice donde esta: solo que no esta al alcance de esta ingesta.
    "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE":
        "El intento anterior de anadir lo aprobado no escribio nada: se iba a "
        "dar de alta una entidad nueva cuyo identificador ya existe en el "
        "conocimiento, fuera del alcance de esta ingesta. Preparar de nuevo lo "
        "mismo daria el mismo resultado, asi que no se ofrece hasta que cambies "
        "una decision de este plan. El alta ya aprobada no se puede deshacer: "
        "rechaza en la revision TODAS las propuestas aprobadas que nombran esa "
        "entidad --la pantalla dice una de ellas-- y podras volver a preparar "
        "lo demas.",
    "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE":
        "El intento anterior de anadir lo aprobado no escribio nada: una de "
        "las relaciones aprobadas ya estaba en el conocimiento, porque la "
        "anadio otra ingesta. Rechaza esa propuesta y vuelve a preparar lo "
        "demas.",
    # RC2-05 (#301). Solo lo produce un plan preparado ANTES de que el
    # sellado leyera el conocimiento: preparar de nuevo lo resuelve, porque
    # ahora la relacion se ancla en la entidad que esta ingesta ya anadio.
    "PLAN_SUPERSEDED_ANCLA_YA_APLICADA":
        "El intento anterior de anadir lo aprobado no escribio nada: una "
        "relacion aprobada se apoyaba en una entidad que esta ingesta ya habia "
        "anadido antes, y lo preparado no lo tenia en cuenta. Vuelve a "
        "preparar lo aprobado: al preparar se comprueba lo que esta ingesta ya "
        "anadio y la relacion se apoyara en ello.",
    "APPLY_NOT_ENABLED":
        "Añadir al conocimiento no está habilitado para este juego en la "
        "configuración del servicio, así que no se ha aplicado nada. En esta "
        "misma pantalla se explica qué ajuste falta y cómo habilitarlo.",
    "GRAPH_UNAVAILABLE":
        "No se puede alcanzar el conocimiento en este despliegue, asi que no se "
        "ha aplicado nada. Avisa a quien administra el servicio.",
    # EL MOTIVO, CUANDO EL MOTOR LO DA. El rechazo del writer trae codigos
    # (`EXEC_*`) que dicen exactamente que falta; hasta ahora se quedaban en
    # `log.error` y el operador solo podia reintentar en bucle hasta que
    # alguien mirase el log por SSH. Los que cambian LA DECISION de quien lee
    # --si reintentar sirve o no-- tienen frase propia.
    "APPLY_REJECTED":
        "Lo preparado no se ha podido anadir al conocimiento y no se ha escrito "
        "nada. El motivo queda registrado en el servidor para quien lo administra.",
    # MEDIDO, Y POR ESO NO PROMETE: `EXEC_SCHEMA_CONSTRAINTS_MISSING` lo emite
    # `writer._schema_incompleto` TANTO cuando faltan restricciones COMO cuando
    # `SHOW CONSTRAINTS` no se pudo ejecutar (grafo inalcanzable). El codigo no
    # distingue los dos casos, asi que la frase tampoco los distingue: decir
    # "reintentar no sirve" seria fabricar una certeza que el dato no contiene,
    # que es justo el defecto que este corte cierra en `PLAN_SUPERSEDED`.
    "APPLY_REJECTED_ESQUEMA":
        "No se ha podido dar por buena la preparacion del grafo del "
        "conocimiento --o le faltan las restricciones que esta escritura "
        "exige, o no se han podido comprobar--, asi que no se ha escrito nada. "
        "Esto no se arregla reintentando sin mas: avisa a quien administra el "
        "servicio.",
    # P4 (A20/H-07): la sesion se declara al SOLICITAR la ingesta, en el
    # formulario; este plan no la lleva y reintentarlo no la anade.
    "APPLY_REJECTED_SESION":
        "Esta corrida es de una partida y no consta declarada la sesión en la "
        "que se revela, así que no se ha escrito nada. Reintentar este plan no "
        "lo va a cambiar: vuelve a solicitar la ingesta de esa fuente "
        "escribiendo la sesión en el campo «Sesión de revelación», revisa lo "
        "que proponga y prepara eso.",
    "APPLY_REJECTED_GRAFO":
        "No se ha podido hablar con el conocimiento mientras se anadia lo "
        "preparado, asi que no se ha escrito nada. Puedes volver a intentarlo "
        "mas tarde; si sigue fallando, avisa a quien administra el servicio.",
    # RC2-05 (N4/N8/N9). Lo que el plan iba a CREAR ya existe. El sistema no
    # crea dos veces lo mismo y rechaza el plan entero: no se ha escrito nada.
    # Cada causa dice la suya y el remedio que tiene QUIEN REVISA.
    "APPLY_REJECTED_YA_EXISTE":
        "Una de las altas aprobadas iba a crear una entidad que ya esta en el "
        "conocimiento --entro despues de preparar, por ejemplo porque la "
        "anadio otra ingesta--, y no se crea dos veces, asi que no se ha "
        "escrito nada. Vuelve a preparar lo aprobado: al preparar se comprueba "
        "lo que ya existe y no se intentara crearla otra vez.",
    "APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE":
        "Una de las altas aprobadas iba a crear una entidad cuyo identificador "
        "ya existe en el conocimiento, fuera del alcance de esta ingesta, y no "
        "se crea dos veces, asi que no se ha escrito nada. Preparar de nuevo "
        "daria el mismo resultado: rechaza en la revision TODAS las propuestas "
        "aprobadas que nombran esa entidad y vuelve a preparar lo demas.",
    "APPLY_REJECTED_AFIRMACION_YA_EXISTE":
        "Una de las relaciones aprobadas ya esta en el conocimiento --la "
        "anadio otra ingesta--, y no se anade dos veces, asi que no se ha "
        "escrito nada. Rechaza esa propuesta y vuelve a preparar lo demas.",
    "APPLY_REJECTED_ANCLA_YA_APLICADA":
        "Una relacion aprobada se apoya en una entidad que esta ingesta ya "
        "habia anadido antes, y lo preparado no lo tenia en cuenta, asi que no "
        "se ha escrito nada. Vuelve a preparar lo aprobado: la relacion se "
        "apoyara en la entidad que ya esta.",
    # P4. La cuarta forma de «ya existe»: la MISMA fuente ya se anadio con
    # otra visibilidad (otra carpeta, o antes de que la carpeta la declarase).
    # No la anadio otra ingesta, y desde aqui no se cambia la visibilidad de lo
    # escrito: no existe hoy ninguna via del producto que lo haga.
    "APPLY_REJECTED_OTRA_VISIBILIDAD":
        "No se ha escrito nada: lo que se iba a añadir ya está en el "
        "conocimiento con otra visibilidad. Lo normal es que esta misma fuente "
        "se añadiera cuando el fichero estaba en otra carpeta; también puede "
        "ser que otra fuente de otra carpeta dijera lo mismo. La visibilidad "
        "de lo ya añadido no se cambia desde aquí, y mover el fichero de "
        "carpeta tampoco la cambia. Reintentar dará el mismo resultado: "
        "rechaza en la revisión las propuestas que ya están añadidas y "
        "prepara lo demás.",
    "PLAN_SUPERSEDED_OTRA_VISIBILIDAD":
        "El intento anterior de añadir lo aprobado no escribió nada: lo que se "
        "iba a añadir ya estaba en el conocimiento con otra visibilidad (lo "
        "normal, porque esta fuente se añadió desde otra carpeta). La "
        "visibilidad de lo ya añadido no se cambia desde aquí, así que "
        "preparar de nuevo lo mismo daría el mismo resultado y no se ofrece "
        "hasta que cambies una decisión: rechaza en la revisión las propuestas "
        "que ya están añadidas y podrás preparar lo demás.",
    "APPLY_FAILED":
        "La operacion no ha terminado correctamente. El detalle queda registrado "
        "en el servidor para quien lo administra.",
    # PARCIAL, y se dice. Lo aprobado SI se escribio, asi que decir "no se ha
    # anadido nada" seria falso; y algo de lo que se declaro NO llego a
    # materializarse, asi que decir "ya forma parte del conocimiento" tambien.
    # Se cuenta lo uno y lo otro, y se ofrece terminarlo.
    "APPLY_INCOMPLETE":
        "Lo aprobado se ha escrito, pero algo de lo que iba con ello no ha "
        "llegado a quedar registrado, asi que todavia no esta completo. No "
        "hace falta volver a prepararlo: vuelve a anadirlo y se terminara lo "
        "que falta. El detalle queda registrado en el servidor para quien lo "
        "administra.",
    # --- ejecucion (las produce el worker, las pinta el panel) ---
    "INGEST_FAILED":
        "La ingesta no ha terminado correctamente. El detalle queda registrado "
        "en el servidor para quien lo administra.",
    # --- PDF (P2): el defecto esta en el documento, no en el servidor ---
    "PDF_SIN_TEXTO_EXTRAIBLE":
        "Este PDF no tiene texto extraible en ninguna pagina, y el OCR "
        "tampoco ha podido leer texto impreso en ellas: parecen paginas en "
        "blanco, dibujos o fotografias sin texto. No se ha ingerido nada. Si "
        "tienes una version del documento con texto seleccionable o un escaneo "
        "mas nitido, sube esa.",
    # --- imagenes y OCR local (F-1, F-3, F-5) ---
    "OCR_NO_DISPONIBLE":
        "Esta fuente necesita OCR para leer su texto, y el OCR local "
        "(Tesseract con el idioma espanol, y poppler-utils para los PDF) no "
        "esta instalado en el servidor. No se ha ingerido nada. Avisa a quien "
        "administra el servicio; la pantalla de salud dice que falta.",
    "IMAGEN_SIN_TEXTO":
        "El OCR no ha leido texto impreso en esta imagen. Si es una foto, una "
        "captura o un escaneo con texto, prueba con una imagen mas nitida. Si "
        "es un dibujo, un mapa o un diagrama, este tipo de imagen necesita "
        "interpretacion visual, que no esta configurada. No se ha ingerido nada.",
    "IMAGEN_ILEGIBLE":
        "Este fichero no se puede abrir como imagen: esta danado o no es del "
        "formato que dice su extension. No se ha ingerido nada. Prueba a "
        "guardarlo de nuevo como PNG o JPEG.",
    "OCR_TEMPORAL_NO_DISPONIBLE":
        "El directorio temporal que el servidor usa para leer con OCR "
        "(S9K_OCR_TMPDIR) no existe o no se puede escribir. No es un problema "
        "de esta fuente: es la configuracion del servidor. No se ha ingerido "
        "nada. Avisa a quien administra el servicio; la pantalla de salud lo dice.",
    "IMAGEN_DEMASIADO_GRANDE":
        "Esta imagen es demasiado grande para leerla con OCR (pasa del tamano "
        "maximo en pixeles que acepta el servidor). No se ha ingerido nada. "
        "Prueba a reducirla o a escanearla a menos resolucion.",
    "OCR_FALLIDO":
        "El OCR del servidor ha fallado al leer esta fuente (se ha roto o ha "
        "tardado mas de lo permitido en alguna pagina). No es que no tenga "
        "texto: no se ha podido leer. No se ha ingerido nada. Si se repite con "
        "el mismo fichero, avisa a quien administra el servicio.",
    "INTERPRETACION_VISUAL_NO_CONFIGURADA":
        "Este tipo de imagen (dibujo, mapa, diagrama o manuscrito) necesita "
        "interpretacion visual, que no esta configurada: no tiene texto "
        "impreso que el OCR pueda leer. No se ha ingerido nada.",
    "PROVEEDOR_EXTERNO_NO_PERMITIDO":
        "El reconocimiento configurado para esta fuente es un proveedor "
        "externo, y esta fuente solo se puede procesar en el propio servidor. "
        "No se ha enviado nada fuera ni se ha ingerido nada. Avisa a quien "
        "administra el servicio.",
    "PDF_ILEGIBLE":
        "Este PDF no se puede leer: esta danado o incompleto, o ninguna de sus "
        "paginas se puede abrir. No se ha ingerido nada. Prueba a guardar o "
        "exportar de nuevo el documento como PDF.",
    "PDF_CON_CONTRASENA":
        "Este PDF esta protegido con una contrasena de apertura, y la ingesta "
        "no tiene esa contrasena. No se ha ingerido nada. Guarda una copia del "
        "documento sin contrasena de apertura y sube esa.",
    "PDF_CIFRADO_NO_SOPORTADO":
        "Este PDF esta protegido con un cifrado que el servidor no sabe abrir "
        "(por ejemplo, por certificado o con proteccion de derechos, DRM). No "
        "es que el fichero este danado. No se ha ingerido nada. Si tienes una "
        "copia del documento sin esa proteccion, sube esa.",
    "PDF_TEXTO_SOLO_EN_ANOTACIONES":
        "Las paginas de este PDF no tienen texto propio: el unico texto esta en "
        "anotaciones o en campos de formulario, que esta ingesta no lee. No se "
        "ha ingerido nada. El OCR tampoco ha leido texto impreso en sus "
        "paginas.",
    "FUENTE_DEMASIADO_GRANDE":
        "Esta fuente supera el tamano maximo que este servicio acepta para una "
        "ingesta, asi que no se ha ingerido nada. Dividela en partes mas "
        "pequenas o pide a quien administra el servicio que amplie el limite "
        "(S9K_INGEST_MAX_FILE_MB).",
    # --- limites de la corrida (P2-1): fallos del SERVIDOR, no del documento ---
    "INGEST_TIEMPO_AGOTADO":
        "La ingesta ha superado el tiempo maximo permitido para un trabajo y se "
        "ha detenido, asi que no se ha ingerido nada; la cola sigue atendiendo "
        "los demas trabajos. Si la fuente es muy grande, dividela en partes, o "
        "pide a quien administra el servicio que amplie el limite "
        "(S9K_INGEST_MAX_SECONDS).",
    "INGEST_RECURSOS_AGOTADOS":
        "El servidor se ha quedado sin memoria (o ha agotado un limite interno) "
        "procesando esta fuente, y la ingesta se ha detenido. No es un defecto "
        "demostrado del documento. No se ha ingerido nada. Avisa a quien "
        "administra el servicio: puede hacer falta mas memoria para el trabajo "
        "(S9K_INGEST_MAX_MEMORY_MB) o dividir la fuente.",
    # --- observacion del grafo (Slice 2 - Corte 5) ---
    #
    # Las dos dicen lo MISMO que se ha perdido --la ingesta no ha podido
    # comprobar contra el grafo lo que iba a proponer-- y se diferencian en lo
    # unico que le sirve a quien las lee: si tiene sentido reintentar.
    "GRAPH_OBSERVATION_UNCONFIGURED":
        "Este despliegue no tiene declarada la conexion al grafo, asi que la "
        "ingesta no puede comprobar contra el que existe lo que va a proponer. "
        "No se ha ingerido nada. Avisa a quien administra el servicio.",
    "GRAPH_CREDENTIAL_UNUSABLE":
        "La conexion al grafo esta declarada, pero el fichero con su "
        "credencial no se puede usar, asi que la ingesta no puede comprobar "
        "contra el grafo lo que va a proponer. No se ha ingerido nada. Avisa "
        "a quien administra el servicio.",
    "GRAPH_OBSERVATION_UNAVAILABLE":
        "No se ha podido consultar el grafo, asi que la ingesta no puede "
        "comprobar contra el que existe lo que va a proponer. No se ha "
        "ingerido nada; puedes volver a intentarlo cuando el grafo responda.",
    # --- almacen de decisiones humanas (C1 · H-18) ---
    # (`REVIEW_STORE_UNAVAILABLE` esta arriba, una sola vez: ver alli.)
    "REVIEW_STORE_PERMISSIONS":
        "El worker no tiene PERMISOS sobre el almacen de decisiones humanas "
        "de revision, asi que la ingesta no puede respetar lo que ya se ha "
        "decidido. No se ha ingerido nada. Avisa a quien administra el "
        "servicio.",
    # --- proveedores de IA (Encargo D) ---
    "IA_RESERVADO_SIN_PROVEEDOR_LOCAL":
        "Esta fuente es material reservado y no hay ningun proveedor de IA local "
        "disponible para ella. El material reservado nunca se envia a un "
        "proveedor externo, asi que no se ha ingerido nada. Activa o da de alta "
        "un proveedor local en «Proveedores de IA».",
    "IA_LOCAL_BAJO_CARGA_RESERVADO":
        "Esta fuente es material reservado y el servidor de IA local esta bajo "
        "carga. El material reservado nunca se envia a un proveedor externo, asi "
        "que la ingesta se reintentara cuando baje la carga. No se ha ingerido nada.",
    # --- varios juegos (M-1, N-4) ---
    "JUEGO_NO_DISPONIBLE":
        "El juego de esta ingesta ya no esta disponible en la boveda: o ya no "
        "existe, o hay dos carpetas que declaran el mismo juego y ninguna se "
        "usa hasta que quede una sola. No se ha ingerido, sellado ni aplicado "
        "nada. Revisalo en la pantalla «Juegos».",
    # --- acciones sobre un trabajo (J-1) ---
    # Los mismos codigos que devuelve `jobs.acciones` del motor, que es la
    # misma logica que usa la consola. No se ha cambiado nada del trabajo en
    # ninguno de estos casos: la frase lo dice.
    "JOB_NOT_FOUND":
        "Ese trabajo no existe o no lo puedes ver. No se ha cambiado nada.",
    "JOB_RETRY_NOT_ALLOWED":
        "Solo se puede reintentar un trabajo que ha fallado, o uno cancelado o "
        "marcado como revisado. Este esta en otro estado (puede que haya "
        "cambiado mientras mirabas la pantalla). No se ha cambiado nada.",
    "JOB_CANCEL_NOT_ALLOWED":
        "Solo se puede cancelar un trabajo que espera en la cola o que esta en "
        "marcha. Este ya ha terminado (puede que haya terminado mientras "
        "mirabas la pantalla). No se ha cambiado nada.",
    "JOB_IGNORE_NOT_ALLOWED":
        "Solo se puede marcar como revisado un trabajo que espera en la cola, "
        "que ha fallado, que se ha omitido o que espera datos. Este esta en "
        "otro estado. No se ha cambiado nada.",
    "JOB_RETRY_PERMANENT":
        "Este trabajo fallo por un motivo que no cambia reintentando (por "
        "ejemplo, un documento que no se puede leer o un limite del servidor): "
        "repetirlo dara el mismo error. Si aun asi quieres reintentarlo, marca "
        "la casilla de reintentar igualmente. No se ha cambiado nada.",
    "JOB_ACTION_UNKNOWN":
        "Esa accion no existe. No se ha cambiado nada.",
    # --- deshacer lo anadido al conocimiento (G-1, H-14) ---
    "ROLLBACK_UNKNOWN":
        "No hay ninguna aplicacion con esa referencia que puedas deshacer. No "
        "se ha cambiado nada.",
    "ROLLBACK_NOT_APPLIED":
        "Lo preparado de esta ingesta no se ha anadido al conocimiento, asi "
        "que no hay nada que deshacer.",
    "ROLLBACK_ALREADY_DONE":
        "Esto ya se deshizo. No se ha vuelto a borrar nada.",
    "ROLLBACK_IN_FLIGHT":
        "Ya se esta deshaciendo (o se empezo a deshacer y no consta como "
        "termino). No se ha lanzado otra vez. Si no cambia, avisa a quien "
        "administra el servicio.",
    "ROLLBACK_DOCUMENT_MISSING":
        "Esto se anadio antes de que el panel guardara lo necesario para "
        "deshacerlo, asi que desde aqui no se puede deshacer. No se ha cambiado "
        "nada. Quien administra el servicio puede hacerlo desde la consola si "
        "conserva el documento de esa aplicacion.",
    "ROLLBACK_NOT_CONFIRMED":
        "No has confirmado que quieres deshacerlo. No se ha borrado nada: marca "
        "la casilla de confirmacion y vuelve a pulsar.",
    "ROLLBACK_BLOCKED_DEPENDENTS":
        "No se ha deshecho NADA: algo anadido DESPUES (por otra ingesta) se "
        "apoya en lo que querias quitar, y deshacerlo se lo llevaria por "
        "delante. En esta pantalla se dice que es. Deshaz antes eso otro, o "
        "deja las cosas como estan.",
    "ROLLBACK_NOT_AUTHORIZED":
        "Este despliegue no tiene permiso para escribir en el conocimiento de "
        "este juego, y deshacer tambien es escribir. No se ha borrado nada. "
        "Avisa a quien administra el servicio.",
    "ROLLBACK_AUDIT_UNAVAILABLE":
        "No se ha podido dejar constancia de quien deshace esto, y sin esa "
        "constancia no se borra nada. No se ha borrado nada. Avisa a quien "
        "administra el servicio.",
    "ROLLBACK_INCOMPLETE":
        "Se ha deshecho lo que se podia, pero alguna parte no se podia "
        "deshacer desde aqui. En esta pantalla se dice que paso; el detalle "
        "queda registrado en el servidor. Avisa a quien administra el servicio.",
    "ROLLBACK_RESIDUE":
        "Se ha intentado deshacer, pero despues de hacerlo sigue habiendo en el "
        "conocimiento algo que deberia haberse quitado. No lo des por "
        "deshecho. El detalle queda registrado en el servidor. Avisa a quien "
        "administra el servicio.",
    "ROLLBACK_FAILED":
        "No se ha podido deshacer: la operacion no ha terminado (por ejemplo, "
        "el conocimiento no respondia) y no se ha borrado nada, porque el "
        "borrado se confirma de una vez al final. Puedes volver a intentarlo. "
        "El detalle queda registrado en el servidor.",
    "ROLLBACK_UNCERTAIN":
        "No se sabe cuanto se ha borrado: el intento se corto en un punto en el "
        "que no consta si el borrado llego a confirmarse. Puede que se quitara "
        "todo o nada. No lo des por deshecho ni por intacto: vuelve a "
        "intentarlo para que quede claro (lo que ya no este no se borra dos "
        "veces). El detalle queda registrado en el servidor.",
    # --- Carril E: corregir conocimiento YA APLICADO desde la ficha ---------
    # Cada correccion es un plan sellado que pasa por el mismo apply y se
    # deshace con el mismo G-1. Las frases dicen si se cambio algo o no.
    "CORRECTION_APPLIED":
        "Corrección aplicada al conocimiento. Puedes deshacerla desde el enlace "
        "de esta misma pantalla.",
    "CORRECTION_PENDING":
        "La corrección está preparada y sellada, pero este despliegue no tiene "
        "permiso de escritura en el grafo para este juego, así que no se ha "
        "aplicado. Cuando se habilite, pulsa «Aplicar la corrección pendiente».",
    "CORRECTION_UNKNOWN_ACTION":
        "Esa corrección no existe. No se ha cambiado nada.",
    "CORRECTION_TARGET_MISSING":
        "Lo que querías corregir ya no está en el conocimiento de este juego "
        "(o no puedes verlo). No se ha cambiado nada.",
    "CORRECTION_TARGET_CLOSED":
        "Eso ya está retractado o sustituido: no hay nada vigente que corregir. "
        "No se ha cambiado nada.",
    "CORRECTION_TARGET_UNVERSIONED":
        "Ese elemento no lleva el control de versiones que exige una corrección "
        "segura (es anterior al conocimiento V3). No se ha cambiado nada.",
    "CORRECTION_TARGET_UNREADABLE":
        "Ese hecho no tiene una relación y unos extremos legibles, así que no "
        "se puede corregir desde aquí. No se ha cambiado nada.",
    "CORRECTION_SCOPE_INVALID":
        "No se ha podido leer a qué partida pertenece ese elemento. No se ha "
        "cambiado nada.",
    "CORRECTION_NOTHING_TO_DO":
        "No hay ningún cambio que aplicar: lo que has enviado es lo que ya "
        "consta. No se ha cambiado nada.",
    "CORRECTION_NAME_EMPTY":
        "El nombre no puede quedar vacío. No se ha cambiado nada.",
    "CORRECTION_TYPE_INVALID":
        "El tipo tiene que empezar por mayúscula y llevar solo letras, cifras "
        "y guion bajo (por ejemplo «Personaje» o «Lugar»). No se ha cambiado "
        "nada.",
    "CORRECTION_VISIBILITY_INVALID":
        "Ese nivel de visibilidad no existe. Elige uno de la lista. No se ha "
        "cambiado nada.",
    "CORRECTION_REASON_NOT_ALLOWED":
        "Ese motivo no está en el catálogo para esta corrección. Elige uno de "
        "la lista. No se ha cambiado nada.",
    "CORRECTION_NOT_CONFIRMED":
        "No has confirmado la corrección. Marca la casilla y vuelve a pulsar. "
        "No se ha cambiado nada.",
    "CORRECTION_SEAL_CONFLICT":
        "Mientras se preparaba la corrección alguien decidió algo en la "
        "revisión de este juego. No se ha cambiado nada: vuelve a intentarlo.",
    "CORRECTION_GRAPH_UNAVAILABLE":
        "No se ha podido leer el conocimiento para preparar la corrección. No "
        "se ha cambiado nada. Avisa a quien administra el servicio si se repite.",
    "CORRECTION_FAILED":
        "No se ha podido preparar la corrección. No se ha cambiado nada. El "
        "detalle queda registrado en el servidor.",
    "CORRECTION_NOT_PENDING":
        "No hay ninguna corrección pendiente con esa referencia en este juego. "
        "No se ha cambiado nada.",
    "MERGE_SAME_ENTITY":
        "Has elegido la misma entidad dos veces. Elige otra para fusionar. No "
        "se ha cambiado nada.",
    "MERGE_SCOPE_MIXED":
        "No se pueden fusionar: las dos entidades (o alguno de sus hechos "
        "vigentes) están en ámbitos distintos — una en el juego y otra en una "
        "partida, o en partidas distintas. Fusionarlas mezclaría partidas. No "
        "se ha cambiado nada.",
    "MERGE_SESSION_UNKNOWN":
        "Un hecho de partida de la entidad que se absorbe no declara desde qué "
        "sesión se conoce, y re-anclarlo sin ese dato le daría a los personajes "
        "un conocimiento que nadie declaró. No se ha cambiado nada.",
    "MERGE_FACT_CONFLICT":
        "La entidad que queda ya tiene ese mismo hecho y está retractado o "
        "sustituido, así que la fusión lo resucitaría sin que nadie lo decida. "
        "No se ha cambiado nada: revisa ese hecho primero.",
}


#: J-1 · ACUSES DE EXITO de las acciones sobre un trabajo. Viven en ESTE
#: catalogo, junto a sus rechazos (`CATALOGO`), para que las frases de la web
#: esten en un solo sitio; `app.jobs_acciones` las usa por referencia. Las de la
#: consola son `jobs.acciones.FRASES_CONSOLA`, con los mismos codigos.
#:
#: F4, DICHO EN LA PANTALLA: cancelar NO retira las propuestas que el trabajo ya
#: hubiera publicado. Retirarlas es otro paquete (J-2) y no esta hecho.
AVISO_PROPUESTAS_DE_TRABAJO = (
    "Cancelar no retira propuestas que el trabajo ya hubiera dejado para "
    "revisar. Una ingesta las deja todas de una vez al terminar: si la "
    "cancelas antes, no deja ninguna; si ya las habia dejado, siguen en la "
    "revision y se deciden alli."
)

ACUSES_DE_TRABAJO = {
    "JOB_RETRIED": (
        "El trabajo vuelve a la cola desde cero: se procesara de nuevo cuando "
        "le toque."
    ),
    # Solo se pinta tal cual cuando CONSTA que ninguna corrida del trabajo dejo
    # propuestas (`jobs_acciones.acuse` lo comprueba); si no, una de las dos
    # variantes de abajo.
    "JOB_CANCELLED_BY_OPERATOR": (
        "Has cancelado el trabajo antes de que empezara. Ninguna corrida suya "
        "ha dejado propuestas para revisar."
    ),
    "JOB_CANCEL_STOPPING": (
        "Has cancelado el trabajo. Estaba en marcha: se detiene en unos "
        "segundos y no se guardara su resultado. " + AVISO_PROPUESTAS_DE_TRABAJO
    ),
    "JOB_IGNORED": (
        "Has marcado el trabajo como revisado: no se volvera a intentar. Si "
        "cambias de idea, puedes reintentarlo."
    ),
}

ACUSE_CANCELADO_CON_PROPUESTAS_PREVIAS = (
    "Has cancelado el trabajo antes de que volviera a empezar. Una corrida "
    "anterior suya YA habia dejado propuestas para revisar: cancelar no las "
    "retira, siguen en la revision y se deciden alli."
)

ACUSE_CANCELADO_SIN_SABER_SI_PUBLICO = (
    "Has cancelado el trabajo antes de que empezara. No se ha podido comprobar "
    "si una corrida anterior suya dejo propuestas para revisar; si las dejo, "
    "siguen en la revision (cancelar no las retira)."
)


#: LO QUE LA CORRIDA NO PUDO HACER, DICHO PARA UNA PERSONA.
#:
#: El motor ya declaraba estas carencias (`ingest_report._carencias`) y su
#: propio CLI las imprime bajo «## CARENCIAS declaradas · No se rellena con
#: ceros que parezcan datos». El producto no las consumia: la pantalla ensenaba
#: `menciones: 0` y `cadena detenida en: engine` sin decir por que.
#:
#: Aqui NO se traduce el `detail` del motor --lleva `run.stop_reason` e
#: identificadores del grafo dentro--, se traduce el CODIGO. Un codigo que no
#: este aqui NO se descarta: la pantalla lo nombra tal cual, porque tirar una
#: carencia a la basura es exactamente el silencio que este apartado cierra.
CARENCIAS = {
    "SIN_GLOSARIO":
        "No habia ni una entrada de glosario para esta fuente, y sin glosario "
        "el extractor determinista no puede reconocer ningun nombre. Si el "
        "extractor semantico esta activo, sus propuestas no dependen del "
        "glosario y van igualmente a revision.",
    # El extractor semantico (Ollama) esta configurado, pero no contesto (caido,
    # sin respuesta a tiempo o sin tiempo restante). La ingesta siguio con el
    # extractor determinista: no se ha perdido lo demas.
    "OLLAMA_NO_DISPONIBLE":
        "El extractor semantico (Ollama) no ha respondido en toda o parte de "
        "la fuente, asi que esa parte solo tiene lo que reconoce el glosario. "
        "La ingesta ha seguido con el resto. Avisa a quien administra el "
        "servicio si se repite.",
    # Encargo D: material reservado con el servidor local bajo carga a mitad de
    # la corrida. No se deriva fuera: esa parte se queda sin semantica.
    "IA_LOCAL_BAJO_CARGA":
        "Parte de esta fuente es material reservado y el servidor de IA local "
        "estaba bajo carga, asi que esa parte solo tiene lo que reconoce el "
        "glosario. El material reservado nunca se envia a un proveedor externo.",
    "SIN_MENCIONES":
        "La fuente se leyo entera, pero ningun nombre del texto figura en el "
        "glosario: no se reconocio ni una sola mencion.",
    "SIN_CLAIMS":
        "Se reconocieron menciones, pero no se pudo emitir ninguna relacion "
        "entre ellas.",
    "CADENA_DETENIDA":
        "El proceso se paro antes de llegar al final, asi que lo que ves esta "
        "incompleto. El punto exacto y su motivo quedan registrados en el "
        "servidor para quien lo administra.",
    "SIN_PLAN":
        "No se llego a preparar ningun cambio sobre el conocimiento.",
    "PLAN_NO_APROBADO":
        "Se preparo un conjunto de cambios, pero el propio motor no lo aprobo: "
        "no hay nada de esta corrida que se pueda anadir.",
    "PLAN_REVISION_SIN_OPERACIONES":
        "Hay decisiones pendientes de revisar, pero el plan de revision no "
        "lleva ninguna operacion asociada.",
    # LA ENTRADA DE ESCRITURA (`exit_codes.describe_outcome`). El motor la
    # anexa en TODA corrida, y la ingesta del panel es siempre una simulacion
    # (`apply=False` en el handler): en una corrida sana sale `SIN_ESCRITURA`.
    # Sin esta entrada, la ingesta mas limpia acababa con «una carencia que
    # esta pantalla no sabe explicar. Avisa a quien administra el servicio».
    "SIN_ESCRITURA":
        "Esta ingesta es una simulacion: no ha escrito nada en el "
        "conocimiento.",
    # P2. Lo publica el handler de la cola a partir del informe del propio
    # adaptador PDF: paginas sin texto nativo que se quedaron sin leer.
    "PDF_PAGINAS_SIN_TEXTO":
        "Algunas paginas de este PDF no tienen texto extraible y no se han "
        "leido: el OCR no ha encontrado texto impreso en ellas (en blanco, "
        "dibujos o fotografias) o no esta instalado, y entonces se avisa "
        "aparte. El resumen dice cuantas son.",
    # F-3. Las paginas sin texto se quedaron sin leer porque el OCR local NO
    # esta instalado en el servidor: no es un defecto de la pagina.
    "PDF_PAGINAS_SIN_OCR":
        "El OCR local no esta instalado en el servidor, asi que las paginas "
        "escaneadas de este PDF no se han leido; el resto si. Avisa a quien "
        "administra el servicio; la pantalla de salud dice que falta.",
    # F-3. Paginas en las que el OCR FALLO (no se pudieron dibujar, Tesseract
    # se rompio o agoto su plazo): no son paginas sin texto.
    "PDF_PAGINAS_OCR_FALLIDO":
        "En algunas paginas escaneadas de este PDF el OCR ha fallado (no se "
        "han podido convertir en imagen, o el OCR se ha roto o ha tardado "
        "demasiado). No es que no tengan texto: no se han podido leer. El "
        "resumen dice cuales y por que; el resto del documento si se ha "
        "procesado.",
    "PDF_PAGINAS_OCR_FUERA_DE_TOPE":
        "Este PDF tiene mas paginas escaneadas de las que el servidor lee con "
        "OCR en una sola ingesta; las que pasan del tope no se han leido. El "
        "resumen dice cuantas son. Divide el documento o pide que se suba el "
        "tope (S9K_OCR_MAX_PAGINAS).",
    # F-3. Paginas con una imagen grande y texto nativo propio que se han
    # tratado como ILUSTRACION: se lee su texto, la imagen no pasa por el OCR.
    "PDF_PAGINAS_TRATADAS_COMO_ILUSTRACION":
        "Algunas paginas de este PDF tienen una imagen grande y ademas texto "
        "propio, y se han tratado como ilustracion: se ha leido su texto, pero "
        "lo que este escrito dentro de la imagen no se ha leido con OCR. El "
        "resumen dice cuantas son. Si en realidad son paginas escaneadas, "
        "avisa a quien administra el servicio.",
    # F-2. Regiones que se han quedado sin recorte por el tope de la corrida.
    "RECORTES_FUERA_DE_TOPE":
        "Esta fuente tiene mas regiones citadas de las que el servidor recorta "
        "en una sola ingesta; las que pasan del tope se ven en la revision "
        "como un recuadro sobre la pagina, sin la imagen recortada. El resumen "
        "dice cuantas son.",
    "IMAGEN_PAGINAS_SIN_TEXTO":
        "Algunas paginas de esta imagen no tienen texto impreso que el OCR "
        "pueda leer; el resto si se ha leido. El resumen dice cuantas son.",
    "IMAGEN_PAGINAS_OCR_FALLIDO":
        "En algunas paginas de esta imagen el OCR ha fallado (es demasiado "
        "grande, no se puede abrir, o el OCR se ha roto o ha tardado demasiado). "
        "No es que no tengan texto: no se han podido leer. El resumen dice "
        "cuales y por que.",
    "IMAGEN_PAGINAS_FUERA_DE_TOPE":
        "Esta imagen tiene mas paginas de las que el servidor lee con OCR en "
        "una sola ingesta; las que pasan del tope no se han leido. El resumen "
        "dice cuantas son.",
    # F-1/F-5. Solo cuando el OCR ha MEDIDO en la imagen contenido que no es el
    # texto que ha leido.
    "IMAGEN_SIN_INTERPRETACION_VISUAL":
        "Se ha leido el texto impreso de la imagen con OCR. La imagen tiene "
        "ademas otro contenido (dibujo, mapa, diagrama o sello) que no se ha "
        "interpretado: necesita interpretacion visual, que no esta "
        "configurada.",
    # La frase NEUTRA: no se afirma que haya nada mas que texto.
    "IMAGEN_SOLO_TEXTO_IMPRESO":
        "De esta imagen se ha leido el texto impreso con OCR. Las imagenes "
        "solo se leen como texto: no se describe ni se interpreta su "
        "contenido visual.",
    # C. Carril de vision. Ninguna para la corrida: se declaran y lo demas
    # sigue. Sin vision, la imagen se lee con OCR y con el contexto del fichero.
    "VISION_NO_CONFIGURADA":
        "La interpretacion visual no esta configurada: esta imagen se ha "
        "procesado solo con OCR y con el contexto del fichero (nombre y "
        "carpeta). Lo que muestre como dibujo, mapa o diagrama no se ha "
        "interpretado. Se configura en Proveedores de IA, funcion vision.",
    "VISION_RESERVADO_SIN_PROVEEDOR_LOCAL":
        "Esta imagen es material reservado y la interpretacion visual solo "
        "tiene proveedores externos, asi que no se ha enviado fuera: se ha "
        "procesado solo con OCR y con el contexto del fichero. El material "
        "reservado nunca se envia a un proveedor externo.",
    "VISION_FALLIDA":
        "La interpretacion visual no ha dado una respuesta valida en parte de "
        "esta fuente (ningun proveedor de vision contesto bien). Esa parte "
        "queda sin interpretar; no se ha inventado ninguna descripcion. El "
        "resto se ha procesado. Avisa a quien administra el servicio si se "
        "repite.",
    "VISION_FORMATO_NO_ADMITIDO":
        "Este formato no se puede enviar a un modelo de vision (por ejemplo, un "
        "dibujo SVG). Se ha procesado con el contexto del fichero y con los "
        "textos que el propio fichero declara; el dibujo no se ha interpretado.",
    # Antes paraba la ingesta (error); ahora la corrida sigue y lo declara.
    "IMAGEN_SIN_TEXTO":
        "El OCR ha leido la imagen entera y no ha encontrado texto impreso. Si "
        "es una foto, una captura o un escaneo con texto, prueba con una imagen "
        "mas nitida. Si es un dibujo, un mapa o un diagrama, lo que se haya "
        "sacado viene del contexto del fichero o de la interpretacion visual, "
        "si esta configurada.",
    # P2-4. Paginas que pypdf no pudo leer: se saltaron y el resto del libro
    # siguio. No es que esten escaneadas: es que no se pueden abrir.
    "PDF_PAGINAS_ILEGIBLES":
        "Algunas paginas de este PDF no se han podido leer (estan danadas) y se "
        "han saltado; el resto del documento si se ha procesado. El resumen "
        "dice cuantas son.",
}

#: CARENCIAS QUE OTRA YA EXPLICA. `(codigo, la que lo explica) -> frase`.
#:
#: `ESCRITURA_NO_COMPLETADA` es la rama de «cualquier otro desenlace» de
#: `describe_outcome`: sola, no se sabe que paso, y la pantalla lo sigue
#: diciendo asi. Pero con `PLAN_NO_APROBADO` al lado su causa es segura: la
#: simulacion del escritor pasa el plan por su admision, y la admision rechaza
#: SIEMPRE un plan con `local_approval.approved != true`
#: (`writer/admission.py`, «3. Aprobado») -> `REJECTED` -> esta rama. Es la
#: consecuencia de la carencia de al lado, no una nueva; tratarla de
#: inexplicable mandaba a avisar al administrador por el desenlace normal de
#: toda ingesta que deja decisiones en REVIEW (RC-E2E final, escenario 8).
#:
#: LA FRASE DICE LA CAUSA Y NADA MAS. No dice «es lo esperado» ni «lo que
#: apruebes se anade despues»: el motor desaprueba un plan por tres causas
#: (hay REVIEW, no hay operaciones, o un validador en FAIL) y esta clave no
#: sabe cual. Con un validador en FAIL no hay nada en revision que aprobar, y
#: prometerlo seria inventar; ademas contradiria a la frase de
#: `PLAN_NO_APROBADO`, que se pinta justo encima.
CARENCIAS_EXPLICADAS_POR = {
    ("ESCRITURA_NO_COMPLETADA", "PLAN_NO_APROBADO"):
        "Como el motor no aprobo ese conjunto de cambios, la simulacion de la "
        "escritura lo ha rechazado: no se ha escrito nada en el conocimiento.",
}


def carencia(code: str, acompanantes: frozenset = frozenset()) -> str:
    """La frase de una carencia. Un codigo desconocido SE NOMBRA, no se calla.

    Devolver "" o saltarse la fila convertiria una carencia declarada por el
    motor en una ausencia invisible, que es el defecto que este apartado cierra.

    ``acompanantes``: los demas codigos de la MISMA corrida. Solo se usan para
    las entradas de `CARENCIAS_EXPLICADAS_POR`; sin el acompanante que la
    explica, la carencia sigue siendo la generica.
    """
    for (codigo, explicadora), frase in CARENCIAS_EXPLICADAS_POR.items():
        if code == codigo and explicadora in acompanantes:
            return frase
    conocida = CARENCIAS.get(code)
    if conocida:
        return conocida
    return (
        "El motor declaro una carencia que esta pantalla todavia no sabe "
        f"explicar ({code}). Avisa a quien administra el servicio."
    )


def codigos_conocidos() -> frozenset:
    """Los codigos que se pueden emitir. Util para probar por enumeracion."""
    return frozenset(CATALOGO)


def de_codigo(code: str) -> OperatorError:
    """Construye el error a partir del codigo. FALLA RUIDOSAMENTE si no existe.

    Un codigo inventado no se degrada a "mensaje generico": eso convertiria una
    errata en un mensaje mudo en produccion. Se levanta `KeyError` y lo ve la
    suite.
    """
    return OperatorError(code=code, message=CATALOGO[code])


def registrar(code: str, exc: Optional[BaseException] = None, **contexto) -> None:
    """Deja el DETALLE TECNICO en el log del servidor, nunca en la respuesta.

    Aqui si van la ruta concreta, la traza y el mensaje de la excepcion: este
    es el lado del servidor. `exc_info=True` hace que el logging emita la traza
    completa, que es justo lo que el cliente no puede ver.
    """
    log.error(
        "operador: %s | contexto=%s",
        code,
        {k: str(v) for k, v in contexto.items()},
        exc_info=exc if exc is not None else False,
    )
