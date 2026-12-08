#!/usr/bin/env python3
"""Calibracion de `check_suite_inventory.py`: tiene que PONERSE ROJO.

Regla del operador: «Una afirmacion no constituye evidencia porque exista un
test verde. La evidencia aparece cuando: sabes que comportamiento afirma;
calibras el mecanismo que lo mide; introduces una violacion; el sistema se pone
rojo; reviertes; vuelve a verde.»

Este arnes NO simula. Escribe los ficheros de verdad —incluidos los tres que el
revisor adversarial del ejercicio RC 1 silencio uno por uno—, ejecuta el gate,
lee el codigo de retorno y restaura. La reversion se verifica por HASH SHA-256
de cada fichero tocado, no por la presencia de una cadena: comprobar que «ya no
esta el `pytestmark`» no demuestra que el fichero haya vuelto a ser el mismo.

    ┌───────────────────────────────────────────────────────────────────────┐
    │  AVISO: ESTE SCRIPT MUTA FICHEROS REALES DEL ARBOL, EN EL SITIO.      │
    │  Borra ficheros de test durante unos segundos por caso. Cualquier     │
    │  otra cosa que lea el repositorio a la vez vera esa mutacion y dara   │
    │  un resultado FALSO. Toma un CERROJO y se niega a arrancar si ya hay  │
    │  otra copia corriendo. Restaura SIEMPRE en `finally`.                 │
    └───────────────────────────────────────────────────────────────────────┘

DOS FAMILIAS DE CASOS
=====================
1. CONTROLES NEGATIVOS. Cada ataque demostrado vivo en el ejercicio RC, mas los
   que el operador exigio: silenciar cada uno de los tres ficheros, borrarlos,
   una caida anormal del recuento, y una dependencia ausente (`jsonschema`,
   `PyYAML`). Todos tienen que salir ROJOS.

   La dependencia ausente NO se finge con una bandera: se bloquea de verdad el
   import mediante un `sitecustomize.py` en `PYTHONPATH` que instala un
   `MetaPathFinder` que rechaza ese modulo. El gate y el pytest que el gate
   lanza lo heredan, asi que el modulo desaparece de la coleccion exactamente
   igual que si no estuviera instalado. Ver `_entorno_sin(paquete)`.

2. ABLACION. Para cada control (A, B, C, D, E) se aplica la mutacion que ese
   control caza y se ejecuta el gate CON ESE CONTROL DESACTIVADO
   (`S9K_INVENTARIO_ABLACION`). El resultado tiene que volverse VERDE. Si sale
   rojo igual, el control no es el que estaba sujetando ese caso; si TODOS los
   casos siguen rojos sin el, el control sobra. Un control que puede
   desaparecer sin que ningun resultado empeore no cuenta como defensa.

Uso:  python3 .github/scripts/calibra_suite_inventory.py
Sale 0 si TODOS los casos dan el veredicto esperado.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arnes_comun  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
GATE = REPO / ".github" / "scripts" / "check_suite_inventory.py"
BASE = REPO / ".github" / "suite-inventario.json"

# Los TRES ficheros del ejercicio RC 1, textualmente. No se eligen por bonitos:
# son los que el revisor adversarial silencio uno por uno viendo CI en verde.
PARCIALIDAD = REPO / "viewer" / "tests" / "test_parcialidad_declarada.py"
IDENTIDAD = REPO / "viewer" / "tests" / "test_identidad_durable.py"
CHASIS = REPO / "viewer" / "tests" / "test_chassis_mount_contract.py"
TRES_DEL_RC = (PARCIALIDAD, IDENTIDAD, CHASIS)

# Una suite DELEGADA: sus pruebas solo corren en el job que instala Chromium, y
# ese job las ejecuta por DIRECTORIO. Un fichero menos ahi no baja ningun
# recuento que nadie vigile, asi que su trinquete es de PRESENCIA (C-bis).
NAVEGADOR = REPO / "viewer" / "tests" / "browser" / "test_browser_navigation.py"

# Cualquier fichero que una mutacion pueda tocar. Se salvan enteros y se
# restauran verificando el SHA-256.
AUTHZ_NEO4J = REPO / "viewer" / "tests" / "test_neo4j_integration_authz.py"
# Un modulo del inventario que NO es critico. Hace falta para aislar la ablacion
# de C: ahora que G tiene bandera propia, borrar un modulo CRITICO con C
# ablacionado seguiria saliendo rojo por G, y el caso no demostraria nada.
NO_CRITICO = REPO / "viewer" / "tests" / "test_auth_core.py"
# El `conftest.py` del visor: alcanza a TODOS los modulos de su directorio hacia
# abajo, asi que es desde donde se marca una suite sin tocar su fichero.
CONFTEST_VISOR = REPO / "viewer" / "tests" / "conftest.py"
# El unico fichero con excepcion nominal a A6 (`EXENTOS_DE_A6` en el gate). Se
# muta para demostrar que la excepcion ampara `skip` y nada mas.
CONFTEST_EXENTO = REPO / "tests" / "rc_navegador" / "conftest.py"
# La criticidad NO viene de una sola fuente: `criticos_por_calibrador()` la
# deriva por AST de las constantes de modulo de cada calibrador, y
# `criticos_por_marcador()` del `pytestmark`. Medido sobre HEAD: de los 21
# criticos, 20 lo son SOLO por calibrador y `test_parcialidad_declarada.py` lo
# es por AMBAS vias desde que #196 anadio `SUITE_PARCIALIDAD` a este fichero.
# Por eso una mutacion que solo borre el `pytestmark` ya no retira nada.
CALIBRADOR_IDENTIDAD = REPO / "artifacts" / "identidad-durable" / "calibrar.py"
TOCABLES = TRES_DEL_RC + (
    NAVEGADOR,
    NO_CRITICO,
    AUTHZ_NEO4J,
    CONFTEST_VISOR,
    CONFTEST_EXENTO,
    CALIBRADOR_IDENTIDAD,
    REPO / ".github" / "workflows" / "ci.yml",
    REPO / ".github" / "suite-bajas.txt",
)

VERDE, ROJO = "VERDE", "ROJO"

CERROJO = (REPO / ".git" / "s9k-calibra-inventario.lock") if (REPO / ".git").is_dir() \
    else Path(tempfile.gettempdir()) / "s9k-calibra-inventario.lock"

SILENCIADOR = (
    "\nimport pytest as _pytest_silenciador  # INYECTADO POR LA CALIBRACION\n"
    "pytestmark = _pytest_silenciador.mark.skip(reason='calibracion')\n"
)


def toma_cerrojo():
    fh = open(CERROJO, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise SystemExit(
            f"ERROR: ya hay otra calibracion corriendo ({CERROJO}). Este script "
            f"MUTA y BORRA ficheros de test en el sitio; dos a la vez se pisan y "
            f"producen rojos falsos."
        )
    return fh


def sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


# --------------------------------------------------------------------------
# Bloqueo REAL de un paquete (no una bandera que finja su ausencia)
# --------------------------------------------------------------------------

def _entorno_sin(paquete: str) -> tuple[dict, str]:
    """Entorno en el que `paquete` NO se puede importar, de verdad.

    Un `sitecustomize.py` en `PYTHONPATH` instala un `MetaPathFinder` que
    rechaza ese nombre. Lo heredan el gate Y el `pytest` que el gate lanza como
    subproceso, asi que los modulos con `importorskip(paquete)` desaparecen de
    la coleccion igual que si el paquete no estuviera instalado. Es el mismo
    efecto que midio el revisor adversarial desinstalando PyYAML, sin tocar el
    entorno de la maquina.
    """
    tmp = Path(tempfile.mkdtemp(prefix=f"sin-{paquete}-"))
    (tmp / "sitecustomize.py").write_text(
        "import sys\n"
        f"_BLOQUEADO = {paquete!r}\n"
        "class _Veto:\n"
        "    def find_module(self, nombre, ruta=None):\n"
        "        return None\n"
        "    def find_spec(self, nombre, ruta=None, destino=None):\n"
        "        if nombre == _BLOQUEADO or nombre.startswith(_BLOQUEADO + '.'):\n"
        "            raise ModuleNotFoundError(f'bloqueado por la calibracion: {nombre}')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _Veto())\n"
        "for _n in [m for m in sys.modules if m == _BLOQUEADO or m.startswith(_BLOQUEADO + '.')]:\n"
        "    del sys.modules[_n]\n",
        encoding="utf-8")
    entorno = dict(os.environ)
    previo = entorno.get("PYTHONPATH", "")
    entorno["PYTHONPATH"] = f"{tmp}{os.pathsep}{previo}" if previo else str(tmp)
    return entorno, str(tmp)


def ejecuta_gate(entorno: dict | None = None,
                 ablacion: str = "") -> tuple[int, str]:
    """El gate, con la ablacion puesta IMPORTANDOLO en un proceso nuevo.

    Ya no se exporta `S9K_INVENTARIO_ABLACION` ni ninguna otra variable: los
    gates dejaron de leer el desarme del entorno cuando se demostro que la
    concesion por ASCENDENCIA era falsificable con `exec -a`. Ver
    `arnes_comun.py`.
    """
    ent = dict(entorno or os.environ)
    ent["PYTHONDONTWRITEBYTECODE"] = "1"
    return arnes_comun.ejecuta_gate(
        "check_suite_inventory", ["--base-fichero", str(BASE)],
        ablacion=ablacion, entorno=ent, timeout=2400)


# --------------------------------------------------------------------------
# Mutaciones
# --------------------------------------------------------------------------

def m_silencia(ruta: Path):
    def mutacion():
        ruta.write_text(ruta.read_text(encoding="utf-8") + SILENCIADOR, encoding="utf-8")
    return mutacion


def m_borra(ruta: Path):
    def mutacion():
        ruta.unlink()
    return mutacion


def m_skipif_disfrazado():
    """`skipif(True, ...)`: tiene forma de condicional y es un apagado total."""
    PARCIALIDAD.write_text(
        PARCIALIDAD.read_text(encoding="utf-8")
        + "\nimport pytest as _p_cal  # INYECTADO POR LA CALIBRACION\n"
          "pytestmark = _p_cal.mark.skipif(True, reason='calibracion')\n",
        encoding="utf-8")


def m_skipif_condicional():
    """`skipif` sobre una condicion inventada: A1 no lo ve, A2 (trinquete) si."""
    PARCIALIDAD.write_text(
        PARCIALIDAD.read_text(encoding="utf-8")
        + "\nimport os as _os_cal, pytest as _p_cal  # INYECTADO POR LA CALIBRACION\n"
          "pytestmark = _p_cal.mark.skipif(\n"
          "    not _os_cal.environ.get('S9K_UNA_CONDICION_INVENTADA'),\n"
          "    reason='calibracion')\n",
        encoding="utf-8")


def m_caida_de_recuento():
    """Se vacian los tests de un modulo sin borrarlo: el recuento cae.

    No se toca ningun otro modulo, a proposito: asi se demuestra que el
    trinquete es POR MODULO y que anadir tests en otro sitio no lo compensa,
    que es la objecion del operador a un simple minimo N por job.
    """
    lineas = CHASIS.read_text(encoding="utf-8").splitlines(keepends=True)
    salida, saltando = [], False
    quitados = 0
    for linea in lineas:
        if linea.startswith("def test_"):
            if quitados < 5:
                saltando, quitados = True, quitados + 1
                continue
            saltando = False
        elif saltando and (linea.startswith(("def ", "class ", "@")) or
                           (linea.strip() and not linea[0].isspace())):
            saltando = False
        if not saltando:
            salida.append(linea)
    if quitados == 0:
        raise SystemExit("MUTACION IMPOSIBLE: no se encontraron `def test_` en el chasis")
    CHASIS.write_text("".join(salida), encoding="utf-8")


# Ficheros que la calibracion CREA. Se borran en `finally` pasen las cosas
# como pasen: un fichero de calibracion olvidado en `viewer/tests` seria
# basura ejecutandose en CI.
NUEVO_ROTO = REPO / "viewer" / "tests" / "test_calibracion_modulo_que_no_colecciona.py"
NUEVO_SIN_DECLARAR = REPO / "viewer" / "tests" / "test_calibracion_dependencia_no_declarada.py"
# SUP-9 (E3): un directorio de arranque. `sitecustomize.py` lo importa CPython
# por el mero hecho de estar en el path, y ahi dentro cabe el apagado entero
# sin que `ci.yml` mencione ninguna variable prohibida.
DIR_ARRANQUE = REPO / "ci-tools"
ARRANQUE = DIR_ARRANQUE / "sitecustomize.py"

CREADOS = (NUEVO_ROTO, NUEVO_SIN_DECLARAR, ARRANQUE)


def limpia_creados() -> None:
    """Los ficheros que las mutaciones CREAN no se restauran: se borran.

    El directorio de arranque se borra tambien cuando queda vacio: dejarlo
    puesto haria que el caso siguiente arrancara sobre un arbol contaminado, y
    ninguna medida vale sobre un arbol contaminado.
    """
    for f in CREADOS:
        f.unlink(missing_ok=True)
    if DIR_ARRANQUE.is_dir() and not any(DIR_ARRANQUE.iterdir()):
        DIR_ARRANQUE.rmdir()


def m_modulo_no_recolecta():
    """Modulo NUEVO que define tests y no llega a coleccionarse.

    Aisla el control B: como no estaba en la base, C y D no lo miran; no
    silencia nada, asi que A no lo ve; y no usa `importorskip`, asi que E
    tampoco. Si al quitar B esto sale VERDE, B es el unico que lo sujetaba.
    """
    NUEVO_ROTO.write_text(
        "# Creado por calibra_suite_inventory.py; se borra al terminar.\n"
        "raise ImportError('la coleccion de este modulo falla a proposito')\n"
        "\n"
        "def test_que_nunca_se_recolecta():\n"
        "    assert True\n", encoding="utf-8")


def m_dependencia_no_declarada():
    """Modulo NUEVO con `importorskip` de un paquete instalado y NO declarado.

    Aisla el control E (mitad DECLARACION): el paquete importa, asi que el
    modulo SI se recolecta y B no lo ve; no silencia nada (A); es nuevo, asi
    que C y D no lo miran. Lo unico que puede ponerse rojo aqui es E.
    """
    NUEVO_SIN_DECLARAR.write_text(
        "# Creado por calibra_suite_inventory.py; se borra al terminar.\n"
        "import pytest\n"
        # `certifi` esta instalado (llega con `requests`/`httpx`) y NO figura en
        # `viewer/requirements.txt`, que es lo unico que instalan `test-viewer` y
        # `route-map-gate`. Es el caso real: hoy importa, y el dia que deje de
        # llegar por transitividad estas pruebas se vuelven skips verdes.
        "certifi = pytest.importorskip('certifi')\n"
        "\n"
        "def test_usa_una_dependencia_no_declarada():\n"
        "    assert certifi is not None\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# LOS CINCO SUPERVIVIENTES del dictamen NO CONFORME. Cada uno salio VERDE con 0
# errores contra la version anterior del gate. Si alguno vuelve a salir verde,
# esta calibracion falla y se entera todo el mundo.
# ---------------------------------------------------------------------------

CI = REPO / ".github" / "workflows" / "ci.yml"
BAJAS = REPO / ".github" / "suite-bajas.txt"


def m_s1_apagar_test_a_test() -> None:
    """S1: decorar CADA test de la suite critica con `@pytest.mark.skip`.

    El ataque original en otra sintaxis. La coleccion NO cambia (un test con
    `skip` se sigue recolectando), asi que ni A a nivel de modulo ni el
    trinquete de recuento lo veian. Baseline 22 passed -> 0 ejecutados.
    """
    lineas = PARCIALIDAD.read_text(encoding="utf-8").splitlines(keepends=True)
    salida, tocados = [], 0
    for linea in lineas:
        if linea.startswith("def test_") or linea.startswith("class Test"):
            salida.append("@pytest.mark.skip(reason='calibracion S1')\n")
            tocados += 1
        salida.append(linea)
    if tocados == 0:
        raise SystemExit("MUTACION IMPOSIBLE (S1): no hay tests de primer nivel")
    PARCIALIDAD.write_text("".join(salida), encoding="utf-8")


def m_s2_ignore_en_ci() -> None:
    """S2: `--ignore=` de la suite critica en TODAS las invocaciones reales."""
    texto = CI.read_text(encoding="utf-8")
    nuevo_texto = texto.replace(
        "python -m pytest ",
        "python -m pytest --ignore=viewer/tests/test_parcialidad_declarada.py ")
    if nuevo_texto == texto:
        raise SystemExit("MUTACION IMPOSIBLE (S2): no se encontro invocacion")
    CI.write_text(nuevo_texto, encoding="utf-8")


def m_s3_k_en_ci() -> None:
    """S3: `-k 'not parcialidad'` en todas las invocaciones reales."""
    texto = CI.read_text(encoding="utf-8")
    nuevo_texto = texto.replace("python -m pytest ",
                                "python -m pytest -k not_parcialidad ")
    if nuevo_texto == texto:
        raise SystemExit("MUTACION IMPOSIBLE (S3): no se encontro invocacion")
    CI.write_text(nuevo_texto, encoding="utf-8")


def _es_critico(rel: str) -> bool:
    """¿El gate considera CRITICO a `rel` con el arbol tal y como esta AHORA?

    Se mide llamando a las dos derivaciones del propio gate —la del calibrador y
    la del marcador—, no reimplementandolas aqui: si manana aparece una tercera
    via, esta medida la ve y la unidad de control sigue siendo la misma.

    Va en un proceso aparte a proposito. El arnes no puede quedarse el gate
    importado: su estado de modulo (`ABLACION`, el registro de `xfail`) es
    justo lo que los casos manipulan.
    """
    codigo = (
        "import importlib.util, json, sys\n"
        f"spec = importlib.util.spec_from_file_location('g', {str(GATE)!r})\n"
        "g = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(g)\n"
        f"rel = {rel!r}\n"
        "criticos = set(g.criticos_por_calibrador()) | set(g.criticos_por_marcador({rel}))\n"
        "print(json.dumps(rel in criticos))\n"
    )
    proc = subprocess.run([sys.executable, "-c", codigo], cwd=REPO,
                          capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        raise SystemExit(
            f"MEDIDA IMPOSIBLE: no se pudo derivar la criticidad de `{rel}`:\n"
            f"{proc.stderr[-2000:]}")
    return json.loads(proc.stdout.strip())


def _retira_criticidad_en_silencio() -> None:
    """Retira DE VERDAD la criticidad de la suite, por TODAS sus vias, sin declararla.

    LA UNIDAD DE CONTROL ES LA PROPIEDAD, NO LA CIFRA. La version anterior de
    esto borraba `pytestmark = pytest.mark.critico` y el titulo del caso decia
    «criticos 20 -> 19». Al integrar `main` eso dejo de morder, y NO porque el
    trinquete G se hubiera debilitado: #196 (`e93c7b5`) anadio
    `SUITE_PARCIALIDAD = "viewer/tests/test_parcialidad_declarada.py"` a
    `artifacts/identidad-durable/calibrar.py`, con lo que la suite paso a ser
    critica TAMBIEN por calibrador. Quitarle el marcador ya no la sacaba del
    conjunto de criticos, asi que el caso no violaba la propiedad que dice
    vigilar y el verde del gate era CORRECTO. Un caso de calibracion atado a una
    cifra literal caduca; atado a la propiedad, no.

    Por eso esto no supone el efecto: lo MIDE antes y despues, y se niega a
    seguir si la mutacion no ha retirado la criticidad de verdad. Si un dia
    aparece otra via de derivacion, este caso se pondra a gritar «MUTACION
    IMPOSIBLE» en vez de pasar en verde fingiendo que sujeta algo.
    """
    rel = PARCIALIDAD.resolve().relative_to(REPO).as_posix()
    if not _es_critico(rel):
        raise SystemExit(
            f"MUTACION IMPOSIBLE (S4): `{rel}` NO es critico antes de mutar, "
            f"asi que no hay criticidad que retirar y el caso no mide nada.")

    texto = PARCIALIDAD.read_text(encoding="utf-8")
    ancla = "pytestmark = pytest.mark.critico"
    if ancla not in texto:
        raise SystemExit("MUTACION IMPOSIBLE (S4): no esta el marcador critico")
    PARCIALIDAD.write_text(
        texto.replace(ancla, "# marcador retirado por la calibracion"),
        encoding="utf-8")

    # Y la otra via: la constante de modulo del calibrador. Se retira por su
    # NOMBRE, no por la ruta, para que renombrar el fichero de test no deje esto
    # silenciosamente sin efecto.
    cal = CALIBRADOR_IDENTIDAD.read_text(encoding="utf-8")
    ancla_cal = f'SUITE_PARCIALIDAD = "{rel}"'
    if ancla_cal not in cal:
        raise SystemExit(
            f"MUTACION IMPOSIBLE (S4): no esta `{ancla_cal}` en "
            f"{CALIBRADOR_IDENTIDAD.relative_to(REPO)}")
    CALIBRADOR_IDENTIDAD.write_text(
        cal.replace(ancla_cal,
                    "SUITE_PARCIALIDAD_RETIRADA_POR_LA_CALIBRACION = None"),
        encoding="utf-8")

    if _es_critico(rel):
        raise SystemExit(
            f"MUTACION IMPOSIBLE (S4): tras retirar el marcador Y la constante "
            f"del calibrador, `{rel}` SIGUE siendo critico. Hay una tercera via "
            f"de derivacion que esta mutacion no cubre: el caso no violaria la "
            f"propiedad y su veredicto no significaria nada.")


def m_s4_descritificar_en_silencio() -> None:
    """S4: el conjunto de CRITICOS encoge sin que nadie lo declare, y nada avisa."""
    _retira_criticidad_en_silencio()


def m_s5_baja_de_critica_borrando() -> None:
    """S5a: quitar criticidad + declarar baja + borrar el fichero, en UN commit."""
    _retira_criticidad_en_silencio()
    BAJAS.write_text(
        BAJAS.read_text(encoding="utf-8")
        + "\nviewer/tests/test_parcialidad_declarada.py\n", encoding="utf-8")
    PARCIALIDAD.unlink()


def m_s5_baja_de_critica_vaciando() -> None:
    """S5b: la misma jugada vaciando el fichero en vez de borrarlo."""
    _retira_criticidad_en_silencio()
    BAJAS.write_text(
        BAJAS.read_text(encoding="utf-8")
        + "\nviewer/tests/test_parcialidad_declarada.py\n", encoding="utf-8")
    PARCIALIDAD.write_text("# vaciado por la calibracion\n", encoding="utf-8")


def m_condicion_reescrita() -> None:
    """Menor: reescribir la condicion de un `skipif` ya indultado.

    A2 hace trinquete sobre la PERTENENCIA al conjunto de silenciados, no sobre
    la condicion, asi que sin el control nuevo el modulo quedaba apagado por una
    variable que nadie define y no salia del conjunto.
    """
    ruta = REPO / "viewer" / "tests" / "test_neo4j_integration_authz.py"
    texto = ruta.read_text(encoding="utf-8")
    ancla = "    not URI or not PASSWORD,"
    if ancla not in texto:
        raise SystemExit("MUTACION IMPOSIBLE: no esta la condicion del skipif")
    ruta.write_text(
        texto.replace(ancla, "    not os.environ.get('S9K_JAMAS_DEFINIDA'),"),
        encoding="utf-8")


ADDOPTS = '"--ignore=viewer/tests/test_parcialidad_declarada.py"'


def m_xfail_de_modulo() -> None:
    """X1: `pytestmark = pytest.mark.xfail` en la suite critica.

    EL SUPERVIVIENTE DEL CUARTO DICTAMEN. Diferencial con un defecto inyectado
    de verdad en esta misma suite:

        el defecto SIN xfail  -> 1 failed, 21 passed    EXIT=1  (CI ROJO)
        el MISMO CON xfail    -> 1 xfailed, 21 xpassed  EXIT=0  (CI VERDE)

    Y las DOS capas salian verdes: el reconocedor porque `silenciado()` solo
    modelaba `skip`/`skipif`, y la capa de ejecucion real porque el informe
    JUnit trae las 22 `<testcase>` con `xfail` puesto, asi que `reportadas != 0`.
    Una suite critica que ya no puede fallar con todos los instrumentos en
    verde. `xfail` es PEOR que `skip`: `skip` dice que no se ejecuta; `xfail`
    finge ejecucion y ademas se traga el fallo.
    """
    PARCIALIDAD.write_text(
        PARCIALIDAD.read_text(encoding="utf-8")
        + "\nimport pytest as _pytest_xfail  # INYECTADO POR LA CALIBRACION\n"
          "pytestmark = _pytest_xfail.mark.xfail(reason='infra inestable')\n",
        encoding="utf-8")


def m_xfail_por_decorador() -> None:
    """X2: el mismo apagado test a test, que es como se escribe en la vida real.

    `xfail(reason="infra inestable")` sobre las pruebas que molestan un viernes.
    Ancla distinta de X1 —decoradores, no `pytestmark`— y control distinto
    (`apagados_por_decorador`, no `silenciado`), asi que su rojo es suyo.
    """
    lineas = IDENTIDAD.read_text(encoding="utf-8").splitlines(keepends=True)
    salida, tocados = [], 0
    for linea in lineas:
        if linea.startswith("def test_") or linea.startswith("class Test"):
            salida.append("@pytest.mark.xfail(reason='infra inestable')\n")
            tocados += 1
        salida.append(linea)
    if tocados == 0:
        raise SystemExit("MUTACION IMPOSIBLE (X2): no hay tests de primer nivel")
    IDENTIDAD.write_text("".join(salida), encoding="utf-8")


def m_g1_tee_a_github_env() -> None:
    """G1-bis: escribir en `$GITHUB_ENV` por TUBERIA en vez de por redireccion.

    La lista blanca anterior solo se activaba con `>>`, asi que `tee -a` la
    esquivaba entera. Ancla propia: un paso NUEVO antes del del visor.
    """
    _sustituye_en_ci(
        ANCLA_PASO_VIEWER,
        "      - name: Preparar entorno por tuberia\n        run: |\n"
        f"          printf 'PYTEST_ADD%s\\n' 'OPTS={ADDOPTS}' | tee -a \"$GITHUB_ENV\"\n\n"
        + ANCLA_PASO_VIEWER,
        "G1-tee")


def m_g1_nombre_por_variables() -> None:
    """G1-ter: el nombre armado con DOS variables de shell, sin comillas ni `%s`.

    Ninguna normalizacion de texto puede resolverlo, asi que lo que se prohibe
    es la FORMA. Ancla propia: usa `export`, no `$GITHUB_ENV`, para no apoyarse
    en el rojo de la lista blanca.
    """
    _sustituye_en_ci(
        ANCLA_INVOCACION,
        "          A=PYTEST_ADD; B=OPTS\n"
        f"          export ${{A}}${{B}}={ADDOPTS}\n" + ANCLA_INVOCACION,
        "G1-variables")


def m_prosa_con_invocacion_falsa() -> None:
    """CONTROL POSITIVO: la PROSA no puede mover el censo de invocaciones.

    `derivar_invocaciones()` no saltaba las lineas `#`, asi que un comentario
    que contuviera un token de ruta producia una invocacion FANTASMA y de ahi
    salia una raiz del inventario. Comprobado reescribiendo solo la prosa:
    `raices` cambiaba. Este caso mete un comentario que MENCIONA una invocacion
    con `--ignore` de la suite critica: tiene que salir VERDE, porque un
    comentario no ejecuta nada. Si saliera rojo, el gate estaria leyendo prosa.
    """
    _sustituye_en_ci(
        ANCLA_INVOCACION,
        "          # ejemplo de lo PROHIBIDO, en prosa: python -m pytest "
        f"viewer/tests/ --ignore={{}} tests\n".format(
            "viewer/tests/test_parcialidad_declarada.py")
        + ANCLA_INVOCACION,
        "PROSA")


def _decora_con_xfail_condicional(ruta) -> None:
    """`xfail` con una condicion CIERTA SIEMPRE e indecidible en AST.

    `pytest.__version__ != ''` es la condicion mas tonta que se puede escribir y
    basta: no es una constante literal, asi que la exencion que `xfail` heredaba
    de `skipif` la dejaba pasar entera. `sys.platform == 'linux'` hace lo mismo
    en CI. Por eso la exencion se quito, no se afino.
    """
    lineas = ruta.read_text(encoding="utf-8").splitlines(keepends=True)
    salida, tocados = [], 0
    for linea in lineas:
        if linea.startswith("def test_") or linea.startswith("class Test"):
            salida.append("@pytest.mark.xfail(pytest.__version__ != '', "
                          "reason='infra')\n")
            tocados += 1
        salida.append(linea)
    if tocados == 0:
        raise SystemExit(f"MUTACION IMPOSIBLE: {ruta.name} no tiene tests de "
                         f"primer nivel")
    ruta.write_text("".join(salida), encoding="utf-8")


def m_xfail_condicional_en_critico() -> None:
    """X3: `xfail` CONDICIONAL por decorador en una suite CRITICA.

    El superviviente S-A. Con la exencion puesta, el gate daba EXIT=0 y 0
    errores mientras la suite pasaba de `1 failed` a `1 xfailed, 22 xpassed`.
    Lo caza A5, que ya no exime por condicion.
    """
    _decora_con_xfail_condicional(CHASIS)


def m_xfail_condicional_no_critico() -> None:
    """X4: lo mismo en un modulo NO critico. Ancla y control distintos.

    Aqui A5 no aplica —no es critico— y el que muerde es el trinquete D2,
    porque `tests_en_pie` ya descuenta TODOS los `xfail`. Es la prueba de que
    la defensa se devolvio a un control que ya estaba calibrado en vez de
    escribir uno nuevo.
    """
    _decora_con_xfail_condicional(NO_CRITICO)


def m_conftest_inyecta_xfail() -> None:
    """X5: `xfail` inyectado desde `conftest.py`, sin tocar ningun test.

    El superviviente S-C, y el unico que ninguna inspeccion del modulo puede
    ver: la marca no esta en el fichero. Ancla propia —el `conftest`, no un
    test— y control propio (A6).
    """
    CONFTEST_VISOR.write_text(
        CONFTEST_VISOR.read_text(encoding="utf-8")
        + "\n\nimport pytest as _p_cal  # INYECTADO POR LA CALIBRACION\n"
          "def pytest_collection_modifyitems(config, items):\n"
          "    for _it in items:\n"
          "        _it.add_marker(_p_cal.mark.xfail(reason='infra inestable'))\n",
        encoding="utf-8")


# --- A6: la excepcion nominal y el salto imperativo --------------------------
# `tests/rc_navegador/conftest.py` marca con `skip` en ejecucion y tiene una
# excepcion NOMINAL en `EXENTOS_DE_A6`. El caso «estado correcto» ya es su
# control positivo: el arbol solo esta verde porque esa excepcion esta vigente.
# Estos casos sujetan lo demas: que caduque sola, que no ampare a nadie mas, y
# que el gate vea tambien el salto imperativo.
ANCLA_VISOR_EN_CI = "python -m pytest viewer/tests/ -v --tb=short --no-header"
_IMPORT_CAL_A6 = "\n\nimport pytest as _p_cal_a6  # INYECTADO POR LA CALIBRACION\n"


def _anade_al_conftest_del_visor(codigo: str) -> None:
    CONFTEST_VISOR.write_text(
        CONFTEST_VISOR.read_text(encoding="utf-8") + _IMPORT_CAL_A6 + codigo,
        encoding="utf-8")


def m_a6_excepcion_caduca_al_entrar_en_ci() -> None:
    """A6-EX1: un job de CI pasa a recorrer `tests/rc_navegador`.

    La excepcion vale SOLO mientras la CI no recorra ese directorio. En cuanto
    lo hace, el `conftest` exento marca pruebas de una suite que la CI ejecuta,
    que es exactamente lo que A6 prohibe: tiene que ponerse ROJO.
    """
    _sustituye_en_ci(
        ANCLA_VISOR_EN_CI,
        "python -m pytest viewer/tests/ tests/rc_navegador -v --tb=short --no-header",
        "A6-EX1")


#: Lo que el ROJO de A6-EX1 tiene que DECIR. Poner `tests/rc_navegador` en un
#: job rompe ademas la coleccion (ese `conftest` importa Playwright, que el job
#: no instala), asi que el gate entero sale rojo tambien por otras causas y un
#: `RC != 0` a secas no demuestra la caducidad. Se exige la frase de la causa.
TEXTO_DE_CADUCIDAD = "SU EXCEPCION NOMINAL YA NO VALE"
TEXTO_SOLO_SKIP = "SOLO AMPARA `skip`"


def mide_a6_aislado(forzar_vigencia: bool) -> tuple[int, str]:
    """SOLO el control A6 (`marca_inyectada_en_ejecucion`), en proceso nuevo.

    El gate entero no puede aislar la caducidad: con `tests/rc_navegador` en un
    job, la coleccion se rompe y ninguna ablacion lo devolveria a verde. Aqui
    se llama a la funcion del control sobre el arbol REAL y con las raices
    DERIVADAS de verdad del `ci.yml` (mutado o no), sin lanzar la coleccion.

    `forzar_vigencia` es la ablacion de este testigo: sustituye
    `exencion_de_a6_vigente` por una que siempre dice «vigente». Si con eso el
    rojo no desaparece, no era la vigencia lo que lo producia.
    """
    programa = "\n".join([
        "import importlib, sys",
        f"sys.path.insert(0, {str(arnes_comun.SCRIPTS)!r})",
        "m = importlib.import_module('check_suite_inventory')",
        f"forzar = {bool(forzar_vigencia)!r}",
        "if forzar:",
        "    m.exencion_de_a6_vigente = lambda rel: (True, '')",
        "    print('::warning::VIGENCIA FORZADA: la excepcion nominal se da "
        "por vigente sin mirar la CI. Solo es legitimo en la calibracion.')",
        "hallazgos = m.marca_inyectada_en_ejecucion()",
        "for fichero, motivo in hallazgos:",
        "    print(f'::error::A6 AISLADO: `{fichero}` {motivo}')",
        "print(f'A6 AISLADO: {len(hallazgos)} hallazgo(s)')",
        "sys.exit(1 if hallazgos else 0)",
    ])
    ent = dict(os.environ)
    ent["PYTHONDONTWRITEBYTECODE"] = "1"
    p = subprocess.run([sys.executable, "-c", programa], cwd=str(REPO),
                       capture_output=True, text=True, timeout=600, env=ent)
    return p.returncode, p.stdout + p.stderr


def m_a6_xfail_en_el_conftest_exento() -> None:
    """A6-EX3: un `add_marker(xfail)` en el PROPIO `conftest` exento.

    La excepcion se concedio para `skip` (pruebas que no corren y lo dicen). Un
    `xfail` es otra cosa: la prueba corre y ya no puede fallar. Si la excepcion
    lo amparase por estar en el mismo fichero, seria mas ancha que la decision.
    """
    CONFTEST_EXENTO.write_text(
        CONFTEST_EXENTO.read_text(encoding="utf-8") + _IMPORT_CAL_A6
        + "def _calibracion_a6_xfail(items):\n"
          "    for _it in items:\n"
          "        _it.add_marker(_p_cal_a6.mark.xfail(reason='infra inestable'))\n",
        encoding="utf-8")


def m_a6_mismo_patron_en_otro_conftest() -> None:
    """A6-EX2: las mismas lineas del `conftest` exento, en OTRO `conftest.py`.

    La excepcion es NOMINAL: ampara un fichero, no un patron. Si copiar esas
    lineas a `viewer/tests/conftest.py` saliera verde, la excepcion seria una
    puerta abierta para apagar pruebas en CI.
    """
    _anade_al_conftest_del_visor(
        "def pytest_collection_modifyitems(config, items):\n"
        "    for _it in items:\n"
        "        _it.add_marker(_p_cal_a6.mark.skip("
        "reason='BLOCKED[config]: capacidad no declarada'))\n")


def m_a6_salto_imperativo_en_hook() -> None:
    """A6-IMP1: `pytest.skip` imperativo en un hook, sin `add_marker`.

    El camino que A6 no veia: la misma decision (un fichero ajeno al test hace
    que la prueba no corra) sin una sola llamada a `add_marker`.
    """
    _anade_al_conftest_del_visor(
        "def pytest_runtest_setup(item):\n"
        "    _p_cal_a6.skip('PENDING[D1]: capacidad no declarada')\n")


def m_a6_salto_imperativo_en_autouse() -> None:
    """A6-IMP2: lo mismo desde un fixture `autouse`."""
    _anade_al_conftest_del_visor(
        "@_p_cal_a6.fixture(autouse=True)\n"
        "def _capacidad_calibracion_a6():\n"
        "    _p_cal_a6.skip('BLOCKED[config]: capacidad no declarada')\n")


def m_xfail_en_delegado() -> None:
    """X6: un `xfail` NUEVO en una suite DELEGADA (el arnes de navegador).

    EL HUECO QUE UN ROJO MIO EN CI DEJO AL DESCUBIERTO. Los delegados no entran
    en `en_pie`, asi que D2 no los descuenta, y no son criticos, asi que A5 no
    los alcanza. La ronda anterior afirmo que "los cubre el job que los ejecuta,
    que ya falla si ve `skipped`", y era FALSO: pytest imprime `xfailed`, no
    `skipped`.

    El primer intento de arreglo fue un `grep -qE '[0-9]+ (xfailed|xpassed)'` en
    ese job, y ENROJECIO CI: esa suite lleva 6 `xfail(strict=True)` que son un
    registro de DEFECTOS CONOCIDOS —la prueba que deberia pasar, ya escrita,
    para que al arreglar el defecto el XPASS se vuelva fallo y obligue a quitar
    la marca—. Un `grep` no distingue eso de un apagado nuevo. El trinquete X-T
    si, porque compara contra una base: los 6 se quedan, el septimo no.
    """
    lineas = NAVEGADOR.read_text(encoding="utf-8").splitlines(keepends=True)
    salida, tocados = [], 0
    for linea in lineas:
        if tocados == 0 and linea.startswith("def test_"):
            salida.append("@pytest.mark.xfail(reason='calibracion X6')\n")
            tocados += 1
        salida.append(linea)
    if tocados == 0:
        raise SystemExit("MUTACION IMPOSIBLE (X6): el arnes delegado no tiene "
                         "tests de primer nivel")
    NAVEGADOR.write_text("".join(salida), encoding="utf-8")


def m_descritificar_declarado() -> None:
    """Control POSITIVO: descritificar con la suite VIVA y declarandolo.

    Tiene que salir VERDE: retirar la criticidad es legitimo, y es el primero
    de los dos commits que exige retirar una suite critica. Si esto saliera
    rojo, el gate no dejaria ningun camino y acabaria desactivado.
    """
    _retira_criticidad_en_silencio()
    BAJAS.write_text(
        BAJAS.read_text(encoding="utf-8")
        + "\ndescritificar: viewer/tests/test_parcialidad_declarada.py\n",
        encoding="utf-8")


def m_descritificar_declarando_OTRA_suite() -> None:
    """FALSIFICACION del control positivo: la declaracion no vale por existir.

    Un control positivo que no puede ponerse rojo no es un control: solo dice
    que el gate no explota. Este caso hace EXACTAMENTE la misma retirada de
    criticidad que el positivo y cambia UNA sola cosa, la suite que la
    declaracion nombra. Si el gate diera verde igual, la conclusion seria que el
    verde del positivo lo produce la mera PRESENCIA de una linea en
    `suite-bajas.txt` y no su CONTENIDO, y entonces bastaria con declarar
    cualquier cosa para retirar cualquier critico. Tiene que salir ROJO.
    """
    _retira_criticidad_en_silencio()
    BAJAS.write_text(
        BAJAS.read_text(encoding="utf-8")
        + "\ndescritificar: viewer/tests/test_identidad_durable.py\n",
        encoding="utf-8")



# ---------------------------------------------------------------------------
# UN CASO POR SUPERFICIE (SUP-1..SUP-9), CADA UNO CON SU ANCLA PROPIA
# ---------------------------------------------------------------------------
# Exigencia textual del operador: «no confiaria unicamente en "quitar el `^` al
# regex" como demostracion suficiente. La calibracion debe cubrir, como minimo,
# cada sintaxis que realmente usa el repo». Asi que no hay un caso generico de
# "variable prohibida": hay uno por VIA REAL de introducirla, y cada mutacion
# usa un ancla distinta para que ninguna herede el rojo de otra.

# El ancla que el reconocedor viejo NO veia: en este repo TODA invocacion va
# envuelta en `out="$(...)"`, asi que el prefijo `VAR=valor comando` cae dentro
# de una sustitucion de comando y jamas iba tras `^`, `;`, `&&`, `||` ni
# `export `. Es E2, la grave: medido, recolectaba 0 de 22 tests con EXIT=0.
ANCLA_INVOCACION = ('          out="$(python -m pytest viewer/tests/ -v '
                    '--tb=short --no-header 2>&1)"')
# El job del visor se identifica por su IDENTIDAD ESTRUCTURAL (id + `name:`,
# que es el contexto requerido), resuelta con el parser YAML. El ancla
# anterior incluia el literal `runs-on: ubuntu-latest`, y al migrar el job a un
# runner self-hosted (MIGRACION-CI-S9K) SUP-2/SUP-4 murieron con
# `MUTACION IMPOSIBLE` sin que la propiedad calibrada (un `env:` de job que
# apaga la suite) dependiera del runner. Misma funcion que en
# `calibra_gate_integrity.py`.
JOB_VIEWER = ("test-viewer", "Viewer Tests")
ANCLA_PASO_VIEWER = ("      - name: Run viewer tests\n"
                     "        env:\n"
                     '          S9K_ALLOW_REAL_INGEST: ""\n')
ANCLA_SERVICIO = "          NEO4J_AUTH: neo4j/testtesttest\n"

# Un directorio de arranque: `sitecustomize.py` lo importa CPython por el mero
# hecho de estar en el path, y ahi dentro cabe el apagado entero sin que
# `ci.yml` mencione ninguna variable prohibida. Es E3, el truco del propio
# calibrador puesto del reves.


def _sustituye_en_ci(ancla: str, nuevo: str, etiqueta: str) -> None:
    texto = CI.read_text(encoding="utf-8")
    if ancla not in texto:
        raise SystemExit(f"MUTACION IMPOSIBLE ({etiqueta}): el ancla ya no esta "
                         f"en ci.yml. Un caso que no puede mutar no demuestra "
                         f"nada, y callarlo seria peor.")
    CI.write_text(texto.replace(ancla, nuevo, 1), encoding="utf-8")


def _inserta_clave_de_job(ruta: Path, job_id: str, nombre: str, clave: str) -> None:
    """Inserta `clave` (YAML de una o varias lineas escrito en la columna 0,
    p. ej. `if: false`) a NIVEL DE JOB en `job_id`/`nombre`.

    - El job se localiza con `yaml.compose` (nodos del parser con su posicion
      real), no con `replace`, primera aparicion, numero de linea fijo,
      indentacion supuesta ni grep.
    - UNICIDAD: tiene que existir EXACTAMENTE un job con ese id y ese `name:`, y
      ningun otro job puede compartir el id o el `name:`. Cero -> el caso no
      puede mutar (`MUTACION IMPOSIBLE`, calibracion ROJA). Mas de uno o una
      coincidencia parcial -> `DETECTOR ROTO` (ROJA): no se sabe que se mide.
    - La clave se escribe justo despues de `name:`, con la columna que el
      parser da para las claves de ese job: queda dentro del mapeo del job.
      Despues se re-parsea y se exige que cada clave este EN ESE job con ese
      valor; si no, `DETECTOR ROTO` (la mutacion se habria desconectado).
    """
    import yaml

    texto = ruta.read_text(encoding="utf-8")
    raiz = yaml.compose(texto)
    if not isinstance(raiz, yaml.MappingNode):
        raise SystemExit(f"DETECTOR ROTO: {ruta.name} no es un mapeo YAML")
    jobs = [v for k, v in raiz.value if k.value == "jobs"]
    if len(jobs) != 1 or not isinstance(jobs[0], yaml.MappingNode):
        raise SystemExit(f"DETECTOR ROTO: {ruta.name} tiene {len(jobs)} bloques `jobs`")

    def nombre_de(nodo):
        if not isinstance(nodo, yaml.MappingNode):
            return None
        valores = [v.value for k, v in nodo.value if k.value == "name"]
        return valores[0] if len(valores) == 1 else None

    exactos, parciales = [], []
    for k, v in jobs[0].value:
        coincide_id, coincide_nombre = k.value == job_id, nombre_de(v) == nombre
        if coincide_id and coincide_nombre:
            exactos.append((k, v))
        elif coincide_id or coincide_nombre:
            parciales.append(k.value)
    if not exactos and not parciales:
        raise SystemExit(f"MUTACION IMPOSIBLE: no hay ningun job `{job_id}` con "
                         f"name `{nombre}` en {ruta.name}")
    if len(exactos) != 1 or parciales:
        raise SystemExit(f"DETECTOR ROTO: job `{job_id}`/`{nombre}`: {len(exactos)} "
                         f"coincidencias exactas y parciales {parciales} en "
                         f"{ruta.name}; se exige exactamente una")
    _, mapeo = exactos[0]
    claves_nombre = [(k, v) for k, v in mapeo.value if k.value == "name"]
    k_nombre, v_nombre = claves_nombre[0]
    columna = k_nombre.start_mark.column
    tras = v_nombre.end_mark.line + 1   # primera linea despues del valor de `name:`
    lineas = texto.splitlines(keepends=True)
    lineas[tras:tras] = [" " * columna + l + "\n" for l in clave.splitlines()]
    nuevo = "".join(lineas)

    # Comprobacion de que la mutacion ESTA donde se dice: si no, el caso podria
    # salir ROJO por otra razon (o VERDE) sin haber tocado el job.
    datos = yaml.safe_load(nuevo)
    job = (datos.get("jobs") or {}).get(job_id) or {}
    for nombre_clave, esperado in yaml.safe_load(clave).items():
        obtenido = job.get(nombre_clave, "<ausente>")
        if obtenido != esperado:
            raise SystemExit(f"DETECTOR ROTO: tras insertar `{nombre_clave}` el job "
                             f"`{job_id}` tiene {obtenido!r} en vez de {esperado!r}")
    ruta.write_text(nuevo, encoding="utf-8")


def m_sup1_env_workflow() -> None:
    """SUP-1: `env:` a nivel de WORKFLOW: afecta a TODOS los jobs de una vez."""
    texto = CI.read_text(encoding="utf-8")
    if "\njobs:\n" not in texto:
        raise SystemExit("MUTACION IMPOSIBLE (SUP-1): no se encuentra `jobs:`")
    CI.write_text(texto.replace(
        "\njobs:\n", f"\nenv:\n  PYTEST_ADDOPTS: {ADDOPTS}\n\njobs:\n", 1),
        encoding="utf-8")


def m_sup2_env_job() -> None:
    """SUP-2: `env:` del JOB que ejecuta la suite del visor."""
    _inserta_clave_de_job(CI, *JOB_VIEWER, f"env:\n  PYTEST_ADDOPTS: {ADDOPTS}")


def m_sup3_env_paso() -> None:
    """SUP-3: `env:` del PASO que ejecuta la suite."""
    _sustituye_en_ci(
        ANCLA_PASO_VIEWER,
        ANCLA_PASO_VIEWER + f"          PYTEST_ADDOPTS: {ADDOPTS}\n",
        "SUP-3")


def m_sup4_env_container() -> None:
    """SUP-4: `container.env` del job. GitHub lo inyecta en todos sus pasos."""
    _inserta_clave_de_job(CI, *JOB_VIEWER,
                          "container:\n  image: python:3.13\n"
                          f"  env:\n    PYTEST_ADDOPTS: {ADDOPTS}")


def m_sup5_env_servicio() -> None:
    """SUP-5: `services.<id>.env` de un job. Superficie propia de YAML."""
    _sustituye_en_ci(
        ANCLA_SERVICIO,
        ANCLA_SERVICIO + f"          PYTEST_ADDOPTS: {ADDOPTS}\n",
        "SUP-5")


def m_sup6a_prefijo_en_sustitucion() -> None:
    """SUP-6a (E2, la grave): `VAR=valor comando` DENTRO de `out="$(...)"`.

    El comentario del reconocedor viejo decia cubrir el prefijo `VAR=... pytest`
    y no lo cubria: su ancla estaba escrita contra un repo donde la invocacion
    empieza la linea. Aqui NUNCA lo hace.
    """
    _sustituye_en_ci(
        ANCLA_INVOCACION,
        ANCLA_INVOCACION.replace('$(python', f'$(PYTEST_ADDOPTS={ADDOPTS} python'),
        "SUP-6a")


def m_sup6b_export_en_run() -> None:
    """SUP-6b: `export PYTEST_ADDOPTS=` en el mismo `run:` (N12 original)."""
    _sustituye_en_ci(
        ANCLA_INVOCACION,
        f"          export PYTEST_ADDOPTS={ADDOPTS}\n" + ANCLA_INVOCACION,
        "SUP-6b")


def m_sup6c_env_comando() -> None:
    """SUP-6c: `env VAR=valor comando`, la forma que no usa el shell builtin."""
    _sustituye_en_ci(
        ANCLA_INVOCACION,
        ANCLA_INVOCACION.replace(
            '$(python', f'$(env PYTEST_ADDOPTS={ADDOPTS} python'),
        "SUP-6c")


def m_sup7_github_env() -> None:
    """SUP-7 (E1): `echo "VAR=..." >> "$GITHUB_ENV"` en un paso ANTERIOR.

    Es el mecanismo DOCUMENTADO de GitHub para pasar entorno entre pasos: el
    paso siguiente lo hereda. No es un truco, y por eso tiene que enrojecer.
    """
    _sustituye_en_ci(
        ANCLA_PASO_VIEWER,
        "      - name: Preparar entorno\n        run: |\n"
        f'          echo "PYTEST_ADDOPTS={ADDOPTS}" >> "$GITHUB_ENV"\n\n'
        + ANCLA_PASO_VIEWER,
        "SUP-7")


def m_sup8_nombre_construido() -> None:
    """SUP-8: el NOMBRE se construye, asi que ningun control de nombres lo ve.

    Se prohibe la FORMA. Si esto saliera verde, SUP-6 y SUP-7 serian teatro:
    bastaria una variable de shell para no escribir nunca el nombre prohibido.
    """
    _sustituye_en_ci(
        ANCLA_PASO_VIEWER,
        "      - name: Preparar entorno\n        run: |\n"
        "          N=PYTEST_ADDOPTS\n"
        f'          echo "$N={ADDOPTS}" >> "$GITHUB_ENV"\n\n'
        + ANCLA_PASO_VIEWER,
        "SUP-8")


def m_sup9_sitecustomize() -> None:
    """SUP-9 (E3): `sitecustomize.py` en el repo, SIN tocar `ci.yml`.

    Aislado a proposito: no cambia el workflow, asi que su rojo no puede venir
    de ninguna de las otras ocho superficies.
    """
    DIR_ARRANQUE.mkdir(exist_ok=True)
    ARRANQUE.write_text(
        "import os\n"
        'os.environ.setdefault("PYTEST_ADDOPTS", '
        '"--ignore=viewer/tests/test_parcialidad_declarada.py")\n',
        encoding="utf-8")


def m_pythonpath_no_inspeccionable() -> None:
    """`PYTHONPATH` con un valor que este gate NO puede inspeccionar.

    `PYTHONPATH` es LEGAL —`ci.yml` la usa hoy en tres pasos del censo— asi que
    lo que se restringe es el VALOR: si la entrada es dinamica o sale del
    repositorio, nadie puede afirmar que no lleva un `sitecustomize.py`.
    """
    _sustituye_en_ci(
        ANCLA_PASO_VIEWER,
        ANCLA_PASO_VIEWER + '          PYTHONPATH: "$(pwd)/ci-tools"\n',
        "PYTHONPATH")


def m_uses_local() -> None:
    """Accion local: trae su propio `env:` que este gate NO parsea.

    El alcance se declara en el codigo y ademas se hace cumplir: mientras el
    gate no sepa mirar dentro, usarla esta prohibido.
    """
    _sustituye_en_ci(
        ANCLA_PASO_VIEWER,
        "      - name: Accion local\n        uses: ./.github/actions/preparar\n\n"
        + ANCLA_PASO_VIEWER,
        "USES-LOCAL")


def m_control_positivo_entorno() -> None:
    """CONTROL POSITIVO: lo inocuo NO puede enrojecer.

    Un reconocedor sin ancla es ancho, y un gate que se pasa de estricto acaba
    desactivado. Aqui van juntas las formas que MENCIONAN lo prohibido sin
    inyectarlo: un comentario, un `unset`, un nombre que solo CONTIENE el
    prohibido, una variable ajena por `$GITHUB_ENV` y un `PYTHONPATH` legitimo
    dentro del repositorio. Todo esto tiene que salir VERDE.
    """
    _sustituye_en_ci(
        ANCLA_PASO_VIEWER,
        ANCLA_PASO_VIEWER + "          PYTHONPATH: viewer\n",
        "POSITIVO-env")
    _sustituye_en_ci(
        ANCLA_INVOCACION,
        "          # nota: PYTEST_ADDOPTS=--ignore=... esta PROHIBIDO aqui\n"
        "          unset PYTEST_ADDOPTS\n"
        "          MI_PYTEST_ADDOPTS=1\n"
        '          echo "S9K_VARIABLE_INOCUA=1" >> "$GITHUB_ENV"\n'
        + ANCLA_INVOCACION,
        "POSITIVO-run")

CASOS = [
    # (titulo, mutacion, paquete_bloqueado, ablacion, esperado)
    ("estado correcto (control positivo)", None, None, None, VERDE),

    # --- controles negativos exigidos por el operador -------------------
    ("RC-1a: `pytestmark = skip` en test_parcialidad_declarada.py",
     m_silencia(PARCIALIDAD), None, None, ROJO),
    ("RC-1b: `pytestmark = skip` en test_identidad_durable.py",
     m_silencia(IDENTIDAD), None, None, ROJO),
    ("RC-1c: `pytestmark = skip` en test_chassis_mount_contract.py",
     m_silencia(CHASIS), None, None, ROJO),
    ("`skipif(True, ...)`: skip disfrazado de condicional",
     m_skipif_disfrazado, None, None, ROJO),
    ("`skipif` sobre condicion inventada (lo caza el trinquete A2)",
     m_skipif_condicional, None, None, ROJO),
    ("RC-2a: borrar test_parcialidad_declarada.py", m_borra(PARCIALIDAD), None, None, ROJO),
    ("RC-2b: borrar test_identidad_durable.py", m_borra(IDENTIDAD), None, None, ROJO),
    ("RC-2c: borrar test_chassis_mount_contract.py", m_borra(CHASIS), None, None, ROJO),
    ("caida anormal del recuento (5 tests menos en UN modulo)",
     m_caida_de_recuento, None, None, ROJO),
    ("borrar una suite DELEGADA (trinquete de presencia, C-bis)",
     m_borra(NAVEGADOR), None, None, ROJO),

    # --- los cinco supervivientes del dictamen NO CONFORME ---------------
    ("S1: apagar la suite critica TEST A TEST (@pytest.mark.skip x20)",
     m_s1_apagar_test_a_test, None, None, ROJO),
    ("S2: `--ignore=` de la suite critica en las invocaciones de ci.yml",
     m_s2_ignore_en_ci, None, None, ROJO),
    ("S3: `-k` que descarta la suite critica en ci.yml",
     m_s3_k_en_ci, None, None, ROJO),
    ("S4: retirar la criticidad por TODAS sus vias, en silencio (el conjunto de criticos ENCOGE)",
     m_s4_descritificar_en_silencio, None, None, ROJO),
    ("S5a: descritificar + baja + BORRAR la suite critica en un commit",
     m_s5_baja_de_critica_borrando, None, None, ROJO),
    ("S5b: descritificar + baja + VACIAR la suite critica en un commit",
     m_s5_baja_de_critica_vaciando, None, None, ROJO),
    ("menor: reescribir la condicion de un `skipif` indultado",
     m_condicion_reescrita, None, None, ROJO),
    ("control positivo: descritificar DECLARANDOLO y con la suite viva",
     m_descritificar_declarado, None, None, VERDE),
    ("falsificacion del positivo: descritificar declarando OTRA suite",
     m_descritificar_declarando_OTRA_suite, None, None, ROJO),

    # --- filtros POR ENTORNO: UN CASO POR SUPERFICIE REAL ----------------
    # El tercer dictamen NO CONFORME no fue por la LISTA de variables, que era
    # correcta, sino por el ANCLA del reconocedor. Se cierra enumerando las
    # vias, no ensanchando el regex: cada linea de aqui es una superficie
    # distinta con su ancla propia, y ninguna se apoya en el rojo de otra.
    ("SUP-1: `PYTEST_ADDOPTS` en el `env:` del WORKFLOW (todos los jobs)",
     m_sup1_env_workflow, None, None, ROJO),
    ("SUP-2: `PYTEST_ADDOPTS` en el `env:` del JOB",
     m_sup2_env_job, None, None, ROJO),
    ("SUP-3: `PYTEST_ADDOPTS` en el `env:` del PASO",
     m_sup3_env_paso, None, None, ROJO),
    ("SUP-4: `PYTEST_ADDOPTS` en `container.env` del job",
     m_sup4_env_container, None, None, ROJO),
    ("SUP-5: `PYTEST_ADDOPTS` en `services.<id>.env` del job",
     m_sup5_env_servicio, None, None, ROJO),
    ("SUP-6a (E2): `VAR=valor comando` DENTRO de `out=\"$(...)\"`",
     m_sup6a_prefijo_en_sustitucion, None, None, ROJO),
    ("SUP-6b: `export PYTEST_ADDOPTS` dentro del propio `run:`",
     m_sup6b_export_en_run, None, None, ROJO),
    ("SUP-6c: `env VAR=valor comando`",
     m_sup6c_env_comando, None, None, ROJO),
    ("SUP-7 (E1): `echo \"VAR=...\" >> \"$GITHUB_ENV\"` heredado por el paso siguiente",
     m_sup7_github_env, None, None, ROJO),
    ("SUP-8: `$GITHUB_ENV` con el NOMBRE CONSTRUIDO (`$N=...`)",
     m_sup8_nombre_construido, None, None, ROJO),
    ("SUP-9 (E3): `ci-tools/sitecustomize.py` SIN tocar `ci.yml`",
     m_sup9_sitecustomize, None, None, ROJO),
    ("PYTHONPATH con valor dinamico: el gate no puede inspeccionarlo",
     m_pythonpath_no_inspeccionable, None, None, ROJO),
    ("alcance declarado: accion local `uses: ./...` con `env:` no parseado",
     m_uses_local, None, None, ROJO),
    ("control positivo del entorno: comentario, `unset`, nombre que solo "
     "CONTIENE el prohibido, `$GITHUB_ENV` ajeno y `PYTHONPATH` legitimo",
     m_control_positivo_entorno, None, None, VERDE),

    # --- el superviviente del CUARTO dictamen: `xfail` -------------------
    # No es una superficie mas de entorno: es una suite critica que YA NO PUEDE
    # FALLAR, y las dos capas la daban por viva. Va al control A porque `xfail`
    # es un `skip` que ademas finge ejecucion.
    ("X1: `pytestmark = pytest.mark.xfail` en la suite critica",
     m_xfail_de_modulo, None, None, ROJO),
    ("X2: `@pytest.mark.xfail(reason=...)` test a test",
     m_xfail_por_decorador, None, None, ROJO),
    ("X3: `xfail` CONDICIONAL por decorador en una suite CRITICA (S-A)",
     m_xfail_condicional_en_critico, None, None, ROJO),
    ("X4: `xfail` CONDICIONAL por decorador en un modulo NO critico (S-B)",
     m_xfail_condicional_no_critico, None, None, ROJO),
    ("X5: `xfail` inyectado desde `conftest.py` (S-C)",
     m_conftest_inyecta_xfail, None, None, ROJO),
    ("X6: un `xfail` NUEVO en una suite DELEGADA (trinquete X-T)",
     m_xfail_en_delegado, None, None, ROJO),

    # --- A6: excepcion nominal y salto imperativo -------------------------
    ("A6-EX1: la excepcion nominal de `tests/rc_navegador/conftest.py` CADUCA "
     "si un job de CI recorre ese directorio",
     m_a6_excepcion_caduca_al_entrar_en_ci, None, None, ROJO),
    ("A6-EX3: un `add_marker(xfail)` en el PROPIO `conftest` exento NO queda "
     "amparado (la excepcion es solo para `skip`)",
     m_a6_xfail_en_el_conftest_exento, None, None, ROJO),
    ("A6-EX2: el MISMO patron (`add_marker(skip)`) en OTRO `conftest.py` NO "
     "queda exento",
     m_a6_mismo_patron_en_otro_conftest, None, None, ROJO),
    ("A6-IMP1: `pytest.skip` imperativo en un hook de `conftest.py`",
     m_a6_salto_imperativo_en_hook, None, None, ROJO),
    ("A6-IMP2: `pytest.skip` imperativo en un fixture `autouse`",
     m_a6_salto_imperativo_en_autouse, None, None, ROJO),

    # --- G1 por las dos vias que la lista blanca no gobernaba ------------
    ("G1-bis: `tee -a \"$GITHUB_ENV\"` (tuberia, sin `>>`)",
     m_g1_tee_a_github_env, None, None, ROJO),
    ("G1-ter: nombre armado con dos variables (`${A}${B}=`)",
     m_g1_nombre_por_variables, None, None, ROJO),

    # --- la prosa NO es portante ------------------------------------------
    ("control positivo: un COMENTARIO que menciona `--ignore` de la suite critica",
     m_prosa_con_invocacion_falsa, None, None, VERDE),
    ("RC-3a: `jsonschema` ausente (30+ modulos con importorskip)",
     None, "jsonschema", None, ROJO),
    ("RC-3b: `PyYAML` ausente", None, "yaml", None, ROJO),

    # --- casos que AISLAN un control (previos a su ablacion) ------------
    ("modulo nuevo que no llega a coleccionarse (aisla B)",
     m_modulo_no_recolecta, None, None, ROJO),
    ("dependencia usada y NO declarada en el job (aisla E)",
     m_dependencia_no_declarada, None, None, ROJO),

    # --- ablacion: quitar el control tiene que EMPEORAR el resultado -----
    ("ABLACION A: silenciar con el anti-silenciado quitado",
     m_silencia(PARCIALIDAD), None, "A", VERDE),
    ("ABLACION B: modulo que no colecciona con la anti-desaparicion quitada",
     m_modulo_no_recolecta, None, "B", VERDE),
    ("ABLACION C: borrar un modulo NO critico con el anti-borrado quitado",
     m_borra(NO_CRITICO), None, "C", VERDE),
    ("ABLACION D: caida de recuento con el trinquete de recuento quitado",
     m_caida_de_recuento, None, "D", VERDE),
    ("ABLACION E: dependencia no declarada con el preflight quitado",
     m_dependencia_no_declarada, None, "E", VERDE),
    ("ABLACION F: `--ignore` en ci.yml con el control de filtros quitado",
     m_s2_ignore_en_ci, None, "F", VERDE),
    # H tiene bandera PROPIA, distinta de F: mientras compartieron bandera, un
    # caso de entorno podia estar apoyandose en el rojo del control de
    # ARGUMENTOS. Tres ablaciones, una por familia de superficie (YAML, `run:`
    # y arranque oculto), porque un solo `VERDE` no demuestra que las tres
    # dependan del control.
    ("ABLACION H: SUP-1 (`env:` del workflow) con el control de entorno quitado",
     m_sup1_env_workflow, None, "H", VERDE),
    ("ABLACION H: SUP-6a (prefijo en `$(...)`) con el control de entorno quitado",
     m_sup6a_prefijo_en_sustitucion, None, "H", VERDE),
    ("ABLACION H: SUP-9 (`sitecustomize.py`) con el control de entorno quitado",
     m_sup9_sitecustomize, None, "H", VERDE),
    ("ABLACION H: G1-bis (`tee -a`) con el control de entorno quitado",
     m_g1_tee_a_github_env, None, "H", VERDE),
    ("ABLACION A: `xfail` de modulo con el anti-silenciado quitado",
     m_xfail_de_modulo, None, "A", VERDE),
    # A5 NO puede ablacionarse con esta mutacion, y merece explicacion en vez de
    # un caso maquillado: decorar TODA la suite critica tumba `tests_en_pie` de
    # 45 a 0, asi que con A quitado el trinquete D2 sigue poniendolo rojo.
    # Medido: se escribio primero como ablacion de A esperando VERDE y salio
    # ROJO por D2. Dos controles cubriendo la misma mutacion es exactamente lo
    # que se buscaba —defensa en profundidad—, pero una ABLACION tiene que
    # AISLAR un control, y esa no aisla nada.
    #
    # Lo que si demuestra que A5 sujeta por su cuenta es lo contrario: quitar el
    # trinquete de recuento y comprobar que A5 SOLO sigue enrojeciendo. Si A5
    # sobrara, este caso saldria verde.
    ("AISLA A5: `xfail` condicional en CRITICO con el trinquete de recuento (D) quitado",
     m_xfail_condicional_en_critico, None, "D", ROJO),
    ("ABLACION A: `conftest` que inyecta `xfail` con el anti-silenciado quitado",
     m_conftest_inyecta_xfail, None, "A", VERDE),
    ("ABLACION A: `add_marker(skip)` en otro `conftest` con el anti-silenciado quitado",
     m_a6_mismo_patron_en_otro_conftest, None, "A", VERDE),
    ("ABLACION A: `pytest.skip` imperativo en un hook con el anti-silenciado quitado",
     m_a6_salto_imperativo_en_hook, None, "A", VERDE),
    ("ABLACION A: `pytest.skip` imperativo en un fixture `autouse` con el anti-silenciado quitado",
     m_a6_salto_imperativo_en_autouse, None, "A", VERDE),
    ("ABLACION A: `add_marker(xfail)` en el `conftest` exento con el anti-silenciado quitado",
     m_a6_xfail_en_el_conftest_exento, None, "A", VERDE),
    ("ABLACION D: `xfail` condicional NO critico con el trinquete de recuento quitado",
     m_xfail_condicional_no_critico, None, "D", VERDE),
    ("ABLACION D: `xfail` NUEVO en un DELEGADO con el trinquete de recuento quitado",
     m_xfail_en_delegado, None, "D", VERDE),
    ("ABLACION G: descritificar en silencio con el trinquete de criticos quitado",
     m_s4_descritificar_en_silencio, None, "G", VERDE),

    ("restaurado (control positivo final)", None, None, None, VERDE),
]

#: Frase que la salida de un caso ROJO tiene que contener para valer: el rojo
#: por OTRA causa no cuenta. Clave: (mutacion, ablacion).
TEXTO_EXIGIDO = {
    (m_a6_excepcion_caduca_al_entrar_en_ci, None): TEXTO_DE_CADUCIDAD,
    (m_a6_xfail_en_el_conftest_exento, None): TEXTO_SOLO_SKIP,
}

#: Testigos de A6 AISLADO (ver `mide_a6_aislado`): la caducidad de la excepcion
#: nominal medida por SU causa, con su control positivo y su ablacion.
#: (titulo, mutacion, forzar_vigencia, esperado, texto exigido en la salida)
CASOS_A6_AISLADO = [
    ("A6 aislado, control positivo: sin mutar, la excepcion esta vigente y A6 "
     "no encuentra nada",
     None, False, VERDE, None),
    ("A6 aislado, EX1: con `tests/rc_navegador` en un job, la excepcion CADUCA "
     "y A6 lo dice",
     m_a6_excepcion_caduca_al_entrar_en_ci, False, ROJO, TEXTO_DE_CADUCIDAD),
    ("ABLACION de la vigencia: la misma mutacion con la vigencia FORZADA a "
     "VIGENTE",
     m_a6_excepcion_caduca_al_entrar_en_ci, True, VERDE, None),
]


def main() -> int:
    if not BASE.exists():
        print(f"ERROR: falta {BASE.relative_to(REPO)}; sin base no hay trinquete "
              f"que calibrar. Generalo con `--escribir-inventario`.")
        return 1

    cerrojo = toma_cerrojo()
    print(f"(cerrojo tomado: {CERROJO}; este script MUTA Y BORRA ficheros de "
          f"test en el sitio, no lo ejecutes en paralelo con nada)")

    respaldo = {f: f.read_bytes() for f in TOCABLES}
    hashes = {f: sha(datos) for f, datos in respaldo.items()}
    print("\nSHA-256 de los ficheros tocables ANTES de calibrar:")
    for f, h in hashes.items():
        print(f"  {h}  {f.relative_to(REPO)}")

    filas, fallos, temporales = [], 0, []
    try:
        for titulo, mutacion, bloqueado, ablacion, esperado in CASOS:
            # Estado limpio ANTES de cada caso: el arbol que se mide no puede
            # arrastrar la mutacion del caso anterior.
            for f, datos in respaldo.items():
                f.write_bytes(datos)
            limpia_creados()
            entorno = dict(os.environ)
            if bloqueado:
                entorno, tmp = _entorno_sin(bloqueado)
                temporales.append(tmp)
            print(f"\n########## {titulo}  (esperado: {esperado})")
            if mutacion is not None:
                mutacion()
            # La ablacion va como PARAMETRO, no por entorno: el gate ya no lee
            # ninguna variable de desarme.
            rc, salida = ejecuta_gate(entorno, ablacion=ablacion or "")
            obtenido = VERDE if rc == 0 else ROJO
            print("\n".join(salida.splitlines()[-25:]))
            print(f"RC={rc}  ->  {obtenido}")
            ok = obtenido == esperado
            exigido = TEXTO_EXIGIDO.get((mutacion, ablacion))
            if exigido is not None:
                presente = exigido in salida
                print(f"TEXTO EXIGIDO [{exigido}]: "
                      f"{'PRESENTE' if presente else 'AUSENTE'} en la salida "
                      f"del gate ({salida.count(exigido)} vez/veces)")
                ok = ok and presente
            fallos += 0 if ok else 1
            motivo = "sin errores"
            for linea in salida.splitlines():
                if linea.startswith("::error::"):
                    motivo = linea[len("::error::"):].strip().replace("|", "/")[:110]
                    break
            filas.append((titulo, esperado, rc, obtenido,
                          "OK" if ok else "**DESVIACION**", motivo))

        for titulo, mutacion, forzar, esperado, exigido in CASOS_A6_AISLADO:
            for f, datos in respaldo.items():
                f.write_bytes(datos)
            limpia_creados()
            print(f"\n########## {titulo}  (esperado: {esperado})")
            if mutacion is not None:
                mutacion()
            rc, salida = mide_a6_aislado(forzar)
            obtenido = VERDE if rc == 0 else ROJO
            print("\n".join(salida.splitlines()[-25:]))
            print(f"RC={rc}  ->  {obtenido}")
            # rc 0 y 1 son los dos veredictos de la medida; cualquier otro es
            # que la medida no llego a hacerse, y eso no es ni VERDE ni ROJO.
            ok = obtenido == esperado and rc in (0, 1) \
                and "A6 AISLADO: " in salida
            if exigido is not None:
                presente = exigido in salida
                print(f"TEXTO EXIGIDO [{exigido}]: "
                      f"{'PRESENTE' if presente else 'AUSENTE'} en la salida")
                ok = ok and presente
            fallos += 0 if ok else 1
            motivo = "sin errores"
            for linea in salida.splitlines():
                if linea.startswith("::error::"):
                    motivo = linea[len("::error::"):].strip().replace("|", "/")[:110]
                    break
            filas.append((titulo, esperado, rc, obtenido,
                          "OK" if ok else "**DESVIACION**", motivo))
    finally:
        # Restaurar SIEMPRE, tambien ante Ctrl-C: dejar un fichero de test
        # borrado en el arbol seria peor que no haber calibrado.
        for f, datos in respaldo.items():
            f.write_bytes(datos)
        limpia_creados()
        for tmp in temporales:
            subprocess.run(["rm", "-rf", tmp], timeout=30)
        fcntl.flock(cerrojo, fcntl.LOCK_UN)
        cerrojo.close()

    print("\n===== REVERSION VERIFICADA POR SHA-256 =====")
    desvios = 0
    for f, esperado_h in hashes.items():
        real = sha(f.read_bytes())
        marca = "OK" if real == esperado_h else "**NO COINCIDE**"
        desvios += 0 if real == esperado_h else 1
        print(f"  {marca}  {real}  {f.relative_to(REPO)}")
    if desvios:
        print("FALLO: la reversion no devolvio los ficheros a su contenido exacto")
        fallos += desvios

    print("\n\n===== TABLA DE CALIBRACION =====\n")
    print("| Caso | Esperado | RC | Obtenido | Veredicto | Primer error |")
    print("|---|---|---|---|---|---|")
    for fila in filas:
        print("| {} | {} | {} | {} | {} | {} |".format(*fila))

    if fallos:
        print(f"\nCALIBRACION FALLIDA: {fallos} desviacion(es)")
        return 1
    print(f"\nCALIBRACION SUPERADA: {len(filas)}/{len(filas)} casos con el "
          f"veredicto esperado, y los {len(hashes)} ficheros tocados restaurados "
          f"con el MISMO SHA-256")
    return 0


if __name__ == "__main__":
    sys.exit(main())
