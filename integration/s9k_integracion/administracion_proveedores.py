"""Servicio de configuración de proveedores de IA, sin marco web (REQ-18; B07 lo expondrá).

Desarrollo nuevo sobre las ideas de `legacy/v3/data-engine/app/knowledge_v3/proveedores_ia.py@v3-archivada`
(`AlmacenProveedores`: alta, activación, borrado y asignación por función; `validar_opciones`;
`probar_conexion`) y de `legacy/v3/viewer/app/routers/proveedores_ia.py@v3-archivada` (`_auditar`).
Quien lo expone autentica y autoriza a la persona; aquí `actor` es su identificador para el registro.

Reglas que impone el código, no la pantalla:
- un proveedor nace desactivado, sin permiso para material `privado` y sin autorización de evaluación;
- los externos necesitan, además, que se permitan en general, límite de coste, credencial y selección
  expresa para una función: activarlo no basta. Sin selección, cada función usa solo proveedores locales;
- la credencial entra y no vuelve a salir: solo se ve si existe y sus últimos caracteres;
- cambiar a dónde se conecta un proveedor (dirección, tipo, local o protocolo) lo desactiva y anula su
  credencial, su permiso para `privado` y sus autorizaciones: no se heredan hacia otro destino;
- lo que se retira o cambia vale también para los conjuntos de proveedores ya construidos: antes de cada
  envío se consulta la configuración vigente, y la credencial va cifrada para su dirección y no otra;
- un modelo de Ollama que se ejecuta en la nube no es local, aunque el servidor sea propio;
- quien construye un conjunto dice para qué evaluación es o, expresamente, que no es para ninguna;
- la prueba de conexión solo se lanza a petición, con un texto fijo propio, y exige haber aceptado un
  importe que cubra el coste máximo declarado;
- cada cambio queda en el registro (quién, cuándo, qué), sin secretos. Si no se puede anotar, no se hace;
- un externo recibe material de una bóveda solo si está autorizado para ella (`autorizar_boveda`); cambiar su
  destino anula también estas autorizaciones. «Solo local» es `permitir_externos(actor, False)`: ningún externo
  recibe nada, y la caída de un local no abre la puerta a ninguno (el relevo es solo hacia locales);
- historial de uso (`uso`, `resumen_uso`): cada llamada de un conjunto construido aquí, y cada prueba de
  conexión, deja quién, bóveda, tarea, modelo, tokens y coste; nunca textos.

Directorio (del despliegue, fuera del repositorio, 0700): `proveedores.json`, `credenciales.json`,
`auditoria.jsonl`, `uso.db` (historial de uso) y un libro de coste por proveedor. La baja conserva el libro: dar de alta otra vez el
mismo identificador no pone el gasto a cero.
"""
from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import math
import os
import re
import time
import urllib.request
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from pydantic import ValidationError

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.ids import VAULT_ID_PATTERN
from s9k_contrato.proveedores import Capability, FinishReason, GenerationRequest, ProviderConfig, ProviderKind

from . import http_seguro
from .credenciales import AlmacenCredenciales, validar_credencial
from .embeddings import ConfigEmbeddings
from .errores import (ConfiguracionInvalida, CosteAgotado, DestinoNoPermitido, EnvioNoPermitido, ErrorIntegracion,
                      ParadaFinal)
from .externos import (MODELO_RE, OpenAICompatibleEmbeddings, limite_desde_proveedor, validar_url_base)
from .generacion import exigir_modelo_local, exigir_nombre_local
from .nativos import GENERATIVOS, protocolo_de
from .politica import EVALUACIONES, PoliticaSalida
from .proveedores import CAPACIDAD, FUNCIONES_GENERATIVAS, ConjuntoProveedores, Funcion, construir_proveedores
from .seguridad import buscar_secretos
from .trazas import Traza
from .uso import HistorialUso

#: Ajustes de partida por servicio para el formulario: solo protocolo y forma de la petición (según la
#: documentación oficial consultada el 23-12-2026). Modelo y precios los pone siempre el administrador.
PERFILES: dict[str, dict[str, Any]] = {
    "openai": {"base_url": "https://api.openai.com/v1",
               "params": {"protocolo": "openai", "formato_json": "json_schema", "param_limite": "max_completion_tokens",
                          "enviar_temperatura": False, "sin_almacenar": True}},
    "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1",
               "params": {"protocolo": "openai", "formato_json": "ninguno"}},
    "anthropic": {"base_url": "https://api.anthropic.com/v1", "params": {"protocolo": "anthropic"}},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta", "params": {"protocolo": "gemini"}},
    "compatible": {"base_url": "", "params": {"protocolo": "openai", "formato_json": "json_object"}},
}


def _opcion(*valores: str):
    return lambda v: isinstance(v, str) and v in valores


def _numero(minimo: float, maximo: float, entero: bool = False):
    def f(v: Any) -> bool:
        return (isinstance(v, int if entero else (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) and minimo <= v <= maximo)
    return f


def _texto(patron: str):
    return lambda v: isinstance(v, str) and re.fullmatch(patron, v) is not None


#: Únicos parámetros admitidos y su forma. Uno desconocido se rechaza: podría llevar una credencial.
PARAMS_ADMITIDOS = {
    "timeout_s": _numero(1, 7200), "num_ctx": _numero(512, 2_000_000, True), "seed": _numero(0, 2**31, True),
    "keep_alive": _texto(r"-1|0|[0-9]{1,6}[smh]?"), "concurrency": _numero(1, 16, True),
    "max_retries": _numero(0, 5, True), "version": _texto(r"[\w.:-]{1,80}"), "digest": _texto(r"[\w.:-]{1,80}"),
    "input_type": _texto(r"[a-z_]{1,30}"), "protocolo": _opcion(*GENERATIVOS),
    "formato_json": _opcion("json_object", "json_schema", "ninguno"), "estricto": lambda v: isinstance(v, bool),
    "param_limite": _opcion("max_tokens", "max_completion_tokens"),
    "enviar_temperatura": lambda v: isinstance(v, bool), "sin_almacenar": lambda v: isinstance(v, bool),
    "esfuerzo": _texto(r"[a-z]{1,12}"), "tokens_razonamiento": _numero(0, 200_000, True),
    "version_api": _texto(r"\d{4}-\d{2}-\d{2}"), "espacio_trabajo": _texto(r"[\w-]{1,80}"),
    "coste_max_eur": _numero(0, 1e6), "precio_entrada_eur_mtok": _numero(0, 1e6),
    "precio_salida_eur_mtok": _numero(0, 1e6), "max_llamadas": _numero(1, 10**9, True),
}
_EDITABLES = frozenset({"kind", "local", "capabilities", "model", "priority", "params"})
#: Cambiar esto es apuntar a otro sitio: lo concedido al destino anterior no vale para el nuevo.
_DESTINO = ("base_url", "kind", "local", "model", "protocolo", "espacio_trabajo")

#: Valor de `evaluacion` para el uso normal. Hay que decirlo: olvidarse no equivale a «no es evaluación».
NO_ES_EVALUACION = "no-es-evaluacion"

AVISO_PASARELA = ("Un servidor compatible propio puede ser una pasarela que reenvía a un servicio externo; aquí no se puede "
                  "detectar. Si lo es, no es local: recibiría material privado y reservado. Declárelo como externo.")
AVISO_OLLAMA = "No se pudo preguntar a Ollama si el modelo se ejecuta en la nube; se comprobará antes de cada envío."

_SISTEMA_PRUEBA = "Comprobación técnica de conexión."
_TEXTO_PRUEBA = 'Responde exactamente con el objeto JSON {"ok": true}.'
_ESQUEMA_PRUEBA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
                   "additionalProperties": False}
_SALIDA_PRUEBA = 256
#: Lo que un servicio puede añadir por su cuenta a la entrada (instrucciones del esquema, plantilla).
_MARGEN_ENTRADA_PRUEBA = 1000


def _ref(pid: str) -> str:
    return f"proveedor-{pid}"


def _destino(x: Mapping[str, Any]) -> list[Any]:
    """`x`: la configuración con su `base_url`."""
    return [x.get(k, x["params"].get(k)) for k in _DESTINO]


def _huella(ficha: dict) -> list[Any]:
    """Lo que un conjunto ya construido lleva dentro y no puede quedarse viejo. De un externo, también los
    parámetros (límite de coste, precios); a uno local, un ajuste no le corta un trabajo de horas."""
    c = ficha["config"]
    return _destino({**c, "base_url": ficha["base_url"]}) + ([] if c["local"] else [c["params"]])


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AdministracionProveedores:
    def __init__(self, directorio: Path | str, *, env: Mapping[str, str] | None = None) -> None:
        self.directorio = Path(directorio)
        self.directorio.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.credenciales = AlmacenCredenciales(self.directorio / "credenciales.json", env=env)
        self._estado = self.directorio / "proveedores.json"
        self._auditoria = self.directorio / "auditoria.jsonl"
        self._efectos: list[Callable[[], Any]] = []
        self._historial: HistorialUso | None = None

    @property
    def historial(self) -> HistorialUso:
        """Se crea al usarlo por primera vez (0600, en el directorio de proveedores)."""
        if self._historial is None:
            self._historial = HistorialUso(self.directorio / "uso.db")
        return self._historial

    # ------------------------------------------------------------------ estado y registro
    def _leer(self) -> dict[str, Any]:
        if not self._estado.exists():
            return {"version": 1, "externos_permitidos": False, "proveedores": {}, "seleccion": {}}
        try:
            d = json.loads(self._estado.read_text(encoding="utf-8"))
            if d["version"] != 1:
                raise ValueError
            return d
        except (OSError, ValueError, KeyError, TypeError):
            raise ConfiguracionInvalida("la configuración de proveedores no se puede leer") from None

    @staticmethod
    def _abrir_privado(ruta: Path, modo: int):
        return os.fdopen(os.open(ruta, os.O_WRONLY | os.O_CREAT | modo, 0o600), "w", encoding="utf-8")

    @contextmanager
    def _cambio(self, actor: str, accion: str, pid: str | None = None) -> Iterator[tuple[dict, dict]]:
        """Un cambio completo o ninguno. El cuerpo valida, modifica el estado y anota en `detalle` lo que
        cambió. Lo que toca otros ficheros se deja en `self._efectos` y ocurre después de quedar anotado."""
        actor = (actor or "").strip()
        if not actor or len(actor) > 120 or buscar_secretos(actor):
            raise ConfiguracionInvalida("falta un identificador válido de quien hace el cambio")
        with self._abrir_privado(self.directorio / ".cerrojo", 0) as cerrojo:
            fcntl.flock(cerrojo, fcntl.LOCK_EX)
            d, detalle, self._efectos = self._leer(), {}, []
            yield d, detalle
            entrada = {"momento": _ahora(), "actor": actor, "accion": accion, "proveedor": pid, "detalle": detalle}
            self._anotar(entrada)
            try:
                for efecto in self._efectos:
                    efecto()
                tmp = self._estado.with_suffix(".tmp")
                with self._abrir_privado(tmp, os.O_TRUNC) as f:
                    json.dump(d, f, ensure_ascii=False, indent=1)
                tmp.replace(self._estado)
            except BaseException:
                self._anotar({**entrada, "accion": f"{accion}_fallida", "detalle": {}})
                raise

    def _anotar(self, entrada: dict[str, Any]) -> None:
        if buscar_secretos(entrada):     # algo con forma de credencial en un campo libre: no se copia
            entrada = {**entrada, "detalle": "omitido: contenía algo con forma de credencial"}
        with self._abrir_privado(self._auditoria, os.O_APPEND) as f:
            f.write(json.dumps(entrada, ensure_ascii=False) + "\n")

    def auditoria(self, limite: int = 100) -> list[dict[str, Any]]:
        """Los últimos cambios, el más reciente primero."""
        if not self._auditoria.exists():
            return []
        lineas = self._auditoria.read_text(encoding="utf-8").splitlines()
        return [json.loads(x) for x in reversed(lineas[-max(1, limite):])]

    @staticmethod
    def _ficha(d: dict, pid: str) -> dict[str, Any]:
        if pid not in d["proveedores"]:
            raise ConfiguracionInvalida("no existe ese proveedor")
        return d["proveedores"][pid]

    @staticmethod
    def _cfg(ficha: dict) -> ProviderConfig:
        return ProviderConfig.model_validate(ficha["config"])

    # ------------------------------------------------------------------ validación
    @staticmethod
    def _validar(datos: dict[str, Any], base_url: str) -> tuple[ProviderConfig, str]:
        params = datos.get("params") or {}
        for k, v in params.items():
            if k not in PARAMS_ADMITIDOS:
                raise ConfiguracionInvalida("parámetro no admitido (las credenciales se guardan aparte)")
            if not PARAMS_ADMITIDOS[k](v):
                raise ConfiguracionInvalida(f"valor no válido para {k}")
        if not MODELO_RE.fullmatch(str(datos.get("model") or "")) or ".." in datos["model"]:
            raise ConfiguracionInvalida("nombre de modelo no válido")
        if buscar_secretos({"datos": datos, "url": base_url}):
            raise ConfiguracionInvalida("la configuración contiene algo con forma de credencial: guárdela aparte")
        try:
            cfg = ProviderConfig.model_validate(datos)
        except ValidationError as exc:      # sin repetir los valores recibidos
            campos = sorted({str(e["loc"][0]) if e["loc"] else "combinación de campos" for e in exc.errors()})
            raise ConfiguracionInvalida("configuración no válida: " + ", ".join(campos)) from None
        if cfg.kind == ProviderKind.local_en_proceso:
            if base_url:
                raise ConfiguracionInvalida("un proveedor en proceso no tiene dirección")
            return cfg, ""
        if cfg.local:
            exigir_nombre_local(cfg.model)
        base_url = validar_url_base(base_url)
        http_seguro.comprobar_destino(base_url, local=cfg.local)
        if cfg.kind == ProviderKind.ollama:
            if not cfg.local:
                raise ConfiguracionInvalida("Ollama solo se admite como servicio local")
            if "num_ctx" not in params:
                raise ConfiguracionInvalida("falta num_ctx (debe ser explícito)")
        elif not cfg.local:
            limite_desde_proveedor(cfg)
        return cfg, base_url

    @staticmethod
    def _exigir_modelo_propio(cfg: ProviderConfig, url: str) -> bool:
        """Pregunta a Ollama si el modelo es remoto y lo rechaza. False: no se pudo preguntar."""
        if cfg.kind != ProviderKind.ollama:
            return True
        try:
            with http_seguro.abrir_local(urllib.request.Request(url + "/api/tags"), timeout=5) as resp:
                datos = json.loads(http_seguro.leer_acotado(resp, 4 * 1024 * 1024, deadline=time.monotonic() + 5))
            exigir_modelo_local(cfg.model, datos)
        except DestinoNoPermitido:
            raise
        except (ErrorIntegracion, OSError, http.client.HTTPException, ValueError, RecursionError):
            return False
        return True

    # ------------------------------------------------------------------ consulta
    def listar(self) -> list[dict[str, Any]]:
        d = self._leer()
        return [self._vista(d, pid) for pid in sorted(d["proveedores"])]

    def ver(self, pid: str) -> dict[str, Any]:
        d = self._leer()
        self._ficha(d, pid)
        return self._vista(d, pid)

    def _vista(self, d: dict, pid: str) -> dict[str, Any]:
        f = d["proveedores"][pid]
        cfg = self._cfg(f)
        existe = self.credenciales.existe(cfg.secret_ref)
        v = {**cfg.model_dump(mode="json", exclude={"secret_ref"}), "base_url": f["base_url"],
             "credencial": {"existe": existe, "pista": self.credenciales.pista(cfg.secret_ref, f["base_url"]) if existe else None},
             "privado": f["privado"], "evaluaciones": f["evaluaciones"], "bovedas": sorted(f.get("bovedas", [])),
             "coste": None,
             "avisos": [AVISO_PASARELA] if cfg.local and cfg.kind == ProviderKind.openai_compatible else [],
             "funciones": sorted(k for k, ids in d["seleccion"].items() if pid in ids)}
        if not cfg.local:
            try:
                c = limite_desde_proveedor(cfg, self.directorio)
            except ConfiguracionInvalida as exc:      # libro ilegible: no se puede usar, pero sí ver y corregir
                return {**v, "coste": {"error": str(exc)}}
            v["coste"] = {"tope_eur": c.tope_eur, "gastado_eur": c.gastado_eur,
                          "restante_eur": max(0.0, c.tope_eur - c.gastado_eur),
                          "llamadas": c.llamadas, "max_llamadas": c.max_llamadas}
        return v

    def configuracion(self, pid: str) -> ProviderConfig:
        return self._cfg(self._ficha(self._leer(), pid))

    def ajustes(self) -> dict[str, Any]:
        d = self._leer()
        return {"externos_permitidos": d["externos_permitidos"], "solo_local": d["externos_permitidos"] is not True,
                "seleccion": d["seleccion"]}

    # ------------------------------------------------------------------ cambios
    def alta(self, actor: str, datos: Mapping[str, Any], *, base_url: str = "") -> dict[str, Any]:
        """Crea un proveedor **desactivado**. Los permisos y la credencial se dan después, uno a uno."""
        ajenos = set(datos) - _EDITABLES - {"provider_id"}
        if ajenos:
            raise ConfiguracionInvalida("campos no admitidos en el alta: los permisos y la credencial van aparte")
        pid = str(datos.get("provider_id") or "")
        cfg, url = self._validar({**datos, "enabled": False, "allows_private_data": False,
                                  "secret_ref": None}, base_url)
        comprobado = self._exigir_modelo_propio(cfg, url)
        with self._cambio(actor, "alta", pid) as (d, detalle):
            if pid in d["proveedores"]:
                raise ConfiguracionInvalida("ya existe un proveedor con ese identificador")
            self._efectos.append(lambda: self.credenciales.borrar(_ref(pid)))     # restos de una baja interrumpida
            d["proveedores"][pid] = {"config": cfg.model_dump(mode="json"), "base_url": url, "privado": None,
                                     "evaluaciones": {}, "bovedas": []}
            detalle.update(config=cfg.model_dump(mode="json", exclude={"secret_ref"}), base_url=url)
        return self._con_aviso(pid, comprobado)

    def _con_aviso(self, pid: str, comprobado: bool) -> dict[str, Any]:
        v = self.ver(pid)
        return v if comprobado else {**v, "avisos": [*v["avisos"], AVISO_OLLAMA]}

    def editar(self, actor: str, pid: str, cambios: Mapping[str, Any], *, base_url: str | None = None) -> dict[str, Any]:
        """Cambia los campos dados (`params` se sustituye entero)."""
        if set(cambios) - _EDITABLES:
            raise ConfiguracionInvalida("campos no editables: los permisos y la credencial van aparte")
        with self._cambio(actor, "edicion", pid) as (d, detalle):
            f = self._ficha(d, pid)
            antes = {**f["config"], "base_url": f["base_url"]}
            datos = {**f["config"], **cambios}
            cfg, url = self._validar(datos, f["base_url"] if base_url is None else base_url)
            comprobado = self._exigir_modelo_propio(cfg, url)
            despues = {**cfg.model_dump(mode="json"), "base_url": url}
            if _destino(antes) != _destino(despues):
                self._anular_concesiones(f, pid)
                despues.update(enabled=False, allows_private_data=False, secret_ref=None)
                detalle["concesiones_anuladas"] = True
            f["config"] = {k: v for k, v in despues.items() if k != "base_url"}
            f["base_url"] = url
            self._comprobar_seleccion(d)
            detalle["cambios"] = {k: [antes[k], despues[k]] for k in antes if antes[k] != despues[k]}
        return self._con_aviso(pid, comprobado)

    def _anular_concesiones(self, f: dict, pid: str) -> None:
        self._efectos.append(lambda: self.credenciales.borrar(_ref(pid)))
        f.update(privado=None, evaluaciones={}, bovedas=[])

    def baja(self, actor: str, pid: str) -> None:
        with self._cambio(actor, "baja", pid) as (d, detalle):
            self._anular_concesiones(self._ficha(d, pid), pid)
            del d["proveedores"][pid]
            quitadas = [k for k, ids in d["seleccion"].items() if pid in ids]
            d["seleccion"] = {k: r for k, ids in d["seleccion"].items() if (r := [i for i in ids if i != pid])}
            detalle["funciones_sin_el"] = quitadas

    def permitir_externos(self, actor: str, permitir: bool) -> None:
        with self._cambio(actor, "externos_permitidos") as (d, detalle):
            detalle["cambios"] = {"externos_permitidos": [d["externos_permitidos"], permitir is True]}
            d["externos_permitidos"] = permitir is True

    def activar(self, actor: str, pid: str, activo: bool) -> dict[str, Any]:
        with self._cambio(actor, "activacion" if activo else "desactivacion", pid) as (d, _):
            f = self._ficha(d, pid)
            cfg = self._cfg(f)
            if activo:
                self._exigir_modelo_propio(cfg, f["base_url"])
            if activo and not cfg.local:
                limite_desde_proveedor(cfg, self.directorio)
                if not d["externos_permitidos"]:
                    raise ConfiguracionInvalida("los proveedores externos no están permitidos en esta instalación")
                if not self.credenciales.existe(cfg.secret_ref):
                    raise ConfiguracionInvalida("falta la credencial del proveedor")
            f["config"]["enabled"] = activo is True
        return self.ver(pid)

    def guardar_credencial(self, actor: str, pid: str, valor: str) -> dict[str, Any]:
        """La guarda cifrada. No se devuelve ni se registra, ni entera ni en parte."""
        with self._cambio(actor, "credencial_guardada", pid) as (d, _):
            f = self._ficha(d, pid)
            if self._cfg(f).kind != ProviderKind.openai_compatible:
                raise ConfiguracionInvalida("este proveedor no usa credencial")
            validar_credencial(valor)
            f["config"]["secret_ref"] = _ref(pid)
            self._efectos.append(lambda: self.credenciales.guardar(_ref(pid), valor, f["base_url"]))
        return self.ver(pid)["credencial"]

    def borrar_credencial(self, actor: str, pid: str) -> None:
        with self._cambio(actor, "credencial_borrada", pid) as (d, _):
            f = self._ficha(d, pid)
            f["config"]["secret_ref"] = None
            if not self._cfg(f).local:
                f["config"]["enabled"] = False
            self._efectos.append(lambda: self.credenciales.borrar(_ref(pid)))

    def aceptar_privado(self, actor: str, pid: str, *, confirmacion: str) -> None:
        """Acepta que ESTE externo reciba material `privado`. Se confirma repitiendo su identificador.
        `reservado` no se puede autorizar por ninguna vía."""
        with self._cambio(actor, "privado_aceptado", pid) as (d, _):
            f = self._ficha(d, pid)
            if self._cfg(f).local:
                raise ConfiguracionInvalida("solo procede para proveedores externos")
            if confirmacion != pid:
                raise ConfiguracionInvalida("la aceptación debe confirmarse con el identificador del proveedor")
            f["config"]["allows_private_data"] = True
            f["privado"] = {"actor": actor.strip(), "momento": _ahora()}

    def retirar_privado(self, actor: str, pid: str) -> None:
        with self._cambio(actor, "privado_retirado", pid) as (d, _):
            f = self._ficha(d, pid)
            f["config"]["allows_private_data"] = False
            f["privado"] = None

    def autorizar_en_evaluacion(self, actor: str, pid: str, evaluacion: str, *, referencia: str) -> None:
        """Registra la autorización expresa del propietario para un proveedor y una evaluación concreta.
        `referencia`: dónde consta esa autorización (p. ej. el identificador de la decisión)."""
        if evaluacion not in EVALUACIONES or not (referencia or "").strip() or len(referencia) > 200:
            raise ConfiguracionInvalida("hacen falta el nombre de la evaluación y la referencia de la autorización")
        with self._cambio(actor, "evaluacion_autorizada", pid) as (d, detalle):
            f = self._ficha(d, pid)
            if self._cfg(f).local or buscar_secretos(referencia):
                raise ConfiguracionInvalida("solo procede para proveedores externos y con una referencia válida")
            f["evaluaciones"][evaluacion] = {"actor": actor.strip(), "momento": _ahora(), "referencia": referencia.strip()}
            detalle.update(evaluacion=evaluacion, referencia=referencia.strip())

    def retirar_de_evaluacion(self, actor: str, pid: str, evaluacion: str) -> None:
        with self._cambio(actor, "evaluacion_retirada", pid) as (d, detalle):
            self._ficha(d, pid)["evaluaciones"].pop(evaluacion, None)
            detalle["evaluacion"] = evaluacion

    def autorizar_boveda(self, actor: str, pid: str, vault_id: str) -> None:
        """Este externo puede recibir material de ESA bóveda (con las demás reglas: privado, evaluación, coste)."""
        self._bovedas(actor, pid, vault_id, poner=True)

    def retirar_boveda(self, actor: str, pid: str, vault_id: str) -> None:
        self._bovedas(actor, pid, vault_id, poner=False)

    def _bovedas(self, actor: str, pid: str, vault_id: str, *, poner: bool) -> None:
        if not isinstance(vault_id, str) or not re.fullmatch(VAULT_ID_PATTERN, vault_id):
            raise ConfiguracionInvalida("identificador de bóveda no válido")
        with self._cambio(actor, "boveda_autorizada" if poner else "boveda_retirada", pid) as (d, detalle):
            f = self._ficha(d, pid)
            if poner and self._cfg(f).local:
                raise ConfiguracionInvalida("solo procede para proveedores externos: un local recibe todo")
            actuales = set(f.get("bovedas", []))
            f["bovedas"] = sorted(actuales | {vault_id} if poner else actuales - {vault_id})
            detalle["vault_id"] = vault_id

    def seleccionar(self, actor: str, seleccion: Mapping[str, Sequence[str]]) -> None:
        """Proveedores por función, en orden (lista vacía = quitar la selección). Las funciones no citadas
        no cambian. El contrato tiene un solo puerto de generación: sus cuatro funciones van juntas."""
        with self._cambio(actor, "seleccion") as (d, detalle):
            nueva = dict(d["seleccion"])
            for k, ids in seleccion.items():
                try:
                    f = Funcion(k)
                except ValueError:
                    raise ConfiguracionInvalida("función desconocida") from None
                if ids:
                    nueva[f.value] = list(dict.fromkeys(ids))
                else:
                    nueva.pop(f.value, None)
            detalle["cambios"] = {k: [d["seleccion"].get(k), nueva.get(k)] for k in {*d["seleccion"], *nueva}
                                  if d["seleccion"].get(k) != nueva.get(k)}
            d["seleccion"] = nueva
            self._comprobar_seleccion(d)

    def _comprobar_seleccion(self, d: dict) -> None:
        sel = d["seleccion"]
        for k, ids in sel.items():
            for n, pid in enumerate(ids):
                cfg = self._cfg(self._ficha(d, pid))
                if CAPACIDAD[Funcion(k)] not in cfg.capabilities:
                    raise ConfiguracionInvalida(f"{k}: {pid} no declara esa capacidad")
                if n and not cfg.local:
                    raise ConfiguracionInvalida(f"{k}: un externo solo puede ser la primera opción, nunca un relevo")
        if len({tuple(sel.get(f.value, ())) for f in FUNCIONES_GENERATIVAS}) > 1:
            raise ConfiguracionInvalida("entidades, relaciones, atributos y eventos deben usar los mismos proveedores")

    # ------------------------------------------------------------------ uso
    def politica(self, evaluacion: str) -> PoliticaSalida:
        """La política guardada en este momento, para `evaluacion` (B02.4, H1, H2) o `NO_ES_EVALUACION`."""
        return self._politica(self._leer(), evaluacion)

    @staticmethod
    def _politica(d: dict, evaluacion: str) -> PoliticaSalida:
        if evaluacion != NO_ES_EVALUACION and evaluacion not in EVALUACIONES:
            raise ConfiguracionInvalida("hay que decir para qué evaluación es (B02.4, H1, H2) o que no es ninguna")
        es_evaluacion = evaluacion != NO_ES_EVALUACION
        fichas = d["proveedores"]
        return PoliticaSalida(
            externos_permitidos=d["externos_permitidos"] is True,
            privado_autorizado=frozenset(p for p, f in fichas.items() if f["privado"]),
            modo_evaluacion=es_evaluacion, evaluacion=evaluacion if es_evaluacion else "",
            autorizados_en_evaluacion=frozenset(p for p, f in fichas.items() if evaluacion in f["evaluaciones"]),
            bovedas_autorizadas={p: frozenset(f.get("bovedas", [])) for p, f in fichas.items()})

    def huella_configuracion(self) -> str:
        """Cambia con cualquier cambio guardado de la configuración: quien tiene un conjunto construido sabe así que
        debe construirlo otra vez (el worker, entre trabajos)."""
        try:
            return hashlib.sha256(self._estado.read_bytes()).hexdigest()
        except FileNotFoundError:
            return ""

    def _seleccion(self, d: dict) -> dict[str, list[str]]:
        """Selección efectiva por función: la explícita o, si no la hay, los locales activos por prioridad."""
        cfgs = [self._cfg(f) for f in d["proveedores"].values()]
        locales = sorted((c for c in cfgs if c.local and c.enabled), key=lambda c: (c.priority, c.provider_id))
        return {f.value: d["seleccion"].get(f.value) or [c.provider_id for c in locales if CAPACIDAD[f] in c.capabilities]
                for f in Funcion}

    def _revalidador(self, d: dict, evaluacion: str, del_despliegue: ProviderConfig | None = None,
                     ) -> Callable[[PrivacyClass, ProviderConfig], str | None]:
        """Para cada envío de un conjunto ya construido: ¿sigue siendo el mismo proveedor, sigue elegido (un externo
        quitado de una función que tenía no recibe nada más, ni en el trabajo en curso) y está permitido?
        `del_despliegue`: el modelo en proceso que no tiene ficha guardada (`_embeddings_del_despliegue`)."""
        construido = {p: _huella(f) for p, f in d["proveedores"].items()}
        elegido = self._seleccion(d)

        def funciones(sel: dict[str, list[str]], pid: str) -> set[str]:
            return {k for k, ids in sel.items() if pid in ids}

        def revalidar(privacy: PrivacyClass, cfg: ProviderConfig) -> str | None:
            try:
                actual = self._leer()
                if del_despliegue is not None and cfg == del_despliegue:
                    return self._politica(actual, evaluacion).motivo_rechazo(privacy, cfg)
                ficha = actual["proveedores"].get(cfg.provider_id)
                if ficha is None or _huella(ficha) != construido.get(cfg.provider_id):
                    return "proveedor_cambiado_hay_que_volver_a_construir"
                if not cfg.local and funciones(elegido, cfg.provider_id) - funciones(self._seleccion(actual),
                                                                                     cfg.provider_id):
                    return "proveedor_quitado_de_la_seleccion"
                return self._politica(actual, evaluacion).motivo_rechazo(privacy, self._cfg(ficha))
            except (ConfiguracionInvalida, ValidationError, KeyError, TypeError):
                return "configuracion_ilegible"
        return revalidar

    def _embeddings_del_despliegue(self, d: dict, seleccion: dict[str, list[str]],
                                   ) -> tuple[ConfigEmbeddings | None, ProviderConfig | None]:
        """El modelo de embeddings que declara la instalación (`S9K_E5_DIR`, `S9K_E5_REVISION`), y el proveedor en
        proceso que lo usa si nadie ha dado de alta ninguno. Aquí no se carga: solo se comprueba que está.

        Declarado y ausente es una parada, no un aviso: sin él la búsqueda de duplicados se quedaría en la vía
        textual sin que nadie lo supiera, y el fallo es de la instalación, igual para todos los documentos."""
        ruta = os.environ.get("S9K_E5_DIR")
        if not ruta:
            return None, None
        elegidos = [self._cfg(d["proveedores"][p]) for p in seleccion[Funcion.embeddings.value] if p in d["proveedores"]]
        if elegidos and all(c.kind != ProviderKind.local_en_proceso for c in elegidos):
            return None, None                                # una persona ha elegido otro servicio de embeddings
        if not os.access(Path(ruta) / "modules.json", os.R_OK):
            raise ParadaFinal("embeddings_no_disponibles: S9K_E5_DIR está definida, pero en ese directorio no hay un "
                              "modelo de embeddings que este proceso pueda leer (falta modules.json)")
        cfg = ConfigEmbeddings(ruta_local=ruta, revision=os.environ.get("S9K_E5_REVISION") or None, licencia="MIT",
                               obligatorio=True)
        if elegidos:
            return cfg, None
        pid = "st-local"
        while pid in d["proveedores"]:
            pid += "-e5"
        return cfg, ProviderConfig(provider_id=pid, kind="local_en_proceso", local=True, capabilities=["embeddings"],
                                   model=cfg.modelo)

    def construir(self, *, evaluacion: str, **opciones: Any) -> ConjuntoProveedores:
        """El `ProviderSet` de la configuración guardada, para `evaluacion` (B02.4, H1, H2) o
        `NO_ES_EVALUACION`. `opciones`: las de `construir_proveedores` que son
        de la ejecución (embeddings, traza, presupuesto, respuestas…). Cada llamada queda en el historial de uso.
        Sin `embeddings`, los que declara la instalación (`S9K_E5_DIR`); se cargan al usarlos por primera vez."""
        d = self._leer()
        traza = opciones.pop("traza", None) or Traza()
        if traza.historial is None:
            traza.historial = self.historial
        politica = self._politica(d, evaluacion)
        cfgs = [self._cfg(f) for f in d["proveedores"].values()]
        for c in cfgs:
            if c.enabled:
                self._exigir_modelo_propio(c, d["proveedores"][c.provider_id]["base_url"])
        # Selección explícita para todas las funciones: un externo activo pero no elegido nunca entra por prioridad.
        seleccion = self._seleccion(d)
        del_despliegue = None
        if opciones.get("embeddings") is None:
            opciones["embeddings"], del_despliegue = self._embeddings_del_despliegue(d, seleccion)
            if del_despliegue is not None:
                cfgs.append(del_despliegue)
                seleccion[Funcion.embeddings.value] = [del_despliegue.provider_id]
        politica = replace(politica, revalidar=self._revalidador(d, evaluacion, del_despliegue))
        return construir_proveedores(
            cfgs, endpoints={p: f["base_url"] for p, f in d["proveedores"].items() if f["base_url"]},
            politica=politica, seleccion=seleccion, credenciales=self.credenciales,
            libros_coste=self.directorio, traza=traza, **opciones)

    # ------------------------------------------------------------------ prueba de conexión
    def coste_maximo_prueba(self, pid: str) -> dict[str, Any]:
        """Lo que podría costar la prueba, sin conectar. Se enseña antes de pedir la confirmación."""
        cfg = self._cfg(self._ficha(self._leer(), pid))
        entrada = (len((_SISTEMA_PRUEBA + _TEXTO_PRUEBA + json.dumps(_ESQUEMA_PRUEBA)).encode("utf-8"))
                   + _MARGEN_ENTRADA_PRUEBA)     # como mucho un token por byte
        salida = _SALIDA_PRUEBA + int(cfg.params.get("tokens_razonamiento", 0))
        coste = 0.0 if cfg.local else limite_desde_proveedor(cfg).coste(entrada, salida)
        return {"proveedor": pid, "externo": not cfg.local, "llamadas": 1, "tokens_entrada_max": entrada,
                "tokens_salida_max": salida, "coste_max_eur": coste}

    def probar(self, actor: str, pid: str, *, coste_aceptado_eur: float) -> dict[str, Any]:
        """UNA llamada con texto fijo propio (nada del proyecto). Vale con el proveedor aún desactivado."""
        previsto = self.coste_maximo_prueba(pid)
        if not _numero(0, 1e6)(coste_aceptado_eur) or coste_aceptado_eur < previsto["coste_max_eur"]:
            raise ConfiguracionInvalida("el importe aceptado no cubre el coste máximo de la prueba")
        # La única petición sin bóveda que admite la política: la de esta prueba, con su texto fijo propio.
        politica = replace(self.politica(NO_ES_EVALUACION), prueba_de_conexion=True)
        with self._cambio(actor, "prueba_de_conexion", pid) as (d, detalle):
            f = self._ficha(d, pid)
            cfg = self._cfg(f).model_copy(update={"enabled": True})
            motivo = politica.motivo_rechazo(PrivacyClass.publico, cfg)
            if motivo:
                raise EnvioNoPermitido(f"{pid}: {motivo}")
            if cfg.kind == ProviderKind.local_en_proceso:
                raise ConfiguracionInvalida("un proveedor en proceso no tiene conexión que probar")
            coste = None if cfg.local else limite_desde_proveedor(cfg, self.directorio)
            if coste is not None and coste.gastado_eur + previsto["coste_max_eur"] > coste.tope_eur:
                raise CosteAgotado("la prueba no cabe en lo que queda del límite de coste")
            detalle.update(coste_max_eur=previsto["coste_max_eur"])
        r = self._llamar_prueba(cfg, f["base_url"], politica, coste, previsto)
        with self._cambio(actor, "resultado_de_prueba", pid) as (_, detalle):
            detalle.update(ok=r["ok"], error=r["error"], coste_eur=r["coste_eur"])
        self.historial.anotar(momento=_ahora(), quien=actor.strip(), funcion="prueba_de_conexion",
                              tarea="prueba_de_conexion", proveedor_id=pid, local=cfg.local, modelo=cfg.model,
                              privacidad=PrivacyClass.publico.value, estado="enviada" if r["ok"] else "error",
                              codigo=r["error"], tokens_entrada=r["tokens_entrada"], tokens_salida=r["tokens_salida"],
                              coste_eur=r["coste_eur"], pared_s=0.0)
        return r

    def modelos_locales(self) -> list[dict[str, Any]]:
        """Los Ollama activados, para preguntarles con `modelo_contesta`. Sin conectar con ninguno."""
        return [{"proveedor_id": pid, "modelo": cfg.model} for pid, f in sorted(self._leer()["proveedores"].items())
                for cfg in [self._cfg(f)] if cfg.enabled and cfg.local and cfg.kind == ProviderKind.ollama]

    def modelo_contesta(self, proveedor_id: str) -> dict[str, Any]:
        """Si contesta ese Ollama y tiene su modelo. No lo carga ni anota nada; a uno externo no se le pregunta."""
        if proveedor_id not in {x["proveedor_id"] for x in self.modelos_locales()}:
            raise ConfiguracionInvalida("no es un modelo local activado")
        f = self._leer()["proveedores"][proveedor_id]
        r = self._probar_ollama(self._cfg(f), f["base_url"])
        return {"contesta": bool(r.get("ok")), "error": r.get("error")}

    # ------------------------------------------------------------------ historial de uso
    def uso(self, **filtros: Any) -> list[dict[str, Any]]:
        """Últimas llamadas (`HistorialUso.consultar`: vault_id, proveedor_id, quien, desde, hasta, limite)."""
        return self.historial.consultar(**filtros)

    def resumen_uso(self, **filtros: Any) -> dict[str, dict[str, Any]]:
        """Totales agrupados (`HistorialUso.resumen`: por, vault_id, proveedor_id, desde, hasta)."""
        return self.historial.resumen(**filtros)

    def _llamar_prueba(self, cfg: ProviderConfig, url: str, politica: PoliticaSalida, coste, previsto) -> dict[str, Any]:
        out = {"ok": False, "salida_completa": False, "error": None, "modelo": None, "tokens_entrada": 0,
               "tokens_salida": 0, "coste_eur": 0.0, "coste_max_eur": previsto["coste_max_eur"]}
        if cfg.kind == ProviderKind.ollama:
            return {**out, **self._probar_ollama(cfg, url)}
        genera = next((c for c in cfg.capabilities if c in (Capability.generacion, Capability.verificacion)), None)
        gastado = coste.gastado_eur if coste is not None else 0.0
        comunes = dict(base_url=url, credenciales=self.credenciales, politica=politica, coste=coste,
                       timeout_s=min(60.0, float(cfg.params.get("timeout_s", 60))))
        try:
            if genera is not None:
                m = GENERATIVOS[protocolo_de(cfg)](cfg, capability=genera, **comunes)
                r = m.generate(GenerationRequest(system=_SISTEMA_PRUEBA, prompt=_TEXTO_PRUEBA, json_schema=_ESQUEMA_PRUEBA,
                                                 max_tokens=_SALIDA_PRUEBA, privacy=PrivacyClass.publico))
                # Cortada por el límite (p. ej. razonando) también demuestra que la conexión funciona.
                out.update(ok=r.finish_reason != FinishReason.error, salida_completa=r.finish_reason == FinishReason.stop,
                           error=m.ultimo_error)
            elif Capability.embeddings in cfg.capabilities and protocolo_de(cfg) == "openai":
                r = OpenAICompatibleEmbeddings(cfg, **comunes).embed(["prueba"], PrivacyClass.publico)
                out.update(ok=True, salida_completa=True)
            else:
                raise ConfiguracionInvalida("no hay adaptador para las capacidades declaradas")
            out.update(modelo=r.model.model, tokens_entrada=r.usage.prompt_tokens, tokens_salida=r.usage.completion_tokens)
        except ErrorIntegracion as exc:
            out["error"] = f"{exc.codigo}: {exc}"
        if coste is not None:
            out["coste_eur"] = max(0.0, coste.gastado_eur - gastado)
        return out

    @staticmethod
    def _probar_ollama(cfg: ProviderConfig, url: str) -> dict[str, Any]:
        """Solo pregunta qué modelos hay: no carga ninguno ni compite con un trabajo en marcha."""
        try:
            with http_seguro.abrir_local(urllib.request.Request(url + "/api/tags"), timeout=10) as resp:
                datos = json.loads(http_seguro.leer_acotado(resp, 1024 * 1024, deadline=time.monotonic() + 10))
            exigir_modelo_local(cfg.model, datos)
        except ErrorIntegracion as exc:
            return {"error": f"{exc.codigo}: {exc}"}
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            return {"error": f"el servidor no responde como Ollama ({type(exc).__name__})"}
        return {"ok": True, "salida_completa": True, "modelo": cfg.model}
