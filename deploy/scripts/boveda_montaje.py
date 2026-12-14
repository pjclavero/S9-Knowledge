#!/usr/bin/env python3
"""Montaje de la bóveda externa como el USUARIO DE SERVICIO (drop-in de systemd).

POR QUÉ EXISTE
--------------
La bóveda de juegos puede llegar por un montaje FUSE de solo lectura (p. ej.
`rclone mount <remoto>:<ruta> <punto> --read-only ...`) que el administrador ya
tiene como unidad systemd. Si esa unidad no declara `User=`, corre como root, y
FUSE no deja entrar a nadie más que a quien montó salvo con `--allow-other`, que
está PROHIBIDO aquí (abriría la bóveda a todos los usuarios del host). El visor y
el worker corren como el usuario de servicio, así que no la verían.

La salida es que el MISMO montaje lo haga el usuario de servicio. Este guion no
inventa el montaje: lee la unidad del administrador y genera un drop-in que:

  * fija `User=`/`Group=` (los pasa `deploy.sh` desde la autoridad
    `service_state.py`);
  * repite su `ExecStart=` con la MISMA credencial, copiada a la ruta SECRET
    (`--config`), y una caché del servicio (`--cache-dir`);
  * exige `--read-only` y rechaza `--allow-other`/`--allow-root`;
  * no pone `NoNewPrivileges=yes` (`fusermount3` es setuid y lo necesita);
  * desmonta al parar con `fusermount3 -u <punto>`.

`validar` comprueba un drop-in ya escrito con las mismas reglas. Nunca imprime
el contenido de la credencial: solo maneja su RUTA.

Uso:
  boveda_montaje.py generar --unidad-fichero F --usuario U --grupo G \
      --config-secreto P --cache-dir C --punto M [--fusermount B]
  boveda_montaje.py validar --dropin F --usuario U --grupo G --punto M
"""
from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import PurePosixPath

#: Opciones de rclone que abren el montaje a otros usuarios: prohibidas.
OPCIONES_PROHIBIDAS = ("--allow-other", "--allow-root")
#: Prefijos de ExecStart que cambian la identidad o los privilegios del proceso.
PREFIJOS_PRIVILEGIADOS = ("+", "!")
CABECERA = "# Generado por deploy.sh (S9-Knowledge): el montaje corre como el usuario de servicio. No editar.\n"


class MontajeInvalido(ValueError):
    """La unidad o el drop-in no cumplen el contrato; el mensaje lleva un CÓDIGO."""


def _lineas_logicas(texto: str) -> list:
    """Une las continuaciones con barra final, como hace systemd."""
    salida, actual = [], ""
    for linea in texto.splitlines():
        if linea.rstrip().endswith("\\"):
            actual += linea.rstrip()[:-1] + " "
            continue
        salida.append(actual + linea)
        actual = ""
    if actual:
        salida.append(actual)
    return salida


def _valores(texto: str, seccion: str, clave: str) -> list:
    """Valores de `clave=` dentro de `[seccion]`, en orden (un `clave=` vacío los reinicia)."""
    valores, dentro = [], False
    for linea in _lineas_logicas(texto):
        limpia = linea.strip()
        if not limpia or limpia.startswith(("#", ";")):
            continue
        if limpia.startswith("[") and limpia.endswith("]"):
            dentro = limpia[1:-1] == seccion
            continue
        if dentro and "=" in limpia:
            k, v = limpia.split("=", 1)
            if k.strip() == clave:
                v = v.strip()
                valores = [] if not v else valores + [v]
    return valores


def exec_start_de_la_unidad(texto: str) -> list:
    """El ÚNICO `ExecStart=` de la unidad, ya partido en argumentos."""
    valores = _valores(texto, "Service", "ExecStart")
    if len(valores) != 1:
        raise MontajeInvalido("EXECSTART_NO_UNICO: la unidad tiene %d ExecStart= efectivos; "
                              "se espera exactamente uno" % len(valores))
    linea = valores[0]
    if linea[:1] in PREFIJOS_PRIVILEGIADOS:
        raise MontajeInvalido("EXECSTART_PRIVILEGIADO: el prefijo %r ignora User=" % linea[:1])
    linea = linea.lstrip("-@:")
    return shlex.split(linea)


def _sin_opcion(args: list, opcion: str) -> list:
    """Quita `--opcion valor` y `--opcion=valor`."""
    salida, saltar = [], False
    for a in args:
        if saltar:
            saltar = False
            continue
        if a == opcion:
            saltar = True
            continue
        if a.startswith(opcion + "="):
            continue
        salida.append(a)
    return salida


def _comprobar_banderas(args: list) -> None:
    for a in args:
        if a.split("=", 1)[0] in OPCIONES_PROHIBIDAS:
            raise MontajeInvalido("ALLOW_OTHER_PROHIBIDO: %s abre el montaje a otros usuarios" % a)
    if "--read-only" not in args and "--read-only=true" not in args:
        raise MontajeInvalido("SIN_READ_ONLY: el montaje de la bóveda tiene que llevar --read-only")
    if any(a.startswith("--read-only=") and a != "--read-only=true" for a in args):
        raise MontajeInvalido("SIN_READ_ONLY: --read-only desactivado")


def reescribir(args: list, *, config_secreto: str, cache_dir: str, punto: str) -> list:
    """El MISMO `rclone mount`, con la credencial y la caché del servicio."""
    if len(args) < 2 or PurePosixPath(args[0]).name != "rclone" or args[1] != "mount":
        raise MontajeInvalido("NO_ES_RCLONE_MOUNT: el ExecStart no es `rclone mount ...`")
    _comprobar_banderas(args)
    if punto not in args:
        raise MontajeInvalido("PUNTO_DISTINTO: la unidad no monta %s (el S9K_VAULT_ROOT declarado)" % punto)
    nuevos = _sin_opcion(_sin_opcion(args, "--config"), "--cache-dir")
    return nuevos + ["--config", config_secreto, "--cache-dir", cache_dir]


def generar(texto_unidad: str, *, usuario: str, grupo: str, config_secreto: str,
            cache_dir: str, punto: str, fusermount: str = "/usr/bin/fusermount3") -> str:
    for ruta in (config_secreto, cache_dir, punto, fusermount):
        if not ruta.startswith("/"):
            raise MontajeInvalido("RUTA_RELATIVA: %s" % ruta)
    args = reescribir(exec_start_de_la_unidad(texto_unidad), config_secreto=config_secreto,
                      cache_dir=cache_dir, punto=punto)
    texto = (
        CABECERA
        + "[Service]\n"
        + "User=%s\n" % usuario
        + "Group=%s\n" % grupo
        + "# fusermount3 es setuid: con NoNewPrivileges el montaje no se podria hacer.\n"
        + "NoNewPrivileges=no\n"
        + "ExecStart=\n"
        + "ExecStart=%s\n" % shlex.join(args)
        + "ExecStop=\n"
        + "ExecStop=%s -u %s\n" % (fusermount, shlex.quote(punto))
    )
    violaciones = validar(texto, usuario=usuario, grupo=grupo, punto=punto)
    if violaciones:
        raise MontajeInvalido("; ".join(violaciones))
    return texto


def validar(texto: str, *, usuario: str, grupo: str, punto: str) -> list:
    """Violaciones de un drop-in ya escrito (lista vacía = cumple)."""
    v = []
    if _valores(texto, "Service", "User") != [usuario]:
        v.append("USER_DISTINTO: el drop-in no fija User=%s" % usuario)
    if _valores(texto, "Service", "Group") != [grupo]:
        v.append("GROUP_DISTINTO: el drop-in no fija Group=%s" % grupo)
    nnp = _valores(texto, "Service", "NoNewPrivileges")
    if nnp and nnp[-1].lower() in ("yes", "true", "1", "on"):
        v.append("NO_NEW_PRIVILEGES: impide el fusermount3 setuid")
    try:
        _comprobar_banderas(exec_start_de_la_unidad(texto))
    except MontajeInvalido as exc:
        v.append(str(exc))
    paradas = _valores(texto, "Service", "ExecStop")
    if not any(
        PurePosixPath(shlex.split(p)[0]).name == "fusermount3" and shlex.split(p)[1:] == ["-u", punto]
        for p in paradas if p.strip()
    ):
        v.append("SIN_EXECSTOP: falta ExecStop=fusermount3 -u %s" % punto)
    return v


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="orden", required=True)
    g = sub.add_parser("generar")
    g.add_argument("--unidad-fichero", required=True)
    g.add_argument("--config-secreto", required=True)
    g.add_argument("--cache-dir", required=True)
    g.add_argument("--fusermount", default="/usr/bin/fusermount3")
    vl = sub.add_parser("validar")
    vl.add_argument("--dropin", required=True)
    for s in (g, vl):
        s.add_argument("--usuario", required=True)
        s.add_argument("--grupo", required=True)
        s.add_argument("--punto", required=True)
    a = p.parse_args(argv)
    try:
        if a.orden == "generar":
            with open(a.unidad_fichero, encoding="utf-8") as fh:
                texto = fh.read()
            sys.stdout.write(generar(texto, usuario=a.usuario, grupo=a.grupo,
                                     config_secreto=a.config_secreto, cache_dir=a.cache_dir,
                                     punto=a.punto, fusermount=a.fusermount))
            return 0
        with open(a.dropin, encoding="utf-8") as fh:
            violaciones = validar(fh.read(), usuario=a.usuario, grupo=a.grupo, punto=a.punto)
    except (MontajeInvalido, OSError) as exc:
        print("boveda_montaje: %s" % exc, file=sys.stderr)
        return 1
    for x in violaciones:
        print("boveda_montaje: %s" % x, file=sys.stderr)
    return 1 if violaciones else 0


if __name__ == "__main__":
    sys.exit(main())
