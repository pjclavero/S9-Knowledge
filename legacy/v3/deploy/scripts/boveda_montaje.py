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
  * desmonta al parar con `fusermount3 -u <punto>`;
  * RETIRA `--log-file` (rclone escribe en stderr, al journal) y FALLA CERRADO
    ante cualquier otra bandera de ruta (`--password-command`, `--rc*`, un
    valor con forma de ruta...): una ruta root:root que el servicio no puede
    abrir mata a rclone al arrancar, con el montaje anterior ya parado.

`ejecucion` imprime el binario de rclone y el remoto, para que `deploy.sh`
pruebe POR EFECTO, como el usuario de servicio y antes de parar nada, que
`rclone version` y `rclone lsd <remoto>:` funcionan con la credencial copiada.

`validar` comprueba un drop-in ya escrito con las mismas reglas. Nunca imprime
el contenido de la credencial: solo maneja su RUTA.

Uso:
  boveda_montaje.py generar --unidad-fichero F --usuario U --grupo G \
      --config-secreto P --cache-dir C --punto M [--fusermount B]
  boveda_montaje.py validar --dropin F --usuario U --grupo G --punto M
  boveda_montaje.py ejecucion --unidad-fichero F --punto M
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
#: Banderas de rclone que leen o escriben una ruta y este guion NO sabe llevar a
#: una ruta del servicio: si la unidad las trae, la generación FALLA CERRADO.
#: (`--rc*` va aparte, por prefijo; y cualquier valor con forma de ruta, también.)
BANDERAS_DE_RUTA_NO_SOPORTADAS = frozenset({
    "--password-command", "--temp-dir", "--files-from", "--files-from-raw",
    "--exclude-from", "--include-from", "--filter-from", "--ca-cert", "--client-cert",
    "--client-key", "--cpuprofile", "--memprofile", "--backup-dir", "--compare-dest",
    "--copy-dest", "--dump-file", "--stats-log-file", "--pid-file",
})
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


def remoto_de(args: list) -> str:
    """El primer argumento posicional `<remoto>:<ruta>` tras `rclone mount` ('' si no hay)."""
    for a in args[2:]:
        if not a.startswith("-") and ":" in a and not a.startswith("/"):
            return a
    return ""


def _es_ruta(valor: str) -> bool:
    return valor.startswith(("/", "~", "./", "../"))


def rutas_desconocidas(args: list, punto: str) -> list:
    """Banderas de RUTA que este guion no sabe resolver a una ruta del servicio.

    Una ruta del administrador (root:root) que el usuario de servicio tenga que
    leer o escribir hace morir a rclone al arrancar, con el montaje ya parado:
    medido con `--log-file` en el host. Por eso se FALLA CERRADO ante cualquier
    bandera de ruta que no sea `--config`/`--cache-dir` (que se resuelven) o
    `--log-file` (que se retira): las conocidas por nombre, las `--rc*` y
    cualquier otro argumento cuyo valor sea una ruta. `args` ya sin las tres.
    """
    malas = []
    remoto = remoto_de(args)
    for i, a in enumerate(args):
        if i < 2 or a == punto or a == remoto:
            continue
        nombre, igual, valor = a.partition("=")
        if a.startswith("--"):
            if nombre.startswith("--rc") or nombre in BANDERAS_DE_RUTA_NO_SOPORTADAS:
                malas.append(nombre)
            elif igual and _es_ruta(valor):
                malas.append(nombre)
        elif _es_ruta(a):
            previa = args[i - 1] if args[i - 1].startswith("--") else "(posicional)"
            malas.append(previa)
    return malas


def reescribir(args: list, *, config_secreto: str, cache_dir: str, punto: str) -> list:
    """El MISMO `rclone mount`, con la credencial y la caché del servicio.

    `--config` y `--cache-dir` pasan a rutas del servicio; `--log-file` se
    RETIRA (rclone escribe en stderr y va al journal de la unidad); cualquier
    otra bandera de ruta hace fallar la generación (BANDERA_DE_RUTA_NO_SOPORTADA).
    """
    if len(args) < 2 or PurePosixPath(args[0]).name != "rclone" or args[1] != "mount":
        raise MontajeInvalido("NO_ES_RCLONE_MOUNT: el ExecStart no es `rclone mount ...`")
    _comprobar_banderas(args)
    if punto not in args:
        raise MontajeInvalido("PUNTO_DISTINTO: la unidad no monta %s (el S9K_VAULT_ROOT declarado)" % punto)
    nuevos = _sin_opcion(_sin_opcion(args, "--config"), "--cache-dir")
    nuevos = _sin_opcion(nuevos, "--log-file")
    malas = rutas_desconocidas(nuevos, punto)
    if malas:
        raise MontajeInvalido(
            "BANDERA_DE_RUTA_NO_SOPORTADA: %s apunta a una ruta del administrador que el usuario "
            "de servicio no podria usar; quitela de la unidad o lleve su efecto a --config "
            "(solo se resuelven --config y --cache-dir, y --log-file se retira al journal)"
            % ", ".join(sorted(set(malas))))
    return nuevos + ["--config", config_secreto, "--cache-dir", cache_dir]


def datos_de_ejecucion(texto_unidad: str, *, punto: str) -> tuple:
    """(binario de rclone, remoto `nombre:`) del ExecStart, con las MISMAS reglas que `generar`."""
    args = exec_start_de_la_unidad(texto_unidad)
    reescribir(args, config_secreto="/x", cache_dir="/x", punto=punto)
    remoto = remoto_de(args)
    if not remoto:
        raise MontajeInvalido("SIN_REMOTO: el primer argumento de `rclone mount` no es <remoto>:<ruta>")
    return args[0], remoto.split(":", 1)[0] + ":"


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
        args = exec_start_de_la_unidad(texto)
        _comprobar_banderas(args)
        propias = _sin_opcion(_sin_opcion(args, "--config"), "--cache-dir")
        if any(a.partition("=")[0] == "--log-file" for a in propias):
            v.append("LOG_FILE_AJENO: --log-file en el drop-in (el servicio no puede escribir el log de root)")
        malas = [m for m in rutas_desconocidas(propias, punto) if m != "--log-file"]
        if malas:
            v.append("BANDERA_DE_RUTA_NO_SOPORTADA: %s" % ", ".join(sorted(set(malas))))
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
    ej = sub.add_parser("ejecucion", help="imprime binario=<rclone> y remoto=<nombre:> del ExecStart")
    ej.add_argument("--unidad-fichero", required=True)
    ej.add_argument("--punto", required=True)
    vl = sub.add_parser("validar")
    vl.add_argument("--dropin", required=True)
    for s in (g, vl):
        s.add_argument("--usuario", required=True)
        s.add_argument("--grupo", required=True)
        s.add_argument("--punto", required=True)
    a = p.parse_args(argv)
    try:
        if a.orden == "ejecucion":
            with open(a.unidad_fichero, encoding="utf-8") as fh:
                binario, remoto = datos_de_ejecucion(fh.read(), punto=a.punto)
            sys.stdout.write("binario=%s\nremoto=%s\n" % (binario, remoto))
            return 0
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
