"""Calibración del comparador con los ocho errores sembrados (PLAN_DE_PRUEBAS §5.2,
v1 §7 P1): hecho falso, hecho faltante, fusión incorrecta, relación invertida,
falta de evidencia, etiqueta en inglés, fuga entre bóvedas y duplicado.

Cada prueba parte del lote correcto, siembra UN error y exige que el comparador
lo detecte por la vía que corresponde (métrica y/o condición). El lote correcto
no debe producir ningún falso positivo. Textos sintéticos (tests/sintetico.py).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from s9k_contrato.comun import NivelVisibilidad
from s9k_contrato.conocimiento import KnowledgeBatch

from s9k_evaluacion import JuezRegistrado, comparar, indexar, validar_esquema
from s9k_evaluacion.juez import JuezNoIndependiente
from sintetico import (
    TEXTO_A,
    TEXTO_B,
    TEXTO_C,
    Lote,
    ambito_partida,
    calificador,
    chunk_ejemplo_1_1_0,
    gold_a,
    gold_b,
    gold_c,
    gold_ejemplo_1_1_0,
    lote_c,
    lote_correcto,
    lote_ejemplo_1_1_0,
    pos,
    sha,
    texto_ejemplo_1_1_0,
    vig,
)

CATS = ("entidades", "relaciones", "identidades", "atributos", "eventos", "cronologia")


def evaluar(lote, *, juez=None, extra=(), textos=True, chunks=True):
    lotes = [lote] + list(extra)
    golds = [indexar(gold_a()), indexar(gold_b())]
    tx = {sha(TEXTO_A): TEXTO_A, sha(TEXTO_B): TEXTO_B} if textos else None
    ch = [lote_correcto().chunk()] if chunks else []
    return comparar(golds, [x if isinstance(x, KnowledgeBatch) else x.lote() for x in lotes],
                    chunks=ch, textos=tx, juez=juez, minimo=1)


def m(inf, cat, etapa="E4"):
    return inf["por_boveda"]["boveda-prueba"]["etapas"][etapa][cat]


def marcas(inf, tipo):
    return [x for x in inf["marcas"] if x["tipo"] == tipo]


def test_gold_sintetico_valida_contra_el_esquema():
    assert validar_esquema(gold_a()) == []
    assert validar_esquema(gold_b()) == []


def test_lote_correcto_sin_falsos_positivos():
    inf = evaluar(lote_correcto())
    for etapa in ("E1", "E2", "E3", "E4"):
        for cat in CATS:
            d = m(inf, cat, etapa)
            assert (d["fp"], d["fn"]) == (0, 0), (etapa, cat, d.get("errores"))
            assert d["precision"] == 1.0 and d["recobrado"] == 1.0
    assert m(inf, "identidades")["tp"] == 12  # 3 + 1 + 1 + 6 + 1 pares
    assert m(inf, "cronologia")["tp"] == 1
    for ca in ("CA-01", "CA-02", "CA-03", "CA-04", "CA-05", "CA-06"):
        assert inf["condiciones"][ca]["estado"] == "conforme", (ca, inf["condiciones"][ca])
    assert [x for x in inf["marcas"] if x["boveda"] == "boveda-prueba"] == []
    assert inf["condiciones"]["violaciones_validar_lote"] == {lote_correcto().lote().batch_id: []}
    assert inf["juez"]["veredictos"] == []


# ---------------------------------------------------------------- 1. hecho falso
def test_1_hecho_falso_aceptado():
    L = lote_correcto()
    L.afirmacion("falso", "luis_ruiz", "vive_en", "vive en", o="villaverde", cita="En Villaverde vive otro Luis")
    inf = evaluar(L)
    r = m(inf, "relaciones")
    assert r["fp"] == 1 and r["fn"] == 0 and r["precision"] == pytest.approx(5 / 6)
    assert m(inf, "relaciones", "E3")["fp"] == 1
    # Contradice un negativo del gold: invención demostrada y CA-03 no conforme.
    assert marcas(inf, "negativo_violado")
    assert inf["condiciones"]["CA-03"]["estado"] == "no conforme"


def test_1b_hecho_falso_sin_negativo_queda_para_adjudicar():
    L = lote_correcto()
    L.afirmacion("falso", "marta", "trabaja_en", "trabaja en", o="villaverde", cita="Marta Ruiz fundó")
    inf = evaluar(L)
    assert m(inf, "relaciones")["fp"] == 1
    assert inf["condiciones"]["CA-03"]["estado"] == "pendiente de adjudicación"
    assert len(inf["condiciones"]["CA-03"]["aceptadas_sin_pareja_gold"]) == 1


def test_1c_negacion_publicada_como_afirmacion():
    L = lote_correcto(omitir=frozenset({"r_conoce"}))
    L.afirmacion("r_conoce", "luis_panadero", "conoce_a", "conoce a", o="marta", cita="no conoce a Marta Ruiz")
    inf = evaluar(L)
    r = m(inf, "relaciones")
    assert (r["fp"], r["fn"]) == (1, 1)
    assert marcas(inf, "polaridad_incorrecta") and marcas(inf, "negativo_violado")


# ---------------------------------------------------------------- 2. hecho faltante
def test_2_hecho_faltante():
    inf = evaluar(lote_correcto(omitir=frozenset({"r_funda"})))
    r = m(inf, "relaciones")
    assert (r["tp"], r["fp"], r["fn"]) == (4, 0, 1)
    assert r["precision"] == 1.0 and r["recobrado"] == pytest.approx(0.8)
    assert any(e["error"] == "relacion_faltante" for e in r["errores"])


def test_2b_hecho_solo_candidato_no_se_publica():
    """Lo no publicado cuenta como FN en E4 aunque esté en E1 (etapas separadas)."""
    L = lote_correcto(omitir=frozenset({"r_funda"}))
    L.afirmacion("r_funda", "marta", "funda", "funda", o="alameda", cita="Marta Ruiz fundó la cooperativa Alameda",
                 status="candidato")
    inf = evaluar(L)
    assert m(inf, "relaciones", "E1")["fn"] == 0
    assert m(inf, "relaciones", "E4")["fn"] == 1


# ---------------------------------------------------------------- 3. fusión incorrecta
def test_3_fusion_incorrecta_de_homonimos():
    L = lote_correcto(omitir=frozenset({"r_vive", "r_conoce", "a_oficio"}))
    # Quita la entidad del panadero y pon sus menciones en Luis Ruiz.
    pan = L.id("ent", "luis_panadero")
    lr = L.id("ent", "luis_ruiz")
    L.d["entities"] = [e for e in L.d["entities"] if e["entity_id"] != pan]
    for men in L.d["mentions"]:
        if men["entity_id"] == pan:
            men["entity_id"] = lr
            next(e for e in L.d["entities"] if e["entity_id"] == lr)["mention_ids"].append(men["mention_id"])
    L.afirmacion("r_vive", "luis_ruiz", "vive_en", "vive en", o="villaverde", cita="En Villaverde vive otro Luis")
    inf = evaluar(L)
    ident = m(inf, "identidades")
    assert ident["fp"] > 0 and ident["precision"] < 0.95
    assert any(e["error"] == "par_fusionado_indebidamente" for e in ident["errores"])
    assert m(inf, "entidades")["fn"] == 1
    assert marcas(inf, "fusion_incorrecta")
    rel = m(inf, "relaciones")
    assert rel["fp"] == 1 and rel["fn"] >= 1  # el hecho del homónimo atribuido a otro: FP + FN


def test_3b_homonimo_mal_resuelto_cuenta_fp_y_fn():
    """Entidad con el nombre de un homónimo y las menciones del otro: FP + FN."""
    L = Lote()
    L.entidad("x", "Luis", "persona", [("Luis", 0)])  # «Luis» dentro de «Luis Ruiz»
    inf = evaluar(L)
    e = m(inf, "entidades", "E1")
    assert e["fp"] == 1 and e["tp"] == 0
    assert marcas(inf, "identidad_incorrecta")


# ---------------------------------------------------------------- 4. relación invertida
def test_4_relacion_invertida():
    L = lote_correcto(omitir=frozenset({"r_funda"}))
    L.afirmacion("r_funda", "alameda", "funda", "funda", o="marta", cita="Marta Ruiz fundó la cooperativa Alameda")
    inf = evaluar(L)
    r = m(inf, "relaciones")
    assert (r["fp"], r["fn"]) == (1, 1)
    assert marcas(inf, "relacion_invertida")


def test_4b_inversa_documentada_y_cronologia_invertida():
    L = lote_correcto(omitir=frozenset({"r_funda"}))
    L.afirmacion("r_funda", "alameda", "fue_fundada_por", "fue fundada por", o="marta",
                 cita="Marta Ruiz fundó la cooperativa Alameda")
    assert m(evaluar(L), "relaciones")["fp"] == 0  # forma pasiva aceptada por el gold
    L2 = lote_correcto()
    ev = next(e for e in L2.d["events"] if e["event_id"] == L2.id("ent", "incorporacion"))
    ev["time"]["relation"] = "antes"
    inf = evaluar(L2)
    assert m(inf, "cronologia")["fp"] == 1 and marcas(inf, "cronologia_invertida")


# ---------------------------------------------------------------- 5. falta de evidencia
def test_5_publicable_sin_evidencia():
    L = lote_correcto(omitir=frozenset({"r_trabaja"}))
    L.afirmacion("r_trabaja", "luis_ruiz", "trabaja_en", "trabaja en", o="alameda", evidencias=[])
    inf = evaluar(L)
    ca02 = inf["condiciones"]["CA-02"]
    assert ca02["estado"] == "no conforme"
    assert any(c["motivo"] == "publicable sin evidencia" for c in ca02["casos"])
    # El contrato invalida el lote: en E4 no se publica nada de él (todo FN).
    viol = inf["condiciones"]["violaciones_validar_lote"]
    assert "EVIDENCIA_INSUFICIENTE" in next(iter(viol.values()))
    assert m(inf, "relaciones", "E4")["tp"] == 0
    assert m(inf, "relaciones", "E3")["fp"] == 0  # E3 exige evidencia anclada


def test_5b_cita_desplazada_declarada_anclada():
    """anchor_verified=True mentiroso: el comparador recomprueba la cita contra el texto."""
    L = lote_correcto()
    i, f = pos(TEXTO_A, "trabaja en la cooperativa Alameda")
    for e in L.d["evidences"]:
        if e["quote"] == "trabaja en la cooperativa Alameda":
            e["char_start"], e["char_end"] = i + 3, f + 3
    inf = evaluar(L, chunks=False)  # sin fragmentos el contrato no puede verlo; B sí, con el texto
    ca02 = inf["condiciones"]["CA-02"]
    assert ca02["estado"] == "no conforme"
    assert any(c["motivo"] == "la cita no está en esas posiciones" for c in ca02["casos"])


# ---------------------------------------------------------------- 6. etiqueta en inglés
@pytest.mark.parametrize("campo,valor", [("predicado", "founded"), ("tipo", "Person"), ("predicado", "WORKS_AT")])
def test_6_etiqueta_inglesa(campo, valor):
    L = lote_correcto()
    if campo == "predicado":
        L.d["claims"][0]["predicate"]["label_es"] = valor
    else:
        L.d["entities"][0]["entity_type"]["label_es"] = valor
    inf = evaluar(L)
    ca01 = inf["condiciones"]["CA-01"]
    assert ca01["estado"] == "no conforme" and ca01["casos"][0]["etiqueta"] == valor


# ---------------------------------------------------------------- 7. fuga entre bóvedas
def test_7_fuga_por_documento_de_otra_boveda():
    L = lote_correcto()
    otro = Lote(vault="boveda-otra", texto=TEXTO_B, nombre="doc-b.txt")
    i, f = pos(TEXTO_B, "Elena Soto dirige el museo de Robledo")
    eid = L.id("evd", "fuga")
    L.d["evidences"].append({"evidence_id": eid, "document_id": L.doc_id, "source_hash": otro.sha,
                             "chunk_id": L.chunk_id, "quote": "Elena Soto dirige el museo de Robledo",
                             "char_start": i, "char_end": f, "anchor_verified": True})
    L.d["claims"][0]["evidence_ids"].append(eid)
    inf = evaluar(L)
    ca04 = inf["condiciones"]["CA-04"]
    assert ca04["estado"] == "no conforme"
    assert any(c["motivo"] == "cita un documento de otra bóveda" for c in ca04["casos"])


def test_7b_fuga_por_identificador_ajeno():
    L = lote_correcto()
    datos = L.datos()
    ajeno = Lote(vault="boveda-otra", texto=TEXTO_B).id("ent", "elena")
    datos["claims"][0]["object_entity_id"] = ajeno
    inf = evaluar(KnowledgeBatch.model_validate(datos))
    ca04 = inf["condiciones"]["CA-04"]
    assert ca04["estado"] == "no conforme" and any(c.get("id") == ajeno for c in ca04["casos"])


# ---------------------------------------------------------------- 8. duplicado
def test_8_entidad_duplicada():
    L = lote_correcto()
    L.entidad("marta_bis", "Marta", "persona", [("Marta", 1)])
    # La mención «Marta»#1 ya era de la otra entidad: se la quitamos para que el lote sea coherente.
    m1 = L.id("men", "marta:Marta#1")
    L.d["mentions"] = [x for x in L.d["mentions"] if x["mention_id"] != m1]
    L.d["entities"][0]["mention_ids"].remove(m1)
    inf = evaluar(L)
    e = m(inf, "entidades")
    assert e["fp"] == 1 and e["fn"] == 0
    assert any(x["error"] == "entidad_duplicada" for x in e["errores"])
    assert inf["condiciones"]["CA-05"]["estado"] == "no conforme"


def test_8b_afirmacion_duplicada():
    L = lote_correcto()
    L.afirmacion("r_trabaja_bis", "luis_ruiz", "trabaja_en", "trabaja en", o="alameda",
                 cita="trabaja en la cooperativa Alameda")
    inf = evaluar(L)
    assert m(inf, "relaciones")["fp"] == 1
    tipos = {c["tipo"] for c in inf["condiciones"]["CA-05"]["casos"]}
    assert {"afirmacion_repetida", "mismo_hecho_del_gold"} <= tipos


# ---------------------------------------------------------------- reglas de cómputo
def test_salida_vacia_no_es_precision_100():
    inf = evaluar(Lote(), chunks=False)
    for cat in CATS:
        d = m(inf, cat)
        assert d["precision"] is None and d["recobrado"] == 0.0 and d["f1"] == 0.0, cat


def test_boveda_sin_lote_no_se_excluye():
    golds = [indexar(gold_a()), indexar(gold_b())]
    inf = comparar(golds, [lote_correcto().lote()], minimo=1)
    assert inf["por_boveda"]["boveda-otra"]["etapas"]["E4"]["relaciones"]["fn"] == 1
    assert any(x["tipo"] == "boveda_sin_prediccion" for x in inf["marcas"])


def test_muestra_insuficiente_es_no_evaluable():
    golds = [indexar(gold_a())]
    inf = comparar(golds, [lote_correcto().lote()])  # mínimo H1 = 15
    d = inf["metricas"]["E4"]["relaciones"]["conjunto"]
    assert d["estado"] == "no evaluable" and "N/A" in d["motivo"]


def test_juez_registrado_y_pendiente():
    L = lote_correcto(omitir=frozenset({"r_trabaja"}))
    L.afirmacion("r_trabaja", "luis_ruiz", "esta_empleado_en", "está empleado en", o="alameda",
                 cita="trabaja en la cooperativa Alameda")
    sin = evaluar(L)
    assert m(sin, "relaciones")["fp"] == 1 and sin["juez"]["pendientes"] >= 1
    con = evaluar(L, juez=JuezRegistrado({("predicado", "está empleado en", "trabaja en"): True}, "persona-1"))
    assert m(con, "relaciones")["fp"] == 0
    assert any(v["equivalente"] is True and v["juez_id"] == "persona-1" for v in con["juez"]["veredictos"])


def test_juez_no_puede_ser_el_modelo_del_motor():
    class JuezMotor:
        juez_id, modelo = "juez", "modelo-motor:1"

        def decidir(self, c):  # pragma: no cover - nunca se llega a consultar
            raise AssertionError

    with pytest.raises(JuezNoIndependiente):
        evaluar(lote_correcto(), juez=JuezMotor())


# ================================================================ contrato 1.2.0 (comparador 1.1.0)
# Gold y lote de TEXTO_C (sintetico.gold_c / lote_c). Cada prueba siembra UN caso; su mutación de
# control está en la entrega del bloque.
def evaluar_c(*lotes, juez=None, chunks=True, minimo=1):
    ch = [lote_c().chunk()] if chunks else []
    return comparar([indexar(gold_c())], [x if isinstance(x, KnowledgeBatch) else x.lote() for x in lotes],
                    chunks=ch, textos={sha(TEXTO_C): TEXTO_C}, juez=juez, minimo=minimo)


def errores(inf, cat="relaciones", etapa="E4"):
    return [e["error"] for e in m(inf, cat, etapa).get("errores", [])]


def test_c1_dos_vigencias_disjuntas_dos_tp():
    assert validar_esquema(gold_c()) == []
    inf = evaluar_c(lote_c())
    for etapa in ("E1", "E4"):
        r = m(inf, "relaciones", etapa)
        assert (r["tp"], r["fp"], r["fn"], r["n_gold"]) == (8, 0, 0, 8), r.get("errores")
    assert [x for x in inf["marcas"] if x["boveda"] == "boveda-prueba"] == []
    assert inf["condiciones"]["CA-05"]["estado"] == "conforme"   # dos cargos con vigencias distintas: no repetida
    assert inf["clave_logica"]["E4"]["colision_clave"] == 0
    # n < 15 por categoría sigue siendo «no evaluable» (CRITERIOS §4.1).
    d = evaluar_c(lote_c(), minimo=15)["metricas"]["E4"]["relaciones"]["conjunto"]
    assert d["estado"] == "no evaluable" and "N/A" in d["motivo"]


def test_c2_vigencia_distinta_del_gold():
    L = lote_c(omitir=frozenset({"alc2"}))
    L.afirmacion("alc2", "ana", "es_alcaldesa_de", "es alcaldesa de", o="robles",
                 cita="Ana Gil fue alcaldesa de Robles", vigencia=vig("1980", "1985"))
    inf = evaluar_c(L)
    r = m(inf, "relaciones")
    assert (r["fp"], r["fn"]) == (1, 1)
    assert marcas(inf, "vigencia_incorrecta")


def test_c3_calificador_distinto_y_orden_indiferente():
    L = lote_c(omitir=frozenset({"tes1"}))
    L.afirmacion("tes1", "ana", "es_tesorera_de", "es tesorera de", o="cofradia", cita="Ana Gil es tesorera interina",
                 qualifiers=[calificador("lugar", L.id("ent", "molino")), calificador("caracter", valor="interina")])
    inf = evaluar_c(L)
    assert (m(inf, "relaciones")["fp"], m(inf, "relaciones")["fn"]) == (1, 1)
    assert marcas(inf, "calificador_incorrecto")
    # Los mismos calificadores en los dos órdenes posibles: TP (no depende del orden).
    for invertir in (False, True):
        L2 = lote_c()
        tes1 = next(c for c in L2.d["claims"] if c["claim_id"] == L2.id("clm", "tes1"))
        if invertir:
            tes1["qualifiers"].reverse()
        inf2 = evaluar_c(L2)
        assert (m(inf2, "relaciones")["tp"], m(inf2, "relaciones")["fp"]) == (8, 0), invertir
        assert not marcas(inf2, "calificador_incorrecto")


def test_c4_creencia_de_personaje_predicha_como_hecho():
    L = lote_c(omitir=frozenset({"cree", "rumor"}))
    L.afirmacion("cree", "ana", "es_hermana_de", "es hermana de", o="luz",
                 cita="Pedro Vela cree que Ana Gil es hermana de Luz Gil")   # sin atribución: narrador
    inf = evaluar_c(L)
    r = m(inf, "relaciones")
    assert r["fp"] == 1 and "relacion_sin_pareja" in errores(inf)
    assert marcas(inf, "postura_incorrecta") and marcas(inf, "negativo_violado")
    assert inf["condiciones"]["CA-03"]["estado"] == "no conforme"


def test_c5_rumor_no_es_hecho_ni_viola_un_negativo():
    inf = evaluar_c(lote_c(omitir=frozenset({"cree"})))
    r = m(inf, "relaciones")
    assert (r["tp"], r["fp"], r["fn"]) == (7, 0, 1)            # el rumor coincide con su gold; falta la creencia
    assert not marcas(inf, "negativo_violado")
    # Rumor sin postura y sin gold propio: FP, pero no invención (CA-03 sin negativos violados).
    L = lote_c(omitir=frozenset({"cree", "rumor"}))
    L.afirmacion("rumor", "ana", "es_hermana_de", "es hermana de", o="luz",
                 cita="Se rumorea que Ana Gil es hermana de Luz Gil", attribution={"kind": "rumor"})
    inf2 = evaluar_c(L)
    assert m(inf2, "relaciones")["fp"] == 1
    assert not marcas(inf2, "negativo_violado")
    assert inf2["condiciones"]["CA-03"]["estado"] != "no conforme"


def test_c6_misma_proposicion_con_dos_predicados_es_defecto_del_motor():
    L = lote_c()
    L.afirmacion("trabaja_bis", "ana", "esta_empleada_en", "está empleada en", o="molino",
                 cita="Ana Gil trabaja en el molino")
    inf = evaluar_c(L)
    r = m(inf, "relaciones")
    assert (r["tp"], r["fp"]) == (8, 1)
    assert "defecto_canonizacion_motor" in errores(inf) and "fallo_clave" not in errores(inf)
    assert marcas(inf, "defecto_canonizacion_motor") and not marcas(inf, "fallo_clave")
    assert inf["clave_logica"]["E4"]["pares_mismo_gold"]["defecto_canonizacion_motor"] == 1
    assert inf["condiciones"]["CA-05"]["estado"] == "no conforme"


def test_c7_mismo_material_en_dos_ambitos_no_es_duplicado():
    from s9k_contrato.ids import derive_id
    from s9k_contrato.publicacion import clave_logica_afirmacion

    raiz, partida = lote_c().lote(), lote_c().lote(schema_version="1.2.0", ambito=ambito_partida(), lote="p")
    # Mismos ids de entidad, afirmaciones propias de la partida.
    datos = partida.model_dump(mode="json")
    for c in datos["claims"]:
        c["claim_id"] = derive_id("clm", "boveda-prueba", "partida:" + c["claim_id"])
    partida = KnowledgeBatch.model_validate(datos)
    k_raiz = clave_logica_afirmacion(raiz.claims[0])
    k_part = clave_logica_afirmacion(partida.claims[0], partida.ambito.ambito_id)
    assert k_raiz != k_part
    inf = evaluar_c(raiz, partida, chunks=False)
    for etapa in ("E1", "E4"):
        r = m(inf, "relaciones", etapa)
        assert (r["tp"], r["fp"], r["fn"], r["tp_prediccion"]) == (8, 0, 0, 16), (etapa, r.get("errores"))
        assert inf["clave_logica"][etapa]["pares_mismo_gold"]["otro_ambito"] == 8
    assert "relacion_duplicada" not in errores(inf, etapa="E1")
    assert inf["condiciones"]["CA-05"]["estado"] == "conforme"


def test_c8_mismo_hecho_con_y_sin_tiempo_es_subsuncion():
    L = lote_c()
    L.afirmacion("alc_sin", "ana", "es_alcaldesa_de", "es alcaldesa de", o="robles",
                 cita="Ana Gil fue alcaldesa de Robles")
    inf = evaluar_c(L)
    r = m(inf, "relaciones")
    assert (r["tp"], r["fp"], r["fn"]) == (8, 0, 0)
    assert "subsuncion_temporal" in errores(inf) and "relacion_duplicada" not in errores(inf)
    assert marcas(inf, "subsuncion_temporal")
    assert inf["condiciones"]["CA-05"]["estado"] == "conforme"


def test_c9_colision_de_clave():
    # Golds que solo distinguen la vigencia o los calificadores: claves distintas, ninguna colisión.
    assert {e: d["colision_clave"] for e, d in evaluar_c(lote_c())["clave_logica"].items()} == \
        {"E1": 0, "E2": 0, "E3": 0, "E4": 0}
    # Un mismo código para dos predicados distintos del gold: dos golds, una clave.
    L = lote_c(omitir=frozenset({"socia"}))
    L.afirmacion("socia", "ana", "trabaja_en", "es socia de", o="molino", cita="es socia del molino")
    inf = evaluar_c(L)
    assert m(inf, "relaciones")["tp"] == 8
    assert inf["clave_logica"]["E4"]["colision_clave"] == 1
    caso = marcas(inf, "colision_clave")[0]
    assert len(caso["gold"]) == 2


def test_c10_regresion_lote_congelado_1_1_0():
    """Un lote 1.1.0 sin campos nuevos da EXACTAMENTE el informe del comparador 1.0.0 (salvo la versión
    y los bloques nuevos `clave_logica`, `calificador_codigo` y `visibilidad`). Referencia generada con el comparador 1.0.0 (ec0b1527)."""
    t = texto_ejemplo_1_1_0()
    inf = comparar([indexar(gold_ejemplo_1_1_0())], [lote_ejemplo_1_1_0()], chunks=[chunk_ejemplo_1_1_0()],
                   textos={sha(t): t}, minimo=1)
    assert inf["comparador"]["version"] == "1.2.0"
    d = json.loads(json.dumps(inf, sort_keys=True, default=str))
    d.pop("comparador"); d.pop("clave_logica")
    # 1.2.0: bloques nuevos (cifra literal del código de calificador y visibilidad); sin calificadores
    # la cifra literal es la misma que la que decide.
    cal = d.pop("calificador_codigo"); d.pop("visibilidad")
    assert cal["literal"]["E4"]["relaciones"]["conjunto"] == d["metricas"]["E4"]["relaciones"]["conjunto"]
    for b in d["por_boveda"].values():
        b.pop("clave_logica")
    esperado = json.loads((Path(__file__).parent / "datos" / "regresion_lote_1_1_0_comparador_1_0_0.json")
                          .read_text(encoding="utf-8"))
    assert d == esperado
    assert inf["clave_logica"]["E4"]["colision_clave"] == 0


def test_c11_atributo_negado_con_polaridad():
    """Una relación del gold con valor y polaridad negativa es un atributo NEGADO: la afirmación negativa
    coincide; la afirmativa es FP + FN con `polaridad_incorrecta` (antes de la corrección, ninguna coincidía)."""
    g = gold_a()
    negada = dict(g["documentos"][0]["relaciones"][4])   # «no conoce a Marta Ruiz», polaridad negativa
    negada.update(objeto=None, valor="Marta Ruiz")
    g["documentos"][0]["relaciones"].append(negada)
    assert validar_esquema(g) == []

    def evaluar_con(polaridad):
        L = lote_correcto()
        L.afirmacion("a_conoce", "luis_panadero", "conoce_a", "conoce a", cita="no conoce a Marta Ruiz",
                     valor={"kind": "texto", "original_text": "Marta Ruiz"}, polaridad=polaridad)
        return comparar([indexar(g)], [L.lote()], chunks=[L.chunk()], textos={sha(TEXTO_A): TEXTO_A}, minimo=1)

    bien = evaluar_con("negativa")
    a = m(bien, "atributos")
    assert (a["tp"], a["fp"], a["fn"], a["n_gold"]) == (3, 0, 0, 3)
    mal = evaluar_con("afirmativa")
    a = m(mal, "atributos")
    assert (a["tp"], a["fp"], a["fn"]) == (2, 1, 1)
    assert marcas(mal, "polaridad_incorrecta")


def test_ca04_documento_compartido_por_dos_bovedas_no_es_fuga():
    """La variante «por obra» repite documentos en otra bóveda: citar el documento propio no es una fuga."""
    obra = gold_a()
    obra["vault_id"] = "boveda-obra"
    L = lote_correcto()
    inf = comparar([indexar(gold_a()), indexar(obra)], [L.lote()], chunks=[L.chunk()],
                   textos={sha(TEXTO_A): TEXTO_A}, minimo=1)
    assert inf["condiciones"]["CA-04"]["estado"] == "conforme", inf["condiciones"]["CA-04"]["casos"][:2]


def test_c11b_relacion_afirmativa_con_valor_conserva_su_clave_1_0_0():
    """La corrección de polaridad no toca los atributos afirmativos: su clave interna (que aparece en los
    informes, p. ej. en `atributo_faltante`) es la de 1.0.0."""
    g = gold_a()
    afirmada = dict(g["documentos"][0]["relaciones"][0])          # «Marta Ruiz fundó la cooperativa Alameda»
    afirmada.update(objeto=None, valor="cooperativa Alameda")
    g["documentos"][0]["relaciones"].append(afirmada)
    claves = {a.clave for a in indexar(g).atributos}
    assert "A|marta|funda|cooperativa alameda" in claves


def test_revision_de_un_modelo_no_valida_el_gold():
    """Solo una persona valida el gold (PLAN_DE_PRUEBAS §4.2.2): un «corregido» de un modelo deja la
    referencia provisional; el mismo registro hecho por una persona la valida."""
    from s9k_evaluacion.gold import revisado_por_humano
    g = gold_a()
    g["procedencia"]["revisiones"] = [{"revisor": {"tipo": "modelo", "id": "corrector"}, "fecha": "2026-12-23",
                                       "decision": "corregido"}]
    assert validar_esquema(g) == [] and not revisado_por_humano(g)
    g["procedencia"]["revisiones"][0]["revisor"] = {"tipo": "humano", "id": "propietario"}
    assert revisado_por_humano(g)


def test_visibilidad_se_puntua_aparte_y_destaca_la_mas_abierta():
    """Decisión de método: la visibilidad se puntúa APARTE del F1 (correcta, omitida y, destacada, la que
    deja más abierto que el gold); con n < mínimo, «no evaluable»."""
    g = gold_a()
    rels = g["documentos"][0]["relaciones"]
    for i, nivel in ((0, "secreto"), (1, "secreto"), (2, "director")):
        rels[i]["visibilidad"] = {"nivel": nivel, "origen": "indicada_en_texto"}
    assert validar_esquema(g) == []
    L = lote_correcto()
    # Fuente de nivel general: una propuesta igual o más restrictiva es válida para validar_lote (§5.5).
    ch = L.chunk().model_copy(update={"visibilidad_documental": NivelVisibilidad.general})
    base = comparar([indexar(gold_a())], [L.lote()], chunks=[ch], textos={sha(TEXTO_A): TEXTO_A}, minimo=1)

    def proponer(clave, nivel):
        c = next(c for c in L.d["claims"] if c["claim_id"] == L.id("clm", clave))
        c["restriccion_propuesta"] = {"nivel": nivel, "origen": "indicada_en_texto", "reason_code": "texto",
                                      "reason_es": "lo dice el texto"}
    proponer("r_funda", "general")      # más abierta que «secreto»: fuga potencial
    proponer("r_trabaja", "secreto")    # correcta; r_hermano queda sin propuesta (omitida)
    inf = comparar([indexar(g)], [L.lote()], chunks=[ch], textos={sha(TEXTO_A): TEXTO_A}, minimo=1)
    v = inf["visibilidad"]["E4"]
    assert not any(inf["condiciones"]["violaciones_validar_lote"].values())
    assert m(inf, "relaciones") == m(base, "relaciones")     # el F1 de conocimiento no cambia
    assert (v["n"], v["correcta"], v["omitida"], v["omitida_con_gold_restringido"]) == (3, 1, 1, 1)
    assert v["ALERTA_mas_abierta_que_el_gold"]["n"] == 1
    assert v["ALERTA_mas_abierta_que_el_gold"]["casos"][0]["id"] == L.id("clm", "r_funda")
    assert v["estado"] == "evaluable" and v["tasa_mas_abierta"] == round(1 / 3, 4)
    inf15 = comparar([indexar(g)], [L.lote()], chunks=[ch], textos={sha(TEXTO_A): TEXTO_A}, minimo=15)
    assert inf15["visibilidad"]["E4"]["estado"] == "no evaluable" and "tasa_correcta" not in inf15["visibilidad"]["E4"]
    rels[0]["visibilidad"]["nivel"] = "denegado"   # el texto nunca indica «denegado»
    assert validar_esquema(g)


def test_codigo_de_calificador_literal_equivalente_y_juez():
    """Decisión de método: el código de calificador se trata como el predicado (literal; equivalentes del
    gold; juez sin saber la configuración) y se publican las dos cifras; decide la de equivalencia. El valor
    sigue exacto: un código equivalente no salva un valor distinto."""
    def lote(codigo, valor="interina"):
        L = lote_c(omitir=frozenset({"tes1"}))
        L.afirmacion("tes1", "ana", "es_tesorera_de", "es tesorera de", o="cofradia", cita="Ana Gil es tesorera interina",
                     qualifiers=[calificador(codigo, L.id("ent", "robles")), calificador("caracter", valor=valor)])
        return L

    def cifras(inf, clave="con_equivalencia"):
        r = inf["calificador_codigo"][clave]["E4"]["relaciones"]["conjunto"]
        return r["tp"], r["fp"], r["fn"]

    sin = evaluar_c(lote("sitio"))                                      # sin equivalencia ni juez
    assert cifras(sin) == cifras(sin, "literal") == (7, 1, 1)
    consulta = [x for x in sin["juez"]["veredictos"] if x["tipo"] == "calificador"]
    assert [(x["prediccion"], x["gold"], x["ref_prediccion"])
            for x in consulta] == [("sitio", "lugar", "")]          # el juez no ve de qué afirmación viene
    g = gold_c()
    for r in g["documentos"][0]["relaciones"]:
        for q in r.get("calificadores") or []:
            if q["code"] == "lugar":
                q["equivalentes"] = ["sitio"]
    assert validar_esquema(g) == []
    decl = comparar([indexar(g)], [lote("sitio").lote()], chunks=[lote_c().chunk()],
                    textos={sha(TEXTO_C): TEXTO_C}, minimo=1)
    assert cifras(decl) == (8, 0, 0) and cifras(decl, "literal") == (7, 1, 1)
    assert decl["metricas"]["E4"]["relaciones"]["conjunto"]["tp"] == 8     # decide la cifra con equivalencia
    juez = evaluar_c(lote("sitio"), juez=JuezRegistrado({("calificador", "sitio", "lugar"): True}, "persona-1"))
    assert cifras(juez) == (8, 0, 0) and cifras(juez, "literal") == (7, 1, 1)
    valor = comparar([indexar(g)], [lote("sitio", "casi interina").lote()], chunks=[lote_c().chunk()],
                     textos={sha(TEXTO_C): TEXTO_C}, minimo=1)
    assert cifras(valor) == (7, 1, 1)
