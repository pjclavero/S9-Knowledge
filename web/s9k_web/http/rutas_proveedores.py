"""Los proveedores de IA: cuáles hay, para qué se usa cada uno, qué puede salir a uno externo y cuánto han gastado.

Las reglas son de `AdministracionProveedores`; sus mensajes ya son para quien administra y no llevan credenciales. Una credencial que se
escribe aquí no vuelve a salir: ni en la página, ni en el registro."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import Response

from s9k_contrato.proveedores import Capability, ProviderKind
from s9k_integracion.administracion_proveedores import PERFILES
from s9k_integracion.errores import ConfiguracionInvalida, ErrorIntegracion
from s9k_integracion.proveedores import FUNCIONES_GENERATIVAS, Funcion

from ..errores import NoEncontrado, OrdenNoAplicable, PeticionInvalida
from .nucleo import ListaNoDisponible, Web, falta_motivo, formulario, ir, periodo
from .sesion import Formulario

PROVEEDORES, USO = "/administracion/proveedores", "/administracion/uso"
UNO = PROVEEDORES + "/{proveedor_id}"
#: Qué se puede dar de alta: (cómo se llama, forma de hablar con él, si es de la red propia, ajustes de partida).
SERVICIOS: dict[str, tuple[str, ProviderKind, bool, str | None]] = {
    "ollama": ("Ollama, en un servidor propio", ProviderKind.ollama, True, None),
    "propio": ("Otro servidor propio, compatible con OpenAI", ProviderKind.openai_compatible, True, "compatible"),
    "openai": ("OpenAI (externo)", ProviderKind.openai_compatible, False, "openai"),
    "anthropic": ("Anthropic (externo)", ProviderKind.openai_compatible, False, "anthropic"),
    "gemini": ("Google Gemini (externo)", ProviderKind.openai_compatible, False, "gemini"),
    "nvidia": ("NVIDIA (externo)", ProviderKind.openai_compatible, False, "nvidia"),
    "compatible": ("Otro servicio externo, compatible con OpenAI", ProviderKind.openai_compatible, False, "compatible")}
CAPACIDADES = {Capability.generacion: "Extraer conocimiento", Capability.verificacion: "Comprobar lo extraído", Capability.vision: "Leer imágenes",
               Capability.embeddings: "Comparar textos", Capability.reranking: "Ordenar resultados"}
#: Los ajustes que se cambian desde aquí; los demás se conservan como están. (etiqueta, si es un número entero, si es solo de externos).
AJUSTES = {"num_ctx": ("Contexto, en tokens (obligatorio en Ollama)", True, False), "timeout_s": ("Tiempo máximo por llamada, en segundos", False, False),
           "coste_max_eur": ("Gasto máximo en total, en euros", False, True), "precio_entrada_eur_mtok": ("Precio de entrada, en euros por millón de tokens", False, True),
           "precio_salida_eur_mtok": ("Precio de salida, en euros por millón de tokens", False, True), "max_llamadas": ("Número máximo de llamadas", True, True)}
OBLIGATORIOS = ("coste_max_eur", "precio_entrada_eur_mtok", "precio_salida_eur_mtok")
#: Las cuatro de extracción van siempre juntas.
FUNCIONES = {"extraccion": ("Extraer conocimiento", Capability.generacion, FUNCIONES_GENERATIVAS),
             **{f.value: (CAPACIDADES[c], c, (f,)) for f, c in ((Funcion.verificacion, Capability.verificacion), (Funcion.vision, Capability.vision),
                                                               (Funcion.embeddings, Capability.embeddings), (Funcion.reranking, Capability.reranking))}}
AGRUPAR = {"proveedor_id": "Proveedor", "modelo": "Modelo", "vault_id": "Bóveda", "funcion": "Función"}


def dicho(e: ErrorIntegracion) -> str:
    t = str(e)
    return t[:1].upper() + t[1:] + ("" if t.endswith(".") else ".")


def _numero(f: Formulario, campo: str) -> int | float | None:
    etiqueta, es_entero, _ = AJUSTES[campo]
    t = f.texto(campo).strip().replace(",", ".")
    if not t:
        return None
    try:
        return int(t) if es_entero else float(t)
    except ValueError:
        raise ConfiguracionInvalida(f"{etiqueta}: escribe un número, sin separar los miles") from None


def _datos(f: Formulario, params: dict[str, Any], local: bool) -> dict[str, Any]:
    """Lo común al alta y a los cambios. Un ajuste que se deja en blanco se quita."""
    dados = {k: _numero(f, k) for k, (_, _, solo_externo) in AJUSTES.items() if not (local and solo_externo)}
    if not local and any(dados[k] is None for k in OBLIGATORIOS):
        raise ConfiguracionInvalida("un servicio externo necesita el gasto máximo y los dos precios")
    prioridad = f.texto("priority").strip() or "100"
    if not prioridad.isdecimal() or len(prioridad) > 6:
        raise ConfiguracionInvalida("el orden de preferencia es un número entero")
    return {"model": f.texto("model").strip(), "priority": int(prioridad), "capabilities": f.lista("capabilities"),
            "params": {k: v for k, v in {**params, **dados}.items() if v is not None}}


def registrar(app: FastAPI, web: Web) -> None:
    def pedir(yo: str, orden: str, *datos: Any, **mas: Any) -> Any:
        return web.ordenes_del_panel().proveedores(yo, orden, *datos, **mas)

    def quien(request: Request) -> str:
        yo = web.exigir_persona(request)
        web.s.cuentas.exigir_sistema(yo)
        return yo

    def escrito(f: Formulario | None) -> dict[str, Any]:
        return {k: f.texto(k) for k in ("servicio", "proveedor", "model", "base_url", "priority", *AJUSTES)} if f is not None else {}

    def lista(request: Request, yo: str, estado: int = 200, errores: list[str] | None = None, f: Formulario | None = None) -> Response:
        try:
            xs = pedir(yo, "listar")
            datos = {"disponible": True, "xs": xs, "ajustes": pedir(yo, "ajustes"),
                     "sirven": {k: [x for x in xs if c.value in x["capabilities"]] for k, (_, c, _) in FUNCIONES.items()}}
        except OrdenNoAplicable:
            datos = {"disponible": False}
        return web.pagina(request, "proveedores.html", estado, errores=errores or [], servicios=SERVICIOS, capacidades=CAPACIDADES, campos=AJUSTES,
                          funciones=FUNCIONES, puesto=escrito(f), marcadas=f.lista("capabilities") if f is not None else [], **datos)

    @app.get(PROVEEDORES, response_model=None)
    def proveedores(request: Request) -> Response:
        return lista(request, quien(request))

    @app.post(PROVEEDORES, response_model=None)
    def cambiar(request: Request) -> Response:
        yo, f = quien(request), formulario(request)
        que, motivo = f.texto("que"), f.texto("motivo")
        if errores := falta_motivo(motivo):
            return lista(request, yo, PeticionInvalida.estado, errores, f if que == "alta" else None)
        try:
            if que == "alta":
                if f.texto("servicio") not in SERVICIOS:
                    raise ConfiguracionInvalida("elige qué servicio es")
                _, clase, local, perfil = SERVICIOS[f.texto("servicio")]
                de_partida = PERFILES[perfil] if perfil else {"base_url": "", "params": {}}
                pid = f.texto("proveedor").strip()
                pedir(yo, "alta", {**_datos(f, de_partida["params"], local), "provider_id": pid, "kind": clase.value, "local": local},
                      base_url=f.texto("base_url").strip() or de_partida["base_url"], motivo=motivo)
                return ir(f"{PROVEEDORES}/{pid}", aviso="proveedor_cambiado")
            if que == "externos" and f.texto("permitir") in ("si", "no"):
                pedir(yo, "permitir_externos", f.texto("permitir") == "si", motivo=motivo)
            elif que == "seleccion":
                pedir(yo, "seleccionar", {x.value: [i for i in f.lista(f"sel-{k}") if i] for k, (_, _, fs) in FUNCIONES.items() for x in fs}, motivo=motivo)
            else:
                raise PeticionInvalida
        except ErrorIntegracion as e:
            return lista(request, yo, PeticionInvalida.estado, [dicho(e)], f if que == "alta" else None)
        except OrdenNoAplicable as e:
            return lista(request, yo, e.estado, [e.mensaje_es])
        return ir(PROVEEDORES, aviso="proveedor_cambiado")

    def el_que_es(yo: str, pid: str) -> dict[str, Any]:
        v = next((x for x in pedir(yo, "listar") if x["provider_id"] == pid), None)
        if v is None:
            raise NoEncontrado
        return v

    def uno(request: Request, yo: str, pid: str, estado: int = 200, errores: list[str] | None = None, prueba: dict[str, Any] | None = None) -> Response:
        v = el_que_es(yo, pid)
        try:
            costaria = pedir(yo, "coste_maximo_prueba", pid)["coste_max_eur"]
        except ErrorIntegracion:                              # sin límite de coste que valga: hay que corregirlo antes
            costaria = None
        try:
            otras = [] if v["local"] else sorted(web.todas() - set(v["bovedas"]))
        except ListaNoDisponible:                             # se puede desactivar o retirar igual
            otras = None
        return web.pagina(request, "proveedor.html", estado, v=v, otras=otras, nombres=web.nombres_de_bovedas(yo, {*v["bovedas"], *(otras or ())}), costaria=costaria, errores=errores or [], prueba=prueba,
                          capacidades=CAPACIDADES, campos=AJUSTES)

    @app.get(UNO, response_model=None)
    def ver(request: Request, proveedor_id: str) -> Response:
        try:
            return uno(request, quien(request), proveedor_id)
        except OrdenNoAplicable:
            raise NoEncontrado from None

    @app.post(UNO, response_model=None)
    def cambiar_uno(request: Request, proveedor_id: str) -> Response:
        yo, f, pid = quien(request), formulario(request), proveedor_id
        que, motivo = f.texto("que"), f.texto("motivo")
        v = el_que_es(yo, pid)
        if errores := falta_motivo(motivo):
            return uno(request, yo, pid, PeticionInvalida.estado, errores)
        try:
            if que in ("activar", "desactivar"):
                pedir(yo, "activar", pid, que == "activar", motivo=motivo)
            elif que == "editar":
                pedir(yo, "editar", pid, _datos(f, v["params"], v["local"]), base_url=f.texto("base_url").strip(), motivo=motivo)
            elif que == "credencial":
                pedir(yo, "guardar_credencial", pid, f.texto("credencial"), motivo=motivo)
            elif que == "borrar_credencial":
                pedir(yo, "borrar_credencial", pid, motivo=motivo)
            elif que == "privado":
                pedir(yo, "aceptar_privado", pid, confirmacion=f.texto("confirmacion").strip(), motivo=motivo)
            elif que == "retirar_privado":
                pedir(yo, "retirar_privado", pid, motivo=motivo)
            elif que in ("autorizar", "retirar"):              # es de la bóveda y consta en su registro
                vault_id = f.texto("boveda")
                if vault_id not in (web.todas() if que == "autorizar" else v["bovedas"]):
                    raise ConfiguracionInvalida("elige qué bóveda")
                web.ordenes_del_panel().autorizar_externo(yo, vault_id, pid, que == "autorizar", motivo)
            elif que == "probar":
                try:
                    aceptado = float(f.texto("coste"))
                except ValueError:
                    raise PeticionInvalida from None
                return uno(request, yo, pid, prueba=pedir(yo, "probar", pid, coste_aceptado_eur=aceptado, motivo=motivo))
            elif que == "baja":
                if f.texto("confirmacion").strip() != pid:
                    raise ConfiguracionInvalida("para quitarlo, escribe su nombre")
                pedir(yo, "baja", pid, motivo=motivo)
                return ir(PROVEEDORES, aviso="proveedor_quitado")
            else:
                raise PeticionInvalida
        except ErrorIntegracion as e:
            return uno(request, yo, pid, PeticionInvalida.estado, [dicho(e)])
        return ir(f"{PROVEEDORES}/{pid}", aviso="proveedor_cambiado")

    @app.get(USO, response_model=None)
    def uso(request: Request) -> Response:
        yo, por = quien(request), request.query_params.get("por") or "proveedor_id"
        if por not in AGRUPAR:
            raise PeticionInvalida
        dias, desde = periodo(request)
        momento = datetime.fromtimestamp(desde, timezone.utc) if desde is not None else None
        filtro = {"desde": momento.isoformat(timespec="seconds")} if momento is not None else {}
        # De una bóveda solo se da el consumo de días enteros ya terminados: con menos se sabría cuándo se procesa algo en ella.
        de_totales = {"desde": momento.date().isoformat()} if momento is not None and por == "vault_id" else filtro
        try:
            totales = pedir(yo, "resumen_uso", por=por, **de_totales)
            # Las llamadas una a una no van con el consumo por bóveda: comparando sumas se sabría de cuál es cada una.
            datos = {"disponible": True, "totales": totales, "ultimas": pedir(yo, "uso", limite=50, **filtro) if por != "vault_id" else [],
                     "nombres": web.nombres_de_bovedas(yo, {k for k in totales if k != "None"}) if por == "vault_id" else {}}
        except OrdenNoAplicable:
            datos = {"disponible": False}
        return web.pagina(request, "uso.html", por=por, agrupar=AGRUPAR, dias=dias, **datos)
