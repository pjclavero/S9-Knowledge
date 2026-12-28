"""Escritor canónico único (B06): `s9k_contrato.publicacion.KnowledgeWriter`.

Cada orden es UNA transacción del almacén: se lee el estado publicado, se planifica (puro) y se
ejecuta el plan entero o nada. El almacén bloquea la bóveda durante la transacción, así que dos
publicaciones de la misma bóveda se suceden. Repetir una orden ya aplicada no escribe nada.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Mapping, Protocol, Sequence, TypeVar

from s9k_contrato.comun import AmbitoRef, NivelAmbito, NivelVisibilidad, subclave_texto
from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.errores import CodigoError
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz, derive_id, vault_de
from s9k_contrato.publicacion import (
    Correction,
    Grupo,
    Membresia,
    PublicationReceipt,
    PublicationState,
    Rejection,
    Revelacion,
    Sesion,
)
from s9k_contrato.web import ContextoLector

from ..errores import ConfiguracionInvalida, EsquemaIncompleto, es_pasajero
from . import alcance, catalogo, fuentes, modelo as M, reclasificacion, repaso, resolucion
from .alcance import CLAVE_DUPLICADA, puede_nombrarse
from .contexto import Contexto, NoAplicable, ambito_ref
from .correcciones import ReciboCorreccion
from .estado import Borrador, LecturaEstado, Plan
from .lote import PlanificadorLote, motivos_de_rechazo, rechazado, recibo
from .migracion import NO_VERIFICADA, InformeMigracion, planificar_migracion
from .reclasificacion import NO_RECLASIFICABLE, InformeReclasificacion, guardar_lote
from .revelaciones import Efecto, aplicar

if TYPE_CHECKING:
    from s9k_contrato.motor import CandidateLookup

    from ..lector_bovedas import DocumentoPublicado

T = TypeVar("T")


class Transaccion(LecturaEstado, Protocol):
    def ejecutar(self, plan: Plan) -> None: ...


class Almacen(Protocol):
    def en_transaccion(self, vault_id: str, trabajo: Callable[[Transaccion], T]) -> T:
        """Ejecuta `trabajo` con la bóveda bloqueada. Confirma al terminar; una excepción revierte todo.
        Puede repetir `trabajo` entero ante un fallo transitorio."""
        ...

    def leer_con(self, vault_id: str, trabajo: Callable[[LecturaEstado], T]) -> T:
        """Todas las lecturas de `trabajo` en UNA transacción: nunca se mezclan dos revisiones."""
        ...


def _reloj() -> datetime:
    return datetime.now(timezone.utc)


class EscritorCanonico:
    def __init__(self, almacen: Almacen, reloj: Callable[[], datetime] = _reloj) -> None:
        self._almacen, self._reloj = almacen, reloj

    @property
    def almacen(self) -> Almacen:
        """Para leer lo publicado por el mismo camino que el escritor (`leer_con`). Escribir, solo con las órdenes de aquí."""
        return self._almacen

    # ------------------------------------------------------------- KnowledgeWriter
    #: `publish` acepta el texto de toda la versión. Quien publica un documento por partes debe pasarlo.
    admite_version = True
    #: Y con qué ámbito y nivel se construyó el lote, para no publicar con los que una persona acaba de cambiar.
    admite_vigente = True

    def publish(self, batch: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None = None, *,
                version: Mapping[str, SourceChunk] | None = None,
                vigente: tuple[AmbitoRef, NivelVisibilidad] | None = None) -> PublicationReceipt:
        """`version`: todos los fragmentos de la versión a la que pertenece el lote. Solo se lee su texto, para saber si lo
        que una persona ocultó en la versión anterior sigue en la nueva; sin él, lo que no venga en `chunks` cuenta como
        retocado y lo nuevo queda restringido (`ocultacion`). `vigente`: lo que dio `ambito_y_nivel` al construir el lote; si
        al publicarlo ya no es eso, se rechaza entero con `CLASIFICACION_CAMBIADA`: se rehace y se repite."""
        rechazos = motivos_de_rechazo(batch, chunks)
        if rechazos:                                         # sin tocar el grafo
            return rechazado(Contexto(Borrador(_Vacio(batch.vault_id)), self._reloj()), batch.batch_id, rechazos)
        return self._orden(batch.vault_id, batch.batch_id, lambda cx: self._lote(cx, batch, chunks, version, vigente), lote=True)

    @staticmethod
    def _lote(cx: Contexto, lote: KnowledgeBatch, chunks: Mapping[str, SourceChunk] | None,
              version: Mapping[str, SourceChunk] | None = None,
              vigente: tuple[AmbitoRef, NivelVisibilidad] | None = None) -> PublicationReceipt:
        if vigente is not None:
            fuentes.comprobar_vigente(cx, (c.document_id for i, c in (chunks or {}).items() if i in lote.chunk_ids_processed),
                                      vigente[0].ambito_id, vigente[1])
        traducido = resolucion.traducir(cx.b, lote, [*lote.ambito.cadena, lote.ambito.ambito_id])[0] if lote.ambito else lote
        revisiones = [(c.document_id, c.document_revision) for i, c in (chunks or {}).items() if i in lote.chunk_ids_processed]
        citados = {e.document_id for e in lote.evidences} - {i for i, _ in revisiones}      # solo citado: no trae versión nueva
        fuentes.reponer_por_ingesta(cx, [*revisiones, *((i, 0) for i in citados)])
        r = PlanificadorLote(cx, traducido, chunks, (version or {}).values()).ejecutar()
        if chunks is not None and r.state != PublicationState.rechazado and not cx.b.plan().vacio:
            guardar_lote(cx, lote, dict(chunks))              # el original, por si su documento cambia de ámbito
        return r

    def apply_correction(self, correction: Correction, *, lectores: Sequence[ContextoLector] | None = None) -> PublicationReceipt:
        """`lectores`: con qué ojos mira quien ordena (`quien`): los contextos con que se le enseñan las cosas, uno por ámbito que
        alcanza, calculados desde su sesión y nunca recibidos con la petición. La respuesta no dice nada de lo que no ve. Sin
        ellos, el recibo lleva `sin_lectores`; una lista vacía o de otra bóveda es un error de quien llama."""
        quien = _lectores(correction.vault_id, lectores)

        def planificar(cx: Contexto) -> PublicationReceipt:
            cx.lectores = quien
            efecto = alcance.planificar_correccion(cx, correction)
            r = self._recibo_efecto(cx, correction.correction_id, efecto)
            suyo = dict(decisiones_sustituidas=alcance.sustituidas(cx), equivalencias=efecto.equivalencias,
                        identidad_revelada=efecto.identidad_revelada, sin_clasificar=alcance.quedan_sin_clasificar(cx),
                        abiertas_sin_cita=alcance.abiertas_sin_cita(cx), denegado_por=alcance.denegado_por(cx),
                        siguen_revelados=alcance.siguen_revelados(cx, alcance.las_que_edita(correction)),
                        revelada_aunque_cerrado=alcance.revelada_aunque_cerrado(cx), dejan_de_leer=(dejan := alcance.dejan_de_leer(cx)),
                        con_todo_lo_suyo=alcance.con_todo_lo_suyo(dejan), siguen_sin_verse=alcance.siguen_sin_verse(cx),
                        vale_tambien=alcance.vale_tambien(cx),
                        copias_cerradas=efecto.copias_cerradas, ya_no_estan=efecto.ya_no_estan)
            return ReciboCorreccion(**r.model_dump(), **suyo)
        r = self._orden(correction.vault_id, correction.correction_id, planificar, correccion=correction)
        # Siempre con los mismos campos, también rechazada o repetida: que faltara uno ya diría algo.
        return ReciboCorreccion(**{**r.model_dump(), "sin_lectores": quien is None})

    def alcance_de(self, correction: Correction, *, lectores: Sequence[ContextoLector] | None = None) -> alcance.Alcance:
        """Qué haría hoy esa corrección, sin escribir nada: por elemento, cómo está y cómo quedaría (`ElementoAfectado`); y, si no
        se puede dar, por qué. Son los mismos pasos que `apply_correction`. Al deshacer, lanza `NoAplicable` si lo que se quiere
        deshacer no consta. Sin `lectores` puede nombrar cosas que quien pregunta no ve: quien la llama lo comprueba antes de
        enseñar nada. Con ellos (como en `apply_correction`), solo lo que ve."""
        return self._alcance(correction.vault_id, lambda _: correction, lectores)

    def alcance_de_deshacer(self, vault_id: str, correction_id: str, *, copias: Sequence[str] = (),
                            lectores: Sequence[ContextoLector] | None = None) -> alcance.Alcance:
        """`alcance_de` la orden de deshacer esa corrección, recuperando esas `copias`."""
        return replace(self._alcance(vault_id, lambda hoy: alcance.deshacer_de(hoy, correction_id, copias), lectores), correction_id=correction_id)

    def _alcance(self, vault_id: str, orden: Callable[[Contexto], Correction],
                 lectores: Sequence[ContextoLector] | None) -> alcance.Alcance:
        quien = _lectores(vault_id, lectores)

        def mirar(tx: LecturaEstado) -> alcance.Alcance:
            hoy, cx = (Contexto(Borrador(tx), self._reloj()) for _ in range(2))
            cx.lectores = quien
            return alcance.alcance_de(cx, hoy, orden(hoy))
        return self._almacen.leer_con(vault_id, mirar)

    def apply_revelation(self, revelacion: Revelacion) -> PublicationReceipt:
        def planificar(cx: Contexto) -> PublicationReceipt:
            efecto = aplicar(cx, revelacion)
            return self._recibo_efecto(cx, efecto.guardada or revelacion.revelacion_id, efecto)
        return self._orden(revelacion.vault_id, revelacion.revelacion_id, planificar)

    # ------------------------------------------------------------- catálogo
    def registrar_ambito(self, ambito: AmbitoRef, nombre: str, por: str) -> PublicationReceipt:
        return self._catalogo(ambito.ambito_id, lambda cx: catalogo.registrar_ambito(cx, ambito, nombre, por))

    def crear_ambito(self, vault_id: str, nivel: NivelAmbito, nombre: str, por: str, padre_id: str | None = None) -> AmbitoRef:
        """Registra una campaña, una partida… dentro de otro ámbito (la raíz, si no se dice) y devuelve su referencia. El id
        sale del padre y del nombre: repetir la orden no crea otro. Lanza `NoAplicable` si no se puede, también si ya existe
        con el nombre escrito de otra forma: lo dice (`mensaje_es`, y su id en `objeto`) y no lo cambia."""
        nombre, raiz = " ".join(nombre.split()), ambito_raiz(vault_id)
        padre_id = padre_id or raiz
        if not nombre or not por.strip():
            raise NoAplicable(catalogo.CATALOGO, "registrar un ámbito exige su nombre y quién lo registra")
        padre = self._almacen.leer_con(vault_id, lambda tx: ambito_ref(Borrador(tx), padre_id))
        if padre is None and padre_id != raiz:
            raise NoAplicable(catalogo.CATALOGO, "el ámbito padre no está registrado en el catálogo", padre_id)
        a = AmbitoRef(ambito_id=derive_id("amb", vault_id, "catalogo", padre_id, subclave_texto(nombre)), nivel=nivel,
                      cadena=[*(padre.cadena if padre else []), padre_id])
        self._o_excepcion(self._catalogo(a.ambito_id, lambda cx: catalogo.registrar_ambito(cx, a, nombre, por, renombrar=False)),
                          a.ambito_id)
        return a

    def registrar_sesion(self, sesion: Sesion, *, vista: Mapping[str, Any] | None = None,
                         lectores: Sequence[ContextoLector] | None = None) -> PublicationReceipt:
        """`vista={"revision": n}`: la que tenía delante quien la registra. Si desde entonces han cambiado la sesión o sus propuestas,
        no se registra (`visto.VISTA_CAMBIADA`). `lectores`, como en `apply_correction`: ni eso ni el recibo cuentan las propuestas que
        no ve; la regla se aplica igual a todas."""
        quien = _lectores(sesion.vault_id, lectores)

        def registrar(cx: Contexto) -> Efecto:
            cx.lectores = quien
            return catalogo.registrar_sesion(cx, sesion, vista=vista)
        return self._catalogo(sesion.session_id, registrar)

    def registrar_grupo(self, grupo: Grupo) -> PublicationReceipt:
        return self._catalogo(grupo.grupo_id, lambda cx: catalogo.registrar_grupo(cx, grupo))

    def registrar_membresia(self, membresia: Membresia, *, vista: Mapping[str, Any] | None = None) -> PublicationReceipt:
        """`vista`, como en `registrar_sesion`: aquí cuentan la membresía y su grupo."""
        return self._catalogo(membresia.membresia_id, lambda cx: catalogo.registrar_membresia(cx, membresia, vista=vista))

    def registrar_precision(self, vault_id: str, objeto: str, precision: float, evaluador: str) -> PublicationReceipt:
        """`objeto`: id de la ejecución de evaluación que la midió."""
        return self._orden(vault_id, objeto, lambda cx: self._recibo_efecto(
            cx, objeto, catalogo.registrar_precision(cx, precision, evaluador)))

    def activar_regla(self, ambito_id: str, activa: bool, por: str) -> PublicationReceipt:
        return self._catalogo(ambito_id, lambda cx: catalogo.activar_regla(cx, ambito_id, activa, por))

    # ------------------------------------------------------------- fuentes
    def retirar_fuente(self, vault_id: str, document_id: str, *, autor: str, motivo: str,
                       lectores: Sequence[ContextoLector] | None = None) -> PublicationReceipt:
        """La fuente deja de verse y de sostener afirmaciones; nada se borra. Repetirla no escribe nada. Estas órdenes
        lanzan `NoAplicable` si no se pueden ejecutar: nunca devuelven un recibo rechazado. `lectores`, como en `apply_correction`: para que
        `ReciboCorreccion.siguen_revelados` solo diga lo que ve quien la retira."""
        quien, siguen = _lectores(vault_id, lectores), {}

        def retirar(cx: Contexto) -> None:
            cx.lectores = quien
            fuentes.retirar(cx, document_id, autor, motivo)
            siguen.clear()                                   # el almacén puede repetir la transacción
            siguen.update(alcance.siguen_revelados(cx))
        r = self._fuente(vault_id, document_id, retirar)
        return ReciboCorreccion(**r.model_dump(), siguen_revelados=siguen, sin_lectores=quien is None)

    def reponer_fuente(self, vault_id: str, document_id: str, *, autor: str, motivo: str) -> PublicationReceipt:
        return self._fuente(vault_id, document_id, lambda cx: fuentes.reponer(cx, document_id, autor, motivo))

    def admitir_version(self, vault_id: str, document_id: str, desde_revision: int, *, autor: str, motivo: str) -> PublicationReceipt:
        """El documento retirado puede volver con el contenido de esa revisión o de una posterior; lo de antes sigue retirado."""
        return self._fuente(vault_id, document_id, lambda cx: fuentes.admitir_version(cx, document_id, desde_revision, autor, motivo))

    def hash_publicado(self, vault_id: str, document_id: str) -> str | None:
        """El del contenido publicado, también si la fuente está retirada; `None` si no consta."""
        return self._almacen.leer_con(vault_id, lambda tx: fuentes.hash_publicado(Borrador(tx), document_id))

    def cambiar_ruta(self, vault_id: str, document_id: str, ruta: str) -> PublicationReceipt:
        """Renombrado o movido dentro de su bóveda: mismo `document_id`, otra ruta."""
        return self._fuente(vault_id, document_id, lambda cx: fuentes.cambiar_ruta(cx, document_id, ruta))

    def _fuente(self, vault_id: str, document_id: str, orden: Callable[[Contexto], None]) -> PublicationReceipt:
        if vault_de(document_id) != vault_id:
            raise NoAplicable(CodigoError.AISLAMIENTO_BOVEDA, "el documento es de otra bóveda", document_id)
        return self._o_excepcion(self._catalogo(document_id, orden), document_id)

    @staticmethod
    def _o_excepcion(r: PublicationReceipt, objeto: str) -> PublicationReceipt:
        if r.state == PublicationState.rechazado:            # quien da estas órdenes solo entiende excepciones
            raise NoAplicable(r.rejected[0].code, r.rejected[0].message_es, objeto)
        return r

    def resolver_aviso(self, vault_id: str, aviso_id: str, *, autor: str, motivo: str) -> PublicationReceipt:
        """Cierra un aviso de clase `contradiccion` dejando lo publicado. Quién puede darla lo decide la web: quien ve
        el aviso (`lectura.avisos_para`). Lanza `NoAplicable` si no consta, es de otra clase o falta la firma."""
        raiz = ambito_raiz(vault_id)                         # el recibo exige un id del contrato y un aviso no lo tiene

        def planificar(cx: Contexto) -> PublicationReceipt:
            cx.resolver_contradiccion(aviso_id, autor, motivo)
            return self._recibo_efecto(cx, raiz, None)
        return self._o_excepcion(self._orden(vault_id, raiz, planificar), aviso_id)

    def ambito_y_nivel(self, vault_id: str, document_id: str) -> tuple[AmbitoRef, NivelVisibilidad]:
        """Ámbito y nivel VIGENTES del documento (los publicados, que una persona pudo cambiar): con ellos se construye
        cualquier lote suyo, también el de una versión nueva. Uno que no se ha publicado, a la raíz y sin clasificar."""
        if vault_de(document_id) != vault_id:
            raise NoAplicable(CodigoError.AISLAMIENTO_BOVEDA, "el documento es de otra bóveda", document_id)
        return self._almacen.leer_con(vault_id, lambda tx: fuentes.ambito_y_nivel(Borrador(tx), document_id))

    def documentos_publicados(self, vault_id: str) -> list[DocumentoPublicado]:
        """`lector_bovedas.LectorPublicado`: permite rehacer el inventario perdido con los mismos ids."""
        from ..lector_bovedas import DocumentoPublicado
        return [DocumentoPublicado(**d) for d in self._almacen.leer_con(vault_id, lambda tx: fuentes.publicados(Borrador(tx)))]

    def crear_lookup(self, proveedores: Any = None) -> CandidateLookup:
        """La búsqueda del motor sobre lo PUBLICADO, con los proveedores del worker (`ConjuntoProveedores`)."""
        from .candidatas import CandidatasPublicadas
        return CandidatasPublicadas(self._almacen, getattr(proveedores, "embeddings", None),
                                    filtrar_privacidad=bool(getattr(proveedores, "externos_activos", False)))

    def cerrar(self) -> None:
        cerrar = getattr(self._almacen, "cerrar", None)
        if cerrar is not None:
            cerrar()

    # ------------------------------------------------------------- esquema
    def preparar_esquema(self) -> list[str]:
        """Crea lo que falte de sus restricciones e índices y devuelve los nombres. `EsquemaIncompleto` si algo choca."""
        return self._almacen.preparar_esquema()              # type: ignore[attr-defined]

    def exigir_esquema(self) -> None:
        """Para quien va a trabajar mucho antes de publicar: `ConfiguracionInvalida` si no se podría. Con el servidor caído no se
        sabe: no dice nada, y se comprueba al publicar."""
        try:
            self._almacen.comprobar_esquema()                # type: ignore[attr-defined]
        except EsquemaIncompleto as e:
            raise ConfiguracionInvalida(f"el esquema de Neo4j no está completo: {e}") from None
        except Exception as e:  # noqa: BLE001
            if not es_pasajero(e):                           # sin su mensaje: puede llevar la dirección del servidor
                raise ConfiguracionInvalida(f"no se puede comprobar el esquema de Neo4j: {type(e).__name__}") from None

    # ------------------------------------------------------------- mantenimiento
    def migrar_claves(self, vault_id: str, autor: str, motivo: str, *, simular: bool = True,
                      huella_simulada: str | None = None) -> InformeMigracion:
        """Recalcula las claves persistidas con otra versión (§4.3). Simula salvo orden expresa; ejecutar exige
        la huella de la simulación. Sobre datos publicados requiere autorización del propietario."""
        def planificar(tx: LecturaEstado, simulada: bool) -> tuple[Contexto, InformeMigracion]:
            cx = Contexto(Borrador(tx), self._reloj())
            cx.comprobar_formato()
            return cx, planificar_migracion(cx, simulada=simulada)
        if simular:
            return self._almacen.leer_con(vault_id, lambda tx: planificar(tx, True)[1])
        if not autor.strip() or not motivo.strip():
            raise NoAplicable(NO_VERIFICADA, "una migración se firma: faltan autor o motivo")

        def trabajo(tx: Transaccion) -> InformeMigracion:
            cx, inf = planificar(tx, False)
            if inf.vacia:
                return inf
            if inf.huella != huella_simulada:
                raise NoAplicable(NO_VERIFICADA, "el resultado no es el de la simulación indicada: simula de nuevo")
            repaso.anotar(cx)
            catalogo.asegurar_boveda(cx)
            _subir_revision(cx)
            cx.b.crear(M.MIGRACION, M.huella("migracion", vault_id, str(cx.revision + 1)), autor=autor, motivo_es=motivo,
                       huella_migracion=inf.huella, version_destino=inf.version_destino, afirmaciones=inf.afirmaciones,
                       separadas=inf.separadas, unidas=inf.unidas, apoyos=inf.apoyos, revision=cx.revision + 1,
                       registrado_en=cx.instante)
            tx.ejecutar(cx.b.plan())
            return inf
        return self._almacen.en_transaccion(vault_id, trabajo)

    def reclasificar_ambito(self, vault_id: str, documento_id: str, destino_id: str, autor: str, motivo: str, *,
                            nivel: NivelVisibilidad | None = None, simular: bool = True,
                            huella_simulada: str | None = None) -> InformeReclasificacion:
        """Pasa un documento a otro ámbito (§4.3.4), también desde la cuarentena. Simula salvo orden expresa; ejecutar
        exige la huella de la simulación. `nivel` solo puede restringir lo que declaró la fuente."""
        if not autor.strip() or not motivo.strip():
            raise NoAplicable(NO_RECLASIFICABLE, "una reclasificación se firma: faltan autor o motivo")

        def planificar(tx: LecturaEstado, simulada: bool) -> tuple[Contexto, InformeReclasificacion]:
            cx = Contexto(Borrador(tx), self._reloj())
            cx.comprobar_formato()
            return cx, reclasificacion.planificar(cx, documento_id, destino_id, nivel, autor, motivo, simulada=simulada)
        if simular:
            return self._almacen.leer_con(vault_id, lambda tx: planificar(tx, True)[1])

        def trabajo(tx: Transaccion) -> InformeReclasificacion:
            cx, inf = planificar(tx, False)
            if inf.vacia:
                return inf
            if inf.huella != huella_simulada:
                raise NoAplicable(NO_RECLASIFICABLE, "el resultado no es el de la simulación indicada: simula de nuevo")
            if (repetida := cx.b.unicidad_violada()):
                raise NoAplicable(CLAVE_DUPLICADA, "el resultado duplicaría algo ya publicado: no se escribe nada", repetida)
            repaso.anotar(cx)
            _subir_revision(cx)
            cx.b.crear(M.MIGRACION, M.huella("reclasificacion", vault_id, str(cx.revision + 1)), clase="ambito", autor=autor,
                       motivo_es=motivo, huella_migracion=inf.huella, documento_id=documento_id, origen_id=inf.origen,
                       destino_id=destino_id, nivel=inf.nivel, revision=cx.revision + 1, registrado_en=cx.instante)
            tx.ejecutar(cx.b.plan())
            return inf
        return self._almacen.en_transaccion(vault_id, trabajo)

    # ------------------------------------------------------------- común
    @staticmethod
    def _recibo_efecto(cx: Contexto, objeto: str, e: Efecto | None) -> PublicationReceipt:
        e = e or Efecto()
        return recibo(cx, objeto, PublicationState.publicado, [], revelaciones_aplicadas=e.aplicadas,
                      concesiones_creadas=e.concesiones, concesiones_revocadas=e.revocadas)

    def _catalogo(self, objeto: str, orden: Callable[[Contexto], Efecto | None]) -> PublicationReceipt:
        return self._orden(vault_de(objeto) or "", objeto, lambda cx: self._recibo_efecto(cx, objeto, orden(cx)))

    def _orden(self, vault_id: str, objeto: str, planificar: Callable[[Contexto], PublicationReceipt], *,
               lote: bool = False, correccion: Correction | None = None) -> PublicationReceipt:
        def trabajo(tx: Transaccion) -> PublicationReceipt:
            b = Borrador(tx)
            cx = Contexto(b, self._reloj())
            try:
                cx.comprobar_formato()
                r = planificar(cx)
            except NoAplicable as e:
                r = rechazado(cx, objeto, [Rejection(object_id=e.objeto or objeto, code=e.codigo, message_es=e.mensaje_es)])
                return ReciboCorreccion(**r.model_dump(), deshacer_antes=list(e.deshacer_antes)) if e.deshacer_antes else r
            if r.state == PublicationState.rechazado or b.plan().vacio:
                return r                                     # nada que escribir: ni recibo ni revisión nuevos
            repetida = b.unicidad_violada()
            if repetida:                                     # lo rechazaría el almacén: mejor un motivo que una excepción
                if correccion is not None and not puede_nombrarse(cx, correccion, repetida):
                    repetida = objeto
                return rechazado(cx, objeto, [Rejection(object_id=repetida, code=CLAVE_DUPLICADA, message_es=(
                    "El resultado duplicaría algo publicado después: corrígelo o retíralo antes. No se ha escrito nada."))])
            catalogo.asegurar_boveda(cx)
            r = recibo_final(cx, r)
            repaso.anotar(cx, lote=lote)
            _subir_revision(cx, puede_solo_anadir=lote)
            b.crear(M.RECIBO, r.receipt_id, objeto_id=objeto, estado_recibo=r.state.value, revision=r.graph_revision,
                    contenido=json.dumps(r.model_dump(mode="json"), sort_keys=True, ensure_ascii=False),
                    registrado_en=cx.instante)
            tx.ejecutar(b.plan())
            return r

        return self._almacen.en_transaccion(vault_id, trabajo)


def _subir_revision(cx: Contexto, *, puede_solo_anadir: bool = False) -> None:
    """Toda escritura crea una revisión. `revision_exigible`: la última que pudo cerrar algo; una lectura de esa revisión o de
    una posterior no enseña nada que ya esté cerrado. Solo la deja como estaba un lote que únicamente añade."""
    revision, exigible = cx.revision + 1, cx.b.nodo(M.BOVEDA, cx.vault).get("revision_exigible")   # type: ignore[union-attr]
    if exigible is None or not (puede_solo_anadir and cx.b.plan().solo_anade):
        exigible = revision
    plan = cx.b.plan()
    for etiqueta in M.SELLADAS:
        for i in [*(r["id"] for r in plan.crear.get(etiqueta, ())), *(i for i, _ in plan.cambiar.get(etiqueta, ()))]:
            cx.b.cambiar(etiqueta, i, cambio_revision=revision)
    cx.b.cambiar(M.BOVEDA, cx.vault, revision=revision, revision_exigible=exigible, formato=M.FORMATO)


def _lectores(vault_id: str, lectores: Sequence[ContextoLector] | None) -> tuple[ContextoLector, ...] | None:
    if lectores is None:
        return None
    if not lectores or any(x.vault_id != vault_id for x in lectores):
        raise ValueError("«lectores» no puede estar vacío ni ser de otra bóveda: di qué ve quien ordena, o no digas nada")
    return tuple(lectores)


def recibo_final(cx: Contexto, r: PublicationReceipt) -> PublicationReceipt:
    """El recibo de una escritura lleva la revisión que ella misma crea."""
    revision = cx.revision + 1
    return r.model_copy(update={"graph_revision": revision,
                                "receipt_id": derive_id("rcp", cx.vault, r.batch_id, str(revision))})


class _Vacio:
    """Estado sin nada: para el recibo de un lote rechazado antes de abrir ninguna transacción."""

    def __init__(self, vault_id: str) -> None:
        self.vault_id = vault_id

    def leer(self, etiqueta, ids):
        return []

    def buscar(self, etiqueta, campo, valores):
        return []

    def listar(self, etiqueta):
        return []


__all__ = ["Almacen", "EscritorCanonico", "Transaccion"]
