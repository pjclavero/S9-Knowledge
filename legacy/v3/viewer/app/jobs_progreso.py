"""Progreso REAL de un trabajo de ingesta, curado para la web (carril D).

QUÉ ES
------
La ficha de un trabajo (`/jobs/{id}`) y la lista (`/jobs`) tienen que mostrar
el progreso y los resultados reales de cada procesamiento (PLAN_USABLE_V1 §0:
«mostrar el progreso y los resultados reales de cada procesamiento»). El
worker guarda ese progreso EN EL TRABAJO; este módulo lo lee y lo deja en una
forma fija que la plantilla sabe pintar.

DE DÓNDE SE LEE (sin inventar nada)
-----------------------------------
El bloque `progreso` se busca, en este orden, en:

1. la columna `progress_json` de la cola (`jobs.db`), que el worker
   actualiza MIENTRAS la ingesta por fragmentos corre (carril B,
   `data-engine/app/jobs/progreso.py`, formato v1);
2. la clave `progreso` del propio trabajo (dict o JSON);
3. `result.progreso` (el acuse que deja el handler al terminar: la misma
   foto v1 del último progreso publicado);
4. `result.resumen.progreso`.

El formato v1 del worker es ANIDADO (`fragmentos.hechos`,
`entidades.aplicadas`, `segundos_por_fragmento.medio`...); `aplanar_v1` lo
traduce a las claves planas de abajo sin inventar nada: lo que el worker
publica como `null` (p. ej. `aplicadas` cuando el acta no se pudo leer) sigue
siendo `None`, nunca «0».

Claves de la pantalla (si faltan, pinta «—»):

    fragmentos_hechos, fragmentos_total,
    entidades_propuestas, entidades_aplicadas,
    relaciones_propuestas, relaciones_aplicadas,
    en_revision, proveedor, modelo, segundos_por_fragmento, errores

Y el consumo del modelo (`CLAVES_DEL_MODELO`), del bloque `uso_del_modelo` del
progreso o, en un fragmento ya terminado, de `result.resumen`.

Respaldos que YA existen hoy en el trabajo, usados sólo si el bloque no trae
la clave: `provider`/`model` (columnas de la cola), `progress` (fracción
0..1 de la cola), `result.resumen.en_revision` (veredicto `REVIEW` real del
acuse) y `result.carencias` (códigos de lo que la corrida no pudo hacer).

POR LISTA BLANCA Y POR FORMA
----------------------------
Este bloque viaja también a quien NO es administración (la lista blanca de
`jobs_client._PUBLIC_JOB_FIELDS` incluye `progreso`), así que nada de texto
libre: números como números, proveedor y modelo sólo si tienen forma de
nombre de modelo, y de los errores sólo los CÓDIGOS con forma de código
estable. Un campo raro no se pinta: sale `None` y la plantilla dice «—».
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

#: Claves numéricas enteras del bloque.
CLAVES_ENTERAS = (
    "fragmentos_hechos", "fragmentos_total",
    "entidades_propuestas", "entidades_aplicadas",
    "relaciones_propuestas", "relaciones_aplicadas",
    "en_revision",
)

#: Todas las claves que la plantilla puede pintar (forma FIJA de la salida).
CLAVES = CLAVES_ENTERAS + (
    "proveedor", "modelo", "segundos_por_fragmento",
)

#: Estados en los que el trabajo se está procesando: la pantalla se refresca.
ESTADOS_EN_CURSO = frozenset({
    "pending", "ready", "running", "processing", "transcribing", "extracting",
})

#: Estados de un trabajo que se cortó sin terminar: se ofrece reintentar (J-1).
ESTADOS_INTERRUMPIDOS = frozenset({"failed", "cancelled", "skipped"})

_FORMA_CODIGO = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
_FORMA_NUMERO = re.compile(r"[0-9]{1,9}")
#: Nombre de proveedor o de modelo: `qwen2.5:7b`, `meta/llama-3.3-70b-instruct`,
#: `Ollama local`. Sin barras iniciales (no una ruta), sin `..`, acotado.
_FORMA_NOMBRE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:@+\-/]{0,119}")


def _como_dict(valor: Any) -> Optional[dict]:
    if isinstance(valor, dict):
        return valor
    if isinstance(valor, str) and valor.strip().startswith("{"):
        try:
            leido = json.loads(valor)
        except (TypeError, ValueError):
            return None
        return leido if isinstance(leido, dict) else None
    return None


def _entero(valor: Any) -> Optional[int]:
    if isinstance(valor, bool) or valor is None:
        return None
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return None
    if isinstance(valor, float) and valor != numero:
        return None
    return numero if numero >= 0 else None


def _real(valor: Any) -> Optional[float]:
    if isinstance(valor, bool) or valor is None:
        return None
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if numero != numero or numero < 0 or numero in (float("inf"),):
        return None
    return round(numero, 2)


def _nombre(valor: Any) -> Optional[str]:
    if not isinstance(valor, str):
        return None
    texto = valor.strip()
    if ".." in texto or not _FORMA_NOMBRE.fullmatch(texto):
        return None
    return texto


def _codigos(valor: Any) -> list[str]:
    """Sólo CÓDIGOS con forma de código estable; nunca el texto que acompañe."""
    if not isinstance(valor, (list, tuple)):
        return []
    salida: list[str] = []
    for item in valor:
        codigo = item.get("code") if isinstance(item, dict) else item
        texto = str(codigo or "").strip()
        if _FORMA_CODIGO.fullmatch(texto) and texto not in salida:
            salida.append(texto)
    return salida


#: Claves del consumo del modelo (`uso_del_modelo`, `extraction/uso.py`).
CLAVES_DEL_MODELO = (
    "modelo_llamadas", "modelo_tokens_prompt", "modelo_tokens_generados",
    "modelo_contexto", "modelo_segundos_prompt", "modelo_segundos_generacion",
    "modelo_segundos_carga", "modelo_errores", "modelo_texto_recortado",
    "modelo_respuestas_cortadas", "modelo_partes_perdidas",
    "modelo_esperas_de_carga", "modelo_segundos_esperando_carga",
    "modelo_entidades_omitidas", "diagnosticos",
)


def _recuento(valor: Any, forma: "re.Pattern[str]") -> Optional[str]:
    """`{"TIMEOUT": 2}` -> `TIMEOUT ×2`. Solo claves con la forma pedida."""
    if not isinstance(valor, dict):
        return None
    partes = [f"{k} ×{_entero(v)}" for k, v in sorted(valor.items())
              if forma.fullmatch(str(k)) and _entero(v)]
    return ", ".join(partes) or None


def consumo_del_modelo(uso: Any, diagnosticos: Any = None) -> dict[str, Any]:
    """Lo que costó el modelo, con claves planas. Sin bloque, todo `None`.

    `modelo_contexto` es el `num_ctx` enviado; si aparece más de uno, el modelo
    se ha recargado entre medias. `modelo_tokens_prompt` son los tokens de
    prompt que el servidor dice haber EVALUADO: según su versión no cuenta lo
    que sirvió de caché.
    """
    salida: dict[str, Any] = {clave: None for clave in CLAVES_DEL_MODELO}
    salida["diagnosticos"] = _recuento(diagnosticos, _FORMA_CODIGO)
    if not isinstance(uso, dict):
        return salida

    def segundos(campo: str) -> Optional[int]:
        ms = _entero(uso.get(campo))
        return None if ms is None else round(ms / 1000)

    recortes = uso.get("recortes") if isinstance(uso.get("recortes"), dict) else {}
    salida.update({
        "modelo_llamadas": _entero(uso.get("llamadas")),
        "modelo_tokens_prompt": _entero(uso.get("tokens_prompt_evaluados")),
        "modelo_tokens_generados": _entero(uso.get("tokens_generados")),
        "modelo_contexto": _recuento(uso.get("contextos"), _FORMA_NUMERO),
        "modelo_segundos_prompt": segundos("prompt_eval_ms"),
        "modelo_segundos_generacion": segundos("eval_ms"),
        "modelo_segundos_carga": segundos("carga_ms"),
        "modelo_errores": _recuento(uso.get("errores"), _FORMA_CODIGO),
        "modelo_texto_recortado": _entero(recortes.get("episodios_con_texto_recortado", 0)),
        "modelo_respuestas_cortadas": _entero(recortes.get("respuestas_cortadas", 0)),
        "modelo_partes_perdidas": _entero(recortes.get("partes_perdidas", 0)),
        "modelo_esperas_de_carga": _entero(uso.get("esperas_de_carga", 0)),
        "modelo_segundos_esperando_carga": segundos("espera_de_carga_ms") or 0,
        "modelo_entidades_omitidas": sum(
            _entero(recortes.get(c, 0)) or 0
            for c in ("entidades_conocidas_omitidas", "entidades_del_documento_omitidas")),
    })
    return salida


def es_v1(bloque: Any) -> bool:
    """¿Es el formato ANIDADO que publica el worker (`jobs/progreso.py`)?"""
    return isinstance(bloque, dict) and (
        bloque.get("version") == 1 or isinstance(bloque.get("fragmentos"), dict))


def aplanar_v1(doc: dict) -> dict:
    """El progreso v1 del worker (anidado) con las claves planas de la web.

    Sólo traduce: un `null` del worker sigue siendo `None`. `en_revision` es
    lo que la política dejó a una persona (relaciones del acta) más las altas
    que esperan revisión de identidad; si ninguno de los dos se sabe, `None`.
    `segundos_por_fragmento` es la media; sin media, el último.
    """
    def sub(nombre: str) -> dict:
        valor = doc.get(nombre)
        return valor if isinstance(valor, dict) else {}

    fragmentos, entidades = sub("fragmentos"), sub("entidades")
    relaciones, segundos = sub("relaciones"), sub("segundos_por_fragmento")
    revision = [v for v in (_entero(relaciones.get("en_revision")),
                            _entero(entidades.get("en_revision_de_identidad")))
                if v is not None]
    medio = segundos.get("medio")
    return {
        "fragmentos_hechos": fragmentos.get("hechos"),
        "fragmentos_total": fragmentos.get("total"),
        "entidades_propuestas": entidades.get("propuestas"),
        "entidades_aplicadas": entidades.get("aplicadas"),
        "relaciones_propuestas": relaciones.get("propuestas"),
        "relaciones_aplicadas": relaciones.get("aplicadas"),
        "en_revision": sum(revision) if revision else None,
        "proveedor": doc.get("proveedor"),
        "modelo": doc.get("modelo"),
        "segundos_por_fragmento": medio if medio is not None else segundos.get("ultimo"),
        "errores": doc.get("errores"),
        "uso_del_modelo": doc.get("uso_del_modelo"),
    }


def _bloque_crudo(job: dict) -> Optional[dict]:
    columna = _como_dict(job.get("progress_json"))
    if columna is not None:
        return columna
    propio = _como_dict(job.get("progreso"))
    if propio is not None:
        return propio
    resultado = _como_dict(job.get("result")) or _como_dict(job.get("result_json"))
    if resultado is None:
        return None
    del_resultado = _como_dict(resultado.get("progreso"))
    if del_resultado is not None:
        return del_resultado
    resumen = _como_dict(resultado.get("resumen"))
    if resumen is not None:
        return _como_dict(resumen.get("progreso"))
    return None


def bloque_de_progreso(job: dict) -> Optional[dict]:
    """El bloque `progreso` que publicó el worker, con claves PLANAS, o `None`.

    El v1 anidado de la columna `progress_json` (o de `result.progreso`) se
    aplana con `aplanar_v1`; un bloque ya plano se devuelve tal cual.
    """
    if not isinstance(job, dict):
        return None
    bloque = _bloque_crudo(job)
    if bloque is not None and es_v1(bloque):
        return aplanar_v1(bloque)
    return bloque


def progreso_del_trabajo(job: dict) -> dict:
    """El progreso curado, con forma FIJA. Lo que falta sale `None` («—»)."""
    job = job if isinstance(job, dict) else {}
    crudo = bloque_de_progreso(job) or {}
    resultado = _como_dict(job.get("result")) or _como_dict(job.get("result_json")) or {}
    resumen = _como_dict(resultado.get("resumen")) or {}

    salida: dict[str, Any] = {clave: _entero(crudo.get(clave)) for clave in CLAVES_ENTERAS}
    if salida["en_revision"] is None:
        salida["en_revision"] = _entero(resumen.get("en_revision"))
    salida["proveedor"] = _nombre(crudo.get("proveedor")) or _nombre(job.get("provider"))
    salida["modelo"] = _nombre(crudo.get("modelo")) or _nombre(job.get("model"))
    salida["segundos_por_fragmento"] = _real(crudo.get("segundos_por_fragmento"))

    salida.update(consumo_del_modelo(
        crudo.get("uso_del_modelo") or resumen.get("uso_del_modelo"),
        resumen.get("diagnosticos_por_codigo")))

    hechos, total = salida["fragmentos_hechos"], salida["fragmentos_total"]
    porcentaje: Optional[int] = None
    if hechos is not None and total:
        porcentaje = max(0, min(100, int(round(100 * hechos / total))))
    elif crudo == {} and isinstance(job.get("progress"), (int, float)) \
            and not isinstance(job.get("progress"), bool) and 0 < job["progress"] <= 1:
        # Respaldo: la fracción de la cola. Cero NO se pinta como «0 %»: la
        # columna vale 0.0 por defecto y eso no es una medida.
        porcentaje = int(round(100 * float(job["progress"])))
    salida["porcentaje"] = porcentaje

    errores = _codigos(crudo.get("errores"))
    for codigo in _codigos(resultado.get("carencias")):
        if codigo not in errores:
            errores.append(codigo)
    salida["errores"] = errores

    estado = str(job.get("status") or "")
    salida["estado"] = estado
    salida["en_curso"] = estado in ESTADOS_EN_CURSO
    salida["interrumpido"] = estado in ESTADOS_INTERRUMPIDOS
    salida["hay_datos"] = bool(crudo) or any(
        salida[c] is not None for c in CLAVES) or porcentaje is not None
    return salida


def texto(valor: Any) -> str:
    """Para la plantilla: `None` -> «—»."""
    return "—" if valor is None or valor == "" else str(valor)


__all__ = [
    "CLAVES", "CLAVES_DEL_MODELO", "CLAVES_ENTERAS", "ESTADOS_EN_CURSO", "ESTADOS_INTERRUMPIDOS",
    "aplanar_v1", "bloque_de_progreso", "consumo_del_modelo", "es_v1", "progreso_del_trabajo", "texto",
]
