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

1. la columna/clave `progreso` del propio trabajo (dict o JSON), si el worker
   la publica ahí;
2. `result.progreso` (el acuse que deja el handler al terminar o mientras
   corre);
3. `result.resumen.progreso`.

Claves previstas (las escribe el worker; si faltan, la pantalla pinta «—»):

    fragmentos_hechos, fragmentos_total,
    entidades_propuestas, entidades_aplicadas,
    relaciones_propuestas, relaciones_aplicadas,
    en_revision, proveedor, modelo, segundos_por_fragmento, errores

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


def bloque_de_progreso(job: dict) -> Optional[dict]:
    """El bloque `progreso` crudo que publicó el worker, o `None`."""
    if not isinstance(job, dict):
        return None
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
    "CLAVES", "CLAVES_ENTERAS", "ESTADOS_EN_CURSO", "ESTADOS_INTERRUMPIDOS",
    "bloque_de_progreso", "progreso_del_trabajo", "texto",
]
