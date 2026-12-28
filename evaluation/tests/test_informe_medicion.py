"""Informe de medición de una selección (parte B): cobertura del gold, identificadores de fragmento,
información descartada, pérdidas por anclaje y salida fuera del repositorio. Textos sintéticos."""
from __future__ import annotations

from pathlib import Path

import copy
import json
import pytest
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import derive_id

from s9k_evaluacion.informe_medicion import AVISO_H1, PROVISIONAL, main, medir
from sintetico import TEXTO_A, TEXTO_B, Lote, gold_a, gold_b, lote_correcto, sha


def _gold_dir(tmp_path: Path) -> list[Path]:
    rutas = []
    for g in (gold_a(), gold_b()):
        r = tmp_path / f"{g['vault_id']}.gold.json"
        r.write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
        rutas.append(r)
    return rutas


def _chunk(L: Lote, inicio: int, fin: int, chunk_id: str | None = None, texto: str | None = None,
           vault: str | None = None) -> SourceChunk:
    d = L.chunk().model_dump(mode="json")
    texto = texto if texto is not None else L.texto
    d.update(chunk_id=chunk_id or L.chunk_id, char_start=inicio, char_end=fin, text=texto[inicio:fin],
             offset_map=[{"chunk_start": 0, "chunk_end": fin - inicio}])
    if vault is not None:
        d.update(vault_id=vault, document_id=derive_id("doc", vault, "doc-b.txt"), source_hash="sha256:" + sha(texto))
    return SourceChunk.model_validate(d)


def _rel(r, etapa="E4"):
    return r["2_5_categorias"]["relaciones"]["E4_publicado" if etapa == "E4" else "E1_extraido"]


def test_lote_correcto_gold_combinado_y_avisos(tmp_path):
    L = lote_correcto()
    # Un segundo documento (el de gold_b) procesado en la MISMA bóveda del lote: dos golds combinados.
    cb = _chunk(L, 0, len(TEXTO_B), chunk_id=derive_id("chk", "boveda-prueba", "b"), texto=TEXTO_B, vault="boveda-prueba")
    lote = L.lote()
    datos = lote.model_dump(mode="json")
    datos["chunk_ids_processed"].append(cb.chunk_id)
    datos["metrics"].update(chunks_received=2, chunks_processed=2)
    lote = type(lote).model_validate(datos)
    r = medir(_gold_dir(tmp_path), [lote], [L.chunk(), cb], [L.chunk()],
              {"boveda-prueba": ["boveda-prueba", "boveda-otra"]})
    assert r["aviso_h1"] == AVISO_H1 and r["referencia"] == PROVISIONAL
    rel = _rel(r)
    assert (rel["n"], rel["correctas"], rel["fn"], rel["fp"]) == (6, 5, 1, 0)   # la de gold_b no se extrajo
    assert rel["estado"] == "no evaluable" and rel["referencia"] == PROVISIONAL
    assert {x["estado"] for x in r["1_documentos_y_fragmentos"]["fragmentos_gold"]} == {"evaluado"}
    ids = r["1_documentos_y_fragmentos"]["identificadores"]
    assert ids["coinciden"] == [L.chunk_id] and ids["procesados_fuera_de_la_seleccion"] == [cb.chunk_id]
    assert r["10_castellano"]["CA-01"]["estado"] == "conforme"
    assert r["7_informacion_inventada"]["negativos_del_gold_violados"]["E4"] == 0


def test_gold_no_cubierto_queda_fuera_y_ids_distintos_se_avisan(tmp_path):
    L = lote_correcto()
    mitad = TEXTO_A.index("La cooperativa")
    otro = derive_id("chk", "boveda-prueba", "otro")
    lote = L.lote()
    r = medir(_gold_dir(tmp_path), [lote], [_chunk(L, 0, mitad)], [_chunk(L, 0, mitad, chunk_id=otro)], {})
    estados = {(x["gold"], x["estado"]) for x in r["1_documentos_y_fragmentos"]["fragmentos_gold"]}
    assert estados == {("boveda-prueba", "parcial"), ("boveda-otra", "no procesado")}
    tipos = {h["tipo"] for h in r["huecos"]}
    assert {"fragmento_gold_parcial", "fragmento_gold_no_procesado", "identificador_distinto",
            "boveda_sin_fragmentos_gold_procesados"} <= tipos
    assert _rel(r)["n"] == 0     # sin fragmento gold cubierto no se cuenta ningún FN


def test_descartada_y_perdidas_por_anclaje(tmp_path):
    L = lote_correcto(omitir=frozenset({"r_funda"}))
    L.afirmacion("r_funda", "marta", "funda", "funda", o="alameda", cita="Marta Ruiz fundó la cooperativa Alameda",
                 status="candidato")
    for e in L.d["evidences"]:
        if e["quote"] == "trabaja en la cooperativa Alameda":
            e["anchor_verified"] = False
    r = medir(_gold_dir(tmp_path), [L.lote()], [L.chunk()], [], {})
    desc = r["8_informacion_correcta_descartada"]["por_categoria"]["relaciones"]
    # Candidata y sin anclaje se pierden en E2; el anclaje roto invalida el lote y E4 no publica nada de él.
    assert len(desc["perdida_en_E2_no_sustentada_o_sin_anclaje"]) == 2
    assert desc["n"] == 5 and len(desc["perdida_en_E4_no_publicable_o_lote_invalido"]) == 3
    assert "ANCLAJE_INEXACTO" in r["1_documentos_y_fragmentos"]["lotes"][0]["violaciones_validar_lote"]
    a = r["9_perdidas_por_anclaje"]
    assert a["hechos_gold_perdidos_en_E2"]["relaciones"] == 1        # solo la del anclaje, no la candidata
    assert a["objetos_sustentados_sin_anclaje_verificado"] == {"afirmacion": 1}


def test_salida_dentro_del_repo_se_rechaza(tmp_path):
    _gold_dir(tmp_path)
    (tmp_path / "lote.json").write_text(lote_correcto().lote().model_dump_json(), encoding="utf-8")   # no es *.gold.json
    dentro = Path(__file__).resolve().parent / "informe-no-permitido"
    with pytest.raises(SystemExit, match="fuera del repositorio"):
        main(["--gold-dir", str(tmp_path), "--lote", str(tmp_path / "lote.json"), "--salida", str(dentro)])
    assert not dentro.exists()
    assert main(["--gold-dir", str(tmp_path), "--lote", str(tmp_path / "lote.json"), "--salida", str(tmp_path / "s")]) == 0
    assert AVISO_H1 in (tmp_path / "s" / "informe.md").read_text(encoding="utf-8")


def test_referencia_del_gold_a_entidad_no_declarada(tmp_path):
    g = gold_a()
    d = g["documentos"][0]
    d["entidades"] = [e for e in d["entidades"] if e["id"] != "villaverde"]   # «vive en villaverde» queda suelta
    (tmp_path / "boveda-prueba.gold.json").write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
    L = lote_correcto()
    r = medir([tmp_path / "boveda-prueba.gold.json"], [L.lote()], [L.chunk()], [], {})
    sueltas = [h for h in r["huecos"] if h["tipo"] == "gold_referencia_a_entidad_no_declarada_en_lo_evaluado"]
    assert {(h["en"], h["referencia"]) for h in sueltas} == {("relacion", "villaverde"), ("evento", "villaverde")}


def _ejecutor(tmp_path: Path, configs=("ER",)) -> tuple[Path, Path]:
    """Salida con el formato del ejecutor por bóveda: una bóveda completa y otra PARADA a mitad."""
    res = tmp_path / "res"
    A, B = lote_correcto(), Lote(vault="boveda-otra", texto=TEXTO_B, nombre="doc-b.txt")
    parcial = B.datos(outcome="parcial")
    parcial.update(chunk_ids_processed=[], chunk_ids_pending=[B.chunk_id])
    parcial["metrics"].update(chunks_processed=0, chunks_pending=1)
    for conf in configs:
        (res / conf / "boveda-prueba").mkdir(parents=True)
        (res / conf / "boveda-otra").mkdir(parents=True)
        (res / conf / "boveda-prueba" / "lote.json").write_text(A.lote().model_dump_json(), encoding="utf-8")
        (res / conf / "boveda-otra" / "lote.json").write_text(json.dumps(parcial), encoding="utf-8")
        (res / conf / "boveda-prueba" / "llamadas.jsonl").write_text(
            "\n".join(json.dumps({"total_s": t, "prompt_eval_s": t - 1, "eval_s": 1, "load_s": 0, "pared_s": t + 1,
                                  "prompt_eval_count": 100, "eval_count": 20}) for t in (3.0, 5.0)), encoding="utf-8")
    (res / "resumen.json").write_text(json.dumps({
        "documentos": [{"documento": "boveda-prueba", "fragmentos": 1,
                        "ER": {"llamadas": 2, "tokens_entrada": 200, "tokens_salida": 40, "segundos_inferencia": 8.0,
                               "segundos_carga": 0.0, "pared_s": 10.0, "outcome": "completo"}},
                       {"documento": "boveda-otra", "fragmentos": 1}],
        "totales_pares_completos": {"ER": {"llamadas": 2, "tokens_entrada": 200, "tokens_salida": 40,
                                           "segundos_inferencia": 8.0}},
        "pared_total_s": 130.0, "guarda": {"definida": True, "espera_s": 30.0}}), encoding="utf-8")
    sel = tmp_path / "fragmentos.jsonl"
    sel.write_text("\n".join(c.model_dump_json() for c in (A.chunk(), B.chunk())), encoding="utf-8")
    return res, sel


def test_formato_del_ejecutor_salida_parcial_y_rendimiento(tmp_path):
    _gold_dir(tmp_path)
    res, sel = _ejecutor(tmp_path)
    assert main(["--gold-dir", str(tmp_path), "--resultados", str(res), "--fragmentos", str(sel),
                 "--salida", str(tmp_path / "s")]) == 0
    r = json.loads((tmp_path / "s" / "informe.json").read_text(encoding="utf-8"))
    assert _rel(r)["n"] == 5 and _rel(r)["fn"] == 0          # lo no procesado es hueco, no FN
    estados = {(x["gold"], x["estado"]) for x in r["1_documentos_y_fragmentos"]["fragmentos_gold"]}
    assert estados == {("boveda-prueba", "evaluado"), ("boveda-otra", "no procesado")}
    assert {h["tipo"] for h in r["huecos"]} >= {"fragmento_de_la_seleccion_sin_procesar", "fragmento_gold_no_procesado"}
    t = r["12_tiempo_y_rendimiento"]["fuentes"][0]
    doc = next(d for d in t["por_documento"] if d["documento"] == "boveda-prueba")
    assert doc["llamadas_registradas"]["inferencia_servidor_s"] == 8.0 and doc["tokens_salida_por_s_inferencia"] == 5.0
    assert t["total"]["pared_sin_espera_guarda_s"] == 100.0 and t["total"]["espera_guarda_s"] == 30.0
    assert t["por_hora"]["base_pared_sin_espera_guarda"]["fragmentos"] == 36.0
    assert t["por_hora"]["base_inferencia"]["documentos"] == 450.0


def test_varias_configuraciones_no_se_mezclan(tmp_path):
    _gold_dir(tmp_path)
    res, sel = _ejecutor(tmp_path, configs=("ER", "OTRA"))
    with pytest.raises(SystemExit, match="varias configuraciones"):
        main(["--gold-dir", str(tmp_path), "--resultados", str(res), "--salida", str(tmp_path / "s")])
    assert main(["--gold-dir", str(tmp_path), "--resultados", str(res), "--configuracion", "ER",
                 "--salida", str(tmp_path / "s")]) == 0


def test_boveda_que_repite_fragmentos_va_aparte_y_no_suma(tmp_path):
    """La variante «por obra» repite el fragmento de otra bóveda: los totales cuentan cada fragmento una vez y la
    variante sale en su propia sección (error declarado del informe f30b71a/66b3951, corregido antes de medir)."""
    a = gold_a()
    obra = copy.deepcopy(a)
    obra["vault_id"] = "z-por-obra"
    rutas = []
    for g in (a, obra):
        rutas.append(tmp_path / f"{g['vault_id']}.gold.json")
        rutas[-1].write_text(json.dumps(g, ensure_ascii=False), encoding="utf-8")
    A, O = lote_correcto(), lote_correcto(vault="z-por-obra")
    solo = medir(rutas[:1], [A.lote()], [A.chunk()], [A.chunk()], {})
    r = medir(rutas, [A.lote(), O.lote()], [A.chunk(), O.chunk()], [A.chunk(), O.chunk()], {})
    assert _rel(r)["n"] == _rel(solo)["n"] == 5
    assert r["gold"]["bovedas_en_los_totales"] == [a["vault_id"]]
    ap = r["13_bovedas_que_repiten_fragmentos"]
    assert ap["repite_a"] == {"z-por-obra": [a["vault_id"]]}
    assert ap["2_5_categorias"]["relaciones"]["E4_publicado"]["n"] == 5
    assert not [h for h in r["huecos"] if "sin_procesar" in h["tipo"]]
    parcial = copy.deepcopy(obra)
    parcial["documentos"].append(copy.deepcopy(gold_b()["documentos"][0]))
    rutas[1].write_text(json.dumps(parcial, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="repite parte"):
        medir(rutas, [A.lote()], [A.chunk()], [A.chunk()], {})
