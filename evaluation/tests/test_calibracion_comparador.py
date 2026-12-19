"""Calibración del comparador con los ocho errores sembrados (PLAN_DE_PRUEBAS §5.2,
v1 §7 P1): hecho falso, hecho faltante, fusión incorrecta, relación invertida,
falta de evidencia, etiqueta en inglés, fuga entre bóvedas y duplicado.

Cada prueba parte del lote correcto, siembra UN error y exige que el comparador
lo detecte por la vía que corresponde (métrica y/o condición). El lote correcto
no debe producir ningún falso positivo. Textos sintéticos (tests/sintetico.py).
"""
from __future__ import annotations

import pytest
from s9k_contrato.conocimiento import KnowledgeBatch

from s9k_evaluacion import JuezRegistrado, comparar, indexar, validar_esquema
from s9k_evaluacion.juez import JuezNoIndependiente
from sintetico import TEXTO_A, TEXTO_B, Lote, gold_a, gold_b, lote_correcto, pos, sha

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
