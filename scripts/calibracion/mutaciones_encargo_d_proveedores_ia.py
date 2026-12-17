#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calibracion del Encargo D — proveedores de IA desde la web.

Reintroduce, uno a uno, los defectos que el encargo y el operador pidieron
cazar, DENTRO DEL PRODUCTO, corre la prueba que debe verlo y exige que se ponga
roja POR SU CAUSA (se comprueba el texto del fallo, no el color):

  * un remoto recibe contenido reservado (y la marca de reservado no viaja);
  * lo reservado sale, o no espera, bajo presion;
  * se usa un remoto con la politica de externos apagada;
  * no se deriva pese a un timeout del local con contenido publico;
  * la derivacion ignora la senal de presion y solo reacciona al timeout;
  * un proveedor «solo bajo carga» se usa sin carga;
  * `num_ctx` / `keep_alive` no se envian a Ollama;
  * la credencial aparece en un log, en el HTML o en la auditoria;
  * el orden, el inactivo, la siembra, la prueba de conexion, la histeresis y
    el CSRF.

Una mutacion puede tocar VARIOS sitios (`cambios`): «lo reservado sale bajo
presion» exige retirar a la vez las barreras que hoy lo impiden, y probar solo
una seria medir la otra.

USO
---
    python3 scripts/calibracion/mutaciones_encargo_d_proveedores_ia.py

Requiere arbol sin cambios tracked: las mutaciones se revierten con
`git checkout --`, asi que hay que COMMITEAR antes de calibrar. El visor y el
motor se corren en pytest SEPARADOS (cada uno tiene su paquete `app`).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]

CADENA = "data-engine/app/knowledge_v3/providers/cadena.py"
CARGA = "data-engine/app/knowledge_v3/providers/carga.py"
POLITICA = "data-engine/app/knowledge_v3/providers/policy.py"
ALMACEN = "data-engine/app/knowledge_v3/proveedores_ia.py"
OLLAMA = "data-engine/app/knowledge_v3/extraction/ollama_client.py"
INGESTA = "data-engine/app/jobs/handlers/ingest_v3.py"
RUTAS = "viewer/app/routers/proveedores_ia.py"

T_ALMACEN = "data-engine/app/tests/test_encargo_d_proveedores_ia.py"
T_CADENA = "data-engine/app/tests/test_encargo_d_cadena_y_carga.py"
T_INGESTA = "data-engine/app/tests/test_encargo_d_ingesta_con_proveedores.py"
T_WEB = "viewer/tests/test_encargo_d_proveedores_web.py"

#: Las dos barreras de lo reservado en el resolver (exclusion explicita y tope
#: de visibilidad del remoto). Retirar solo una deja la otra sujetando.
_GUARDA_RESERVADO = (
    "        elif tier is Tier.EXTERNAL and reservado:\n"
    "            # Antes que la politica y sin parametro que lo cambie: lo reservado\n"
    "            # no sale aunque el externo este encendido y el local caido.\n"
    "            motivo = PRIVADO_SE_QUEDA\n"
)
_TOPE_VISIBILIDAD = (
    "        elif nivel not in proveedor.visibilidades_admitidas():\n"
    "            motivo = VISIBILIDAD_NO_ADMITIDA\n"
)
_SIN_BARRERAS = [(CADENA, _GUARDA_RESERVADO, ""), (CADENA, _TOPE_VISIBILIDAD, "")]
#: Carril B: la espera de lo reservado bajo carga solo existe si hay un externo
#: configurado (`bloqueo_por_carga`); la condicion ocupa dos lineas.
_ESPERA_RESERVADO = (
    "        if (self.bloqueo_por_carga and self.resolucion.reservado\n"
    "                and self._local_cargado(estado)):\n"
)


class Mutacion:
    def __init__(self, nombre, cambios, pruebas, esperado):
        self.nombre = nombre
        #: [(fichero, viejo, nuevo)], aplicados en orden.
        self.cambios = cambios
        self.pruebas = pruebas
        self.esperado = esperado

    @property
    def ficheros(self):
        return sorted({f for f, _v, _n in self.cambios})


MUTACIONES = [
    Mutacion(
        "un remoto recibe contenido reservado (sin exclusion ni tope)",
        _SIN_BARRERAS,
        [T_CADENA + "::test_D11_reservado_con_el_local_caido_no_sale_al_remoto",
         T_INGESTA + "::test_reservado_con_el_local_caido_no_se_deriva_al_remoto"],
        "CONTENIDO RESERVADO",
    ),
    Mutacion(
        "la marca de reservado no viaja hasta el resolver",
        [(INGESTA, "            visibilidad=visibility, tamano_bytes=tamano)\n",
          '            visibilidad="player", tamano_bytes=tamano)\n')],
        [T_INGESTA + "::test_reservado_con_solo_un_remoto_falla_con_su_codigo_y_no_sale_nada"],
        "CONTENIDO RESERVADO ENVIADO A UN REMOTO",
    ),
    Mutacion(
        "lo reservado sale a un remoto bajo presion",
        _SIN_BARRERAS + [
            (CADENA, _ESPERA_RESERVADO,
             "        if False:\n"),
            (CADENA, "            if cargado and not self.resolucion.reservado and "
                     "any(d.remoto for d in despues):\n",
             "            if cargado and any(d.remoto for d in despues):\n"),
        ],
        [T_CADENA + "::test_bajo_presion_lo_reservado_espera_y_falla_sin_salir"],
        "CONTENIDO RESERVADO ENVIADO BAJO PRESION: ['remoto']",
    ),
    Mutacion(
        "lo reservado no espera bajo presion (va al local cargado)",
        [(CADENA, _ESPERA_RESERVADO,
          "        if False:\n")],
        [T_CADENA + "::test_bajo_presion_lo_reservado_espera_y_falla_sin_salir"],
        "CONTENIDO RESERVADO ENVIADO BAJO PRESION: ['local']",
    ),
    Mutacion(
        "se usa un remoto con la politica de externos apagada",
        [(POLITICA, "        abiertas = frozenset(V3Capability) if configuracion.externos_permitidos"
                    " else frozenset()\n",
          "        abiertas = frozenset(V3Capability)\n"),
         (POLITICA, "            external_enabled=bool(configuracion.externos_permitidos),\n",
          "            external_enabled=True,\n")],
        [T_CADENA + "::test_con_la_politica_de_externos_apagada_no_se_usa_el_remoto"],
        "REMOTO USADO CON LA POLITICA DE EXTERNOS APAGADA",
    ),
    Mutacion(
        "no se deriva pese al timeout del local con contenido publico",
        [(CADENA, '                    log.warning("proveedor %s sin respuesta (%s seguidos%s); '
                  'se prueba "\n'
                  '                                "el siguiente", c.nombre, '
                  'salud.fallos_seguidos,\n'
                  '                                ", circuito abierto" if abierto else "")\n'
                  "                    continue\n",
          "                    raise\n")],
        [T_CADENA + "::test_un_timeout_del_local_con_contenido_publico_deriva_al_remoto"],
        "NO SE DERIVO tras el timeout del local",
    ),
    Mutacion(
        "la derivacion ignora la presion y solo reacciona al timeout (cadena)",
        [(CADENA, "            cargado = not c.remoto and (bajo_carga or c.proveedor.saturado)\n",
          "            cargado = not c.remoto and c.proveedor.saturado\n")],
        [T_CADENA + "::test_con_presion_lo_publico_va_al_remoto_sin_esperar_a_que_falle_el_local"],
        "DERIVACION SOLO REACTIVA",
    ),
    Mutacion(
        "la derivacion ignora la presion de E/S (senal no evaluada)",
        [(CARGA, '    _supera(senales.psi_io, umbrales.get("psi_io_some_avg60"), PSI_IO)\n', "")],
        [T_CADENA + "::test_con_presion_lo_publico_va_al_remoto_sin_esperar_a_que_falle_el_local"],
        "DERIVACION SOLO REACTIVA",
    ),
    Mutacion(
        "un proveedor «solo bajo carga» se usa sin carga",
        [(CADENA, "            if c.proveedor.uso == USO_BAJO_CARGA and not bajo_carga:\n",
          "            if False:\n")],
        [T_CADENA + "::test_un_proveedor_solo_bajo_carga_no_se_usa_sin_carga"],
        "«SOLO BAJO CARGA» USADO SIN CARGA",
    ),
    Mutacion(
        "sin histeresis: se sale de la carga en cuanto baja del umbral",
        [(CARGA, "    escala = retorno if previo else 1.0\n", "    escala = 1.0\n")],
        [T_CADENA + "::test_la_presion_de_io_entra_y_la_histeresis_retiene_hasta_bajar_del_retorno"],
        "SIN HISTERESIS",
    ),
    Mutacion(
        "num_ctx no se envia a Ollama",
        [(OLLAMA, '        opciones = {**self.config.opciones_de_peticion(), '
                  '"num_predict": prediccion}\n',
          '        opciones = {"temperature": self.config.temperature, '
          '"num_predict": prediccion}\n')],
        [T_ALMACEN + "::test_las_opciones_de_recursos_de_ollama_llegan_al_servidor"],
        "KeyError: 'num_ctx'",
    ),
    Mutacion(
        "keep_alive no se envia a Ollama",
        [(OLLAMA, '            payload["keep_alive"] = self.config.keep_alive\n',
          "            pass\n")],
        [T_ALMACEN + "::test_las_opciones_de_recursos_de_ollama_llegan_al_servidor"],
        "KeyError: 'keep_alive'",
    ),
    Mutacion(
        "las opciones del almacen no llegan al cliente (defecto 16384 perdido)",
        [(CADENA, '        num_ctx=int(proveedor.opcion("num_ctx") or _defecto("num_ctx")),\n',
          "")],
        [T_ALMACEN + "::test_los_defectos_de_ollama_tambien_se_envian"],
        "KeyError: 'num_ctx'",
    ),
    Mutacion(
        "la credencial se escribe en el log al enviar",
        [(CADENA, "        api_key_getter=lambda: descifrar_credencial(proveedor, env=env),\n",
          "        api_key_getter=lambda: (log.warning(\"credencial %s\", descifrar_credencial("
          "proveedor, env=env)), descifrar_credencial(proveedor, env=env))[1],\n")],
        [T_ALMACEN + "::test_D3_error_del_proveedor_sin_credencial_en_el_mensaje_ni_en_el_log"],
        "LA CREDENCIAL SE ESCRIBIO EN EL LOG",
    ),
    Mutacion(
        "la credencial completa llega al HTML",
        [(RUTAS, '            "tiene_credencial": p.tiene_credencial, "pista": p.pista,\n',
          '            "tiene_credencial": p.tiene_credencial, "pista": '
          "(pia.descifrar_credencial(p) if p.tiene_credencial else p.pista),\n")],
        [T_WEB + "::test_alta_remota_credencial_cifrada_y_solo_la_pista_en_la_pagina"],
        "LA CREDENCIAL COMPLETA ESTA EN EL HTML",
    ),
    Mutacion(
        "la credencial llega a la auditoria",
        [(RUTAS, '            "credencial": "cambiada" if credencial.strip() else\n',
          '            "credencial": credencial if credencial.strip() else\n')],
        [T_WEB + "::test_alta_remota_credencial_cifrada_y_solo_la_pista_en_la_pagina"],
        "LA CREDENCIAL ESTA EN LA AUDITORIA",
    ),
    Mutacion(
        "los POST se aceptan sin CSRF",
        [(RUTAS, "    if not _csrf_valido(request, csrf_token):\n", "    if False:\n")],
        [T_WEB + "::test_sin_csrf_valido_no_se_escribe"],
        "SIN CSRF SE ESCRIBIO",
    ),
    Mutacion(
        "un proveedor inactivo se usa",
        [(CADENA, "        if not proveedor.activo:\n", "        if False:\n")],
        [T_CADENA + "::test_D9_un_inactivo_no_se_usa_ni_como_recambio"],
        "PROVEEDOR INACTIVO USADO",
    ),
    Mutacion(
        "el orden deja de poner los locales antes que los remotos",
        [(CADENA, "    admitidos.sort(key=lambda c: TIER_ORDER.index(c.tier))\n",
          "    admitidos.sort(key=lambda c: -TIER_ORDER.index(c.tier))\n")],
        [T_CADENA + "::test_D8_el_orden_es_el_de_la_web_y_los_locales_van_antes_que_los_remotos"],
        "ORDEN NO RESPETADO",
    ),
    Mutacion(
        "el entorno vuelve a sembrar un almacen ya configurado en la web",
        [(ALMACEN, "            if conn.execute(\"SELECT 1 FROM ia_ajustes WHERE clave=?\",\n"
                   "                            (AJUSTE_CONFIGURADO,)).fetchone() is not None:\n",
          "            if False:\n")],
        [T_ALMACEN + "::test_D10_bd_vacia_siembra_desde_el_entorno_y_despues_manda_la_web"],
        "SE RESEMBRO",
    ),
    Mutacion(
        "la prueba de conexion remota no comprueba que el modelo responda",
        [(ALMACEN, "        if codigo == 200:\n            codigo_respuesta, _ = _peticion(\n",
          "        if False:\n            codigo_respuesta, _ = _peticion(\n")],
        [T_ALMACEN + "::test_D12_remoto_listado_pero_no_disponible_se_ve_y_sin_filtrar_la_clave"],
        "un modelo LISTADO se dio por disponible",
    ),
]


def _purgar_pycache() -> None:
    for d in RAIZ.rglob("__pycache__"):
        if ".git" not in d.parts:
            shutil.rmtree(d, ignore_errors=True)


def _arbol_limpio() -> bool:
    r = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                       cwd=RAIZ, capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip():
        print("ARBOL SUCIO (cambios sin commitear), no se calibra:")
        print(r.stdout)
        return False
    return True


def _aplicar(m: Mutacion) -> None:
    for fichero, viejo, nuevo in m.cambios:
        ruta = RAIZ / fichero
        texto = ruta.read_text(encoding="utf-8")
        apariciones = texto.count(viejo)
        if apariciones != 1:
            _revertir(m)
            raise SystemExit(
                f"[{m.nombre}] el fragmento a mutar aparece {apariciones} veces en "
                f"{fichero}; una mutacion que no se aplica produce un VERDE "
                f"enganoso, asi que se para aqui.")
        ruta.write_text(texto.replace(viejo, nuevo), encoding="utf-8")


def _revertir(m: Mutacion) -> None:
    subprocess.run(["git", "checkout", "--", *m.ficheros], cwd=RAIZ, check=True)


def _pytest(pruebas) -> subprocess.CompletedProcess:
    _purgar_pycache()
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-W", "ignore", "-p", "no:cacheprovider",
         "-p", "no:randomly", "--no-header", "--color=no", *pruebas],
        cwd=RAIZ, capture_output=True, text=True,
    )


def _por_proceso(pruebas) -> list:
    """El visor y el motor NO comparten proceso de pytest."""
    visor = [p for p in pruebas if p.startswith("viewer/")]
    motor = [p for p in pruebas if not p.startswith("viewer/")]
    return [g for g in (motor, visor) if g]


def main() -> int:
    if not _arbol_limpio():
        return 2

    # CONTROL NULO: el mismo texto reescrito tiene que dejar la base VERDE y el
    # arbol limpio; si no, un rojo no se podria atribuir a la mutacion.
    nulo = Mutacion("control nulo", [(CADENA, "import threading\n", "import threading\n")],
                    [], "")
    _aplicar(nulo)
    todas = sorted({p for m in MUTACIONES for p in m.pruebas})
    try:
        bases = [_pytest(g) for g in _por_proceso(todas)]
    finally:
        _revertir(nulo)
    for base in bases:
        print(f"BASE: PYTEST_RC={base.returncode} (esperado 0)")
        if base.returncode != 0:
            print(base.stdout[-3000:])
            print("RESULTADO: la base no esta verde; no se calibra")
            return 2
    if not _arbol_limpio():
        print("RESULTADO: el control nulo dejo el arbol sucio")
        return 2

    fallos = []
    for m in MUTACIONES:
        print(f"\n{'=' * 72}\nMUTACION: {m.nombre}\n  ficheros: {', '.join(m.ficheros)}")
        _aplicar(m)
        try:
            procs = [_pytest(g) for g in _por_proceso(m.pruebas)]
        finally:
            _revertir(m)
        salida = "".join(p.stdout + p.stderr for p in procs)
        rojo = any(p.returncode != 0 for p in procs)
        print(f"  PYTEST_RC = {[p.returncode for p in procs]}  -> {'ROJO' if rojo else 'VERDE'}")
        if not rojo:
            fallos.append(f"{m.nombre}: la prueba NO se puso roja")
            continue
        if m.esperado not in salida:
            fallos.append(f"{m.nombre}: roja, pero NO por su causa (se esperaba "
                          f"{m.esperado!r})")
            print(salida[-2500:])
            continue
        for linea in salida.splitlines():
            if m.esperado in linea:
                print("  MENSAJE   : " + linea.strip()[:200])
                break
        print("  ATRIBUCION: SI")

    print("\n" + "=" * 72)
    if not _arbol_limpio():
        print("RESULTADO: el arbol NO quedo limpio tras revertir las mutaciones")
        return 2
    if fallos:
        print("RESULTADO: CALIBRACION FALLIDA")
        for f in fallos:
            print("  - " + f)
        return 1
    print(f"RESULTADO: {len(MUTACIONES)}/{len(MUTACIONES)} controles negativos rojos "
          "POR SU CAUSA, con el mensaje comprobado")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
