"""R-1 -- `narrator` y `secret` son DOS niveles con DOS llaves independientes.

Hasta aqui el motor abria los dos con `can_view_secret` (`engine.py`, regla 3),
y no existia `can_view_narrator`. USR §4 y ESP §7 los separan: la capa del
director (`narrator`, lo de `reservado/`) y el secreto de trama aun no
descubierto (`secret`) son dos llaves en la politica, y ninguna abre el nivel
de la otra. Valen en todo el workspace y hoy solo las tiene la administracion.

El rol de narrador de una partida (R-2) recibe esos dos niveles SOLO en
material de su partida (`can_view_in_partida`), nunca en la capa de juego,
donde `secret` es la cuarentena de lo no clasificado (ESPECIFICACIONES §3.4.5).

Aqui, sin HTTP: la tabla completa nivel x llave contra el motor de verdad, y el
constructor del contexto para cada rol. El recorrido por HTTP esta en
`test_r2_narrador_por_partida_http.py`.
"""
from __future__ import annotations

import itertools

import pytest

from app.authz.context import build_viewer_context, context_for_simulated_character
from app.policies.engine import POLICY
from app.policies.models import ViewerContext

WS = "juego:r1"
P = "partida:alfa"
PJ = "pc:ana"

NIVELES = ("player", "narrator", "secret", "reference")
LLAVES = ("can_view_narrator", "can_view_secret", "can_view_reference")


def _nodo(nivel, **extra):
    n = {"id": f"n_{nivel}", "workspace": WS, "scope": "partida", "partida_id": P,
         "visibility": nivel, "known_from_session": 0}
    n.update(extra)
    return n


def _ctx(**llaves):
    base = dict(role="viewer", allowed_workspaces=frozenset({WS}), active_partida=P,
                allowed_partida_ids=frozenset({P}), max_visible_session=5,
                can_view_lore=True, can_view_reference=False)
    base.update(llaves)
    return ViewerContext(**base)


def _esperado(nivel, llaves):
    """El oraculo, escrito desde la documentacion y no desde el codigo."""
    if nivel == "player":
        return True
    return {"narrator": "can_view_narrator", "secret": "can_view_secret",
            "reference": "can_view_reference"}[nivel] in llaves


# --- 1. la tabla: cuatro niveles x cada combinacion de llaves ---------------

COMBINACIONES = [frozenset(c) for r in range(len(LLAVES) + 1)
                 for c in itertools.combinations(LLAVES, r)]


@pytest.mark.parametrize("nivel", NIVELES)
@pytest.mark.parametrize("llaves", COMBINACIONES, ids=lambda c: "+".join(sorted(c)) or "ninguna")
def test_cada_nivel_lo_abre_SOLO_su_llave(nivel, llaves):
    d = POLICY.can_view(_nodo(nivel), _ctx(**{k: True for k in llaves}))
    assert d.visible is _esperado(nivel, llaves), (
        f"nivel {nivel!r} con llaves {sorted(llaves)}: visible={d.visible} ({d.reason})"
    )


def test_la_tabla_recorre_todas_las_combinaciones():
    assert len(COMBINACIONES) == 8
    assert len(NIVELES) * len(COMBINACIONES) == 32


def test_la_llave_del_narrador_NO_abre_el_secreto():
    d = POLICY.can_view(_nodo("secret"), _ctx(can_view_narrator=True))
    assert not d.visible and d.reason == "secret_not_allowed", (
        f"R1-NARRADOR-ABRE-SECRETO: {d}"
    )


def test_la_llave_del_secreto_NO_abre_la_capa_del_narrador():
    d = POLICY.can_view(_nodo("narrator"), _ctx(can_view_secret=True))
    assert not d.visible and d.reason == "narrator_only", (
        f"R1-SECRETO-ABRE-NARRADOR: {d}"
    )


def test_known_by_abre_un_nodo_narrator_concreto_sin_la_llave():
    """Como con `secret`: el personaje que lo vivio lo conoce."""
    d = POLICY.can_view(_nodo("narrator", known_by=[PJ]), _ctx(active_character=PJ))
    assert d.visible, d


def test_la_llave_del_narrador_no_salta_ni_partida_ni_workspace_ni_deny():
    ctx = _ctx(can_view_narrator=True)
    assert not POLICY.can_view(_nodo("narrator", partida_id="partida:beta"), ctx).visible
    assert not POLICY.can_view(_nodo("narrator", workspace="juego:otro"), ctx).visible
    assert not POLICY.can_view(_nodo("deny"), ctx).visible


def test_el_defecto_de_la_llave_del_narrador_es_no_conceder():
    assert ViewerContext().can_view_narrator is False
    assert ViewerContext().can_view_in_partida == frozenset()


# --- 1b. R-2: la llave de partida abre `narrator`/`secret` SOLO en partida ---

_DEL_NARRADOR = frozenset({"narrator", "secret"})


def _juego(nivel, **extra):
    n = {"id": f"j_{nivel}", "workspace": WS, "scope": "juego", "visibility": nivel}
    n.update(extra)
    return n


@pytest.mark.parametrize("nivel", ["narrator", "secret"])
def test_la_llave_de_partida_abre_el_nivel_en_material_de_su_partida(nivel):
    d = POLICY.can_view(_nodo(nivel), _ctx(can_view_in_partida=_DEL_NARRADOR))
    assert d.visible, d


@pytest.mark.parametrize("nivel", ["narrator", "secret"])
def test_la_llave_de_partida_NO_abre_la_capa_de_juego(nivel):
    """En la capa de juego `secret` es la CUARENTENA (lo no clasificado de
    `entrada/`, el valor por defecto del writer): la llave de partida no la
    abre, ni tampoco el `narrator` de juego (ESPECIFICACIONES §3.4.5)."""
    d = POLICY.can_view(_juego(nivel), _ctx(can_view_in_partida=_DEL_NARRADOR))
    assert not d.visible, f"R2-NARRADOR-ABRE-CAPA-JUEGO: {nivel} de juego visible: {d}"


def test_la_llave_de_partida_no_salta_ni_partida_ni_workspace_ni_deny():
    ctx = _ctx(can_view_in_partida=_DEL_NARRADOR)
    assert not POLICY.can_view(_nodo("secret", partida_id="partida:beta"), ctx).visible
    assert not POLICY.can_view(_nodo("secret", workspace="juego:otro"), ctx).visible
    assert not POLICY.can_view(_nodo("deny"), ctx).visible


@pytest.mark.parametrize("malo", ["secret", "narrator secret", ["secret"], {"secret": 1}, None])
def test_una_llave_de_partida_malformada_no_abre_nada(malo):
    """Una cadena haria verdadero `"secret" in valor`: solo vale un frozenset."""
    d = POLICY.can_view(_nodo("secret"), _ctx(can_view_in_partida=malo))
    assert not d.visible, f"la llave de partida malformada {malo!r} abre `secret`: {d}"


# --- 2. el constructor: que recibe cada rol ---------------------------------

def _construir(role, **kw):
    # `workspace_del_rol`: la concesion de la que se leyo el rol es la del
    # mismo juego que el contexto (lo normal en una peticion).
    base = dict(role=role, auth_enabled=True, default_workspace=WS,
                active_partida=P, max_visible_session=1, workspace_del_rol=WS)
    base.update(kw)
    return build_viewer_context(**base)


def _alguna_llave_del_narrador(c) -> bool:
    return bool(c.can_view_narrator or c.can_view_secret or c.can_view_in_partida
                or c.can_view_future)


def test_el_admin_recibe_las_dos_llaves():
    c = _construir("admin")
    assert c.can_view_narrator and c.can_view_secret


@pytest.mark.parametrize("role", ["viewer", "reviewer", "anonymous"])
def test_sin_rol_de_narrador_nadie_mas_recibe_ninguna(role):
    """Lo que ve hoy cada rol no cambia: ni viewer ni reviewer veian
    `narrator` (el docstring del reviewer decia lo contrario y mentia)."""
    c = _construir(role)
    assert not (c.can_view_narrator or c.can_view_secret or c.can_view_in_partida), (
        f"R1-ROL-GLOBAL: el rol global {role!r} recibe una llave que hoy no tenia"
    )


@pytest.mark.parametrize("role", ["viewer", "reviewer"])
def test_el_narrador_de_la_partida_activa_recibe_las_llaves_de_su_partida(role):
    """ESP R-2: el narrador ve el material del narrador y los secretos de SU
    partida (`can_view_in_partida`), todas sus sesiones y la referencia. NO
    recibe las llaves globales (`can_view_narrator`, `can_view_secret`), que
    abririan la capa de juego y su cuarentena. Nunca `admin_full`."""
    c = _construir(role, rol_en_partida="narrador")
    assert c.can_view_in_partida == frozenset({"narrator", "secret"}), (
        f"R2-NARRADOR-SIN-SECRETO: el narrador no recibe sus niveles de partida: "
        f"{c.can_view_in_partida!r}"
    )
    assert not c.can_view_narrator and not c.can_view_secret, (
        "R2-NARRADOR-ABRE-CAPA-JUEGO: el narrador recibe una llave global, que "
        "abre la capa de juego y lo pendiente de clasificar"
    )
    assert c.can_view_future is True
    assert c.can_view_reference is True
    assert c.admin_full is False, (
        f"R2-NARRADOR-ADMIN-FULL: el narrador ({role}) ha recibido el bypass total"
    )
    assert c.allowed_partida_ids == frozenset({P}), "el narrador ve mas partidas que la activa"
    assert c.allowed_workspaces == frozenset({WS})


@pytest.mark.parametrize("ajeno", ["juego:otro", "", None, 7])
def test_el_rol_leido_de_otro_juego_no_concede_nada(ajeno):
    """El rol se ata al workspace de la concesion de la que se leyo. Si ese
    workspace no es el unico del contexto (otro juego con una partida del
    mismo id, o un workspace ilegible), el rol no concede ninguna llave."""
    c = _construir("viewer", rol_en_partida="narrador", workspace_del_rol=ajeno)
    assert not _alguna_llave_del_narrador(c), (
        f"R2-ROL-DE-OTRO-JUEGO: un rol leido en {ajeno!r} concede llaves en {WS!r}"
    )


def test_el_jugador_de_la_partida_activa_no_recibe_nada_nuevo():
    antes = _construir("viewer")
    ahora = _construir("viewer", rol_en_partida="jugador")
    assert antes == ahora


def test_el_rol_de_narrador_sin_partida_activa_no_concede():
    c = _construir("viewer", rol_en_partida="narrador", active_partida=None)
    assert not _alguna_llave_del_narrador(c), (
        "R1-SIN-PARTIDA: el rol de una partida concede llaves sin partida activa"
    )


@pytest.mark.parametrize("raro", ["NARRADOR", "narrator", "narrador ", "admin", "", None, 1, True])
def test_un_rol_que_no_es_literalmente_narrador_no_concede(raro):
    c = _construir("viewer", rol_en_partida=raro)
    assert not _alguna_llave_del_narrador(c), (
        f"R1-ROL-LITERAL: el rol {raro!r} ha concedido las llaves del narrador"
    )


def test_con_varios_juegos_a_la_vez_el_rol_falla_cerrado():
    """Punto de contacto con M-1: con dos workspaces en el contexto, el rol de
    una partida no se puede atar a un solo juego: no se concede."""
    c = _construir("viewer", rol_en_partida="narrador",
                   allowed_workspaces=[WS, "juego:otro"])
    assert not _alguna_llave_del_narrador(c), (
        "R1-MULTIJUEGO: con varios workspaces el rol de narrador concede llaves de nivel"
    )


def test_el_anonimo_no_recibe_el_rol_aunque_se_lo_pasen():
    c = _construir("anonymous", rol_en_partida="narrador")
    assert not _alguna_llave_del_narrador(c)


def test_con_la_autenticacion_apagada_el_rol_no_concede():
    c = _construir("viewer", rol_en_partida="narrador", auth_enabled=False)
    assert not _alguna_llave_del_narrador(c)


def test_ver_como_personaje_es_vista_de_jugador():
    """«Ver como personaje» es vista de jugador aunque quien mira narre la
    partida: se le pasa el rol de narrador y aun asi no concede nada. Sin el
    rol, la prueba no discriminaria (pasaria tambien sin la guarda)."""
    c = _construir("viewer", rol_en_partida="narrador", simulated=True,
                   active_character=PJ)
    assert c.simulated is True
    assert not _alguna_llave_del_narrador(c), (
        "R2-SIMULACION-CON-ROL: «ver como personaje» recibe las llaves del narrador"
    )
    # Y el atajo del producto sigue siendo vista de jugador.
    s = context_for_simulated_character(
        default_workspace=WS, allowed_workspaces=[WS], active_character=PJ,
        max_visible_session=1, party_membership=None, character_knowledge=None)
    assert not _alguna_llave_del_narrador(s)


def test_el_docstring_del_contexto_ya_no_dice_que_el_reviewer_ve_narrator():
    import app.authz.context as m

    cabecera = m.__doc__.split("AUTORIDAD")[0]
    assert "ve player/narrator/reference" not in cabecera
