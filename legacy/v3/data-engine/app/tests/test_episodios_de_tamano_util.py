# -*- coding: utf-8 -*-
"""Una llamada al modelo por EPISODIO: el episodio tiene que tener tamano util.

1. La agrupacion (`multimodal.agrupacion`): junta parrafos de la misma pagina y
   seccion, parte por frases lo que pasa de la holgura, y la evidencia sigue
   siendo la misma frase, con sus offsets exactos y su pagina.
2. Cuantas veces se llama al modelo con un dialogo, antes y ahora.
3. Una respuesta cortada por longitud no pierde el episodio: se reparte en dos,
   una vez, y se cuenta.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("jsonschema")

_APP_DIR = Path(__file__).resolve().parents[1]
_TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(_APP_DIR), str(_TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from knowledge_v3.extraction import SemanticEpisodeExtractor  # noqa: E402
from knowledge_v3.extraction.base import ExtractionContext  # noqa: E402
from knowledge_v3.extraction.ollama_client import OllamaClient, OllamaConfig  # noqa: E402
from knowledge_v3.extraction.ontology_prompt import DEFAULT_MAX_CHARS  # noqa: E402
from knowledge_v3.extraction.provider_port import (  # noqa: E402
    MockProviderPort,
    OllamaProviderPort,
    ProviderRequest,
    ProviderResponseTruncated,
)
from knowledge_v3.multimodal import normalize_bytes  # noqa: E402
from knowledge_v3.multimodal.agrupacion import (  # noqa: E402
    CARACTERES_POR_EPISODIO,
    HOLGURA,
    agrupar_episodios,
)
from knowledge_v3.multimodal.base import EpisodeDraft, FragmentDraft  # noqa: E402
from knowledge_v3.pipeline import ingest_cli  # noqa: E402
from test_knowledge_v3_extraction import (  # noqa: E402
    GOLD_LEXICON,
    WORKSPACE,
    make_episode,
    make_fragment,
    make_profile,
)
from test_knowledge_v3_multimodal_fixtures import (  # noqa: E402
    MARKDOWN_FIXTURE,
    diarized_transcript,
    make_pdf,
    options,
    plain_transcript,
)

REPO = Path(__file__).resolve().parents[3]
PERFIL = REPO / "examples" / "ingesta-v3" / "perfil-operador.json"


def _linea(n: int) -> str:
    """Una replica de dialogo de ~110 caracteres, distinta de las demas."""
    return ("—Replica numero %03d: el barquero contesto despacio y miro al rio. "
            "Nadie mas hablo en la barca %03d." % (n, n)).ljust(110, "!")


DIALOGO = "\n\n".join(_linea(n) for n in range(40))


def _normalizado(datos, nombre, **opciones):
    datos = datos.encode("utf-8") if isinstance(datos, str) else datos
    resultado = normalize_bytes(datos, original_name=nombre,
                                original_location="file:///prueba/" + nombre,
                                options=options(**opciones))
    resultado.validate()
    textos = {e.episode_id: e.text for e in resultado.episodes}
    for f in resultado.fragments:
        if textos[f.episode_id] is not None:
            assert textos[f.episode_id][f.start:f.end] == f.literal_text, "EVIDENCIA DESPLAZADA"
    return resultado


def _citas(resultado) -> list:
    return [(f.page, f.literal_text) for f in resultado.fragments]


# ===========================================================================
# 1. Agrupacion
# ===========================================================================

def test_un_dialogo_de_cuarenta_parrafos_son_dos_episodios_y_la_misma_evidencia():
    assert 4300 <= len(DIALOGO) <= 4700
    suelto = _normalizado(DIALOGO, "dialogo.txt")
    junto = _normalizado(DIALOGO, "dialogo.txt",
                         episode_target_chars=CARACTERES_POR_EPISODIO)
    assert len(suelto.episodes) == 40, "SIN PEDIRLO CAMBIO LA SEGMENTACION"
    assert "episode_grouping" not in suelto.report
    assert len(junto.episodes) == 2, "UNA LLAMADA POR PARRAFO"
    assert _citas(junto) == _citas(suelto), "SE PERDIO O CAMBIO UNA EVIDENCIA"
    assert "\n\n".join(e.text for e in junto.episodes) == DIALOGO
    assert junto.report["episode_grouping"] == {
        "target_chars": CARACTERES_POR_EPISODIO, "before": 40, "after": 2}


def test_agrupar_es_determinista():
    una, otra = (_normalizado(DIALOGO, "d.txt", episode_target_chars=3000) for _ in range(2))
    assert una.to_dict() == otra.to_dict()


def test_el_markdown_no_mezcla_secciones_ni_aplana_tablas():
    fuente = ("# Uno\n\nPrimero de uno.\n\nSegundo de uno.\n\n"
              "# Dos\n\nPrimero de dos.\n\nSegundo de dos.\n\n" + MARKDOWN_FIXTURE)
    resultado = _normalizado(fuente, "manual.md", episode_target_chars=3000)
    rutas = [tuple((e.metadata or {}).get("heading_path") or ()) for e in resultado.episodes
             if e.modality == "TEXT"]
    assert rutas[:2] == [("Uno",), ("Dos",)], "SECCIONES MEZCLADAS: %s" % rutas
    assert resultado.episodes[0].text == "# Uno\n\nPrimero de uno.\n\nSegundo de uno."
    # El encabezado es su propia evidencia: no se funde con la frase siguiente.
    assert [f.literal_text for f in resultado.fragments_of(
        resultado.episodes[0].episode_id)] == ["# Uno", "Primero de uno.", "Segundo de uno."]
    tablas = [e for e in resultado.episodes if e.modality == "TABLE"]
    assert len(tablas) == 1 and tablas[0].table


def test_un_pdf_no_mezcla_paginas_y_cada_cita_conserva_la_suya():
    paginas = [["Sela Marrec vive en Vado Alto.", " ", "Nadie mas vive alli."],
               ["Orin Vell llego despues.", " ", "Vino solo."]]
    suelto = _normalizado(make_pdf(paginas), "libro.pdf")
    junto = _normalizado(make_pdf(paginas), "libro.pdf", episode_target_chars=3000)
    assert [e.page for e in junto.episodes] == [1, 2], "PAGINAS MEZCLADAS"
    assert _citas(junto) == _citas(suelto)
    assert {p for p, _ in _citas(junto)} == {1, 2}


def test_un_parrafo_enorme_se_parte_por_frases_y_uno_algo_mayor_no():
    frase = "El cronista anoto la cosecha del valle y el nombre de cada aldea visitada. "
    enorme, algo_mayor = (frase * 200).strip(), (frase * 50).strip()
    assert 3000 < len(algo_mayor) < 3000 * HOLGURA
    entero = _normalizado(algo_mayor, "a.txt", episode_target_chars=3000)
    assert len(entero.episodes) == 1, "SE PARTIO UN PARRAFO DENTRO DE LA HOLGURA"
    partido = _normalizado(enorme, "b.txt", episode_target_chars=3000)
    assert len(partido.episodes) >= 4
    for e in partido.episodes:
        assert len(e.text) <= 3000 * HOLGURA <= DEFAULT_MAX_CHARS
        assert e.text.startswith("El cronista") and e.text.endswith("visitada."), (
            "FRASE CORTADA")
    assert " ".join(e.text for e in partido.episodes) == enorme


def test_una_ristra_sin_puntos_tambien_cabe_en_el_prompt():
    partido = _normalizado("palabra " * 2000, "c.txt", episode_target_chars=3000)
    assert all(len(e.text) <= DEFAULT_MAX_CHARS for e in partido.episodes)
    assert sum(e.text.count("palabra") for e in partido.episodes) == 2000


def _pagina_de_ocr(lineas: int) -> EpisodeDraft:
    cuerpo, fragmentos = "", []
    for n in range(lineas):
        linea = "Linea %03d de la pagina escaneada, con su propia caja%s" % (
            n, "." if n % 3 == 2 else "")
        cuerpo += "\n" if cuerpo else ""
        fragmentos.append(FragmentDraft(
            literal_text=linea, start=len(cuerpo), end=len(cuerpo) + len(linea),
            media_type="OCR_TEXT", page=7, confidence=0.9,
            bbox={"x": 0.1, "y": round(n / lineas, 4), "width": 0.8, "height": 0.001}))
        cuerpo += linea
    return EpisodeDraft(modality="OCR_TEXT", text=cuerpo, page=7, fragments=fragmentos,
                        bbox={"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0})


def test_una_pagina_densa_de_ocr_se_parte_sin_perder_lineas_ni_cajas():
    normal, densa = _pagina_de_ocr(40), _pagina_de_ocr(162)
    assert agrupar_episodios([normal], 3000) == [normal], "UNA PAGINA NORMAL SE TOCO"
    assert len(densa.text) > DEFAULT_MAX_CHARS
    piezas = agrupar_episodios([densa], 3000)
    assert len(piezas) >= 2
    assert [(f.literal_text, f.bbox) for p in piezas for f in p.fragments] == [
        (f.literal_text, f.bbox) for f in densa.fragments]
    for p in piezas:
        assert p.page == 7 and p.modality == "OCR_TEXT"
        assert p.text.endswith("."), "PAGINA CORTADA A MITAD DE FRASE"
        for f in p.fragments:
            assert p.text[f.start:f.end] == f.literal_text


def test_las_ventanas_de_audio_se_juntan_y_los_turnos_con_hablante_no():
    from knowledge_v3.multimodal.adapters.transcript import (
        coerce_transcript,
        episodes_from_transcript,
    )

    datos = plain_transcript()
    datos["segments"] = [
        {"start": 10.0 * n, "end": 10.0 * n + 9, "text": "Segmento %02d de la charla." % n}
        for n in range(30)]
    datos["duration_seconds"] = 300.0
    ventanas = episodes_from_transcript(coerce_transcript(datos), asset_seed="s")
    juntas = agrupar_episodios(ventanas, 3000)
    assert len(ventanas) > 1 and len(juntas) == 1
    assert (juntas[0].time_start, juntas[0].time_end) == (0.0, 299.0)
    assert [(f.time_start, f.time_end) for f in juntas[0].fragments] == [
        (s["start"], s["end"]) for s in datos["segments"]]
    turnos = episodes_from_transcript(
        coerce_transcript(diarized_transcript()), asset_seed="s")
    assert agrupar_episodios(turnos, 3000) == turnos, "TURNOS DE HABLANTE MEZCLADOS"


def test_un_parrafo_danado_no_se_junta_con_los_sanos():
    fuente = "Un parrafo sano y legible.\n\nUn parrafo con \ufffd\ufffd letras rotas.\n\nOtro sano."
    resultado = _normalizado(fuente, "d.txt", episode_target_chars=3000)
    assert [e.quality["flags"] for e in resultado.episodes] == [
        [], ["REPLACEMENT_CHARS"], ["SHORT_TEXT"]]


# ===========================================================================
# 2. Llamadas al modelo
# ===========================================================================

def _extracciones(tmp_path, **kw) -> int:
    fuente = tmp_path / "dialogo.txt"
    fuente.write_text(DIALOGO, encoding="utf-8")
    puerto = MockProviderPort()
    ingest_cli.run_ingest(fuente, profile_path=PERFIL, now="2026-12-17T10:00:00Z",
                          ollama_client=puerto,
                          review_proposals_dir=tmp_path / "propuestas", **kw)
    return sum(1 for r in puerto.requests if r.purpose == "extraction")


def test_el_dialogo_pasa_de_cuarenta_llamadas_a_dos(tmp_path):
    assert _extracciones(tmp_path) == 40
    assert _extracciones(tmp_path, caracteres_por_episodio=CARACTERES_POR_EPISODIO) == 2


# ===========================================================================
# 3. Respuesta cortada por longitud
# ===========================================================================

RELLENO = "El mercado abrio temprano y la gente compro pan, sal y aceite para el viaje largo."
PRIMERA = "Elara pertenece a la Orden del Alba."
SEGUNDA = "Kael vive en Valdor."


def _episodio_largo():
    """Un episodio con un hecho en cada mitad y un fragmento por frase."""
    frases = [PRIMERA, *[RELLENO.replace("largo", "largo %d" % n) for n in range(8)], SEGUNDA]
    episodio = make_episode("ep:largo", text=" ".join(frases))
    fragmentos, cursor = [], 0
    for n, frase in enumerate(frases):
        fragmentos.append(make_fragment(episodio, "frag:%d" % n, frase, cursor))
        cursor += len(frase) + 1
    ctx = ExtractionContext(workspace=WORKSPACE, episodes=[episodio], fragments=fragmentos,
                            profile=make_profile(), lexicon=GOLD_LEXICON)
    return ctx, episodio


def _hecho(sujeto, tipo_s, objeto, tipo_o, predicado, cita):
    return {
        "mentions": [
            {"local_ref": ref, "surface": s, "evidence_quote": cita,
             "type_candidates": [{"type": t, "confidence": 0.8}]}
            for ref, s, t in (("m1", sujeto, tipo_s), ("m2", objeto, tipo_o))],
        "claims": [{
            "subject_ref": "m1", "object_ref": "m2", "relation_phrase": cita,
            "predicate_candidates": [{"predicate": predicado, "confidence": 0.8}],
            "direction_candidates": [{"direction": "SUBJECT_TO_OBJECT", "confidence": 0.8}],
            "evidence_quote": cita, "negated": False, "epistemic_status": "ASSERTED"}],
        "abstentions": []}


def _servidor(peticiones: list, *, cortadas):
    """Un Ollama que corta la respuesta cuando `cortadas(texto)` lo dice."""
    def transporte(url, payload, timeout):
        leido = payload["prompt"].rsplit('\n"""', 1)[0].rsplit('"""\n', 1)[1]
        peticiones.append(leido)
        if cortadas(leido):
            return {"response": '{"mentions": [{"surface": "El', "model": "m",
                    "done_reason": "length", "eval_count": 3072}
        hecho = (_hecho("Elara", "Character", "Orden del Alba", "Faction", "MEMBER_OF", PRIMERA)
                 if leido.startswith(PRIMERA) else
                 _hecho("Kael", "Character", "Valdor", "Location", "LIVES_IN", SEGUNDA))
        return {"response": json.dumps(hecho, ensure_ascii=False), "model": "m",
                "done_reason": "stop", "eval_count": 200}

    return OllamaProviderPort(client=OllamaClient(
        config=OllamaConfig(url="http://ollama.example.invalid:11434", retries=0),
        transport=transporte))


def test_una_respuesta_cortada_reparte_el_episodio_en_dos_y_no_pierde_nada():
    ctx, episodio = _episodio_largo()
    peticiones: list = []
    extractor = SemanticEpisodeExtractor(
        _servidor(peticiones, cortadas=lambda t: t == episodio.text))
    salida = extractor.extract_episode(ctx, episodio)

    assert len(peticiones) == 3, "SE REPITIO LA MISMA PETICION CORTADA: %d" % len(peticiones)
    assert peticiones[1] + " " + peticiones[2] == episodio.text, "REPARTO CON HUECOS"
    afirmados = {c.best_predicate() for c in salida.claims if not c.abstained}
    assert afirmados == {"MEMBER_OF", "LIVES_IN"}, "EPISODIO PERDIDO: %s" % afirmados
    for m in salida.mentions:
        assert episodio.text[m.start:m.end] == m.surface, "OFFSET DE LA MITAD, NO DEL EPISODIO"
    assert {"EPISODE_SPLIT_AFTER_TRUNCATION"} <= set(salida.codes())
    uso = extractor.exportar_uso()
    assert uso["llamadas"] == 3 and uso["fin"] == {"length": 1, "stop": 2}, uso
    assert uso["errores"] == {"RESPUESTA_CORTADA": 1}, uso
    assert uso["recortes"] == {"respuestas_cortadas": 1}, uso


def test_si_una_mitad_vuelve_a_cortarse_se_conserva_la_otra_y_se_dice():
    ctx, episodio = _episodio_largo()
    peticiones: list = []
    extractor = SemanticEpisodeExtractor(
        _servidor(peticiones, cortadas=lambda t: t.startswith(PRIMERA)))
    salida = extractor.extract_episode(ctx, episodio)
    assert len(peticiones) == 3, "EL REPARTO ES UNA SOLA VEZ"
    assert {c.best_predicate() for c in salida.claims if not c.abstained} == {"LIVES_IN"}
    assert {"EPISODE_PART_LOST", "PROVIDER_RESPONSE_TRUNCATED"} <= set(salida.codes())
    assert extractor.exportar_uso()["recortes"] == {
        "respuestas_cortadas": 1, "partes_perdidas": 1}


def test_si_se_cortan_las_dos_el_episodio_se_abstiene_con_su_causa():
    ctx, episodio = _episodio_largo()
    peticiones: list = []
    extractor = SemanticEpisodeExtractor(_servidor(peticiones, cortadas=lambda t: True))
    salida = extractor.extract_episode(ctx, episodio)
    assert len(peticiones) == 3
    assert not [c for c in salida.claims if not c.abstained]
    assert {"PROVIDER_RESPONSE_TRUNCATED"} <= set(salida.codes())
    assert extractor.exportar_uso()["recortes"]["partes_perdidas"] == 2


def test_el_puerto_externo_tambien_distingue_una_respuesta_cortada():
    from external_processing.errors import InvalidResponseError
    from knowledge_v3.extraction.provider_port import NvidiaProviderPort

    class _Cliente:
        veces = 0

        def chat_json(self, messages, *, model=None, max_tokens=1024):
            self.veces += 1
            fallo = InvalidResponseError("a medias")
            fallo.cortada_por_longitud = True
            raise fallo

    cliente = _Cliente()
    with pytest.raises(ProviderResponseTruncated):
        NvidiaProviderPort(client=cliente).complete_json(
            ProviderRequest(system="s", prompt="p"))
    assert cliente.veces == 1, "SE REPITIO UNA PETICION QUE NO CABE"


def test_la_evidencia_de_una_relacion_es_su_frase_y_no_la_primera_que_nombra_a_alguien():
    frases = ["Elara desayuno temprano.", "Nadie la vio salir.", PRIMERA]
    episodio = make_episode("ep:cita", text=" ".join(frases))
    fragmentos, cursor = [], 0
    for n, frase in enumerate(frases):
        fragmentos.append(make_fragment(episodio, "frag:c%d" % n, frase, cursor))
        cursor += len(frase) + 1
    ctx = ExtractionContext(workspace=WORKSPACE, episodes=[episodio], fragments=fragmentos,
                            profile=make_profile(), lexicon=GOLD_LEXICON)
    puerto = MockProviderPort(handler=lambda r: _hecho(
        "Elara", "Character", "Orden del Alba", "Faction", "MEMBER_OF", PRIMERA))
    salida = SemanticEpisodeExtractor(puerto).extract_episode(ctx, episodio)
    (claim,) = [c for c in salida.claims if not c.abstained]
    assert claim.evidence_fragment_ids == ["frag:c2"], claim.evidence_fragment_ids
