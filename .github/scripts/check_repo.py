#!/usr/bin/env python3
"""Comprobaciones estructurales del repositorio (grupos 1 y 5 del CI).

Fuente normativa del diseño: docs/PLAN_DE_CI.md.

Modos:
  docs        documentos obligatorios presentes, enlazados desde el README y
              con enlaces relativos que resuelven.
  legacy      el archivo legacy/v3 es inerte: ningún workflow activo lo
              ejecuta, ninguna configuración de pruebas de la raíz lo recoge,
              y existen su manifiesto y su aviso.
  syspath     ningún sys.path con rutas absolutas fuera de legacy/.
  topologia   ninguna IP privada o CGNAT fuera de legacy/ (repo público).
  secretos    ningún secreto con forma reconocible fuera de legacy/.
  autoprueba  demuestra que cada comprobación se pone ROJA con una muestra mala.

Sale 0 si todo pasa; 1 si algo falla, describiendo cada fallo.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

DOCS_OBLIGATORIOS = [
    "docs/S9-Knowledge_Hoja_de_ruta_y_contrato_dos_equipos_v1.md",
    "docs/CONTRATO.md",
    "docs/HOJA_DE_RUTA.md",
    "docs/ARQUITECTURA.md",
    "docs/GUIA_EQUIPO_A.md",
    "docs/GUIA_EQUIPO_B.md",
    "docs/INVENTARIO_REUTILIZACION.md",
    "docs/PLAN_DE_CI.md",
    "docs/PLAN_DE_BLOQUES.md",
    "docs/PLAN_DE_PRUEBAS.md",
    "docs/CRITERIOS_DE_ACEPTACION.md",
    "docs/RESPONSABILIDADES.md",
    "docs/DECISIONES_TECNICAS.md",
    "docs/ESTADO_DEL_PROYECTO.md",
    "AGENTS.md",
    "LICENSE",
]

ENLACE_MD = re.compile(r"\]\(([^)\s]+)\)")

IP_PRIVADA = re.compile(
    r"(?<!\d)(?<!\d\.)(?:10\.(?:\d{1,3}\.){2}\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})(?!\d|\.\d)"
)
EXCEPCION_TOPOLOGIA = re.compile(r"topologia: excepcion declarada \S+")

SECRETOS = {
    "clave privada": re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"),
    "token GitHub": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{22,}"),
    "token Slack": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    "contraseña literal": re.compile(r"(?i)\b(?:password|passwd|contrase(?:ñ|n)a|secret)\s*[:=]\s*[\"'][^\"'\s$<{]{8,}[\"']"),
    "clave AWS": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "clave API tipo sk-": re.compile(r"\bsk-[A-Za-z0-9_-]{32,}\b"),
    "token NVIDIA": re.compile(r"\bnvapi-[A-Za-z0-9_-]{32,}\b"),
}

#: Ficheros de este propio script: contienen los patrones como código.
PROPIOS = {".github/scripts/check_repo.py"}


def ficheros_versionados(root: Path) -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=root, check=True,
                             capture_output=True, text=True).stdout
        return [l for l in out.splitlines() if l]
    except (subprocess.CalledProcessError, FileNotFoundError):
        return [str(p.relative_to(root)) for p in root.rglob("*")
                if p.is_file() and ".git" not in p.parts]


def lee(root: Path, rel: str) -> str | None:
    try:
        datos = (root / rel).read_bytes()
    except (IsADirectoryError, FileNotFoundError):
        return None
    if b"\x00" in datos[:8192]:
        return None  # binario
    return datos.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- docs
def check_docs(root: Path) -> list[str]:
    fallos = []
    readme = lee(root, "README.md") or ""
    for doc in DOCS_OBLIGATORIOS:
        if not (root / doc).is_file():
            fallos.append(f"falta documento obligatorio: {doc}")
        elif doc not in readme:
            fallos.append(f"README.md no enlaza {doc}")
    md = [f for f in ficheros_versionados(root)
          if f.endswith(".md") and not f.startswith("legacy/")]
    for f in md:
        texto = lee(root, f) or ""
        for destino in ENLACE_MD.findall(texto):
            if re.match(r"^[a-z]+:", destino) or destino.startswith("#"):
                continue
            ruta = destino.split("#", 1)[0]
            if not ruta:
                continue
            if not (root / f).parent.joinpath(ruta).resolve().exists():
                fallos.append(f"{f}: enlace roto -> {destino}")
    return fallos


# ---------------------------------------------------------------- legacy
def check_legacy(root: Path) -> list[str]:
    fallos = []
    for req in ("legacy/v3/LEEME_ARCHIVO.md", "legacy/v3/MANIFIESTO_ARCHIVO.md"):
        if not (root / req).is_file():
            fallos.append(f"falta {req}")
    wf = root / ".github" / "workflows"
    for y in sorted(wf.glob("*.y*ml")) if wf.is_dir() else []:
        for n, linea in enumerate(y.read_text(encoding="utf-8").splitlines(), 1):
            if "legacy/" in linea and "legacy-inerte-permitido" not in linea:
                fallos.append(f"{y.relative_to(root)}:{n} referencia legacy/ en un workflow activo")
    # Configuraciones de pruebas en la raíz que recogerían legacy/.
    for cfg in ("pytest.ini", "conftest.py", "setup.cfg", "tox.ini", "pyproject.toml"):
        texto = lee(root, cfg)
        if texto is None:
            continue
        if cfg == "conftest.py":
            fallos.append("conftest.py en la raíz: pytest recogería legacy/")
        elif "legacy" not in texto:
            fallos.append(f"{cfg} en la raíz no excluye legacy/ (norecursedirs)")
    return fallos


# ---------------------------------------------------------------- topología
def check_topologia(root: Path) -> list[str]:
    fallos = []
    for f in ficheros_versionados(root):
        if f.startswith("legacy/") or f in PROPIOS:
            continue
        texto = lee(root, f)
        if texto is None:
            continue
        lineas = texto.splitlines()
        for n, linea in enumerate(lineas, 1):
            if IP_PRIVADA.search(linea):
                previa = lineas[n - 2] if n > 1 else ""
                if EXCEPCION_TOPOLOGIA.search(linea) or EXCEPCION_TOPOLOGIA.search(previa):
                    continue
                fallos.append(f"{f}:{n} IP privada o CGNAT publicada")
    return fallos


# ---------------------------------------------------------------- secretos
ENV_VERSIONADO = re.compile(r"(^|/)\.env(\.[^/]*)?$")


def check_secretos(root: Path) -> list[str]:
    fallos = []
    for f in ficheros_versionados(root):
        if f.startswith("legacy/") or f in PROPIOS:
            continue
        if ENV_VERSIONADO.search(f) and not f.endswith(".example"):
            fallos.append(f"{f}: fichero de entorno versionado (solo se admite *.example)")
            continue
        texto = lee(root, f)
        if texto is None:
            continue
        for n, linea in enumerate(texto.splitlines(), 1):
            for nombre, rx in SECRETOS.items():
                if rx.search(linea):
                    fallos.append(f"{f}:{n} posible {nombre} (no se muestra el valor)")
    return fallos


SYSPATH_ABSOLUTO = re.compile(r"sys\.path\.(?:insert|append)\(.*['\"]/(?:opt|home|srv|root|var|usr|mnt)/")


def check_syspath(root: Path) -> list[str]:
    fallos = []
    for f in ficheros_versionados(root):
        if not f.endswith(".py") or f.startswith("legacy/") or f in PROPIOS:
            continue
        for n, linea in enumerate((lee(root, f) or "").splitlines(), 1):
            if SYSPATH_ABSOLUTO.search(linea):
                fallos.append(f"{f}:{n} ruta absoluta en sys.path")
    return fallos


MODOS = {"docs": check_docs, "syspath": check_syspath, "legacy": check_legacy,
         "topologia": check_topologia, "secretos": check_secretos}


# ---------------------------------------------------------------- autoprueba
def autoprueba() -> int:
    """Cada comprobación debe ponerse roja con una muestra mala conocida."""
    malos = {
        "topologia": ("docs/x.md", "servidor en 192.168.1.10\n"),
        "topologia#fin-de-frase": ("docs/x.md", "esta en 192.168.1.152.\n"),
        "secretos": ("docs/x.md", "token " + "ghp_" + "a" * 36 + "\n"),
        "secretos#clave-cifrada": ("docs/x.md", "-----BEGIN " + "ENCRYPTED PRIVATE KEY-----\n"),
        "secretos#env": (".env", "X=1\n"),
        "syspath": ("a.py", "import sys; sys.path.insert(0, '/opt/app')\n"),
        "legacy": ("conftest.py", "# recoge todo\n"),
        "docs": ("README.md", "sin enlaces\n"),
    }
    fallos = 0
    for modo, (rel, contenido) in malos.items():
        with tempfile.TemporaryDirectory() as tmp:
            raiz = Path(tmp)
            (raiz / rel).parent.mkdir(parents=True, exist_ok=True)
            (raiz / rel).write_text(contenido, encoding="utf-8")
            if not MODOS[modo.split("#")[0]](raiz):
                fallos += 1
                print(f"AUTOPRUEBA ROJA: '{modo}' no detecta la muestra mala {rel}")
    # Control negativo: la excepción declarada sí exime.
    with tempfile.TemporaryDirectory() as tmp:
        raiz = Path(tmp)
        (raiz / "docs").mkdir()
        (raiz / "docs/y.md").write_text(
            "ejemplo 10.0.0.1 <!-- topologia: excepcion declarada ejemplo-RFC1918 -->\n",
            encoding="utf-8")
        if check_topologia(raiz):
            fallos += 1
            print("AUTOPRUEBA ROJA: la excepción declarada no exime")
    print("autoprueba check_repo:", "OK" if not fallos else f"{fallos} fallos")
    return 1 if fallos else 0


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in (*MODOS, "autoprueba"):
        print(__doc__)
        return 2
    if argv[1] == "autoprueba":
        return autoprueba()
    fallos = MODOS[argv[1]](REPO)
    for f in fallos:
        print("FALLO:", f)
    print(f"{argv[1]}: {'OK' if not fallos else f'{len(fallos)} fallos'}")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
