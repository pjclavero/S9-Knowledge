"""B02.4 ronda 5: fase lingüística (Stanza) y fase generativa en procesos separados (sin modelos).

`analizar(chunks)` produce un análisis serializable y versionado con las mismas
ventanas que `process`; `process(..., analisis_precalculado=...)` no toca el
analizador y deja pendiente (`stanza_no_disponible`) todo fragmento sin un
análisis que le corresponda. Nunca un éxito fingido.
"""
from __future__ import annotations

import json

import pytest

from s9k_contrato.conocimiento import BatchOutcome
from s9k_contrato.validacion import validar_lote

from fabricas import (AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, documento_stanza, fragmento)
from s9k_engine import ConfiguracionMotor, MotorIntegrado
from s9k_engine.analisis import RUTA_ESQUEMA, AnalisisInvalido, cargar

F = {"f": "+ hecho narrador"}
A = "Irene Valdés llegó a Montefrío. "
B = "Ella conoció a Tomás Ruiz. "
C = "Tomás Ruiz vive en Lugarna."


def trozos():
    return [fragmento(A, seq=0), fragmento(B, seq=1, inicio=len(A)), fragmento(C, seq=2, inicio=len(A + B))]


def documentos(chs):
    # Ventana de los tres fragmentos contiguos (la correferencia cruza el límite).
    return {chs[0].chunk_id: documento_stanza(A + B + C, entidades=[("Irene Valdés", "PER"), ("Montefrío", "LOC"),
                                                                    ("Tomás Ruiz", "PER"), ("Lugarna", "LOC")],
                                             cadenas=[["Irene Valdés", "Ella"]], pronombres=["Ella"])}


def proveedores():
    e = [("entidad", n, {"tipo": t}) for n, t in [("Irene Valdés", "persona"), ("Tomás Ruiz", "persona"),
                                                  ("Montefrío", "lugar"), ("Lugarna", "lugar")]]
    r = [("afirmacion", "llegó a", {"s": "Irene Valdés", "o": "Montefrío", **F}),
         ("afirmacion", "conoció a", {"s": "Irene Valdés", "o": "Tomás Ruiz", **F}),
         ("afirmacion", "vive en", {"s": "Tomás Ruiz", "o": "Lugarna", **F})]
    return GeneradorFalso(e, r), VerificadorFalso(identidad=lambda _: "misma")


class AnalizadorProhibido:
    """La fase 2 no puede cargar ni llamar a Stanza."""

    def analizar_ventana(self, chunks):
        raise AssertionError("la fase 2 llamó al analizador")

    analizar = analizar_ventana


def _sin_variables(lote) -> dict:
    d = lote.model_dump(mode="json")
    d.pop("created_at")
    d["metrics"].pop("wall_seconds")
    for u in ("usage_generation", "usage_verification"):          # tiempos medidos, no contenido
        for k in [k for k in d["metrics"][u] if k.endswith("_seconds")]:
            d["metrics"][u].pop(k)
    return d


def fase1(chs, **conf):
    an = AnalizadorFalso(documentos(chs))
    datos = MotorIntegrado(ConfiguracionMotor(**conf), analizador=an).analizar(chs)
    return json.dumps(datos, ensure_ascii=False), an


def test_fase2_sin_stanza_da_el_mismo_lote_que_el_proceso_unico_y_respeta_el_esquema():
    chs = trozos()
    texto, an = fase1(chs)
    assert an.llamadas == 1                                   # una ventana con los tres fragmentos
    datos = json.loads(texto)
    assert datos["ventanas"] == [[c.chunk_id for c in chs]]
    assert datos["esquema"] == "s9k-analisis-linguistico" and datos["version_esquema"] == "1.0.0"
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.validate(datos, json.loads(RUTA_ESQUEMA.read_text()))

    gen, ver = proveedores()
    unico = MotorIntegrado(analizador=AnalizadorFalso(documentos(chs))).process(chs, contexto(gen, ver))
    gen, ver = proveedores()
    separado = MotorIntegrado(analizador=AnalizadorProhibido()).process(chs, contexto(gen, ver),
                                                                         analisis_precalculado=texto)
    assert validar_lote(separado, {c.chunk_id: c for c in chs}) == []
    assert separado.outcome == BatchOutcome.completo and len(separado.claims) == 3
    assert _sin_variables(separado) == _sin_variables(unico)
    # También sin analizador alguno (proceso de la fase 2 sin Stanza instalado/cargado).
    gen, ver = proveedores()
    sin = MotorIntegrado(analizador=None).process(chs, contexto(gen, ver), analisis_precalculado=json.loads(texto))
    assert _sin_variables(sin) == _sin_variables(unico)


def test_fragmento_sin_analisis_o_con_otro_texto_queda_pendiente_no_procesado():
    chs = trozos()
    texto, _ = fase1(chs[:2])                                 # la fase 1 no vio el tercero
    cambiado = fragmento(B.replace("conoció", "conocio"), seq=1, inicio=len(A))
    gen, ver = proveedores()
    lote = MotorIntegrado(analizador=AnalizadorProhibido()).process(
        [chs[0], cambiado, chs[2]], contexto(gen, ver), analisis_precalculado=texto)
    assert lote.chunk_ids_processed == [chs[0].chunk_id]
    assert set(lote.chunk_ids_pending) == {cambiado.chunk_id, chs[2].chunk_id} and not lote.chunk_ids_failed
    assert lote.outcome == BatchOutcome.parcial
    motivos = {i.message_es for i in lote.issues if i.code == "stanza_no_disponible"}
    assert any("analisis_ausente" in m for m in motivos) and any("analisis_de_otro_fragmento" in m for m in motivos)
    assert all(i.retryable for i in lote.issues if i.code == "stanza_no_disponible")


@pytest.mark.parametrize("caso", ["correferencia", "ventana", "version_esquema", "clave_extra", "boveda",
                                  "conversion", "modelos_alterados"])
def test_analisis_incompatible_o_invalido_deja_todo_pendiente(caso):
    chs = trozos()
    texto, _ = fase1(chs)
    d = json.loads(texto)
    conf = {}
    if caso == "correferencia":
        conf = {"correferencia": False}
    elif caso == "ventana":
        conf = {"max_caracteres_ventana": 900}
    elif caso == "version_esquema":
        d["version_esquema"] = "2.0.0"
    elif caso == "clave_extra":
        next(iter(d["fragmentos"].values()))["resultado"]["menciones"][0]["inventada"] = 1
    elif caso == "boveda":
        d["vault_id"] = "otra-boveda"
        for f in d["fragmentos"].values():
            f["identidad"]["vault_id"] = "otra-boveda"
    elif caso == "conversion":
        d["motor"]["version_conversion"] = "conv-0"
    elif caso == "modelos_alterados":
        d["stanza"]["modelos"].append({"provider_id": "x", "capability": "y", "model": "z"})
    if caso in ("version_esquema", "clave_extra", "modelos_alterados"):
        with pytest.raises(AnalisisInvalido):
            cargar(d)
    gen, ver = proveedores()
    lote = MotorIntegrado(ConfiguracionMotor(**conf), analizador=AnalizadorProhibido()).process(
        chs, contexto(gen, ver), analisis_precalculado=d)
    assert not lote.chunk_ids_processed and len(lote.chunk_ids_pending) == 3
    assert lote.outcome != BatchOutcome.completo and not lote.claims
    assert gen.peticiones == []                               # sin análisis no se gasta ninguna llamada


def test_analizar_rechaza_mezclar_bovedas():
    a = fragmento(A, seq=0)
    b = fragmento(C, seq=0, vault="otra-boveda")
    with pytest.raises(ValueError, match="AISLAMIENTO_BOVEDA"):
        MotorIntegrado(analizador=AnalizadorFalso()).analizar([a, b])
