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
    M7  dos carpetas que declaran el MISMO juego vuelven a cargarse (N-4), en
        la autoridad; M13 en el catálogo de fuentes; M14 en la pantalla de
        juegos; M21 al sellar y aplicar; M23 en el worker; M27 en las
        etiquetas (y su escritor).
    M9  con varios juegos, un usuario sin concesión recibe el juego por
        defecto (USR §4: solo cuenta lo concedido).
    M11 con UN solo juego, una retirada expresa deja de respetarse.
    M15 conceder una partida devuelve un juego retirado.
    M18 el aviso de divergencia enseña los juegos a cualquiera.
    M20 un gestor no administrador se da juegos o da juegos ajenos; M32
        retira partidas ajenas si el usuario ya no existe.
  N-4: UNA SOLA REGLA PARA «QUÉ CARPETA ES UN JUEGO»
    M24 el catálogo vuelve a tratar como juego una carpeta `_`, oculta o
        enlace (y ofrece su material).
    M25 la autoridad vuelve a tener su propio bucle sobre la raíz.
    M26 el health diagnostica como juego lo que no lo es.
    M22 el worker ingiere aunque el perfil ya declare otro juego; M28 sin
        `S9K_VAULT_ROOT` en su entorno deja de revalidar; M29 ingiere material
        de una carpeta que no es de juego; M30 ingiere sin poder cargar la regla.
    M34/M35 la regla vuelve a exigir el perfil (visor / worker): una carpeta
        de juego sin perfil deja de ser su juego (docs/89 §2).
    M36/M37 el nombre de una carpeta sin perfil deja de repetir el juego que
        declara el perfil de otra (visor / worker). M38 `_plantilla` cuenta.
  EL PASO DE UNO A VARIOS JUEGOS
    M10 el acceso que ya se tenía no se escribe: quien existía pierde su juego.
    M12 sin juego por defecto declarado, se adivina cuál era.
    M19 sin juego por defecto, la administración no lo ve avisado.
    M31 el acceso heredado se escribe sin auditoría.
    M33 el acceso heredado alcanza a quien se creó con varios juegos.
  JUEGO ACTIVO IGNORADO
    M3  el juego que eligió el usuario se ignora y siempre manda el de defecto.
    M16 la partida activa se re-verifica en el juego por defecto.
    M17 las pantallas sin juego en la URL abren el del entorno.
  PERMISO DE APLICAR DE OTRO JUEGO
    M4  el permiso de aplicar deja de comparar el juego de la ingesta con los
        habilitados: se aplica en cualquier juego.
    M5  el visor deja de entregar al gate el juego del plan: el gate recibe la
        lista tal cual y rechaza hasta los juegos habilitados.
    M6  el visor entrega al gate el nombre de CUALQUIER juego, habilitado o no.
    M39 con `S9K_WRITER_WORKSPACE=*` se admite un workspace que no es un juego
        de la bóveda.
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
TESTIGO_SELLADO = "viewer/tests/test_m1_sellado_juego_no_disponible.py"
TESTIGO_N4 = "viewer/tests/test_m1_n4_regla_unica.py"
#: Una partida es su carpeta, aunque esté vacía (`docs/89` §2-§3).
TESTIGO_PARTIDAS = "viewer/tests/test_partidas_por_carpeta.py"
#: Del motor: se corre en un pytest APARTE (el visor y el motor tienen cada uno
#: su paquete `app` y no pueden convivir en el mismo proceso).
TESTIGO_WORKER = "data-engine/app/tests/test_m1_revalidacion_del_juego.py"

JUEGOS = "viewer/app/authz/juegos.py"
DEPENDENCIAS = "viewer/app/authz/dependencies.py"
AUTORIDAD = "viewer/app/authz/autoridad_workspace.py"
APLICAR = "viewer/app/services/v3_apply.py"
ALTA = "viewer/app/glosario_juego.py"
CATALOGO = "viewer/app/sources_catalog.py"
ADMIN = "viewer/app/routers/admin.py"
OPERACIONES = "viewer/app/routers/chassis_operations.py"
HANDLER = "data-engine/app/jobs/handlers/ingest_v3.py"
BOVEDA = "viewer/app/boveda_juegos.py"
HEALTH = "viewer/app/health/checks.py"
DB = "viewer/app/auth/db.py"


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
        "M39 — PERMISO DE OTRO JUEGO: con `*` se escribe en un workspace que no "
        "es un juego de la bóveda",
        APLICAR,
        "    elif workspace is not None and workspace not in juegos:\n",
        "    elif False:\n",
        [TESTIGO],
        ["test_comodin_no_escribe_en_lo_que_no_es_un_juego_de_la_boveda[no-existe]"],
        "ESCRITURA FUERA DE LA BÓVEDA",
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
        "M9 — FUGA: con varios juegos, un usuario sin concesión recibe el juego "
        "por defecto",
        JUEGOS,
        "    return [ws for ws in juegos if concedidos.get(ws) is True]\n",
        "    return [ws for ws in juegos if concedidos.get(ws) is True\n"
        "            or (ws == autoridad.valor and ws not in concedidos)]\n",
        [TESTIGO],
        ["test_un_usuario_creado_con_dos_juegos_solo_ve_lo_que_se_le_concede",
         "test_unidad_reglas_de_acceso_por_juego"],
        "un usuario creado con dos juegos recibe un juego que nadie le dio",
    ),
    (
        "M10 — PASO A VARIOS JUEGOS: el acceso que ya se tenía no se escribe y "
        "quien existía pierde su juego",
        JUEGOS,
        "        asegurar_acceso_heredado(conn, autoridad)\n",
        "        pass\n",
        [TESTIGO],
        ["test_quien_ya_existia_conserva_su_juego_por_escrito_y_no_recibe_el_nuevo",
         "test_unidad_acceso_heredado_escrito_una_vez_y_auditado"],
        "un usuario que ya existía perdió su juego",
    ),
    (
        "M11 — UN SOLO JUEGO: una retirada expresa deja de respetarse",
        JUEGOS,
        "        return [] if concedidos.get(unico) is False else [unico]\n",
        "        return [unico]\n",
        [TESTIGO],
        ["test_unidad_un_solo_juego_no_escribe_nada"],
        "una retirada expresa no se respeta con un solo juego",
    ),
    (
        "M12 — PASO A VARIOS JUEGOS: sin juego por defecto declarado se adivina "
        "cuál era el de la instalación",
        JUEGOS,
        "        if not autoridad.por_defecto_declarado or autoridad.valor not in juegos:\n",
        "        if autoridad.valor not in juegos:\n",
        [TESTIGO],
        ["test_unidad_sin_juego_por_defecto_no_se_hereda_nada_hasta_declararlo"],
        "se adivinó cuál era el juego de la instalación",
    ),
    (
        "M13 — N-4 EN EL CATÁLOGO: el catálogo de fuentes vuelve a ofrecer el "
        "material de un juego repetido",
        CATALOGO,
        "    for ws, carpetas_del_juego in boveda_juegos.repetidos(raiz).items():\n",
        "    for ws, carpetas_del_juego in {}.items():\n",
        [TESTIGO],
        ["test_dos_carpetas_con_el_mismo_juego_no_cargan_ninguna",
         "test_n4_un_perfil_incompleto_tambien_repite_y_lo_ven_igual_todos"],
        "dos carpetas con el mismo juego se cargaron",
    ),
    (
        "M14 — N-4 EN LA PANTALLA DE JUEGOS: deja de ver como repetido lo que la "
        "autoridad sí ve",
        ALTA,
        "    repetidos = boveda_juegos.repetidos(raiz)\n",
        "    repetidos = {}\n",
        [TESTIGO],
        ["test_n4_un_perfil_incompleto_tambien_repite_y_lo_ven_igual_todos"],
        "la pantalla de juegos no ve como repetido",
    ),
    (
        "M15 — RETIRADA EN GRANT: conceder una partida devuelve el juego que se "
        "le retiró al usuario",
        ADMIN,
        "        if del_juego is not None and not del_juego.enabled:\n",
        "        if False:\n",
        [TESTIGO],
        ["test_conceder_una_partida_da_su_juego_y_respeta_una_retirada"],
        "una concesión de partida devolvió un juego retirado",
    ),
    (
        "M16 — PARTIDA ACTIVA: se re-verifica en el juego por defecto y no en el "
        "juego activo",
        DEPENDENCIAS,
        "    if _still_has_access(user, partida_id, juego):\n",
        "    if _still_has_access(user, partida_id):\n",
        [TESTIGO],
        ["test_la_partida_activa_se_reverifica_en_el_juego_activo"],
        "la partida activa no se re-verifica en el juego activo",
    ),
    (
        "M17 — JUEGO ACTIVO IGNORADO en las pantallas sin juego en la URL: "
        "vuelven a abrir el del entorno",
        JUEGOS,
        "    return juego_activo_de_la_peticion(request)\n",
        "    from app.config import get_settings  # noqa: PLC0415\n"
        "    return get_settings().S9K_DEFAULT_WORKSPACE\n",
        [TESTIGO],
        ["test_las_pantallas_sin_juego_en_la_url_abren_el_juego_activo"],
        "con varios juegos la portada no abre el juego activo",
    ),
    (
        "M18 — FUGA DE IDENTIFICADORES: el aviso de divergencia, con varios "
        "juegos, se enseña a cualquiera",
        AUTORIDAD,
        "    if aviso is None or not aviso.get(\"varios_juegos\"):\n",
        "    if True:\n",
        [TESTIGO],
        ["test_un_revisor_de_A_no_ve_los_identificadores_de_otros_juegos"],
        "un revisor que solo tiene A recibe los identificadores",
    ),
    (
        "M19 — SILENCIO: con varios juegos y ninguno por defecto, la "
        "administración no lo ve avisado",
        JUEGOS,
        "    if len(autoridad.juegos) <= 1 or autoridad.por_defecto_declarado:\n",
        "    if True:\n",
        [TESTIGO],
        ["test_sin_juego_por_defecto_la_administracion_lo_ve_avisado"],
        "nadie avisa",
    ),
    (
        "M20 — GESTOR: un gestor de accesos no administrador se da juegos a sí "
        "mismo o da juegos ajenos",
        ADMIN,
        "    if gestor.is_admin():\n        return\n",
        "    if True:\n        return\n",
        [TESTIGO],
        ["test_un_gestor_no_administrador_no_se_da_juegos_ni_da_juegos_ajenos"],
        "un gestor se dio un juego a sí mismo",
    ),
    (
        "M21 — SELLADO: se sella y se aplica en un juego que ya no es del "
        "despliegue (N-4)",
        OPERACIONES,
        "    if not juegos.admite_sellar_y_aplicar(workspace):\n",
        "    if False:\n",
        [TESTIGO_SELLADO],
        ["test_sellar_y_aplicar_un_juego_repetido_no_hace_nada"],
        "se sello un plan de un juego que dos carpetas declaran a la vez",
    ),
    (
        "M22 — WORKER: ingiere aunque el perfil ya declare otro juego",
        HANDLER,
        "    if declarado != workspace:\n",
        "    if False:\n",
        [TESTIGO_WORKER],
        ["test_un_perfil_que_ya_declara_otro_juego_no_se_ingiere"],
        "el worker ingirio un trabajo cuyo perfil ya declara otro juego",
    ),
    (
        "M23 — WORKER: ingiere un juego que dos carpetas declaran a la vez (N-4)",
        HANDLER,
        "    if workspace in boveda.repetidos(carpeta.parent):\n",
        "    if False:\n",
        [TESTIGO_WORKER],
        ["test_sin_variable_un_juego_repetido_no_se_ingiere"],
        "el worker ingirio un juego que dos carpetas declaran a la vez",
    ),
    (
        "M24 — N-4 EN EL CATÁLOGO: una carpeta `_`, oculta o enlace vuelve a "
        "contar como juego y su material se ofrece",
        CATALOGO,
        "    carpetas = [c.name for c in boveda_juegos.carpetas_de_juego(raiz)]\n",
        "    carpetas = [c.name for c in sorted(raiz.iterdir()) if c.is_dir()]\n",
        [TESTIGO_N4],
        ["test_catalogo_ofrece_solo_material_de_carpetas_de_juego[guion]",
         "test_catalogo_ofrece_solo_material_de_carpetas_de_juego[oculta]"],
        "el catálogo ofrece material de una carpeta",
    ),
    (
        "M25 — N-4 EN LA AUTORIDAD: vuelve a tener su propio bucle sobre la raíz",
        AUTORIDAD,
        "            for carpeta, ws in sources_catalog.boveda_juegos.declaraciones(raiz_bovedas)\n",
        "            for carpeta, ws in [\n"
        "                (c.name, sources_catalog._workspace_declarado(\n"
        "                    c / sources_catalog.NOMBRE_PERFIL))\n"
        "                for c in sorted(raiz_bovedas.iterdir())\n"
        "                if (c / sources_catalog.NOMBRE_PERFIL).is_file()]\n",
        [TESTIGO_N4],
        ["test_autoridad_lee_los_perfiles_con_la_regla_unica[guion]",
         "test_autoridad_lee_los_perfiles_con_la_regla_unica[oculta]"],
        "la autoridad lee el perfil de una carpeta que no es de juego",
    ),
    (
        "M26 — N-4 EN EL HEALTH: diagnostica como juego una carpeta que no lo es",
        HEALTH,
        "            juegos = [c.name for c in sources_catalog.boveda_juegos.carpetas_de_juego(raiz)]\n",
        "            juegos = [n for n in (montaje.entradas or []) if (raiz / n).is_dir()]\n",
        [TESTIGO_N4],
        ["test_health[guion]", "test_health[enlace]"],
        "el health diagnostica como juego una carpeta que no lo es",
    ),
    (
        "M27 — N-4 EN LAS ETIQUETAS: con el juego repetido se elige una carpeta "
        "(y su escritor escribiría en ella)",
        BOVEDA,
        "    return raiz / carpetas[0] if len(carpetas) == 1 else None\n",
        "    return raiz / carpetas[0] if carpetas else None\n",
        [TESTIGO_N4],
        ["test_etiquetas_y_escritor_de_etiquetas[repetido]",
         "test_la_regla_unica[repetido]"],
        "con el juego repetido se elige una carpeta para escribir su nombre",
    ),
    (
        "M28 — WORKER: sin `S9K_VAULT_ROOT` en su entorno deja de revalidar la "
        "bóveda",
        HANDLER,
        "    carpeta = perfil.parent\n    if fuente.parent == carpeta:\n",
        "    carpeta = perfil.parent\n    if not os.environ.get(\"S9K_VAULT_ROOT\"):\n",
        [TESTIGO_WORKER],
        ["test_sin_variable_un_juego_repetido_no_se_ingiere",
         "test_sin_variable_un_enlace_simbolico_no_se_ingiere"],
        "el worker ingirio a traves de un enlace simbolico",
    ),
    (
        "M29 — WORKER: ingiere material de una carpeta que no es de juego",
        HANDLER,
        "    if not boveda.es_carpeta_de_juego(carpeta):\n",
        "    if False:\n",
        [TESTIGO_WORKER],
        ["test_sin_variable_lo_de_una_carpeta_que_no_es_de_juego_no_se_ingiere[_copia]",
         "test_sin_variable_lo_de_una_carpeta_que_no_es_de_juego_no_se_ingiere[.copia]"],
        "que no es una carpeta de juego",
    ),
    (
        "M30 — WORKER: sin poder cargar la regla de juegos, ingiere igual",
        HANDLER,
        "        raise IngestV3Error(\"JUEGO_NO_DISPONIBLE\") from exc\n",
        "        return\n",
        [TESTIGO_WORKER],
        ["test_si_no_se_puede_cargar_la_regla_falla_cerrado"],
        "sin poder cargar la regla de juegos, el worker ingirio igual",
    ),
    (
        "M31 — PASO A VARIOS JUEGOS: el acceso heredado se escribe sin auditoría",
        JUEGOS,
        "            conn, autoridad.valor, audit.WORKSPACE_ACCESS_GRANTED, desde)\n",
        "            conn, autoridad.valor, \"SIN_AUDITAR\", desde)\n",
        [TESTIGO],
        ["test_unidad_acceso_heredado_escrito_una_vez_y_auditado",
         "test_quien_ya_existia_conserva_su_juego_por_escrito_y_no_recibe_el_nuevo"],
        "el acceso heredado no queda auditado",
    ),
    (
        "M32 — GESTOR: retirar la partida de un usuario que ya no existe se salta "
        "la comprobación del gestor",
        ADMIN,
        "        _exigir_alcance_del_gestor(conn, admin, entry.user_id, entry.workspace)\n",
        "        if target is not None:\n"
        "            _exigir_alcance_del_gestor(conn, admin, entry.user_id, entry.workspace)\n",
        [TESTIGO],
        ["test_un_gestor_no_retira_partidas_ajenas_aunque_el_usuario_ya_no_exista"],
        "porque el",
    ),
    (
        "M33 — PASO A VARIOS JUEGOS: el acceso heredado también se escribe a quien "
        "se creó cuando ya había varios juegos (dado de alta solo para B, recibe A)",
        DB,
        "            WHERE u.created_at < ?\n",
        "            WHERE (u.created_at < ? OR 1 = 1)\n",
        [TESTIGO],
        ["test_unidad_quien_se_crea_con_varios_juegos_no_hereda_al_declarar_el_defecto",
         "test_al_declarar_el_juego_por_defecto_se_hereda_y_el_aviso_desaparece"],
        "un usuario dado de alta solo para B recibió A",
    ),
    # --- UN JUEGO ES SU CARPETA (docs/89 §2): la regla vuelve a exigir perfil ---
    (
        "M34 — REGLA: una carpeta de juego sin perfil vuelve a no ser ningún "
        "juego (se exige el perfil)",
        BOVEDA,
        "    return carpeta.name\n",
        "    raise ValueError(\"sin perfil no hay juego\")\n",
        [TESTIGO_N4],
        ["test_juego_sin_perfil_reconocido_por_todos_los_consumidores"],
        "JUEGO_SIN_PERFIL",
    ),
    (
        "M35 — WORKER: una carpeta de juego sin perfil vuelve a no ingerirse "
        "(se exige el perfil)",
        BOVEDA,
        "    return carpeta.name\n",
        "    raise ValueError(\"sin perfil no hay juego\")\n",
        [TESTIGO_WORKER],
        ["test_sin_perfil_la_carpeta_es_el_juego_y_llega_al_nucleo_con_el_perfil_por_defecto"],
        "JUEGO_SIN_PERFIL",
    ),
    (
        "M36 — N-4: el nombre de una carpeta sin perfil deja de repetir el juego "
        "que declara el perfil de otra",
        BOVEDA,
        "    for carpeta, ws in declaraciones(raiz):\n",
        "    for carpeta, ws in declaraciones(raiz):\n"
        "        if not tiene_perfil(raiz / carpeta):\n"
        "            continue\n",
        [TESTIGO_N4],
        ["test_n4_nombre_de_carpeta_sin_perfil_frente_al_perfil_de_otra"],
        "N4_NOMBRE_FRENTE_A_PERFIL",
    ),
    (
        "M37 — WORKER N-4: ingiere sin perfil un juego que el perfil de otra "
        "carpeta también declara",
        BOVEDA,
        "    for carpeta, ws in declaraciones(raiz):\n",
        "    for carpeta, ws in declaraciones(raiz):\n"
        "        if not tiene_perfil(raiz / carpeta):\n"
        "            continue\n",
        [TESTIGO_WORKER],
        ["test_sin_perfil_el_nombre_que_repite_el_perfil_de_otra_carpeta_no_se_ingiere"],
        "N4_NOMBRE_FRENTE_A_PERFIL",
    ),
    (
        "M38 — `_plantilla` vuelve a contar como carpeta de juego",
        BOVEDA,
        "    if not nombre or nombre.startswith((\"_\", \".\")):\n",
        "    if not nombre or nombre.startswith(\".\"):\n",
        [TESTIGO_N4],
        ["test_la_plantilla_sin_perfil_no_es_un_juego"],
        "PLANTILLA_ES_JUEGO",
    ),
    (
        "M39 — el catálogo vuelve a conocer solo las partidas con material "
        "(una carpeta de partida vacía no se puede conceder)",
        CATALOGO,
        "        vistos.update(boveda_juegos.partidas_de_juego(carpeta))\n",
        "        pass\n",
        [TESTIGO_PARTIDAS],
        ["test_el_catalogo_reconoce_la_partida_vacia_sin_cruzar_de_juego",
         "test_el_admin_ve_y_concede_una_partida_vacia"],
        "PARTIDA VACIA INVISIBLE",
    ),
    (
        "M40 — la pantalla de juegos deja de listar las partidas",
        ALTA,
        "    juegos = [replace(j, partidas=tuple(boveda_juegos.partidas_de_juego(j.ruta)))\n",
        "    juegos = [replace(j, partidas=())\n",
        [TESTIGO_PARTIDAS],
        ["test_la_pantalla_de_juegos_lista_las_partidas_de_cada_juego"],
        "PARTIDA VACIA INVISIBLE",
    ),
    (
        "M41 — cualquier entrada de `partidas/` (fichero, enlace, `_x`, `.x`) "
        "cuenta como partida",
        BOVEDA,
        "    return [p.name for p in _entradas(raiz, False) if es_carpeta_de_partida(p)]\n",
        "    return [p.name for p in _entradas(raiz, False)]\n",
        [TESTIGO_PARTIDAS],
        ["test_partidas_de_juego_cuenta_las_carpetas_vacias_y_nada_mas",
         "test_no_se_concede_una_partida_que_no_es_carpeta"],
        "PARTIDA VACIA INVISIBLE",
    ),
]


def main() -> int:
    if not _arbol_limpio_tracked():
        print("ABORTA: el árbol tracked no está limpio. Commitea antes de "
              "calibrar — el checkout del arnés borra lo no commiteado.")
        return 2

    # Control nulo: cada GRUPO de testigos en su propio pytest (el del motor no
    # puede compartir proceso con los del visor).
    grupos = sorted({tuple(m[4]) for m in MUTACIONES})
    for grupo in grupos:
        rc, salida = _correr(list(grupo))
        if rc != 0:
            print(f"ABORTA: los testigos {list(grupo)} no están verdes en la base "
                  f"(PYTEST_RC={rc})")
            print(salida[-3000:])
            return 2
    print(f"BASE: testigos verdes en {len(grupos)} grupos\n")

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
