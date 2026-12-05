#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calibracion RC2-02 — `writer-schema` y las tres identidades de Neo4j.

Revierte, una a una, las garantias del arreglo DENTRO DEL PRODUCTO (y de la doc
que define los roles), corre la prueba que debe protegerlas y exige que se ponga
roja POR SU CAUSA (se comprueba el texto del fallo, no el color).

Antes de mutar nada corre el CONTROL NULO: la suite entera sin mutar tiene que
estar VERDE. Sin el, un rojo de un mutante podria ser el de una suite ya rota.

TECHO: mide contra el doble de driver de la suite. Lo que solo el servidor
demuestra vive en `viewer/tests/test_corte5_credencial_solo_lectura_neo4j_real.py`
(casos `test_rc2_02_*`, job «Viewer Tests» contra Neo4j Enterprise real).

USO
---
    python3 scripts/calibracion/mutaciones_rc2_02_writer_schema_verify.py

Requiere arbol sin cambios tracked: las mutaciones se revierten con
`git checkout --`, asi que hay que COMMITEAR antes de calibrar.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

CLI = "data-engine/app/knowledge_v3/writer/schema_cli.py"
SCHEMA = "data-engine/app/knowledge_v3/writer/schema.py"
WRITER = "data-engine/app/knowledge_v3/writer/writer.py"
DRIVER = "data-engine/app/knowledge_v3/driver_neo4j.py"
README = "deploy/README.md"
LIB_SH = "deploy/scripts/lib.sh"
DEPLOY_SH = "deploy/scripts/deploy.sh"
APPLY = "viewer/app/services/v3_apply.py"
SUITE = "data-engine/app/tests/test_writer_schema_verify_rc2_02.py"
T_SECRETOS = "deploy/tests/test_rc2_02_secreto_de_esquema_fuera.py"
T_CAUSAS = "viewer/tests/test_rc2_02_causa_del_rechazo_en_el_log.py"
#: Control nulo: los tres ficheros de prueba que este calibrador usa.
SUITES = (SUITE, T_SECRETOS, T_CAUSAS)

_FIN_LECTOR = (
    '    "GRANT SHOW CONSTRAINT ON DATABASE {db} TO {role}",\n'
    '    "GRANT SHOW INDEX ON DATABASE {db} TO {role}",\n'
    ")\nSCHEMA_ROLE_PRIVILEGES"
)


class Mutacion:
    """Una garantia revertida, y la prueba que tiene que verlo."""

    def __init__(self, nombre, fichero, viejo, nuevo, prueba, esperado):
        self.nombre = nombre
        self.fichero = fichero
        self.viejo = viejo
        self.nuevo = nuevo
        self.prueba = prueba
        #: Fragmento que TIENE que aparecer en el fallo.
        self.esperado = esperado


MUTACIONES = [
    Mutacion(
        nombre="el Forbidden se reporta como «esquema incompleto»",
        fichero=CLI,
        viejo="        return RC_SIN_PRIVILEGIO\n",
        nuevo="        return RC_INCOMPLETO\n",
        prueba=f"{SUITE}::test_forbidden_es_codigo_de_autorizacion_no_incompleto",
        esperado="Forbidden no dio el rc de autorizacion",
    ),
    Mutacion(
        nombre="el README pierde SHOW CONSTRAINT del rol lector",
        fichero=README,
        viejo="GRANT SHOW CONSTRAINT ON DATABASE neo4j TO s9k_observador;\n",
        nuevo="",
        prueba=f"{SUITE}::test_readme_y_codigo_definen_los_mismos_tres_roles",
        esperado="diverge de la autoridad del codigo",
    ),
    Mutacion(
        nombre="el README pierde SHOW INDEX del rol lector",
        fichero=README,
        viejo="GRANT SHOW INDEX ON DATABASE neo4j TO s9k_observador;\n",
        nuevo="",
        prueba=f"{SUITE}::test_readme_y_codigo_definen_los_mismos_tres_roles",
        esperado="diverge de la autoridad del codigo",
    ),
    Mutacion(
        nombre="el codigo pierde SHOW INDEX del rol lector",
        fichero=SCHEMA,
        viejo=_FIN_LECTOR,
        nuevo=_FIN_LECTOR.replace('    "GRANT SHOW INDEX ON DATABASE {db} TO {role}",\n', ""),
        prueba=f"{SUITE}::test_cada_rol_concede_exactamente_su_lista_blanca[s9k_observador]",
        esperado="LISTA BLANCA ROTA",
    ),
    Mutacion(
        nombre="el rol lector gana GRANT INDEX (crear y BORRAR indices, sin palabra prohibida)",
        fichero=SCHEMA,
        viejo=_FIN_LECTOR,
        nuevo=_FIN_LECTOR.replace(
            ")\nSCHEMA_ROLE_PRIVILEGES",
            '    "GRANT INDEX ON DATABASE {db} TO {role}",\n)\nSCHEMA_ROLE_PRIVILEGES',
        ),
        prueba=f"{SUITE}::test_cada_rol_concede_exactamente_su_lista_blanca[s9k_observador]",
        esperado="LISTA BLANCA ROTA",
    ),
    Mutacion(
        nombre="is_forbidden vuelve a aceptar cualquier clase llamada Forbidden",
        fichero=SCHEMA,
        viejo='    return getattr(exc, "code", None) == NEO4J_FORBIDDEN_CODE\n',
        nuevo=('    return (getattr(exc, "code", None) == NEO4J_FORBIDDEN_CODE\n'
               '            or type(exc).__name__ == "Forbidden")\n'),
        prueba=(f"{SUITE}::test_lo_que_no_trae_el_codigo_forbidden_sigue_siendo_rc_error"
                "[clase-llamada-Forbidden-sin-codigo]"),
        esperado="is_forbidden acepta algo sin el codigo",
    ),
    Mutacion(
        nombre="is_forbidden acepta cualquier codigo de Neo4j",
        fichero=SCHEMA,
        viejo='    return getattr(exc, "code", None) == NEO4J_FORBIDDEN_CODE\n',
        nuevo='    return getattr(exc, "code", None) is not None\n',
        prueba=(f"{SUITE}::test_lo_que_no_trae_el_codigo_forbidden_sigue_siendo_rc_error"
                "[otro-codigo-neo4j]"),
        esperado="is_forbidden acepta algo sin el codigo",
    ),
    Mutacion(
        nombre="la denegacion de un indice se atribuye a CREATE CONSTRAINT",
        fichero=SCHEMA,
        viejo="        (OP_CREATE_INDEX, ENTITY_PARTIDA_INDEX_CYPHER),\n",
        nuevo="        (OP_CREATE_CONSTRAINT, ENTITY_PARTIDA_INDEX_CYPHER),\n",
        prueba=f"{SUITE}::test_la_cuenta_lectora_no_puede_crear_un_indice_que_falta",
        esperado="atribucion: la denegacion de un indice",
    ),
    Mutacion(
        nombre="el mensaje de la CLI arrastra el texto del servidor",
        fichero=CLI,
        viejo='            f"error_code={exc.code}: {_consejo(args.accion, exc, cuenta)}",\n',
        nuevo=('            f"error_code={exc.code}: {_consejo(args.accion, exc, cuenta)}"'
               ' f" ({exc.__cause__})",\n'),
        prueba=f"{SUITE}::test_el_mensaje_de_autorizacion_no_arrastra_el_texto_del_servidor",
        esperado="FUGA: el texto crudo del servidor",
    ),
    Mutacion(
        nombre="el rechazo del writer arrastra el texto del servidor",
        fichero=WRITER,
        viejo='                    "sin poder observar el esquema no se escribe; el privilegio "\n',
        nuevo=('                    f"sin poder observar el esquema no se escribe '
               '({exc.__cause__}); el privilegio "\n'),
        prueba=f"{SUITE}::test_el_writer_sin_show_constraint_no_escribe_y_lo_dice",
        esperado="FUGA: el rechazo del writer",
    ),
    Mutacion(
        nombre="ensure vuelve a aconsejar conceder DDL a la cuenta que fallo (B4)",
        fichero=CLI,
        viejo='        base + " Esta cuenta no puede crear lo que falta en el esquema, y no debe: "\n',
        nuevo='        base + " pidale a quien administra Neo4j que lo conceda a esta cuenta; "\n',
        prueba=f"{SUITE}::test_ensure_nunca_aconseja_dar_ddl_a_la_cuenta_que_fallo",
        esperado="CONSEJO DDL A LA LECTORA",
    ),
    Mutacion(
        nombre="ensure sin SHOW recibe el consejo del rol lector (O2)",
        fichero=CLI,
        viejo='    if accion == "verify":\n',
        nuevo='    if accion == "verify" or lectura:\n',
        prueba=f"{SUITE}::test_ensure_con_create_pero_sin_show_recibe_el_consejo_de_ensure",
        esperado="consejo del rol lector (O2)",
    ),
    Mutacion(
        nombre="verify devuelve 0 aunque falte una restriccion",
        fichero=CLI,
        viejo='        return RC_OK if resultado["completo"] else RC_INCOMPLETO\n',
        nuevo="        return RC_OK\n",
        prueba=f"{SUITE}::test_verify_con_una_restriccion_ausente_da_rc_incompleto",
        esperado="restriccion ausente debia dar rc 3",
    ),
    Mutacion(
        nombre="ensure traga la denegacion de creacion",
        fichero=SCHEMA,
        viejo="                    raise SchemaPrivilegeError(operacion) from exc\n",
        nuevo="                    continue\n",
        prueba=f"{SUITE}::test_la_cuenta_lectora_no_puede_crear_una_restriccion_que_falta",
        esperado="ensure con lector debia denegarse",
    ),
    Mutacion(
        nombre="el entorno (worker.env) gana al --neo4j-user explicito",
        fichero=DRIVER,
        viejo="    resolved_user = _first(user, environ.get(ENV_USER))\n",
        nuevo="    resolved_user = _first(environ.get(ENV_USER), user)\n",
        prueba=f"{SUITE}::test_el_argumento_explicito_gana_a_worker_env",
        esperado="ENTORNO GANA",
    ),
    # --- ronda 3 (N6) ---
    Mutacion(
        nombre="el entorno (worker.env) gana al --neo4j-password-file explicito",
        fichero=DRIVER,
        viejo="    resolved_file = _first(password_file, environ.get(ENV_PASSWORD_FILE))\n",
        nuevo="    resolved_file = _first(environ.get(ENV_PASSWORD_FILE), password_file)\n",
        prueba=f"{SUITE}::test_el_argumento_explicito_gana_a_worker_env",
        esperado="ENTORNO GANA: el fichero",
    ),
    Mutacion(
        nombre="el writer sigue adelante si se le deniega SHOW CONSTRAINTS (fail-closed)",
        fichero=WRITER,
        viejo="        except schema.SchemaPrivilegeError as exc:\n",
        nuevo="        except schema.SchemaPrivilegeError as exc:\n            return None\n",
        prueba=f"{SUITE}::test_el_writer_sin_show_constraint_no_escribe_y_lo_dice",
        esperado="el writer sigue adelante sin poder observar el esquema",
    ),
    Mutacion(
        nombre="el codigo pierde CREATE NEW PROPERTY NAME del rol de esquema",
        fichero=SCHEMA,
        viejo='    "GRANT CREATE NEW PROPERTY NAME ON DATABASE {db} TO {role}",\n',
        nuevo="",
        prueba=f"{SUITE}::test_cada_rol_concede_exactamente_su_lista_blanca[s9k_esquema]",
        esperado="LISTA BLANCA ROTA",
    ),
    Mutacion(
        nombre="el codigo pierde NAME MANAGEMENT del rol de escritura",
        fichero=SCHEMA,
        viejo='    "GRANT NAME MANAGEMENT ON DATABASE {db} TO {role}",\n',
        nuevo="",
        prueba=f"{SUITE}::test_cada_rol_concede_exactamente_su_lista_blanca[s9k_escritor]",
        esperado="LISTA BLANCA ROTA",
    ),
    Mutacion(
        nombre="el README pierde CREATE INDEX del rol de esquema",
        fichero=README,
        viejo="GRANT CREATE INDEX ON DATABASE neo4j TO s9k_esquema;\n",
        nuevo="",
        prueba=f"{SUITE}::test_readme_y_codigo_definen_los_mismos_tres_roles",
        esperado="diverge de la autoridad del codigo",
    ),
    Mutacion(
        nombre="el README pierde SHOW CONSTRAINT del rol de escritura",
        fichero=README,
        viejo="GRANT SHOW CONSTRAINT ON DATABASE neo4j TO s9k_escritor;\n",
        nuevo="",
        prueba=f"{SUITE}::test_readme_y_codigo_definen_los_mismos_tres_roles",
        esperado="diverge de la autoridad del codigo",
    ),
    Mutacion(
        nombre="el README concede el rol de escritura a la cuenta lectora",
        fichero=README,
        viejo="GRANT ROLE s9k_escritor TO s9k_writer;\n",
        nuevo="GRANT ROLE s9k_escritor TO s9k_worker_lector;\n",
        prueba=f"{SUITE}::test_readme_y_codigo_definen_los_mismos_tres_roles",
        esperado="concesiones rol->usuario",
    ),
    Mutacion(
        nombre="verify deja de remitir al rol lector documentado",
        fichero=CLI,
        viejo='            f"de deploy/README.md ({schema.READER_ROLE_NAME}) lo incluye; pidale a "\n',
        nuevo='            "de deploy/README.md lo incluye; pidale a "\n',
        prueba=f"{SUITE}::test_verify_aconseja_la_lectura_de_esquema_para_el_rol_lector",
        esperado="verify no remite al rol lector documentado",
    ),
    Mutacion(
        nombre="en una terminal el secreto vuelve a leerse con eco (readline)",
        fichero=DRIVER,
        viejo="        if sys.stdin.isatty():\n",
        nuevo="        if False:\n",
        prueba=f"{SUITE}::test_en_una_terminal_el_secreto_se_pide_sin_eco_y_con_aviso",
        esperado="SIN ECO",
    ),
    Mutacion(
        nombre="preparar_secretos vuelve a aceptar la credencial de esquema en secrets/",
        fichero=LIB_SH,
        viejo="            case \"${parte,,}\" in *esquema*|*schema*|*admin*)\n",
        nuevo="            case \"${parte,,}\" in *no-coincide-nunca*)\n",
        prueba=(f"{T_SECRETOS}::test_una_credencial_de_esquema_o_admin_en_secrets_"
                "para_el_despliegue[esquema]"),
        esperado="CREDENCIAL EXPUESTA",
    ),
    Mutacion(
        nombre="el paso 2c pierde la comprobacion: la credencial prohibida se ve con los servicios ya parados (N9)",
        fichero=DEPLOY_SH,
        viejo='credenciales_prohibidas_en_secretos "${S9K_CONFIG_ROOT}" \\\n',
        nuevo="true \\\n",
        prueba=(f"{T_SECRETOS}::test_N9_credencial_prohibida_para_en_2c_con_servicios_"
                "vivos_y_estado_intacto[fichero]"),
        esperado="N9: 2c NO PARA",
    ),
    Mutacion(
        nombre="la guarda mira solo el nombre del fichero, no los directorios de su ruta",
        fichero=LIB_SH,
        viejo='        IFS=/ read -r -a partes <<< "${rel}"\n',
        nuevo='        partes=("${rel##*/}")\n',
        prueba=(f"{T_SECRETOS}::test_una_credencial_de_esquema_o_admin_en_secrets_"
                "para_el_despliegue[directorio-esquema]"),
        esperado="CREDENCIAL EXPUESTA",
    ),
    Mutacion(
        nombre="el visor deja de extraer la causa del rechazo para su log",
        fichero=APPLY,
        viejo="        if error_code in _CAUSAS_ERROR_CODE and operacion in _CAUSAS_OPERACION:\n",
        nuevo="        if False:\n",
        prueba=f"{T_CAUSAS}::test_la_causa_de_privilegio_se_extrae_con_codigo_y_operacion",
        esperado="CAUSA PERDIDA",
    ),
    Mutacion(
        nombre="la linea de log del rechazo deja de llevar las causas",
        fichero=APPLY,
        viejo='                      ", ".join(causas) or "-")\n',
        nuevo='                      "-")\n',
        prueba=f"{T_CAUSAS}::test_la_linea_de_log_del_rechazo_lleva_las_causas",
        esperado="CAUSA NO CABLEADA",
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


def _pytest(*objetivos: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
         *objetivos],
        cwd=REPO, capture_output=True, text=True,
    )


def _lineas_de_fallo(salida: str) -> list:
    """Solo las lineas `E ` del informe de pytest: el MENSAJE del assert que
    fallo, no cualquier sitio de la salida donde aparezca el texto."""
    return [l for l in salida.splitlines() if l.startswith("E ")]


def main() -> int:
    if not _git_limpio():
        return 2

    print(f"{'=' * 72}\nCONTROL NULO: {', '.join(SUITES)} sin mutar")
    nulo = _pytest(*SUITES)
    print(f"  PYTEST_RC = {nulo.returncode}")
    if nulo.returncode != 0 or " passed" not in nulo.stdout:
        print(nulo.stdout[-2000:] + nulo.stderr[-2000:])
        print("RESULTADO: CONTROL NULO ROJO -- la suite sin mutar no esta verde; "
              "ningun rojo de abajo mediria nada")
        return 1

    fallos = []
    for m in MUTACIONES:
        print(f"\n{'=' * 72}\nMUTACION: {m.nombre}\n  fichero: {m.fichero}\n  prueba : {m.prueba}")
        _aplicar(m)
        try:
            proc = _pytest(m.prueba)
        finally:
            _revertir(m)

        salida = proc.stdout + proc.stderr
        rojo = proc.returncode != 0
        fallo = _lineas_de_fallo(salida)
        por_su_causa = any(m.esperado in l for l in fallo)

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
            continue
        for linea in fallo:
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
    print(f"RESULTADO: control nulo VERDE y {len(MUTACIONES)}/{len(MUTACIONES)} "
          "controles negativos rojos POR SU CAUSA, con el mensaje comprobado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
