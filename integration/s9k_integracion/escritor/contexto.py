"""Operaciones comunes de la planificación: ámbitos, clasificación y resolución de entidades."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Container, Iterable

from s9k_contrato.comun import (
    AMBITOS_PARTICULARES,
    AmbitoRef,
    ElementoRef,
    NivelAmbito,
    NivelVisibilidad,
    PrivacyClass,
    TipoElemento,
    combinar_restrictivo,
    comparar_restriccion,
)
from s9k_contrato.conocimiento import Claim, TemporalValue
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import ambito_raiz
from s9k_contrato.publicacion import Clasificacion, OrigenClasificacion, clave_logica_afirmacion
from s9k_contrato.web import ContextoLector, ids_referidos

from . import modelo as M
from .citas import cerrado_por_alguien
from .estado import Borrador, Registro
from .ocultacion import expreso, heredado, libre, restringe
from .resolucion import ANULADA, referidos_de, sustituir_ids

N = NivelVisibilidad
ESCRITOR = "escritor"
AVISO_NO_APLICABLE = "AVISO_NO_APLICABLE"
FORMATO_ANTERIOR = "FORMATO_ANTERIOR"
CIERRE_COPIADO = "cierre_copiado"                            # y esta: una pieza quedó cerrada o retirada por lo que alguien decidió sobre otra
SIN_VERLO = "sin_verlo"                                      # clase de aviso: lo que una orden hizo a algo que quien la dio no ve
POR_DECIDIR = "por_decidir"                                  # clase de aviso: textos que podrían ser lo que se ocultó
_LISTA = {M.FRAGMENTO: "elementos", M.EVIDENCIA: "evidencias"}         # dónde los apunta


class NoAplicable(Exception):
    """Una orden (catálogo, corrección o revelación) que no puede ejecutarse. No escribe nada."""

    def __init__(self, codigo: str, mensaje_es: str, objeto: str | None = None, *, deshacer_antes: Iterable[str] = ()) -> None:
        super().__init__(f"{codigo}: {mensaje_es}")
        self.codigo, self.mensaje_es, self.objeto = str(codigo), mensaje_es, objeto
        self.deshacer_antes = tuple(deshacer_antes)          # correcciones que hay que deshacer antes, la última primero


# ----------------------------------------------------------------- serialización
def sin_los_de_dentro(niveles: Iterable[str]) -> list[str]:
    """Los que no quedan dentro de otro más cerrado: quien ve ese ya ve estos. Los que había antes de que dos no se pudieran comparar
    constan o no según en qué orden llegaron, y releer lo mismo los cambiaría."""
    todos = {NivelVisibilidad(n) for n in niveles}
    return sorted(n.value for n in todos if not any(comparar_restriccion(otro, n) == "mayor" for otro in todos))


def lo_del_motor(etiqueta: str, r: Registro) -> dict[str, str]:
    """Antes de que lo que decide una persona ocupe `nivel_propio`: lo que restringía a la pieza cuando la dio su fuente («»: nada). De las que
    llevan apoyos no hace falta: consta en cada uno. Si ya había decidido alguien y no consta, tampoco se supone."""
    if etiqueta in M.SE_ABREN or etiqueta in M.DE_UNA_CITA or r.get("propio_de_su_fuente") is not None:
        return {}
    return {"propio_de_su_fuente": "" if expreso(r) else r.get("nivel_propio") or ""}


def dicho_por_su_fuente(r: Registro) -> NivelVisibilidad | None:
    """De una cita, su fragmento o su documento: el nivel que le dio su fuente. De los que constan, el que no cierra más que ninguno, porque lo
    que una persona cerró encima solo añade niveles. None: no se sabe cuál es."""
    suyo = r.get("nivel_al_llegar") or r.get("nivel_declarado")
    dichos = [NivelVisibilidad(n) for n in ([suyo] if suyo else r.get("niveles_origen") or [])]
    return next((n for n in dichos if all(comparar_restriccion(n, otro) in ("menor", "igual") for otro in dichos)), None)


def los_que_cierran(r: Registro) -> list[NivelVisibilidad]:
    """El nivel de esa pieza o, si es que son varios que no se comparan y constan, esos: lo que se combine con ellos queda igual, y se sabe
    cuáles son."""
    sin, nivel = NivelVisibilidad.pendiente_clasificacion, NivelVisibilidad(r["nivel"])
    origenes = [NivelVisibilidad(n) for n in sin_los_de_dentro(r.get("niveles_origen") or [])] if nivel == sin else []
    return origenes if origenes and combinar_restrictivo(*origenes) == sin else [nivel]


def volcar(obj: Any) -> str:
    if hasattr(obj, "model_dump"):
        obj = obj.model_dump(mode="json")
    return json.dumps(obj, sort_keys=True, ensure_ascii=False)


def clave_elemento(e: ElementoRef) -> str:
    return f"{e.tipo.value}|{e.id}|{e.subclave or ''}"


def ref_de(r: Registro) -> ElementoRef:
    tipo, ident, sub = r["elemento_clave"].split("|")
    return ElementoRef(tipo=TipoElemento(tipo), id=ident, subclave=sub or None)


#: Etiqueta que guarda cada tipo de elemento clasificable.
ETIQUETA_DE = {
    TipoElemento.entidad: M.ENTIDAD, TipoElemento.nombre: M.NOMBRE, TipoElemento.alias: M.NOMBRE,
    TipoElemento.descripcion: M.DESCRIPCION, TipoElemento.afirmacion: M.AFIRMACION, TipoElemento.evento: M.EVENTO,
    TipoElemento.equivalencia_identidad: M.EQUIVALENCIA, TipoElemento.evidencia: M.EVIDENCIA,
    TipoElemento.documento: M.DOCUMENTO, TipoElemento.fragmento: M.FRAGMENTO,
}


# ----------------------------------------------------------------- niveles
def mas_permisivo(niveles: Iterable[NivelVisibilidad]) -> NivelVisibilidad:
    """Para una IDENTIDAD (entidad o nombre): la ve quien ve alguna de las citas que la muestran
    (PROPUESTA §5.8.2). Si ninguna es la menor de todas, hace falta clasificar.
    Nunca se usa para el contenido (afirmaciones, eventos, descripciones, equivalencias)."""
    ns = list(niveles)
    return next((m for m in ns if all(comparar_restriccion(m, n) in ("menor", "igual") for n in ns)),
                N.pendiente_clasificacion)


def mas_reservada(*clases: str | None) -> PrivacyClass:
    """Privacidad (envío a proveedores) de un conjunto: la más reservada. Sin dato, `reservado`."""
    orden = [PrivacyClass.publico, PrivacyClass.privado, PrivacyClass.reservado]
    return max((PrivacyClass(c or PrivacyClass.reservado) for c in clases), key=orden.index, default=PrivacyClass.reservado)


# ----------------------------------------------------------------- lectura del catálogo
def ambito_ref(b: Borrador, ambito_id: str) -> AmbitoRef | None:
    r = b.nodo(M.AMBITO, ambito_id)
    return None if r is None else AmbitoRef(ambito_id=ambito_id, nivel=NivelAmbito(r["nivel_ambito"]),
                                            cadena=r.get("cadena") or [])


class Contexto:
    """Borrador + instante + revisión: todo lo que necesita una planificación."""

    def __init__(self, b: Borrador, ahora: datetime, por: str = ESCRITOR) -> None:
        self.b, self.ahora, self.por = b, ahora, por
        self.vault = b.vault_id
        boveda = b.nodo(M.BOVEDA, b.vault_id)
        self.revision = int(boveda["revision"]) if boveda else 0
        self._formato = int((boveda or {}).get("formato") or 0)
        self._n = 0
        #: Ámbito de la fuente que se está publicando: sus avisos solo los ve quien alcanza ese ámbito.
        self.ambito_fuente: str | None = None
        #: Lo que una persona había decidido antes y esta orden, más reciente, cambia.
        self.sustituidas: set[tuple[str, str]] = set()       # (etiqueta, id): una entidad y su acontecimiento tienen el mismo id
        #: Qué ve quien da la orden (`quien`). None: no consta.
        self.lectores: tuple[ContextoLector, ...] | None = None
        self.quienes: dict[int | None, Any] = {}             # `quien_ordena`, por la revisión que se le enseñó
        #: Lo que no se restaura al deshacer porque otra orden, que quien deshace no ve, lo cambió después.
        self.sin_restaurar: set[tuple[str, str]] = set()
        #: Documentos que ya ha repasado el lote que se publica (`repaso`).
        self.repasados: set[str] = set()
        #: Lo que dice lo mismo que deja escrito esta orden y se ha quedado aparte porque quien la da no lo ve.
        self.sin_unir: set[tuple[str, str]] = set()
        #: De los hechos que siguen leyéndose aparte de uno que la orden cierra o retira: con cuál se unieron y qué nivel tenía («id nivel»).
        self.junto_a: dict[str, str] = {}
        #: Los hechos unidos aparte que ve quien la da, y que por ella se dejan de leer o, si la deshace, quizá se vuelvan a leer.
        self.apartes: set[str] = set()
        #: Los registros que nombra la orden sin que se sepa cuáles por sus objetivos (un nombre, una descripción): solo los que ve quien la da.
        self.nombradas: set[tuple[str, str]] = set()
        #: Lo que la orden decide sobre entidades y acontecimientos, y para cuáles vale por ser hoy una (`fundidas`); y los publicados a los
        #: que les cambia algo sin nombrarlos.
        self.decidido: list[str] = []
        self.vale_para: set[str] = set()
        #: De las que nombra, si lo que decide es cerrarla, hasta donde ve quien la da (`quien.QuienOrdena.la_cierra`).
        self.la_cierra: dict[tuple[str, str], bool] = {}
        self.hermanas: dict[tuple[str, str], list[NivelVisibilidad]] = {}

    @property
    def instante(self) -> str:
        return self.ahora.isoformat()

    # ------------------------------------------------------------- ámbitos
    def asegurar_raiz(self) -> str:
        raiz = ambito_raiz(self.vault)
        if self.b.nodo(M.AMBITO, raiz) is None:
            self.b.crear(M.AMBITO, raiz, nivel_ambito=NivelAmbito.boveda.value, cadena=[], nombre="Bóveda",
                         regla_activada=False, registrado_por=ESCRITOR, registrado_en=self.instante)
        return raiz

    def cadena(self, ambito_id: str) -> list[str]:
        """Desde la raíz hasta el ámbito incluido, según el CATÁLOGO."""
        a = ambito_ref(self.b, ambito_id)
        if a is None:
            raise NoAplicable(C.AISLAMIENTO_AMBITO, "el ámbito no está registrado en el catálogo", ambito_id)
        return [*a.cadena, ambito_id]

    # ------------------------------------------------------------- clasificación
    def registrar_nivel(self, r: Registro, origen: OrigenClasificacion, por: str) -> None:
        c = Clasificacion(elemento=ref_de(r), nivel=N(r["nivel"]), ambito_id=r["ambito_id"], origen=origen,
                          decidida_por=por, registrada_en=self.ahora)
        self._n += 1
        self.b.crear(M.CLASIFICACION, M.huella("clasificacion", self.vault, str(self.revision), str(self._n),
                                               r["elemento_clave"], r["ambito_id"]),
                     elemento_clave=r["elemento_clave"], registro_id=r["id"], ambito_id=c.ambito_id, nivel=c.nivel.value,
                     origen=c.origen.value, decidida_por=c.decidida_por, registrada_en=self.instante,
                     revision=self.revision + 1, orden=self._n)

    def crear_elemento(self, etiqueta: str, ident: str, ref: ElementoRef, ambito_id: str,
                       nivel: NivelVisibilidad, origenes: Iterable[NivelVisibilidad], *,
                       origen: OrigenClasificacion = OrigenClasificacion.fuente, por: str = ESCRITOR,
                       por_fusion: Iterable[Registro] = (), propio: NivelVisibilidad | None = None,
                       **props: Any) -> Registro:
        """`propio`: lo que la restringe a ella y no a lo que cita (`reabrir`).
        `por_fusion`: las entidades absorbidas a las que se refería la fuente. Lo que cuelga de la
        superviviente por una fusión solo lo ve quien veía a la absorbida; `nivel_sin_fusion` permite deshacerlo."""
        cierran, origenes = self.que_cierran(nivel, por_fusion), list(origenes)
        if cierran:
            props["nivel_sin_fusion"] = nivel.value
            nivel = combinar_restrictivo(nivel, *cierran)
        todas = dict(elemento_clave=clave_elemento(ref), ambito_id=ambito_id, nivel=nivel.value,
                     niveles_origen=sorted({n.value for n in [*origenes, *cierran]}), nivel_humano=False,
                     **{"estado": "vigente", "registrado_en": self.instante, **props})
        if nivel == N.pendiente_clasificacion:
            todas["niveles_origen"] = sin_los_de_dentro(todas["niveles_origen"])
        if propio is not None:
            todas["nivel_propio"] = propio.value
        previo = self.b.nodo(etiqueta, ident)
        if previo is not None and previo["estado"] == ANULADA:   # lo creó una corrección deshecha: nace de nuevo
            r = self.b.cambiar(etiqueta, ident, **{k: None for k in previo if k not in ("id", "vault_id")} | todas)
        else:
            r = self.b.crear(etiqueta, ident, **todas)
        self.registrar_nivel(r, origen, por)
        return r

    def restringir(self, etiqueta: str, ident: str, niveles: Iterable[NivelVisibilidad], *,
                   aunque_humano: bool = False, por: str | None = None) -> Registro:
        """Añade niveles a un elemento: el resultado nunca es más permisivo que el actual. Para lo que nace en
        este lote, para la propia fuente cuando se reclasifica y para las fusiones; una fuente NUEVA no cambia
        el nivel de lo ya publicado (`avisar`). Una clasificación humana prevalece salvo en una fusión. `por`: quién lo
        ordena, si es una persona."""
        r = self.b.nodo(etiqueta, ident)
        niveles = list(niveles)
        if not niveles or (r["nivel_humano"] and not aunque_humano):
            return r
        nuevo = combinar_restrictivo(N(r["nivel"]), *niveles)
        origenes = sorted({*(r.get("niveles_origen") or [r["nivel"]]), *(n.value for n in niveles)})
        if nuevo == N.pendiente_clasificacion:
            origenes = sin_los_de_dentro(origenes)
        if nuevo.value == r["nivel"]:
            # sin cambio de nivel no hay nada que recordar, salvo en cuarentena (quién puede clasificar)
            if nuevo == N.pendiente_clasificacion and origenes != r.get("niveles_origen"):
                return self.b.cambiar(etiqueta, ident, niveles_origen=origenes)
            return r
        r = self.b.cambiar(etiqueta, ident, nivel=nuevo.value, niveles_origen=origenes)
        self.registrar_nivel(r, OrigenClasificacion.humano if por else OrigenClasificacion.fuente, por or ESCRITOR)
        return r

    def cerrar(self, etiqueta: str, ident: str, nivel: NivelVisibilidad, por: str, hereda_de: str | None = None) -> bool:
        """Una persona acaba de restringir aquello de lo que esto forma parte (su fragmento, su documento) o el mismo texto en
        otra versión (`hereda_de`). Manda la decisión más reciente: también si antes alguien había abierto esto. Pero lo que ya
        había ocultado una persona por sí mismo sigue siendo decisión suya: abrir después el todo no lo abre. ¿Cambia?"""
        antes = self.b.nodo(etiqueta, ident)
        cambia = self.restringir(etiqueta, ident, [nivel], aunque_humano=True, por=por)["nivel"] != antes["nivel"]
        origenes = [N(n) for n in antes.get("niveles_origen") or [antes["nivel"]]]
        if etiqueta in M.DE_UNA_CITA and (suyo := dicho_por_su_fuente(antes)) and dicho_por_su_fuente(self.b.nodo(etiqueta, ident)) != suyo:
            # Se cierra con un nivel que no se compara con el de su fuente: entre los dos ya no se sabría cuál era.
            self.b.cambiar(etiqueta, ident, nivel_al_llegar=suyo.value)
        propio = antes["nivel_humano"] and not heredado(antes)
        if etiqueta in M.DE_UNA_CITA and (cambia or hereda_de is not None and any(restringe(nivel, n) for n in origenes)):
            self.b.cambiar(etiqueta, ident, **self.cierre(etiqueta))
        elif cambia and etiqueta not in M.DE_UNA_CITA:
            self.b.cambiar(etiqueta, ident, cerrada_en=None)      # si alguien la había devuelto al nivel de su fuente, ya no está así
        if cambia and propio:
            self.sustituidas.add((etiqueta, ident))
        if propio and any(restringe(N(antes["nivel"]), n) for n in origenes):
            return cambia
        if hereda_de is not None:                            # aunque ya estuviera cerrado por otro motivo, que puede acabarse
            if any(restringe(nivel, n) for n in origenes):
                self.b.cambiar(etiqueta, ident, nivel_humano=True, hereda_de=sorted({*(antes.get("hereda_de") or []), hereda_de}))
        elif cambia and not heredado(antes):
            self.b.cambiar(etiqueta, ident, nivel_humano=False)   # lo decidido es sobre el todo, no sobre esta parte
        return cambia

    def cierre(self, etiqueta: str) -> dict[str, int]:
        """Que se cierra ahora por lo que decide una persona, si de ello depende leer una cita (`citas`)."""
        return {"cerrada_en": self.revision + 1} if etiqueta in M.DE_UNA_CITA else {}

    def _cierre_al_clasificar(self, etiqueta: str, r: Registro, nivel: NivelVisibilidad) -> dict[str, int]:
        """De lo que hay que ver para leer una cita, cuándo se cerró; de todo, si se devolvió al nivel de su fuente (0). Lo cierra también quien
        confirma el nivel que tenía. Quien lo abre, pero no del todo, no cambia cuándo se cerró. Pasarlo de un nivel a otro con el que no se
        compara lo cierra, salvo que sea devolverlo al de su fuente."""
        como = comparar_restriccion(nivel, N(r["nivel"]))
        if etiqueta not in M.DE_UNA_CITA:                    # de estas no hace falta saber cuándo: solo si está devuelta
            return {"cerrada_en": 0 if como not in ("igual", "mayor") and self._la_devuelve(r, nivel) else None}
        if como not in ("igual", "mayor") and not any(restringe(nivel, N(n)) for n in r.get("niveles_origen") or [r["nivel"]]):
            return {"cerrada_en": 0}
        if como in ("igual", "mayor"):
            return self.cierre(etiqueta)
        return {"cerrada_en": r["cerrada_en"]} if como == "menor" and r.get("cerrada_en") else self.cierre(etiqueta)

    def _la_devuelve(self, r: Registro, nivel: NivelVisibilidad) -> bool:
        """¿Deja la pieza como la dio su fuente? Se mide contra lo que dijo ella (`niveles.nivel_de_origen`), nunca contra `niveles_origen`, donde
        también está lo que cerró una persona. Si alguien la tenía cerrada, solo si es justo ese nivel; si no, también uno menos cerrado. Si no
        consta, no."""
        from .niveles import nivel_de_origen                 # `niveles` usa este módulo
        fuente = nivel_de_origen(self.b, r)
        return fuente is not None and (nivel == fuente or (not cerrado_por_alguien(r) and not restringe(nivel, fuente)))

    # ------------------------------------------------------------- volver a abrir
    def recordar_propio(self, etiqueta: str, ident: str, nivel: NivelVisibilidad | str | None) -> None:
        """Una restricción de la pieza misma (del motor, de su región visual, de la que se le une): se guarda aparte del nivel
        porque, si ya estaba cerrada por otro motivo, en el nivel no se nota."""
        r = self.b.nodo(etiqueta, ident)
        if nivel is not None:
            niveles = [NivelVisibilidad(n) for n in (r.get("nivel_propio"), nivel) if n]
            self.b.cambiar(etiqueta, ident, nivel_propio=combinar_restrictivo(*niveles).value)

    def comprobar_formato(self) -> None:
        """Antes de cualquier orden: en lo que publicó otra versión del escritor no consta qué restringe a cada pieza, y tocarlo
        podría enseñar de más. Se puede leer."""
        if self.revision and self._formato != M.FORMATO:
            raise NoAplicable(FORMATO_ANTERIOR, "esta bóveda se publicó con otra versión del escritor: solo se puede leer. Para "
                              "publicar o corregir, republica sus documentos en una bóveda limpia")

    def reabrir(self, etiqueta: str, r: Registro, nivel: NivelVisibilidad, *, fusiones_desde: int = -1,
                con_unidas: bool = True) -> NivelVisibilidad:
        """ÚNICO punto por el que pasa toda pieza que vuelve a abrirse sin que nadie la nombre: al deshacer, al decidir de una vez o
        siguiendo a sus citas. `nivel`: el que le darían los demás. Nunca menos que el suyo propio ni, si cuelga de una entidad
        absorbida o se le ha unido otra pieza, que el de ellas (`fusiones_desde`: solo las posteriores a esa revisión)."""
        propio = [NivelVisibilidad(r["nivel_propio"])] if r.get("nivel_propio") else []
        if etiqueta == M.AFIRMACION:                         # lo que propuso el motor va en cada apoyo (`niveles`)
            campo = "afirmacion_origen_id" if r["estado"] == "unida" else "afirmacion_id"
            propio += [NivelVisibilidad(n) for a in self.b.buscar(M.APOYO, campo, [r["id"]]) for x in a.get("aportes") or []
                       if (n := x.split("|")[1])]
        unidas = self.unidas(etiqueta, r, fusiones_desde) if con_unidas else []
        return combinar_restrictivo(nivel, *propio, *self.que_cierran(nivel, self.por_sus_fusiones(etiqueta, r, fusiones_desde)), *unidas)

    def que_cierran(self, nivel: NivelVisibilidad, absorbidas: Iterable[Registro]) -> list[NivelVisibilidad]:
        """De esas entidades absorbidas, los niveles que cierran más una pieza de ese nivel. Dos no la cierran, y no se podrían comparar
        con el suyo: el de una entidad de la partida a la nota de una persona, que ya solo ve ella y está en la partida; y el de una
        entidad que se publicó antes por una nota a lo que dicen de ella las demás fuentes. Lo que cerró alguien cuenta siempre."""
        def cierra(e: Registro) -> bool:
            suyo, origenes = N(e["nivel"]), [N(n) for n in e.get("niveles_origen") or [e["nivel"]]]
            if suyo == N.usuario and nivel != N.usuario:
                return bool(e["nivel_humano"] or e.get("nivel_propio")) or set(origenes) != {N.usuario}
            if nivel == N.usuario and suyo in (N.general, N.campana, N.partida):     # en su ámbito, quien escribe la nota está en la partida
                ambito = ambito_ref(self.b, e["ambito_id"])
                return ambito.nivel not in AMBITOS_PARTICULARES and any(restringe(suyo, n) for n in origenes)      # type: ignore[union-attr]
            return True
        return [n for e in absorbidas if cierra(e) for n in los_que_cierran(e)]

    def por_sus_fusiones(self, etiqueta: str, r: Registro, desde: int = -1) -> list[Registro]:
        """Las entidades absorbidas de las que hablaba su fuente, o de las que hablaba cuando se absorbieron porque una
        persona la editó o la separó. También cierran lo que alguien decidió por su nombre."""
        return [*self.absorbidas(self._de_ingesta(etiqueta, r), desde), *self.fundidas(r, desde)]

    def restringir_por_fusion(self, etiqueta: str, ident: str, absorbida: str) -> None:
        # Al deshacer puede volver a colgar de una que ya se había absorbido antes: con la revisión de entonces.
        """Lo que hoy habla de la que se absorbe solo lo ve quien la veía. Queda apuntado con cuál y cuándo: si ya estaba cerrado
        por otro motivo, en el nivel no se nota, y su fuente puede no haberla nombrado nunca."""
        marcas = {*(self.b.nodo(etiqueta, ident).get("fundida_con") or []), f"{absorbida} {self.b.nodo(M.ENTIDAD, absorbida)['fusion_revision']}"}
        r = self.b.cambiar(etiqueta, ident, fundida_con=sorted(marcas))
        self.restringir(etiqueta, ident, self.que_cierran(N(r["nivel"]), [self.b.nodo(M.ENTIDAD, absorbida)]), aunque_humano=True)

    def fundidas(self, r: Registro, desde: int = -1) -> list[Registro]:
        res = []
        for ident, revision in (x.split() for x in r.get("fundida_con") or []):
            e = self.b.nodo(M.ENTIDAD, ident)
            if int(revision) > desde and e["estado"] == "fusionada" and e.get("fusion_revision") == int(revision):
                res.append(e)
        return res

    def unidas(self, etiqueta: str, r: Registro, desde: int = -1) -> list[NivelVisibilidad]:
        """Niveles de lo que se le unió después de la revisión `desde`: si ella ya estaba cerrada, en el suyo no se nota."""
        if etiqueta == M.AFIRMACION:
            suyas = [u for u in self.b.buscar(M.AFIRMACION, "unida_a", [r["id"]]) if not (libre(u) and libre(r))]
        elif etiqueta == M.EQUIVALENCIA:
            # Si el nivel de las dos es el de sus apoyos, los de la otra ya cuentan como suyos (`niveles`): no la cierran.
            suyas = [q for q in self.b.buscar(M.EQUIVALENCIA, "entidades", r["entidades"])
                     if q.get("absorbida_en") == r["id"] and not q.get("union_retirada") and not (libre(q) and libre(r))]
        else:
            return []
        res = []
        for u in suyas:
            if (u.get("union_revision") or 0) > desde and not u.get("union_aparte"):
                res += [N(n) for n in (u["nivel"], u.get("nivel_propio")) if n]
                res += [*self.que_cierran(N(u["nivel"]), self.por_sus_fusiones(etiqueta, u)), *self.unidas(etiqueta, u)]
        return res

    @staticmethod
    def el_primero(afirmacion_id: str, apoyos: Iterable[Registro]) -> Registro:
        """El apoyo con que se publicó: suyo, aunque se le haya unido otra que se publicó antes."""
        return min(apoyos, key=lambda a: (a["afirmacion_origen_id"] != afirmacion_id, a["revision"], a["id"]))

    def _de_ingesta(self, etiqueta: str, r: Registro) -> list[str | None]:
        """Las entidades de las que hablaba su fuente, antes de cualquier fusión."""
        if etiqueta == M.AFIRMACION:
            campo = "afirmacion_origen_id" if r["estado"] == "unida" else "afirmacion_id"
            apoyos = self.b.buscar(M.APOYO, campo, [r["id"]])
            return list(referidos_de(Claim.model_validate_json(self.el_primero(r["id"], apoyos)["contenido_ingesta"]))) if apoyos else []
        if etiqueta in (M.NOMBRE, M.DESCRIPCION):
            return [ref_de(r).id]
        if etiqueta == M.EVENTO:
            ingesta = json.loads(r["ingesta"])
            tiempo = TemporalValue.model_validate(ingesta["tiempo"]) if ingesta["tiempo"] else None
            return [ingesta["entidad"], ingesta["lugar"], *ids_referidos(None, (), tiempo)]
        return list(r["entidades_ingesta"]) if etiqueta == M.EQUIVALENCIA else []

    def otra_fuente(self, etiqueta: str, ident: str, nivel_fuente: NivelVisibilidad, evidencias: Iterable[str]) -> None:
        """ÚNICO punto que decide qué le pasa al nivel de un elemento YA publicado cuando lo menciona otra fuente:
        nada, solo se avisa. Incluye «nació secreto y llega una fuente pública» (en consulta con el propietario):
        si esa regla cambia, cambia aquí."""
        self.avisar(etiqueta, ident, nivel_fuente, evidencias)

    def avisar(self, etiqueta: str, ident: str, nivel_fuente: NivelVisibilidad, evidencias: Iterable[str] = ()) -> None:
        """Una fuente nueva tiene otro nivel que el elemento ya publicado. El elemento ni se abre ni se cierra
        (que un hecho conocido desapareciera delataría que la fuente lo menciona): queda un aviso para quien
        clasifica. Lo que una persona ya resolvió (los mismos dos niveles) no se vuelve a avisar."""
        r = self.b.nodo(etiqueta, ident)
        if nivel_fuente.value == r["nivel"]:
            return
        fuente = self.ambito_fuente or r["ambito_id"]
        aviso = M.huella("aviso", r["elemento_clave"], r["id"], r["ambito_id"], fuente, *sorted([r["nivel"], nivel_fuente.value]))
        ya = self.b.nodo(M.AVISO, aviso)
        if ya is None:
            self.b.crear(M.AVISO, aviso, elemento_clave=r["elemento_clave"], registro_id=r["id"], ambito_id=r["ambito_id"],
                         nivel_publicado=r["nivel"], nivel_fuente=nivel_fuente.value, evidencias=sorted(set(evidencias)), estado="pendiente",
                         clase="nivel", ambito_fuente=fuente, registrado_en=self.instante)
        elif ya["estado"] == "pendiente":
            self.b.cambiar(M.AVISO, aviso, evidencias=sorted({*ya["evidencias"], *evidencias}))

    def por_decidir(self, ident: str, etiqueta: str = M.FRAGMENTO) -> None:
        """Una pieza queda restringida porque podría ser lo que alguien ocultó. UN aviso por documento, con todos los fragmentos
        que esperan (`elementos`) y, aparte, las citas que esperan sin su fragmento (`evidencias`): se resuelven de una vez
        (`cambiar_visibilidad` con «por_decidir») o una a una."""
        doc = self.b.nodo(etiqueta, ident)["document_id"]
        d, esperan = self.b.nodo(M.DOCUMENTO, doc), {e: set(self.en_espera_de(doc, e)) for e in _LISTA}
        esperan[etiqueta].add(ident)
        niveles = [NivelVisibilidad(self.b.nodo(e, i)["nivel"]) for e, ids in esperan.items() for i in ids]
        datos = dict(nivel_publicado=d["nivel"], estado="pendiente", nivel_fuente=combinar_restrictivo(*niveles).value,
                     **{_LISTA[e]: sorted(ids) for e, ids in esperan.items()})
        ident = self._aviso_por_decidir(d)
        if self.b.nodo(M.AVISO, ident) is None:
            self.b.crear(M.AVISO, ident, elemento_clave=d["elemento_clave"], ambito_id=d["ambito_id"], clase=POR_DECIDIR,
                         ambito_fuente=d["ambito_id"], registrado_en=self.instante, **datos)
        else:
            self.b.cambiar(M.AVISO, ident, **datos)

    @staticmethod
    def _aviso_por_decidir(d: Registro) -> str:
        return M.huella("aviso", POR_DECIDIR, d["elemento_clave"], d["ambito_id"])

    def en_espera_de(self, documento_id: str, etiqueta: str = M.FRAGMENTO) -> list[str]:
        """Los fragmentos (o las citas) del documento que esperan a que alguien decida."""
        a = self.b.nodo(M.AVISO, self._aviso_por_decidir(self.b.nodo(M.DOCUMENTO, documento_id)))
        return list(a.get(_LISTA[etiqueta]) or []) if a is not None and a["estado"] == "pendiente" else []

    def ya_no_espera(self, etiqueta: str, r: Registro) -> None:
        esperan = {e: self.en_espera_de(r["document_id"], e) for e in _LISTA}
        if r["id"] in esperan[etiqueta]:
            esperan[etiqueta].remove(r["id"])
            self.b.cambiar(M.AVISO, self._aviso_por_decidir(self.b.nodo(M.DOCUMENTO, r["document_id"])),
                           **{_LISTA[etiqueta]: esperan[etiqueta]}, **({} if any(esperan.values()) else {"estado": "resuelto"}))

    def avisar_contradiccion(self, campo: str, uno: tuple[Registro, str], otro: tuple[Registro, str]) -> None:
        """Dos fuentes dan del mismo acontecimiento dos lugares o dos fechas (`uno`, `otro`: el registro y lo que dice). Se publican los
        dos, cada uno con su fuente, y se avisa a quien clasifica y ve ambos. Dice lo mismo lleguen en el orden en que lleguen."""
        (publicado, _), (propuesto, valor) = sorted((uno, otro), key=lambda x: (x[1], x[0]["id"]))
        abajo, arriba = sorted((publicado["ambito_id"], propuesto["ambito_id"]), key=lambda i: -len(self.cadena(i)))
        aviso = self.aviso_de_dos(publicado["id"], propuesto["id"])
        datos = dict(elemento_clave=publicado["elemento_clave"], registro_id=publicado["id"], registros=[publicado["id"], propuesto["id"]],
                     nivel_publicado=publicado["nivel"], nivel_fuente=propuesto["nivel"], evidencias=propuesto["evidencias"], propuesto=valor)
        ya = self.b.nodo(M.AVISO, aviso)
        if ya is None:
            self.b.crear(M.AVISO, aviso, ambito_id=abajo, ambito_fuente=arriba, estado="pendiente", clase="contradiccion", campo=campo,
                         registrado_en=self.instante, **datos)
        elif ya["estado"] in ("pendiente", ANULADA):         # anulado: dejó de tener objeto, y lo vuelve a tener
            self.b.cambiar(M.AVISO, aviso, estado="pendiente", **datos)

    @staticmethod
    def aviso_de_dos(uno: str, otro: str) -> str:
        return M.huella("aviso", "contradiccion", *sorted((uno, otro)))

    def resolver_contradiccion(self, aviso_id: str, autor: str, motivo: str) -> None:
        """Una persona mira el aviso y deja lo publicado como está (cambiarlo es una corrección): de dos fechas, siguen las dos; para que
        solo se vea una hay que cerrar la otra. No se vuelve a avisar de lo mismo. Repetir la orden no hace nada."""
        a = self.b.nodo(M.AVISO, aviso_id)
        if not autor.strip() or not motivo.strip():
            raise NoAplicable(AVISO_NO_APLICABLE, "resolver un aviso se firma: faltan autor o motivo")
        if a is None or a["clase"] not in ("contradiccion", SIN_VERLO, CIERRE_COPIADO):
            raise NoAplicable(AVISO_NO_APLICABLE, "no consta ese aviso de contradicción o de una orden dada sin ver; uno de nivel se resuelve cambiando "
                                                  "la visibilidad")
        if a["estado"] != "pendiente":
            return
        self.b.cambiar(M.AVISO, aviso_id, estado="resuelto")
        self.b.crear(M.MIGRACION, M.huella("aviso_resuelto", aviso_id, str(self.revision + 1)), clase="aviso_resuelto",
                     aviso_id=aviso_id, autor=autor, motivo_es=motivo, revision=self.revision + 1, registrado_en=self.instante)

    def absorbidas(self, ids: Iterable[str | None], desde: int = -1) -> list[Registro]:
        """Las entidades fusionadas (después de la revisión `desde`) por las que hay que pasar desde los ids de ingesta."""
        res = []
        for i in dict.fromkeys(ids):
            while (r := self.b.nodo(M.ENTIDAD, i)) is not None and r["estado"] == "fusionada":
                if (r.get("fusion_revision") or 0) > desde:
                    res.append(r)
                i = r["fusionada_en"]
        return res

    def clasificar_humano(self, etiqueta: str, ident: str, nivel: NivelVisibilidad, por: str, *, en_bloque: bool = False,
                          abierto: str | None = None) -> None:
        """`en_bloque`: con una orden que no nombraba esta pieza. Si la nombra, manda sobre lo que la restringiera; `abierto`: de lo que se
        sostiene en sus apoyos, el nivel que le daban las fuentes que ve quien lo decide (`niveles`)."""
        r = self.b.nodo(etiqueta, ident)
        if en_bloque:
            nivel = self.reabrir(etiqueta, r, nivel)
        # Si lo heredaba del texto de otra versión (`ocultacion`), ya está decidido sobre este.
        decidido = {d: sorted({*(r.get(d) or []), *r[h]}) for h, d in (("hereda_de", "decidido_de"), ("cautela_de", "decidido_cautela"))
                    if r.get(h)}
        r = self.b.cambiar(etiqueta, ident, nivel=nivel.value, nivel_humano=True, **decidido, hereda_de=None, cautela_de=None,
                           en_bloque=en_bloque or None, **({} if en_bloque else {"nivel_propio": nivel.value}), **lo_del_motor(etiqueta, r),
                           **self._cierre_al_clasificar(etiqueta, r, nivel),
                           **({"nivel_abierto": None if en_bloque else abierto} if etiqueta in M.SE_ABREN else {}))
        self.registrar_nivel(r, OrigenClasificacion.humano, por)
        for a in self.b.buscar(M.AVISO, "elemento_clave", [r["elemento_clave"]]):
            if a.get("registro_id") == r["id"] and a["estado"] == "pendiente" and (
                    a["clase"] == "nivel" or (a["clase"] == CIERRE_COPIADO and not en_bloque)):
                self.b.cambiar(M.AVISO, a["id"], estado="resuelto")
        self.ya_no_es_copia(etiqueta, r)
        if etiqueta in _LISTA:
            self.ya_no_espera(etiqueta, r)

    def ya_no_es_copia(self, etiqueta: str, r: Registro) -> None:
        """Alguien ha decidido sobre ella: ya no está cerrada o retirada por lo que se decidió sobre otra (`equivalencias`)."""
        if r.get("copia_de"):
            self.b.cambiar(etiqueta, r["id"], copia_de=None, copia_revision=None, antes_de_copiar=None)
            self.resolver_copiado(r)

    def resolver_copiado(self, r: Registro, ordenes: Container[str] | None = None) -> None:
        """El aviso de que se quedó así por otra. `ordenes`: solo si fue por una de esas."""
        for a in self.b.buscar(M.AVISO, "elemento_clave", [r["elemento_clave"]]):
            if (a["clase"], a["estado"], a.get("registro_id")) == (CIERRE_COPIADO, "pendiente", r["id"]) and (
                    ordenes is None or a.get("correccion_id") in ordenes):
                self.b.cambiar(M.AVISO, a["id"], estado="resuelto")

    def anotar_restauracion(self, etiqueta: str, ident: str, por: str) -> None:
        """Deshacer un cambio de nivel también queda en el historial de clasificación. El aviso de una fuente que
        tiene ya el mismo nivel que el elemento deja de tener objeto."""
        r = self.b.nodo(etiqueta, ident)
        self.registrar_nivel(r, OrigenClasificacion.humano, por)
        for a in self.b.buscar(M.AVISO, "elemento_clave", [r["elemento_clave"]]):
            if (a.get("registro_id"), a["estado"], a["clase"], a["nivel_fuente"]) == (r["id"], "pendiente", "nivel", r["nivel"]):
                self.b.cambiar(M.AVISO, a["id"], estado="resuelto")

    # ------------------------------------------------------------- entidades
    def resolver(self, entity_id: str) -> str:
        """Entidad superviviente tras las fusiones publicadas."""
        visto = {entity_id}
        while True:
            r = self.b.nodo(M.ENTIDAD, entity_id)
            if r is None or r["estado"] != "fusionada":
                return entity_id
            entity_id = r["fusionada_en"]
            if entity_id in visto:
                raise ValueError(f"ciclo de fusiones en {entity_id}")
            visto.add(entity_id)

    def con_las_fundidas(self, entity_id: str) -> set[str]:
        """Todas las que hoy son una con ella, y ella."""
        todas = nuevas = {self.resolver(entity_id)}
        while nuevas:
            nuevas = {r["id"] for r in self.b.buscar(M.ENTIDAD, "fusionada_en", nuevas) if r["estado"] == "fusionada"} - todas
            todas = todas | nuevas
        return todas

    def disponible(self, entity_id: str, cadena: Iterable[str]) -> tuple[str, str] | None:
        """None si la entidad está publicada y pertenece a la cadena de ámbitos; si no, (código, motivo)."""
        r = self.b.nodo(M.ENTIDAD, self.resolver(entity_id))
        if r is None or r["estado"] == ANULADA:
            return C.EXTREMO_NO_PUBLICABLE.value, f"la entidad {entity_id} no está publicada"
        if r["ambito_id"] not in cadena:
            return C.AISLAMIENTO_AMBITO.value, f"la entidad {entity_id} pertenece a otro ámbito"
        if r["estado"] != "vigente":
            return "CORRECCION_HUMANA_PREVALECE", f"la entidad {entity_id} fue retirada por una persona"
        return None


# ----------------------------------------------------------------- afirmaciones
#: Lo que se guarda de una afirmación en su registro canónico no incluye lo que no es identitario del grafo.
_NO_CANONICO = {"evidence_ids": [], "contradicts": [], "restriccion_propuesta": None}


def canonica(claim: Claim, mapa: dict[str, str], claim_id: str | None = None) -> Claim:
    """La afirmación con las entidades y afirmaciones publicadas a las que se refiere."""
    datos = sustituir_ids(claim.model_dump(mode="json"), mapa)
    return Claim.model_validate({**datos, **_NO_CANONICO, "claim_id": claim_id or claim.claim_id})


def claves_de(claim: Claim, ambito_id: str, nota: Iterable[str] | None = None) -> tuple[str, str]:
    """(clave lógica, clave de la misma afirmación sin tiempo). El ámbito es SIEMPRE explícito. `nota`: los documentos de la nota
    personal que la dice (`resolucion.nota_de`). Su clave es solo suya: así no se une con lo que dice la partida, ni con la nota de
    otra persona, por ningún camino (ingesta, edición, fusión o deshacer)."""
    def de(c: Claim) -> str:
        clave = clave_logica_afirmacion(c, ambito_id)
        return f"nota:{M.huella(clave, *nota)}" if nota else clave
    clave = de(claim)
    if claim.valid_time is None and claim.vigencia is None:
        return clave, clave
    return clave, de(claim.model_copy(update={"valid_time": None, "vigencia": None}))
