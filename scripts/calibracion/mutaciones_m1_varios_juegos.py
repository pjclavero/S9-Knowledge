#!/usr/bin/env python3
"""M-1 (VARIOS JUEGOS) — cada garantía nueva tiene que ponerse ROJA por su causa.

Arnés de calibración: una garantía no cuenta hasta que hay una prueba capaz de
ponerse ROJA POR LA CAUSA CORRECTA. Aplica mutaciones de una en una sobre el
árbol COMMITEADO, corre SUS testigos y comprueba, por mutación:

  1. que la suite se pone roja (color),
  2. QUÉ pruebas fallan (las esperadas tienen que estar entre ellas),
  3. que el MENSAJE del rojo dice la causa esperada.

Y después restaura, comprobando la restauración POR EFECTO: árbol limpio en lo
TRACKED *y* los testigos verdes otra vez.

Tres familias, las que pide el paquete:

  FUGAS ENTRE JUEGOS
    M1  `allowed_workspaces` vuelve a ser la UNIÓN de los juegos del usuario
        (y no su juego activo): quien tiene dos juegos los ve a la vez.
    M2  el acceso por juego deja de mirar las concesiones: todo usuario tiene
        todos los juegos.
    M7  dos carpetas que declaran el MISMO juego vuelven a cargarse (N-4).
    M9  el usuario sin concesiones de juego recibe TODOS los juegos, no sólo el
        juego por defecto.
    M10 ese mismo usuario recibe un juego por defecto que NADIE declaró.
    M11 una retirada explícita de un juego deja de ganar a sus partidas.
  JUEGO ACTIVO IGNORADO
    M3  el juego que eligió el usuario se ignora y siempre manda el de defecto.
  PERMISO DE APLICAR DE OTRO JUEGO
    M4  el permiso de aplicar deja de comparar el juego de la ingesta con los
        habilitados: se aplica en cualquier juego.
    M5  el visor deja de entregar al gate el juego del plan: el gate recibe la
        lista tal cual y rechaza hasta los juegos habilitados.
    M6  el visor entrega al gate el nombre de CUALQUIER juego, habilitado o no.
  ALTA
    M8  el alta vuelve a admitir el identificador de un juego que ya declara
        otra carpeta.

TECHO: estos testigos corren SIN Neo4j. El mismo recorrido contra una base
real (ingesta y apply en dos juegos, permiso por juego con el gate real y
aislamiento de lectura) lo ejecuta `viewer/tests/test_m1_varios_juegos_neo4j.py`
en el job «Authz integration (Neo4j efímero)»; este arnés no lo repite.

Uso: python3 scripts/calibracion/mutaciones_m1_varios_juegos.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
TESTIGO = "viewer/tests/test_m1_varios_juegos.py"
TESTIGO_ALTA = "viewer/tests/test_p3_juegos_y_glosario.py"

JUEGOS = "viewer/app/authz/juegos.py"
DEPENDENCIAS = "viewer/app/authz/dependencies.py"
AUTORIDAD = "viewer/app/authz/autoridad_workspace.py"
APLICAR = "viewer/app/services/v3_apply.py"
ALTA = "viewer/app/glosario_juego.py"


def _purgar_pycache() -> None:
    for d in RAIZ.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)


def _arbol_limpio_tracked() -> bool:
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                       cwd=RAIZ, capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == ""


def _correr(testigos: list[str]) -> tuple[int, str]:
    _purgar_pycache()
    r = subprocess.run(
        [sys.executable, "-m", "pytest", *testigos, "-q", "--no-header",
         "--color=no", "-p", "no:randomly"],
        cwd=RAIZ, capture_output=True, text=True,
    )
    return r.returncode, r.stdout + r.stderr


def _fallos(salida: str) -> list[str]:
    return sorted({
        linea.split("::")[-1].split(" ")[0]
        for linea in salida.splitlines()
        if linea.startswith("FAILED") or "FAILED " in linea
    })


#: (nombre, fichero, texto_original, texto_mutado, testigos,
#:  pruebas_que_deben_enrojecer, fragmento_del_mensaje)
MUTACIONES = [
    (
        "M1 — FUGA: `allowed_workspaces` vuelve a ser la UNIÓN de los juegos "
        "del usuario, no su juego activo",
        DEPENDENCIAS,
        "        default_workspace=juego,\n",
        "        default_workspace=juego,\n"
        "        allowed_workspaces=juegos.juegos_de_la_peticion(request),\n",
        [TESTIGO],
        ["test_con_un_juego_activo_la_revision_no_muestra_el_otro"],
        "el juego activo no aísla la revisión",
    ),
    (
        "M2 — FUGA: el acceso por juego deja de mirar las concesiones (todo "
        "usuario tiene todos los juegos)",
        JUEGOS,
        "    if _es_admin(user):\n        return list(juegos)\n    user_id = ",
        "    if True:\n        return list(juegos)\n    user_id = ",
        [TESTIGO],
        ["test_el_selector_no_acepta_un_juego_sin_acceso_ni_inventado",
         "test_unidad_reglas_de_acceso_por_juego"],
        "sin acceso",
    ),
    (
        "M3 — JUEGO ACTIVO IGNORADO: siempre manda el juego por defecto",
        JUEGOS,
        "    if isinstance(elegido, str) and elegido.strip() in accesibles:",
        "    if False:",
        [TESTIGO],
        ["test_selector_de_juego", "test_unidad_el_juego_activo"],
        "el juego elegido se ignora",
    ),
    (
        "M4 — PERMISO DE OTRO JUEGO: el permiso de aplicar deja de comparar el "
        "juego de la ingesta con los habilitados",
        APLICAR,
        "    if workspace is not None and workspace not in juegos:\n"
        "        return PermisoDeAplicar(PERMISO_OTRO_JUEGO, juego, workspace, juegos)",
        "    if False:\n"
        "        return PermisoDeAplicar(PERMISO_OTRO_JUEGO, juego, workspace, juegos)",
        [TESTIGO],
        ["test_aplicar_en_un_juego_no_habilitado_no_llega_al_gate",
         "test_unidad_permiso_de_aplicar_por_juego"],
        "se aplicó en un juego que la configuración no habilita",
    ),
    (
        "M5 — PERMISO POR JUEGO ROTO: el gate recibe la lista tal cual y no el "
        "juego del plan",
        APLICAR,
        "    if workspace is not None and permiso_de_aplicar(workspace).habilitado:\n"
        "        entorno[ENV_WRITER_WORKSPACE] = workspace",
        "    if False:\n"
        "        entorno[ENV_WRITER_WORKSPACE] = workspace",
        [TESTIGO],
        ["test_aplicar_en_cada_juego_habilitado_llega_al_gate_y_el_gate_lo_admite",
         "test_unidad_permiso_de_aplicar_por_juego"],
        "GATE_WORKSPACE_DECLARATION_MISMATCH",
    ),
    (
        "M6 — PERMISO DE OTRO JUEGO: el visor entrega al gate el nombre de "
        "cualquier juego, habilitado o no",
        APLICAR,
        "    if workspace is not None and permiso_de_aplicar(workspace).habilitado:\n",
        "    if workspace is not None:\n",
        [TESTIGO],
        ["test_unidad_permiso_de_aplicar_por_juego"],
        "el gate recibe el nombre de un juego NO habilitado",
    ),
    (
        "M7 — FUGA (N-4): dos carpetas que declaran el mismo juego vuelven a "
        "cargarse",
        AUTORIDAD,
        "    juegos = tuple(ws for ws in del_perfil if ws not in duplicados)\n",
        "    juegos = tuple(del_perfil)\n",
        [TESTIGO],
        ["test_dos_carpetas_con_el_mismo_juego_no_cargan_ninguna"],
        "dos carpetas con el mismo juego se cargaron",
    ),
    (
        "M8 — ALTA: se admite el identificador de un juego que ya declara otra "
        "carpeta",
        ALTA,
        "        if ident in ya_declarados:\n",
        "        if False:\n",
        [TESTIGO_ALTA],
        ["test_alta_no_pisa_un_juego_ni_repite_su_identificador_ni_inventa_carpetas"],
        "se dio de alta un juego con el identificador de otro",
    ),
    (
        "M9 — FUGA: el usuario sin concesiones de juego recibe TODOS los juegos",
        JUEGOS,
        "        return [autoridad.valor] if autoridad.valor in juegos else []\n",
        "        return list(juegos)\n",
        [TESTIGO],
        ["test_un_usuario_sin_concesiones_de_juego_conserva_el_juego_por_defecto",
         "test_unidad_reglas_de_acceso_por_juego"],
        "un usuario sin concesiones de juego recibe juegos que nadie le dio",
    ),
    (
        "M10 — FUGA: el usuario sin concesiones recibe un juego por defecto que "
        "nadie declaró",
        JUEGOS,
        "    if sin_ninguna_concesion and autoridad.por_defecto_declarado:\n",
        "    if sin_ninguna_concesion:\n",
        [TESTIGO],
        ["test_unidad_reglas_de_acceso_por_juego"],
        "un defecto que NADIE declaró",
    ),
    (
        "M11 — FUGA: retirar un juego deja de ganar a las partidas concedidas "
        "en él",
        JUEGOS,
        "            permitido = filas[ws]\n",
        "            permitido = filas[ws] or ws in con_partida\n",
        [TESTIGO],
        ["test_unidad_reglas_de_acceso_por_juego"],
        "la retirada del juego gana a sus partidas",
    ),
]


def main() -> int:
    if not _arbol_limpio_tracked():
        print("ABORTA: el árbol tracked no está limpio. Commitea antes de "
              "calibrar — el checkout del arnés borra lo no commiteado.")
        return 2

    todos = sorted({t for m in MUTACIONES for t in m[4]})
    rc, salida = _correr(todos)
    if rc != 0:
        print(f"ABORTA: los testigos no están verdes en la base (PYTEST_RC={rc})")
        print(salida[-3000:])
        return 2
    print(f"BASE: testigos verdes, PYTEST_RC={rc}\n")

    veredictos = []
    for nombre, rel, viejo, nuevo, testigos, esperadas, fragmento in MUTACIONES:
        f = RAIZ / rel
        original = f.read_text(encoding="utf-8")
        # EXACTAMENTE UNA aparición: con dos, «la primera» puede no ser la
        # correcta y el arnés mutaría otro sitio en silencio.
        if original.count(viejo) != 1:
            print(f"### {nombre}\n  DETECTOR ROTO: el texto a mutar aparece "
                  f"{original.count(viejo)} veces en {rel} (tiene que ser 1). "
                  "Un verde aquí sería FALSO.\n")
            veredictos.append((nombre, "DETECTOR ROTO"))
            continue

        f.write_text(original.replace(viejo, nuevo, 1), encoding="utf-8")
        rc_mut, salida_mut = _correr(testigos)
        fallos = _fallos(salida_mut)
        mensaje_ok = fragmento in salida_mut

        f.write_text(original, encoding="utf-8")
        _purgar_pycache()
        limpio = _arbol_limpio_tracked()
        rc_post, _ = _correr(testigos)

        print(f"### {nombre}")
        print(f"  fichero            : {rel}")
        print(f"  PYTEST_RC mutado   : {rc_mut}  (esperado != 0)")
        print(f"  pruebas en rojo    : {fallos}")
        print(f"  esperadas          : {sorted(esperadas)}")
        print(f"  MENSAJE contiene   : {fragmento!r} -> {mensaje_ok}")
        print(f"  restaurado (tracked limpio): {limpio}")
        print(f"  restaurado (PYTEST_RC post): {rc_post}  (esperado 0)")

        ok = (
            rc_mut != 0
            and set(esperadas).issubset(set(fallos))
            and mensaje_ok
            and limpio
            and rc_post == 0
        )
        print(f"  VEREDICTO          : {'CALIBRADA' if ok else 'NO CALIBRADA'}\n")
        veredictos.append((nombre, "CALIBRADA" if ok else "NO CALIBRADA"))

    print("=" * 70)
    for nombre, v in veredictos:
        print(f"  {v:<14} {nombre.splitlines()[0]}")
    return 0 if all(v == "CALIBRADA" for _, v in veredictos) else 1


if __name__ == "__main__":
    sys.exit(main())
