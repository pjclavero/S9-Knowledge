# -*- coding: utf-8 -*-
"""N-4 (M-1): QUÉ CARPETA ES UN JUEGO, y cuál está repetida, con UNA sola regla.

`docs/v3/66` §N-4 tiene la tabla de consumidores: todo sitio que enumera las
carpetas de la bóveda, lee `perfil-operador.json` o decide qué es un juego.
Ninguno tiene su propio bucle: preguntan a `viewer/app/boveda_juegos.py`.

Este fichero es la prueba POR PROPIEDAD de esa tabla. Para CADA consumidor,
los MISMOS casos sobre la misma bóveda de dos juegos (A en `l5r/`, B en
`trudvang/`):

  - `_copia/`  : carpeta que empieza por «_», con un perfil que declara A y
                 una fuente dentro;
  - `.copia/`  : carpeta oculta, igual;
  - `l5r-enlace`: enlace simbólico a la carpeta de A;
  - `l5r-copia/`: carpeta normal que declara A otra vez (juego REPETIDO);
  - control    : la bóveda sin nada más.

Y se mira lo que cada consumidor OFRECE (fuentes del catálogo, juegos de la
pantalla, carpeta de las etiquetas, juegos de la autoridad), no solo un
recuento de duplicados. Lo que el worker INGIERE está en
`data-engine/app/tests/test_m1_revalidacion_del_juego.py`, con los mismos
casos y sin `S9K_VAULT_ROOT` en su entorno.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

WS_A = "n4-leyenda"
WS_B = "n4-trudvang"

#: Las fuentes de cada carpeta llevan su nombre: así se ve de DÓNDE sale cada
#: fuente ofrecida, no solo cuántas hay.
CASOS = ("control", "guion", "oculta", "enlace", "repetido")
EXTRA = {"guion": "_copia", "oculta": ".copia", "enlace": "l5r-enlace",
         "repetido": "l5r-copia"}


def _perfil(carpeta: Path, ws: str) -> None:
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "perfil-operador.json").write_text(json.dumps({"workspace": ws}),
                                                   encoding="utf-8")


def _fuente(carpeta: Path) -> None:
    destino = carpeta / "compartido" / "lore" / f"de-{carpeta.name.strip('._')}.md"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text("Material de %s.\n" % carpeta.name, encoding="utf-8")


def _boveda(raiz: Path, caso: str) -> Path:
    _perfil(raiz / "l5r", WS_A)
    _fuente(raiz / "l5r")
    _perfil(raiz / "trudvang", WS_B)
    _fuente(raiz / "trudvang")
    if caso == "enlace":
        os.symlink(raiz / "l5r", raiz / "l5r-enlace", target_is_directory=True)
    elif caso != "control":
        extra = raiz / EXTRA[caso]
        _perfil(extra, WS_A)
        _fuente(extra)
    return raiz


@pytest.fixture(params=CASOS)
def boveda(request, tmp_path, monkeypatch):
    from app.config import get_settings

    raiz = _boveda(tmp_path / "bovedas", request.param)
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    monkeypatch.setenv("S9K_VAULT_REQUIRE_MOUNT", "0")
    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", WS_A)
    get_settings.cache_clear()
    yield request.param, raiz
    get_settings.cache_clear()


def _env(raiz: Path) -> dict:
    return {"S9K_VAULT_ROOT": str(raiz), "S9K_VAULT_REQUIRE_MOUNT": "0",
            "S9K_DEFAULT_WORKSPACE": WS_A}


# --- 1. autoridad de workspace ----------------------------------------------

def test_autoridad(boveda):
    from app.authz import autoridad_workspace

    caso, raiz = boveda
    resuelta = autoridad_workspace.resolver(_env(raiz))
    if caso == "repetido":
        assert resuelta.juegos == (WS_B,) and resuelta.juegos_duplicados == (WS_A,), (
            "la autoridad cargó un juego que dos carpetas declaran")
    else:
        assert resuelta.juegos == (WS_A, WS_B) and resuelta.juegos_duplicados == (), (
            f"{caso}: una carpeta que no es de juego cuenta para la autoridad")


def test_autoridad_lee_los_perfiles_con_la_regla_unica(boveda):
    """Las rutas de perfil de la autoridad son exactamente las de la regla."""
    from app import boveda_juegos
    from app.authz import autoridad_workspace

    caso, raiz = boveda
    leidas = {p.parent.name for p, _ws in
              autoridad_workspace._declaraciones_por_carpeta(_env(raiz), None)}
    assert not leidas & {"_copia", ".copia", "l5r-enlace"}, (
        f"{caso}: la autoridad lee el perfil de una carpeta que no es de juego")
    assert leidas == {c for c, _ws in boveda_juegos.declaraciones(raiz)}, (
        f"{caso}: la autoridad no lee los perfiles con la regla única")


# --- 2. catálogo de fuentes: lo que se OFRECE --------------------------------

def test_catalogo_ofrece_solo_material_de_carpetas_de_juego(boveda):
    from app import sources_catalog

    caso, raiz = boveda
    fuentes, rechazos = sources_catalog.listar_fuentes_boveda(_env(raiz))
    por_carpeta = {f.ambito.carpeta_juego: f.ambito.workspace for f in fuentes}
    if caso == "repetido":
        assert por_carpeta == {"trudvang": WS_B}, (
            f"se ofrecen fuentes de un juego repetido: {por_carpeta}")
        assert {r["ruta"] for r in rechazos
                if r["motivo"] == sources_catalog.MOTIVO_JUEGO_REPETIDO} == {"l5r", "l5r-copia"}
    else:
        assert por_carpeta == {"l5r": WS_A, "trudvang": WS_B}, (
            f"{caso}: el catálogo ofrece material de una carpeta que no es de "
            f"juego: {por_carpeta}")
    if caso in ("guion", "oculta", "enlace"):
        rechazada = [r for r in rechazos if r["ruta"] == EXTRA[caso]]
        assert [r["motivo"] for r in rechazada] == [sources_catalog.MOTIVO_NO_ES_JUEGO], (
            f"{caso}: la carpeta que no es de juego desaparece sin decirlo")
    assert all(not f.ruta.is_relative_to(raiz / EXTRA.get(caso, "-")) for f in fuentes
               if caso != "control")


def test_catalogo_partidas_descubiertas(boveda):
    """Lo mismo por la otra puerta del catálogo (la enumeración de partidas)."""
    from app import sources_catalog

    caso, raiz = boveda
    sesion = "partidas/mesa-x/material-jugadores/nota.md"
    origen = raiz / (EXTRA[caso] if caso in ("guion", "oculta") else "l5r") / sesion
    origen.parent.mkdir(parents=True, exist_ok=True)
    origen.write_text("Nota.\n", encoding="utf-8")
    vistas = sources_catalog.partidas_descubiertas_en_boveda(WS_A, _env(raiz))
    if caso in ("guion", "oculta"):
        assert vistas == [], f"{caso}: se descubre una partida fuera de un juego"
    elif caso == "repetido":
        assert vistas == []
    else:
        assert vistas == ["mesa-x"], (caso, vistas)


# --- 3. pantalla de juegos y alta -------------------------------------------

def test_pantalla_de_juegos_y_alta(boveda):
    from app import glosario_juego as gj

    caso, raiz = boveda
    # Estos perfiles solo declaran `workspace` (no son perfiles completos para
    # el motor), así que su estado no es «dado de alta»; lo que se mira es QUÉ
    # carpetas se ofrecen y cuáles salen como repetidas.
    juegos = {j.carpeta: j.estado for j in gj.listar_juegos()}
    if caso == "repetido":
        assert set(juegos) == {"l5r", "l5r-copia", "trudvang"}
        assert juegos["l5r"] == juegos["l5r-copia"] == gj.JUEGO_REPETIDO
        assert juegos["trudvang"] != gj.JUEGO_REPETIDO
    else:
        assert set(juegos) == {"l5r", "trudvang"}, (
            f"{caso}: la pantalla de juegos ofrece una carpeta que no es de juego: "
            f"{sorted(juegos)}")
        assert gj.JUEGO_REPETIDO not in juegos.values()
    if caso in ("guion", "oculta", "enlace"):
        with pytest.raises(gj.JuegoNoEncontrado):
            gj.juego_por_carpeta(EXTRA[caso])
    declarados, ilegibles = gj.declaraciones_en_la_boveda()
    assert ilegibles == []
    assert set(declarados) == {WS_A, WS_B}
    assert declarados[WS_A] in ("l5r", "l5r-copia")


# --- 4. etiquetas y escritor de etiquetas ------------------------------------

def test_etiquetas_y_escritor_de_etiquetas(boveda):
    from app import presentacion_etiquetas as pe

    caso, raiz = boveda
    carpeta = pe.carpeta_de_juego_de_workspace(WS_A, _env(raiz))
    if caso == "repetido":
        assert carpeta is None, (
            "con el juego repetido se elige una carpeta para escribir su nombre")
    else:
        assert carpeta == raiz / "l5r", (
            f"{caso}: la etiqueta de A se resuelve contra {carpeta}")
    assert pe.carpeta_de_juego_de_workspace(WS_B, _env(raiz)) == raiz / "trudvang"


# --- 5. health ----------------------------------------------------------------

def test_health(boveda):
    from app.health import checks

    caso, raiz = boveda
    _estado, _motivo, carpetas, _configurada, _contrato = checks._sondear_boveda(str(raiz), "0")
    esperadas = {"l5r", "trudvang"} | ({"l5r-copia"} if caso == "repetido" else set())
    assert set(carpetas) == esperadas, (
        f"{caso}: el health diagnostica como juego una carpeta que no lo es: "
        f"{sorted(carpetas)}")


# --- 6. preflight (la autoridad con el catálogo INYECTADO) -------------------

def test_preflight(boveda):
    from app import sources_catalog
    from app.authz import autoridad_workspace

    caso, raiz = boveda
    env = _env(raiz)
    declaradas = autoridad_workspace.declaraciones_de_perfil(env, sources_catalog)
    repetidos = autoridad_workspace.juegos_duplicados_de_perfil(env, sources_catalog)
    assert declaradas == [WS_A, WS_B]
    assert repetidos == ([WS_A] if caso == "repetido" else []), (
        f"{caso}: el preflight no ve el juego repetido igual que el visor")


# --- 7. la regla misma --------------------------------------------------------

def test_la_regla_unica(boveda):
    from app import boveda_juegos

    caso, raiz = boveda
    nombres = {c.name for c in boveda_juegos.carpetas_de_juego(raiz)}
    if caso == "repetido":
        assert nombres == {"l5r", "l5r-copia", "trudvang"}
        assert boveda_juegos.repetidos(raiz) == {WS_A: ("l5r", "l5r-copia")}
        assert boveda_juegos.carpeta_del_juego(raiz, WS_A) is None
    else:
        assert nombres == {"l5r", "trudvang"}, caso
        assert boveda_juegos.repetidos(raiz) == {}
        assert boveda_juegos.carpeta_del_juego(raiz, WS_A) == raiz / "l5r"
    if caso in ("guion", "oculta", "enlace"):
        assert boveda_juegos.carpetas_que_no_son_de_juego(raiz) == [EXTRA[caso]]


# --- 8. UN JUEGO ES SU CARPETA (`docs/89` §2): carpetas SIN perfil -------------
#
# El árbol real del operador: `<juego>/{archivo,compartido/{lore,manuales},
# entrada,partidas/<p>,referencia,reservado/{lore,manuales}}`, SIN perfil, sin
# `_plantilla` ni `sesiones`. El contrato no exige perfil: la carpeta ES el
# juego. Todos los consumidores lo ven con la MISMA regla.

def _arbol_sin_perfil(raiz: Path, juego: str) -> None:
    for sub in ("archivo", "compartido/lore", "compartido/manuales", "entrada",
                "partidas/campana/notas-narrador", "referencia", "reservado/lore",
                "reservado/manuales"):
        (raiz / juego / sub).mkdir(parents=True, exist_ok=True)
    (raiz / juego / "compartido" / "lore" / "clanes.md").write_text("Clanes.\n", encoding="utf-8")
    (raiz / juego / "reservado" / "lore" / "secretos.md").write_text("Secreto.\n", encoding="utf-8")


@pytest.fixture
def sin_perfil(tmp_path, monkeypatch):
    from app.config import get_settings

    raiz = tmp_path / "bovedas"
    _arbol_sin_perfil(raiz, "l5r")
    _arbol_sin_perfil(raiz, "trudvang")
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    monkeypatch.setenv("S9K_VAULT_REQUIRE_MOUNT", "0")
    monkeypatch.delenv("S9K_DEFAULT_WORKSPACE", raising=False)
    get_settings.cache_clear()
    yield raiz
    get_settings.cache_clear()


def _env_sin_perfil(raiz: Path) -> dict:
    return {"S9K_VAULT_ROOT": str(raiz), "S9K_VAULT_REQUIRE_MOUNT": "0"}


def test_juego_sin_perfil_reconocido_por_todos_los_consumidores(sin_perfil):
    from app import boveda_juegos, sources_catalog
    from app import glosario_juego as gj
    from app import presentacion_etiquetas as pe
    from app.authz import autoridad_workspace

    raiz = sin_perfil
    assert boveda_juegos.declaraciones(raiz) == [("l5r", "l5r"), ("trudvang", "trudvang")], (
        "JUEGO_SIN_PERFIL: la regla no reconoce la carpeta sin perfil como su juego")
    resuelta = autoridad_workspace.resolver(_env_sin_perfil(raiz))
    assert resuelta.juegos == ("l5r", "trudvang"), resuelta.diagnostico()
    fuentes, _rechazos = sources_catalog.listar_fuentes_boveda(_env_sin_perfil(raiz))
    vistos = {(f.ambito.workspace, f.ruta.relative_to(raiz).as_posix(), f.ambito.visibility)
              for f in fuentes}
    assert ("l5r", "l5r/compartido/lore/clanes.md", "player") in vistos, vistos
    assert ("l5r", "l5r/reservado/lore/secretos.md", "narrator") in vistos, vistos
    assert all(f.perfil is None for f in fuentes)
    juegos = {j.carpeta: (j.estado, j.workspace) for j in gj.listar_juegos()}
    assert juegos == {"l5r": (gj.SIN_ALTA, "l5r"), "trudvang": (gj.SIN_ALTA, "trudvang")}, juegos
    assert pe.carpeta_de_juego_de_workspace("l5r", _env_sin_perfil(raiz)) == raiz / "l5r"


def test_n4_nombre_de_carpeta_sin_perfil_frente_al_perfil_de_otra(sin_perfil):
    from app import boveda_juegos, sources_catalog
    from app import glosario_juego as gj
    from app.authz import autoridad_workspace

    raiz = sin_perfil
    _perfil(raiz / "otra", "l5r")
    assert boveda_juegos.repetidos(raiz) == {"l5r": ("l5r", "otra")}, (
        "N4_NOMBRE_FRENTE_A_PERFIL: el nombre de una carpeta sin perfil no repite "
        "el juego que declara el perfil de otra")
    assert boveda_juegos.carpeta_del_juego(raiz, "l5r") is None
    assert autoridad_workspace.resolver(_env_sin_perfil(raiz)).juegos == ("trudvang",)
    fuentes, _ = sources_catalog.listar_fuentes_boveda(_env_sin_perfil(raiz))
    assert {f.ambito.workspace for f in fuentes} == {"trudvang"}
    juegos = {j.carpeta: j.estado for j in gj.listar_juegos()}
    assert juegos["l5r"] == juegos["otra"] == gj.JUEGO_REPETIDO


def test_la_plantilla_sin_perfil_no_es_un_juego(sin_perfil):
    from app import boveda_juegos
    from app.authz import autoridad_workspace

    raiz = sin_perfil
    _arbol_sin_perfil(raiz, "_plantilla")
    assert "_plantilla" not in {c.name for c in boveda_juegos.carpetas_de_juego(raiz)}, (
        "PLANTILLA_ES_JUEGO: `_plantilla` no se ingiere (docs/89 §2) y cuenta como juego")
    assert ("_plantilla", "_plantilla") not in boveda_juegos.declaraciones(raiz)
    assert autoridad_workspace.resolver(_env_sin_perfil(raiz)).juegos == ("l5r", "trudvang")


def test_un_perfil_roto_no_cae_al_nombre_de_la_carpeta(sin_perfil):
    from app import boveda_juegos

    raiz = sin_perfil
    (raiz / "l5r" / "perfil-operador.json").write_text("{roto", encoding="utf-8")
    assert boveda_juegos.declaraciones(raiz) == [("trudvang", "trudvang")], (
        "un perfil roto se sustituyo en silencio por el nombre de la carpeta")


def test_el_perfil_por_defecto_es_valido_y_es_la_plantilla_del_alta():
    from app import boveda_juegos
    from app import glosario_juego as gj
    from knowledge_v3.contracts.game_profile import GameProfile

    defecto = boveda_juegos.perfil_por_defecto("trudvang")
    GameProfile.from_dict(defecto, validate=True)
    alta = gj.perfil_nuevo("trudvang", "Trudvang")
    assert {k: v for k, v in alta.items() if k != "metadata"} == defecto
