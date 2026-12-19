#!/usr/bin/env python3
"""Decide qué grupos del CI son aplicables a un cambio.

Fuente normativa del diseño: docs/PLAN_DE_CI.md.

Un grupo es aplicable cuando el cambio toca sus rutas o las de una
dependencia suya **y** su componente existe en el árbol. Un componente que
todavía no existe no se ejecuta ni se da por verde: el agregador lo registra
como «no aplicable» (ver el job «Control obligatorio»).

Uso:
    grupos_aplicables.py --base SHA --head SHA     # cambio concreto
    grupos_aplicables.py --todos                    # workflow_dispatch / schedule
    grupos_aplicables.py --autoprueba               # calibración del mapeo

Escribe líneas `grupo=true|false` en stdout (formato de $GITHUB_OUTPUT).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

GRUPOS = ("documentacion", "motor", "integracion", "web", "seguridad")

#: Directorios de los que basta que exista uno para que el grupo se ejecute.
#: None = el grupo siempre existe (no depende de un componente).
#: El grupo 2 prueba también el contrato compartido: desde B01 existe
#: `contracts/` aunque todavía no exista `engine/`.
COMPONENTE: dict[str, tuple[str, ...] | None] = {
    "documentacion": None,
    "motor": ("contracts", "engine"),
    "integracion": ("integration", "evaluation"),  # el evaluador de B se prueba en el grupo 3
    "web": ("web",),
    "seguridad": None,
}

#: Prefijo de ruta -> grupos afectados directamente o por dependencia.
#: El orden importa: gana el primer prefijo que encaje.
REGLAS: list[tuple[str, set[str]]] = [
    ("legacy/", {"seguridad"}),  # archivo inerte: solo controles de seguridad
    (".github/", set(GRUPOS)),  # cambiar el CI afecta a todos los grupos
    ("contracts/", {"motor", "integracion", "web", "documentacion"}),
    ("engine/", {"motor", "integracion"}),  # B consume el motor
    ("integration/", {"integracion", "web"}),
    ("evaluation/", {"integracion"}),
    ("web/", {"web"}),
    ("deploy/", {"seguridad"}),
    ("docs/", {"documentacion"}),
    ("README.md", {"documentacion"}),
    ("AGENTS.md", {"documentacion"}),
    ("LICENSE", {"documentacion"}),
]

#: Grupos que se ejecutan en todo cambio porque son baratos y aplican siempre.
SIEMPRE = {"seguridad"}


def grupos_de(ruta: str) -> set[str]:
    for prefijo, grupos in REGLAS:
        if ruta == prefijo or ruta.startswith(prefijo):
            # check_repo.py docs comprueba los enlaces de todo .md fuera de
            # legacy/: un Markdown cambiado en cualquier componente lo activa.
            if ruta.endswith(".md") and prefijo != "legacy/":
                return set(grupos) | {"documentacion"}
            return set(grupos)
    # Ruta no clasificada (fichero nuevo en la raíz, etc.): se comprueba todo
    # lo que existe. Mejor ejecutar de más que dejar un cambio sin control.
    return set(GRUPOS)


def implementado(directorio: Path) -> bool:
    """Un componente está implementado si contiene código Python.

    Documentos, manifiestos o hashes sueltos no lo hacen aplicable: un grupo
    sin código se informa como «no aplicable», nunca como «pasó». En cuanto
    hay código, el grupo se ejecuta y la falta de pruebas lo pone en rojo
    (pytest sale con 5 si no recoge ninguna).
    """
    return directorio.is_dir() and any(directorio.rglob("*.py"))


def existe(componente: tuple[str, ...] | str | None, raiz: Path = REPO) -> bool:
    if componente is None:
        return True
    if isinstance(componente, str):
        componente = (componente,)
    return any(implementado(raiz / c) for c in componente)


def calcula(rutas: list[str], todos: bool = False) -> dict[str, bool]:
    afectados = set(GRUPOS) if todos else set(SIEMPRE)
    if not todos:
        for r in rutas:
            afectados |= grupos_de(r)
    return {g: (g in afectados and existe(COMPONENTE[g])) for g in GRUPOS}


def rutas_cambiadas(base: str, head: str) -> list[str]:
    if not base or set(base) == {"0"}:
        return []  # rama nueva sin base: el llamador usará --todos
    salida = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", f"{base}...{head}"],
        cwd=REPO, check=True, capture_output=True, text=True,
    ).stdout
    return [l for l in salida.splitlines() if l]


def autoprueba() -> int:
    casos = [
        (["docs/HOJA_DE_RUTA.md"], {"documentacion", "seguridad"}),
        (["legacy/v3/README.md"], {"seguridad"}),
        (["evaluation/BASELINE.md"], {"integracion", "documentacion", "seguridad"}),
        (["deploy/x.sh"], {"seguridad"}),
        ([".github/workflows/ci.yml"], set(GRUPOS)),
        (["engine/a.py"], {"motor", "integracion", "seguridad"}),
        (["contracts/x.json"], {"motor", "integracion", "web", "documentacion", "seguridad"}),
        (["nuevo_en_raiz.txt"], set(GRUPOS)),
    ]
    fallos = 0
    for rutas, esperado in casos:
        obtenido = set(SIEMPRE)
        for r in rutas:
            obtenido |= grupos_de(r)
        if obtenido != esperado:
            fallos += 1
            print(f"AUTOPRUEBA ROJA: {rutas} -> {sorted(obtenido)}, esperado {sorted(esperado)}")
    # Un renombrado debe listar origen y destino (--no-renames): mover una
    # prueba de engine/ a docs/ tiene que activar también el grupo Motor.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        def g(*a):
            return subprocess.run(["git", *a], cwd=tmp, check=True,
                                  capture_output=True, text=True).stdout
        g("init", "-q")
        g("config", "user.email", "ci@example.invalid")
        g("config", "user.name", "ci")
        (Path(tmp) / "engine").mkdir()
        (Path(tmp) / "engine" / "test_x.py").write_text("def test_x():\n    pass\n" * 5)
        g("add", "-A"); g("commit", "-qm", "a")
        base = g("rev-parse", "HEAD").strip()
        (Path(tmp) / "docs").mkdir()
        g("mv", "engine/test_x.py", "docs/test_x.py"); g("commit", "-qm", "b")
        salida = subprocess.run(["git", "diff", "--name-only", "--no-renames", f"{base}...HEAD"],
                                cwd=tmp, check=True, capture_output=True, text=True).stdout
        if "engine/test_x.py" not in salida:
            fallos += 1
            print("AUTOPRUEBA ROJA: un renombrado oculta la ruta de origen")
    # Un componente inexistente o sin código nunca se declara aplicable.
    if existe(("componente-que-no-existe-xyz",)):
        fallos += 1
        print("AUTOPRUEBA ROJA: un componente inexistente figura como existente")
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "solo_docs").mkdir()
        (Path(tmp) / "solo_docs" / "LEEME.md").write_text("x")
        (Path(tmp) / "con_codigo").mkdir()
        (Path(tmp) / "con_codigo" / "m.py").write_text("x = 1\n")
        if existe(("solo_docs",), Path(tmp)):
            fallos += 1
            print("AUTOPRUEBA ROJA: un directorio sin código figura como implementado")
        if not existe(("con_codigo",), Path(tmp)):
            fallos += 1
            print("AUTOPRUEBA ROJA: un directorio con código no figura como implementado")
    print("autoprueba grupos_aplicables:", "OK" if not fallos else f"{fallos} fallos")
    return 1 if fallos else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--todos", action="store_true")
    ap.add_argument("--autoprueba", action="store_true")
    a = ap.parse_args()
    if a.autoprueba:
        return autoprueba()
    rutas = [] if a.todos else rutas_cambiadas(a.base, a.head)
    todos = a.todos or not a.base or set(a.base) == {"0"}
    res = calcula(rutas, todos=todos)
    for g in GRUPOS:
        print(f"{g}={'true' if res[g] else 'false'}")
    print(f"rutas: {len(rutas)}; aplicables: {[g for g in GRUPOS if res[g]]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
