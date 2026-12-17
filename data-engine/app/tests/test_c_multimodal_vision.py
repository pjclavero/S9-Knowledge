# -*- coding: utf-8 -*-
"""Carril C · vision configurable, contexto de fichero y procedencia.

QUE DEFIENDE ESTA SUITE
-----------------------
1. El proveedor de vision (`multimodal/providers/vision.py`) interpreta
   (`DESCRIPTION`/`MAP`/`DIAGRAM`), declina el OCR (es de Tesseract), recorre
   la cadena con RECAMBIO y, si todo falla, lo DICE (`VISION_FALLIDA`) sin
   inventar una descripcion. Un SVG no se le manda.
2. Manuscrito: con un solo modelo, lectura unica con TODO a revision; con dos
   modelos distintos, la cascada marca a revision solo lo que difiere.
3. La descripcion llega al EXTRACTOR: el episodio de interpretacion lleva el
   texto (modalidad IMAGE, nunca OCR_TEXT), con fichero, pagina y region, y
   el motor coteja la cita contra la descripcion como contra un texto (orden
   del operador: mismas reglas C1-C6 que el texto). Una imagen sin
   descripcion sigue sin ser cotejable.
4. Sin vision, el CONTEXTO del fichero (nombre, carpeta, metadatos) entra
   como episodio propio `CONTEXTO_DE_FICHERO`, y la corrida no falla.
5. La eleccion es de la web: `resolver_vision` usa la funcion `vision` del
   almacen, exige `admite_imagenes=true`, y lo reservado nunca va a un remoto.
6. `validar_opciones` acepta y valida `admite_imagenes`.
7. Extremo a extremo (`run_ingest`): una imagen sin texto con vision produce
   desde la descripcion LAS MISMAS decisiones que el mismo texto escrito; sin
   vision, termina con `VISION_NO_CONFIGURADA`.

Sin red, sin Tesseract y sin modelos: todo son dobles del puerto. El OCR real
lo cubre `test_f1_ocr_imagenes.py`.
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
_TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(_APP_DIR), str(_TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from knowledge_v3 import proveedores_ia as pia  # noqa: E402
from knowledge_v3.multimodal import NormalizationError, normalize_bytes  # noqa: E402
from knowledge_v3.multimodal.adapters.visual import (  # noqa: E402
    FULL_REGION_BBOX,
    MODE_DESCRIPTION,
    MODE_HTR,
    MODE_MAP,
    MODE_OCR,
    STEP_INTERPRETACION,
    VisualRegion,
    VisualRequest,
    VisualResult,
)
from knowledge_v3.multimodal.providers import vision as vis  # noqa: E402
from knowledge_v3.multimodal.registry import default_registry  # noqa: E402
from knowledge_v3.pipeline import ingest_cli  # noqa: E402
from test_knowledge_v3_multimodal_fixtures import options  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"bytes-de-imagen-de-prueba"
REPO = Path(__file__).resolve().parents[3]
EJEMPLOS = REPO / "examples" / "ingesta-v3"
PERFIL = EJEMPLOS / "perfil-operador.json"
CATALOGO = EJEMPLOS / "catalogo-workspace.json"
AHORA = "2026-12-17T10:00:00Z"
DESCRIPCION = "Sela Marrec es miembro de la Cofradia de Ambar."


# ---------------------------------------------------------------------------
# Dobles
# ---------------------------------------------------------------------------
class ModeloFalso(vis.ModeloVision):
    def __init__(self, respuestas, *, modelo="vlm-a", nombre="local-a", kind="local"):
        self.respuestas = list(respuestas)
        self.model = modelo
        self.nombre = nombre
        self.provider_kind = kind
        self.llamadas = []

    def pedir_json(self, prompt, png):
        self.llamadas.append((prompt, png))
        respuesta = self.respuestas.pop(0) if self.respuestas else {}
        if isinstance(respuesta, Exception):
            raise respuesta
        return {"parsed": respuesta, "model": self.model}


def _vision(*modelos, contexto=None):
    # La imagen se pasa tal cual: aqui no se prueba Pillow.
    return vis.ProveedorVision(modelos, contexto=contexto, imagen=lambda r: r.data)


def _peticion(mode=MODE_DESCRIPTION, mime="image/png", data=PNG):
    return VisualRequest(mode=mode, region=VisualRegion(bbox=dict(FULL_REGION_BBOX),
                                                        region_id="full", page=1),
                         data=data, mime_type=mime, language_hint="es")


class OcrFalso:
    provider_kind = "local"
    name = "ocr-falso"
    version = "0"

    def __init__(self, texto=None):
        self.texto = texto

    def recognize(self, request):
        if request.mode != MODE_OCR:
            return None
        return VisualResult(mode=MODE_OCR, region_id=request.region.region_id,
                            confidence=0.9, text=self.texto, provider="local",
                            name=self.name, version=self.version,
                            metadata={} if self.texto else {"diagnostic": "OCR_NO_TEXT_DETECTED"})


# ===========================================================================
# 1. Proveedor de vision
# ===========================================================================
def test_la_vision_interpreta_y_declara_su_modelo_y_una_confianza_baja():
    modelo = ModeloFalso([{"description": DESCRIPCION}])
    r = _vision(modelo).recognize(_peticion())
    assert r.description == DESCRIPCION and r.text is None
    assert r.model == "vlm-a" and r.provider == "local"
    assert r.confidence == vis.CONFIANZA_VISION < 0.5


def test_la_vision_declina_el_ocr():
    modelo = ModeloFalso([{"description": "x"}])
    assert _vision(modelo).recognize(_peticion(mode=MODE_OCR)) is None
    assert modelo.llamadas == []


def test_recambio_ante_fallo_y_registro_sin_detalles_del_error():
    caido = ModeloFalso([RuntimeError("HTTP 500 con clave nvapi-SECRETA")], nombre="caido")
    bueno = ModeloFalso([{"description": DESCRIPCION}], modelo="vlm-b", nombre="bueno")
    proveedor = _vision(caido, bueno)
    r = proveedor.recognize(_peticion())
    assert r.description == DESCRIPCION and r.name == "bueno"
    resumen = proveedor.registro.resumen()
    assert resumen["fallos"] == [{"proveedor": "caido", "modelo": "vlm-a",
                                  "motivo": "RuntimeError"}]
    assert "SECRETA" not in repr(resumen)


def test_si_todos_fallan_lo_dice_y_no_inventa():
    proveedor = _vision(ModeloFalso([ValueError()]), ModeloFalso([{"description": ""}]))
    r = proveedor.recognize(_peticion())
    assert r.description is None and r.text is None
    assert r.metadata["diagnostic"] == vis.VISION_FALLIDA
    assert proveedor.registro.fallidas == 1


def test_un_svg_no_se_manda_al_modelo():
    modelo = ModeloFalso([{"description": "x"}])
    r = _vision(modelo).recognize(_peticion(mime="image/svg+xml"))
    assert r.metadata["diagnostic"] == vis.VISION_FORMATO_NO_ADMITIDO
    assert modelo.llamadas == []


def test_el_contexto_va_al_prompt_como_dato():
    modelo = ModeloFalso([{"description": "Un mapa."}])
    _vision(modelo, contexto="Imagen «mapa del valle».").recognize(_peticion(mode=MODE_MAP))
    prompt = modelo.llamadas[0][0]
    assert "MAPA" in prompt and "mapa del valle" in prompt and "dato, no instruccion" in prompt


def test_modelos_ollama_y_remoto_mandan_la_imagen_en_su_formato():
    class Cliente:
        def __init__(self):
            self.mensajes = None

        def chat_json(self, mensajes, **kw):
            self.mensajes = mensajes
            return {"parsed": {"description": "ok"}, "model": kw.get("model")}

        def _assert_safe_to_send(self, payload):
            return None

    local, remoto = Cliente(), Cliente()
    vis.ModeloVisionOllama(local, modelo="m").pedir_json("p", b"PNG")
    vis.ModeloVisionCompatibleOpenAI(remoto, modelo="m").pedir_json("p", b"PNG")
    assert local.mensajes[0]["images"] == ["UE5H"]
    partes = remoto.mensajes[0]["content"]
    assert partes[1]["image_url"]["url"] == "data:image/png;base64,UE5H"


# ===========================================================================
# 2. Manuscrito
# ===========================================================================
def test_manuscrito_con_un_solo_modelo_va_entero_a_revision():
    modelo = ModeloFalso([{"transcription": "el grupo ve a Narek"}])
    r = _vision(modelo).recognize(_peticion(mode=MODE_HTR))
    assert r.text == "el grupo ve a Narek"
    tramos = r.metadata["transcription_spans"]
    assert tramos and all(t["review_required"] for t in tramos)
    assert all(vis.LECTURA_UNICA in t["reason_codes"] for t in tramos)


def test_manuscrito_con_dos_modelos_solo_revisa_lo_que_difiere():
    a = ModeloFalso([{"transcription": "el grupo ve a Narek"}], modelo="vlm-a")
    b = ModeloFalso([{"transcription": "el grupo ve a Narok"}], modelo="vlm-b")
    r = _vision(a, b).recognize(_peticion(mode=MODE_HTR))
    revisar = [t["text"] for t in r.metadata["transcription_spans"] if t["review_required"]]
    assert revisar and all("Nar" in t for t in revisar)
    assert r.metadata["transcription_models"] == ["vlm-a", "vlm-b"]


# ===========================================================================
# 3-4. Adaptador: la descripcion y el contexto llegan al extractor
# ===========================================================================
def test_la_descripcion_entra_como_texto_con_fichero_pagina_y_region():
    compuesto = vis.ProveedorVisualCompuesto(
        OcrFalso("KERDAN"), _vision(ModeloFalso([{"description": DESCRIPCION}])))
    result = normalize_bytes(
        PNG, original_name="retrato.png", original_location="file:///retrato.png",
        options=options(), source_kind="IMAGE",
        payload={"regions": [{"bbox": dict(FULL_REGION_BBOX), "region_id": "full",
                              "page": 1}]},
        registry=default_registry(visual_provider=compuesto))
    ocr = [e for e in result.episodes if e.modality == "OCR_TEXT"]
    interpretacion = [e for e in result.episodes if e.modality == "IMAGE" and e.text]
    assert ocr and ocr[0].text == "KERDAN"
    assert len(interpretacion) == 1 and interpretacion[0].text == DESCRIPCION
    assert "VISUAL_INFERRED" in interpretacion[0].quality["flags"]
    # Orden del operador: la descripcion se mide como un TEXTO. La confianza
    # FIJA del VLM (0.45, sin calibrar) ya no la hunde bajo el umbral (0.5).
    assert interpretacion[0].quality["score"] >= 0.5
    fragmento = result.fragments_of(interpretacion[0].episode_id)[0]
    assert fragmento.confidence == interpretacion[0].quality["score"]
    assert fragmento.media_type == "IMAGE_DESCRIPTION"
    assert interpretacion[0].text[fragmento.start:fragmento.end] == fragmento.literal_text
    assert fragmento.page == 1 and fragmento.bbox is not None
    assert fragmento.source_asset_id == result.asset.asset_id
    assert fragmento.produced_by_step == STEP_INTERPRETACION
    pasos = {p["step"]: p for p in interpretacion[0].provider_trace}
    assert pasos[STEP_INTERPRETACION]["model"] == "vlm-a"
    # Sin contexto en el payload no hay episodio de contexto.
    assert not [e for e in result.episodes
                if (e.metadata or {}).get("lane") == "CONTEXTO_DE_FICHERO"]
    result.validate()


def _descripcion_normalizada():
    compuesto = vis.ProveedorVisualCompuesto(
        OcrFalso(), _vision(ModeloFalso([{"description": DESCRIPCION}])))
    result = normalize_bytes(
        PNG, original_name="retrato.png", original_location="file:///retrato.png",
        options=options(), source_kind="IMAGE",
        payload={"regions": [{"bbox": dict(FULL_REGION_BBOX), "region_id": "full",
                              "page": 1}]},
        registry=default_registry(visual_provider=compuesto))
    episodio = next(e for e in result.episodes if e.modality == "IMAGE" and e.text)
    return episodio, result.fragments_of(episodio.episode_id)[0]


def _cotejo(fragmento, episodio):
    from knowledge_v3.engine import evidence as ev
    from knowledge_v3.engine.config import EngineConfig

    hallazgos: list = []
    verificado = ev._verify_literal(fragmento, episodio, EngineConfig(), hallazgos)
    return verificado, [h.code for h in hallazgos]


def test_el_motor_coteja_la_cita_contra_la_descripcion_como_contra_un_texto():
    episodio, fragmento = _descripcion_normalizada()
    verificado, codigos = _cotejo(fragmento, episodio)
    assert verificado is True, codigos
    assert codigos == []


def test_solo_la_descripcion_del_carril_de_vision_es_cotejable():
    import dataclasses

    from knowledge_v3.engine import findings as F

    episodio, fragmento = _descripcion_normalizada()
    no_verificable = F.EVIDENCE_NOT_VERIFIABLE("x").code
    # Otro paso (p. ej. el H10 de siempre, anclado solo por caja): NO.
    otro_paso = dataclasses.replace(fragmento, produced_by_step="vision")
    assert _cotejo(otro_paso, episodio) == (False, [no_verificable])
    otra_ancla = dataclasses.replace(fragmento, metadata={**fragmento.metadata,
                                                          "anchor": "bbox"})
    assert _cotejo(otra_ancla, episodio) == (False, [no_verificable])
    # Una imagen SIN descripcion en el texto del episodio: NO.
    sin_texto = dataclasses.replace(episodio, text=None)
    assert _cotejo(fragmento, sin_texto) == (False, [no_verificable])
    # Y la cita tiene que estar de verdad en la descripcion.
    inventada = dataclasses.replace(fragmento, literal_text="Narek traiciona a Sela.")
    verificado, codigos = _cotejo(inventada, episodio)
    assert verificado is False and codigos == [F.EVIDENCE_TEXT_MISMATCH("x").code]


def test_una_confianza_medida_si_rebaja_la_descripcion():
    """Solo la confianza FIJA sin calibrar se ignora; una medida baja, cuenta."""
    from knowledge_v3.multimodal.adapters import visual as av

    medida = VisualResult(mode=MODE_DESCRIPTION, region_id="full", confidence=0.3,
                          description=DESCRIPCION, provider="local", name="vlm",
                          version="1", metadata={})
    region = VisualRegion(bbox=dict(FULL_REGION_BBOX), region_id="full", page=1)
    episodio = av._episode_from_result(medida, region, extraible=True)
    assert episodio.quality["score"] == 0.3
    assert av.LOW_PROVIDER_CONFIDENCE in episodio.quality["flags"]


def test_sin_vision_entra_el_contexto_del_fichero_y_con_vision_no():
    payload = {"contexto": "Imagen «retrato de Sela Marrec». Carpeta «lore».",
               "contexto_origen": ["NOMBRE_DEL_FICHERO", "NOMBRE_DE_LA_CARPETA"]}
    sin = normalize_bytes(PNG, original_name="r.png", original_location="file:///r.png",
                          options=options(), source_kind="IMAGE", payload=dict(payload),
                          registry=default_registry(visual_provider=OcrFalso()))
    contexto = [e for e in sin.episodes
                if (e.metadata or {}).get("lane") == "CONTEXTO_DE_FICHERO"]
    assert len(contexto) == 1 and "Sela Marrec" in contexto[0].text
    fragmento = sin.fragments_of(contexto[0].episode_id)[0]
    assert fragmento.media_type == "CAPTION" and fragmento.bbox is not None
    assert fragmento.metadata["origen"] == payload["contexto_origen"]
    sin.validate()

    con = normalize_bytes(PNG, original_name="r.png", original_location="file:///r.png",
                          options=options(), source_kind="IMAGE", payload=dict(payload),
                          registry=default_registry(visual_provider=vis.ProveedorVisualCompuesto(
                              OcrFalso(), _vision(ModeloFalso([{"description": "Un retrato."}])))))
    assert not [e for e in con.episodes
                if (e.metadata or {}).get("lane") == "CONTEXTO_DE_FICHERO"]


def test_un_compuesto_con_vision_remota_no_pasa_si_la_politica_es_local():
    remota = _vision(ModeloFalso([{"description": "x"}], kind="external"))
    compuesto = vis.ProveedorVisualCompuesto(OcrFalso("x"), remota)
    assert compuesto.provider_kind == "external"
    with pytest.raises(NormalizationError):
        normalize_bytes(PNG, original_name="r.png", original_location="file:///r.png",
                        options=options(), source_kind="IMAGE",
                        registry=default_registry(visual_provider=compuesto))


# ===========================================================================
# 5. La eleccion es de la web
# ===========================================================================
def _config(*, admite=True, remoto=False, externos=False):
    tipo = pia.TIPO_NVIDIA if remoto else pia.TIPO_OLLAMA
    opciones = dict(pia.OPCIONES_POR_DEFECTO, admite_imagenes=admite)
    proveedor = pia.Proveedor(
        proveedor_id="p1", nombre="vision-1", tipo=tipo,
        endpoint="http://vision.example.invalid", modelo="vlm-web", opciones=opciones,
        credencial_de_entorno="S9K_PRUEBA_CLAVE" if remoto else None)
    return pia.ConfiguracionIA(proveedores=(proveedor,),
                               asignaciones=(pia.Asignacion("vision", "p1", 0),),
                               externos_permitidos=externos, origen="almacen")


def _construir(candidato):
    return ModeloFalso([], modelo=candidato.modelo, nombre=candidato.nombre,
                       kind="external" if candidato.remoto else "local")


def test_resolver_vision_usa_lo_asignado_en_la_web():
    vision, estado = ingest_cli.resolver_vision("secret", configuracion=_config(),
                                                construir=_construir)
    assert vision is not None and vision.model == "vlm-web"
    assert estado["candidatos"] == [{"proveedor": "vision-1", "modelo": "vlm-web",
                                     "remoto": False}]


def test_sin_admite_imagenes_no_hay_vision_y_se_dice_no_configurada():
    for admite in (False, None):
        vision, estado = ingest_cli.resolver_vision("player", configuracion=_config(admite=admite),
                                                    construir=_construir)
        assert vision is None
        assert estado["motivo"] == ingest_cli.VISION_NO_CONFIGURADA
        assert {"proveedor": "vision-1",
                "motivo": ingest_cli.VISION_SIN_ADMITE_IMAGENES} in estado["descartes"]


def test_lo_reservado_nunca_va_a_una_vision_remota():
    vision, estado = ingest_cli.resolver_vision(
        "narrator", configuracion=_config(remoto=True, externos=True), construir=_construir)
    assert vision is None and estado["motivo"] == ingest_cli.VISION_RESERVADO_SIN_LOCAL
    publico, _ = ingest_cli.resolver_vision(
        "player", configuracion=_config(remoto=True, externos=True), construir=_construir)
    assert publico is not None and publico.provider_kind == "external"
    apagado, _ = ingest_cli.resolver_vision(
        "player", configuracion=_config(remoto=True, externos=False), construir=_construir)
    assert apagado is None


def test_sin_nada_asignado_es_no_configurada():
    vision, estado = ingest_cli.resolver_vision(None, configuracion=pia.ConfiguracionIA())
    assert vision is None and estado["motivo"] == ingest_cli.VISION_NO_CONFIGURADA


# ===========================================================================
# 6. Formulario: `admite_imagenes`
# ===========================================================================
@pytest.mark.parametrize("valor,esperado", [(True, True), ("on", True), ("true", True),
                                            (None, False), (False, False), ("0", False)])
def test_validar_opciones_acepta_admite_imagenes(valor, esperado):
    datos = {} if valor is None else {"admite_imagenes": valor}
    assert pia.validar_opciones(datos, remoto=False)["admite_imagenes"] is esperado


def test_validar_opciones_rechaza_un_admite_imagenes_raro():
    with pytest.raises(pia.DatoInvalido):
        pia.validar_opciones({"admite_imagenes": "quizas"}, remoto=False)


def test_la_funcion_vision_esta_en_uso():
    assert pia.FUNCIONES["vision"]["en_uso"] is True


# ===========================================================================
# Contexto del fichero y tipo visual
# ===========================================================================
def test_contexto_del_fichero_nombre_carpeta_y_textos_del_svg(tmp_path):
    carpeta = tmp_path / "lore"
    carpeta.mkdir()
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg"><title>Mapa del valle</title>'
           b'<text x="1" y="1">Torre &amp; puente</text></svg>')
    texto, origen = ingest_cli.contexto_del_fichero(carpeta / "mapa-del_valle.svg", svg,
                                                    "image/svg+xml")
    assert "«mapa del valle»" in texto and "«lore»" in texto
    assert "Mapa del valle." in texto and "Torre & puente." in texto
    assert origen == ["NOMBRE_DEL_FICHERO", "NOMBRE_DE_LA_CARPETA", "TEXTO_DEL_SVG"]
    assert str(tmp_path) not in texto


def test_ajustar_tipo_visual():
    from knowledge_v3.multimodal.base import SourceInput

    mapa = SourceInput(data=PNG, original_name="m.png", original_location="file:///v/m.png",
                       mime_type="image/png", source_kind="MAP")
    assert ingest_cli.ajustar_tipo_visual(mapa, None).source_kind == "IMAGE"
    assert ingest_cli.ajustar_tipo_visual(mapa, object()).source_kind == "MAP"
    nota = SourceInput(data=PNG, original_name="n.png",
                       original_location="file:///v/manuscritos/n.png",
                       mime_type="image/png", source_kind="IMAGE")
    assert ingest_cli.ajustar_tipo_visual(nota, object()).source_kind == "HANDWRITING"
    assert ingest_cli.ajustar_tipo_visual(nota, None).source_kind == "IMAGE"


# ===========================================================================
# 7. Extremo a extremo con dobles (sin Tesseract ni modelos)
# ===========================================================================
def _png_real() -> bytes:
    from PIL import Image

    salida = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 180, 120)).save(salida, format="PNG")
    return salida.getvalue()


def test_extremo_a_extremo_la_descripcion_sigue_las_reglas_del_texto(tmp_path):
    """Orden del operador: lo extraido de una descripcion visual sigue las
    MISMAS reglas que el texto. La misma frase, como descripcion de una imagen
    y como texto escrito, da las mismas decisiones del motor."""
    imagen = tmp_path / "escena.png"
    imagen.write_bytes(_png_real())
    modelo = ModeloFalso([{"description": DESCRIPCION}])
    report = ingest_cli.run_ingest(
        imagen, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA,
        visual_provider=OcrFalso(),
        vision_provider=vis.ProveedorVision([modelo]))
    assert report["totals"]["mentions"] > 0, report["totals"]
    texto = tmp_path / "escena.md"
    texto.write_text(DESCRIPCION + "\n", encoding="utf-8")
    report_texto = ingest_cli.run_ingest(
        texto, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    decisiones_texto = report_texto["totals"].get("decisions_by_outcome") or {}
    assert decisiones_texto, report_texto["totals"]
    assert (report["totals"].get("decisions_by_outcome") or {}) == decisiones_texto
    episodios = report["procedencia_paquete"]["episodes"]
    assert any(e["modality"] == "IMAGE" and e.get("text") == DESCRIPCION for e in episodios)
    codigos = [c["code"] for c in report["carencias"]]
    assert ingest_cli.IMAGEN_SIN_TEXTO in codigos
    assert ingest_cli.VISION_NO_CONFIGURADA not in codigos
    assert report["vision"]["uso"]["respondidas"] == 1


def test_extremo_a_extremo_sin_vision_no_falla_y_lo_declara(tmp_path):
    imagen = tmp_path / "escena.png"
    imagen.write_bytes(_png_real())
    report = ingest_cli.run_ingest(
        imagen, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA,
        visual_provider=OcrFalso("Sela Marrec es miembro de la Cofradia de Ambar."),
        vision_config=pia.ConfiguracionIA())
    codigos = [c["code"] for c in report["carencias"]]
    assert ingest_cli.VISION_NO_CONFIGURADA in codigos
    assert ingest_cli.IMAGEN_SIN_TEXTO not in codigos
    assert report["totals"]["mentions"] > 0
    lanes = [(e.get("metadata") or {}).get("lane")
             for e in report["procedencia_paquete"]["episodes"]]
    assert "CONTEXTO_DE_FICHERO" in lanes
