# -*- coding: utf-8 -*-
"""F-2. EL RECORTE de la region de cada fragmento, junto al paquete de revision.

QUE ES
------
Un fragmento leido con OCR (una imagen, o una pagina escaneada de un PDF) trae
su CAJA normalizada [0,1] sobre la imagen o la pagina. El revisor tiene que
ver QUE se leyo ahi, no solo un rectangulo sobre un fondo vacio: este modulo
recorta esa caja de la imagen que la ingesta todavia tiene en memoria y la
guarda como un PNG pequeno (lado mayor `LADO_MAXIMO`, en gris).

DONDE VIVE
----------
`<S9K_V3_REVIEW_PROPOSALS_DIR>/recortes/<hash del juego>/<hash del juego y del
fragmento>.png` (`review_paths.ruta_del_recorte`, la UNICA derivacion). Junto
al paquete de revision, por el mismo invariante: lo escribe el worker y lo lee
el visor. El visor lo sirve con la MISMA autorizacion que el fragmento (la
propuesta de revision o la asercion del resultado que lo citan): quien no ve
la asercion recibe 404. Un recorte en disco no es visible por estar en disco.

CUANTO VIVE
-----------
Solo se escribe el recorte de un fragmento CITADO por una propuesta del
paquete que esta corrida acaba de exportar (`citados_del_paquete`): un
fragmento que ninguna propuesta cita no deja nada en disco. Y un recorte vive
lo que viva un paquete de su juego que lo cite: al terminar cada exportacion,
`purgar_recortes_huerfanos` borra los recortes del juego que ya no cita
NINGUN paquete del almacen (un paquete quitado o sustituido, una fuente
retirada). Hoy el producto no quita paquetes ni retira fuentes: si lo hace el
operador a mano, la siguiente ingesta del juego limpia. Al DESHACER (G-1) lo
que aplico un trabajo, `retirar_recortes_del_trabajo` borra los recortes que
citan los paquetes de ESE trabajo y que no cita el paquete de ningun otro.

QUE NO HACE
-----------
* No falla la ingesta: un recorte que no se puede hacer (imagen ilegible,
  caja fuera, disco lleno) se omite y la ficha pinta la caja sin recorte,
  como antes. `MemoryError` si sube: es un fallo del servidor.
* No sale de esta maquina ni se envia a ningun proveedor.
* No recorta un fragmento sin caja (texto nativo): no hay region que ensenar.
"""
from __future__ import annotations

import io
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable, NamedTuple, Optional

from .review_paths import RECORTES_DIRNAME, ruta_del_recorte

#: Lado mayor del PNG guardado: suficiente para leer una linea o un parrafo
#: en la ficha, y acotado en disco (un PNG en gris de pocas decenas de KB).
LADO_MAXIMO = 800
#: Recortes como mucho por corrida: un libro escaneado de 50 paginas tiene
#: unos pocos miles de lineas; mas alla, el resto se pinta sin recorte.
MAX_RECORTES_POR_CORRIDA = 5000
#: Margen alrededor de la caja, en fraccion de su lado (contexto visual).
MARGEN = 0.02


def _dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    for metodo in ("to_contract_dict", "to_dict"):
        fn = getattr(value, metodo, None)
        if fn:
            return fn()
    return dict(vars(value))


def caja_valida(bbox: Any) -> Optional[tuple[float, float, float, float]]:
    """`(x, y, ancho, alto)` normalizados dentro de [0,1], o `None`."""
    if not isinstance(bbox, dict):
        return None
    try:
        x, y = float(bbox["x"]), float(bbox["y"])
        ancho, alto = float(bbox["width"]), float(bbox["height"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0.0 <= x < 1.0 and 0.0 <= y < 1.0 and ancho > 0 and alto > 0
            and x + ancho <= 1.0 + 1e-9 and y + alto <= 1.0 + 1e-9):
        return None
    return x, y, ancho, alto


def recortar(imagen: Any, bbox: dict) -> Optional[bytes]:
    """PNG (gris, lado mayor <= `LADO_MAXIMO`) de la CAJA `bbox` de `imagen`.

    `imagen` es la pagina ya ORIENTADA (la misma sobre la que el OCR midio la
    caja); puede estar reducida: la caja es normalizada.
    """
    caja = caja_valida(bbox)
    if caja is None:
        return None
    x, y, ancho, alto = caja
    w, h = imagen.size
    margen_x, margen_y = ancho * MARGEN, alto * MARGEN
    izquierda = max(0, int((x - margen_x) * w))
    arriba = max(0, int((y - margen_y) * h))
    derecha = min(w, max(izquierda + 1, round((x + ancho + margen_x) * w)))
    abajo = min(h, max(arriba + 1, round((y + alto + margen_y) * h)))
    if derecha <= izquierda or abajo <= arriba:
        return None
    trozo = imagen.crop((izquierda, arriba, derecha, abajo)).convert("L")
    if max(trozo.size) > LADO_MAXIMO:
        trozo.thumbnail((LADO_MAXIMO, LADO_MAXIMO))
    salida = io.BytesIO()
    trozo.save(salida, format="PNG", optimize=True)
    return salida.getvalue()


#: Lado mayor de la copia de una pagina DIBUJADA que se guarda en memoria hasta
#: recortar (PDF escaneado). Una linea de cuerpo sigue siendo legible.
LADO_DE_PAGINA_GUARDADA = 2000


def pagina_para_recortes(png: bytes) -> Optional[bytes]:
    """Copia REDUCIDA (JPEG gris, lado <= 2000) de una pagina dibujada.

    El adaptador PDF guarda esto, no el PNG de 3508 px: cincuenta paginas
    escaneadas con ruido ocupan unos MB, no cientos, en la memoria del
    trabajo. `None` si no se puede (la pagina se queda sin recortes).
    """
    try:
        from PIL import Image

        with Image.open(io.BytesIO(png)) as imagen:
            imagen.draft("L", (LADO_DE_PAGINA_GUARDADA, LADO_DE_PAGINA_GUARDADA))
            gris = imagen.convert("L")
        gris.thumbnail((LADO_DE_PAGINA_GUARDADA, LADO_DE_PAGINA_GUARDADA))
        salida = io.BytesIO()
        gris.save(salida, format="JPEG", quality=85)
        return salida.getvalue()
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - sin copia, sin recortes de esa pagina
        return None


def _escribir(ruta: Path, datos: bytes) -> None:
    """Escritura atomica (temporal + `replace`), directorios 0700."""
    ruta.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporal = tempfile.mkstemp(prefix=".recorte-", suffix=".tmp", dir=ruta.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(datos)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporal, ruta)
    finally:
        if os.path.exists(temporal):
            os.unlink(temporal)


def _max_pixeles() -> int:
    from .ocr_config import ConfiguracionOcr

    return ConfiguracionOcr.desde_entorno(os.environ).max_pixeles


class ResultadoDeRecortes(NamedTuple):
    """Lo que dejo una llamada: recortes guardados y regiones que pasaron del tope."""

    guardados: int = 0
    fuera_de_tope: int = 0


def guardar_recortes(
    fragmentos: Iterable[Any],
    base: Path,
    workspace: str,
    *,
    citados: Optional[frozenset[str]] = None,
    imagenes_de_pagina: Optional[dict[int, bytes]] = None,
    datos_de_la_fuente: Optional[bytes] = None,
    max_pixeles: Optional[int] = None,
    ya_guardados: int = 0,
) -> ResultadoDeRecortes:
    """Guarda el recorte de cada fragmento CITADO con caja.

    `citados`: los `fragment_id` que cita alguna propuesta exportada
    (`citados_del_paquete`); un fragmento fuera de ese conjunto no deja
    recorte. `None` solo para un llamador sin paquete (no lo usa la ingesta).
    El tope `MAX_RECORTES_POR_CORRIDA` cuenta desde `ya_guardados`; lo que pasa
    de el se CUENTA en `fuera_de_tope`, para que la carencia lo diga.

    La imagen de cada fragmento es la pagina DIBUJADA por el adaptador PDF
    (`imagenes_de_pagina[page]`) o, para una imagen, la propia fuente (su
    pagina `page` si tiene varios fotogramas). Un PDF sin pagina dibujada no
    se recorta (sus fragmentos con caja vendrian de una pagina escaneada que
    no se leyo).
    """
    imagenes_de_pagina = imagenes_de_pagina or {}
    es_pdf = bool(datos_de_la_fuente) and datos_de_la_fuente.startswith(b"%PDF-")
    tope = max_pixeles
    abiertas: dict[Any, Any] = {}
    guardados = 0
    fuera_de_tope = 0
    for fragmento in fragmentos:
        datos_fragmento = _dict(fragmento)
        fragment_id = datos_fragmento.get("fragment_id")
        bbox = datos_fragmento.get("bbox")
        if not isinstance(fragment_id, str) or not fragment_id or caja_valida(bbox) is None:
            continue
        if citados is not None and fragment_id not in citados:
            continue
        pagina = datos_fragmento.get("page")
        pagina = pagina if isinstance(pagina, int) and not isinstance(pagina, bool) else None
        if pagina in imagenes_de_pagina:
            origen, clave = imagenes_de_pagina[pagina], ("pdf", pagina)
        elif datos_de_la_fuente and not es_pdf:
            origen, clave = datos_de_la_fuente, ("imagen", pagina)
        else:
            continue
        if ya_guardados + guardados >= MAX_RECORTES_POR_CORRIDA:
            fuera_de_tope += 1
            continue
        if clave not in abiertas:
            # Una sola pagina abierta a la vez: la memoria del trabajo es la
            # de UNA pagina, no la de todo el documento. Pillow se importa
            # aqui, solo si hay algo que recortar: una ingesta de texto no lo
            # necesita.
            try:
                from .multimodal.providers.imagen import (
                    LADO_DE_TRABAJO,
                    ImagenDemasiadoGrande,
                    ImagenIlegible,
                    cargar_pagina,
                )
            except ImportError:  # pragma: no cover - Pillow es dependencia declarada
                return ResultadoDeRecortes(guardados, fuera_de_tope)

            tope = tope or _max_pixeles()
            abiertas.clear()
            try:
                abiertas[clave], _ = cargar_pagina(origen, pagina, tope, LADO_DE_TRABAJO)
            except (ImagenDemasiadoGrande, ImagenIlegible):
                abiertas[clave] = None
        imagen = abiertas[clave]
        if imagen is None:
            continue
        try:
            png = recortar(imagen, bbox)
            if png is None:
                continue
            _escribir(ruta_del_recorte(base, workspace, fragment_id), png)
        except MemoryError:
            raise
        except (OSError, ValueError):
            # Un recorte que no se pudo guardar: la ficha pinta la caja sin el.
            continue
        guardados += 1
    return ResultadoDeRecortes(guardados, fuera_de_tope)


def citados_de(documento: Any) -> set[str]:
    """Los `fragment_id` con region que cita un paquete de revision ya leido."""
    citados: set[str] = set()
    items = documento.get("items") if isinstance(documento, dict) else None
    for item in items if isinstance(items, list) else ():
        evidencia = item.get("evidence") if isinstance(item, dict) else None
        if not isinstance(evidencia, dict) or not isinstance(evidencia.get("bbox"), dict):
            continue
        fragment_id = evidencia.get("fragment_id")
        if isinstance(fragment_id, str) and fragment_id:
            citados.add(fragment_id)
    return citados


def citados_del_paquete(ruta: Path) -> frozenset[str]:
    """Los fragmentos con region que cita el paquete de `ruta` (vacio si no se lee)."""
    try:
        return frozenset(citados_de(json.loads(Path(ruta).read_text(encoding="utf-8"))))
    except (OSError, ValueError):
        return frozenset()


def purgar_recortes_huerfanos(base: Path, workspace: str) -> int:
    """Borra los recortes de `workspace` que ya no cita NINGUN paquete. Cuantos.

    ORDEN, Y POR QUE: primero se fotografian los recortes que hay; despues se
    leen los paquetes. La ingesta escribe SIEMPRE el paquete antes que sus
    recortes, asi que todo recorte de la foto tiene ya su paquete en disco
    cuando se leen: una ingesta concurrente del mismo juego no pierde los
    suyos. FALLA CERRADA: si un paquete del juego no se puede leer, no se
    borra nada (no se sabe lo que cita).
    """
    base = Path(base)
    carpeta = ruta_del_recorte(base, workspace, "-").parent
    try:
        foto = [f for f in carpeta.iterdir() if f.suffix == ".png" and f.is_file()]
    except OSError:
        return 0
    if not foto:
        return 0
    citados: set[str] = set()
    prefijo = f"{workspace}--"
    try:
        paquetes = [p for p in base.iterdir()
                    if p.name.startswith(prefijo) and p.suffix == ".json" and p.is_file()]
    except OSError:
        return 0
    for paquete in paquetes:
        try:
            documento = json.loads(paquete.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        if isinstance(documento, dict) and documento.get("workspace") == workspace:
            citados |= citados_de(documento)
    vivos = {ruta_del_recorte(base, workspace, fid).name for fid in citados}
    borrados = 0
    for fichero in foto:
        if fichero.name in vivos:
            continue
        try:
            fichero.unlink(missing_ok=True)
        except OSError:
            continue
        borrados += 1
    return borrados


def retirar_recortes_del_trabajo(base: Path, workspace: str, job_id: str) -> int:
    """G-1. Borra los recortes que dejo el trabajo `job_id` en `workspace`. Cuantos.

    Son los de los fragmentos que citan los paquetes de ESE trabajo (los que
    llevan `run.job_id == job_id`). Un fragmento que cita tambien el paquete de
    OTRO trabajo del juego (la misma fuente ingerida dos veces) sigue haciendo
    falta y no se toca; los de otro juego viven en otra carpeta. FALLA CERRADA,
    como la purga: si un paquete del juego no se puede leer, no se borra nada
    (no se sabe lo que cita).
    """
    base = Path(base)
    if not job_id:
        return 0
    prefijo = f"{workspace}--"
    try:
        paquetes = [p for p in base.iterdir()
                    if p.name.startswith(prefijo) and p.suffix == ".json" and p.is_file()]
    except OSError:
        return 0
    propios: set[str] = set()
    ajenos: set[str] = set()
    for paquete in paquetes:
        try:
            documento = json.loads(paquete.read_text(encoding="utf-8"))
        except (ValueError, OSError):  # ilegible: no se sabe lo que cita
            return 0
        if not isinstance(documento, dict) or documento.get("workspace") != workspace:
            continue
        corrida = documento.get("run") if isinstance(documento.get("run"), dict) else {}
        if corrida.get("job_id") == job_id:
            propios |= citados_de(documento)
        else:
            ajenos |= citados_de(documento)
    borrados = 0
    for fragment_id in sorted(propios - ajenos):
        try:
            ruta_del_recorte(base, workspace, fragment_id).unlink()
        except OSError:  # ya no estaba, o no se pudo: no cuenta como borrado
            continue
        borrados += 1
    return borrados


def guardar_recortes_de_la_corrida(
    run: Any,
    base: Optional[Path],
    *,
    workspace: str,
    citados: Optional[frozenset[str]] = None,
    ya_guardados: int = 0,
) -> ResultadoDeRecortes:
    """`guardar_recortes` de una `SourceRun` del pipeline (nada sin almacen)."""
    if base is None:
        return ResultadoDeRecortes()
    fuente = getattr(run, "source", None)
    return guardar_recortes(
        getattr(run, "fragments", ()) or (),
        Path(base),
        workspace,
        citados=citados,
        imagenes_de_pagina=getattr(run, "page_images", None) or {},
        datos_de_la_fuente=getattr(fuente, "data", None),
        ya_guardados=ya_guardados,
    )


__all__ = [
    "LADO_MAXIMO", "MAX_RECORTES_POR_CORRIDA", "RECORTES_DIRNAME", "ResultadoDeRecortes",
    "caja_valida", "citados_de", "citados_del_paquete", "guardar_recortes",
    "guardar_recortes_de_la_corrida", "pagina_para_recortes", "purgar_recortes_huerfanos",
    "recortar", "retirar_recortes_del_trabajo",
]
