"""Calibración de las pruebas del motor por mutaciones (B02.4). Cada mutación de `mutaciones.json`
({nombre: [fichero, ancla, sustituto]}) se aplica al código, se corre la suite del motor con `-x` y se deshace.
Una mutación que deja la suite en verde SOBREVIVE: hay una garantía que ninguna prueba vigila.

Uso (desde la raíz del repositorio):
    python engine/herramientas/calibrar_mutaciones.py [--parte i/n] [--solo NOMBRE ...]

Sale con 0 si todas las mutaciones de su parte ponen la suite en rojo; con 1 si alguna sobrevive o su ancla ya no
es única (se listan). `--parte i/n` reparte las mutaciones en n trabajos (i de 1 a n). Solo datos sintéticos: las
pruebas del motor usan nombres y textos inventados. Restaura cada fichero aunque se interrumpa."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
MUTACIONES = Path(__file__).with_name("mutaciones.json")


def _huella(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--parte", default="1/1", help="i/n: esta parte de n (reparto por posición)")
    ap.add_argument("--solo", nargs="*", default=None, help="solo estas mutaciones (por nombre)")
    ap.add_argument("--limite", type=int, default=1800, help="segundos por mutación (si se pasa, cuenta como rojo dudoso)")
    a = ap.parse_args(argv)
    i, n = (int(x) for x in a.parte.split("/"))
    if not 1 <= i <= n:
        ap.error("--parte: i entre 1 y n")
    todas = json.loads(MUTACIONES.read_text(encoding="utf-8"))
    nombres = [k for k in todas if a.solo is None or k in a.solo]
    mias = [k for j, k in enumerate(nombres) if j % n == i - 1]
    originales = {f: _huella(RAIZ / f) for f, _, _ in (todas[k] for k in mias)}
    sobreviven, anclas, lentas = [], [], []
    print(f"parte {i}/{n}: {len(mias)} de {len(nombres)} mutaciones", flush=True)
    for nombre in mias:
        f, ancla, sustituto = todas[nombre]
        p = RAIZ / f
        texto = p.read_text(encoding="utf-8")
        if texto.count(ancla) != 1:
            anclas.append(nombre)
            print(f"{nombre}: ANCLA_NO_UNICA ({texto.count(ancla)})", flush=True)
            continue
        t0 = time.monotonic()
        try:
            p.write_text(texto.replace(ancla, sustituto), encoding="utf-8")
            try:
                r = subprocess.run([sys.executable, "-m", "pytest", "engine", "-q", "-x", "-p", "no:cacheprovider"],
                                   cwd=RAIZ, capture_output=True, text=True, timeout=a.limite)
                rc, salida = r.returncode, r.stdout
            except subprocess.TimeoutExpired:
                rc, salida = -1, ""
                lentas.append(nombre)
        finally:
            p.write_text(texto, encoding="utf-8")
        primera = next((l for l in salida.splitlines() if l.startswith(("FAILED", "ERROR"))), "")
        estado = "SOBREVIVE" if rc == 0 else ("LIMITE" if rc == -1 else "ROJO")
        if rc == 0:
            sobreviven.append(nombre)
        print(f"{nombre}: {estado} rc={rc} {time.monotonic() - t0:.0f}s {primera[:160]}", flush=True)
    cambiados = [f for f, h in originales.items() if _huella(RAIZ / f) != h]
    print(f"sobreviven={sobreviven} anclas_rotas={anclas} limite={lentas} ficheros_sin_restaurar={cambiados}")
    return 1 if (sobreviven or anclas or cambiados) else 0


if __name__ == "__main__":
    sys.exit(main())
