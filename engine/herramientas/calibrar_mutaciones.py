"""Calibración de las pruebas del motor por mutaciones (B02.4). Cada mutación de `mutaciones.json`
({nombre: [fichero, ancla, sustituto]}) se aplica al código, se corre la suite con `-x` y se deshace.

Antes de mutar se corre la suite SIN mutar: si no está en verde, se para (sale con 1) sin calibrar nada.
Solo cuenta como DETECTADA una mutación con la que pytest sale con 1 (alguna prueba falla). Una que deja la suite
en verde SOBREVIVE (hay una garantía que ninguna prueba vigila); pytest con 2, 3, 4 o 5 (interrumpido, error
interno, uso, sin pruebas) o el límite de tiempo no demuestran nada: salen como ERROR o LIMITE. La orden sale con 0
solo si todas las de su parte quedan detectadas; si no, con 1, y las lista.

Se excluye `engine/tests/test_herramientas.py`: comprueba que cada ancla aparece una vez y se pondría en rojo con
CUALQUIER mutación sin demostrar nada.

Uso (desde la raíz del repositorio):
    python engine/herramientas/calibrar_mutaciones.py [--parte i/n] [--solo NOMBRE ...]

`--parte i/n` reparte las mutaciones en n trabajos (i de 1 a n). Solo datos sintéticos: las pruebas del motor usan
nombres y textos inventados. Restaura cada fichero aunque se interrumpa y comprueba al final que quedan intactos."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
MUTACIONES = Path(__file__).with_name("mutaciones.json")
IGNORADAS = ["engine/tests/test_herramientas.py"]


def _huella(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _pytest(raiz: Path, pruebas: str, ignorar: list[str], limite: int) -> tuple[int, str]:
    orden = [sys.executable, "-m", "pytest", pruebas, "-q", "-x", "-p", "no:cacheprovider",
             *[f"--ignore={x}" for x in ignorar]]
    try:
        # Sin bytecode escrito: un .pyc del mismo segundo y tamaño taparía la mutación.
        r = subprocess.run(orden, cwd=raiz, capture_output=True, text=True, timeout=limite,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return -1, ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--parte", default="1/1", help="i/n: esta parte de n (reparto por posición)")
    ap.add_argument("--solo", nargs="*", default=None, help="solo estas mutaciones (por nombre)")
    ap.add_argument("--limite", type=int, default=1800, help="segundos por ejecución de la suite")
    ap.add_argument("--raiz", type=Path, default=RAIZ, help=argparse.SUPPRESS)
    ap.add_argument("--mutaciones", type=Path, default=MUTACIONES, help=argparse.SUPPRESS)
    ap.add_argument("--pruebas", default="engine", help=argparse.SUPPRESS)
    ap.add_argument("--ignorar", nargs="*", default=IGNORADAS, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    i, n = (int(x) for x in a.parte.split("/"))
    if not 1 <= i <= n:
        ap.error("--parte: i entre 1 y n")
    todas = json.loads(a.mutaciones.read_text(encoding="utf-8"))
    nombres = [k for k in todas if a.solo is None or k in a.solo]
    mias = [k for j, k in enumerate(nombres) if j % n == i - 1]
    print(f"parte {i}/{n}: {len(mias)} de {len(nombres)} mutaciones", flush=True)
    if not mias:
        return 0

    rc, salida = _pytest(a.raiz, a.pruebas, a.ignorar, a.limite)
    if rc != 0:
        cola = "\n".join(salida.splitlines()[-15:])
        print(f"BASE_NO_VERDE rc={rc}: la suite sin mutar no pasa; no se calibra nada.\n{cola}", flush=True)
        return 1
    print("base: verde", flush=True)

    originales = {f: _huella(a.raiz / f) for f, _, _ in (todas[k] for k in mias)}
    detectadas, sobreviven, errores, anclas = [], [], [], []
    for nombre in mias:
        f, ancla, sustituto = todas[nombre]
        p = a.raiz / f
        texto = p.read_text(encoding="utf-8")
        if texto.count(ancla) != 1:
            anclas.append(nombre)
            print(f"{nombre}: ANCLA_NO_UNICA ({texto.count(ancla)})", flush=True)
            continue
        t0 = time.monotonic()
        try:
            p.write_text(texto.replace(ancla, sustituto), encoding="utf-8")
            rc, salida = _pytest(a.raiz, a.pruebas, a.ignorar, a.limite)
        finally:
            p.write_text(texto, encoding="utf-8")
        primera = next((l for l in salida.splitlines() if l.startswith(("FAILED", "ERROR"))), "")
        if rc == 1:
            estado = "ROJO"
            detectadas.append(nombre)
        elif rc == 0:
            estado = "SOBREVIVE"
            sobreviven.append(nombre)
        else:
            estado = "LIMITE" if rc == -1 else "ERROR"
            errores.append(f"{nombre}(rc={rc})")
        print(f"{nombre}: {estado} rc={rc} {time.monotonic() - t0:.0f}s {primera[:160]}", flush=True)
    cambiados = [f for f, h in originales.items() if _huella(a.raiz / f) != h]
    print(f"detectadas={len(detectadas)}/{len(mias)} sobreviven={sobreviven} errores={errores} "
          f"anclas_rotas={anclas} ficheros_sin_restaurar={cambiados}")
    return 1 if (sobreviven or errores or anclas or cambiados) else 0


if __name__ == "__main__":
    sys.exit(main())
