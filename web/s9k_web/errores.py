"""Errores que ve el cliente (PROPUESTA §5.8.5). Ninguno lleva ids, nombres ni motivos: lo que un lector
no ve y lo que no existe dan exactamente la misma respuesta."""
from __future__ import annotations

from typing import Any, Sequence


class ErrorLectura(Exception):
    estado = 500
    mensaje_es = "No se ha podido completar la consulta."

    def __init__(self) -> None:                       # sin argumentos: no hay dónde escribir el motivo
        super().__init__(self.mensaje_es)


class NoEncontrado(ErrorLectura):
    estado = 404
    mensaje_es = "No se ha encontrado lo que buscas."


class SinPermiso(ErrorLectura):
    """Solo por falta de rol, y se decide ANTES de mirar si el objeto pedido existe."""

    estado = 403
    mensaje_es = "Tu cuenta no tiene permiso para usar esta función."


class SoloLectura(SinPermiso):
    """Se está mirando como otro, con un personaje o con un acceso excepcional."""

    mensaje_es = "Aquí solo se puede leer. Vuelve a tu propia vista para dar una orden."


class PeticionInvalida(ErrorLectura):
    """La petición está mal formada, con independencia de lo que haya publicado."""

    estado = 400
    mensaje_es = "La petición no es válida."


class NoDisponible(ErrorLectura):
    estado = 503
    mensaje_es = "La bóveda se está actualizando. Vuelve a intentarlo en unos segundos."


class CredencialesInvalidas(ErrorLectura):
    """La misma para una cuenta inexistente, una desactivada y una contraseña equivocada."""

    estado = 401
    mensaje_es = "El nombre o la contraseña no son correctos."


class SesionNoValida(ErrorLectura):
    estado = 401
    mensaje_es = "Tienes que iniciar sesión."


class DemasiadosIntentos(ErrorLectura):
    """También para nombres que no existen: no dice si la cuenta existe."""

    estado = 429
    mensaje_es = "Demasiados intentos. Espera unos minutos antes de volver a probar."


class DemasiadosALaVez(ErrorLectura):
    """No se ha llegado a comprobar nada: no cuenta como intento y no dice si la cuenta existe."""

    estado = 503
    mensaje_es = "Ahora mismo hay demasiadas personas entrando a la vez. Inténtalo de nuevo en unos segundos."


class AmbitoNoDisponible(NoEncontrado):
    """La misma para un ámbito sin registrar y para uno que la persona no alcanza."""

    estado = 409
    mensaje_es = ("Ese ámbito no está registrado o no puedes usarlo. Elige uno de la lista o pide a quien administra que "
                  "registre la campaña o la partida.")


class OrdenNoAplicable(ErrorLectura):
    """La orden estaba autorizada y no se ha podido aplicar. El motivo queda en el registro: el texto del
    escritor puede nombrar cosas que quien la da no ve."""

    estado = 409
    mensaje_es = "No se ha podido aplicar la orden. Comprueba que los datos siguen siendo actuales."


class NadaQueProcesar(OrdenNoAplicable):
    mensaje_es = ("No hay ningún documento de esa bóveda que procesar: todavía no se ha mirado su carpeta, o no tiene ninguno que se pueda leer. No se "
                  "ha puesto nada en la cola. Lo que se encuentre al mirarla entrará solo.")


class ConcesionPropia(OrdenNoAplicable):
    mensaje_es = ("No puedes concederte a ti mismo acceso a lo que se cuenta en la bóveda. Si lo necesitas para administrar, abre un acceso "
                  "excepcional: pide tu contraseña y un motivo, caduca y queda en el registro.")


class OtraParada(OrdenNoAplicable):
    mensaje_es = "Ha habido otra parada. Revísala: no se ha levantado ninguna."


class ClasificacionCambiada(OrdenNoAplicable):
    mensaje_es = "El ámbito o el nivel del documento han cambiado mientras tanto. No se ha escrito nada: vuelve a cargarlo y repite la orden."


class AmbitoYaRegistrado(OrdenNoAplicable):
    """No dice cómo está escrito: quien registra ámbitos puede no ver el que ya hay."""

    mensaje_es = ("Ya hay uno registrado ahí con ese nombre, escrito de otra forma (mayúsculas, tildes o signos). No se ha creado otro ni se "
                  "ha cambiado su nombre.")


class CierreSinVer(OrdenNoAplicable):
    """La orden lleva la huella de lo que se enseñó antes; falta, o ya no es eso."""

    mensaje_es = "Cerrar este documento, o confirmar el nivel que ya tiene, cierra también otras cosas. Revisa cuáles antes de confirmarlo."


class AbiertasSinCita(OrdenNoAplicable):
    """Algo de lo que se abre no se verá (`sin_cita`, `siguen_sin_verse`), alguien seguirá o dejará de leer algo que se le
    reveló, o la orden vale también para otra cosa; y no se le había dicho a quien ordena, o ya no es lo que se le dijo. Se repite con su `huella`."""

    mensaje_es = "Parte de lo que abres no se verá, porque sus citas siguen cerradas. Revísalo: puedes abrirlas también o confirmarlo así."
    DEJAN = "Alguien dejará de leer algo que se le había revelado. Revísalo: puedes confirmarlo así, y revelárselo otra vez después."
    TAPAN = "Alguna cita de las que abres no se leerá: hay que abrir o clasificar antes su fragmento o su documento."
    TAMBIEN = "Lo que decides vale también para otra cosa. Revísalo antes de confirmarlo."

    def __init__(self, sin_cita: Sequence[Any], huella: str, siguen_revelados: Sequence[Any] = (), dejan_de_leer: Sequence[Any] = (),
                 vale_tambien: Sequence[Any] = (), siguen_sin_verse: Sequence[Any] = ()) -> None:
        super().__init__()
        self.sin_cita, self.huella, self.siguen_revelados = list(sin_cita), huella, list(siguen_revelados)
        self.dejan_de_leer, self.vale_tambien = list(dejan_de_leer), list(vale_tambien)
        self.siguen_sin_verse = list(siguen_sin_verse)
        self.mensaje_es = " ".join(t for t, hay in ((self.mensaje_es, sin_cita), (SiguenRevelados.mensaje_es, siguen_revelados),
                                                    (self.DEJAN, dejan_de_leer), (self.TAMBIEN, vale_tambien),
                                                    (self.TAPAN, siguen_sin_verse)) if hay) or self.mensaje_es


class SiguenRevelados(OrdenNoAplicable):
    """Lo mismo, al dar de baja un documento."""

    mensaje_es = "Alguien seguirá leyendo parte de esto, porque se le reveló. Revísalo: puedes anular la revelación o confirmarlo así."

    def __init__(self, siguen_revelados: Sequence[Any] = (), huella: str = "") -> None:
        super().__init__()
        self.siguen_revelados, self.huella = list(siguen_revelados), huella


class VistaCambiada(OrdenNoAplicable):
    """Solo si ha cambiado algo de lo que quien ordena ve."""

    mensaje_es = "Lo que ibas a decidir ha cambiado desde que lo viste. No se ha aplicado nada: revísalo y repite la orden."


class RegresoCambiado(OrdenNoAplicable):
    mensaje_es = "El documento ha vuelto a cambiar desde que lo viste. No se ha aplicado nada: revísalo y decide de nuevo."


class HayMasPorDecidir(OrdenNoAplicable):
    mensaje_es = "Lo que está por decidir en este documento no es lo que habías visto. Revísalo antes de decidirlo todo a la vez."


class AbrirUnoAUno(OrdenNoAplicable):
    mensaje_es = ("Lo que queda por decidir en este documento dice algo de lo que alguien ocultó: no se abre todo a la vez. Míralo y ábrelo "
                  "uno a uno.")


class DocumentoMasReservado(OrdenNoAplicable):
    mensaje_es = "El documento es más reservado que ese nivel. Cambia antes el del documento, o elige uno tan reservado como el suyo."


class SinSeleccion(PeticionInvalida):
    """Una orden sobre una bóveda sin decir desde qué vista se da: falta `ServicioOrdenes.en(seleccion)`."""


class NoSePuedeCorregir(OrdenNoAplicable):
    """La misma si toca algo que quien la pide no ve o que no dirige, o si el escritor no la admite."""

    mensaje_es = "No se puede hacer ese cambio desde aquí. No ha cambiado nada."


class SoloVistaPrevia(OrdenNoAplicable):
    """El escritor aún no comprueba si algo ha cambiado desde lo que se enseñó: confirmar sería a ciegas."""

    mensaje_es = "Por ahora solo se puede ver qué cambiaría: confirmarlo todavía no está disponible. No ha cambiado nada."


class SinDestinatarios(OrdenNoAplicable):
    mensaje_es = "No hay a quién revelarlo: no lo recibiría nadie que veas. No ha cambiado nada."


class RevelacionNoAdmitida(OrdenNoAplicable):
    """También al repetir una que no abrió todo lo que ve quien la repite. No dice qué falta."""

    mensaje_es = "No se puede revelar así. Si ya lo habías revelado, revócalo y vuelve a revelarlo. No ha cambiado nada."


class NoSePuedeDeshacer(OrdenNoAplicable):
    """La misma si afecta a algo que quien la pide no ve, si algo posterior lo impide o si ya está deshecha."""

    mensaje_es = "No se puede deshacer desde aquí. No ha cambiado nada."


class DeshacerSinVer(OrdenNoAplicable):
    """La orden lleva la huella de lo que se enseñó antes; falta, o ya no es eso."""

    mensaje_es = "Deshacer esta corrección abre, cierra o cambia otras cosas. Revisa la lista antes de confirmarlo."


class DeshacerAntesOtra(OrdenNoAplicable):
    """`antes`: las que hay que deshacer, en orden. Solo la recibe quien las ve todas."""

    mensaje_es = "Otra orden posterior oculta lo mismo. Hay que deshacer antes esa."

    def __init__(self, antes: Sequence[str]) -> None:
        super().__init__()
        self.antes = list(antes)


class AbiertoEnOtroAmbito(OrdenNoAplicable):
    mensaje_es = "Lo que abrió esa orden está ahora en otro ámbito, y deshacerla no lo cerraría. Hay que cerrarlo allí."


class FaltaDecidir(OrdenNoAplicable):
    """Faltan piezas que quien ordena sí ve: no revela nada."""

    mensaje_es = ("Un fragmento se decide junto con sus citas y sus afirmaciones: elige el nivel de cada una. Abrir solo el "
                  "fragmento no abre lo demás.")


class FaltanPiezas(FaltaDecidir):
    mensaje_es = ("El nombre se lee en citas, afirmaciones o descripciones que seguirían abiertas: decide el nivel de cada una en la misma "
                  "orden. Puedes dejar alguna abierta, pero en ella se seguirá leyendo.")


class AplicadaEnParte(OrdenNoAplicable):
    """Falló a medias. Solo lleva ids de piezas que quien ordena acaba de decidir. Las tres listas juntas son todas."""

    mensaje_es = ("La orden se ha aplicado solo en parte. Lo pendiente no ha quedado más abierto de lo que estaba. Puedes repetir la "
                  "misma orden: lo ya aplicado no se repite.")

    def __init__(self, aplicadas: list[str], pendientes: list[str], sin_confirmar: list[str]) -> None:
        super().__init__()
        self.aplicadas, self.pendientes, self.sin_confirmar = aplicadas, pendientes, sin_confirmar


class NoSePuedeSubir(OrdenNoAplicable):
    """No se ha añadido el documento. El motivo, por su código; de la conexión y del servidor no se cuenta nada a quien no los administra."""

    MOTIVOS = {
        "ya_existe": "Ya hay algo con ese nombre en la carpeta de la bóveda, y no se sobrescribe. Ponle otro nombre al fichero.",
        "nombre_no_valido": "El nombre del fichero no sirve. Quítale barras y signos como : * ? \" < > |, y que no empiece por un punto.",
        "formato_no_admitido": "Ese formato no se lee.",
        "vacio": "Elige un fichero que no esté vacío.",
        "demasiado_grande": "El fichero es demasiado grande.",
        "sin_conexion": "Ninguna conexión que admita subidas llega a esta bóveda. Díselo a quien administra el sistema.",
        "varias_conexiones": "Hay más de una conexión con esta bóveda y no se sabe por cuál subirlo. Díselo a quien administra el sistema.",
        "sin_mirar": "Alguna de las conexiones que admiten subidas no contesta, o no tiene credencial, y podría ser la de esta bóveda. "
                     "Díselo a quien administra el sistema.",
        "sin_sitio": "En este servidor no queda sitio para recibirlo. Díselo a quien administra el sistema.",
        "sin_espacio": "En el servidor de los documentos no queda sitio.",
        "sin_permiso": "La cuenta de la conexión no puede escribir en esa carpeta. Díselo a quien administra el sistema.",
    }

    def __init__(self, codigo: str) -> None:
        super().__init__(codigo)
        self.codigos = [codigo]
        self.mensaje_es = "No se ha subido. " + self.MOTIVOS.get(codigo, "El servidor de los documentos no ha respondido o no lo admite.")


class SinConfirmar(ErrorLectura):
    """Algo falló cuando la orden ya se estaba ejecutando y no se ha podido comprobar si quedó hecha."""

    estado = 503
    mensaje_es = "No se sabe si la orden se ha aplicado. Vuelve a cargar y míralo antes de repetirla."


class PudoSustituirse(SinConfirmar):
    mensaje_es = ("El servidor de los documentos ha contestado como si ya hubiera un fichero con ese nombre y lo hubiera sustituido. No lo repitas: "
                  "míralo en Nextcloud. Si se sustituyó, en los detalles del fichero, en «Versiones», se puede restaurar la anterior.")


class SubidaEnMarcha(ErrorLectura):
    estado = 503
    mensaje_es = "Ya se está subiendo otro documento, y va de uno en uno. No se ha subido nada: vuelve a intentarlo cuando acabe."


class DemasiadoLento(ErrorLectura):
    estado = 408
    mensaje_es = "El fichero ha tardado demasiado en llegar. No se ha subido nada."
