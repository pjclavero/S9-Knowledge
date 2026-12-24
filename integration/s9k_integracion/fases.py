"""Orquestador de fases: Stanza y el modelo generativo nunca cargados a la vez (orden del propietario, 20-12, §2).

Un trabajo se ejecuta en dos procesos, cada uno con su reserva del coordinador (`recursos.py`):

1. **Fase 1, `stanza_coref`**: lectura, OCR si corresponde y análisis de Stanza con correferencia por
   grupos de fragmentos (`motor.analizar`, mismas ventanas que `process`). El análisis versionado se
   guarda en el almacén operativo del trabajo; el proceso termina y la memoria de Stanza se libera
   con él. El coordinador no admite esta fase mientras haya un modelo generativo del producto
   cargado en Ollama (`/api/ps`) o una fase LLM viva.
2. **Fase 2, `fase_llm`**: lectura (el OCR sale de su reanudación), pasadas generativas con
   `process(..., analisis_precalculado=…)` sin cargar Stanza, Sentence Transformers, identidad,
   verificación y consolidación. `keep_alive` corto: Ollama libera el modelo solo; si lo cargó este
   trabajo y nadie lo usó después, se libera al terminar (`liberar_si_propio`).

**Reanudación por etapa:**
- un grupo con análisis válido en el almacén no se reanaliza;
- una respuesta del modelo ya obtenida no se pide otra vez (punto de control en `almacén/llm`);
- el OCR por página tiene su propia reanudación.

**Limpieza:** los intermedios son datos operativos temporales, no copias de seguridad.
- Al terminar bien la fase 2 se borran, o se marcan con la retención configurada.
- `limpiar` retira los marcados y vencidos.
- Un trabajo que no terminó conserva sus intermedios para continuar.

Uso:

    python -m s9k_integracion.fases ejecutar --almacen DIR --resultados DIR [--keep-alive 5m] -- <opciones de la comprobación>
    python -m s9k_integracion.fases limpiar --raiz DIR
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .recursos import (SALIDA_ABORTADA_POR_VIGIA, TIPOS, Coordinador, Ollama, desde_entorno,
                       ejecutar as ejecutar_reservado, memoria_disponible_mib)
from .vigilancia import VARIABLE_GUARDA, consultar_guarda

MARCA_COMPLETADO = "completado.json"


def _reutilizacion(c: Any) -> tuple:
    """Clave de reutilización del contrato (fragmento, versión, ámbito, clasificación)."""
    f = getattr(c, "clave_reutilizacion", None)
    return tuple(f()) if f else (c.chunk_id, c.source_hash, "-", "pendiente_clasificacion")


class Almacen:
    """Almacén operativo de un trabajo: `analisis/<clave>.json` (fase 1) y `llm/` (punto de control, fase 2)."""

    def __init__(self, raiz: Path) -> None:
        self.raiz = Path(raiz)
        self.raiz.mkdir(parents=True, exist_ok=True)
        (self.raiz / "analisis").mkdir(exist_ok=True)

    @staticmethod
    def clave(chunks: Sequence[Any], ventana: int, correferencia: bool) -> str:
        """Identidad del grupo: fragmentos (id, revisión, hash, fragmentación, posiciones, idioma, texto) y
        configuración lingüística. Otro texto u otra configuración = otra clave (nunca se mezcla)."""
        h = hashlib.sha256()
        for c in sorted(chunks, key=lambda c: c.chunk_id):
            h.update(json.dumps([c.vault_id, c.chunk_id, c.document_revision, c.source_hash, c.chunking_version,
                                 c.char_start, c.char_end, c.language,
                                 hashlib.sha256(c.text.encode("utf-8")).hexdigest(),
                                 # 1.2.0: un cambio de ámbito o de clasificación no reutiliza nada guardado.
                                 *_reutilizacion(c)[2:]]).encode())
        h.update(json.dumps([int(ventana), bool(correferencia)]).encode())
        return h.hexdigest()

    def ruta(self, chunks: Sequence[Any], ventana: int, correferencia: bool) -> Path:
        return self.raiz / "analisis" / f"{self.clave(chunks, ventana, correferencia)}.json"

    def guardar(self, chunks: Sequence[Any], ventana: int, correferencia: bool, documento: dict) -> Path:
        destino = self.ruta(chunks, ventana, correferencia)
        tmp = destino.with_suffix(".tmp")
        tmp.write_text(json.dumps(documento, ensure_ascii=False), encoding="utf-8")
        tmp.replace(destino)
        return destino

    def analisis(self, chunks: Sequence[Any], ventana: int, correferencia: bool = True) -> dict | None:
        """El análisis guardado del grupo (lo valida el motor de A al usarlo) o None si no existe."""
        r = self.ruta(chunks, ventana, correferencia)
        return json.loads(r.read_text(encoding="utf-8")) if r.exists() else None


def modelos_cargados_al_inicio(a: argparse.Namespace) -> list[str] | None:
    """Modelos residentes al empezar la fase LLM (para saber después si los cargó este trabajo)."""
    url = os.environ.get("S9K_OLLAMA_URL")
    if a.simulado or not url:
        return None
    try:
        return [m["name"] for m in Ollama(url).cargados()]
    except Exception:  # noqa: BLE001 - sin poder saberlo, al final no se libera nada (se espera al vencimiento)
        return None


def segundos_keep_alive(valor: str) -> float:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", str(valor))
    if not m:
        raise ValueError(f"keep_alive no reconocido: {valor!r}")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


def _instante(iso: str) -> float:
    iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)          # Ollama da nanosegundos
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def liberar_si_propio(ollama: Any, modelo: str, *, presente_al_inicio: list[str] | None, fin_ultima_llamada: float | None,
                      keep_alive_s: float, otras_fases_llm: bool, tolerancia_s: float = 15.0) -> str:
    """Libera `modelo` solo si es seguro saber que lo cargó este trabajo y que nadie lo ha usado después.

    Ollama no dice quién usa un modelo. Se libera únicamente si:
    1. se sabe que NO estaba cargado al empezar la fase (`presente_al_inicio` conocido y sin él);
    2. no hay otra fase LLM del producto viva;
    3. su vencimiento (`expires_at`) coincide, con tolerancia, con fin de nuestra última llamada +
       nuestro `keep_alive`: una petición posterior de otro cliente lo habría movido.
    En cualquier otro caso se espera al vencimiento (Ollama lo libera solo). Devuelve la decisión.
    """
    if presente_al_inicio is None or fin_ultima_llamada is None:
        return "sin_datos_suficientes_se_espera_al_vencimiento"
    if modelo in presente_al_inicio:
        return "cargado_antes_de_la_fase_no_se_toca"
    if otras_fases_llm:
        return "otra_fase_llm_activa"
    actual = next((m for m in ollama.cargados() if m["name"] == modelo), None)
    if actual is None:
        return "ya_no_cargado"
    if not actual.get("expires_at"):
        return "sin_vencimiento_se_espera"
    if abs(_instante(actual["expires_at"]) - (fin_ultima_llamada + keep_alive_s)) > tolerancia_s:
        return "uso_posterior_ajeno_se_espera_al_vencimiento"
    ollama.liberar(modelo)
    return "liberado"


def cerrar_almacen(almacen: Path, retencion_s: float, ahora: float | None = None) -> str:
    """Trabajo terminado bien: borra sus intermedios (0), los marca para borrar (N s) o los conserva (<0)."""
    if retencion_s < 0:
        return "conservados"
    if retencion_s == 0:
        shutil.rmtree(almacen, ignore_errors=True)
        return "borrados"
    (Path(almacen) / MARCA_COMPLETADO).write_text(json.dumps({"borrar_desde": (ahora or time.time()) + retencion_s}))
    return "marcados"


def limpiar(raiz: Path, ahora: float | None = None) -> list[str]:
    """Borra los almacenes marcados como completados cuya retención ha vencido. Nunca uno sin marca."""
    ahora = ahora or time.time()
    borrados = []
    for d in sorted(Path(raiz).iterdir()) if Path(raiz).exists() else []:
        m = d / MARCA_COMPLETADO
        if d.is_dir() and m.exists() and json.loads(m.read_text())["borrar_desde"] <= ahora:
            shutil.rmtree(d, ignore_errors=True)
            borrados.append(d.name)
    return borrados


def otras_fases_llm_vivas() -> bool:
    """¿Hay en el coordinador otra reserva que use el modelo generativo? Si no se puede saber: sí."""
    if not os.environ.get("S9K_RECURSOS_DIR"):
        return False
    try:
        propio = os.environ.get("S9K_RESERVA_TICKET")
        return any(TIPOS[r["tipo"]].usa_llm and str(r["ticket"]) != propio for r in desde_entorno().estado()["reservas"])
    except Exception:  # noqa: BLE001
        return True


def tras_fase_llm(a: argparse.Namespace, estado_trabajo: str, traza: Any, al_inicio: list[str] | None,
                  otras_fases_llm: bool | None = None) -> dict:
    """Cierre de la fase 2: liberar el modelo si procede y limpiar los intermedios si terminó bien."""
    out: dict[str, Any] = {"estado_trabajo": estado_trabajo, "liberar_llm": bool(a.liberar_llm)}
    if otras_fases_llm is None:
        otras_fases_llm = otras_fases_llm_vivas()
    url = os.environ.get("S9K_OLLAMA_URL")
    if a.liberar_llm and not a.simulado and url:
        enviadas = [r for r in traza.llamadas if r.estado == "enviada"]
        fin = _instante(enviadas[-1].momento) if enviadas else None
        try:
            out["liberacion_llm"] = liberar_si_propio(Ollama(url), a.modelo, presente_al_inicio=al_inicio,
                                                      fin_ultima_llamada=fin, keep_alive_s=segundos_keep_alive(a.keep_alive),
                                                      otras_fases_llm=otras_fases_llm)
        except Exception as exc:  # noqa: BLE001 - si no se puede comprobar, se espera al vencimiento
            out["liberacion_llm"] = f"no_comprobable_se_espera: {type(exc).__name__}"
    out["intermedios"] = (cerrar_almacen(a.almacen, a.retener_intermedios_s) if estado_trabajo == "completo"
                          else "conservados_para_continuar")
    return out


def _resumen(directorio: Path) -> dict:
    r = directorio / "resumen.json"
    return json.loads(r.read_text()) if r.exists() else {}


#: Salida de la fase 2 cuando falta el análisis de la fase 1 de algún grupo: no se reintenta (repetirla no lo
#: arregla) y nunca se carga Stanza para suplirlo. Igual que `comprobacion.SALIDA_SIN_ANALISIS`.
SALIDA_SIN_ANALISIS = 4
#: Salida de la fase 2 al recibir SIGTERM: petición en curso cerrada, lo completado guardado. Igual que
#: `comprobacion.SALIDA_PAUSA`. No se reintenta: la pausa la ha pedido alguien.
SALIDA_PAUSA = 5
#: Igual que `comprobacion.SALIDA_PARADA`: parada final del modo de carga única.
SALIDA_PARADA = 7
FASES = {"analisis": "fase1", "llm": "fase2"}


def motivo_no_relanzable(rc: int, fichero_pid: Path, fichero_interrupcion: Path | None, relanzados: int, *,
                         modelo: str, num_ctx: int, url: str | None = None) -> str | None:
    """Carga única: la fase 2 solo se relanza (una vez) tras el SIGKILL registrado por el vigía de la parte D
    con ese mismo PID y con el modelo aún residente. Cualquier otra muerte es parada final. None = relanzable."""
    from .recursos import motivo_no_residente
    if relanzados >= 1:
        return "ya_relanzada_una_vez"
    if rc != -signal.SIGKILL:
        return f"muerte_no_prevista: rc={rc}"
    try:
        pid = int(fichero_pid.read_text().strip())
    except (OSError, ValueError):
        return "sin_pid_del_proceso_interrumpido"
    try:
        registro = fichero_interrupcion.read_text() if fichero_interrupcion is not None else ""
    except OSError:
        registro = ""
    if not re.search(rf"\bpid={pid}\b", registro):
        return f"sigkill_no_registrado_por_el_vigia: pid={pid}"
    url = url or os.environ.get("S9K_OLLAMA_URL")
    if not url:
        return "sin_servidor_de_modelos"
    try:
        cargados = Ollama(url).cargados()
    except Exception as exc:  # noqa: BLE001 - sin saberlo, no se relanza
        return f"estado_de_ollama_desconocido: {type(exc).__name__}"
    return motivo_no_residente(cargados, modelo, num_ctx)


def _instantanea(directorio: Path) -> list[str]:
    return sorted(f.name for f in directorio.glob("*.json")) if directorio.exists() else []


def vigia_guarda() -> str | None:
    """Vigía de la fase de Stanza: motivo si la guarda externa deniega ahora (consulta fresca), si no None."""
    r = consultar_guarda(os.environ.get(VARIABLE_GUARDA))
    return r["motivo"] if r["configurada"] and not r["permitido"] else None


def _terminada(rc: int, resumen: dict | None) -> bool:
    return rc == 0 and bool(resumen) and resumen.get("estado_trabajo", "completo") == "completo"


def orquestar(coord: Coordinador, opciones: list[str], *, almacen: Path, resultados: Path, keep_alive: str = "5m",
              retener_s: float = 0.0, python: str = sys.executable, reintentos: int = 2,
              pausa_reintento_s: float = 30.0, solo_fase: str | None = None, liberar_llm: bool = True,
              intervalo_guarda_s: float = 0.0, carga_unica: bool = False,
              fichero_interrupcion: Path | None = None, modelo: str = "qwen2.5:7b", num_ctx: int = 8192) -> dict:
    """Fase 1 y fase 2 en procesos distintos, cada una con su reserva; el coordinador decide cuándo.

    Reanudación automática: si una fase termina interrumpida (señal, error o trabajo parcial continuable), se
    relanza hasta `reintentos` veces sin intervención. La fase 1 reutiliza los análisis guardados y la fase 2
    las respuestas del modelo ya obtenidas (`--reanudacion`): nada completado se repite.

    `solo_fase` ("analisis" o "llm") lanza una sola fase: así Stanza puede ir antes de cargar el modelo y la
    fase LLM después, sin volver a cargar Stanza (si falta el análisis, la fase 2 falla sin reintentos).
    `liberar_llm=False` deja el modelo residente al terminar (su `keep_alive` decide).

    Durante la fase 1 se consulta la guarda externa sin pausa entre consultas (`intervalo_guarda_s`, 0 por
    defecto; al menos 1 s entre inicios): si deniega, se aborta el proceso de Stanza (la memoria se libera al morir) y la fase queda
    pendiente y reanudable (los grupos ya analizados están guardados). El PID de cada fase se deja en
    `<resultados>/<fase>.pid` (SIGTERM a la fase 2 = pausa ordenada).

    `carga_unica`: la fase 2 no puede provocar ninguna carga del modelo. Antes de cada petición comprueba que
    está residente; un corte, un 5xx o el modelo ausente son parada final (`parada_emergencia`). Solo se
    relanza UNA vez, tras el SIGKILL registrado en `fichero_interrupcion` con ese PID y con el modelo aún
    residente; el informe `reanudacion` demuestra qué se reutilizó y qué se repitió."""
    base = [python, "-m", "s9k_integracion.comprobacion", *opciones, "--almacen", str(almacen)]
    informe: dict[str, Any] = {"intentos": []}
    for fase, tipo, extra, etiqueta in (
            ("fase1", "stanza_coref", ["--fase", "analisis"], "fase 1 (Stanza)"),
            ("fase2", "fase_llm", ["--fase", "llm", "--keep-alive", keep_alive, *(["--liberar-llm"] if liberar_llm else []),
                                   "--reanudacion", str(almacen / "llm"), "--retener-intermedios-s", str(retener_s)],
             "fase 2 (LLM)")):
        if solo_fase is not None and FASES[solo_fase] != fase:
            continue
        unica = carga_unica and fase == "fase2"
        respuestas = almacen / "llm" / "respuestas"
        previas: list[str] | None = None
        for intento in range(2 if unica else reintentos + 1):
            destino = resultados / (fase if intento == 0 else f"{fase}-reanudacion-{intento}")
            m0, t = memoria_disponible_mib(), time.time()
            vigia = vigia_guarda if fase == "fase1" and os.environ.get(VARIABLE_GUARDA) else None
            rc = ejecutar_reservado(coord, tipo, [*base, *extra, *(["--carga-unica"] if unica else []),
                                                  "--resultados", str(destino),
                                                  "--fichero-pid", str(resultados / f"{fase}.pid")],
                                    etiqueta=etiqueta, vigia=vigia, intervalo_vigia_s=intervalo_guarda_s)
            time.sleep(1.0)
            fila = {"fase": fase, "intento": intento, "rc": rc, "segundos": round(time.time() - t, 1),
                    "memoria_disponible_antes_mib": m0, "memoria_disponible_despues_mib": memoria_disponible_mib(),
                    "resultados": destino.name, "resumen": _resumen(destino)}
            informe["intentos"].append(fila)
            informe[fase] = fila
            if _terminada(rc, fila["resumen"]):
                break
            if rc == SALIDA_SIN_ANALISIS:
                informe["estado"] = f"{fase}_sin_analisis_de_fase1"
                return informe
            if rc in (SALIDA_ABORTADA_POR_VIGIA, SALIDA_PAUSA):
                informe["estado"] = f"{fase}_pausada" + ("_por_guarda" if rc == SALIDA_ABORTADA_POR_VIGIA else "")
                return informe
            if unica:
                if rc == SALIDA_PARADA:
                    parada = destino / "parada.json"
                    motivo = json.loads(parada.read_text())["motivo"] if parada.exists() else "sin_detalle"
                else:
                    motivo = motivo_no_relanzable(rc, resultados / f"{fase}.pid", fichero_interrupcion, intento,
                                                  modelo=modelo, num_ctx=num_ctx)
                if motivo:
                    informe.update(estado="parada_emergencia", motivo=motivo)
                    return informe
                previas = _instantanea(respuestas)
                informe["reanudacion"] = {"pid_interrumpido": int((resultados / f"{fase}.pid").read_text().strip()),
                                          "respuestas_antes_del_corte": len(previas)}
                time.sleep(pausa_reintento_s)
                continue
            if intento < reintentos:
                time.sleep(pausa_reintento_s)
        if previas is not None:
            pc = informe[fase]["resumen"].get("punto_de_control") or {}
            informe["reanudacion"].update(
                reutilizadas=pc.get("reutilizadas"), repetidas=pc.get("repetidas"), nuevas=pc.get("guardadas"),
                completo=informe[fase]["resumen"].get("estado_trabajo") == "completo")
        if not _terminada(informe[fase]["rc"], informe[fase]["resumen"]):
            informe["estado"] = "parada_emergencia" if unica else f"{fase}_sin_terminar"
            if unica:
                informe["motivo"] = f"relanzamiento_sin_terminar: rc={informe[fase]['rc']}"
            return informe
    informe["estado"] = "completo"
    return informe


def sin_proteccion(opciones: list[str]) -> str | None:
    """En modo real (sin `--simulado`) no se empieza sin guarda externa NI señal del vigilante: no se espera, se
    niega. Con una de las dos se empieza, y la vigilancia sigue suspendiendo mientras falte la señal."""
    if "--simulado" in opciones:
        return None
    if os.environ.get("S9K_IA_GUARDA_CMD") or os.environ.get("S9K_VIGILANTE_FICHERO"):
        return None
    return ("sin_proteccion: modo real sin guarda externa (S9K_IA_GUARDA_CMD) ni señal del vigilante "
            "(S9K_VIGILANTE_FICHERO); no se empieza")


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Trabajo en dos fases (Stanza / modelo generativo)")
    sub = ap.add_subparsers(dest="orden", required=True)
    ej = sub.add_parser("ejecutar")
    ej.add_argument("--almacen", type=Path, required=True)
    ej.add_argument("--resultados", type=Path, required=True)
    ej.add_argument("--keep-alive", default="5m")
    ej.add_argument("--retener-intermedios-s", type=float, default=0.0)
    ej.add_argument("--reintentos", type=int, default=2, help="relanzamientos automáticos de una fase interrumpida")
    ej.add_argument("--pausa-reintento-s", type=float, default=30.0)
    ej.add_argument("--solo-fase", choices=sorted(FASES), help="lanzar solo la fase de análisis (Stanza) o la LLM")
    ej.add_argument("--carga-unica", action="store_true",
                    help="fase LLM sin provocar ninguna carga del modelo; un solo relanzamiento tras el SIGKILL registrado")
    ej.add_argument("--fichero-interrupcion", type=Path, default=None,
                    help="registro del vigía de la parte D (pid=<PID>) que autoriza el único relanzamiento")
    ej.add_argument("--modelo", default="qwen2.5:7b")
    ej.add_argument("--num-ctx", type=int, default=8192)
    ej.add_argument("--no-liberar-llm", action="store_true",
                    help="no descargar el modelo al terminar la fase LLM (lo descarga su keep_alive)")
    ej.add_argument("resto", nargs=argparse.REMAINDER)
    li = sub.add_parser("limpiar")
    li.add_argument("--raiz", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.orden == "limpiar":
        print(json.dumps({"borrados": limpiar(a.raiz)}, ensure_ascii=False))
        return 0
    resto = a.resto[1:] if a.resto[:1] == ["--"] else a.resto
    falta = sin_proteccion(resto)
    if falta:
        print(falta, file=sys.stderr)
        return 2
    a.resultados.mkdir(parents=True, exist_ok=True)
    inf = orquestar(desde_entorno(), resto, almacen=a.almacen, resultados=a.resultados, keep_alive=a.keep_alive,
                    retener_s=a.retener_intermedios_s, reintentos=a.reintentos, pausa_reintento_s=a.pausa_reintento_s,
                    solo_fase=a.solo_fase, liberar_llm=not a.no_liberar_llm, carga_unica=a.carga_unica,
                    fichero_interrupcion=a.fichero_interrupcion, modelo=a.modelo, num_ctx=a.num_ctx)
    (a.resultados / "orquestacion.json").write_text(json.dumps(inf, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"estado": inf["estado"], "motivo": inf.get("motivo"), "reanudacion": inf.get("reanudacion"),
                      "intentos": [{k: x[k] for k in ("fase", "intento", "rc", "segundos")} for x in inf["intentos"]]},
                     ensure_ascii=False))
    return 0 if inf["estado"] == "completo" else 1


if __name__ == "__main__":
    sys.exit(_main())
