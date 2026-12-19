# -*- coding: utf-8 -*-
"""P4 · A20/H-07 — desde el formulario del panel hasta el plan sellado.

LO QUE SE MIDE AQUI
-------------------
El tramo de PRODUCTO de la cadena, con la app real, la cola real, el worker real
y el almacen de revision real (sin Neo4j: la observacion del grafo la responde
`grafo_doble`, que es lo unico que este modulo no mide):

    formulario (fuente + sesion de revelacion) -> validacion del panel
      -> payload del trabajo -> worker -> ingesta -> propuestas
      -> aprobacion -> SELLADO -> plan con visibilidad y sesion en cada operacion

Lo que el writer hace con eso lo miden `data-engine/app/tests/
test_p4_visibilidad_de_extremo_a_extremo.py` (doble del driver) y
`viewer/tests/test_p4_visibilidad_writer_a_visor_neo4j.py` (Neo4j real y
politica de lectura real).

LAS DOS REGLAS QUE NO SE NEGOCIAN
---------------------------------
* La SESION DE REVELACION la escribe una persona. El panel no la deduce de la
  carpeta `sesion-NN` (docs/90 §7 ter): aqui se ingiere material de
  `sesion-05` declarando la sesion 2, y lo que viaja es 2.
* La VISIBILIDAD es la que la carpeta asigna (docs/89 §3). Lo que no se puede
  clasificar por carpeta (catalogo plano) viaja como NO DECLARADA, y el writer
  la escribe `secret`.

Cada afirmacion que falla lo hace con un PREFIJO `P4 <CAUSA>:` para el
calibrador `scripts/calibracion/mutaciones_p4_visibilidad.py`.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from app import jobs_client, sources_catalog

from test_panel_operations_alta_fuente import (  # noqa: F401
    EJEMPLOS,
    SLOT,
    _correr_worker,
    _csrf_del_formulario,
    _entorno_limpio,
    _opciones,
    _grafo_de_mentira,
    _salud_aislada,
    auth_on,
    cola,
    operador,
    panel_on,
    real_app,
)
from test_panel_apply_desde_la_ui import (  # noqa: E402
    _aplicable,
    _decidir,
    _filas_de_plan,
    _propuestas,
)

#: Workspace PROPIO, declarado una sola vez: en el perfil de la boveda.
WS = "ws-p4-panel"
PARTIDA = "p4-campana"

FUENTES = {
    "compartida": ("compartido", "lore", "nota-compartida.md"),
    "reservada": ("reservado", "lore", "nota-reservada.md"),
    "acta": ("partidas", PARTIDA, "sesiones", "sesion-05", "acta.md"),
    "secreto": ("partidas", PARTIDA, "secretos", "el-secreto.md"),
}


@pytest.fixture
def boveda(tmp_path, monkeypatch) -> Path:
    """Una boveda de un juego con material en cuatro carpetas de §3."""
    raiz = tmp_path / "bovedas"
    juego = raiz / "p4juego"
    juego.mkdir(parents=True)
    for nombre in (sources_catalog.NOMBRE_PERFIL, sources_catalog.NOMBRE_CATALOGO):
        documento = json.loads((EJEMPLOS / nombre).read_text(encoding="utf-8"))
        documento["workspace"] = WS
        if documento.get("source_asset_id", "").startswith("profile:"):
            documento["source_asset_id"] = f"profile:{WS}"
        (juego / nombre).write_text(json.dumps(documento, ensure_ascii=False),
                                    encoding="utf-8")
    texto = (EJEMPLOS / "nota-cofradia-de-ambar.md").read_text(encoding="utf-8")
    for partes in FUENTES.values():
        ruta = juego.joinpath(*partes)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_text(texto, encoding="utf-8")
    monkeypatch.setenv(sources_catalog.ENV_RAIZ_BOVEDAS, str(raiz))
    monkeypatch.setenv(sources_catalog.ENV_EXIGIR_MONTAJE, "0")
    monkeypatch.delenv(sources_catalog.ENV_DIRECTORIO_DE_FUENTES, raising=False)
    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", WS)
    return raiz


def _pantalla(operador) -> str:
    r = operador.get(SLOT.prefix)
    assert r.status_code == 200, r.status_code
    return r.text


def _handle(html: str, fichero: str) -> str:
    bloque = re.search(r'data-role="selector-fuente".*?</select>', html, re.S)
    assert bloque, "no hay selector de fuente"
    # El titulo que pinta el catalogo es el nombre del fichero sin extension y
    # con espacios (`sources_catalog._titulo`).
    aguja = Path(fichero).stem.replace("-", " ").lower()
    for valor, texto in re.findall(r'<option value="([^"]+)"[^>]*>(.*?)</option>',
                                   bloque.group(0), re.S):
        if aguja in texto.lower():
            return valor
    raise AssertionError(f"la pantalla no ofrece {fichero!r}")


def _solicitar(operador, html: str, clave: str, sesion: str | None = None):
    datos = {"fuente": _handle(html, FUENTES[clave][-1]),
             "csrf_token": _csrf_del_formulario(html)}
    if sesion is not None:
        datos["sesion_revelacion"] = sesion
    return operador.post("/panel/operations/ingestas", data=datos)


def _pendientes(cola) -> list:
    store = jobs_client._load_job_store()
    return store.list_jobs(status="pending", db_path=str(cola))


def _payload_unico(cola) -> tuple[dict, dict]:
    jobs = _pendientes(cola)
    assert len(jobs) == 1, f"se esperaba un trabajo y hay {len(jobs)}"
    return jobs[0], json.loads(jobs[0]["payload_json"])


def _aviso(respuesta) -> str:
    assert respuesta.status_code == 303, respuesta.text[:300]
    m = re.search(r"aviso=([A-Z_]+)", respuesta.headers["location"])
    return m.group(1) if m else ""


# ===========================================================================
# 1. EL FORMULARIO PIDE LA SESION, Y LO DICE EN LENGUAJE DE PRODUCTO
# ===========================================================================
def test_el_formulario_pide_la_sesion_de_revelacion(real_app, panel_on, cola,
                                                     operador, boveda):
    html = _pantalla(operador)
    formulario = re.search(r'data-role="form-ingesta".*?</form>', html, re.S)
    assert formulario, "no hay formulario de ingesta"
    campos = set(re.findall(r'name="([^"]+)"', formulario.group(0)))
    assert campos == {"fuente", "csrf_token", "sesion_revelacion"}, (
        f"P4 SIN CAMPO: el formulario no pide la sesion de revelacion ({campos})"
    )
    texto = re.sub(r"\s+", " ", formulario.group(0))
    assert "Sesión de revelación" in texto
    assert "0 si lo saben desde el principio" in texto
    # NO se rellena con nada: ni con la sesion de la carpeta ni con un 0.
    campo = re.search(r'<input[^>]*name="sesion_revelacion"[^>]*>', formulario.group(0))
    assert campo and "value=" not in campo.group(0), (
        f"P4 SESION DERIVADA: el campo viene relleno ({campo.group(0) if campo else ''})"
    )


# ===========================================================================
# 2. LA VISIBILIDAD DE LA CARPETA VIAJA EN EL TRABAJO
# ===========================================================================
@pytest.mark.parametrize("clave,sesion,nivel", [
    ("compartida", None, "player"),
    ("reservada", None, "narrator"),
    ("secreto", "1", "secret"),
])
def test_la_visibilidad_de_la_carpeta_viaja_en_el_trabajo(
        real_app, panel_on, cola, operador, boveda, clave, sesion, nivel):
    envio = _solicitar(operador, _pantalla(operador), clave, sesion)
    assert "solicitado=" in envio.headers.get("location", ""), envio.headers
    job, payload = _payload_unico(cola)
    assert payload["visibility"] == nivel, (
        f"P4 PANEL PIERDE: la carpeta dice {nivel!r} y el trabajo lleva "
        f"{payload['visibility']!r}"
    )
    assert job["workspace"] == WS


def test_el_material_de_todo_el_juego_no_lleva_sesion(real_app, panel_on, cola,
                                                      operador, boveda):
    _solicitar(operador, _pantalla(operador), "compartida")
    _job, payload = _payload_unico(cola)
    assert "known_from_session" not in payload, (
        "P4 SESION SIN PARTIDA: el material de todo el juego lleva sesion"
    )
    assert payload["partida_id"] is None


def test_el_catalogo_plano_no_declara_visibilidad(real_app, panel_on, cola,
                                                  operador, monkeypatch):
    """Sin carpetas no hay clasificacion: su `secret` es el defecto, no una
    decision (docs/90 §7 bis). Viaja como NO DECLARADA y el writer lo dira."""
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    html = _pantalla(operador)
    opciones = _opciones(html)
    assert opciones, "el catalogo plano no ofrece ninguna fuente"
    envio = operador.post(
        "/panel/operations/ingestas",
        data={"fuente": opciones[0], "csrf_token": _csrf_del_formulario(html)},
    )
    assert "solicitado=" in envio.headers.get("location", ""), envio.headers
    _job, payload = _payload_unico(cola)
    assert payload["visibility"] is None, (
        f"P4 PLANO: el catalogo plano declara {payload['visibility']!r} como si "
        "una carpeta lo hubiese decidido"
    )


# ===========================================================================
# 3. LA SESION DE REVELACION: DECLARADA, VALIDADA Y NUNCA DEDUCIDA
# ===========================================================================
def test_la_sesion_declarada_viaja_y_no_la_de_la_carpeta(real_app, panel_on, cola,
                                                         operador, boveda):
    """Material de `sesion-05` revelado en la sesion 2: viaja el 2."""
    envio = _solicitar(operador, _pantalla(operador), "acta", "2")
    assert "solicitado=" in envio.headers.get("location", ""), (
        f"P4 SIN SESION: con la sesion indicada el panel no encolo "
        f"({envio.headers.get('location')})"
    )
    _job, payload = _payload_unico(cola)
    assert payload.get("known_from_session") == 2, (
        f"P4 SESION IGNORADA: la persona declaro 2 y el trabajo lleva "
        f"{payload.get('known_from_session')!r}"
    )
    assert payload["partida_id"] == PARTIDA
    assert payload["visibility"] == "player"


def test_la_sesion_cero_es_una_declaracion_valida(real_app, panel_on, cola,
                                                  operador, boveda):
    _solicitar(operador, _pantalla(operador), "secreto", "0")
    _job, payload = _payload_unico(cola)
    assert payload.get("known_from_session") == 0, (
        f"P4 SESION IGNORADA: 0 se convirtio en {payload.get('known_from_session')!r}"
    )


def test_material_de_partida_sin_sesion_no_se_encola_y_se_dice(
        real_app, panel_on, cola, operador, boveda):
    envio = _solicitar(operador, _pantalla(operador), "acta")
    assert _aviso(envio) == "PARTIDA_SIN_SESION_DECLARADA", (
        f"P4 SIN SESION: el panel no rechazo la fuente de partida sin sesion "
        f"({envio.headers.get('location')})"
    )
    assert not _pendientes(cola), "P4 SIN SESION: se encolo un trabajo que el motor rechazara"
    pantalla = operador.get(envio.headers["location"]).text
    bloque = re.search(r'data-role="aviso".*?</section>', pantalla, re.S)
    assert bloque, "P4 SIN SESION: la pantalla no pinta el aviso"
    assert "«Sesión de revelación»" in bloque.group(0), (
        "P4 SIN SESION: el aviso no le dice al operador que campo rellenar"
    )
    assert "vuelve a solicitar" in bloque.group(0)


@pytest.mark.parametrize("valor", ["-1", "tres", "1.5", "1e3", "+2", "٣",
                                   "1234567"])
def test_una_sesion_que_no_es_un_numero_se_rechaza(real_app, panel_on, cola,
                                                   operador, boveda, valor):
    envio = _solicitar(operador, _pantalla(operador), "acta", valor)
    assert _aviso(envio) == "SESION_DE_REVELACION_INVALIDA", (
        f"P4 SIN SESION: {valor!r} dio {envio.headers.get('location')}"
    )
    assert not _pendientes(cola)


def test_sesion_para_material_de_todo_el_juego_no_se_descarta_en_silencio(
        real_app, panel_on, cola, operador, boveda):
    envio = _solicitar(operador, _pantalla(operador), "compartida", "3")
    assert _aviso(envio) == "SESION_DE_REVELACION_SIN_PARTIDA", (
        f"P4 SESION SIN PARTIDA: {envio.headers.get('location')}"
    )
    assert not _pendientes(cola)


# ===========================================================================
# 4. LA CADENA ENTERA HASTA EL PLAN SELLADO
# ===========================================================================
@pytest.fixture
def revision_on():
    """El hueco de revision, para que el sellado lea el mismo almacen."""
    os.environ["S9K_PANEL_C_ENABLED"] = "true"
    yield
    os.environ.pop("S9K_PANEL_C_ENABLED", None)


def _sellar_una(operador, cola, clave: str, sesion: str | None = None) -> dict:
    """formulario -> worker -> propuesta aprobada -> sellado. Devuelve el plan."""
    from app.services.v3_apply import ReviewApplyService

    envio = _solicitar(operador, _pantalla(operador), clave, sesion)
    assert "solicitado=" in envio.headers.get("location", ""), envio.headers
    job, _payload = _payload_unico(cola)
    assert _correr_worker(cola) == 1
    store = jobs_client._load_job_store()
    final = store.get_job(job["job_id"], db_path=str(cola))
    assert final["status"] == "complete", (
        f"P4 CADENA: la ingesta termino {final['status']}: {final.get('error_message')}"
    )
    propuestas = _propuestas(Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"]))
    elegida = _aplicable(propuestas, job["job_id"])
    assert elegida is not None, "ninguna propuesta aplicable: el caso no mide nada"
    _decidir(elegida, "APPROVE")
    ReviewApplyService().sellar(workspace=WS, job_id=job["job_id"])
    filas = _filas_de_plan(Path(os.environ["S9K_V3_REVIEW_DATABASE_PATH"]))
    assert filas, "P4 CADENA: no hay plan sellado"
    return json.loads(filas[-1]["plan_json"])


def test_lo_de_compartido_se_sella_con_visibilidad_de_jugador(
        real_app, panel_on, revision_on, cola, operador, boveda):
    plan = _sellar_una(operador, cola, "compartida")
    ops = plan["mutation_operations"]
    assert ops
    perdidas = [o["operation_id"] for o in ops if o["payload"].get("visibility") != "player"]
    assert not perdidas, (
        f"P4 CADENA: la visibilidad de `compartido/` se perdio por el camino en {perdidas}"
    )
    assert all("known_from_session" not in o["payload"] for o in ops)


def test_lo_de_una_partida_se_sella_con_su_sesion_y_su_visibilidad(
        real_app, panel_on, revision_on, cola, operador, boveda):
    plan = _sellar_una(operador, cola, "acta", "2")
    assert plan.get("partida_id") == PARTIDA
    ops = plan["mutation_operations"]
    assert ops
    for o in ops:
        assert o["payload"].get("known_from_session") == 2, (
            f"P4 CADENA: {o['operation_id']} se sello con sesion "
            f"{o['payload'].get('known_from_session')!r}"
        )
        assert o["payload"].get("visibility") == "player", (
            f"P4 CADENA: {o['operation_id']} se sello con visibilidad "
            f"{o['payload'].get('visibility')!r}"
        )


# ===========================================================================
# 5. YA EXISTE CON OTRA VISIBILIDAD: acuse veraz, remedio que existe, sin bucle
# ===========================================================================
class _Rechazo:
    def __init__(self, code, detail):
        self.code = code
        self.detail = detail


_PLAN_UNA_AFIRMACION = {"mutation_operations": [
    {"operation_id": "op:a", "operation_type": "CREATE_ASSERTION", "decision_id": "d1"},
    {"operation_id": "op:e", "operation_type": "CREATE_ENTITY", "decision_id": "d2"},
]}


@pytest.mark.parametrize("operacion", ["op:a", "op:e"])
def test_ya_existe_con_otra_visibilidad_no_culpa_a_otra_ingesta(operacion):
    from app.services import v3_apply as va

    rechazo = _Rechazo("EXEC_TARGET_ALREADY_EXISTS",
                       {"operation_id": operacion, "otra_visibilidad": True})
    conflicto = va.clasificar_conflicto([rechazo], _PLAN_UNA_AFIRMACION)
    assert conflicto and conflicto["operador"] == "APPLY_REJECTED_OTRA_VISIBILIDAD", (
        f"P4 OTRA VISIBILIDAD: la misma fuente con otra visibilidad se anuncia como "
        f"{conflicto and conflicto['operador']!r}"
    )
    # Sin la marca del writer sigue siendo el «ya existe» de siempre.
    sin_marca = va.clasificar_conflicto(
        [_Rechazo("EXEC_TARGET_ALREADY_EXISTS", {"operation_id": "op:a"})],
        _PLAN_UNA_AFIRMACION)
    assert sin_marca["operador"] == "APPLY_REJECTED_AFIRMACION_YA_EXISTE"


def test_ya_existe_con_otra_visibilidad_bloquea_preparar_hasta_cambiar_una_decision():
    from app.services import v3_apply as va

    fila = {"apply_notes_json": json.dumps([va.NOTA_CONFLICTO_DE_VISIBILIDAD])}
    causa = va.causa_de_superseded(fila)
    assert causa == "PLAN_SUPERSEDED_OTRA_VISIBILIDAD", (
        f"P4 OTRA VISIBILIDAD: el plan superseded no dice su causa ({causa})"
    )
    estado = va.EstadoDelPlan(estado="superseded", aprobadas=1, causa_superseded=causa)
    assert estado.sellable is False, (
        "P4 BUCLE: se ofrece volver a preparar lo que va a abortar igual"
    )
    # Cambiar una decision lo levanta (es la causa generica que `estado` pone).
    levantado = va.EstadoDelPlan(estado="superseded", aprobadas=1,
                                 causa_superseded="PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO")
    assert levantado.sellable is True


def test_las_frases_de_otra_visibilidad_dicen_la_verdad_y_un_remedio_que_existe():
    from app import panel_errors
    from app.services import v3_apply as va

    for codigo in ("APPLY_REJECTED_OTRA_VISIBILIDAD", "PLAN_SUPERSEDED_OTRA_VISIBILIDAD"):
        assert codigo in va.CODIGOS
        frase = panel_errors.CATALOGO.get(codigo, "")
        assert "otra visibilidad" in frase and "otra ingesta" not in frase, (
            f"P4 OTRA VISIBILIDAD: {codigo}: {frase!r}"
        )
        assert "no se cambia desde aquí" in frase, frase
        assert "rechaza en la revisión" in frase, frase


def test_la_pantalla_dice_que_mover_un_fichero_no_cambia_lo_anadido(
        real_app, panel_on, cola, operador, boveda):
    html = _pantalla(operador)
    aviso = re.search(r'data-role="mover-no-cambia-lo-anadido">(.*?)</p>', html, re.S)
    assert aviso and "no cambia la visibilidad de lo que ya se añadió" in re.sub(
        r"\s+", " ", aviso.group(1)), "P4 PANTALLA: no se avisa de que mover no cambia lo añadido"
    # Y quién lo verá, en lenguaje de producto: ni un código interno a la vista.
    tabla = re.search(r'data-role="ambito-de-fuentes".*?</table>', html, re.S).group(0)
    celdas = re.findall(r'data-col="visibilidad">(.*?)</td>', tabla)
    assert set(celdas) == {"Jugadores", "Narración", "Secreto"}, (
        f"P4 PANTALLA: la columna de visibilidad no habla en lenguaje de producto ({celdas})"
    )
