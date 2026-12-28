"""Correcciones humanas (`KnowledgeWriter.apply_correction`). Prevalecen sobre el motor, se registran
con autor y se deshacen restaurando exactamente lo que cambiaron, si nada posterior lo ha tocado.

`Correction.payload` por operación:
- editar: {"cambios": {...}} sobre una afirmación, o {"nombre": str, "tipo": {code, label_es}} sobre una entidad;
- retractar: {};
- fusionar: {"superviviente": id} (los demás `target_ids` se absorben); si eso revelaría la identidad a quien no ve lo que las une,
  queda una equivalencia, salvo con {"revela_identidad": true}, que es confirmarlo aparte (`equivalencias`);
- separar: {"nombre": str, "tipo": {code, label_es}, "afirmaciones": [clm], "nombres": [ElementoRef]};
- cambiar_visibilidad: {"nivel": str, "elementos": [ElementoRef] (nombres, alias, descripciones), "ambito_id": amb}; con
  {"nivel": str, "por_decidir": true} sobre un documento, resuelve de una vez todo lo suyo que espera decisión (aviso
  `por_decidir`); lo que dice algo de lo ocultado no se abre así, sino pieza a pieza. No cambia el nivel del documento. Con
  {"vista": {"revision": int, "tras": [cor]}}, solo si nada de lo que trata la orden ha cambiado desde lo que se le enseñó a
  quien la da (`visto`); si no, `VISTA_CAMBIADA`;
- revelar: {"revelacion": Revelacion} o {"propuesta_id": rvp, "descartar": bool};
- revocar_revelacion: `target_ids` son revelaciones (cascada) o concesiones sueltas;
- deshacer: {} con `undo_of`; admite {"vista": …}, como arriba, sobre todo lo que cambia al deshacer. Al deshacer una fusión,
  o al separar, {"nivel_bloqueo": str} (por defecto, secreto).
Todas admiten también {"vista": …}, con el mismo significado.

Ocultar un fragmento cierra sus citas; un documento más reservado, además, lo que solo se apoya en él. Manda la decisión
más reciente, también sobre lo que alguien había abierto antes: `ReciboCorreccion` lo enumera. Abrir no abre en cascada.

Lo que se publicó DESPUÉS de una corrección se vuelve a proyectar al deshacerla: queda donde habría quedado sin
ella; si era de visibilidad y no se puede saber (`recalculo`), cerrado y con aviso. Si algo posterior lo impide, la orden se
rechaza con su motivo y no cambia nada.
"""
from __future__ import annotations

import json
from typing import Any, Iterable

from pydantic import Field, ValidationError

from s9k_contrato.comun import (
    ElementoRef,
    Etiqueta,
    NivelVisibilidad as N,
    TipoElemento as T,
    combinar_restrictivo,
    comparar_restriccion,
    subclave_texto,
)
from s9k_contrato.conocimiento import Claim
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id, prefijo_de
from s9k_contrato.publicacion import (
    Correction,
    CorrectionOp,
    OrigenClasificacion,
    ProcedenciaRevelacion,
    PublicationReceipt,
    Revelacion,
)

from . import equivalencias, fundidas, modelo as M, resolucion, visto
from .apoyos import ajeno, apoyado_en, siguen_a_sus_citas, sin_notas
from .contexto import POR_DECIDIR, Contexto, NoAplicable, canonica, clave_elemento, dicho_por_su_fuente, mas_permisivo, ref_de, volcar
from .estado import Borrador, Plan, Registro
from .identidad import (
    absorber,
    apartar,
    comprobar_fusion,
    con_sus_palabras,
    enlazar_precision,
    fusionar,
    llevar,
    orden_apoyo,
    props_afirmacion,
    proyeccion_evento,
    reasignar,
    recordar_clave,
    repasar_avisos,
    reemplazar,
)
from .niveles import (
    cierra_lo_de_su_fuente,
    EDITABLES,
    a_su_manera,
    apoyos_en_texto,
    asentar,
    citas_de_lo_dicho,
    de_lectura,
    dicho,
    nivel_por,
    partes,
    poner_palabras,
    se_dice_con,
)
from .ocultacion import en_otras_versiones, expreso, heredado, libre, nombra, restringe
from .quien import QuienOrdena, avisar_de_lo_que_no_ve, quien_ordena
from .recalculo import Recalculo, impedimento, tapados
from .repaso import precargar_documentos
from .resolucion import ANULADA, RETIRADA, id_elemento, referidos_de
from .revelaciones import Efecto, aplicar, registro_de_revocacion, revelacion_de_propuesta, revocar_concesion

NO_APLICABLE = "CORRECCION_NO_APLICABLE"
#: Al deshacer: otra orden posterior también lo oculta (`ReciboCorreccion.deshacer_antes` dice cuáles), o lo que abrió se fue.
ANTES_LA_POSTERIOR = "DESHACER_ANTES_LA_POSTERIOR"
EN_OTRO_AMBITO = "APERTURA_EN_OTRO_AMBITO"

#: Campos identitarios que una persona puede editar en una afirmación.
POR_PREFIJO = {"ent": M.ENTIDAD, "clm": M.AFIRMACION, "evd": M.EVIDENCIA, "idn": M.EQUIVALENCIA, "doc": M.DOCUMENTO,
               "chk": M.FRAGMENTO}


class ReciboCorreccion(PublicationReceipt):
    """El recibo del contrato y, además, lo que otra persona (o la misma) había decidido antes y esta corrección cambia; o, si se
    rechaza con `DESHACER_ANTES_LA_POSTERIOR`, los ids de las correcciones que hay que deshacer antes, la última primero. Con
    `lectores`, solo lo que ve quien ordena."""

    #: «etiqueta id»: una entidad y su acontecimiento tienen el mismo id.
    decisiones_sustituidas: list[str] = Field(default_factory=list)
    deshacer_antes: list[str] = Field(default_factory=list)
    #: Al fusionar: las equivalencias que han quedado en lugar de fundir entidades, o que se ha revelado la identidad con permiso.
    equivalencias: list[str] = Field(default_factory=list)
    identidad_revelada: bool = False
    #: Lo que veía quien ordena y nadie verá hasta que alguien lo clasifique o deshaga la orden.
    sin_clasificar: list[str] = Field(default_factory=list)
    #: Lo que alguien abre nombrándolo y no se verá, porque su cita sigue cerrada: pieza -> las citas que habría que abrir también, o revelar
    #: la pieza. Vacío: quien ordena no ve ninguna cita suya.
    abiertas_sin_cita: dict[str, list[str]] = Field(default_factory=dict)
    #: De lo que alguien abre nombrándolo y no se verá porque lo que lo sostiene está denegado: pieza -> las órdenes que lo denegaron, y habría
    #: que deshacer. Solo las de algo que quien ordena veía antes.
    denegado_por: dict[str, list[str]] = Field(default_factory=dict)
    #: De lo que se cierra, se corrige o pierde una fuente que lo decía, lo que alguien sigue leyendo porque se le reveló: «etiqueta id» ->
    #: a quiénes
    #: (ids o, si no toca decirlo, `alcance.DE_FORMA_DIRECTA` o `A_ALGUIEN`). Un hecho, como se le contó. Para que deje de leerlo hay que
    #: revocárselo. También al retirar una fuente.
    siguen_revelados: dict[str, list[str]] = Field(default_factory=dict)
    #: Las citas que se revelan aunque una persona cerró su documento o su fragmento: cita -> cuáles. Se le abren a quien se le revelan, y solo a
    #: esa persona.
    revelada_aunque_cerrado: dict[str, list[str]] = Field(default_factory=dict)
    #: Lo que se le había revelado a alguien y se le vuelve a cerrar: las citas, por cerrar su documento o su fragmento; y lo que solo le había
    #: concedido la regla automática, sea lo que sea, por cerrarlo o por cerrar las últimas citas legibles que lo sostenían. «etiqueta id» -> a
    #: quiénes, como en `siguen_revelados`. Para que lo lea, hay que volver a revelárselo.
    dejan_de_leer: dict[str, list[str]] = Field(default_factory=dict)
    #: Las entidades de `dejan_de_leer`, con la misma clave: con cada una dejan de leerse también sus nombres y los hechos que hablan de ella,
    #: que ahí no se nombran ni se cuentan.
    con_todo_lo_suyo: list[str] = Field(default_factory=list)
    #: Las citas que se abren nombrándolas, o que se revelan, y aun así no se leerán: «etiqueta id» -> de su fragmento y su documento, los que
    #: están sin clasificar o denegados, de los que ve quien ordena (también «etiqueta id»). Hay que abrirlos.
    siguen_sin_verse: dict[str, list[str]] = Field(default_factory=dict)
    #: De las que ve quien ordena, «etiqueta id» -> qué les pasa por lo que se decide de la que nombra: «cierra» o «retira», si hoy es una con
    #: ella, y seguirá así si se separan; «deja_de_cerrar», si se había cerrado así y al abrir esta se quita de las dos; «sigue_cerrada», si ya
    #: se separaron: abrir una no abre la otra, y hay que nombrarla.
    vale_tambien: dict[str, str] = Field(default_factory=dict)
    #: Al deshacer un cierre o una retirada: las equivalencias que recibieron lo mismo al deshacer una fusión, y siguen así hasta que
    #: alguien las clasifique o las recupere (deshacer la misma orden con `copias`); y las que la orden nombró, pero ya no dicen nada
    #: porque lo que las sostenía pasó a otras.
    copias_cerradas: list[str] = Field(default_factory=list)
    ya_no_estan: list[str] = Field(default_factory=list)
    #: No se dijo qué ve quien ordena (`lectores`): «lo publicado ha cambiado» puede deberse a algo que no ve.
    sin_lectores: bool = False


def _no(mensaje: str, objeto: str | None = None) -> NoAplicable:
    return NoAplicable(NO_APLICABLE, mensaje, objeto)


def _vigente(cx: Contexto, ident: str, *etiquetas: str) -> tuple[str, dict[str, Any]]:
    etiqueta = POR_PREFIJO.get(prefijo_de(ident) or "")
    r = cx.b.nodo(etiqueta, ident) if etiqueta else None
    if r is None or r["estado"] not in ("vigente", "reemplazada") or (etiquetas and etiqueta not in etiquetas):
        raise _no("el objeto no está publicado o no admite esta corrección", ident)
    return etiqueta, r


def aplicar_correccion(cx: Contexto, c: Correction) -> Efecto:
    """Modifica el borrador. Lanza NoAplicable si no procede; repetir la misma corrección no hace nada."""
    if c.vault_id != cx.vault:
        raise NoAplicable(C.AISLAMIENTO_BOVEDA, "la corrección es de otra bóveda", c.correction_id)
    if cx.b.nodo(M.CORRECCION, c.correction_id) is not None:
        return Efecto()
    _leer_de_una_vez(cx, c)
    try:
        try:
            efecto = _OPERACIONES[c.op](cx, c) or Efecto()
        finally:                                             # también si no se ha podido: antes que el motivo, que no lo había visto
            if "vista" in c.payload and c.op not in (CorrectionOp.cambiar_visibilidad, CorrectionOp.deshacer):
                visto.comprobar_corregido(cx, c)
        if "vista" in c.payload and c.op == CorrectionOp.cambiar_visibilidad:      # al deshacer, tras volver a leer (`deshacer`)
            visto.comprobar(cx, c, apoyado_en)
    except (ValidationError, KeyError, TypeError) as e:
        raise _no(f"datos de la corrección incompletos o inválidos ({type(e).__name__})", c.correction_id) from e
    if c.op != CorrectionOp.deshacer:                        # al deshacer, tras volver a leer (`alcance.planificar_correccion`)
        cx.hermanas = fundidas.hermanas(cx, cx.decidido, cx.vale_para)
        avisar_de_lo_que_no_ve(cx, c)
    plan = cx.b.plan()
    cx.b.crear(M.CORRECCION, c.correction_id, op=c.op.value, objetivos=list(c.target_ids), motivo_es=c.reason_es,
               autor=c.author, deshace=c.undo_of, estado="vigente", revision=cx.revision + 1, registrado_en=c.created_at.isoformat(),
               aplicada_en=cx.instante, nombradas=_nombradas(cx, c) or None, apoyos_sin_ver=_apoyos_sin_ver(cx, c, plan),
               **_calculados(cx.b, plan),
               identidad_revelada=getattr(efecto, "identidad_revelada", False) or None,
               decisiones_sustituidas=sorted(f"{e} {i}" for e, i in cx.sustituidas) or None,
               decidido_de=sorted(cx.decidido) or None, vale_para=sorted(cx.vale_para) or None,
               sin_lectores=True if cx.lectores is None else None, cambios=json.dumps(_huella_de(plan), sort_keys=True, ensure_ascii=False))
    return efecto


def _nombradas(cx: Contexto, c: Correction) -> list[str]:
    """Las piezas de las que hablaba la orden, cambiaran o no: «etiqueta id». Es contabilidad: ni el recibo ni un rechazo la llevan."""
    ids = [*c.target_ids, c.payload.get("superviviente"), *(c.payload.get("afirmaciones") or [])]
    suyas = {(e, i) for i in ids if i and (e := POR_PREFIJO.get(prefijo_de(i) or "")) and cx.b.nodo(e, i) is not None}
    return sorted(f"{e} {i}" for e, i in suyas | cx.nombradas)


def _apoyos_sin_ver(cx: Contexto, c: Correction, plan: Plan) -> list[str] | None:
    """Los `APOYO` que cambia una edición y que no ve quien la da, para que después no se le esconda su propia orden. Es contabilidad con lo
    que no ve: ni el recibo, ni el alcance, ni un rechazo la llevan. None: ninguno, o no consta qué ve."""
    if c.op != CorrectionOp.editar or cx.lectores is None:
        return None
    quien = quien_ordena(cx)
    leidos = {a for i in c.target_ids if (r := quien.registro(M.AFIRMACION, i)) is not None for a in quien.apoyos_que_ve(r) or ()}
    return sorted(i for i, _ in plan.cambiar.get(M.APOYO, ()) if i not in leidos and not quien.ve(M.APOYO, i)) or None


def _calculados(b: Borrador, plan: Plan) -> dict[str, list[str]]:
    """De lo que cambia la orden, aquello cuyo nivel era antes, o es después, el de sus apoyos: «etiqueta id», como `nombradas`. Ese nivel
    puede venir de una fuente que no ve quien ordena: con esto se sabe que no lo decidió nadie y no hay que contarlo. Cada lado por
    separado, porque la orden puede ser justo la que lo decide, o la que deshace esa decisión. Van siempre, aunque estén vacías: sin
    ellas, no consta. Y los apoyos que tenía cada una (`niveles.apoyos_en_texto`), que después no se pueden reconstruir: es contabilidad con
    niveles ocultos, y no sale en el recibo, el alcance ni un rechazo."""
    antes = b.publicado()                                    # el registro entero: `plan.antes` solo lleva lo que cambia
    suyas = [(e, i) for e in M.CON_APOYOS for i, _ in plan.cambiar.get(e, ())]

    def apoyos(x: Borrador) -> list[str]:
        cx = de_lectura(x)
        return sorted(a for e, i in suyas if libre(r := x.nodo(e, i)) for a in apoyos_en_texto(cx, e, r))      # type: ignore[arg-type]
    return {"niveles_calculados_antes": sorted(f"{e} {i}" for e, i in suyas if libre(antes.nodo(e, i))),      # type: ignore[arg-type]
            "niveles_calculados_despues": sorted(f"{e} {i}" for e, i in suyas if libre(b.nodo(e, i))),      # type: ignore[arg-type]
            "apoyos_calculados_antes": apoyos(antes), "apoyos_calculados_despues": apoyos(b)}


def _leer_de_una_vez(cx: Contexto, c: Correction) -> None:
    """Cerrar un documento, o deshacerlo, toca casi todo lo suyo."""
    documentos = [i for i in c.target_ids if c.op == CorrectionOp.cambiar_visibilidad and prefijo_de(i) == "doc"]
    if c.op == CorrectionOp.deshacer and (previa := cx.b.nodo(M.CORRECCION, c.undo_of)) is not None:
        ids: dict[str, set[str]] = {}
        registrado = json.loads(previa["cambios"])
        for etiqueta, i, *_ in [*registrado["cambios"], *registrado["altas"]]:
            ids.setdefault(etiqueta, set()).add(i)
        for etiqueta, suyos in ids.items():
            if etiqueta not in _HISTORIAL:                   # de lo que anotó esa orden en el historial no se toca ni se mira nada
                cx.b.precargar(etiqueta, suyos)
        documentos = sorted(ids.get(M.DOCUMENTO, ()))
        # Lo que se mira de cada pieza que vuelve: sus avisos, y si otra tiene hoy su clave o la aprendió.
        vuelven = [r for e, suyos in ids.items() if e not in _HISTORIAL for i in suyos if (r := cx.b.nodo(e, i)) is not None]
        claves = {r["clave_logica"] for r in vuelven if r.get("clave_logica")}
        cx.b.buscar(M.AVISO, "elemento_clave", {r["elemento_clave"] for r in vuelven if r.get("elemento_clave")})
        cx.b.buscar(M.AFIRMACION, "clave_logica", claves)
        cx.b.precargar(M.CLAVE_HISTORICA, claves)
    precargar_documentos(cx.b, documentos)


def _huella_de(p: Plan) -> dict[str, Any]:
    """Lo que hay que saber para deshacer: valor anterior y posterior de cada propiedad, y altas."""
    return {"altas": [[e, r["id"]] for e, rs in sorted(p.crear.items()) for r in rs],
            "cambios": [[e, i, {k: [p.antes[e][i].get(k), v] for k, v in props.items()}]
                        for e, filas in sorted(p.cambiar.items()) for i, props in filas]}


# ----------------------------------------------------------------- operaciones
def _editar(cx: Contexto, c: Correction) -> None:
    if len(c.target_ids) != 1:
        raise _no("se edita un objeto cada vez")
    ident = c.target_ids[0]
    etiqueta, r = _vigente(cx, ident, M.AFIRMACION, M.ENTIDAD)
    if etiqueta == M.AFIRMACION:
        return _editar_afirmacion(cx, c, r)
    if not {"nombre", "tipo"} & set(c.payload):
        raise _no("no hay nada que editar", ident)
    if "tipo" in c.payload:
        tipo = Etiqueta.model_validate(c.payload["tipo"])
        cx.b.cambiar(M.ENTIDAD, ident, tipo_codigo=tipo.code, tipo_es=tipo.label_es, tipo_humano=True, corregida=True)
    if "nombre" in c.payload:
        _nombre_preferido(cx, ident, c.payload["nombre"], r["ambito_id"], c.author)
    return None


def _ajena(cx: Contexto, etiqueta: str, r: Registro, junto_a: N) -> bool:
    """¿Es algo con lo que lo de nivel `junto_a` ni choca ni se une: la anotación de una persona, o lo que quien ordena no ve?"""
    return (r["nivel"] == N.usuario.value and junto_a != N.usuario) or not quien_ordena(cx).ve(etiqueta, r["id"])


def _nombre_preferido(cx: Contexto, titular: str, texto: str, ambito_id: str, por: str) -> None:
    """El nombre nuevo hereda la clasificación del preferido anterior: renombrar no abre nada."""
    if not isinstance(texto, str) or not texto.strip():
        raise _no("el nombre no puede estar vacío", titular)
    suyo = N(cx.b.nodo(M.ENTIDAD, titular)["nivel"])
    todos = [n for n in cx.b.buscar(M.NOMBRE, "titular_id", [titular]) if n["ambito_id"] == ambito_id]
    ajenos = {n["id"] for n in todos if _ajena(cx, M.NOMBRE, n, suyo)}
    # El que no ve ni cede ni presta su nivel, que delataría que está: sin él, el preferido sería el primero de los que ve.
    previos = [n for n in todos if n.get("preferido") and n["id"] not in ajenos] or (
        sorted((n for n in todos if n["id"] not in ajenos and n["estado"] == "vigente"),
               key=lambda n: (n["clase"] != "nombre", n["registrado_en"], n["id"]))[:1] if any(n.get("preferido") for n in todos) else [])
    niveles = [N(n["nivel"]) for n in previos] or [suyo]
    for n in previos:
        cx.b.cambiar(M.NOMBRE, n["id"], preferido=False)
    ref = ElementoRef(tipo=T.nombre, id=titular, subclave=subclave_texto(texto))
    r = resolucion.nombre(cx.b, ref, titular, ambito_id)
    ident = r["id"] if r is not None else id_elemento("nombre", ref, ambito_id)
    if r is not None and r["id"] in ajenos:                  # el mismo texto, pero ese se queda como está: este es otro registro
        cx.sin_unir.add((M.NOMBRE, r["id"]))
        r = next((n for n in todos if n["id"] not in ajenos and n["estado"] != ANULADA and n["elemento_clave"] == r["elemento_clave"]), None)
        ident = r["id"] if r is not None else M.huella("nombre", ident, "aparte", str(cx.revision + 1))
    if r is None:
        cx.crear_elemento(M.NOMBRE, ident, ref, ambito_id, niveles[0], niveles, origen=OrigenClasificacion.humano, por=por,
                          titular_id=titular, texto=texto, clase="nombre", preferido=True, evidencias=[])
    else:
        cx.b.cambiar(M.NOMBRE, ident, preferido=True, estado="vigente")
    cx.nombradas.add((M.NOMBRE, ident))


def _editar_afirmacion(cx: Contexto, c: Correction, r: dict[str, Any]) -> None:
    """Cambia el hecho para todos, pero a cada fuente le deja sus palabras. Quien ordena parte de las que ve, y las que cambie valen para las
    fuentes que ve. A las demás solo llega lo que hace que el hecho sea otro (que lo niegue, de quién habla): ni se les atribuyen palabras
    que no han dicho, ni quien ordena se entera de que están."""
    cambios = c.payload["cambios"]
    ajenos = set(cambios) - EDITABLES
    if ajenos or not cambios:
        raise _no(f"campos no editables: {sorted(ajenos)}" if ajenos else "no hay nada que editar", r["id"])
    quien, nota = quien_ordena(cx), r.get("nota_de")
    leido, vistos = quien.como_se_le_ensena(M.AFIRMACION, r)["contenido"], quien.apoyos_que_ve(r)      # type: ignore[index]
    if leido is None or vistos == set():                     # se le reveló, y lo que se le abrió ya no está a su alcance
        raise _no("no ves ninguna de las fuentes en que se apoya: no puedes editarla", r["id"])
    nueva = Claim.model_validate({**json.loads(leido), **cambios})
    cadena = cx.cadena(r["ambito_id"])
    for i in referidos_de(nueva):
        af = cx.b.nodo(M.AFIRMACION, i)
        motivo = None if af is not None and af["ambito_id"] in cadena else cx.disponible(i, cadena)
        if motivo:
            raise NoAplicable(*motivo, i)
    for a in cx.b.buscar(M.APOYO, "afirmacion_id", [r["id"]]):   # una migración de claves conserva la edición
        if vistos is None or a["id"] in vistos:
            cx.b.cambiar(M.APOYO, a["id"], contenido=volcar(Claim.model_validate({**json.loads(a["contenido"]), **cambios})), editado=True)
        else:
            cx.b.cambiar(M.APOYO, a["id"], contenido=a_su_manera(a["contenido"], cambios, r["ambito_id"], nota))
    props = props_afirmacion(Claim.model_validate_json(a_su_manera(r["contenido"], cambios, r["ambito_id"], nota)), r["ambito_id"], nota)
    if props["clave_logica"] == r["clave_logica"]:
        cx.b.cambiar(M.AFIRMACION, r["id"], **props, corregida=True)
        poner_palabras(cx, r["id"])
        return
    for identica in cx.b.buscar(M.AFIRMACION, "clave_logica", [props["clave_logica"]]):
        if not _ajena(cx, M.AFIRMACION, identica, N(r["nivel"])):
            raise _no("ya hay publicada una afirmación idéntica a la corregida: retira esta", r["id"])
        apartar(cx, r["id"], identica["id"], props["clave_logica"])
    # La clave antigua queda registrada: una reingesta no resucita lo que una persona corrigió.
    for h in cx.b.buscar(M.CLAVE_HISTORICA, "registro_id", [r["id"]]):
        if h["estado"] == "vigente":
            cx.b.cambiar(M.CLAVE_HISTORICA, h["id"], sustituida=True)
    recordar_clave(cx, r, sustituida=True)
    cx.b.cambiar(M.AFIRMACION, r["id"], **props, corregida=True, precisa_a=None,
                 claves_anteriores=sorted({*(r.get("claves_anteriores") or []), r["clave_logica"]}))
    poner_palabras(cx, r["id"])


def _retractar(cx: Contexto, c: Correction) -> None:
    for i in c.target_ids:
        etiqueta, r = _vigente(cx, i, M.AFIRMACION, M.ENTIDAD, M.EQUIVALENCIA)
        if etiqueta in (M.ENTIDAD, M.AFIRMACION):
            fundidas.anotar(cx, r, fundidas.RETIRADA, quien_ordena(cx).ve)
        cx.ya_no_es_copia(etiqueta, cx.b.cambiar(etiqueta, i, estado="retractada", motivo_estado="correccion_humana"))


def _fusionar(cx: Contexto, c: Correction) -> Efecto:
    superviviente = c.payload["superviviente"]
    absorbidas = [i for i in dict.fromkeys(c.target_ids) if i != superviviente]
    if not absorbidas:
        raise _no("una fusión necesita al menos dos entidades")
    confirmada = c.payload.get("revela_identidad", False)
    if not isinstance(confirmada, bool):
        raise _no("«revela_identidad» se confirma con sí o no", superviviente)
    for i in absorbidas:
        comprobar_fusion(cx, i, superviviente)
    revelan = {i for i in absorbidas if equivalencias.revela(cx, i, superviviente)}      # antes de fundir nada
    quedan = []
    for i in absorbidas:
        _bloquear(cx, i, superviviente, "retirado")
        if i in revelan and not confirmada:
            quedan.append(equivalencias.proponer(cx, i, superviviente, c.author))
        else:
            fusionar(cx, i, superviviente)
    return Efecto(equivalencias=quedan, identidad_revelada=bool(revelan) and confirmada)


def _bloquear(cx: Contexto, a: str, b: str, estado: str, nivel: str | None = None) -> None:
    """El escritor aplica siempre el bloqueo. Al motor solo se le entrega si su alcance puede ver `nivel`: que una
    persona separó dos entidades indica que alguien las creyó la misma."""
    ident = M.huella("bloqueo", *sorted([a, b]))
    if cx.b.nodo(M.BLOQUEO_FUSION, ident) is not None:
        cx.b.cambiar(M.BLOQUEO_FUSION, ident, estado=estado, **({"nivel": nivel} if nivel else {}))
    elif estado == "vigente":
        ambitos = [cx.b.nodo(M.ENTIDAD, i)["ambito_id"] for i in (a, b)]
        cx.b.crear(M.BLOQUEO_FUSION, ident, entidades=sorted([a, b]), estado=estado, nivel=nivel or N.secreto.value,
                   ambito_id=max(ambitos, key=lambda i: len(cx.cadena(i))))


def _nivel_bloqueo(c: Correction) -> str:
    return N(c.payload.get("nivel_bloqueo", N.secreto)).value


def _propio(r: dict[str, Any]) -> N | None:
    return N(r["nivel_propio"]) if r.get("nivel_propio") else None


def _separar(cx: Contexto, c: Correction) -> None:
    if len(c.target_ids) != 1:
        raise _no("se separa una entidad cada vez")
    origen = c.target_ids[0]
    _, r = _vigente(cx, origen, M.ENTIDAD)
    tipo = Etiqueta.model_validate(c.payload["tipo"])
    nueva = derive_id("ent", cx.vault, "separada", c.correction_id)
    cx.crear_elemento(M.ENTIDAD, nueva, ElementoRef(tipo=T.entidad, id=nueva), r["ambito_id"], N(r["nivel"]),
                      [N(x) for x in r["niveles_origen"]], origen=OrigenClasificacion.humano, por=c.author, propio=_propio(r),
                      tipo_codigo=tipo.code, tipo_es=tipo.label_es, tipo_humano=True, es_evento=False, evidencias=[], separada_de=origen)
    _nombre_preferido(cx, nueva, c.payload["nombre"], r["ambito_id"], c.author)
    for e in c.payload.get("nombres") or []:
        clave = clave_elemento(ElementoRef.model_validate(e))
        suyos = [n for n in cx.b.buscar(M.NOMBRE, "elemento_clave", [clave]) if n["titular_id"] == origen]
        if not suyos:
            raise _no("el nombre no es de la entidad que se separa", origen)
        for n in suyos:
            cx.b.cambiar(M.NOMBRE, n["id"], titular_id=nueva, preferido=False)
    afirmaciones = []
    for i in c.payload.get("afirmaciones") or []:
        _, a = _vigente(cx, i, M.AFIRMACION)
        if origen not in a["referidos"]:
            raise _no("la afirmación no es de la entidad que se separa", i)
        afirmaciones.append(a)
    # Cada afirmación conserva su id, su nivel y sus concesiones: separar tampoco amplía nada.
    reasignar(cx, afirmaciones, {origen: nueva}, None)
    for p in cx.b.buscar(M.PARTICIPACION, "afirmacion_id", [a["id"] for a in afirmaciones]):
        if p["entidad_id"] == origen:                        # quien participó según esa afirmación es la separada
            cx.b.cambiar(M.PARTICIPACION, p["id"], entidad_id=nueva)
    _bloquear(cx, origen, nueva, "vigente", _nivel_bloqueo(c))


def _clasificar(cx: Contexto, etiqueta: str, ident: str, nivel: N, por: str) -> None:
    """Nombrándola. Si con eso la abre, abre lo que ve quien lo decide: no lo que dice de ella una fuente más cerrada."""
    r = cx.b.nodo(etiqueta, ident)
    if etiqueta in (M.ENTIDAD, M.AFIRMACION, M.EVENTO):
        fundidas.anotar(cx, r, nivel.value if cierra_lo_de_su_fuente(cx.b, r, nivel) else fundidas.NO_CIERRA, quien_ordena(cx).ve)      # type: ignore[arg-type]
    abierto = quien_ordena(cx).nivel_al_abrir(cx.b, etiqueta, r)                                       # type: ignore[arg-type]
    cx.clasificar_humano(etiqueta, ident, nivel, por, abierto=abierto)


def _cambiar_visibilidad(cx: Contexto, c: Correction) -> None:
    nivel = N(c.payload["nivel"])
    if nivel == N.pendiente_clasificacion:
        raise _no("clasificar es elegir un nivel")
    if c.payload.get("por_decidir"):
        for i in c.target_ids:
            _vigente(cx, i, M.DOCUMENTO)
            _decidir_lo_pendiente(cx, i, nivel, c.author)
        return
    if c.payload.get("elementos"):
        ambito = c.payload["ambito_id"]
        for e in c.payload["elementos"]:
            ref = ElementoRef.model_validate(e)
            etiqueta = {T.nombre: M.NOMBRE, T.alias: M.NOMBRE, T.descripcion: M.DESCRIPCION, T.evento: M.EVENTO}.get(ref.tipo)
            if etiqueta is None or ref.id not in c.target_ids:
                raise _no("en «elementos» van nombres, alias, descripciones o eventos de los objetos indicados", ref.id)
            if etiqueta == M.EVENTO:
                r = cx.b.nodo(M.EVENTO, ref.id)
                rs = [r] if r is not None else []
            else:
                rs = cx.b.buscar(etiqueta, "elemento_clave", [clave_elemento(ref)])
            rs = [r for r in rs if r["ambito_id"] == ambito]
            suyos = [r for r in rs if not _ajena(cx, etiqueta, r, nivel)]
            cx.sin_unir |= {(etiqueta, r["id"]) for r in rs if suyos and r not in suyos}
            rs = suyos or [r for r in rs if quien_ordena(cx).ve(etiqueta, r["id"])]      # del que no ve, como si no estuviera
            if etiqueta == M.DESCRIPCION:                    # la que se le enseña; al cerrar, también las otras que ve con ese nivel
                quien = quien_ordena(cx)                     # siempre con el que tienen para quien ordena
                rs = [r for r in rs if r is quien.descripcion(rs) or ((n := quien.nivel_visto(etiqueta, r)) and restringe(nivel, N(n)))]
            if not rs:
                raise _no("el elemento no está publicado en ese ámbito", ref.id)
            for r in rs:
                _clasificar(cx, etiqueta, r["id"], nivel, c.author)
                cx.nombradas.add((etiqueta, r["id"]))
        return
    # Lo que se dice con una cita, después que ella: lo que abre depende de cómo la deje esta misma orden, y no del orden en que se nombren.
    for i in sorted(c.target_ids, key=lambda i: POR_PREFIJO.get(prefijo_de(i) or "") in M.SE_ABREN):
        etiqueta, previo = _vigente(cx, i)
        _clasificar(cx, etiqueta, i, nivel, c.author)
        if etiqueta == M.FRAGMENTO:                          # una cita es parte de él: no puede quedar más a la vista
            for e in cx.b.buscar(M.EVIDENCIA, "document_id", [cx.b.nodo(M.FRAGMENTO, i)["document_id"]]):
                if e["chunk_id"] == i:
                    cx.cerrar(M.EVIDENCIA, e["id"], nivel, c.author)
        if etiqueta in (M.FRAGMENTO, M.EVIDENCIA):           # y el mismo texto en las demás versiones del documento
            _olvidar_lo_decidido_antes(cx, i)
            for otra, j, seguro in en_otras_versiones(cx.b, etiqueta, cx.b.nodo(etiqueta, i)):
                if cx.cerrar(otra, j, nivel, c.author, hereda_de=i) and not seguro:
                    cx.por_decidir(j, otra)                  # puede que no lo diga: que alguien lo mire
        if etiqueta == M.DOCUMENTO:
            _adoptar_version(cx, i, nivel)
            # Tanto o más que antes (puede tener partes más abiertas), o aún más que su fuente. La de una parte puede ser más abierta sin que
            # conste en el documento, si llegó después de otra más cerrada. Lo que abrió una persona no cuenta: es de su fuente.
            origenes = [*(previo.get("niveles_origen") or []), *(n for f in cx.b.buscar(M.FRAGMENTO, "document_id", [i])
                                                                 if f["estado"] != ANULADA and (n := dicho_por_su_fuente(f)) is not None)]
            if comparar_restriccion(nivel, N(previo["nivel"])) != "menor" or any(restringe(nivel, N(n)) for n in origenes):
                _cerrar_con_su_documento(cx, i, nivel, c.author)


def _olvidar_lo_decidido_antes(cx: Contexto, ident: str) -> None:
    """Lo que alguien soltó de esa pieza en otras versiones fue antes de esta orden: ya no cuenta (`ocultacion`)."""
    b = cx.b
    for etiqueta in (M.FRAGMENTO, M.EVIDENCIA):
        for r in b.buscar(etiqueta, "document_id", [_documento_de(cx, ident)]):
            quedan = {d: [x for x in r[d] if x != ident] or None for d in ("decidido_de", "decidido_cautela") if ident in (r.get(d) or [])}
            if quedan:
                b.cambiar(etiqueta, r["id"], **quedan)


def _documento_de(cx: Contexto, ident: str) -> str:
    return (cx.b.nodo(M.FRAGMENTO, ident) or cx.b.nodo(M.EVIDENCIA, ident))["document_id"]   # type: ignore[index]


def _cerrar_con_su_documento(cx: Contexto, documento_id: str, nivel: N, por: str) -> None:
    """El documento es ahora más reservado: también lo ya publicado que solo se apoya en él. Lo que además tiene otra fuente
    se queda con el nivel de esa, si es menos reservada."""
    b = cx.b
    citas = b.buscar(M.EVIDENCIA, "document_id", [documento_id])
    for etiqueta, rs in ((M.FRAGMENTO, b.buscar(M.FRAGMENTO, "document_id", [documento_id])), (M.EVIDENCIA, citas)):
        for r in rs:
            if r["estado"] != ANULADA:
                cx.cerrar(etiqueta, r["id"], nivel, por)

    def otras(de: Registro, rs: Iterable[Registro]) -> list[N]:
        return [nivel_por(b, de, e) for e in rs if e["document_id"] != documento_id and e["estado"] not in (RETIRADA, ANULADA)]

    def usos(entidad: str, de: Registro) -> list[Registro]:
        return sin_notas(b, de, [r for e, campo in ((M.AFIRMACION, "referidos"), (M.EVENTO, "referidos"), (M.EQUIVALENCIA, "entidades"))
                                 for r in b.buscar(e, campo, [entidad]) if r["estado"] in ("vigente", "reemplazada")])

    def la_nombran(n: Registro) -> list[N]:
        """De las citas de lo que se dice de ella que contienen ese nombre, aunque la ingesta no lo apuntara, el nivel con el que lo dicen: el
        de lo que se dice con ellas, que puede ser más cerrado que la cita."""
        res, ya = [], {i for a in n.get("aportes") or [] for i in partes(a)[0]}
        for r in usos(n["titular_id"], n):
            if r["ambito_id"] == n["ambito_id"]:
                for citas_, nivel_ in se_dice_con(cx, r):
                    es = [e for i in citas_ if i not in ya and (e := b.nodo(M.EVIDENCIA, i)) is not None and nombra(e["cita"], n["texto"])]
                    res += [nivel_ or n_ for e in sin_notas(b, n, es) for n_ in otras(r, [e])]
        return res
    for etiqueta, r, suyas in apoyado_en(cx, documento_id, {e["id"] for e in citas}):
        if etiqueta in M.CON_APOYOS and libre(r):            # la sostienen sus apoyos, con el nivel que tienen ahora sus citas
            asentar(cx, etiqueta, r["id"], tambien_cerrar=True)
            continue
        niveles = otras(r, suyas) + (la_nombran(r) if etiqueta == M.NOMBRE else [])
        if etiqueta == M.ENTIDAD:
            de_ella = usos(r["id"], r)
            if any(x["ambito_id"] != r["ambito_id"] for x in de_ella):
                continue                                     # la usa otra partida: con el nivel de esta dejaría de alcanzarla
            niveles += [N(x["nivel"]) for x in de_ella]
        # Este documento sigue diciéndolo, con su nivel nuevo: otra fuente más reservada no lo cierra más.
        otro = mas_permisivo(niveles) if niveles else nivel
        if cx.cerrar(etiqueta, r["id"], nivel if comparar_restriccion(otro, nivel) == "mayor" else otro, por) and etiqueta == M.ENTIDAD:
            for n in b.buscar(M.NOMBRE, "titular_id", [r["id"]]):
                if not n.get("evidencias") and n["estado"] != ANULADA:             # se lo puso una persona
                    cx.cerrar(M.NOMBRE, n["id"], N(b.nodo(M.ENTIDAD, r["id"])["nivel"]), por)


def _decidir_lo_pendiente(cx: Contexto, documento_id: str, nivel: N, por: str) -> None:
    """Una sola decisión para todo lo que quedó restringido por si era lo que alguien ocultó: los fragmentos, sus citas y lo
    que nació solo de ellas. No nombra ningún pasaje, así que no abre el que dice algo de lo ocultado: ese sigue esperando a
    que alguien lo mire en concreto. Cerrarlos sí los cierra todos."""
    b = cx.b
    quien = quien_ordena(cx)                                 # lo que no ve sigue esperando a quien lo vea

    def esperan() -> list[list[str]]:
        return [[i for i in cx.en_espera_de(documento_id, e) if quien.ve(e, i)] for e in (M.FRAGMENTO, M.EVIDENCIA)]
    espera, citas = esperan()
    if not espera and not citas:
        raise _no("el documento no tiene nada por decidir", documento_id)
    if comparar_restriccion(nivel, N(b.nodo(M.DOCUMENTO, documento_id)["nivel"])) == "menor":
        raise _no("el documento es más reservado que eso: cámbialo antes", documento_id)

    abiertos = set()
    for i in espera:
        f = b.nodo(M.FRAGMENTO, i)
        if comparar_restriccion(nivel, N(f["nivel"])) in ("igual", "mayor"):
            cx.clasificar_humano(M.FRAGMENTO, i, nivel, por, en_bloque=True)
        elif not f.get("hereda_de"):
            cx.clasificar_humano(M.FRAGMENTO, i, nivel, por, en_bloque=True)
            abiertos.add(i)
    for i in citas:                                          # dicen algo de lo ocultado: de una vez solo se cierran
        if comparar_restriccion(nivel, N(b.nodo(M.EVIDENCIA, i)["nivel"])) in ("igual", "mayor"):
            cx.clasificar_humano(M.EVIDENCIA, i, nivel, por, en_bloque=True)
    if esperan() == [espera, citas]:
        raise _no("lo que espera decisión dice algo de lo que alguien ocultó: hay que abrirlo pasaje a pasaje", documento_id)
    antes = {e["id"]: N(e["nivel"]) for e in b.buscar(M.EVIDENCIA, "document_id", [documento_id])
             if e["chunk_id"] in abiertos and e["estado"] != ANULADA}
    for i in antes:
        if not ajeno(e := b.nodo(M.EVIDENCIA, i)) and not e.get("ya_visible"):
            cx.clasificar_humano(M.EVIDENCIA, i, N(b.nodo(M.FRAGMENTO, e["chunk_id"])["nivel"]), por, en_bloque=True)
    for etiqueta, r, nuevo in siguen_a_sus_citas(cx, documento_id, antes):
        cx.clasificar_humano(etiqueta, r["id"], nuevo, por, en_bloque=True)
        if etiqueta == M.AFIRMACION:
            asentar(cx, etiqueta, r["id"], tambien_cerrar=True)


def _adoptar_version(cx: Contexto, documento_id: str, nivel: N) -> None:
    """Una persona reclasifica el documento: si su última versión estaba aparte por ser más restrictiva y ya no lo
    es más que el documento, pasa a ser la publicada y reemplaza a la anterior."""
    d = cx.b.nodo(M.DOCUMENTO, documento_id)
    if not d.get("ultima_version") or comparar_restriccion(N(d["ultimo_nivel"]), nivel) not in ("menor", "igual"):
        return
    cx.b.cambiar(M.DOCUMENTO, documento_id, **json.loads(d["ultima_version"]), ultima_revision=None, ultimo_hash=None,
                 ultimo_nivel=None, ultima_version=None)
    reemplazar(cx, documento_id)


def _revelar(cx: Contexto, c: Correction) -> Efecto:
    if "propuesta_id" in c.payload:
        p = cx.b.nodo(M.PROPUESTA, c.payload["propuesta_id"])
        if p is None or p["estado"] != "pendiente":
            raise _no("la propuesta no existe o ya está resuelta", c.payload["propuesta_id"])
        if c.payload.get("descartar"):
            cx.b.cambiar(M.PROPUESTA, p["id"], estado="descartada")
            return Efecto()
        return aplicar(cx, revelacion_de_propuesta(cx, p, ProcedenciaRevelacion.propuesta_aceptada, c.author))
    r = Revelacion.model_validate(c.payload["revelacion"])
    if r.concedida_por != c.author:
        raise _no("la revelación la concede quien firma la corrección", r.revelacion_id)
    return aplicar(cx, r)


def _revocar(cx: Contexto, c: Correction) -> Efecto:
    total = Efecto()
    for i in c.target_ids:
        if prefijo_de(i) == "con":
            total.revocadas += revocar_concesion(cx, i, c.author, c.reason_es)
        elif prefijo_de(i) == "rev":
            total.revocadas += aplicar(cx, registro_de_revocacion(cx, i, c.author, c.reason_es)).revocadas
        else:
            raise _no("solo se revocan revelaciones o concesiones", i)
    return total


#: Historial: deshacer nunca lo toca (se añade otro registro o se exige una operación propia).
_HISTORIAL = frozenset({M.CLASIFICACION, M.CORRECCION})
_DERIVADAS = frozenset({"clave_logica", "clave_sin_tiempo", "claves_anteriores", "precisa_a"})
#: Lo que solo tiene sentido junto: si otra orden cambió después una parte, todo se queda como está.
_JUNTAS = (frozenset({"contenido", "sujeto_id", "objeto_id", "predicado_codigo", "predicado_es", "polaridad", "modalidad", "referidos",
                      "corregida", "entidad_id", "lugar_id", "tiempo", "entidades"}) | _DERIVADAS,
           frozenset({"nivel", "niveles_origen", "nivel_declarado", "nivel_al_llegar", "nivel_humano", "nivel_propio", "nivel_abierto",
                      "en_bloque",
                      "fundida_con", "ya_visible", "hereda_de", "cautela_de", "decidido_de", "decidido_cautela", "cerrada_en",
                      "propio_de_su_fuente"}))
#: Ha pasado a ser parte de otra: no se le devuelve nada.
_EN_OTRA = ("unida", "fusionada", ANULADA)


def _deshacer(cx: Contexto, c: Correction) -> Efecto:
    """`copias`: de las que siguen cerradas o retiradas por esa orden (`equivalencias.tras_deshacer`), las que se quieren recuperar. Se
    pueden pedir a la vez o, al ver en el recibo que las hay, con otra orden de deshacer la misma."""
    pedidas, previa = c.payload.get("copias") or [], cx.b.nodo(M.CORRECCION, c.undo_of)
    if not isinstance(pedidas, list) or not all(isinstance(i, str) for i in pedidas):
        raise _no("en «copias» van los ids de las equivalencias que se quieren recuperar", c.undo_of)
    if previa is None or previa["estado"] != "deshecha" or not pedidas:
        _deshacer_orden(cx, c)
    return equivalencias.tras_deshacer(cx, cx.b.nodo(M.CORRECCION, c.undo_of), pedidas, c.author)       # type: ignore[arg-type]


def _deshacer_orden(cx: Contexto, c: Correction) -> None:
    previa = cx.b.nodo(M.CORRECCION, c.undo_of)
    if previa is None or previa["estado"] != "vigente":
        raise _no("la corrección que se quiere deshacer no existe o ya está deshecha", c.undo_of)
    op = CorrectionOp(previa["op"])
    if op in (CorrectionOp.revelar, CorrectionOp.revocar_revelacion, CorrectionOp.deshacer):
        raise _no("una revelación se anula con revocar_revelacion, y lo revocado se revela de nuevo con otra generación: "
                  "el historial no se deshace", c.undo_of)
    huella = json.loads(previa["cambios"])
    # Lo que después se fue a otro ámbito con su documento ya no está aquí: ni impide deshacer ni se restaura.
    idos = [x for x in huella["cambios"] if _se_fue(cx, x[0], x[1])]
    if op == CorrectionOp.cambiar_visibilidad and any("nivel" in p and restringe(N(p["nivel"][0]), N(p["nivel"][1])) for _, _, p in idos):
        raise NoAplicable(EN_OTRO_AMBITO, "lo que abrió esa orden está ahora en otro ámbito, y deshacerla no lo cerraría: ciérralo allí",
                          idos[0][1])
    huella["cambios"] = [x for x in huella["cambios"] if x not in idos]
    # El aviso de lo que espera decisión es de todo el documento: otra decisión posterior sobre otro fragmento no estorba.
    esperaban = [x for x in huella["cambios"] if _de_espera(cx, x[0], x[1])]
    huella["altas"] = [x for x in huella["altas"] if not _de_espera(cx, *x)]
    huella["cambios"] = [x for x in huella["cambios"] if x not in esperaban]
    # Los de dos fechas, o dos lugares, se calculan de nuevo (`repasar_avisos`): que alguien resolviera alguno no impide deshacer.
    huella["altas"] = [x for x in huella["altas"] if not _de_dos_datos(cx, *x)]
    huella["cambios"] = [x for x in huella["cambios"] if not _de_dos_datos(cx, x[0], x[1])]
    huella["cambios"], por_sus_apoyos = _sin_lo_de_sus_apoyos(
        cx, equivalencias.sin_lo_de_las_vacias(cx, huella["cambios"]), previa)
    decididas = {i for e, i, _ in huella["cambios"] if e in M.CON_APOYOS and not libre(cx.b.nodo(e, i))}      # y quizá dejen de estarlo
    desde = previa["revision"]
    quien = quien_ordena(cx)
    if op == CorrectionOp.cambiar_visibilidad and cx.lectores is not None:
        # Lo que no ve y otra orden cambió o tapó después se queda como está esa: ni la impide ni se le dice.
        suyos = tapados(cx, huella["cambios"], desde)
        cx.sin_restaurar = {(e, i) for e, i, props in huella["cambios"] if not quien.ve(e, i) and (
            i in suyos or any(cx.b.nodo(e, i).get(k) != despues for k, (_, despues) in props.items()))}
        huella["cambios"] = [x for x in huella["cambios"] if (x[0], x[1]) not in cx.sin_restaurar]
    elif cx.lectores is not None:
        huella["cambios"] = _sin_lo_que_no_ve(cx, huella["cambios"], quien)
    for etiqueta, ident, props in huella["cambios"]:
        r = cx.b.nodo(etiqueta, ident)
        # Las claves se derivan del contenido: una migración de claves posterior no impide deshacer.
        # Que otra orden lo cerrara también después, sin cambiar nada más, tampoco: si estorba, lo dice `impedimento`.
        if any(r.get(k) != despues for k, (_, despues) in props.items() if k != "cerrada_en" and (etiqueta != M.AFIRMACION or k not in _DERIVADAS)):
            raise _no("un cambio posterior afecta al mismo objeto: deshazlo antes", ident)
    recalculo = None
    if op == CorrectionOp.cambiar_visibilidad:
        if (tapado := impedimento(cx, huella["cambios"], desde)) is not None:
            raise NoAplicable(ANTES_LA_POSTERIOR, "una orden posterior también lo oculta, a él o a todo su fragmento o su documento: "
                              "deshazla antes", tapado[0], deshacer_antes=tapado[1])
        recalculo = Recalculo(cx, huella["cambios"], desde, c.author)
    a_su_entidad: dict[str, str] = {}
    propuestas: list[str] = []
    for etiqueta, ident in huella["altas"]:
        if etiqueta in _HISTORIAL:
            continue
        r = cx.b.nodo(etiqueta, ident)
        if etiqueta == M.EQUIVALENCIA:                       # la que dejó una persona en lugar de fundir (`equivalencias`)
            if (r["estado"], r["entidades"]) == ("vigente", r["entidades_ingesta"]):
                propuestas.append(ident)
            elif quien.ve(etiqueta, ident):
                raise _no("un cambio posterior afecta al mismo objeto: deshazlo antes", ident)
            else:
                cx.sin_restaurar.add((etiqueta, ident))
                if any("clave_par" in p and p["clave_par"][0] == r["clave_par"] for e, _, p in huella["cambios"] if e == M.EQUIVALENCIA):
                    cx.b.cambiar(etiqueta, ident, clave_par=None)          # vuelve a ser de la que se había apartado
            continue
        if etiqueta == M.ENTIDAD and (posterior := _contenido_nuevo(cx, ident, huella, desde)):
            if any(quien.ve(*x) for x in posterior):
                raise _no("la entidad creada por la corrección ya tiene conocimiento posterior", ident)
            a_su_entidad[ident] = r["separada_de"]                # no lo ve: vuelve a la entidad de la que se separó, con lo demás
            continue
        if r is None or "estado" not in r:
            continue
        if etiqueta == M.CLAVE_HISTORICA and (M.AFIRMACION, r["registro_id"]) in cx.sin_restaurar:
            continue
        if etiqueta == M.NOMBRE and r.get("evidencias"):      # después lo dijo una fuente: queda, como un nombre más
            cx.b.cambiar(etiqueta, ident, preferido=False)
        else:
            cx.b.cambiar(etiqueta, ident, estado=ANULADA, motivo_estado="correccion_deshecha")
    cerradas = equivalencias.cerradas_mientras(cx, huella["cambios"], desde)
    situar = [i for e, i, p in huella["cambios"] if "precisa_a" in p and cx.b.nodo(e, i).get("precisa_a") != p["precisa_a"][1]]
    for etiqueta, ident, props in huella["cambios"]:
        hoy = cx.b.nodo(etiqueta, ident)                     # si se cerró otra vez después, se cerró entonces
        r = cx.b.cambiar(etiqueta, ident, **{k: antes for k, (antes, despues) in props.items() if k != "cerrada_en" or hoy.get(k) == despues})
        if etiqueta == M.AFIRMACION and r.get("clave_logica"):
            contenido = Claim.model_validate_json(r["contenido"])
            r = cx.b.cambiar(M.AFIRMACION, ident, **{
                k: v for k, v in props_afirmacion(contenido, r["ambito_id"], r.get("nota_de")).items() if k in _DERIVADAS})
            if (h := cx.b.nodo(M.CLAVE_HISTORICA, r["clave_logica"])) is not None and h["registro_id"] == ident:
                cx.b.cambiar(M.CLAVE_HISTORICA, h["id"], estado=ANULADA)      # vuelve a ser su clave actual
    for i in situar:                                         # después llegó, o cambió, otro hecho que la sitúa
        if cx.b.cambiar(M.AFIRMACION, i, precisa_a=None).get("clave_logica"):
            enlazar_precision(cx.b, i)
    for etiqueta, ident, props in huella["cambios"]:
        if "nivel" in props:
            r = cx.b.nodo(etiqueta, ident)
            nivel = N(r["nivel"])                            # y lo que la restringió mientras estaba cerrada
            if expreso(r):                                   # lo decidido por su nombre solo cede ante una fusión posterior
                nivel = combinar_restrictivo(nivel, *cx.que_cierran(nivel, cx.por_sus_fusiones(etiqueta, r, desde)))
            else:
                nivel = cx.reabrir(etiqueta, r, nivel, fusiones_desde=desde, con_unidas=False)
            cx.b.cambiar(etiqueta, ident, nivel=nivel.value)
            cx.anotar_restauracion(etiqueta, ident, c.author)
    if recalculo is not None:
        recalculo.aplicar()
    for etiqueta, ident, props in huella["cambios"]:         # al final: lo que se le unió también puede haberse reabierto ahora
        if "nivel" in props and (unidas := cx.unidas(etiqueta, cx.b.nodo(etiqueta, ident), desde)):
            cx.restringir(etiqueta, ident, unidas, aunque_humano=True, por=c.author)
    for _, _, p in esperaban:
        for etiqueta, lista in ((M.FRAGMENTO, "elementos"), (M.EVIDENCIA, "evidencias")):
            antes, despues = p.get(lista) or ([], [])
            for i in sorted(set(antes or []) - set(despues or [])):
                r = cx.b.nodo(etiqueta, i)
                if heredado(r) or (not r["nivel_humano"] and restringe(N(r["nivel"]), N(cx.b.nodo(M.DOCUMENTO, r["document_id"])["nivel"]))):
                    cx.por_decidir(i, etiqueta)
    for i in sorted({i for etiqueta, ident, props in huella["cambios"] for i in _de_entidad_fundida(cx, etiqueta, ident, props, quien)}):
        while (e := cx.b.nodo(M.ENTIDAD, i))["estado"] == "fusionada":
            llevar(cx, i, e["fusionada_en"])
            i = e["fusionada_en"]
    for nueva, origen in a_su_entidad.items():
        absorber(cx, nueva, cx.resolver(origen))
    absorbidas = {i: props["fusionada_en"][1] for e, i, props in huella["cambios"] if e == M.ENTIDAD and "fusionada_en" in props}
    conocidos = {(e, i) for e, i, _ in huella["cambios"]} | {(e, i) for e, i in huella["altas"]}
    for absorbida, superviviente in absorbidas.items():
        _devolver(cx, absorbida, cx.resolver(superviviente), conocidos, desde, c.author)
        if not cx.b.nodo(M.ENTIDAD, absorbida).get("evidencias") and not _tiene_algo(cx, absorbida):
            cx.b.cambiar(M.ENTIDAD, absorbida, estado=ANULADA, motivo_estado=resolucion.RECLASIFICADO)   # su documento se fue
        _bloquear(cx, absorbida, superviviente, "vigente", _nivel_bloqueo(c))   # el motor no la vuelve a fundir
    for ident, una in cerradas:
        if cx.b.nodo(M.EQUIVALENCIA, ident)["estado"] != ANULADA:
            equivalencias.con_lo_decidido(cx, ident, una)
    for ident in propuestas:
        equivalencias.quitar(cx, ident)
    if absorbidas:
        equivalencias.recolocar(cx, [*absorbidas, *(cx.resolver(s) for s in absorbidas.values())])
        equivalencias.vuelven(cx, absorbidas)
    for e, i in sorted(x for x in conocidos if x[0] in M.CON_APOYOS and x[0] != M.AFIRMACION and x not in cx.sin_restaurar):
        asentar(cx, e, i, tambien_cerrar=i in por_sus_apoyos or i in decididas)
    repasar_avisos(cx, [r for i in (*absorbidas, *absorbidas.values()) for r in cx.b.buscar(M.EVENTO, "referidos", [cx.resolver(i)])])
    afectadas = {i for e, i in conocidos if e == M.AFIRMACION}
    suyas = afectadas | {r["id"] for s in absorbidas.values() for r in cx.b.buscar(M.AFIRMACION, "referidos", [cx.resolver(s)])}
    suyas |= _recolocar_apoyos(cx, suyas, afectadas, desde, quien)
    suyas |= {i for i in por_sus_apoyos if cx.b.nodo(M.AFIRMACION, i) is not None}
    for i in sorted(i for e, i in cx.sin_restaurar if e == M.APOYO):       # se queda como lo dejó otra persona, pero dice el hecho de hoy
        a = cx.b.nodo(M.APOYO, i)
        r = cx.b.nodo(M.AFIRMACION, a["afirmacion_id"])
        cx.b.cambiar(M.APOYO, i, contenido=a_su_manera(a["contenido"], json.loads(r["contenido"]), r["ambito_id"], r.get("nota_de")))
    _apartar_lo_que_no_ve(cx, afectadas, quien)
    for i in sorted(suyas):                                  # ya con los apoyos que le tocan a cada una
        if (M.AFIRMACION, i) not in cx.sin_restaurar:
            asentar(cx, M.AFIRMACION, i, tambien_cerrar=True)
    cx.b.cambiar(M.CORRECCION, c.undo_of, estado="deshecha")
    vuelven = {(M.ENTIDAD, i) for i in absorbidas} | {(M.AFIRMACION, i) for i in suyas | afectadas}      # también lo que se dijo después
    fundidas.tras_deshacer(cx, previa, vuelven, conocidos, c.author, [cx.resolver(i) for par in absorbidas.items() for i in par])


def _de_dos_datos(cx: Contexto, etiqueta: str, ident: str) -> bool:
    return etiqueta == M.AVISO and cx.b.nodo(M.AVISO, ident)["clase"] == "contradiccion"     # type: ignore[index]


def _de_espera(cx: Contexto, etiqueta: str, ident: str) -> bool:
    return etiqueta == M.AVISO and cx.b.nodo(M.AVISO, ident)["clase"] == POR_DECIDIR     # type: ignore[index]


def _se_fue(cx: Contexto, etiqueta: str, ident: str) -> bool:
    r = cx.b.nodo(etiqueta, ident)
    if etiqueta == M.APOYO:
        r = cx.b.nodo(M.AFIRMACION, r["afirmacion_id"])
    return r.get("estado") == ANULADA and r.get("motivo_estado") == resolucion.RECLASIFICADO


def _sin_lo_de_sus_apoyos(cx: Contexto, cambios: list[Any], previa: dict[str, Any]) -> tuple[list[Any], set[str]]:
    """El nivel de lo que se sostiene en sus apoyos cambia con cada fuente que llega: que haya llegado otra desde entonces no impide
    deshacer. No se restaura, se vuelve a calcular; y de los apoyos solo se va el que puso la orden. Si después alguien ha decidido el
    nivel, el que le dieron entonces sus apoyos ni lo cambia ni lo impide."""
    calculadas = {*(previa.get("niveles_calculados_antes") or [])} & {*(previa.get("niveles_calculados_despues") or [])}
    res, suyas = [], set()
    for etiqueta, ident, props in cambios:
        r = cx.b.nodo(etiqueta, ident)
        if f"{etiqueta} {ident}" in calculadas and not libre(r):
            props = {k: v for k, v in props.items() if k not in ("nivel", "niveles_origen")}
        if etiqueta in M.CON_APOYOS and libre(r):
            if any(k in props and r.get(k) != props[k][1] for k in ("nivel", "niveles_origen")):
                props = {k: v for k, v in props.items() if k not in ("nivel", "niveles_origen")}
                suyas.add(ident)
            if "aportes" in props and r.get("aportes") != props["aportes"][1]:
                puestos = {*props["aportes"][1]} - {*(props["aportes"][0] or [])}
                props = {**props, "aportes": [[a for a in r["aportes"] if a not in puestos], r["aportes"]]}
                suyas.add(ident)
        if etiqueta == M.AFIRMACION:                         # otra fuente la dice con otras palabras: no es otro hecho
            props = {k: [v[0], r.get(k)] if k in ("contenido", "predicado_es") else v for k, v in props.items()}
        if props:
            res.append([etiqueta, ident, props])
    return res, suyas


def _sin_lo_que_no_ve(cx: Contexto, cambios: list[Any], quien: QuienOrdena) -> list[Any]:
    """Lo que otra orden cambió después en una pieza que quien deshace no ve se queda como lo dejó esa: ni impide deshacer ni se le
    dice. Lo demás de la pieza sí vuelve."""
    res = []
    for etiqueta, ident, props in cambios:
        r = cx.b.nodo(etiqueta, ident)
        otras = {k for k, (_, despues) in props.items() if r.get(k) != despues and (etiqueta != M.AFIRMACION or k not in _DERIVADAS)}
        if otras and not quien.ve(etiqueta, ident):
            cx.sin_restaurar.add((etiqueta, ident))
            otras |= {k for juntas in _JUNTAS if juntas & otras for k in juntas}
            props = {} if "estado" in otras and r.get("estado") in _EN_OTRA else {k: v for k, v in props.items() if k not in otras}
        if props:
            res.append([etiqueta, ident, props])
    return res


def _apartar_lo_que_no_ve(cx: Contexto, afirmaciones: set[str], quien: QuienOrdena) -> None:
    """Lo que vuelve a decir puede haberlo publicado entretanto una fuente que quien deshace no ve."""
    for i in sorted(afirmaciones):
        clave = cx.b.nodo(M.AFIRMACION, i).get("clave_logica")
        for otra in [o["id"] for o in cx.b.buscar(M.AFIRMACION, "clave_logica", [clave] if clave else []) if o["id"] != i]:
            if _ajena(cx, M.AFIRMACION, cx.b.nodo(M.AFIRMACION, otra), N(cx.b.nodo(M.AFIRMACION, i)["nivel"])):
                apartar(cx, i, otra, clave)
            elif not quien.ve(M.AFIRMACION, i):
                apartar(cx, otra, i, clave)


def _de_entidad_fundida(cx: Contexto, etiqueta: str, ident: str, props: dict[str, list[Any]], quien: QuienOrdena) -> list[str]:
    """Lo restaurado no puede quedar colgando de una entidad que otra corrección fundió después: nadie lo vería. Si no lo ve quien
    deshace, no se le dice: devuelve esas entidades, para que pase a la que las absorbió."""
    r = cx.b.nodo(etiqueta, ident)
    if etiqueta == M.ENTIDAD or r.get("estado") in ("unida", ANULADA, "retractada"):
        return []

    def citadas(n: int) -> set[str]:
        return {x for k in ("titular_id", "entidad_id", "entidades", "referidos") if k in props
                for x in (props[k][n] if isinstance(props[k][n], list) else [props[k][n]]) if x}
    fundidas = [i for i in sorted(citadas(0) - citadas(1)) if cx.resolver(i) != i]     # solo aquellas a las que vuelve
    if fundidas and quien.ve(etiqueta, ident):
        raise _no("una fusión posterior absorbió la entidad a la que volvería: deshazla antes", fundidas[0])
    return fundidas


def _contenido_nuevo(cx: Contexto, entidad: str, huella: dict[str, Any], desde: int) -> list[tuple[str, str]]:
    """Lo que se ha dicho después de la entidad que creó una corrección, y las citas que la nombran."""
    conocidas = {i for _, i, _ in huella["cambios"]} | {i for _, i in huella["altas"]}
    res = [(M.EVIDENCIA, i) for i in cx.b.nodo(M.ENTIDAD, entidad).get("evidencias") or []]
    suyos = [(e, r) for e, campo in ((M.AFIRMACION, "referidos"), (M.NOMBRE, "titular_id"), (M.DESCRIPCION, "titular_id"),
                                     (M.EVENTO, "referidos"), (M.EQUIVALENCIA, "entidades")) for r in cx.b.buscar(e, campo, [entidad])]
    res += [(e, r["id"]) for e, r in suyos if r["id"] not in conocidas and r.get("estado") != ANULADA]
    return res + [(M.APOYO, a["id"]) for a in cx.b.buscar(M.APOYO, "afirmacion_id", [r["id"] for e, r in suyos if e == M.AFIRMACION])
                  if a["revision"] > desde and entidad in referidos_de(Claim.model_validate_json(a["contenido_ingesta"]))]


def _tiene_algo(cx: Contexto, entidad: str) -> bool:
    return any(r["estado"] not in (ANULADA, "unida") for e, campo in (
        (M.NOMBRE, "titular_id"), (M.DESCRIPCION, "titular_id"), (M.AFIRMACION, "referidos"), (M.EVENTO, "referidos"))
        for r in cx.b.buscar(e, campo, [entidad]))


def _sin_fusion(cx: Contexto, etiqueta: str, r: dict[str, Any], por: str) -> None:
    """Lo que nació restringido por colgar de una fusión recupera el nivel de su fuente al deshacerla."""
    if r.get("nivel_sin_fusion") and not r["nivel_humano"]:
        nivel = cx.reabrir(etiqueta, r, N(r["nivel_sin_fusion"])).value
        cambia = r["nivel"] != nivel
        cx.b.cambiar(etiqueta, r["id"], nivel=nivel, niveles_origen=[r["nivel_sin_fusion"]], nivel_sin_fusion=None)
        if cambia:
            cx.anotar_restauracion(etiqueta, r["id"], por)


def _devolver(cx: Contexto, absorbida: str, superviviente: str, conocidos: set[tuple[str, str]], desde: int, por: str) -> None:
    """Lo publicado tras la fusión con los ids de la absorbida vuelve a ella."""
    b = cx.b

    def suya(i: str) -> bool:
        return cx.resolver(i) == absorbida
    for etiqueta in (M.NOMBRE, M.DESCRIPCION):
        for r in b.buscar(etiqueta, "titular_id", [superviviente]):
            if (etiqueta, r["id"]) not in conocidos and suya(ref_de(r).id):
                r = b.cambiar(etiqueta, r["id"], titular_id=absorbida)
                _sin_fusion(cx, etiqueta, r, por)
                if etiqueta in M.CON_APOYOS:
                    asentar(cx, etiqueta, r["id"], tambien_cerrar=True)
    for e in b.buscar(M.EVENTO, "referidos", [superviviente]):
        ingesta = json.loads(e["ingesta"])
        if (M.EVENTO, e["id"]) not in conocidos and e["revision"] > desde:
            r = b.cambiar(M.EVENTO, e["id"], **proyeccion_evento(cx, ingesta))
            if r != e:
                _sin_fusion(cx, M.EVENTO, r, por)
                asentar(cx, M.EVENTO, e["id"], tambien_cerrar=True)
    for p in b.buscar(M.PARTICIPACION, "entidad_id", [superviviente]):
        if (M.PARTICIPACION, p["id"]) not in conocidos and p["revision"] > desde and suya(p["entidad_ingesta"]):
            b.cambiar(M.PARTICIPACION, p["id"], entidad_id=absorbida)


def _recolocar_apoyos(cx: Contexto, afirmaciones: set[str], previas: set[str], desde: int, quien: QuienOrdena) -> set[str]:
    """Cada apoyo registrado después de la corrección va a la afirmación que dice su fuente, ya sin ella. Devuelve a cuáles."""
    b, destinos, movidos = cx.b, set(), []
    for i in sorted(afirmaciones):
        r = b.nodo(M.AFIRMACION, i)
        nuevos = [a for a in sorted(b.buscar(M.APOYO, "afirmacion_id", [i]), key=orden_apoyo) if a["revision"] > desde]
        if not nuevos or r["estado"] == "unida":
            continue
        if r["corregida"] and i not in previas:
            if not quien.ve(M.AFIRMACION, i):                # se queda donde la dejó quien la editó
                cx.sin_restaurar.add((M.AFIRMACION, i))
                continue
            raise _no("una edición posterior afecta a una afirmación publicada tras la corrección: deshazla antes", i)
        for h in b.buscar(M.CLAVE_HISTORICA, "registro_id", [i]):   # las claves aprendidas desde entonces se vuelven a aprender
            if h["estado"] == "vigente" and h["revision"] > desde and not h["sustituida"]:
                b.cambiar(M.CLAVE_HISTORICA, h["id"], estado=ANULADA)
        contenidos = [(a, *_sin_correccion(cx, a)) for a in nuevos]
        # Primero lo que sigue siendo de esta afirmación: solo si no queda nada suyo se reescribe ella.
        contenidos.sort(key=lambda x: x[2]["clave_logica"] != r["clave_logica"])
        libre = r["revision"] > desde
        for a, cruda, props in contenidos:
            ingesta = props_afirmacion(cruda, r["ambito_id"], r.get("nota_de"))["clave_logica"]
            h = resolucion.afirmacion(b, ingesta, props["clave_logica"])
            if h is not None and not h.sustituida:
                destino = h.vigente["id"]
            elif libre:
                destino = i
                b.cambiar(M.AFIRMACION, i, **props, precisa_a=None)
                _sin_fusion(cx, M.AFIRMACION, b.nodo(M.AFIRMACION, i), "escritor")
                enlazar_precision(b, i)
            else:
                destino = _parte(cx, r, a, props)
            libre = libre and destino != i
            destinos.add(destino)
            b.cambiar(M.APOYO, a["id"], afirmacion_id=destino, contenido=a["contenido"] if a.get("editado") and destino == i else
                      con_sus_palabras(cx, b.nodo(M.AFIRMACION, destino), cruda),
                      afirmacion_origen_id=destino if a["afirmacion_origen_id"] == i else a["afirmacion_origen_id"])
            movidos.append((i, a, destino))
            if resolucion.afirmacion(b, ingesta) is None:
                resolucion.recordar(b, ingesta, destino, volcar(cruda), r["ambito_id"], cx.revision + 1,
                                    nota=r.get("nota_de"))
        if not b.buscar(M.APOYO, "afirmacion_id", [i]):
            b.cambiar(M.AFIRMACION, i, estado=ANULADA, clave_logica=None, motivo_estado="correccion_deshecha")
    _repartir_lo_dicho(cx, movidos)
    return destinos


def _repartir_lo_dicho(cx: Contexto, movidos: list[tuple[str, dict[str, Any], str]]) -> None:
    """Cada papel y cada contradicción los dice una fuente al afirmar algo: van a donde ha ido lo que afirma ESA, aunque otra diga lo mismo de
    lo que se queda. `movidos`: de qué afirmación, qué apoyo y a cuál."""
    b, antes = cx.b, cx.b.publicado()

    def era(i: str) -> str:                                  # con cuál era una antes de deshacer
        r = antes.nodo(M.AFIRMACION, i)
        return resolucion.seguir(antes, r)["id"] if r is not None else i

    def clave(i: str, aporte: str) -> tuple[Any, ...]:
        citas, _, entidades = partes(aporte)
        return i, tuple(citas), tuple(entidades)
    va_a = {clave(era(i), x): (destino, a) for i, a, destino in movidos for x in a.get("aportes") or []}
    donde = resolucion.con_unidas(antes, {era(i) for i, _, _ in movidos})
    for etiqueta, campo in ((M.PARTICIPACION, "afirmacion_id"), (M.CONTRADICCION, "afirmaciones")):
        for r in sorted(b.buscar(etiqueta, campo, donde), key=lambda r: r["id"]):
            suyas = tuple([r[campo]] if etiqueta == M.PARTICIPACION else r[campo])
            grupos: dict[tuple[str, ...], list[str]] = {}
            apoyos: dict[tuple[str, ...], dict[str, Any]] = {}
            for x in r.get("dicho_por") or []:
                van = [va_a.get(clave(era(i), y)) for i, y in zip(suyas, x.split("\n", 1)[0].split(";"))]
                a_cuales = tuple(v[0] if v else i for v, i in zip(van, suyas))
                grupos.setdefault(a_cuales, []).append(x)
                apoyos[a_cuales] = next((v[1] for v in van if v), {})
            queda = suyas if suyas in grupos else min(grupos, default=suyas)
            for a_cuales, dichos in sorted(grupos.items()):
                if a_cuales != queda:
                    _decir_tambien(cx, etiqueta, r, a_cuales, dichos, apoyos[a_cuales])
            if len(grupos) > 1 or queda != suyas:
                b.cambiar(etiqueta, r["id"], **{campo: queda[0] if etiqueta == M.PARTICIPACION else list(queda)}, **_de_lo_dicho(grupos[queda]))


def _de_lo_dicho(dichos: Iterable[str]) -> dict[str, list[str]]:
    dichos = sorted(set(dichos))
    return {"dicho_por": dichos, "evidencias": sorted({i for x in dichos for i in citas_de_lo_dicho(x)})}


def _decir_tambien(cx: Contexto, etiqueta: str, r: dict[str, Any], de: tuple[str, ...], dichos: list[str], a: dict[str, Any]) -> None:
    """Lo que dicen esas fuentes, en el papel o la contradicción de esas afirmaciones; si no lo hay, en uno nuevo. `a`: el apoyo de una."""
    b, rev, papel = cx.b, str(cx.revision + 1), etiqueta == M.PARTICIPACION
    ya = resolucion.participacion(b, r["evento_id"], r["entidad_ingesta"], r["rol_codigo"], de[0]) if papel else (
        resolucion.contradiccion(b, r["clase"], sorted(set(de))))
    if ya is not None and ya["id"] != r["id"]:
        if not papel:                                        # en el orden de las suyas
            hoy = [resolucion.seguir(b, b.nodo(M.AFIRMACION, i))["id"] for i in ya["afirmaciones"]]
            dichos = [dicho([x.split("\n", 1)[0].split(";")[de.index(i)] for i in hoy], x.split("\n", 1)[1]) for x in dichos]
        b.cambiar(etiqueta, ya["id"], **_de_lo_dicho([*(ya.get("dicho_por") or []), *dichos]))
        return
    suyo = {**{k: v for k, v in r.items() if k not in ("id", "vault_id")}, **_de_lo_dicho(dichos), "lote_id": a.get("lote_id") or r["lote_id"]}
    if papel:
        suyo |= {"afirmacion_id": de[0], "afirmacion_lote_id": a.get("afirmacion_lote_id") or r["afirmacion_lote_id"], "revision": cx.revision + 1}
        b.crear(etiqueta, M.huella("participacion", r["evento_id"], r["entidad_ingesta"], r["rol_codigo"], de[0], rev), **suyo)
    else:
        b.crear(etiqueta, derive_id("ctr", cx.vault, r["clase"], *sorted(de), rev), **{**suyo, "afirmaciones": list(de)})


def _sin_correccion(cx: Contexto, a: dict[str, Any]) -> tuple[Claim, dict[str, Any]]:
    cruda = Claim.model_validate_json(a["contenido_ingesta"])
    mapa = {}
    for i in referidos_de(cruda):
        af = cx.b.nodo(M.AFIRMACION, i)
        mapa[i] = resolucion.seguir(cx.b, af)["id"] if af is not None else cx.resolver(i)
    r = cx.b.nodo(M.AFIRMACION, a["afirmacion_id"])
    return cruda, props_afirmacion(canonica(cruda, mapa), r["ambito_id"], r.get("nota_de"))


def _parte(cx: Contexto, r: dict[str, Any], a: dict[str, Any], props: dict[str, Any]) -> str:
    """Afirmación propia para un apoyo que solo la corrección había juntado. No hereda concesiones; sí lo que la restringe: lo
    que decidió una persona sobre la que se parte. Lo que propuso el motor para ese apoyo va en él (`niveles`)."""
    ident = derive_id("clm", cx.vault, "separada", r["id"], props["clave_logica"], str(cx.revision + 1))
    niveles = [N(cx.b.nodo(M.EVIDENCIA, e)["nivel"]) for e in a["evidencias_conjuntas"]]
    propuesta = Claim.model_validate_json(a["afirmacion_lote"]).restriccion_propuesta
    # Si se decidió cuando ya eran uno, vale también para ella, y consta en esa orden: se le copia después, y se le quita si se deshace.
    suya = {"id": ident, "ambito_id": r["ambito_id"], "sujeto_id": props["sujeto_id"], "clave_logica": props["clave_logica"],
            "predicado_codigo": props["predicado_codigo"]}
    propio = N(r["nivel"]) if expreso(r) else None
    if propio and fundidas.cierres(cx.b, suya):
        propio = fundidas.lo_de_antes(cx.b, r, suya)
    suyos = [*([propuesta.nivel] if propuesta else []), *([propio] if propio else [])]
    props = props_afirmacion(Claim.model_validate_json(props["contenido"]).model_copy(update={"claim_id": ident}), r["ambito_id"],
                             r.get("nota_de"))
    cx.crear_elemento(M.AFIRMACION, ident, ElementoRef(tipo=T.afirmacion, id=ident), r["ambito_id"], combinar_restrictivo(*niveles, *suyos),
                      niveles, propio=propio, **props, separada_de=r["id"], claves_anteriores=[], corregida=False,
                      revision=cx.revision + 1, **{k: r.get(k) for k in (
                          "clave_logica_version", "instrucciones_version", "decidida_por", "auto_aceptada", "lote_id")})
    enlazar_precision(cx.b, ident)
    return ident


_OPERACIONES = {
    CorrectionOp.editar: _editar, CorrectionOp.retractar: _retractar, CorrectionOp.fusionar: _fusionar,
    CorrectionOp.separar: _separar, CorrectionOp.cambiar_visibilidad: _cambiar_visibilidad,
    CorrectionOp.deshacer: _deshacer, CorrectionOp.revelar: _revelar, CorrectionOp.revocar_revelacion: _revocar,
}
