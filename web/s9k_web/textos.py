"""Textos visibles en castellano. Los nombres propios, las citas y las etiquetas publicadas no se tocan."""
from __future__ import annotations

import re
import unicodedata

from collections.abc import Sequence, Sized
from enum import StrEnum

from s9k_contrato.comun import NivelAmbito, NivelVisibilidad, Postura, TipoElemento
from s9k_contrato.conocimiento import AliasKind, AttributionKind, Modality, Polarity
from s9k_contrato.publicacion import CorrectionOp, EstadoRevelacion, MotivoNoAplicada, PublishedState
from s9k_contrato.web import ClaimView, DimensionTemporal

_TEXTOS: dict[type[StrEnum], dict[str, str]] = {
    NivelAmbito: {"boveda": "Bóveda", "mundo": "Mundo", "sistema": "Sistema", "obra": "Obra",
                  "ambientacion": "Ambientación", "campana": "Campaña", "partida": "Partida"},
    NivelVisibilidad: {"general": "General", "referencia": "Referencia", "campana": "Campaña", "partida": "Partida",
                       "grupo": "Grupo", "personaje": "Personaje", "usuario": "Usuario", "director": "Dirección",
                       "secreto": "Secreto", "futuro": "Futuro", "pendiente_clasificacion": "Pendiente de clasificar",
                       "denegado": "Denegado"},
    Postura: {"afirma": "afirma", "cree": "cree", "sospecha": "sospecha", "rumorea": "rumorea", "supone": "supone"},
    TipoElemento: {"entidad": "Entidad", "nombre": "Nombre", "alias": "Alias", "atributo": "Atributo", "relacion": "Relación",
                   "evento": "Evento", "participante": "Participante", "equivalencia_identidad": "Identidad compartida",
                   "afirmacion": "Afirmación", "descripcion": "Descripción", "evidencia": "Cita", "documento": "Documento",
                   "fragmento": "Fragmento", "imagen": "Imagen", "region": "Región"},
    AliasKind: {"nombre": "Nombre", "alias": "Alias", "titulo": "Título", "apodo": "Apodo", "grafia": "Grafía",
                "traduccion": "Traducción"},
    AttributionKind: {"narrador": "Narrador", "personaje": "Personaje", "fuente": "Fuente citada", "documento": "Documento",
                      "rumor": "Rumor"},
    Modality: {"hecho": "hecho", "posible": "posible", "hipotetico": "hipotético", "condicional": "condicional",
               "deseo": "deseo", "pregunta": "pregunta", "prediccion": "predicción"},
    Polarity: {"afirmativa": "afirmativa", "negativa": "negativa"},
    PublishedState: {"vigente": "Vigente", "reemplazada": "De una versión anterior del documento", "retractada": "Retirada"},
    EstadoRevelacion: {"vigente": "Vigente", "corregida": "Corregida", "revocada": "Revocada"},
    DimensionTemporal: {"mundo": "Tiempo del mundo", "vigencia": "Vigencia", "sesion_origen": "Sesión de origen",
                        "revelacion": "Sesión en que se reveló", "registro": "Fecha de registro"},
    CorrectionOp: {"editar": "Edición", "retractar": "Retirada", "fusionar": "Fusión", "separar": "Separación",
                   "cambiar_visibilidad": "Cambio de visibilidad", "deshacer": "Deshacer", "revelar": "Revelación",
                   "revocar_revelacion": "Revocación de una revelación"},
    MotivoNoAplicada: {
        "regla_no_activada": "La revelación automática no está activada en este ámbito.",
        "sesion_no_compartida": "La sesión no está marcada como compartida o no tiene participantes.",
        "destinatarios_no_autorizados": "Algún destinatario no participa en la sesión.",
        "destinatario_no_resuelto": "No se sabe a quién se refiere el texto.",
        "comunicacion_ambigua": "El texto no deja claro que se haya comunicado.",
        "evidencia_insuficiente": "La cita no basta para sostenerlo.",
        "nivel_no_admisible": "Contiene algo que solo puede revelar una persona.",
        "cierre_incompleto": "Los destinatarios no verían algo que hace falta para entenderlo, o alguien había cerrado la cita. Si deben saberlo, revélalo tú.",
        "elemento_no_publicado": "Algún elemento no está publicado.",
        "sin_destinatarios": "No hay nadie a quien revelárselo."},
}


#: Para una entidad de la que este lector no ve ningún nombre. Nunca su id, ni si tiene nombre.
SIN_NOMBRE = "Sin nombre a la vista"
OCULTACION_SEGUIDA = "Contiene un texto que alguien ocultó en otra versión del documento."
OCULTACION_DUDOSA = ("En esta versión se ha retocado o borrado algo que alguien ocultó, y podría seguir aquí con otras palabras. Queda "
                     "oculto hasta que lo decidas.")
TEXTO_NUEVO_ESPERA = ("Hay texto nuevo en un documento en el que falta algo que alguien ocultó: podría ser eso mismo con otras palabras. Queda "
                      "oculto hasta que lo decidas; puedes hacerlo de una vez.")
DICE_OCULTADO = ("Hay pasajes que dicen algo de lo que alguien ocultó, entero o en parte. Mientras, no se lee nada de ellos, tampoco lo que ya se "
                 "leía: la cita de una versión anterior, si nadie la ocultó, sigue donde estaba. Solo se abren uno a uno, después de mirarlos.")
SIGUEN_OCULTOS = "Lo que dice algo de lo que alguien ocultó sigue oculto: ábrelo uno a uno."
ORDEN_SIN_VERLO = ("Una orden ha cambiado también esto, que quien la dio no ve, y no se le ha dicho. Míralo: si está bien así, da el aviso por "
                   "visto; si no, corrígelo o deshaz la orden.")
SIGUE_APARTE = ("Una orden ha cerrado o retirado un hecho, y hay otro igual que quedó aparte: ese no ha cambiado y se sigue leyendo. Quien la dio "
                "no lo ve, y no se le ha dicho. Míralo: si está bien así, da el aviso por visto; si no, decide también sobre él.")
#: En lugar de lo que dice algo que nadie puede ver.
DENEGADO = "está «denegado», y aquí no se dice qué es"
#: A quién, si no toca decir de quién se trata.
A_ALGUIEN = "alguien"
#: Los cuatro hablan solo de esto: que hubiera otra cosa que era lo mismo, quien lo lee puede no saberlo.
SIGUE_COPIADO = ("Está así por una orden que no la nombraba: valía también para ella cuando se dio. Sigue así aunque se deshaga aquella orden, "
                 "salvo que se pida también para esta. Si está bien, da el aviso por visto.")
SIGUE_SIENDO_UNO = ("Quién puede verlo se decidió en una orden que no lo nombraba: valía también para esto cuando se dio, y así sigue, aunque dejara "
                    "verlo a más gente que alguna orden anterior. Deshacer aquella orden lo devuelve a como estaba; cambiar ahora quién puede verlo "
                    "vale solo para esto. Si está bien, da el aviso por visto.")
SIGUE_RETIRADA_SIENDO_UNA = ("Se retiró con una orden que no la nombraba: valía también para ella cuando se dio, y sigue retirada. Deshacer aquella "
                             "orden la recupera. Si está bien, da el aviso por visto.")
SIGUE_RETIRADO_SIENDO_UNO = ("Se retiró con una orden que no lo nombraba: valía también para él cuando se dio, y sigue retirado. Deshacer aquella "
                             "orden lo recupera. Si está bien, da el aviso por visto.")
COPIA_NO_RECUPERABLE = "Lo que habías marcado ya no se puede recuperar así. Mira otra vez lo que hay."
SIN_NADIE = "Hay avisos pendientes que no le salen a nadie."
SIN_NADIE_DOCUMENTOS = "Hay documentos sin clasificar que no ve nadie: hasta que se clasifiquen, quien juega no lee ninguna de sus citas."
SIN_NADIE_CONCEDER = ("Para decidirlo hace falta una persona del ámbito que clasifique, dirija y vea lo secreto y lo futuro: concede lo que falte a la "
                      "persona adecuada (queda en el registro) y que decida ella.")
#: Siempre, haya o no algo así: si saliera solo cuando lo hay, diría a quien administra que hay algo de una persona.
SIN_NADIE_CERRADO = ("Puede haber cosas que no abra ningún permiso, por estar en el nivel «denegado» o ser de una sola persona: esas no se pueden "
                     "decidir desde la web concediendo permisos. Esto se dice siempre, las haya o no.")
#: Siempre la misma, haya o no algo que no salga: así no engaña y no delata nada.
VER_COMO = "Estás viendo la bóveda como otro. Puede haber cosas que ve y tú no: aquí no salen, y no se dice si las hay."
EXCEPCIONAL = ("Estás usando un acceso excepcional: es de solo lectura, caduca y cada consulta queda en el registro. Enseña lo de este ámbito y "
               "lo general de la bóveda y del mundo; de la campaña que lo contiene, nada.")
#: Para la pantalla que lo abre.
ABRIR_EXCEPCIONAL = ("Vas a leer, sin poder cambiar nada, lo de este ámbito, también lo secreto, y lo general de la bóveda y del mundo. No verás lo de "
                     "la campaña que lo contiene ni lo de otras partidas. Caduca, cada consulta queda en el registro y lo ven quienes dirigen o "
                     "administran el ámbito, que pueden revocarlo.")
#: Para la pantalla que concede `dirigir`.
CONCEDER_DIRIGIR = ("Quien dirige ve todo lo de ese ámbito y de lo que cuelga de él: secretos, futuro y lo que sabe cada personaje. Dirigir la "
                    "bóveda entera abre todas sus campañas y partidas, y dirigir una campaña, todas sus partidas. Si además "
                    "juega en una de esas partidas, verá lo de los demás personajes salvo que mire con el suyo o use «ver como».")
#: Para la pantalla que hace pública una bóveda.
PUBLICAR_BOVEDA = ("Cualquiera podrá leer lo general y la referencia de esta bóveda, también sin cuenta y también quien solo administra; no lo de "
                   "campañas y partidas ni lo reservado. Queda en el registro y se avisa a quienes dirigen algo en ella.")
AVISOS_DE_BOVEDA = {
    "publicar_boveda": "Una bóveda en la que diriges se ha hecho pública: cualquiera puede leer lo general y la referencia, también sin cuenta.",
    "dejar_de_publicar_boveda": "Una bóveda en la que diriges ha dejado de ser pública."}
AVISOS_DE_CUENTA = {
    "crear_cuenta": "Se creó tu cuenta, con un código para poner la contraseña.",
    "restablecer_contrasena": "Se restableció el acceso a tu cuenta: la contraseña anterior dejó de valer y se generó un código para poner otra.",
    "canjear_codigo": "Se usó el código y se puso una contraseña nueva. Si no fuiste tú, dilo: quien lo generó también podía usarlo."}
DESHACE_ABRE = "Al deshacerla, vuelve a estar más a la vista lo que se indica, también lo que llegó después."
DESHACE_CIERRA = "Al deshacerla, queda más reservado lo que se indica, también lo que llegó después."
DESHACE_ESPERA = "Lo que no se puede saber queda oculto, a la espera de que alguien lo decida."
#: Con una parada, el proceso termina con un código que systemd no relanza (`deploy/systemd/s9-knowledge-ingesta.service`).
ARRANCAR_INGESTA = "hay que volver a arrancar en el servidor el servicio «s9-knowledge-ingesta», que no arranca solo"
LEVANTAR_PARADA = ("La ingesta se detuvo por una emergencia y ningún trabajo avanza. Al levantar la parada, los documentos pendientes de TODAS "
                   f"las bóvedas pueden volver a procesarse, pero no basta con eso: después {ARRANCAR_INGESTA}. Hazlo solo si la causa está "
                   "resuelta. El trabajo que se interrumpió no continúa solo: hay que reanudarlo aparte.")


_LISTA_DEL_CIERRE = "La lista enseña lo que ves tú: puede haber más."
CIERRE_DOCUMENTO = ("Lo que un documento tenga más abierto que su nuevo nivel se cierra con él: sus fragmentos, sus citas y lo que solo se apoya en "
                    f"ellas. Lo que tiene además otra fuente se queda con el nivel de esa. {_LISTA_DEL_CIERRE}")
CONFIRMA_DOCUMENTO = ("Confirmar el nivel que ya tiene un documento también es cerrarlo: desde entonces, quien no pueda verlo no lee sus citas, tampoco "
                      f"las que hoy lee sin que se le diga de dónde son, ni lo que solo se apoya en ellas. {_LISTA_DEL_CIERRE}")
#: Siempre que se propone, tenga o no el documento alguna parte así: si constara solo a veces, diría que la hay.
ABRIR_A_DIRECCION = ("Al pasarlo de «{0}» a «Dirección», lo que su fuente ya diera como público puede seguir a la vista: para cerrarlo todo, "
                     "confírmalo en «{0}».")
#: Siempre, donde salga o pueda salir la lista de quién deja de leer algo: si constara solo a veces, diría que hay algo que no sale.
LO_QUE_VES = ("Aquí sale solo lo que ves tú. Puede haber más, y algo que se apoya en lo que cierras puede seguir leyéndose por otra cita que no ves.")
#: Siempre que se confirma la visibilidad de una entidad, un hecho o un acontecimiento, sin mirar si está unido a otro.
SI_ESTA_UNIDO = ("Si esto está unido a otra cosa, cerrarlo vale también para ella aunque luego se separen; abrirlo o devolverlo al nivel de su fuente, no. "
                 "Para cerrar las dos en el nivel que ya tiene, repite la orden.")
REVELADO_SIGUE = ("Lo que una persona reveló sigue concedido hasta que se revoque. Se cierran, y hay que revelarlas otra vez, las citas de este "
                  "documento y lo que concedió la regla automática de las sesiones y solo se apoya en ellas.")
SIN_CLASIFICAR = ("Está sin clasificar: hasta que se clasifique, quien juega no leerá ninguna de sus citas, ni siquiera reveladas, ni lo que solo se "
                  "apoya en ellas, salvo que alguien se lo revele. Dejarlo en «Secreto» lo cierra entero: después, sus citas se leen solo si se revelan.")
VER_LO_SIN_CLASIFICAR = "Lo recién leído está sin clasificar: para verlo hacen falta, en la raíz de la bóveda, los permisos «Dirigir», «Clasificar», «Ver lo " \
    "secreto», «Ver lo futuro» y «Ver la referencia»."
NOTAS_AJENAS = "Las notas personales de otras personas no se ven aquí: puede haberlas. No se pierden; cada una sigue viendo las suyas."
FUSION_APARTE = "No se fundirían las entidades que se indican: quien ve solo una sabría que es la otra. Quedaría dicho que son la misma, y lo " \
    "vería solo quien dirige o ya lo sabe por alguna fuente. Para fundirlas de todos modos hay que confirmar aparte que se revela."
FUSION_REVELA = "Al fundirlas, cualquiera que vea una de ellas sabrá que son la misma."
QUEDA_SIN_CLASIFICAR = "Algo de lo que se indica dejaría de verse hasta que alguien lo clasifique."
NOTA_SUELTA = "Lo que anotaste se conserva, aunque ya no está publicado aquello de lo que habla."
AL_REGISTRAR_SESION = "Su título lo ven los personajes que participan y, si es compartida, todo el que llegue a ella; lo que la cite, también. " \
    "Lo ya revelado no cambia. Si está activada la regla de las sesiones compartidas, puede revelar además algo que aquí no se ve."
PRIMERA_SESION = "Es la primera de este ámbito: desde ahora cada persona ve solo hasta la sesión que tenga fijada, y nada si no tiene ninguna; " \
    "lo que se reveló sin sesión deja de verse."
AL_REGISTRAR_MIEMBRO = "Lo que ya se reveló al grupo no se le abre ni se le quita. Desde ahora recibe lo que se revele al grupo en esas sesiones."
AL_REVELAR = "Puede llegar además a personajes que aquí no ves. Quien aún no haya llegado a la sesión en que se revela no lo verá todavía."
SUSTITUYE_DECISIONES = "Cambia también lo que alguien había decidido antes sobre lo que se indica."
REGRESO_IGUAL = "Ha vuelto con el mismo contenido. Si lo readmites, lo que se publicó de él vuelve a verse enseguida, y se procesa otra vez."
REGRESO_DISTINTO = ("Ha vuelto con otro contenido. Si lo readmites, se procesa y solo se verá lo de la versión nueva: lo anterior sigue "
                    "retirado.")


NOMBRE_SE_LEE = "El nombre se sigue leyendo en lo que quede abierto de esta lista."
NOMBRE_EN_TITULOS = "También se lee en el título o la ruta de los documentos que se indican: esta orden no los cambia."
NOMBRE_SIN_COMPROBAR = ("La orden se ha aplicado, pero no se ha podido mirar si entretanto se publicó algo más con ese nombre. Vuelve a "
                        "comprobarlo.")
NOMBRE_LIMITES = ("Puede haber más en ámbitos que no alcanzas. Solo se reconoce el nombre escrito igual, por palabras enteras y sin mirar mayúsculas "
                  "ni tildes: no se detectan otras formas, como un diminutivo, solo una parte del nombre o una errata. Tampoco se miran otros "
                  "nombres o alias que lo contengan, las fechas de los eventos ni las notas y motivos escritos a mano, ni lo que se "
                  "publique después.")
ASIGNAR_DIRECCION = ("Registrarlo no hace miembro a nadie, tampoco a ti. El paso siguiente es asignar quién lo "
                     "dirige: su pertenencia y sus permisos.")


def _palabras(t: str) -> str:
    plano = "".join(c for c in unicodedata.normalize("NFKD", t).casefold() if not unicodedata.combining(c))
    palabras = " ".join(re.findall(r"[^\W_]+", plano))
    return f" {palabras} "


def nombra(texto_literal: str, nombre: str) -> bool:
    """¿Se lee el nombre, por palabras enteras, sin mirar mayúsculas, tildes ni puntuación?"""
    n = _palabras(nombre)
    return n in _palabras(texto_literal) if n.strip() else nombre in texto_literal


def dato_de_evento(evento: str, dato: str, es_lugar: bool) -> str:
    return f"{evento}, {'lugar' if es_lugar else 'fecha'}: {dato}"


def misma_identidad(nombres: Sequence[str]) -> str:
    return f"{nombres[0]} y {nombres[1]} son la misma identidad"


def cita(texto_literal: str) -> str:
    return f"«{texto_literal}»"


def texto(valor: StrEnum) -> str:
    return _TEXTOS[type(valor)][valor.value]


def revelado(orden: int | None = None, titulo: str | None = None) -> str:
    """El número, solo para quien dirige: los que faltan dirían cuántas sesiones no ve."""
    return "Revelado por la dirección" + (f" en la sesión {orden}" if orden is not None else f" en la sesión «{titulo}»" if titulo else "")


def frase(c: ClaimView, hablante: str | None) -> str:
    """La afirmación en una línea, sin presentar como hecho lo que es rumor, creencia o hipótesis."""
    objeto = c.object_label or ""
    t = f"{c.subject_label} — {'no ' if c.polarity == Polarity.negativa else ''}{c.predicate.label_es} — {objeto}"
    if c.modality != Modality.hecho:
        t += f" ({texto(c.modality)})"
    a = c.attribution
    if a is None or (a.kind in (AttributionKind.narrador, AttributionKind.documento) and a.stance in (None, Postura.afirma)):
        return t
    quien = hablante or {"rumor": "Rumor", "fuente": "Una fuente citada", "personaje": "Un personaje"}.get(
        a.kind.value, texto(a.kind))
    return f"{quien}{f' ({texto(a.stance)})' if a.stance else ''}: {t}"


def espera(nuevos: Sized, dicen: Sized) -> str:
    """Por qué espera decisión algo de un documento."""
    return " ".join([*([TEXTO_NUEVO_ESPERA] if nuevos else []), *([DICE_OCULTADO] if dicen else [])])


#: Siempre el mismo, falte por lo que falte: si dijera que es por permisos, diría que hay algo que no se ve.
SIN_IMAGEN = "La imagen de esta página no está disponible."
