#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calibracion R-1 / R-2 — el rol de narrador por partida y su llave propia.

Reintroduce, uno a uno, los defectos que R-1/R-2 dicen impedir, corre la prueba
que debe verlos y exige que se ponga roja POR SU CAUSA (se comprueba el texto
del fallo, no el color):

  - H1: el narrador abre la capa de juego (`narrator`/`secret` de juego, donde
    cae lo pendiente de clasificar), por el constructor o por el motor, o una
    llave de partida malformada abre el nivel;
  - el narrador ve el `secret` de OTRA partida u otro juego, el rol de otro
    juego vale aqui (misma partida, otro juego), o el narrador recibe
    `admin_full` (por la rama viewer y por la rama reviewer). Ver el `secret`
    de SU partida no es un defecto (ESP R-2): lo es perderlo;
  - el narrador ve otra partida u otro juego, el rol viaja de partida, con
    varios juegos sigue concediendo, concede sin partida activa o en «ver como
    personaje»;
  - R-1 revertido: una de las dos llaves abre el nivel de la otra;
  - el jugador ve `narrator` (por el motor y por el constructor);
  - el rol queda inerte; /rol no baja a jugador, no se audita, acepta un CSRF
    falso, salta el alcance del gestor o la guarda de juego del despliegue, o
    el rol se lee del juego por defecto y no del activo; conceder no se audita,
    se concede narrador por omision, volver a conceder baja al narrador, o la
    migracion lo regala o solo migra por numero de version.

USO
---
    python3 scripts/calibracion/mutaciones_r1_r2_narrador.py

Requiere arbol sin cambios tracked: las mutaciones se revierten con
`git checkout --`, asi que hay que COMMITEAR antes de calibrar. EN SERIE.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
VIEWER = REPO / "viewer"

ENGINE = "viewer/app/policies/engine.py"
CONTEXT = "viewer/app/authz/context.py"
DEPS = "viewer/app/authz/dependencies.py"
DB = "viewer/app/auth/db.py"
ADMIN = "viewer/app/routers/admin.py"
#: Rutas RELATIVAS a `viewer/`: la suite del visor se ejecuta desde ahi.
HTTP = "tests/test_r2_narrador_por_partida_http.py::"
UNIT = "tests/test_r1_narrador_separado_de_secreto.py::"
VARIOS = "tests/test_r2_narrador_varios_juegos.py::"


class Mutacion:
    """Un defecto reintroducido, y la(s) prueba(s) que tiene(n) que verlo."""

    def __init__(self, nombre, fichero, viejo, nuevo, pruebas, esperado):
        self.nombre = nombre
        self.fichero = fichero
        self.viejo = viejo
        self.nuevo = nuevo
        self.pruebas = pruebas
        #: Fragmento que TIENE que aparecer en el fallo.
        self.esperado = esperado

    @property
    def prueba(self):
        return " ".join(self.pruebas)


MUTACIONES = [
    # --- H1: el narrador abre la capa de juego (y su cuarentena) ---------------
    Mutacion(
        nombre="el narrador recibe las llaves globales y abre la capa de juego (constructor)",
        fichero=CONTEXT,
        viejo=("            can_view_narrator=False,\n"
               "            can_view_secret=False,\n"
               "            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),\n"
               "            can_view_future=narrador,\n"),
        nuevo=("            can_view_narrator=narrador,\n"
               "            can_view_secret=narrador,\n"
               "            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),\n"
               "            can_view_future=narrador,\n"),
        pruebas=[HTTP + "test_el_narrador_de_A_no_ve_la_capa_de_juego_ni_lo_pendiente_de_clasificar"],
        esperado="R2-NARRADOR-ABRE-CAPA-JUEGO",
    ),
    Mutacion(
        nombre="la llave de partida abre tambien la capa de juego (motor)",
        fichero=ENGINE,
        viejo="            if scope != SCOPE_PARTIDA or not isinstance(en_partida, frozenset):\n",
        nuevo="            if not isinstance(en_partida, frozenset):\n",
        pruebas=[UNIT + "test_la_llave_de_partida_NO_abre_la_capa_de_juego"],
        esperado="R2-NARRADOR-ABRE-CAPA-JUEGO",
    ),
    Mutacion(
        nombre="una llave de partida malformada abre el nivel (motor)",
        fichero=ENGINE,
        viejo="            if scope != SCOPE_PARTIDA or not isinstance(en_partida, frozenset):\n",
        nuevo="            if scope != SCOPE_PARTIDA:\n",
        pruebas=[UNIT + "test_una_llave_de_partida_malformada_no_abre_nada"],
        esperado="la llave de partida malformada",
    ),
    # --- el narrador ve el `secret` de OTRA partida u otro juego ---------------
    Mutacion(
        nombre="el narrador ve el secreto de otra partida (motor)",
        fichero=ENGINE,
        viejo="            if pid not in ctx.allowed_partida_ids:\n",
        nuevo=("            if pid not in ctx.allowed_partida_ids and not "
               "(SECRET in ctx.can_view_in_partida and level == SECRET):\n"),
        pruebas=[HTTP + "test_el_narrador_de_A_no_ve_nada_de_la_partida_B"],
        esperado="el narrador de A ve material de la partida B",
    ),
    Mutacion(
        nombre="el narrador ve el secreto de otro juego (motor)",
        fichero=ENGINE,
        viejo="        if ws not in ctx.allowed_workspaces:\n",
        nuevo=("        if ws not in ctx.allowed_workspaces and not "
               "(SECRET in ctx.can_view_in_partida and level == SECRET):\n"),
        pruebas=[HTTP + "test_el_narrador_de_A_no_ve_nada_de_otro_juego"],
        esperado="el narrador de A ve material de otro juego",
    ),
    Mutacion(
        nombre="el rol de narrador de otro juego vale aqui (misma partida, otro juego)",
        fichero=DB,
        viejo=('        "SELECT role FROM partida_access "\n'
               '        "WHERE user_id = ? AND workspace = ? AND partida_id = ?",\n'
               '        (user_id, workspace, partida_id),\n'),
        nuevo=('        "SELECT role FROM partida_access "\n'
               '        "WHERE user_id = ? AND partida_id = ? ORDER BY role DESC",\n'
               '        (user_id, partida_id),\n'),
        pruebas=[HTTP + "test_el_rol_de_narrador_de_otro_juego_no_concede_nada_aqui"],
        esperado="R2-ROL-DE-OTRO-JUEGO",
    ),
    Mutacion(
        nombre="el rol no se ata al workspace del que se leyo (constructor)",
        fichero=CONTEXT,
        viejo="    return workspaces == frozenset({workspace_del_rol})\n",
        nuevo="    return len(workspaces) == 1\n",
        pruebas=[UNIT + "test_el_rol_leido_de_otro_juego_no_concede_nada"],
        esperado="R2-ROL-DE-OTRO-JUEGO",
    ),
    # --- el narrador recibe `admin_full` (las dos ramas) -----------------------
    Mutacion(
        nombre="el narrador (jugador) recibe admin_full (constructor, rama viewer)",
        fichero=CONTEXT,
        viejo=("            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),\n"
               "            can_view_future=narrador,\n"),
        nuevo=("            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),\n"
               "            can_view_future=narrador,\n"
               "            admin_full=narrador,\n"),
        pruebas=[UNIT + "test_el_narrador_de_la_partida_activa_recibe_las_llaves_de_su_partida"],
        esperado="R2-NARRADOR-ADMIN-FULL: el narrador (viewer)",
    ),
    Mutacion(
        nombre="el narrador revisor recibe admin_full (constructor, rama reviewer)",
        fichero=CONTEXT,
        viejo=("            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),\n"
               "            can_view_future=True,"),
        nuevo=("            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),\n"
               "            admin_full=narrador,\n"
               "            can_view_future=True,"),
        pruebas=[UNIT + "test_el_narrador_de_la_partida_activa_recibe_las_llaves_de_su_partida"],
        esperado="R2-NARRADOR-ADMIN-FULL: el narrador (reviewer)",
    ),
    # --- R-1: las dos llaves siguen separadas en la politica -------------------
    Mutacion(
        nombre="la llave del narrador abre tambien el secreto (motor)",
        fichero=ENGINE,
        viejo="            if level == SECRET and not (ctx.can_view_secret or SECRET in en_partida):\n",
        nuevo=("            if level == SECRET and not (ctx.can_view_secret or "
               "ctx.can_view_narrator or SECRET in en_partida):\n"),
        pruebas=[UNIT + "test_la_llave_del_narrador_NO_abre_el_secreto"],
        esperado="R1-NARRADOR-ABRE-SECRETO",
    ),
    Mutacion(
        nombre="la llave del secreto vuelve a abrir la capa del narrador (R-1 revertido)",
        fichero=ENGINE,
        viejo="            if level == NARRATOR and not (ctx.can_view_narrator or NARRATOR in en_partida):\n",
        nuevo="            if level == NARRATOR and not (ctx.can_view_secret or NARRATOR in en_partida):\n",
        pruebas=[UNIT + "test_la_llave_del_secreto_NO_abre_la_capa_del_narrador"],
        esperado="R1-SECRETO-ABRE-NARRADOR",
    ),
    Mutacion(
        nombre="el narrador pierde los secretos de su partida (constructor)",
        fichero=CONTEXT,
        viejo="_NIVELES_DEL_NARRADOR: frozenset[str] = frozenset({NARRATOR, SECRET})\n",
        nuevo="_NIVELES_DEL_NARRADOR: frozenset[str] = frozenset({NARRATOR})\n",
        pruebas=[HTTP + "test_el_narrador_de_A_ve_el_material_del_narrador_y_los_secretos_de_A"],
        esperado="R2-NARRADOR-SIN-SECRETO",
    ),
    # --- el narrador ve otra partida / otro juego -----------------------------
    Mutacion(
        nombre="el narrador salta el aislamiento entre partidas (motor)",
        fichero=ENGINE,
        viejo="            if pid not in ctx.allowed_partida_ids:\n",
        nuevo="            if pid not in ctx.allowed_partida_ids and not ctx.can_view_in_partida:\n",
        pruebas=[HTTP + "test_el_narrador_de_A_no_ve_nada_de_la_partida_B"],
        esperado="el narrador de A ve material de la partida B",
    ),
    Mutacion(
        nombre="el rol de narrador de A viaja a la partida B (lectura sin partida)",
        fichero=DB,
        viejo=('        "SELECT role FROM partida_access "\n'
               '        "WHERE user_id = ? AND workspace = ? AND partida_id = ?",\n'
               '        (user_id, workspace, partida_id),\n'),
        nuevo=('        "SELECT role FROM partida_access "\n'
               '        "WHERE user_id = ? AND workspace = ? ORDER BY role DESC",\n'
               '        (user_id, workspace),\n'),
        pruebas=[HTTP + "test_el_rol_es_de_la_partida_y_no_viaja_a_otra"],
        esperado="el rol de narrador de A ha viajado a la partida B",
    ),
    Mutacion(
        nombre="el narrador salta el aislamiento entre juegos (motor)",
        fichero=ENGINE,
        viejo="        if ws not in ctx.allowed_workspaces:\n",
        nuevo="        if ws not in ctx.allowed_workspaces and not ctx.can_view_in_partida:\n",
        pruebas=[HTTP + "test_el_narrador_de_A_no_ve_nada_de_otro_juego"],
        esperado="el narrador de A ve material de otro juego",
    ),
    Mutacion(
        nombre="con varios juegos a la vez el rol ya no falla cerrado",
        fichero=CONTEXT,
        viejo="    return workspaces == frozenset({workspace_del_rol})\n",
        nuevo="    return workspace_del_rol in workspaces\n",
        pruebas=[UNIT + "test_con_varios_juegos_a_la_vez_el_rol_falla_cerrado"],
        esperado="R1-MULTIJUEGO",
    ),
    Mutacion(
        nombre="el rol de una partida concede llaves sin partida activa",
        fichero=CONTEXT,
        viejo="    if not isinstance(active_partida, str) or not active_partida.strip():\n        return False\n",
        nuevo="    if False:\n        return False\n",
        pruebas=[UNIT + "test_el_rol_de_narrador_sin_partida_activa_no_concede"],
        esperado="R1-SIN-PARTIDA",
    ),
    Mutacion(
        nombre="«ver como personaje» recibe las llaves del narrador",
        fichero=CONTEXT,
        viejo="    if simulated:\n        return False\n    if rol_en_partida != ROL_NARRADOR:\n",
        nuevo="    if False:\n        return False\n    if rol_en_partida != ROL_NARRADOR:\n",
        pruebas=[UNIT + "test_ver_como_personaje_es_vista_de_jugador"],
        esperado="R2-SIMULACION-CON-ROL",
    ),
    # --- el jugador ve `narrator` -----------------------------------------
    Mutacion(
        nombre="el nivel narrator deja de exigir llave (motor)",
        fichero=ENGINE,
        viejo="            if level == NARRATOR and not (ctx.can_view_narrator or NARRATOR in en_partida):\n",
        nuevo="            if level == NARRATOR and False:\n",
        pruebas=[HTTP + "test_el_jugador_sigue_viendo_lo_mismo_que_antes"],
        esperado="R2-JUGADOR-VE-NARRADOR",
    ),
    Mutacion(
        nombre="cualquier rol en la partida concede las llaves del narrador",
        fichero=CONTEXT,
        viejo="    if rol_en_partida != ROL_NARRADOR:\n        return False\n",
        nuevo="    if False:\n        return False\n",
        pruebas=[HTTP + "test_el_jugador_sigue_viendo_lo_mismo_que_antes"],
        esperado="R2-JUGADOR-VE-NARRADOR",
    ),
    Mutacion(
        nombre="el viewer recibe los niveles del narrador sin rol (constructor)",
        fichero=CONTEXT,
        viejo=("            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),\n"
               "            can_view_future=narrador,\n"),
        nuevo=("            can_view_in_partida=_NIVELES_DEL_NARRADOR,\n"
               "            can_view_future=narrador,\n"),
        pruebas=[HTTP + "test_el_jugador_sigue_viendo_lo_mismo_que_antes"],
        esperado="R2-JUGADOR-VE-NARRADOR",
    ),
    # --- la cadena del rol y la pantalla -----------------------------------
    Mutacion(
        nombre="el rol no llega al contexto (inerte en la peticion)",
        fichero=DEPS,
        viejo="        rol_en_partida=rol,\n",
        nuevo="        rol_en_partida=None,\n",
        pruebas=[HTTP + "test_el_narrador_de_A_ve_el_material_del_narrador_y_los_secretos_de_A"],
        esperado="R2-NARRADOR-NO-VE-SU-CAPA",
    ),
    Mutacion(
        nombre="bajar a jugador desde la web no cambia el rol",
        fichero=ADMIN,
        viejo="            auth_db.set_partida_role(conn, access_id, rol)\n",
        nuevo="            pass\n",
        pruebas=[HTTP + "test_cambiar_a_jugador_desde_la_web_retira_la_capa_en_la_siguiente_peticion"],
        esperado="R2-BAJAR-A-JUGADOR-SIN-EFECTO",
    ),
    Mutacion(
        nombre="cambiar el rol desde la fila no se audita (/rol)",
        fichero=ADMIN,
        viejo=("            _auditar_cambio_de_rol(\n"
               "                conn, admin, target.username if target else entry.user_id,\n"),
        nuevo=("            (lambda *a: None)(\n"
               "                conn, admin, target.username if target else entry.user_id,\n"),
        pruebas=[HTTP + "test_cambiar_a_jugador_desde_la_web_retira_la_capa_en_la_siguiente_peticion"],
        esperado="R2-ROL-SIN-AUDITORIA",
    ),
    Mutacion(
        nombre="/rol acepta un CSRF falso",
        fichero=ADMIN,
        viejo=('    if not _check_csrf(request, csrf_token, session.id if session else 0):\n'
               '        raise HTTPException(status_code=403, detail="CSRF inválido")\n'
               '\n'
               '    rol = (rol or "").strip()\n'),
        nuevo=('    if False:\n'
               '        raise HTTPException(status_code=403, detail="CSRF inválido")\n'
               '\n'
               '    rol = (rol or "").strip()\n'),
        pruebas=[HTTP + "test_sin_CSRF_valido_no_se_cambia_el_rol"],
        esperado="R2-ROL-SIN-CSRF",
    ),
    Mutacion(
        nombre="/rol no comprueba el alcance del gestor de accesos (M-1)",
        fichero=ADMIN,
        viejo=("        _exigir_alcance_del_gestor(conn, admin, target_id=entry.user_id,\n"
               "                                   workspace=entry.workspace)\n"),
        nuevo=("        pass\n"),
        pruebas=[VARIOS + "test_cambiar_el_rol_respeta_el_alcance_del_gestor",
                 HTTP + "test_un_gestor_de_accesos_fuera_de_su_alcance_no_cambia_roles"],
        esperado="R2-ROL-FUERA-DE-ALCANCE",
    ),
    Mutacion(
        nombre="/rol nombra narrador en un juego que el despliegue no sirve (M-1/N-4)",
        fichero=ADMIN,
        viejo="        if rol == ROL_NARRADOR and not existencia.es_juego_del_despliegue(entry.workspace):\n",
        nuevo="        if False:\n",
        pruebas=[VARIOS + "test_no_se_nombra_narrador_en_un_juego_que_el_despliegue_no_sirve"],
        esperado="R2-ROL-JUEGO-NO-SERVIDO",
    ),
    Mutacion(
        nombre="el rol se lee del juego por defecto y no del juego activo (M-1)",
        fichero=DEPS,
        viejo="    workspace_del_rol = juego\n",
        nuevo="    workspace_del_rol = _workspace_canonico_de_la_peticion(settings)\n",
        pruebas=[VARIOS + "test_el_narrador_de_una_partida_de_B_la_ve_con_B_activo_y_nada_de_B_con_A_activo"],
        esperado="R2-ROL-NO-ES-DEL-JUEGO-ACTIVO",
    ),
    Mutacion(
        nombre="la columna del rol solo se migra por numero de version",
        fichero=DB,
        viejo='    return not _tiene_columna(conn, "partida_access", "role")\n',
        nuevo="    return False\n",
        pruebas=[HTTP + "test_una_base_sellada_en_v6_sin_la_columna_del_rol_la_recibe"],
        esperado="R2-MIGRACION-POR-VERSION",
    ),
    Mutacion(
        nombre="conceder el rol de narrador no se audita",
        fichero=ADMIN,
        viejo="        if anterior != rol and not (anterior is None and rol == ROL_JUGADOR):\n",
        nuevo="        if False:\n",
        pruebas=[HTTP + "test_conceder_el_rol_de_narrador_desde_la_web_surte_efecto_y_se_audita"],
        esperado="R2-SIN-AUDITORIA",
    ),
    Mutacion(
        nombre="un POST sin rol concede narrador por omision",
        fichero=ADMIN,
        viejo="            rol = previa.role if previa is not None else ROL_JUGADOR\n",
        nuevo="            rol = previa.role if previa is not None else ROL_NARRADOR\n",
        pruebas=[HTTP + "test_un_POST_sin_el_campo_rol_concede_jugador"],
        esperado="R2-DEFECTO-NARRADOR",
    ),
    Mutacion(
        nombre="volver a conceder sin elegir rol baja al narrador a jugador",
        fichero=ADMIN,
        viejo="            rol = previa.role if previa is not None else ROL_JUGADOR\n",
        nuevo="            rol = ROL_JUGADOR\n",
        pruebas=[HTTP + "test_volver_a_conceder_sin_elegir_rol_no_baja_al_narrador"],
        esperado="R2-RECONCEDER-BAJA-AL-NARRADOR",
    ),
    Mutacion(
        nombre="la migracion del rol (v6) regala el rol de narrador a las concesiones previas",
        fichero=DB,
        viejo="ADD COLUMN role TEXT NOT NULL DEFAULT 'jugador'",
        nuevo="ADD COLUMN role TEXT NOT NULL DEFAULT 'narrador'",
        pruebas=[HTTP + "test_la_migracion_del_rol_deja_las_concesiones_previas_como_jugador"],
        esperado="R2-MIGRACION",
    ),
]


def _git_limpio() -> bool:
    salida = subprocess.run(
        ["git", "status", "--porcelain"], cwd=REPO,
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    tracked = [l for l in salida if not l.startswith("??")]
    ajenos = [l for l in salida if l.startswith("??")]
    if ajenos:
        print("AVISO, ficheros sin seguir en el arbol (ignorados, NO son mios):")
        for l in ajenos:
            print("   " + l)
    if tracked:
        print("ARBOL SUCIO (cambios sin commitear), no se calibra:")
        for l in tracked:
            print("   " + l)
        return False
    return True


def _aplicar(m: Mutacion) -> None:
    ruta = REPO / m.fichero
    texto = ruta.read_text(encoding="utf-8")
    apariciones = texto.count(m.viejo)
    if apariciones != 1:
        raise SystemExit(
            f"[{m.nombre}] el fragmento a mutar aparece {apariciones} veces en "
            f"{m.fichero}; una mutacion que no se aplica produce un VERDE "
            f"enganoso, asi que se para aqui."
        )
    ruta.write_text(texto.replace(m.viejo, m.nuevo), encoding="utf-8")


def _revertir(m: Mutacion) -> None:
    subprocess.run(["git", "checkout", "--", m.fichero], cwd=REPO, check=True)


def _pytest(pruebas) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-W", "ignore", "-p", "no:cacheprovider", *pruebas],
        cwd=VIEWER, capture_output=True, text=True,
    )


def anclas() -> list[str]:
    """Comprueba, SIN mutar nada, que cada ancla aparece exactamente una vez."""
    problemas = []
    for m in MUTACIONES:
        n = (REPO / m.fichero).read_text(encoding="utf-8").count(m.viejo)
        if n != 1:
            problemas.append(f"{m.nombre}: el ancla aparece {n} veces en {m.fichero}")
    return problemas


def main() -> int:
    if "--anclas" in sys.argv:
        problemas = anclas()
        for p in problemas:
            print("ANCLA ROTA: " + p)
        print(f"ANCLAS: {len(MUTACIONES) - len(problemas)}/{len(MUTACIONES)} unicas")
        return 1 if problemas else 0

    if not _git_limpio():
        return 2

    # CONTROL NULO: una «mutacion» que reescribe un fichero con su MISMO texto
    # tiene que dejar la suite VERDE y el arbol limpio. Si no, el rojo de las
    # mutaciones no se podria atribuir a la mutacion sino al propio arnes.
    nulo = Mutacion("control nulo", CONTEXT, "from app.auth.models import ROL_NARRADOR",
                    "from app.auth.models import ROL_NARRADOR", [], "")
    _aplicar(nulo)
    try:
        base = _pytest(sorted({p for mut in MUTACIONES for p in mut.pruebas}))
    finally:
        _revertir(nulo)
    print(f"CONTROL NULO / BASE: PYTEST_RC={base.returncode} (esperado 0)")
    if base.returncode != 0:
        print(base.stdout[-1500:])
        print("RESULTADO: la base no esta verde; no se calibra")
        return 2
    if not _git_limpio():
        print("RESULTADO: el control nulo dejo el arbol sucio")
        return 2

    fallos = []
    for m in MUTACIONES:
        print(f"\n{'=' * 72}\nMUTACION: {m.nombre}\n  fichero: {m.fichero}\n  prueba : {m.prueba}")
        _aplicar(m)
        try:
            proc = _pytest(m.pruebas)
        finally:
            _revertir(m)

        salida = proc.stdout + proc.stderr
        rojo = proc.returncode != 0
        por_su_causa = m.esperado in salida

        print(f"  PYTEST_RC = {proc.returncode}  -> {'ROJO' if rojo else 'VERDE'}")
        if not rojo:
            fallos.append(f"{m.nombre}: la prueba NO se puso roja (PYTEST_RC=0)")
            continue
        if not por_su_causa:
            fallos.append(
                f"{m.nombre}: roja, pero NO por su causa. Se esperaba "
                f"{m.esperado!r} en el fallo."
            )
            print("  ATRIBUCION: NO -- se esperaba: " + repr(m.esperado))
            print(salida[-1200:])
            continue
        for linea in salida.splitlines():
            if m.esperado in linea:
                print("  MENSAJE   : " + linea.strip()[:200])
                break
        print("  ATRIBUCION: SI")

    print("\n" + "=" * 72)
    if not _git_limpio():
        print("RESULTADO: el arbol NO quedo limpio tras revertir las mutaciones")
        return 2
    print("arbol limpio tras revertir todas las mutaciones")
    if fallos:
        print("RESULTADO: CALIBRACION FALLIDA")
        for f in fallos:
            print("  - " + f)
        return 1
    print(f"RESULTADO: {len(MUTACIONES)}/{len(MUTACIONES)} controles negativos "
          "rojos POR SU CAUSA, con el mensaje comprobado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
