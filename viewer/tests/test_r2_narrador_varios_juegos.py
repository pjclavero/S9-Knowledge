# -*- coding: utf-8 -*-
"""R-2 sobre M-1: el rol de narrador va atado al JUEGO ACTIVO.

Con varios juegos en el despliegue (M-1), el rol se lee de la concesión de la
partida activa EN EL JUEGO ACTIVO, el mismo con el que se re-verifica la
partida y se lee la progresión. Aquí, con la app real, autenticación real y la
bóveda de dos juegos de `test_m1_varios_juegos.py`:

  - quien narra una partida de B la ve como narrador con B activo (sus
    secretos y la capa del narrador de su partida), y con A activo no ve nada
    de B;
  - un rol de narrador en una partida de A NO vale en otra partida con el
    MISMO identificador en B;
  - cambiar un rol desde `/admin/partidas/{id}/rol` respeta el alcance del
    gestor de accesos de M-1, como conceder y revocar.

Cada negativo tiene su control positivo al lado.
"""
from __future__ import annotations

import json

import pytest

from tests.test_m1_varios_juegos import (  # noqa: F401  (`entorno` es fixture)
    PARTIDA_B,
    WS_A,
    WS_B,
    _cliente,
    _csrf_de,
    _elegir_juego,
    _sesion,
    entorno,
)


def _nodo(id_, workspace, visibilidad, partida=None):
    nodo = {"id": id_, "label": id_, "type": "Event", "workspace": workspace,
            "visibility": visibilidad, "description": f"{id_}.", "confidence": 0.9,
            "review_status": "reviewed", "source_document": f"fuente-{workspace}"}
    if partida is None:
        nodo.update({"scope": "juego", "partida_id": None})
    else:
        nodo.update({"scope": "partida", "partida_id": partida, "known_from_session": 0})
    return nodo


#: La partida de B y otra con el MISMO id en A: es el caso en que un rol leído
#: del juego equivocado se colaría.
NODOS = [
    _nodo("r2mj_b_jugador", WS_B, "player", PARTIDA_B),
    _nodo("r2mj_b_narrador", WS_B, "narrator", PARTIDA_B),
    _nodo("r2mj_b_secreto", WS_B, "secret", PARTIDA_B),
    _nodo("r2mj_b_lore_secreto", WS_B, "secret"),
    _nodo("r2mj_a_jugador", WS_A, "player", PARTIDA_B),
    _nodo("r2mj_a_narrador", WS_A, "narrator", PARTIDA_B),
    _nodo("r2mj_a_secreto", WS_A, "secret", PARTIDA_B),
]
DE_B = {n["id"] for n in NODOS if n["workspace"] == WS_B}
DE_A = {n["id"] for n in NODOS if n["workspace"] == WS_A}


@pytest.fixture
def dos_juegos(entorno, tmp_path):  # noqa: F811
    from app import deps
    from app.providers.mock_provider import MockGraphProvider

    grafo = tmp_path / "grafo-r2.json"
    grafo.write_text(json.dumps({"workspace": WS_A, "nodes": NODOS, "edges": []},
                                ensure_ascii=False), encoding="utf-8")
    proveedor = MockGraphProvider(grafo)
    entorno["app"].dependency_overrides[deps.get_provider] = lambda: proveedor
    return entorno


def _conceder(e, nombre, workspace, partida, rol):
    from app.auth import db as auth_db

    with auth_db.get_conn(e["db"]) as conn:
        return auth_db.grant_partida_access(conn, e["usuarios"][nombre].id, workspace,
                                            partida, granted_by="jefa",
                                            max_visible_session=0, role=rol)


def _activar_partida(e, nombre, partida):
    from app.auth import db as auth_db

    sesion = _sesion(e, nombre)
    with auth_db.get_conn(e["db"]) as conn:
        auth_db.set_session_active_partida(conn, sesion.id, partida)


def _visibles(c) -> set:
    r = c.get("/api/entities", headers={"accept": "application/json"})
    assert r.status_code == 200, r.text[:300]
    datos = r.json()
    items = datos.get("items", datos) if isinstance(datos, dict) else datos
    return {i.get("id") for i in items} & (DE_A | DE_B)


def test_el_narrador_de_una_partida_de_B_la_ve_con_B_activo_y_nada_de_B_con_A_activo(dos_juegos):
    e = dos_juegos
    # «ambos» tiene los dos juegos; narra la partida de B.
    _conceder(e, "ambos", WS_B, PARTIDA_B, "narrador")
    c = _cliente(e, "ambos")
    assert _elegir_juego(c, WS_B).status_code == 302
    _activar_partida(e, "ambos", PARTIDA_B)
    vis = _visibles(c)
    assert {"r2mj_b_jugador", "r2mj_b_narrador", "r2mj_b_secreto"} <= vis, (
        f"R2-ROL-NO-ES-DEL-JUEGO-ACTIVO: con B activo el narrador de B no ve su "
        f"partida como narrador: {sorted(vis)}"
    )
    assert "r2mj_b_lore_secreto" not in vis, "el narrador ve la cuarentena de la capa de juego"
    assert not (vis & DE_A), f"con B activo ve material de A: {sorted(vis & DE_A)}"

    # Con A activo: nada de B, y en A no es narrador de nada.
    assert _elegir_juego(c, WS_A).status_code == 302
    vis = _visibles(c)
    assert not (vis & DE_B), f"con A activo el narrador de B ve B: {sorted(vis & DE_B)}"
    assert not (vis & {"r2mj_a_narrador", "r2mj_a_secreto"}), (
        f"con A activo el rol de B abre la partida del mismo id en A: {sorted(vis)}"
    )


def test_el_rol_de_A_no_vale_en_la_partida_del_mismo_id_en_B(dos_juegos):
    """Narra la partida `PARTIDA_B` de A y solo juega la de B (mismo id). Con B
    activo y esa partida activa es jugadora: ni la capa del narrador ni los
    secretos de B."""
    e = dos_juegos
    _conceder(e, "ambos", WS_A, PARTIDA_B, "narrador")
    _conceder(e, "ambos", WS_B, PARTIDA_B, "jugador")
    c = _cliente(e, "ambos")
    assert _elegir_juego(c, WS_B).status_code == 302
    _activar_partida(e, "ambos", PARTIDA_B)
    vis = _visibles(c)
    assert "r2mj_b_jugador" in vis, f"control positivo: juega la partida de B: {sorted(vis)}"
    fuga = vis & {"r2mj_b_narrador", "r2mj_b_secreto"}
    assert not fuga, (
        f"R2-ROL-DE-OTRO-JUEGO: el rol de narrador de A vale en B: {sorted(fuga)}"
    )


def test_cambiar_el_rol_respeta_el_alcance_del_gestor(dos_juegos):
    """`/rol` con la comprobación de alcance de M-1: un gestor de accesos que
    no es administrador y solo tiene A no cambia un rol en B (403), y sí en A
    (control positivo)."""
    import dataclasses

    from app.auth import db as auth_db
    from app.auth.dependencies import require_authenticated_user

    e = dos_juegos
    en_b = _conceder(e, "ambos", WS_B, PARTIDA_B, "jugador")
    en_a = _conceder(e, "ambos", WS_A, "partida:mesa-a", "jugador")
    gestor = dataclasses.replace(e["usuarios"]["lectora_a"],
                                 capability_overrides={"can_manage_access": True})
    app = e["app"]
    app.dependency_overrides[require_authenticated_user] = lambda: gestor
    try:
        c = _cliente(e, "lectora_a")
        csrf = _csrf_de(c.get("/").text)
        fuera = c.post(f"/admin/partidas/{en_b.id}/rol",
                       data={"rol": "narrador", "csrf_token": csrf})
        dentro = c.post(f"/admin/partidas/{en_a.id}/rol",
                        data={"rol": "narrador", "csrf_token": csrf})
    finally:
        app.dependency_overrides.pop(require_authenticated_user, None)
    assert fuera.status_code == 403, (
        f"R2-ROL-FUERA-DE-ALCANCE: un gestor cambia un rol en un juego que no es "
        f"suyo: HTTP {fuera.status_code}"
    )
    assert dentro.status_code == 302, f"control positivo en su juego: HTTP {dentro.status_code}"
    with auth_db.get_conn(e["db"]) as conn:
        assert auth_db.get_partida_access_by_id(conn, en_b.id).role == "jugador"
        assert auth_db.get_partida_access_by_id(conn, en_a.id).role == "narrador"


def test_no_se_nombra_narrador_en_un_juego_que_el_despliegue_no_sirve(dos_juegos):
    """Guarda de juego del despliegue (M-1/N-4) en `/rol`: una asignación de un
    juego dado de baja no se puede subir a narrador (400). Bajarla a jugador sí
    (solo quita). Control positivo: en un juego servido, la administración sí."""
    from app.auth import db as auth_db

    e = dos_juegos
    baja = _conceder(e, "ambos", "m1-juego-dado-de-baja", PARTIDA_B, "jugador")
    narra = _conceder(e, "ambos", "m1-juego-dado-de-baja", "partida:otra", "narrador")
    servido = _conceder(e, "ambos", WS_A, "partida:mesa-a", "jugador")
    c = _cliente(e, "jefa")
    csrf = _csrf_de(c.get("/admin/partidas").text)
    subir = c.post(f"/admin/partidas/{baja.id}/rol", data={"rol": "narrador", "csrf_token": csrf})
    bajar = c.post(f"/admin/partidas/{narra.id}/rol", data={"rol": "jugador", "csrf_token": csrf})
    control = c.post(f"/admin/partidas/{servido.id}/rol",
                     data={"rol": "narrador", "csrf_token": csrf})
    assert subir.status_code == 400, (
        f"R2-ROL-JUEGO-NO-SERVIDO: se nombra narrador en un juego que el despliegue "
        f"no sirve: HTTP {subir.status_code}"
    )
    assert "no está disponible en este despliegue" in subir.text, subir.text[:300]
    assert bajar.status_code == 302, bajar.status_code
    assert control.status_code == 302, control.status_code
    with auth_db.get_conn(e["db"]) as conn:
        assert auth_db.get_partida_access_by_id(conn, baja.id).role == "jugador"
        assert auth_db.get_partida_access_by_id(conn, narra.id).role == "jugador"
        assert auth_db.get_partida_access_by_id(conn, servido.id).role == "narrador"


def test_el_aviso_del_juego_solo_sale_en_las_filas_a_las_que_les_falta_el_juego(dos_juegos):
    """Conceder una partida da el juego cuando no hay fila de ese juego (M-1),
    así que «cambiar el rol no se lo devuelve» solo es verdad en la asignación
    de alguien a quien se le RETIRÓ el juego después. El aviso y el enlace
    «Dar el juego» salen solo en esa fila, y la pantalla no dice a la vez que
    el rol no da el juego y que conceder sí lo da como regla general."""
    import html as htmlmod
    import re

    e = dos_juegos
    # «ambos» tiene A: su fila no lleva aviso.
    _conceder(e, "ambos", WS_A, "partida:mesa-a", "narrador")
    # A «rev_b» se le retiró A (fixture de M-1): su fila de A sí.
    _conceder(e, "rev_b", WS_A, "partida:mesa-a", "jugador")
    pagina = _cliente(e, "jefa").get("/admin/partidas")
    assert pagina.status_code == 200, pagina.status_code
    texto = htmlmod.unescape(pagina.text)

    con_aviso = re.findall(r'href="/admin/users/(\d+)" data-role="dar-el-juego"', texto)
    assert con_aviso == [str(e["usuarios"]["rev_b"].id)], (
        f"el aviso de juego sale en filas a las que no les falta el juego: {con_aviso}"
    )
    assert texto.count('data-role="sin-su-juego"') == 1
    assert "el rol no se lo devuelve" in " ".join(texto.split())
    # Sin afirmaciones contradictorias: la regla general de M-1 sigue, y no hay
    # un aviso general que diga lo contrario.
    assert "Conceder una partida da también acceso a su juego" in texto
    assert "no da acceso al juego" not in texto, (
        "la pantalla afirma en general que el rol no da el juego mientras dice "
        "que conceder sí lo da"
    )
