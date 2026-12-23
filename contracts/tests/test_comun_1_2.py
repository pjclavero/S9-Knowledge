"""Pruebas de lo común del contrato 1.2.0 (docs/PROPUESTA_CONTRATO_1_2.md §6).

Cubren la parte que depende de `comun.py`, `ids.py`, `errores.py` y
`version.py`: normalización canónica (identidad), temporalidad, orden de
visibilidad, ámbitos, referencias a elementos, ids deterministas y
compatibilidad 1.1.0 → 1.2.0. Las de la clave completa, el validador y las
funciones de visibilidad las añaden A y B al materializar sus archivos.

Cada prueba protege una regla y se ha comprobado que se pone roja con una
mutación de esa regla (registro en el informe del commit).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from s9k_contrato.comun import (
    AmbitoRef,
    Calificador,
    ElementoRef,
    NivelVisibilidad as N,
    TemporalValue,
    TypedValue,
    atribucion_canonica,
    calificador_canonico,
    combinar_restrictivo,
    comparar_restriccion,
    normalizar_texto,
    periodos_comparables,
    subclave_texto,
    tiempo_canonico,
    valor_canonico,
)
from s9k_contrato.errores import MENSAJES_ES, CodigoError
from s9k_contrato.ids import (
    ID_PATTERN,
    ambito_raiz,
    derive_id,
    prefijo_de,
    propuesta_revelacion_id,
    sesion_id,
    vault_de,
)
from s9k_contrato.validacion import cargar_lote, validar_lote
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.version import CONTRACT_VERSION, VERSION_CLAVE_LOGICA

V = "boveda-prueba"
DATOS_1_1 = Path(__file__).resolve().parent / "datos" / "v1_1_0"


def texto(t: str, **kw) -> TypedValue:
    return TypedValue(kind="texto", original_text=t, **kw)


def tv(**kw) -> TemporalValue:
    return TemporalValue.model_validate(kw)


def greg(start, end=None, precision="intervalo", **kw) -> TemporalValue:
    return tv(precision=precision, calendar="gregoriano", calendar_kind="gregoriano",
              start=start, end=end, original_text=f"{start}-{end}", **kw)


def amb(*partes: str) -> str:
    return derive_id("amb", V, *partes)


# =============================================================== identidad (lo común)
def test_id01_valores_de_texto_distintos_no_colisionan():
    assert valor_canonico(texto("herrero")) != valor_canonico(texto("capitán de la guardia"))


def test_id02_mayusculas_espacios_y_puntuacion_extrema_no_distinguen():
    assert valor_canonico(texto("  Capitán   de la Guardia. ")) == valor_canonico(texto("capitán de la guardia"))
    # Conserva tildes: «José» y «Jose» son valores distintos (no se adivina equivalencia).
    assert normalizar_texto("José") != normalizar_texto("Jose")


def test_id02_text_es_no_entra_en_la_identidad():
    assert valor_canonico(texto("smith", text_es="herrero")) == valor_canonico(texto("smith", text_es="forjador"))


def test_id03_vigencias_explicitas_distintas_son_periodos_disjuntos():
    a, b = greg("1302", "1305"), greg("1310", "1312")
    assert tiempo_canonico(a) != tiempo_canonico(b)
    assert periodos_comparables(a, b) == "disjuntos"


def test_id04_numeros_canonicos():
    n = lambda x: valor_canonico(TypedValue(kind="numero", original_text=str(x), number=x))
    assert n(12) == n(12.0)
    assert n(12) != n(13)
    assert n(0.0) == n(-0.0)
    from s9k_contrato.comun import numero_canonico
    for raro in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            numero_canonico(raro)


def test_id05_cantidades_sin_conversion_de_unidades():
    q = lambda x, u: valor_canonico(TypedValue(kind="cantidad", original_text=f"{x} {u}", number=x, unit=u))
    assert q(3, "km") != q(3000, "m")
    assert q(3, "Km") == q(3, "km")


def test_id06_fecha_estructurada_coincide_y_expresion_vaga_no_colisiona():
    a = tv(precision="exacta", start="1204", original_text="1204")
    b = tv(precision="exacta", start="1204", original_text="el año 1204")
    assert tiempo_canonico(a) == tiempo_canonico(b)
    vaga1 = tv(precision="desconocida", original_text="en tiempos de mi abuelo")
    vaga2 = tv(precision="desconocida", original_text="el invierno pasado")
    assert tiempo_canonico(vaga1) != tiempo_canonico(vaga2)
    assert tiempo_canonico(None) != tiempo_canonico(a)
    # Relativa con desplazamiento estructurado: la redacción no distingue.
    off = {"amount": 5, "unit": "años", "original_text": "cinco años"}
    r1 = tv(precision="relativa", relative_anchor="presente_narrativo", relation="antes", offset=off,
            original_text="hace cinco años")
    r2 = r1.model_copy(update={"original_text": "cinco años atrás"})
    assert tiempo_canonico(r1) == tiempo_canonico(r2)


def test_id10_postura_canonica_por_tipo_de_atribucion():
    assert atribucion_canonica("narrador", None, None) == atribucion_canonica("narrador", None, "afirma")
    assert atribucion_canonica("documento", None, None) == atribucion_canonica("documento", None, "afirma")
    pj = derive_id("ent", V, "pj")
    for kind in ("personaje", "fuente", "rumor"):
        assert atribucion_canonica(kind, pj, None) != atribucion_canonica(kind, pj, "afirma")
    assert atribucion_canonica("personaje", pj, "cree") != atribucion_canonica("personaje", pj, "afirma")
    assert atribucion_canonica("personaje", pj, "cree") != atribucion_canonica("personaje", derive_id("ent", V, "otro"), "cree")
    assert atribucion_canonica(None, None, None) is None


def test_id11_calificadores_distintos_y_orden_irrelevante():
    lugar1 = Calificador(code="en_lugar", label_es="en", entity_id=derive_id("ent", V, "lugar1"))
    lugar2 = Calificador(code="en_lugar", label_es="en", entity_id=derive_id("ent", V, "lugar2"))
    como = Calificador(code="como", label_es="como", value=texto("regente"))
    assert calificador_canonico(lugar1) != calificador_canonico(lugar2)
    assert sorted(map(calificador_canonico, [lugar1, como])) == sorted(map(calificador_canonico, [como, lugar1]))
    # label_es es presentación, no identidad.
    assert calificador_canonico(como) == calificador_canonico(como.model_copy(update={"label_es": "en calidad de"}))
    with pytest.raises(ValidationError):
        Calificador(code="como", label_es="como")


def test_id15_vector_fijo_de_la_forma_canonica():
    """Cualquier cambio involuntario en la normalización cambia este hash."""
    material = {
        "o": valor_canonico(texto(" Capitán de la Guardia ")),
        "n": valor_canonico(TypedValue(kind="cantidad", original_text="3,5 Km", number=3.5, unit="Km")),
        "t": tiempo_canonico(tv(precision="relativa", relative_anchor="presente_narrativo", relation="antes",
                                offset={"amount": 5, "unit": "años", "original_text": "cinco años"},
                                original_text="hace cinco años")),
        "vig": tiempo_canonico(greg("1302", "1305")),
        "attr": atribucion_canonica("narrador", None, None),
    }
    h = hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert h == VECTOR_ID15, h


VECTOR_ID15 = "a011eecd5cab7c7cc0766d651ca3fbb14446f4881512637a20e30d753304ba95"


# =============================================================== temporalidad
def test_t_compatibilidad_valores_1_1_0():
    """Lo válido en 1.1.0 sigue siendo válido (campos nuevos ausentes)."""
    tv(precision="exacta", calendar="gregoriano", start="1643", original_text="En 1643")
    tv(precision="relativa", relative_to_id=derive_id("clm", V, "x"), relation="antes", original_text="antes de eso")
    with pytest.raises(ValidationError):   # la regla 1.1.0 de la relativa sin ancla se mantiene
        tv(precision="relativa", relation="antes")


@pytest.mark.parametrize("datos", [
    {"precision": "anio", "original_text": "aquel año"},                                     # anio sin start
    {"precision": "anio", "start": "1204", "end": "1205", "original_text": "1204"},          # anio con end
    {"precision": "duracion", "original_text": "tres días"},                                 # sin duration
    {"precision": "periodo"},                                                                # sin entidad ni texto
    {"precision": "orden_narrativo", "original_text": "después"},                            # sin índice ni referencia
    {"precision": "orden_sesion", "original_text": "durante la sesión"},                     # sin sesión
    {"precision": "intervalo", "start": "1302", "end": "1305", "open_end": True, "original_text": "x"},
    {"precision": "exacta", "start": "1302", "original_text": "x",
     "offset": {"amount": 1, "unit": "año", "original_text": "un año"}},                     # offset sin relativa
    {"precision": "relativa", "relative_anchor": "objeto", "relation": "antes", "original_text": "x"},
    {"precision": "relativa", "relative_anchor": "presente_narrativo", "original_text": "x"},  # sin relation
    {"precision": "relativa", "relative_anchor": "presente_narrativo", "relation": "antes",
     "relative_to_id": derive_id("clm", V, "x"), "original_text": "x"},                      # id con ancla no objeto
    {"precision": "exacta", "start": "1", "relative_anchor": "objeto", "original_text": "x"},  # ancla sin relativa
], ids=["anio_sin_start", "anio_con_end", "duracion_sin_duration", "periodo_vacio", "orden_narrativo_vacio",
        "orden_sesion_sin_sesion", "open_end_con_end", "offset_sin_relativa", "ancla_objeto_sin_id",
        "relativa_sin_relacion", "id_con_ancla_presente", "ancla_sin_relativa"])
def test_t_reglas_de_las_precisiones_y_campos_nuevos(datos):
    with pytest.raises(ValidationError):
        tv(**datos)


def test_t_casos_validos_de_la_orden():
    ses = sesion_id(V, amb("partida-1"), 4)
    # Asesinato: relativo al presente narrativo, sin objeto de referencia.
    tv(precision="relativa", relative_anchor="presente_narrativo", relation="antes",
       offset={"amount": 5, "unit": "años", "original_text": "cinco años"}, original_text="hace cinco años")
    tv(precision="anio", start="1204", granularity="anio", original_text="en 1204")
    tv(precision="duracion", duration={"amount": 3, "unit": "días", "original_text": "tres días"},
       original_text="durante tres días")
    tv(precision="orden_sesion", session_id=ses, session_order=4, original_text="durante la sesión")
    tv(precision="periodo", original_text="durante la Tercera Era")
    tv(precision="intervalo", start="1302", open_end=True, calendar="gregoriano", calendar_kind="gregoriano",
       original_text="desde 1302")
    tv(precision="exacta", calendar="Calendario de la Corona", calendar_kind="ficticio", start="año 312",
       original_text="en el año 312 de la Corona")


@pytest.mark.parametrize("datos", [
    {"calendar": "desconocido", "calendar_kind": "gregoriano", "start": "1302"},
    {"calendar": "gregoriano", "calendar_kind": "gregoriano", "start": "año 1302"},
    {"calendar": "gregoriano", "calendar_kind": "gregoriano", "start": "1302-13"},
    {"calendar": "desconocido", "calendar_kind": "ficticio", "start": "312"},
    {"calendar": "gregoriano", "calendar_kind": "historico_no_gregoriano", "start": "1302"},
    {"calendar": "Calendario de la Corona", "calendar_kind": "desconocido", "start": "312"},
], ids=["greg_sin_nombre", "greg_no_iso", "greg_mes_13", "ficticio_sin_nombre", "historico_llamado_greg",
        "desconocido_con_nombre"])
def test_t_coherencia_calendar_y_calendar_kind(datos):
    with pytest.raises(ValidationError):
        tv(precision="exacta", original_text="x", **datos)


def test_t_periodos_comparables():
    assert periodos_comparables(greg("1302", "1305"), greg("1304", "1308")) == "solapan"
    assert periodos_comparables(greg("1302", "1305"), greg("1310", "1312")) == "disjuntos"
    assert periodos_comparables(greg("1302", None, open_end=True), greg("1400", "1401")) == "solapan"
    assert periodos_comparables(greg("1302-02", "1302-03"), greg("1302-05", "1302-06")) == "disjuntos"
    # Fin desconocido, calendario distinto, sin tipo de calendario o aproximada: indeterminado.
    assert periodos_comparables(greg("1302", None), greg("1400", "1401")) == "indeterminado"
    ficticio = tv(precision="intervalo", calendar="Corona", calendar_kind="ficticio", start="1302", end="1305",
                  original_text="x")
    assert periodos_comparables(greg("1302", "1305"), ficticio) == "indeterminado"
    sin_tipo = tv(precision="intervalo", calendar="gregoriano", start="1302", end="1305", original_text="x")
    assert periodos_comparables(sin_tipo, greg("1400", "1401")) == "indeterminado"
    otro_sin_tipo = sin_tipo.model_copy(update={"start": "1400", "end": "1401"})
    assert periodos_comparables(sin_tipo, otro_sin_tipo) == "indeterminado"
    aprox = tv(precision="aproximada", calendar="gregoriano", calendar_kind="gregoriano", start="1302",
               original_text="hacia 1302")
    assert periodos_comparables(aprox, greg("1400", "1401")) == "indeterminado"
    assert periodos_comparables(None, greg("1400", "1401")) == "indeterminado"
    # Mismo calendario ficticio con años enteros: comparable sin conversión.
    otro = ficticio.model_copy(update={"start": "1310", "end": "1312"})
    assert periodos_comparables(ficticio, otro) == "disjuntos"


# =============================================================== orden de visibilidad
def test_v_orden_parcial_restriccion():
    assert comparar_restriccion(N.general, N.secreto) == "menor"
    assert comparar_restriccion(N.personaje, N.partida) == "mayor"
    assert comparar_restriccion(N.partida, N.director) == "menor"
    assert comparar_restriccion(N.grupo, N.director) == "incomparable"
    assert comparar_restriccion(N.referencia, N.campana) == "incomparable"
    assert comparar_restriccion(N.secreto, N.futuro) == "incomparable"
    for n in N:
        if n != N.denegado:
            assert comparar_restriccion(n, N.denegado) == "menor"
        if n not in (N.denegado, N.pendiente_clasificacion):
            assert comparar_restriccion(n, N.pendiente_clasificacion) == "menor"


def test_v_combinar_nunca_el_mas_permisivo():
    assert combinar_restrictivo(N.general, N.secreto) == N.secreto
    assert combinar_restrictivo(N.secreto, N.general) == N.secreto
    assert combinar_restrictivo(N.grupo, N.personaje, N.partida) == N.personaje
    assert combinar_restrictivo(N.grupo, N.director) == N.pendiente_clasificacion
    assert combinar_restrictivo(N.usuario, N.grupo) == N.pendiente_clasificacion
    assert combinar_restrictivo(N.general, None) == N.pendiente_clasificacion
    assert combinar_restrictivo(N.grupo, N.director, N.denegado) == N.denegado
    assert combinar_restrictivo(N.denegado, N.grupo, N.director) == N.denegado
    with pytest.raises(ValueError):
        combinar_restrictivo()
    # Propiedad: el resultado nunca es menos restrictivo que ninguna entrada.
    for a in N:
        for b in N:
            r = combinar_restrictivo(a, b)
            assert comparar_restriccion(r, a) in ("igual", "mayor")
            assert comparar_restriccion(r, b) in ("igual", "mayor")


# =============================================================== ámbitos y elementos
def test_ambito_ref():
    raiz = ambito_raiz(V)
    AmbitoRef(ambito_id=raiz, nivel="boveda")
    p = AmbitoRef(ambito_id=amb("p1"), nivel="partida", cadena=[raiz, amb("camp")])
    assert p.particular and p.vault_id == V
    assert not AmbitoRef(ambito_id=amb("mundo"), nivel="mundo", cadena=[raiz]).particular
    for malo in (
        {"ambito_id": raiz, "nivel": "boveda", "cadena": [amb("x")]},                       # bóveda con ancestros
        {"ambito_id": amb("p1"), "nivel": "partida"},                                       # sin cadena
        {"ambito_id": amb("p1"), "nivel": "partida", "cadena": [derive_id("amb", "otra-boveda", "raiz")]},
        {"ambito_id": derive_id("ent", V, "x"), "nivel": "boveda"},                         # prefijo ajeno
        {"ambito_id": amb("p1"), "nivel": "partida", "cadena": [amb("p1")]},                # se repite
    ):
        with pytest.raises(ValidationError):
            AmbitoRef.model_validate(malo)


def test_elemento_ref_subclaves():
    e = derive_id("ent", V, "x")
    ElementoRef(tipo="entidad", id=e)
    ElementoRef(tipo="alias", id=e, subclave=subclave_texto("El Cuervo"))
    ElementoRef(tipo="descripcion", id=e, subclave="secreto")
    assert subclave_texto("  el cuervo ") == subclave_texto("El Cuervo")
    for malo in ({"tipo": "alias", "id": e}, {"tipo": "alias", "id": e, "subclave": "El Cuervo"},
                 {"tipo": "descripcion", "id": e, "subclave": "muy_secreto"},
                 {"tipo": "entidad", "id": e, "subclave": subclave_texto("x")}):
        with pytest.raises(ValidationError):
            ElementoRef.model_validate(malo)


# =============================================================== ids, errores, versión
def test_ids_nuevos_y_deterministas():
    a = amb("p1")
    s4 = sesion_id(V, a, 4)
    assert prefijo_de(s4) == "ses" and vault_de(s4) == V
    assert s4 == sesion_id(V, a, 4) and s4 != sesion_id(V, a, 5) and s4 != sesion_id(V, amb("p2"), 4)
    assert sesion_id(V, a, 0) != sesion_id(V, a, 4)
    for malo in ((V, derive_id("amb", "otra-boveda", "p1"), 1), (V, derive_id("ent", V, "x"), 1), (V, a, -1), (V, a, True)):
        with pytest.raises(ValueError):
            sesion_id(*malo)
    for p in ("amb", "ses", "grp", "mem", "usr", "rev", "con", "rvc", "rvp"):
        assert prefijo_de(derive_id(p, V, "x")) == p and p in ID_PATTERN


def test_id_de_propuesta_por_identidad_logica():
    s = sesion_id(V, amb("p1"), 3)
    p = propuesta_revelacion_id(V, s, ["sha256:aa", "sha256:bb"], "grupo:x")
    assert p == propuesta_revelacion_id(V, s, ["sha256:bb", "sha256:aa", "sha256:aa"], "grupo:x")
    assert p != propuesta_revelacion_id(V, s, ["sha256:aa"], "grupo:x")
    assert p != propuesta_revelacion_id(V, s, ["sha256:aa", "sha256:bb"], "personaje:y")
    assert p != propuesta_revelacion_id(V, sesion_id(V, amb("p1"), 4), ["sha256:aa", "sha256:bb"], "grupo:x")
    assert p != propuesta_revelacion_id(V, None, ["sha256:aa", "sha256:bb"], "grupo:x")
    for malo in ((V, s, [], "g"), (V, s, ["a"], ""), (V, derive_id("ent", V, "x"), ["a"], "g")):
        with pytest.raises(ValueError):
            propuesta_revelacion_id(*malo)


def test_codigos_nuevos_con_mensaje():
    for c in ("AISLAMIENTO_AMBITO", "TIEMPO_SIN_EXPRESION_ORIGINAL", "TIEMPO_DE_INGESTA", "VISIBILIDAD_AMPLIADA",
              "EQUIVALENCIA_EXPUESTA", "REVELACION_INDEBIDA", "CLASIFICACION_INVALIDA"):
        assert MENSAJES_ES[CodigoError(c)]
    assert set(MENSAJES_ES) == set(CodigoError)


def test_version():
    assert CONTRACT_VERSION == "1.2.0" and VERSION_CLAVE_LOGICA == 2


def test_lote_1_1_0_se_carga_y_valida_en_1_2_0():
    """Compatibilidad: los ejemplos tal como eran en 1.1.0 (congelados) siguen siendo válidos."""
    leer = lambda n: json.loads((DATOS_1_1 / f"{n}.json").read_text(encoding="utf-8"))
    chunks = {}
    for n in ("source_chunk_texto", "source_chunk_ocr", "source_chunk_diagrama"):
        d = leer(n)
        assert d["schema_version"] == "1.1.0"
        c = SourceChunk.model_validate(d)
        chunks[c.chunk_id] = c
    for n in ("knowledge_batch_basico", "knowledge_batch_diagrama"):
        d = leer(n)
        assert d["schema_version"] == "1.1.0"
        assert validar_lote(cargar_lote(d), chunks) == []


# ------------------------------------------------- correcciones de la revisión independiente (A4, M1)
def _fecha(**k):
    from s9k_contrato.comun import tiempo_canonico as tc

    return tc(TemporalValue(**k))


def test_rev_a4_el_signo_del_anio_distingue():
    ac = _fecha(precision="anio", calendar="gregoriano", start="-44")
    assert ac != _fecha(precision="anio", calendar="gregoriano", start="44")
    assert ac == _fecha(precision="anio", calendar="gregoriano", start="-0044")
    fin = dict(precision="intervalo", calendar="gregoriano", start="-60")
    assert _fecha(**fin, end="-0044") != _fecha(**fin, end="0044")


def test_rev_a4_textos_que_el_recorte_fundia():
    n = normalizar_texto
    assert n("-5") != n("5") and n("B-") != n("B") and n("?") != n("...")
    assert n("—Hola, dijo.") == n("hola, dijo") and n("«Alameda».") == n("alameda")


def test_rev_a4_unidad_y_acotacion_del_numero():
    from s9k_contrato.comun import valor_canonico as vc

    def v(kind="numero", **k):
        return vc(TypedValue(kind=kind, original_text="x", **k))

    assert v(number=5, unit="km") != v(number=5, unit="leguas")
    assert v("cantidad", number=5, unit="mW") != v("cantidad", number=5, unit="MW")
    assert v("cantidad", number=5, unit="Leguas") == v("cantidad", number=5, unit="leguas")
    assert v(number=12, comparator="al_menos") != v(number=12)
    assert v(number=12, comparator="igual") == v(number=12)
    with pytest.raises(ValidationError):
        TypedValue(kind="texto", original_text="x", comparator="al_menos")


def test_rev_a4_hablantes_sin_resolver_distintos():
    from s9k_contrato.comun import atribucion_canonica as ac

    assert ac("personaje", None, None, "un guardia") != ac("personaje", None, None, "un mercader")
    assert ac("personaje", "ent:b:1", None, "el guardia") == ac("personaje", "ent:b:1", None)
    assert ac("personaje", None, None) == {"k": "personaje", "e": None, "st": None}


@pytest.mark.parametrize("a,b", [
    (dict(precision="anio", start="1204"), dict(precision="anio", start="1204", calendar_kind="desconocido")),
    (dict(precision="anio", calendar="gregoriano", start="1204"),
     dict(precision="anio", calendar="gregoriano", start="1204", calendar_kind="gregoriano")),
    (dict(precision="anio", start="1204"), dict(precision="anio", start="1204", granularity="anio")),
    (dict(precision="exacta", start="1204"), dict(precision="anio", start="1204")),
    (dict(precision="anio", start="0476"), dict(precision="anio", start="476")),
])
def test_rev_m1_fechas_equivalentes_misma_identidad(a, b):
    assert _fecha(**a) == _fecha(**b)


def test_rev_m1_no_se_funden_precisiones_distintas():
    dia = _fecha(precision="exacta", calendar="gregoriano", start="1204-04-12")
    assert dia != _fecha(precision="exacta", calendar="gregoriano", start="1204-04")
    assert _fecha(precision="aproximada", start="1204") != _fecha(precision="anio", start="1204")
    assert _fecha(precision="anio", start="1200", granularity="decada") != _fecha(precision="anio", start="1200")
    assert _fecha(precision="intervalo", start="1204", open_end=True) != _fecha(precision="intervalo", start="1204")


def test_rev_m1_ancla_implicita_y_exacta_sin_fecha_numerica():
    rel = dict(precision="relativa", relative_to_id="clm:boveda:" + "0" * 32, relation="antes")
    assert _fecha(**rel) == _fecha(**rel, relative_anchor="objeto")
    # una fecha exacta que no es solo un año sigue siendo exacta
    assert _fecha(precision="exacta", calendar="gregoriano", start="1204-04-12")["p"] == "exacta"
    assert _fecha(precision="exacta", start="tercer día de la siega")["p"] == "exacta"


def test_rev2_n5_unidades_y_signos():
    from s9k_contrato.comun import unidad_canonica as u

    for a, b in (("Año", "año"), ("Día", "día"), ("Mes", "mes"), ("m.", "m"), ("mm.", "mm"), ("Ha", "ha"), ("KM", "km")):
        assert u(a) == u(b), (a, b)
    for a, b in (("mW", "MW"), ("MHz", "mHz"), ("M", "m")):
        assert u(a) != u(b), (a, b)
    n = normalizar_texto
    assert n("\u22125") == n("\u20135") == n("-5") != n("5")
    assert n("fin-") == n("fin") and n("B-") != n("B")
    assert n("\u2014 5 hombres") == n("5 hombres")


def test_rev2_presente_de_sesion_exige_la_sesion():
    datos = dict(precision="relativa", relative_anchor="presente_sesion", relation="antes", original_text="hace cinco años")
    with pytest.raises(ValidationError, match="presente_sesion"):
        TemporalValue(**datos)
    TemporalValue(**datos, session_id="ses:boveda:" + "0" * 32, session_order=3)
