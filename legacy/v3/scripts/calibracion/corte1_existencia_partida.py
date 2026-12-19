#!/usr/bin/env python3
"""CORTE 1 — arnés de calibración. Una garantía no cuenta hasta que hay una
prueba capaz de ponerse ROJA POR LA CAUSA CORRECTA.

Aplica mutaciones de una en una sobre el árbol COMMITEADO, corre el testigo y
comprueba tres cosas por mutación:

  1. que la suite se pone roja (color),
  2. QUÉ pruebas fallan (no basta con que falle algo),
  3. que el MENSAJE del rojo dice la causa esperada (un rojo por la causa
     equivocada se lee igual que uno legítimo).

Y después restaura, **comprobando la restauración POR EFECTO**: árbol limpio en
lo TRACKED *y* la suite verde otra vez. Purga `__pycache__` antes de cada
ejecución: en esta sesión un `.pyc` de igual tamaño sobrevivió a un revert y el
intérprete siguió ejecutando el código mutado con `git status` limpio.

Uso: python3 scripts/calibracion/corte1_existencia_partida.py
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from localizadores import mutar_en_funcion, mutar_unico  # noqa: E402

RAIZ = Path(__file__).resolve().parents[2]
TESTIGO = "viewer/tests/test_corte1_existencia_canonica_partida.py"


def _sh(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=RAIZ, capture_output=True, text=True)


def _purgar_pycache() -> None:
    for d in RAIZ.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)


def _arbol_limpio_tracked() -> bool:
    """El trinquete mira lo TRACKED: es lo que la mutación puede destruir."""
    r = _sh(["git", "status", "--porcelain", "--untracked-files=no"])
    return r.returncode == 0 and r.stdout.strip() == ""


def _correr_testigo() -> tuple[int, str]:
    _purgar_pycache()
    r = subprocess.run(
        # `--color=no`: sin esto los codigos ANSI envuelven la palabra FAILED y
        # el parser de abajo devuelve [] con la suite en rojo. Paso por ese cero
        # falso al calibrar este mismo arnes: el detector tambien se calibra.
        [sys.executable, "-m", "pytest", TESTIGO, "-q", "--no-header",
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


# ---------------------------------------------------------------------------
# M6 — LOCALIZADOR ESTRUCTURAL (D1 de la revisión independiente de PR #259)
# ---------------------------------------------------------------------------
# La versión anterior de M6 era un `.replace(texto_literal, ..., 1)` anclado a
# `{% for pid in partidas_descubribles %}` con OCHO espacios de indentación.
# El Corte 6B-2(b) añadió un SEGUNDO bucle sobre la MISMA enumeración (el
# selector «qué partida nombrar», con DOCE espacios) y ese bucle nuevo
# aparece ANTES en el fichero. La cadena de OCHO espacios que ancla el
# `replace` es SUBCADENA de la línea de DOCE espacios del selector nuevo
# (los cuatro espacios de más son sólo indentación previa), así que
# `str.replace(..., 1)`, que busca la PRIMERA ocurrencia en todo el texto,
# mutaba el SELECTOR NUEVO -- y dejaba el bucle del grant INTACTO. No es que
# el testigo mirase la página entera y la otra sección produjese la misma
# evidencia: el testigo scopeado al grant TAMBIÉN queda verde con esta
# mutación, porque el `<select>` del grant nunca cambió. Medido: aplicar esta
# mutación vieja con el testigo nuevo ya acotado a la sección del grant sigue
# dando PYTEST_RC=0, 14 passed. Acotar el testigo por sí solo NO habría
# bastado -- la mitad que sostiene la garantía es el mutador ESTRUCTURAL de
# abajo, que localiza por la ruta canónica del formulario y no por texto ni
# posición. Consecuencia real de la versión vieja: se podía borrar el
# selector de «Conceder acceso» y la suite seguía verde.
#
# El arreglo NO es cambiar el texto del `.replace()` -- eso volvería a
# romperse a la siguiente reindentación o al siguiente bloque movido. M6 se
# ancla ahora a la ESTRUCTURA ÚNICA de «Conceder acceso»: el formulario cuya
# `action` es la ruta canónica de grant, y dentro de él el campo que ese
# formulario envía como partida. La propiedad mutada es UNA y no la mueve
# nada de lo siguiente:
#
#   - añadir otro bucle legítimo sobre `partidas_descubribles`,
#   - mover el bloque a otra parte del fichero,
#   - cambiar su indentación,
#   - añadir otra vista de la misma enumeración.
#
# Techo declarado: el localizador cierra el formulario en el primer
# `</form>` posterior a su apertura (HTML no admite formularios anidados) y
# exige que dentro del `<select>` del grant haya EXACTAMENTE un bucle sobre
# `partidas_descubribles`. Si hubiera cero o dos, devuelve None -> DETECTOR
# ROTO, nunca un verde silencioso.
RUTA_GRANT_CANONICA = "/admin/partidas/grant"
CAMPO_GRANT_PARTIDA = "partida_id"
_RE_FOR_DESCUBRIBLES = re.compile(
    r"\{%-?\s*for\s+(\w+)\s+in\s+partidas_descubribles\s*-?%\}"
)


def _mutar_oferta_del_grant(texto: str) -> str | None:
    """Neutraliza la oferta de partidas DEL FORMULARIO DE CONCEDER, y sólo ésa."""
    apertura = re.search(
        r'<form\b[^>]*\baction="' + re.escape(RUTA_GRANT_CANONICA) + r'"[^>]*>',
        texto,
    )
    if apertura is None:
        return None
    fin_form = texto.find("</form>", apertura.end())
    if fin_form == -1:
        return None

    for sel in re.finditer(r"<select\b[^>]*>", texto[apertura.end():fin_form]):
        if not re.search(r'\bname="' + CAMPO_GRANT_PARTIDA + r'"', sel.group(0)):
            continue
        ini = apertura.end() + sel.end()
        fin = texto.find("</select>", ini)
        if fin == -1 or fin > fin_form:
            return None
        cuerpo, n = _RE_FOR_DESCUBRIBLES.subn(
            r"{% for \1 in [] %}{# M6: el grant no ofrece ninguna partida #}",
            texto[ini:fin],
        )
        if n != 1:
            return None
        return texto[:ini] + cuerpo + texto[fin:]
    return None


# --- Las mutaciones: (nombre, fichero, texto_original, texto_mutado,
#                      pruebas_que_deben_enrojecer, fragmento_del_mensaje) ---
MUTACIONES = [
    (
        "M1 — `partida_exists` vuelve a la forma AGNÓSTICA de workspace "
        "(la mutación obligatoria: es literalmente el defecto medido)",
        "viewer/app/auth/db.py",
        '''        "SELECT 1 FROM partida_access WHERE workspace = ? AND partida_id = ? LIMIT 1",
        (workspace.strip(), partida_id.strip()),''',
        '''        "SELECT 1 FROM partida_access WHERE partida_id = ? LIMIT 1",
        (partida_id.strip(),),''',
        ["test_EL_CRUCE_workspace_B_partida_X_inexistente_NO_valida_en_B",
         "test_activar_X_en_workspace_incorrecto_es_RECHAZADO",
         "test_la_concesion_FANTASMA_no_altera_la_existencia_de_ninguna_canonica",
         "test_reverificar_una_concesion_CRUZADA_es_RECHAZADO"],
        # `test_un_workspace_inventado...` NO entra aqui, y el primer pase de
        # calibracion lo demostro: esa prueba no enrojece con M1 porque
        # `partida_existe` corta en `es_workspace_canonico` ANTES de llegar al
        # SQL. La expectativa estaba mal, no el codigo. Esa capa la mutila M1b.
        "el cruce no está cerrado",
    ),
    (
        # RONDA 2 DE REVISION sobre PR #253 (Corte 6A): igual que M2, el
        # testigo HTTP original (`test_conceder_con_workspace_inventado_NO_crea_existencia`)
        # usa un `PARTIDA_FANTASMA` que ninguna enumeracion de boveda conoce,
        # asi que la guarda nueva de `partida_id` lo para IGUAL con esta
        # mutacion aplicada, y el testigo no ve que `es_workspace_canonico` se
        # rompio. Se sustituye por el testigo con workspace REAL-pero-no-
        # canonico (mismo que M2), que SI depende de que la guarda de
        # workspace funcione: `es_workspace_canonico` siempre True vuelve
        # "canonico" a un workspace real ajeno, y su partida SI esta en la
        # enumeracion, asi que el grant pasa (302) si esta mutacion no
        # enrojece.
        "M1b — `es_juego_del_despliegue` devuelve siempre True: un workspace "
        "inventado (o uno real pero no canónico) vuelve a comportarse como "
        "el ámbito efectivo",
        "viewer/app/authz/existencia.py",
        # M-1: la guarda se llama ahora `es_juego_del_despliegue` y compara
        # contra el CONJUNTO de juegos; la mutacion es la misma (siempre True).
        # Su testigo HTTP ya no usa un segundo juego real (desde M-1 es un
        # juego del despliegue y conceder en el es correcto): fuerza que la
        # enumeracion de partidas admita la partida en un workspace que no es
        # juego, para que solo la guarda de workspace pueda pararlo.
        """    juegos = juegos_del_despliegue()
    if not juegos:
        return False""",
        """    juegos = juegos_del_despliegue()
    if True:
        return True""",
        ["test_conceder_a_un_workspace_que_no_es_juego_del_despliegue_sigue_rechazado",
         "test_un_workspace_inventado_no_contiene_partidas_ni_las_suyas"],
        "se comporta como un ámbito real",
    ),
    (
        # RONDA 2 DE REVISION sobre PR #253 (Corte 6A): la primera version de
        # esta mutacion usaba `test_conceder_con_workspace_inventado_NO_crea_existencia`
        # como testigo, y con la guarda de `partida_id` que anadio el Corte 6A
        # (`sources_catalog.partidas_descubiertas_en_boveda`) ese testigo dejo
        # de enrojecer: un `PARTIDA_FANTASMA` puramente inventado no aparece en
        # NINGUNA enumeracion, workspace real o no, asi que la guarda nueva
        # ENSOMBRECIA a esta y el testigo quedo ciego sin que nadie lo notara
        # (detectado por un revisor independiente, no por este arnes).
        #
        # El testigo correcto necesita un workspace REAL (con su propio perfil
        # y su propia partida discutible) que no sea el CANONICO -- asi la
        # guarda de `partida_id` sola no basta para pararlo, y la unica que
        # puede hacerlo es la de `workspace`.
        "M2 — el panel deja de validar el workspace al conceder "
        "(vuelve el texto libre por debajo de la pantalla)",
        # TERCERA ANCLA AMBIGUA DESTAPADA AL RETIRAR EL `replace(..., 1)`. La
        # guarda `es_workspace_canonico(workspace)` existe TRES veces en
        # `admin.py`: en `admin_partidas_grant` (este caso),
        # `admin_partidas_label` (6B-2a) y `admin_partidas_label_partida`
        # (6B-2b). El `replace(..., 1)` acertaba por el orden de definicion:
        # el grant esta primero. Si un carril futuro hubiera movido o anadido
        # un endpoint por encima, M2 habria mutado OTRA guarda y el testigo del
        # grant habria seguido verde con la suya intacta -- el mismo defecto
        # que ya se cobro a M6. Se acota por estructura al endpoint que el
        # testigo ejerce.
        "viewer/app/routers/admin.py",
        lambda texto: mutar_en_funcion(
            texto,
            "admin_partidas_grant",
            "    if not existencia.es_juego_del_despliegue(workspace):",
            "    if False and not existencia.es_juego_del_despliegue(workspace):",
        ),
        None,
        ["test_conceder_a_un_workspace_que_no_es_juego_del_despliegue_sigue_rechazado"],
        "se concedió acceso a un workspace que NO es un juego del despliegue",
    ),
    (
        # El primer pase mutaba esta linea a
        # `auth_db.partida_exists(conn, partida_id, partida_id)`, y el testigo
        # NO enrojecio: pasar el partida_id como workspace no encuentra fila y
        # devuelve False. Esa mutacion era ELLA MISMA fail-closed, no el
        # defecto. Aqui se reproduce el SQL agnostico original, que es el
        # comportamiento que habia que poder recrear.
        "M3 — la re-verificación por petición vuelve a ignorar el workspace "
        "(SQL agnóstico en línea: el defecto original, recreado)",
        "viewer/app/authz/dependencies.py",
        "                return existencia.partida_existe(conn, workspace, partida_id)",
        '                return conn.execute(\n'
        '                    "SELECT 1 FROM partida_access WHERE partida_id = ? LIMIT 1",\n'
        '                    (partida_id,),\n'
        '                ).fetchone() is not None',
        ["test_reverificar_una_concesion_CRUZADA_es_RECHAZADO"],
        "y dejó",
    ),
    (
        "M3b — un cuarto consumidor pregunta por su cuenta a "
        "`auth_db.partida_exists`, saltándose el único sitio que decide",
        "viewer/app/routers/partida.py",
        "            elif not existencia.partida_existe(conn, workspace, chosen):",
        "            elif not auth_db.partida_exists(conn, workspace, chosen):",
        ["test_los_tres_consumidores_entran_por_app_authz_existencia"],
        "sin pasar por app.authz.existencia",
    ),
    (
        "M4 — `workspace` vuelve a ser opcional en la firma "
        "(un llamante viejo colaría un fail-closed MUDO en vez de romper)",
        "viewer/app/auth/db.py",
        "def partida_exists(conn: sqlite3.Connection, workspace: str, partida_id: str) -> bool:",
        "def partida_exists(conn: sqlite3.Connection, workspace: str = \"\", partida_id: str = \"\") -> bool:",
        ["test_partida_exists_exige_el_workspace_y_no_lo_hace_opcional"],
        "tiene default",
    ),
    (
        # RONDA 2 DE REVISION sobre PR #253 (Corte 6A): el input de texto
        # libre con `list="partidas_existentes"` que esta mutacion borraba ya
        # NO EXISTE -- el Corte 6A lo sustituyo por un `<select>` pintado con
        # la boveda real. El texto a mutar ya no esta en el fichero
        # (DETECTOR ROTO), y el test que esperaba fue renombrado. Se actualiza
        # a la garantia visible EQUIVALENTE de hoy: el `<select>` que enumera
        # `partidas_descubribles` y el texto que dice que no es un eco de
        # concesiones.
        "M6 — LA PANTALLA: se BORRA el `<select>` de partidas descubiertas "
        "(vuelve a no haber ninguna opción real que elegir). Borrar una "
        "garantía visible del todo no puede dejar la suite igual de verde",
        "viewer/app/templates/auth/admin/partidas.html",
        # OBJETIVO ESTABLE POR ESTRUCTURA, NO POR TEXTO. Ver
        # `_mutar_oferta_del_grant` arriba: el ancla literal (con su
        # indentación) quedó INERTE cuando 6B-2(b) añadió un segundo bucle
        # sobre la misma enumeración. Ahora la mutación se localiza dentro
        # del formulario de conceder y ataca SOLO su oferta.
        _mutar_oferta_del_grant,
        None,
        ["test_la_pantalla_ofrece_las_partidas_de_la_boveda_real_no_un_eco_de_concesiones"],
        "la pantalla no ofrece la partida que SÍ existe",
    ),
    (
        "M5 — LA PANTALLA: se borra el campo de sólo lectura y la lista de "
        "partidas. Si la garantía es visible, el testigo tiene que PEDIRLA: "
        "borrarla entera no puede dejar la suite igual de verde",
        "viewer/app/templates/auth/admin/partidas.html",
        '''             value="{{ workspace_canonico | e }}" readonly aria-readonly="true">''',
        '''             placeholder="juego:leyenda" required>''',
        ["test_el_formulario_ya_no_pide_el_workspace_de_memoria"],
        "sigue siendo texto libre",
    ),
]


def main() -> int:
    if not _arbol_limpio_tracked():
        print("ABORTA: el árbol tracked no está limpio. Commitea antes de "
              "calibrar — el checkout del arnés borra lo no commiteado.")
        return 2

    rc, salida = _correr_testigo()
    if rc != 0:
        print(f"ABORTA: el testigo no está verde en la base (PYTEST_RC={rc})")
        print(salida[-2000:])
        return 2
    print(f"BASE: testigo verde, PYTEST_RC={rc}\n")

    veredictos = []
    for nombre, rel, viejo, nuevo, esperadas, fragmento in MUTACIONES:
        f = RAIZ / rel
        original = f.read_text(encoding="utf-8")
        # `viejo` puede ser un texto literal o un MUTADOR estructural
        # (callable texto -> texto mutado | None). Un mutador que devuelve
        # None es DETECTOR ROTO, igual que un literal ausente: nunca un
        # verde silencioso.
        if callable(viejo):
            mutado = viejo(original)
        else:
            # NO `original.replace(viejo, nuevo, 1)`. Ese `1` elegía la PRIMERA
            # aparición en todo el fichero, y por ahí entró el defecto de M6
            # documentado arriba: un bloque legítimo nuevo apareció ANTES en el
            # fichero, la mutación cayó en él, la garantía real quedó intacta y
            # el arnés siguió VERDE. «La primera» y «la correcta» sólo coinciden
            # con certeza cuando hay exactamente UNA. `mutar_unico` lo exige y
            # devuelve None —DETECTOR ROTO— en cuanto deja de ser cierto, en vez
            # de mutar el sitio equivocado en silencio.
            mutado = mutar_unico(original, viejo, nuevo)
        if mutado is None or mutado == original:
            print(f"### {nombre}\n  DETECTOR ROTO: la mutación no se pudo "
                  f"aplicar sobre {rel} (ancla ausente o ambigua). Un verde "
                  f"aquí sería FALSO.\n")
            veredictos.append((nombre, "DETECTOR ROTO"))
            continue

        f.write_text(mutado, encoding="utf-8")
        rc_mut, salida_mut = _correr_testigo()
        fallos = _fallos(salida_mut)
        mensaje_ok = fragmento in salida_mut

        # Restaurar SIEMPRE, y verificar por efecto.
        f.write_text(original, encoding="utf-8")
        _purgar_pycache()
        limpio = _arbol_limpio_tracked()
        rc_post, _ = _correr_testigo()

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
