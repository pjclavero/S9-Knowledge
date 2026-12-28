"""OCR local con Tesseract (subprocess) y rasterizado con pdftoppm, por página.

Copiado y adaptado de `legacy/v3/data-engine/app/knowledge_v3/`@v3-archivada:

- `multimodal/providers/tesseract.py`: búsqueda del binario, versión,
  `OMP_THREAD_LIMIT=1` por proceso, lectura de la salida TSV posicional
  (`_tokens_from_tsv`, `_normalized_bbox`), agrupación de palabras en líneas con
  caja y confianza (`_result_from_tokens`) y los diagnósticos que distinguen
  «se leyó y no hay texto» de un FALLO (`OCR_NO_TEXT_DETECTED`, `OCR_FALLIDO`,
  `OCR_TIEMPO_AGOTADO`);
- `multimodal/providers/rasterizer.py`: `pdftoppm` con `-gray -hide-annotations`,
  plazo por página y diagnóstico `OCR_PAGINA_NO_RASTERIZABLE`, imagen borrada en
  cuanto se ha leído;
- `multimodal/providers/_proceso.py`: lanzar sin shell, con plazo y en el mismo
  grupo de procesos;
- `ocr_config.py`: tabla `CODIGOS_DE_IDIOMA` y `codigo_tesseract`.

Diferencias: sin Pillow (no está en el lock). `pdftoppm` dibuja UNA página (o una
región con `-x -y -W -H`) a la resolución elegida y Tesseract lee el fichero; el
tamaño de la imagen lo da la fila de nivel 1 del TSV. Las líneas se agrupan por
(bloque, párrafo, línea) y los párrafos se separan por línea en blanco. La
paralelización es por página con un tope de procesos (`ConfigOcr.procesos`,
≤ 4) y cada página se guarda al terminar para poder reanudar.
No hay interpretación visual: esto lee texto, no describe imágenes.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Iterable, Sequence

from .paginas_pdf import PAGINA_ENTERA, Caja
from .recursos import carga_pesada

# ------------------------------------------------------------- diagnósticos
OCR_SIN_TEXTO = "OCR_NO_TEXT_DETECTED"          # se leyó y no hay texto
OCR_FALLIDO = "OCR_FALLIDO"
OCR_TIEMPO_AGOTADO = "OCR_TIEMPO_AGOTADO"
OCR_PAGINA_NO_RASTERIZABLE = "OCR_PAGINA_NO_RASTERIZABLE"
OCR_FUERA_DE_PLAZO = "OCR_FUERA_DE_PLAZO"       # no se empezó: pendiente, continuable

#: Una imagen con menos palabras fiables que esto se relee con texto disperso (`psm_disperso`).
PALABRAS_POBRE = 20

# ----------------------------------------------------------------- idiomas (V3)
CODIGOS_DE_IDIOMA = {"de": "deu", "en": "eng", "es": "spa", "fr": "fra", "it": "ita", "pt": "por"}
IDIOMA_POR_DEFECTO = "spa"


def codigo_tesseract(idioma: str) -> str:
    """`es`, `es-ES` o `spa` -> `spa`. Lo que no está en la tabla, tal cual."""
    base = (idioma or "").strip().split("-", 1)[0].lower()
    return CODIGOS_DE_IDIOMA.get(base, base)


def idiomas_tesseract(pedido: str | None) -> tuple[str, ...]:
    """`es+en` -> `("spa", "eng")`; vacío o `und` -> el idioma por defecto."""
    partes = [codigo_tesseract(p) for p in (pedido or "").split("+") if p.strip() and p.strip() != "und"]
    return tuple(dict.fromkeys(partes)) or (IDIOMA_POR_DEFECTO,)


class OcrNoDisponible(RuntimeError):
    """Tesseract o pdftoppm no están instalados, o falta un idioma pedido."""


def _which(nombre: str, configurado: str | None = None) -> str | None:
    if configurado:
        return configurado if Path(configurado).is_file() else None
    return shutil.which(nombre)


def _ejecutar(argv: Sequence[str], *, plazo_s: float) -> subprocess.CompletedProcess:
    """Sin shell, con plazo, en el mismo grupo de procesos; un solo hilo de OpenMP (V3 `_proceso`)."""
    return subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, check=True,
                          timeout=plazo_s, env={**os.environ, "OMP_THREAD_LIMIT": "1"})


# ------------------------------------------------------- casillas dibujadas (formularios)
#: Versión del análisis de la imagen que acompaña al OCR (entra en la clave de reanudación).
#: Entra en la clave de reanudación: cada cambio de lo que escriben las casillas la sube, para no recuperar páginas
#: guardadas con otro detector (p. ej. con [X] que el actual ya no escribe).
#: v5: un recuadro, una casilla (contornos y glifos juntados); etiqueta por posición. v6: [X] solo con forma de
#: marca; [ ] con palabra dentro solo con borde leído. v7: la forma, en el interior centrado; una letra leída aparte
#: en una marcada la deja dudosa. v8: un visto es un trazo continuo con el vértice abajo; una letra sin confianza o
#: una marca sin comprobar dejan dudosa la casilla (salvo aspa clara); la marca leída en la página exige confianza y
#: pasa por la misma lectura aparte. v9: un recuadro cruzado por la marca se ve (lados afinados); si falta uno en una
#: fila de opciones, la fila queda dudosa; una letra sin confianza solo no veta un visto si se confunde con él.
#: v10: un recuadro hallado con holgura sin tinta dentro es dudoso; falta un recuadro junto a una etiqueta de la fila
#: (sin depender del paso): la fila, dudosa.
#: v11: un recuadro relleno alineado con casillas deja dudoso su grupo; el que falta se busca también en columnas y
#: antes del primero o tras el último; junto a una etiqueta, solo con lados que acaben o un lado vertical.
#: v12: pasada final: una casilla con tinta (o que era [X]) que acaba dudosa deja dudoso su grupo, en cascada; el
#: relleno y esa duda alcanzan a su renglón aunque lejos, si no hay otra casilla en medio.
#: v13: también la que queda sin etiqueta, la cruzada sin tinta y la del glifo que contradice; el recuadro que falta
#: junto a una etiqueta, en todo el renglón.
#: v14: un relleno lejos en su renglón deja dudoso su grupo si tiene palabras a su izquierda; si abre el renglón
#: (una viñeta), solo avisa.
DETECTOR_FORMULARIOS = "casillas-v14"
#: Lado de una casilla de formulario, en mm. Más pequeña se confunde con letras; más grande es un recuadro.
CASILLA_LADO_MM = (2.8, 8.0)
#: Tinta del interior de la casilla (sin el borde): marcada por encima, vacía por debajo; en medio, dudosa.
CASILLA_MARCADA_MIN = 0.10
CASILLA_VACIA_MAX = 0.04
#: Un píxel es tinta por debajo de este gris (0 negro, 255 blanco).
UMBRAL_TINTA = 150
CASILLAS_MAX_POR_IMAGEN = 400
#: Un cuadrado casi lleno de tinta es una viñeta «■» o un icono, no una casilla: no se toma.
CASILLA_RELLENA_MIN = 0.6
#: Recuadros del mismo tamaño en fila y casi pegados (hueco menor que esta fracción del lado), tres o más: un
#: campo de dígitos o letras en recuadros (código postal, DNI), no casillas de marcar. No se toman (y se avisa).
#: Dos pegados (día o mes de una fecha) son peine si alguno tiene tinta que Tesseract no lee como casilla.
PEINE_HUECO_MAX = 0.5
PEINE_MIN = 3
#: Una palabra que no es glifo de casilla «toca» el recuadro si cubre al menos esta fracción de él o él de ella:
#: la casilla queda dudosa (no se escribe y se avisa). El roce de un píxel de la etiqueta vecina no cuenta.
CASILLA_TOQUE_MIN = 0.1
#: Tope de trabajo de la búsqueda (comparaciones de lados): determinista, no depende de la carga de la máquina.
#: Superado: ninguna casilla de esa imagen y se dice (`demasiado_trabajo`).
CASILLAS_TRABAJO_MAX = 3_000_000
#: Último recurso, por reloj (s): agotado, ninguna casilla (`plazo_agotado`) y la página no se guarda como
#: definitiva para reanudar; el texto entra con su huella en la versión.
CASILLAS_PLAZO_S = 60.0
#: Sin formularios, resolución del dibujo en gris con que se buscan recuadros con contenido sin leer (solo avisa).
RECUADROS_DPI = 150
#: Por encima de esta resolución la imagen se reduce (mínimo por bloques: la tinta se conserva) antes de buscar.
CASILLAS_DPI_MAX = 200
#: Más tramos candidatos que esto (ruido, tramas) y no se busca: `demasiado_ruido`.
CASILLAS_CANDIDATOS_MAX = 60_000


class ResultadoCasillas(list):
    """Lista de `CasillaDibujada` con `motivo`: por qué no se buscaron o se dejó de buscar (None = búsqueda completa),
    y `descartadas`: recuadros vistos y no escritos, por motivo (`rellena`, `peine`, `tope`), que cuentan como
    casillas dudosas (se avisa; no se pierden en silencio)."""

    motivo: str | None = None
    descartadas: dict | None = None
    #: Recuadros vistos y quitados (peines): con su caja y su tinta, para avisar si tenían contenido que no se leyó.
    quitadas: list | None = None
    #: Cajas de los recuadros descartados por rellenos (`rellena`): su grupo alineado no se da por contestado.
    rellenas: list | None = None

    def quitar(self, c: "CasillaDibujada") -> None:
        self.quitadas = [*(self.quitadas or []), c]

    def descartar(self, motivo: str, n: int = 1) -> None:
        if n:
            self.descartadas = {**(self.descartadas or {}), motivo: (self.descartadas or {}).get(motivo, 0) + n}

    @classmethod
    def sin_buscar(cls, motivo: str) -> "ResultadoCasillas":
        r = cls()
        r.motivo = motivo
        return r
#: Dos cajas de recuadro que se cubren al menos esto (la menor por la mayor) son el mismo recuadro físico.
SOLAPE_MISMO_RECUADRO = 0.5
#: Trozos que Tesseract lee de un recuadro (sus bordes, su marca, su glifo): tocando una casilla dibujada son esa
#: casilla, que se escribe una vez; no otra casilla ni texto.
_PIEZAS_DE_RECUADRO = frozenset("[]()|☐□❏❑☒☑⊠xX×✓✔")
#: Lo que hace casilla en el texto (`estructura.normalizar_casillas`): una palabra con esto que toca una casilla
#: dibujada se junta con ella (sus glifos salen del texto; la casilla se escribe una vez).
_HACE_CASILLA = frozenset("[]☐□❏❑☒☑⊠")
_GLIFO_EN_PALABRA = re.compile(r"[☐□❏❑☒☑⊠]|\[\s*[xX✓✔]?\s*\]")
#: Lo que se lee como marca (frente a un glifo de recuadro vacío) en los trozos de un recuadro.
_PIEZAS_DE_MARCA = frozenset("☒☑⊠xX×✓✔")
_PIEZAS_DE_VACIO = frozenset("☐□❏❑")
#: El borde de un recuadro leído como texto («E]», «[O», «|Casado»): la palabra que lo lleva es el recuadro (y, si
#: sigue, su etiqueta pegada), no una letra con panza («SOLICITUD» sobre su «O», «DE» sobre su «D»).
_BORDES_LEIDOS = frozenset("[]|")
#: Hueco máximo (en anchos de casilla) entre una casilla y el texto que se toma como su etiqueta.
ETIQUETA_HUECO_MAX = 2.5
#: Lo único que cuenta como marca dentro de una pareja de recuadros pegados (lo demás puede ser un dígito).
MARCAS_DE_PAREJA = frozenset({"X", "x", "×", "☑", "☒", "✓", "✔", "[X]", "[x]"})
#: Lo que Tesseract lee igual en un recuadro vacío que en uno con un dígito (0 → «O», 1 → «|»): con tinta dentro y
#: solo esto leído, la casilla suelta queda dudosa (no se escribe [X]; se avisa).
LECTURAS_AMBIGUAS = frozenset({"O", "o", "D", "Q", "|", "(", ")", "[", "]"})
#: Lo que Tesseract suele «leer» en un recuadro vacío o marcado. Otra palabra dentro de la casilla (un dígito, una
#: letra) la deja dudosa: no se decide si está marcada y no se escribe.
GLIFOS_DE_CASILLA = frozenset({"D", "O", "o", "Q", "X", "x", "×", "□", "☐", "☑", "☒", "✓", "✔", "[]", "[", "]",
                               "|", "(", ")", "[X]", "[x]", "[", "]"})


@dataclass(frozen=True)
class CasillaDibujada:
    """Recuadro cuadrado detectado en la imagen. `caja` normalizada sobre la IMAGEN leída; `marcada` None = dudosa."""

    caja: Caja
    marcada: bool | None
    tinta: float
    #: Número de pareja (dos recuadros iguales casi pegados), 0 si va suelta: `conciliar_casillas` decide si es peine.
    pareja: int = 0
    #: Regla que decidió su estado (diagnóstico): `tinta_marcada`, `sin_tinta`, `tinta_intermedia`, `palabra_toca`,
    #: `lectura_ambigua`.
    regla: str = ""
    #: Palabras leídas que tocan el recuadro (diagnóstico de `palabra_toca`).
    toca: str = ""
    #: Marca clara (`marca_clara`: aspa clara o visto): una letra leída dentro sin confianza no la deja dudosa.
    clara: bool = False
    #: Forma de la marca vista (`aspa`, `visto`, `relleno`) o "" (sin marca o sin forma).
    forma: str = ""


def leer_pgm(ruta: Path):
    """PGM binario (P5, 8 bits) -> matriz numpy (alto, ancho) uint8, o None si no es un PGM legible."""
    import numpy as np

    datos = Path(ruta).read_bytes()
    if datos[:2] != b"P5":
        return None
    campos, i = [], 2
    while len(campos) < 3 and i < len(datos):
        while i < len(datos) and datos[i:i + 1].isspace():
            i += 1
        if datos[i:i + 1] == b"#":
            while i < len(datos) and datos[i:i + 1] != b"\n":
                i += 1
            continue
        j = i
        while j < len(datos) and not datos[j:j + 1].isspace():
            j += 1
        campos.append(int(datos[i:j]))
        i = j
    ancho, alto, maximo = campos
    if maximo > 255:
        return None
    cuerpo = datos[i + 1:i + 1 + ancho * alto]
    if len(cuerpo) < ancho * alto:
        return None
    return np.frombuffer(cuerpo, dtype=np.uint8).reshape(alto, ancho)


def _tramos(fila_bool) -> list[tuple[int, int]]:
    import numpy as np

    d = np.diff(np.concatenate(([0], fila_bool.astype(np.int8), [0])))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


#: Un trazo que cruza el recuadro (una marca a mano que se sale) alarga sus lados horizontales: se buscan con esta
#: holgura (en veces la normal) y los lados verticales se afinan donde la tinta llena la columna.
RECUADRO_CRUZADO_HOLGURA = 3


def _lados_verticales(gruesa, y: int, y2: int, a: int, b: int, lado: int, tol: int) -> tuple[int, int] | None:
    """Los lados verticales reales de un recuadro entre las filas `y` e `y2`, dentro de `[a, b]` (lados horizontales
    alargados por un trazo que los cruza): la columna más llena cerca de cada extremo, llena al menos el 85 % y a un
    lado de distancia de la otra (±`tol`). None si no los hay."""
    ancho = gruesa.shape[1]

    def llena(x: int) -> float:
        return float(gruesa[y:y2 + 1, max(0, x - 1):min(ancho, x + 2)].any(axis=1).mean())
    margen = RECUADRO_CRUZADO_HOLGURA * tol
    izq = max(range(max(0, a), min(ancho, a + margen + 1)), key=lambda x: (llena(x), -x), default=None)
    der = max(range(max(0, b - margen), min(ancho, b + 1)), key=lambda x: (llena(x), x), default=None)
    if izq is None or der is None or llena(izq) < 0.85 or llena(der) < 0.85 or abs((der + 1 - izq) - lado) > tol:
        return None
    return izq, der + 1                       # como los tramos: el final, exclusivo


def casillas_dibujadas(img, dpi: int | None, plazo_s: float | None = CASILLAS_PLAZO_S, *,
                       _reducir: bool = True) -> ResultadoCasillas:
    """Casillas cuadradas de un formulario dibujadas en la imagen (gris), sin bibliotecas de visión.

    Un lado horizontal es un tramo de tinta de longitud de casilla (`CASILLA_LADO_MM`) que no sigue más allá (una
    línea de tabla o un subrayado es más larga); se busca otro tramo igual a una distancia igual a su longitud
    (cuadrado) y los dos lados verticales llenos de tinta. Las filas se engrosan un píxel para tolerar un giro
    pequeño de escaneo. El interior (sin el borde) decide: con tinta (una X, un visto, relleno) es marcada; sin
    ella, vacía; en medio, dudosa (no se interpreta). Una letra «O» o «D» no tiene lados rectos y no pasa.

    Con plazo (`plazo_s`) y tope de candidatos: si se agota o hay demasiado ruido, ninguna casilla y el motivo
    (`ResultadoCasillas.motivo`). Por encima de `CASILLAS_DPI_MAX` la imagen se reduce antes de buscar, y cada
    casilla hallada se comprueba en la imagen original (el mínimo por bloques engorda la tinta: un anillo o los
    bordes gruesos de un recuadro dan cuadrados que no existen a la resolución real)."""
    import numpy as np

    if img is None or not dpi or img.size == 0:
        return ResultadoCasillas()
    limite = time.monotonic() + plazo_s if plazo_s else None
    alto0, ancho0 = img.shape
    img0, dpi0 = img, dpi
    k = max(1, int(dpi // CASILLAS_DPI_MAX)) if _reducir else 1
    if k > 1:                                     # mínimo por bloques k×k: un píxel de tinta basta
        img = img[:alto0 - alto0 % k, :ancho0 - ancho0 % k]
        img = img.reshape(img.shape[0] // k, k, img.shape[1] // k, k).min(axis=(1, 3))
        dpi = dpi / k
    alto, ancho = img.shape
    ancho_n, alto_n = ancho0 / k, alto0 / k       # normalización sobre la imagen original
    lmin = max(6, int(CASILLA_LADO_MM[0] / 25.4 * dpi))
    lmax = int(CASILLA_LADO_MM[1] / 25.4 * dpi) + 1
    tinta = img < UMBRAL_TINTA
    out = ResultadoCasillas()
    trabajo = 0
    gruesa = tinta.copy()
    gruesa[1:] |= tinta[:-1]
    gruesa[:-1] |= tinta[1:]
    lados: dict[int, list[tuple[int, int]]] = {}
    total = 0
    for y in range(alto):
        if limite is not None and time.monotonic() > limite:
            return ResultadoCasillas.sin_buscar("plazo_agotado")
        if not gruesa[y].any():
            continue
        cand = [(a, b) for a, b in _tramos(gruesa[y]) if lmin <= b - a <= lmax]
        if cand:
            lados[y] = cand
            total += len(cand)
            if total > CASILLAS_CANDIDATOS_MAX:
                return ResultadoCasillas.sin_buscar("demasiado_ruido")
    hallados: list[tuple[int, int, int, int]] = []
    con_holgura: set[tuple[int, int, int, int]] = set()     # hallados con los lados afinados (cruzados)
    usados: set[tuple[int, int]] = set()

    def demasiado(n: int) -> bool:
        return n > CASILLAS_TRABAJO_MAX
    for y in sorted(lados):
        if limite is not None and time.monotonic() > limite:
            return ResultadoCasillas.sin_buscar("plazo_agotado")
        for a, b in lados[y]:
            if (y, a) in usados:
                continue
            lado = b - a
            tol = max(2, lado // 8)
            hallado = False
            for y2 in range(y + lado - tol, min(alto, y + lado + tol + 1)):
                trabajo += 1 + len(lados.get(y2, ()))
                if demasiado(trabajo):
                    return ResultadoCasillas.sin_buscar("demasiado_trabajo")
                otro = next(((a2, b2) for a2, b2 in lados.get(y2, ()) if abs(a2 - a) <= tol and abs(b2 - b) <= tol),
                            None)
                if otro is None:
                    continue
                izq = gruesa[y:y2 + 1, max(0, a - 1):a + 2].any(axis=1).mean()
                der = gruesa[y:y2 + 1, max(0, b - 2):b + 1].any(axis=1).mean()
                if izq >= 0.85 and der >= 0.85:
                    hallados.append((a, y, b, y2))
                    hallado = True
                    for yy in range(y - 2, y + 3):
                        usados.add((yy, a))
                    for yy in range(y2 - 2, y2 + 3):
                        usados.update({(yy, otro[0])})
                    break
            # Un trazo que cruza el recuadro (una marca a mano que se sale) alarga sus lados horizontales: el lado
            # real puede ser más corto que el tramo; se busca el de abajo con más holgura y se afinan los verticales.
            holgura = RECUADRO_CRUZADO_HOLGURA * tol
            desde = y + max(lmin, lado - 2 * holgura) - tol
            for y2 in ([] if hallado else range(desde, min(alto, y + lado + tol + 1))):
                trabajo += 1 + len(lados.get(y2, ()))
                if demasiado(trabajo):
                    return ResultadoCasillas.sin_buscar("demasiado_trabajo")
                afinado = next((v for a2, b2 in lados.get(y2, ()) if abs(a2 - a) <= holgura and abs(b2 - b) <= holgura
                                for v in [_lados_verticales(gruesa, y, y2, min(a, a2), max(b, b2), y2 - y, tol)]
                                if v is not None), None)
                if afinado is None:
                    continue
                hallados.append((afinado[0], y, afinado[1], y2))
                con_holgura.add(hallados[-1])
                for yy in range(y - 2, y + 3):
                    usados.add((yy, a))
                break
            if len(hallados) >= CASILLAS_MAX_POR_IMAGEN:
                break
        if len(hallados) >= CASILLAS_MAX_POR_IMAGEN:   # quedan recuadros sin mirar: se dice
            out.descartar("tope")
            break
    # Un recuadro de trazo grueso da varios lados por arista: contornos anidados o desplazados unos píxeles. Un
    # recuadro físico, una casilla: se queda la mayor y se juntan con ella las que solapan (por cajas, no por texto).
    hallados.sort(key=lambda c: (c[2] - c[0]) * (c[3] - c[1]), reverse=True)
    # Un marco que encierra dos o más recuadros menores no es una casilla: mandan los de dentro.
    marcos = {f for f in hallados if _encierra_varios(f, hallados, _solape_px,
                                                      lambda c: (c[2] - c[0]) * (c[3] - c[1]))}
    hallados = [c for c in hallados if c not in marcos]
    finales: list[tuple[int, int, int, int]] = []
    for c in hallados:
        if not any(_solape_px(c, f) >= SOLAPE_MISMO_RECUADRO for f in finales):
            finales.append(c)
    cruzados = {f for f in finales if any(_solape_px(f, h) >= SOLAPE_MISMO_RECUADRO for h in con_holgura)}
    n_antes = len(finales)
    todas = list(finales)
    finales, parejas = _sin_peines(finales)
    out.descartar("peine", n_antes - len(finales))

    def interior_de(x0: int, y0: int, x1: int, y1: int):
        m = max(2, (x1 - x0) // 5)
        return tinta[y0 + m:y1 - m + 1, x0 + m:x1 - m + 1]

    def interior_para_la_forma(x0: int, y0: int, x1: int, y1: int):
        # La forma se juzga en el interior del recuadro con sus lados reales: el de arriba se halla una fila antes
        # (filas engrosadas) y el de abajo por su primera fila; así el interior queda centrado sobre la marca (en un
        # recuadro pequeño, a 200 ppp, el otro dejaba fuera el pie de un aspa buena). `x1` es exclusivo.
        def lleno(y: int, capa) -> bool:
            return 0 <= y < alto and float(capa[y, x0:x1].mean()) >= 0.5
        arriba = y0 if lleno(y0, tinta) else y0 + 1
        abajo = y1
        while lleno(abajo + 1, gruesa):
            abajo += 1
        if not lleno(abajo, tinta):
            abajo -= 1
        return interior_de(x0, arriba, x1 - 1, abajo)

    def tinta_interior(x0: int, y0: int, x1: int, y1: int) -> float:
        interior = interior_de(x0, y0, x1, y1)
        return float(interior.mean()) if interior.size else 0.0

    def caja_n(x0: int, y0: int, x1: int, y1: int) -> Caja:
        return Caja(x0 / ancho_n, y0 / alto_n, (x1 - x0) / ancho_n, (y1 - y0) / alto_n)
    for x0, y0, x1, y1 in sorted(set(todas) - set(finales), key=lambda c: (c[1], c[0])):
        out.quitar(CasillaDibujada(caja_n(x0, y0, x1, y1), None, round(tinta_interior(x0, y0, x1, y1), 4), 0, "peine"))
    for x0, y0, x1, y1 in sorted(finales, key=lambda c: (c[1], c[0])):
        f = tinta_interior(x0, y0, x1, y1)
        if f >= CASILLA_RELLENA_MIN:              # viñeta «■», icono o casilla rellena: no se escribe, se avisa
            out.descartar("rellena")
            out.rellenas = [*(out.rellenas or []), caja_n(x0, y0, x1, y1)]
            continue
        marcada = True if f >= CASILLA_MARCADA_MIN else False if f <= CASILLA_VACIA_MAX else None
        regla = "tinta_marcada" if marcada else "sin_tinta" if marcada is False else "tinta_intermedia"
        if marcada is False and (x0, y0, x1, y1) in cruzados:
            # Hallado con holgura (un trazo lo cruza) y sin tinta dentro: una marca que solo cruza una esquina no
            # es «[ ]»; dudosa.
            marcada, regla = None, "cruzado_sin_tinta"
        medidas: dict = {}
        if marcada and _forma_de_marca(interior_para_la_forma(x0, y0, x1, y1), medidas) is None:
            # Tinta sin forma de marca (un dígito, una letra, un dibujo): no se escribe [X] solo por la tinta.
            marcada, regla = None, "tinta_sin_forma"
        out.append(CasillaDibujada(caja_n(x0, y0, x1, y1), marcada, round(f, 4), parejas.get((x0, y0, x1, y1), 0),
                                   regla, clara=bool(marcada) and marca_clara(medidas), forma=medidas.get("forma", "")))
    res = _en_original(out, img0, dpi0, k) if k > 1 else out
    return _fila_sin_recuadro(_grupo_con_rellena(res), img0) if _reducir else res


#: Dos recuadros alineados son del mismo grupo si entre uno y el siguiente hay como mucho esto (en lados). Por
#: renglón (`_alineadas(renglon=True)`), más lejos también, si no hay otra casilla en medio.
GRUPO_PASO_MAX = 8.0


def _alineadas(ref: Caja, cajas: Sequence[Caja], ejes: tuple[bool, ...] = (True, False), *,
               renglon: bool = False) -> set[int]:
    """Las cajas del tamaño de `ref` (±15 %) en su fila o en su columna (`ejes`: True = fila), seguidas desde ella
    (entre una y la siguiente, como mucho `GRUPO_PASO_MAX` lados). Con `renglon`, en la fila una más lejos también
    es del grupo si entre las dos no hay otra casilla (de otro tamaño): «Sí [ ]» y «No [relleno]» muy separados
    siguen siendo la misma pregunta (sin medir: puede juntar dos preguntas de un renglón, y deja dudosa de más)."""
    out: set[int] = set()
    for en_fila in ejes:
        def pos(c: Caja) -> float:
            return c.x if en_fila else c.y
        lado = ref.w if en_fila else ref.h

        def en_linea(c: Caja) -> bool:
            return (abs((c.y + c.h / 2) - (ref.y + ref.h / 2)) < ref.h / 2 if en_fila
                    else abs((c.x + c.w / 2) - (ref.x + ref.w / 2)) < ref.w / 2)
        alineadas = [i for i, c in enumerate(cajas) if 0.85 <= c.w / max(ref.w, 1e-9) <= 1.15 and en_linea(c)]
        ya = set(alineadas)
        otras = [c for i, c in enumerate(cajas) if i not in ya and en_linea(c)]
        for sentido in (1, -1):
            ultima = pos(ref)
            for i in sorted((i for i in alineadas if sentido * (pos(cajas[i]) - pos(ref)) > 0),
                            key=lambda i: sentido * pos(cajas[i])):
                lejos = sentido * (pos(cajas[i]) - ultima) > GRUPO_PASO_MAX * lado
                en_medio = any(min(ultima, pos(cajas[i])) < pos(c) < max(ultima, pos(cajas[i])) for c in otras)
                if lejos and (not (renglon and en_fila) or en_medio):
                    break
                out.add(i)
                ultima = pos(cajas[i])
    return out


def _relleno_lejos(rellenas: Sequence[Caja], cajas: Sequence[Caja]) -> list[set[int]]:
    """Por relleno, las casillas de su tamaño lejos en su renglón (sin otra en medio) que no son del grupo seguido
    de NINGÚN relleno: lo que avisa `_grupo_con_rellena` y descuenta `_relleno_lejano` (la misma cuenta)."""
    cerca = set().union(*(_alineadas(r, cajas) for r in rellenas))
    return [_alineadas(r, cajas, (True,), renglon=True) - cerca for r in rellenas]


def _grupo_con_rellena(cs: "ResultadoCasillas") -> "ResultadoCasillas":
    """Un recuadro descartado por relleno (`rellena`: la opción elegida rellena o con un aspa gruesa) alineado, en
    fila o en columna, con casillas de su tamaño seguidas: todo ese grupo queda dudoso (`grupo_con_rellena`); si no,
    las demás saldrían «[ ]» con la elegida callada. Más lejos en su renglón (sin otra casilla en medio), un relleno
    no se distingue en la imagen de una viñeta «■» al principio de una línea con casillas: aquí se avisa
    (`descartadas["relleno_en_su_renglon"]`, uno por relleno) y lo decide `_relleno_lejano` con las palabras."""
    rellenas = getattr(cs, "rellenas", None) or []
    if not rellenas or not cs:
        return cs
    cajas = [c.caja for c in cs]
    malas = set().union(*(_alineadas(r, cajas) for r in rellenas))
    lejos = sum(1 for x in _relleno_lejos(rellenas, cajas) if x)
    if not malas and not lejos:
        return cs
    out = _con_estados(cs, [replace(c, marcada=None, regla="grupo_con_rellena") if i in malas else c
                            for i, c in enumerate(cs)])
    out.descartar("relleno_en_su_renglon", lejos)
    return out


#: Reglas que dejan dudosa una casilla que era, o pudo ser, una marca aunque tenga poca tinta: las de
#: `MotorOcr._letras_en_marcadas` (era [X]); `cruzado_sin_tinta` (un trazo la cruza); `glifo_contradice` (con poca
#: tinta, lo leído que la contradice era una marca; con tinta, ya es fuente por la tinta).
_ERA_MARCADA = frozenset({"letra_leida", "letra_dudosa", "letra_sin_comprobar", "cruzado_sin_tinta",
                          "glifo_contradice"})


def _propagar_dudas(cs: Sequence["CasillaDibujada"]) -> Sequence["CasillaDibujada"]:
    """Pasada FINAL, tras todas las reglas (`casillas_en_lineas`, con lo que dejaron `_letras_en_marcadas` y la
    conciliación): una casilla con tinta, o que era [X], que acaba dudosa deja dudoso su grupo alineado
    (`_alineadas`, en fila, por renglón, y en columna): `grupo_dudoso`. Si alguna de ellas tenía tinta (otra [X]),
    también su grupo, hasta que no cambie nada. Si no, las demás saldrían «[ ]» con la elegida callada. También una
    `sin_etiqueta` con tinta (la elegida sin texto leído): un icono alineado con casillas de su tamaño cuesta
    dudosas, nunca un estado falso. Sin freno: una [X] teñida solo por su columna cae aunque su fila parezca
    completa (dos listas verticales en paralelo hacen «filas» que no son una pregunta; sin saber si es una matriz de
    verdad, se prefiere perder a equivocarse). Sin cambios, devuelve la misma lista."""
    if len(cs) < 2:
        return cs
    cajas = [c.caja for c in cs]

    def fuente(c: "CasillaDibujada") -> bool:   # con tinta, o era (o pudo ser) una marca
        return c.tinta > CASILLA_VACIA_MAX or c.regla in _ERA_MARCADA
    pendientes = [i for i, c in enumerate(cs) if c.marcada is None and fuente(c)]
    vistas, malas = set(pendientes), set()
    while pendientes:
        for j in _alineadas(cajas[pendientes.pop()], cajas, renglon=True):
            if cs[j].marcada is not None:
                malas.add(j)
            if j not in vistas and fuente(cs[j]):
                vistas.add(j)
                pendientes.append(j)
    if not malas:
        return cs
    return _con_estados(cs, [replace(c, marcada=None, regla="grupo_dudoso") if i in malas else c
                             for i, c in enumerate(cs)])


#: Tolerancia del paso de una fila de recuadros (fracción del paso).
FILA_PASO_TOL = 0.15
#: Donde falta un recuadro de la fila, sus lados de arriba y abajo cubiertos al menos esto (un recuadro cruzado
#: conserva sus lados; una etiqueta no los tiene).
FILA_LADO_MIN = 0.6


def _fila_sin_recuadro(cs: "ResultadoCasillas", img) -> "ResultadoCasillas":
    """Una fila o una columna de dos o más recuadros del mismo tamaño a la que le falta uno: donde iría (un hueco de
    dos o más pasos entre dos, o un paso antes del primero o después del último) hay un recuadro con sus lados de
    arriba y abajo y algo dentro (un recuadro cruzado o tachado que no se vio). Ninguna de esa fila o columna se da
    por buena (`fila_sin_recuadro`, dudosas) y se avisa (`descartadas["falta_recuadro"]`): el grupo no se presenta
    como contestado (con [ ] en las vistas y la elegida callada)."""
    if len(cs) < 2:
        return cs
    tinta = img < UMBRAL_TINTA
    alto, ancho = tinta.shape
    casillas = list(cs)

    def falta_en(x: float, y: float, c: Caja) -> bool:
        x0, y0 = int(x * ancho), int(y * alto)
        x1, y1 = int((x + c.w) * ancho) + 1, int((y + c.h) * alto) + 1
        if x0 < 0 or y0 < 0 or x1 > ancho or y1 > alto:
            return False
        zona = tinta[y0:y1, x0:x1]

        def lado_h(yy: int) -> float:              # el lado horizontal en la fila yy (±2 filas), cubierto
            banda = tinta[max(0, yy - 2):min(alto, yy + 3), x0:x1]
            return float(banda.any(axis=0).mean()) if banda.size else 0.0
        # Donde iría hay un recuadro (sus lados de arriba y abajo) con algo dentro; no una etiqueta.
        return (zona.size > 0 and float(zona.mean()) > CASILLA_VACIA_MAX
                and min(lado_h(y0), lado_h(y1 - 1)) >= FILA_LADO_MIN)
    faltan, malas = 0, set()
    for en_fila in (True, False):
        def pos(c: Caja) -> float:
            return c.x if en_fila else c.y
        lineas: list[list[int]] = []
        for i in sorted(range(len(casillas)), key=lambda i: (pos(casillas[i].caja), casillas[i].caja.y)):
            c = casillas[i].caja
            for f in lineas:
                u = casillas[f[0]].caja
                junto = (abs((u.y + u.h / 2) - (c.y + c.h / 2)) < u.h / 2 if en_fila
                         else abs((u.x + u.w / 2) - (c.x + c.w / 2)) < u.w / 2)
                if junto and 0.85 <= c.w / max(u.w, 1e-9) <= 1.15:
                    f.append(i)
                    break
            else:
                lineas.append([i])
        for f in lineas:
            if len(f) < 2:
                continue
            f.sort(key=lambda i: pos(casillas[i].caja))
            ps = [pos(casillas[i].caja) for i in f]
            pasos = [b - a for a, b in zip(ps, ps[1:])]
            base = min(pasos)
            if base <= 0:
                continue
            huecos: list[tuple[float, Caja]] = []      # (posición donde iría, recuadro de referencia)
            for k, paso in enumerate(pasos):
                n = round(paso / base)
                if n >= 2 and abs(paso - n * base) <= FILA_PASO_TOL * base * n:
                    huecos += [(ps[k] + j * base, casillas[f[k]].caja) for j in range(1, n)]
            huecos += [(ps[0] - base, casillas[f[0]].caja), (ps[-1] + base, casillas[f[-1]].caja)]
            n_f = sum(1 for p, c in huecos if falta_en(p if en_fila else c.x, c.y if en_fila else p, c))
            if n_f:
                faltan += n_f
                malas.update(f)
    if not faltan:
        return cs
    out = _con_estados(cs, [replace(c, marcada=None, regla="fila_sin_recuadro") if i in malas else c
                            for i, c in enumerate(casillas)])
    out.descartar("falta_recuadro", faltan)
    return out


def _en_original(cs: ResultadoCasillas, img0, dpi0: float, k: int) -> ResultadoCasillas:
    """Cada casilla hallada en la imagen reducida se busca otra vez, sin reducir, en su recorte de la original: si
    no está, era un artefacto de la reducción y no se escribe; si está, valen su caja y su tinta reales. Dos que
    caen en el mismo recuadro original quedan en una."""
    alto0, ancho0 = img0.shape
    res = ResultadoCasillas()
    res.motivo = cs.motivo
    res.descartadas = dict(cs.descartadas or {}) or None
    res.quitadas = list(cs.quitadas or []) or None
    res.rellenas = list(cs.rellenas or []) or None
    margen = 2 * k + 2
    vistas: list[Caja] = []
    for c in cs:
        x0 = max(0, int(c.caja.x * ancho0) - margen)
        y0 = max(0, int(c.caja.y * alto0) - margen)
        x1 = min(ancho0, int((c.caja.x + c.caja.w) * ancho0) + margen + 1)
        y1 = min(alto0, int((c.caja.y + c.caja.h) * alto0) + margen + 1)
        dentro = casillas_dibujadas(img0[y0:y1, x0:x1], dpi0, plazo_s=None, _reducir=False)
        for motivo, n in (dentro.descartadas or {}).items():
            res.descartar(motivo, n)
        if not dentro:
            if not dentro.descartadas:              # no confirmada a la resolución real: se avisa, no se calla
                res.descartar("no_confirmada")
            continue
        d = max(dentro, key=lambda x: x.caja.w * x.caja.h)
        w, h = x1 - x0, y1 - y0
        caja = Caja((x0 + d.caja.x * w) / ancho0, (y0 + d.caja.y * h) / alto0, d.caja.w * w / ancho0,
                    d.caja.h * h / alto0)
        if any(_solape(caja, v) >= 0.5 for v in vistas):
            continue
        vistas.append(caja)
        res.append(CasillaDibujada(caja, d.marcada, d.tinta, c.pareja, d.regla, clara=d.clara, forma=d.forma))
    return res


#: Una marca: aspa (las dos diagonales cubiertas y casi toda la tinta sobre ellas), visto (nada arriba a la
#: izquierda, tinta arriba a la derecha y abajo a la izquierda: un dígito o una letra ocupan arriba a la izquierda)
#: o relleno. Fracciones del interior del recuadro.
MARCA_DIAGONAL_MIN = 0.6
MARCA_EN_DIAGONALES_MIN = 0.75
MARCA_RELLENO_MIN = 0.45
VISTO_VACIO_MAX = 0.05
VISTO_TINTA_MIN = 0.03
#: Un aspa deja vacíos los ejes entre sus brazos: de los cuatro puntos medios de los lados de la caja de su propia
#: tinta (a esta fracción del alto o el ancho desde su centro: arriba, abajo, izquierda, derecha), como mucho
#: `MARCA_EJES_MAX` con tinta. Una mancha o un dígito grueso («0», «8», «1») que cubre las diagonales llega
#: también a esos puntos. Sobre la caja de la tinta y no del interior: un aspa impresa de trazo grueso, pequeña o
#: descentrada en el recuadro sigue dejándolos vacíos (medido en 0,35 del interior: ocr11 perdió aspas buenas).
MARCA_EJE_DISTANCIA = 0.45
MARCA_EJES_MAX = 1
#: Un relleno cubre todo el interior: cada uno de sus nueve tercios con al menos esta tinta (un «1» o un «8» en
#: negrita deja vacíos los lados).
MARCA_RELLENO_CELDA_MIN = 0.3


#: Un aspa clara: las dos diagonales casi enteras, casi toda la tinta sobre ellas y ningún eje con tinta.
ASPA_CLARA_DIAGONAL_MIN = 0.85
ASPA_CLARA_EN_DIAGONALES_MIN = 0.9


def aspa_clara(medidas: dict) -> bool:
    """Con las medidas de `_forma_de_marca` (de un aspa): `ASPA_CLARA_*` y ningún eje con tinta."""
    return (medidas.get("forma") == "aspa" and min(medidas["baja"], medidas["sube"]) >= ASPA_CLARA_DIAGONAL_MIN
            and medidas["en_banda"] >= ASPA_CLARA_EN_DIAGONALES_MIN and medidas["en_ejes"] == 0)


def marca_clara(medidas: dict) -> bool:
    """Una marca clara: un aspa clara (`aspa_clara`) o un visto (que ya pasó la forma estricta, `_trazo_de_visto`).
    Una letra leída dentro sin confianza no la deja dudosa; con confianza, sí."""
    return aspa_clara(medidas) or medidas.get("forma") == "visto"


def _forma_de_marca(interior, medidas: dict | None = None) -> str | None:
    """«aspa», «visto», «relleno» o None si la tinta del interior no tiene forma de marca (un dígito, una letra, una
    mancha centrada). Sin bibliotecas: muestreo de las diagonales con una holgura de un 8 % del lado."""
    import numpy as np

    if interior is None or interior.size == 0 or not interior.any():
        return None
    h, w = interior.shape
    if float(interior.mean()) >= MARCA_RELLENO_MIN and h >= 3 and w >= 3 and all(
            float(interior[i * h // 3:(i + 1) * h // 3, j * w // 3:(j + 1) * w // 3].mean()) >= MARCA_RELLENO_CELDA_MIN
            for i in range(3) for j in range(3)):
        return "relleno"
    r = max(1, round(0.08 * min(h, w)))
    n = max(h, w)
    t = np.linspace(0.0, 1.0, n)
    ys, xs = np.rint(t * (h - 1)).astype(int), np.rint(t * (w - 1)).astype(int)

    def cubierta(filas, cols) -> np.ndarray:
        return np.array([interior[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1].any() for y, x in zip(filas, cols)])
    baja = cubierta(ys, xs)                        # de arriba-izquierda a abajo-derecha
    sube = cubierta(ys[::-1], xs)                  # de abajo-izquierda a arriba-derecha
    yy, xx = np.mgrid[0:h, 0:w]
    rb = max(2, round(0.2 * min(h, w)))            # el grosor de un trazo (y un poco de desenfoque) cabe
    banda = (np.abs(yy / max(h - 1, 1) - xx / max(w - 1, 1)) * min(h, w) <= rb) | \
        (np.abs((h - 1 - yy) / max(h - 1, 1) - xx / max(w - 1, 1)) * min(h, w) <= rb)
    en_banda = float(interior[banda].sum()) / float(interior.sum())
    filas_t, cols_t = np.nonzero(interior)
    y0, y1, x0, x1 = filas_t.min(), filas_t.max(), cols_t.min(), cols_t.max()
    cy, cx, th, tw = (y0 + y1) / 2, (x0 + x1) / 2, y1 - y0 + 1, x1 - x0 + 1
    ejes = [(cy - MARCA_EJE_DISTANCIA * th, cx), (cy + MARCA_EJE_DISTANCIA * th, cx),
            (cy, cx - MARCA_EJE_DISTANCIA * tw), (cy, cx + MARCA_EJE_DISTANCIA * tw)]
    en_ejes = sum(1 for y, x in ejes if cubierta([int(round(float(y)))], [int(round(float(x)))])[0])
    if medidas is not None:
        medidas.update(baja=float(baja.mean()), sube=float(sube.mean()), en_banda=en_banda, en_ejes=en_ejes)
    if (baja.mean() >= MARCA_DIAGONAL_MIN and sube.mean() >= MARCA_DIAGONAL_MIN and en_banda >= MARCA_EN_DIAGONALES_MIN
            and en_ejes <= MARCA_EJES_MAX):
        if medidas is not None:
            medidas["forma"] = "aspa"
        return "aspa"
    mh, mw = h // 2, w // 2
    if (float(interior[:mh, :mw].mean()) <= VISTO_VACIO_MAX and float(interior[:mh, mw:].mean()) >= VISTO_TINTA_MIN
            and float(interior[mh:, :mw].mean()) >= VISTO_TINTA_MIN and _trazo_de_visto(interior)):
        if medidas is not None:
            medidas["forma"] = "visto"
        return "visto"
    return None


#: Un visto es un trazo continuo (la pieza mayor con casi toda la tinta) con el vértice abajo: en su franja de
#: abajo (`VISTO_FRANJA` del alto de su tinta) la tinta es estrecha y no está en un lado; a su izquierda sube un
#: brazo corto; a su derecha, otro hasta arriba, en diagonal (a media altura, entre el vértice y lo alto). Así no
#: son vistos una «/», una «J», un «1» con pie ni manchas sueltas. Fracciones de la caja de su tinta.
VISTO_CONTINUO_MIN = 0.9
VISTO_FRANJA = 0.12
#: En la franja de abajo, la tinta no ocupa más de esta fracción del ancho de la marca (el pie de un «1» o la curva
#: de una «J» lo ocupan casi entero; el vértice de un visto de trazo grueso recortado por el interior, la mitad).
VISTO_VERTICE_ANCHO_MAX = 0.6
VISTO_VERTICE_X = (0.15, 0.7)
VISTO_BRAZO_CORTO_ALTO = 0.75
VISTO_BRAZO_LARGO_MIN = 0.25
VISTO_DIAGONAL_MIN = 0.1


def _pieza_mayor(tinta) -> int:
    """Píxeles de la mayor pieza de tinta (vecindad de 8)."""
    import numpy as np

    vistos = np.zeros(tinta.shape, bool)
    h, w = tinta.shape
    mayor = 0
    for y0, x0 in zip(*np.nonzero(tinta)):
        if vistos[y0, x0]:
            continue
        vistos[y0, x0] = True
        pila, n = [(int(y0), int(x0))], 0
        while pila:
            y, x = pila.pop()
            n += 1
            for yy in range(max(0, y - 1), min(h, y + 2)):
                for xx in range(max(0, x - 1), min(w, x + 2)):
                    if tinta[yy, xx] and not vistos[yy, xx]:
                        vistos[yy, xx] = True
                        pila.append((yy, xx))
        mayor = max(mayor, n)
    return mayor


def _trazo_de_visto(interior) -> bool:
    import numpy as np

    total = int(interior.sum())
    if total == 0 or _pieza_mayor(interior) < VISTO_CONTINUO_MIN * total:
        return False
    ys, xs = np.nonzero(interior)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    if y1 == y0 or x1 == x0:
        return False
    u, v = (xs - x0) / (x1 - x0), (ys - y0) / (y1 - y0)       # v = 1 abajo
    abajo, arriba = v >= 1 - VISTO_FRANJA, v <= VISTO_FRANJA
    if np.ptp(u[abajo]) > VISTO_VERTICE_ANCHO_MAX:
        return False
    uv = float(u[abajo].mean())
    if not VISTO_VERTICE_X[0] <= uv <= VISTO_VERTICE_X[1]:
        return False
    if not ((u < uv - VISTO_DIAGONAL_MIN) & (v <= VISTO_BRAZO_CORTO_ALTO)).any():
        return False
    ua = float(u[arriba].mean())
    if ua < uv + VISTO_BRAZO_LARGO_MIN:
        return False
    medio = (v >= 0.4) & (v <= 0.6) & (u > uv)
    if not medio.any():
        return False
    um = float(u[medio].mean())
    return uv + VISTO_DIAGONAL_MIN <= um <= ua - VISTO_DIAGONAL_MIN


def _solape_px(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """Fracción de la caja de píxeles `a` (x0, y0, x1, y1) cubierta por `b`."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    area = (a[2] - a[0]) * (a[3] - a[1])
    return w * h / area if w > 0 and h > 0 and area > 0 else 0.0


def _sin_peines(cajas: list[tuple[int, int, int, int]]
                ) -> tuple[list[tuple[int, int, int, int]], dict[tuple[int, int, int, int], int]]:
    """Quita los recuadros que forman un peine: `PEINE_MIN` o más del mismo tamaño, alineados y casi pegados. Las
    cadenas de dos se quedan, numeradas como pareja (caja -> número), para decidir con lo leído."""
    quitar: set[int] = set()
    parejas: dict[tuple[int, int, int, int], int] = {}
    orden = sorted(range(len(cajas)), key=lambda k: (cajas[k][1], cajas[k][0]))
    for k in orden:
        if k in quitar:
            continue
        cadena = [k]
        while True:
            x0, y0, x1, y1 = cajas[cadena[-1]]
            lado = x1 - x0
            sig = next((j for j in orden if j not in cadena and abs(cajas[j][1] - y0) <= max(2, lado // 6)
                        and abs((cajas[j][2] - cajas[j][0]) - lado) <= max(2, lado // 6)
                        and 0 <= cajas[j][0] - x1 <= PEINE_HUECO_MAX * lado), None)
            if sig is None:
                break
            cadena.append(sig)
        if len(cadena) >= PEINE_MIN:
            quitar.update(cadena)
        elif len(cadena) == 2 and not any(cajas[j] in parejas for j in cadena):
            for j in cadena:
                parejas[cajas[j]] = len(parejas) // 2 + 1
    return [c for k, c in enumerate(cajas) if k not in quitar], parejas


def _sin_glifos(texto: str) -> str:
    """La palabra sin glifos de recuadro (☐, ☒, [X]…); vacía si toda ella eran trozos de un recuadro."""
    t = _GLIFO_EN_PALABRA.sub("", texto).strip()
    return "" if all(ch in _PIEZAS_DE_RECUADRO for ch in t) else t


def _toca(p: Caja, c: Caja) -> bool:
    return _solape(p, c) >= CASILLA_TOQUE_MIN or _solape(c, p) >= CASILLA_TOQUE_MIN


def _encierra_varios(marco, todas, solape, area) -> bool:
    """El marco contiene casi enteros (el 90 % de cada uno) dos o más recuadros distintos de menos de la mitad de su
    área: es un marco alrededor de casillas, no una casilla."""
    dentro = [c for c in todas if c is not marco and area(c) < 0.5 * area(marco) and solape(c, marco) >= 0.9]
    distintos: list = []
    for c in sorted(dentro, key=area, reverse=True):
        if not any(solape(c, d) >= SOLAPE_MISMO_RECUADRO for d in distintos):
            distintos.append(c)
    return len(distintos) >= 2


def _interior(c: Caja) -> Caja:
    """El interior de un recuadro sin su borde (el mismo margen, un quinto del lado, con que se mide su tinta)."""
    return Caja(c.x + c.w / 5, c.y + c.h / 5, c.w * 3 / 5, c.h * 3 / 5)


def _lectura_de_borde(texto: str) -> bool:
    """Una lectura corta (hasta tres caracteres) con el borde de un recuadro («E]», «[7]», «-[]»): es lo que
    Tesseract «lee» de un recuadro, no texto."""
    return len(texto) <= 3 and bool(set(texto) & _BORDES_LEIDOS)


def _una_por_recuadro(casillas: Sequence[CasillaDibujada]) -> list[CasillaDibujada]:
    """Un recuadro físico, una casilla: las cajas que se cubren (`SOLAPE_MISMO_RECUADRO`) se juntan en la mayor. Si
    sus contornos dicen estados distintos, dudosa (`contornos_contradicen`), nunca [X]. Un marco que encierra dos o
    más recuadros menores no es una casilla: se quita y mandan los de dentro."""
    cajas = [c.caja for c in casillas]
    marcos = {i for i, c in enumerate(cajas)
              if _encierra_varios(c, cajas, _solape, lambda k: k.w * k.h)}
    out: list[CasillaDibujada] = []
    for c in sorted((c for i, c in enumerate(casillas) if i not in marcos), key=lambda c: c.caja.w * c.caja.h,
                    reverse=True):
        k = next((i for i, f in enumerate(out) if _solape(c.caja, f.caja) >= SOLAPE_MISMO_RECUADRO), None)
        if k is None:
            out.append(c)
        elif out[k].marcada is not None and out[k].marcada != c.marcada:
            out[k] = replace(out[k], marcada=None, regla="contornos_contradicen")
    return sorted(out, key=lambda c: (c.caja.y, c.caja.x))


def conciliar_casillas(tsv: str, casillas: Sequence[CasillaDibujada], pagina_tsv: int | None = None
                       ) -> ResultadoCasillas:
    """Casillas frente a lo que leyó Tesseract en la misma imagen. Un recuadro físico da UNA casilla: las cajas
    dibujadas que se solapan se juntan (`_una_por_recuadro`) y lo que Tesseract leyó del recuadro (su glifo, sus
    trozos) no es otra casilla (`lineas_de_tsv` lo junta con ella). Ante la duda, dudosa y se avisa:

    - una palabra que no es la lectura típica de un recuadro (`GLIFOS_DE_CASILLA`) y toca la casilla (cubre al menos
      `CASILLA_TOQUE_MIN` de ella, o ella de la palabra) la deja dudosa: no se dice marcada ni vacía;
    - un glifo leído en el recuadro que contradice la tinta (☐ o «[ ]» con tinta de marca; X o ☒ sin tinta) la deja
      dudosa (`glifo_contradice`): nunca se escribe [X] por un glifo contra la tinta;
    - una pareja de recuadros pegados en la que alguno tiene tinta sin glifo de casilla leído dentro (los dígitos de
      un día o un mes) es un peine: no se escribe ninguna de las dos (`descartadas["peine"]`).

    Conserva `motivo` y `descartadas` de la búsqueda."""
    lista = _una_por_recuadro(casillas)
    out = ResultadoCasillas(lista)
    out.motivo = getattr(casillas, "motivo", None)
    out.descartadas = dict(getattr(casillas, "descartadas", None) or {}) or None
    out.quitadas = list(getattr(casillas, "quitadas", None) or []) or None
    if not lista:
        return out
    filas = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    ancho = alto = None
    for f in filas:
        if f.get("level") == "1" and (pagina_tsv is None or f.get("page_num") == str(pagina_tsv)):
            try:
                ancho, alto = int(f["width"]), int(f["height"])
            except (KeyError, TypeError, ValueError):
                pass
            break
    if not ancho or not alto:
        return out
    palabras: list[tuple[Caja, bool]] = []          # (caja, es glifo de casilla)
    textos: list[str] = []
    marcas: list[tuple[Caja, bool]] = []            # (caja, es una marca leída: X, ✓…)
    seguras: list[Caja] = []                        # marcas leídas con confianza (`RECUADROS_CONFIANZA_MIN`)
    ambiguas: list[tuple[Caja, bool]] = []          # (caja, es una lectura que puede ser un dígito: O, |…)
    piezas: list[tuple[Caja, str]] = []             # (caja, texto) de lo que es solo trozos de un recuadro
    for f in filas:
        if f.get("level") != "5" or (pagina_tsv is not None and f.get("page_num") != str(pagina_tsv)):
            continue
        texto = (f.get("text") or "").strip()
        try:
            conf = float(f["conf"])
            x, y, w, h = (int(f[k]) for k in ("left", "top", "width", "height"))
        except (KeyError, TypeError, ValueError):
            continue
        if texto and conf >= 0:
            caja = Caja(x / ancho, y / alto, w / ancho, h / alto)
            palabras.append((caja, texto in GLIFOS_DE_CASILLA or not _sin_glifos(texto)))
            textos.append(texto)
            marcas.append((caja, texto in MARCAS_DE_PAREJA))
            if texto in MARCAS_DE_PAREJA and conf >= 100 * RECUADROS_CONFIANZA_MIN:
                seguras.append(caja)
            ambiguas.append((caja, texto in LECTURAS_AMBIGUAS))
            if not _sin_glifos(texto):
                piezas.append((caja, texto))

    def tinta_sin_marca(c: CasillaDibujada) -> bool:
        # En una pareja solo vale como marca una X o un visto leído dentro (no «O», «|», «[», que son dígitos).
        return c.tinta > CASILLA_VACIA_MAX and not any(m and _solape(p, c.caja) >= 0.5 for p, m in marcas)

    def leido(c: CasillaDibujada) -> set[bool]:
        # Lo que dicen los trozos leídos en el recuadro: marca (X, ☒, ✓) o recuadro vacío (☐, «[» y «]» sin marca).
        t = "".join(tx for p, tx in piezas if _toca(p, c.caja))
        marca = any(ch in _PIEZAS_DE_MARCA for ch in t)
        vacio = any(ch in _PIEZAS_DE_VACIO for ch in t) or ("[" in t and "]" in t and not marca)
        return {v for v, si in ((True, marca), (False, vacio)) if si}

    # Tinta sin forma de marca pero una marca leída dentro con confianza (X, ✓, ☒): marcada por lo leído, no solo
    # por la tinta. Después pasa por la lectura aparte (`MotorOcr._comprobar_marcas_leidas`), como las demás.
    lista = [replace(c, marcada=True, regla="marca_leida")
             if c.marcada is None and c.regla == "tinta_sin_forma" and c.tinta > CASILLA_VACIA_MAX
             and any(_solape(p, c.caja) >= 0.5 for p in seguras) else c for c in lista]
    peines = {c.pareja for c in lista if c.pareja and tinta_sin_marca(c)}
    por_pareja: dict[int, list[CasillaDibujada]] = {}
    for c in lista:
        if c.pareja:
            por_pareja.setdefault(c.pareja, []).append(c)
    # Una pareja con las dos marcadas es un campo de dos caracteres, no «Sí/No»: tampoco se escribe.
    # Marcada por la tinta o con una marca leída dentro (con o sin confianza: aquí no se escribe nada, se descarta).
    peines |= {n for n, cs in por_pareja.items()
               if len(cs) == 2 and all(c.marcada or (c.tinta > CASILLA_VACIA_MAX and not tinta_sin_marca(c))
                                       for c in cs)}
    quedan = []
    for c in lista:
        if c.pareja in peines:
            out.descartar("peine")
            out.quitar(replace(c, marcada=None, regla="peine"))
            continue
        tocan = [k for k, (p, g) in enumerate(palabras) if not g and _toca(p, c.caja)]
        dentro = _interior(c.caja)
        # Solo cuenta la palabra que entra en el interior (lo que decide el estado); la que toca solo el borde (la
        # etiqueta pegada) no cambia la tinta de dentro. Sin tinta dentro, el recuadro sigue vacío ([ ]) si cada
        # palabra que entra lleva su borde leído («E]», «[O», «|Casado»): es el recuadro (y su etiqueta pegada). Una
        # palabra sin borde leído puede tener el «recuadro» por letra («SOLICITUD» sobre su «O»): dudosa.
        entran = [k for k in tocan if _solape(dentro, palabras[k][0]) > 0]
        con_borde = [k for k in entran if set(textos[k]) & _BORDES_LEIDOS]
        if c.marcada is not None and tocan:
            c = replace(c, toca=" ".join(textos[k] for k in tocan))
        if c.marcada is not None and entran and not (c.marcada is False and entran == con_borde):
            c = replace(c, marcada=None, regla="palabra_toca")
        elif c.marcada is not None and leido(c) - {c.marcada}:
            c = replace(c, marcada=None, regla="glifo_contradice")
        elif c.marcada:                            # suelta con tinta: «O» o «|» dentro puede ser un 0 o un 1
            lect = [a for p, a in ambiguas if _solape(p, c.caja) >= 0.5]
            if lect and all(lect):
                c = replace(c, marcada=None, regla="lectura_ambigua")
        quedan.append(c)
    out[:] = quedan
    return out


def _con_estados(base: Sequence[CasillaDibujada], casillas: list[CasillaDibujada]) -> ResultadoCasillas:
    out = ResultadoCasillas(casillas)
    out.motivo = getattr(base, "motivo", None)
    out.descartadas = getattr(base, "descartadas", None)
    out.quitadas = getattr(base, "quitadas", None)
    out.rellenas = getattr(base, "rellenas", None)
    return out


def casillas_en_lineas(tsv: str, casillas: Sequence[CasillaDibujada], *, region: Caja = PAGINA_ENTERA,
                       confianza_minima: float = 0.0, pagina_tsv: int | None = None, dpi: int | None = None
                       ) -> tuple[ResultadoCasillas, tuple[list[LineaOcr], int, int | None, int | None]]:
    """Casillas dibujadas conciliadas con lo leído (`conciliar_casillas`) y escritas en las líneas
    (`lineas_de_tsv`), sin afirmar un estado que no se puede sostener:

    - una casilla sin etiqueta propia (ningún texto suyo por posición) queda dudosa (`sin_etiqueta`): un recuadro
      suelto, un icono o un contorno fantasma no es una casilla de formulario;
    - en una lectura dudosa (calidad que no es «aceptar», o media por debajo de `RELEER_SI_MEDIA_MENOR`), todas
      quedan dudosas (`pagina_dudosa`): no se afirma [X] ni [ ] sobre un texto que no se da por bueno.

    Devuelve las casillas (con su regla) y lo que devuelve `lineas_de_tsv`."""
    from .estructura import RELEER_SI_MEDIA_MENOR, calidad_ocr

    def lineas(cs):
        return lineas_de_tsv(tsv, region=region, confianza_minima=confianza_minima, pagina_tsv=pagina_tsv,
                             casillas=cs, _etiquetas=etiquetas)
    cc = conciliar_casillas(tsv, casillas, pagina_tsv=pagina_tsv)
    etiquetas: dict = {}
    res = lineas(cc)
    if any(c.marcada is not None and not etiquetas.get(k) for k, c in enumerate(cc)):
        cc = _con_estados(cc, [replace(c, marcada=None, regla="sin_etiqueta")
                               if c.marcada is not None and not etiquetas.get(k) else c for k, c in enumerate(cc)])
        res = lineas(cc)
    # Pasada final: la duda de una casilla con tinta (o que era [X]) alcanza a su grupo.
    dudas = _propagar_dudas(cc)
    if dudas is not cc:
        cc, res = dudas, lineas(dudas)
    if any(c.marcada is not None for c in cc):
        cal = calidad_ocr(res[0], dpi, res[1])
        media = cal.get("confianza_media")
        if cal["decision"] != "aceptar" or media is None or media < RELEER_SI_MEDIA_MENOR:
            cc = _con_estados(cc, [replace(c, marcada=None, regla="pagina_dudosa") if c.marcada is not None else c
                                   for c in cc])
            res = lineas(cc)
    return cc, res


def recuadros_sin_leer(tsv: str, casillas: Sequence[CasillaDibujada], *, todas: bool = False,
                       pagina_tsv: int | None = None) -> int:
    """Recuadros con contenido (tinta dentro, sin estar rellenos) en los que Tesseract no leyó nada: los dígitos de
    un código en recuadros, una fecha… que se pierden del texto. Se miran los quitados (peines) y los dudosos; con
    `todas` (sin formularios: ninguna casilla se escribe) también los demás. Una casilla escrita no cuenta (su
    contenido es su [X]). Solo cuenta: no se inventa lo que no se leyó, se avisa. Lo leído aparte
    (`MotorOcr._leer_recuadros`) ya está en el TSV que se le pasa."""
    cand = list(getattr(casillas, "quitadas", None) or []) + [c for c in casillas if todas or c.marcada is None]
    con_tinta = [c for c in cand if CASILLA_VACIA_MAX < c.tinta < CASILLA_RELLENA_MIN]
    if not con_tinta:
        return 0
    leidas = _cajas_leidas(tsv, pagina_tsv)
    if leidas is None:
        return len(con_tinta)
    return sum(1 for c in con_tinta if not any(_solape(_interior(c.caja), p) > 0 for p in leidas))


def _cajas_leidas(tsv: str, pagina_tsv: int | None = None) -> list[Caja] | None:
    """Cajas (normalizadas sobre la imagen) de las palabras con letras o cifras que leyó Tesseract; None si el TSV
    no dice el tamaño de la imagen."""
    filas = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    ancho = alto = None
    for f in filas:
        if f.get("level") == "1" and (pagina_tsv is None or f.get("page_num") == str(pagina_tsv)):
            try:
                ancho, alto = int(f["width"]), int(f["height"])
            except (KeyError, TypeError, ValueError):
                pass
            break
    if not ancho or not alto:
        return None
    leidas: list[Caja] = []
    for f in filas:
        if f.get("level") != "5" or (pagina_tsv is not None and f.get("page_num") != str(pagina_tsv)):
            continue
        texto = (f.get("text") or "").strip()
        try:
            conf = float(f["conf"])
            x, y, w, h = (int(f[k]) for k in ("left", "top", "width", "height"))
        except (KeyError, TypeError, ValueError):
            continue
        if conf >= 0 and any(ch.isalnum() for ch in texto):
            leidas.append(Caja(x / ancho, y / alto, w / ancho, h / alto))
    return leidas


#: Recuadros con contenido (los dígitos de una fecha, un código postal) que Tesseract no lee bien en la página: cada
#: tira de recuadros seguidos se lee aparte, el interior de cada uno sin su borde. Entra solo si es seguro
#: (`aceptar_lectura_recuadros`), con al menos esta confianza; si no, queda el aviso de recuadros sin leer.
RECUADROS_CONFIANZA_MIN = 0.85
#: Lo que se quita a cada lado del recuadro (fracción del lado) para dejar fuera su borde.
RECUADROS_MARGEN = 0.15
_AMBIGUOS_EN_RECUADRO = frozenset("".join(LECTURAS_AMBIGUAS)) | frozenset("Il")
#: Lo que la lectura libre puede leer en lugar de una cifra (0/O, 1/I, 5/S, 8/B…): con la lectura de solo cifras
#: coincidente, esa posición es la cifra. Cualquier otra letra en la lectura libre es una letra: no se cambia.
CIFRA_POR_LETRA = {"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "i": "1", "!": "1",
                   "]": "1", "[": "1", "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6", "g": "9",
                   "q": "9"}
#: Como mucho esta fracción de las posiciones (y al menos una) puede ser una letra leída como cifra: más, y son
#: letras («BBB» de una matrícula no es «888»).
RECUADROS_SUSTITUCIONES_MAX = 1 / 3
#: Separadores que se conservan entre dos tiras de la misma fila (DD/MM/AAAA, HH:MM).
SEPARADORES_DE_RECUADROS = "/-.:"
#: Lo que se lee en un aspa: con esto (o nada) leído aparte en una casilla marcada, sigue marcada.
MARCAS_LEIDAS = "xX×"
#: Versión de la lectura aparte de recuadros (tiras escritas en el texto y comprobación de marcas): entra en la
#: clave de reanudación cuando está encendida (`ConfigOcr.lee_recuadros`).
#: v2: lo que solo roza la tira no se toca ni se recorta a ojo; un número junto a un recuadro no visto no entra.
#: v3: la etiqueta pegada a la tira se conserva (o la tira no entra); un recuadro con tinta en el hueco manda sobre
#: lo leído encima, y el separador exige confianza.
#: v4: en el hueco entre dos trozos bastan los lados de un recuadro, con tinta o sin ella.
LECTURA_RECUADROS = "recuadros-v5"
#: Versión de los campos de un formulario escaneado (entra en la clave con formularios): v1, lo que va desde la
#: primera casilla vista de una línea no da campos (`LineaOcr.antes_de_casillas`); v2, la línea unida guarda su
#: texto intacto y la señal `valor_unido`, y una dudosa con lectura aparte de recuadro no cuenta como casilla.
CAMPOS_DE_FORMULARIO = "campos-v2"
#: Tiempo COMÚN de una página para leer tiras de recuadros y comprobar marcas (s), dentro del plazo de la página:
#: agotado, se para, se avisa y la página es provisional (no se reanuda como definitiva).
RECUADROS_PLAZO_S = 60.0
#: Número de palabra (`word_num`) desde el que una palabra del TSV es una lectura aparte de recuadros
#: (`tsv_con_recuadros`): Tesseract numera las palabras de cada línea desde 1.
PALABRA_DE_RECUADRO = 900
LISTA_DE_CIFRAS = "tessedit_char_whitelist=0123456789"


def filas_de_recuadros(cajas: Sequence[CasillaDibujada]) -> list[list[CasillaDibujada]]:
    """Recuadros en tiras, de izquierda a derecha: misma fila (centros a menos de medio lado), lados parecidos
    (±30 %) y hueco menor que `PEINE_HUECO_MAX` lados. Un recuadro aislado es su propia tira; los grupos de una
    fecha (separados por «/», un lado) son tiras distintas."""
    filas: list[list[CasillaDibujada]] = []
    for c in sorted(cajas, key=lambda c: c.caja.x):
        k = c.caja
        for f in filas:
            u = f[-1].caja
            if (u.w > 0 and abs((u.y + u.h / 2) - (k.y + k.h / 2)) < u.h / 2 and 0.7 <= k.w / u.w <= 1.3
                    and -u.w / 2 <= k.x - (u.x + u.w) <= PEINE_HUECO_MAX * u.w):
                f.append(c)
                break
        else:
            filas.append([c])
    return sorted(filas, key=lambda f: (f[0].caja.y, f[0].caja.x))


def _caja_de(fila: Sequence[CasillaDibujada]) -> Caja:
    x0, y0 = min(c.caja.x for c in fila), min(c.caja.y for c in fila)
    return Caja(x0, y0, max(c.caja.x + c.caja.w for c in fila) - x0, max(c.caja.y + c.caja.h for c in fila) - y0)


def _palabras_tsv(tsv: str, pagina_tsv: int | None = None) -> list[tuple[Caja, str]]:
    """Las palabras del TSV con su caja normalizada sobre la imagen."""
    filas = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    ancho = alto = None
    for f in filas:
        if f.get("level") == "1" and (pagina_tsv is None or f.get("page_num") == str(pagina_tsv)):
            try:
                ancho, alto = int(f["width"]), int(f["height"])
            except (KeyError, TypeError, ValueError):
                pass
            break
    out = []
    for f in filas:
        texto = (f.get("text") or "").strip()
        if not ancho or not alto or f.get("level") != "5" or not texto or \
                (pagina_tsv is not None and f.get("page_num") != str(pagina_tsv)):
            continue
        try:
            out.append((Caja(int(f["left"]) / ancho, int(f["top"]) / alto, int(f["width"]) / ancho,
                             int(f["height"]) / alto), texto))
        except (KeyError, TypeError, ValueError):
            continue
    return out


#: Junto a una etiqueta, un recuadro se busca a esta distancia como mucho (en lados) a su izquierda o a su derecha.
ETIQUETA_RECUADRO_MAX = 1.5
#: Fuera de un recuadro que falta (medio lado a cada lado), sus líneas de arriba y abajo cubren menos que esto: acaban
#: en él (un renglón de tabla las sigue).
LINEA_SIGUE_MAX = 0.3


def _relleno_lejano(casillas: "ResultadoCasillas | Sequence[CasillaDibujada]", tsv: str,
                    pagina_tsv: int | None = None) -> "ResultadoCasillas | Sequence[CasillaDibujada]":
    """Un relleno lejos de casillas de su tamaño en su renglón (`relleno_en_su_renglon`, `_relleno_lejos`) con
    alguna palabra con letras o cifras que empiece a su IZQUIERDA en ese renglón («Sí [ ] … No [■]», «1 [ ] … 5
    [■]», «No■» leída en una pieza) no es una viñeta (que abre el renglón): su grupo del renglón queda dudoso
    (`grupo_con_rellena`) y deja de contarse como aviso (nunca por debajo de 0). Si abre el renglón, solo el aviso.
    Sin mirar cuán lejos está la palabra: en una página a dos columnas, el texto de la izquierda hace dudosas las
    casillas de una línea con viñeta de la derecha (pierde, no inventa; acotarlo por el hueco devolvería a «[ ]» el
    «[ ] Sí … [■] No» con la etiqueta a la derecha)."""
    rellenas = getattr(casillas, "rellenas", None) or []
    avisos = (getattr(casillas, "descartadas", None) or {}).get("relleno_en_su_renglon", 0)
    if not rellenas or not avisos or not casillas or not tsv:
        return casillas
    cajas = [c.caja for c in casillas]
    palabras = [w for w, t in _palabras_tsv(tsv, pagina_tsv) if any(ch.isalnum() for ch in t)]
    malas: set[int] = set()
    hechos = 0
    for r, lejos in zip(rellenas, _relleno_lejos(rellenas, cajas)):
        if lejos and any(r.y <= w.y + w.h / 2 <= r.y + r.h and w.x < r.x for w in palabras):
            malas |= lejos | _alineadas(r, cajas)
            hechos += 1
    if not malas:
        return casillas
    out = _con_estados(casillas, [replace(c, marcada=None, regla="grupo_con_rellena") if k in malas else c
                                  for k, c in enumerate(casillas)])
    quedan = {**(out.descartadas or {}), "relleno_en_su_renglon": max(0, avisos - hechos)}
    out.descartadas = {k: v for k, v in quedan.items() if v} or None
    return out


def falta_recuadro_junto_a_etiqueta(img, tsv: str, casillas: "ResultadoCasillas | Sequence[CasillaDibujada]",
                                    pagina_tsv: int | None = None) -> "ResultadoCasillas | Sequence[CasillaDibujada]":
    """Una fila de opciones a la que le falta un recuadro que el detector no vio (cruzado por la marca), sin depender
    del paso ni de cuántos se vieron («Sí/No», la primera o la última de la fila): por cada palabra con letras de la
    fila de una casilla vista que no tiene ningún recuadro visto (casilla o quitado) a su lado (a menos de
    `ETIQUETA_RECUADRO_MAX` lados), se mira la imagen a su izquierda y a su derecha: un recuadro del tamaño de los de
    la fila con sus lados de arriba y abajo (`FILA_LADO_MIN`) y tinta dentro (no relleno) es uno que falta, si
    además sus líneas acaban en él (por los dos lados), o tiene un lado vertical y la línea acaba en ese lado (un
    renglón de tabla de altura parecida, con las líneas que siguen, no lo es). Entonces ninguna de su grupo en el
    renglón (`_alineadas(renglon=True)`: aunque lejos, si no hay otra casilla en medio) se da por buena
    (`fila_sin_recuadro`) y se avisa (`descartadas["falta_recuadro"]`). Las palabras se miran en todo el renglón
    hasta la casilla de otro grupo más cercana («Sí [ ] … No» tachado y no visto, a más de `GRUPO_PASO_MAX` lados).
    Antes, el relleno lejano con palabras a su izquierda (`_relleno_lejano`)."""
    casillas = _relleno_lejano(casillas, tsv, pagina_tsv)
    if img is None or not casillas or not tsv:
        return casillas
    tinta = img < UMBRAL_TINTA
    alto, ancho = tinta.shape
    palabras = [(c, t) for c, t in _palabras_tsv(tsv, pagina_tsv) if any(ch.isalpha() for ch in t)]
    vistos = [*(c.caja for c in [*casillas, *(getattr(casillas, "quitadas", None) or [])]),
              *(getattr(casillas, "rellenas", None) or [])]
    lista = list(casillas)

    def misma_fila(a: Caja, b: Caja) -> bool:
        return abs((a.y + a.h / 2) - (b.y + b.h / 2)) < a.h / 2

    def recuadro_en(x: float, c: Caja) -> bool:
        x0, y0 = int(round(x * ancho)), int(round(c.y * alto))
        x1, y1 = int(round((x + c.w) * ancho)), int(round((c.y + c.h) * alto))
        if x0 < 0 or x1 > ancho or x1 - x0 < 4:
            return False
        m = max(2, round(RECUADROS_MARGEN * (x1 - x0)))
        dentro = tinta[y0 + m:y1 - m, x0 + m:x1 - m]

        def lado_h(y: int, xa: int = x0, xb: int = x1) -> float:
            banda = tinta[max(0, y - 2):min(alto, y + 3), max(0, xa):min(ancho, xb)]
            return float(banda.any(axis=0).mean()) if banda.size else 0.0

        def acaba(xa: int, xb: int) -> bool:      # fuera del recuadro, las líneas de arriba y abajo no siguen
            return max(lado_h(y0, xa, xb), lado_h(y1 - 1, xa, xb)) < LINEA_SIGUE_MAX

        def vertical(x: int) -> bool:
            return max(float(tinta[y0:y1, max(0, xx - 1):xx + 2].any(axis=1).mean())
                       for xx in range(max(0, x - 3), min(ancho, x + 4))) >= 0.85
        if not (dentro.size > 0 and CASILLA_VACIA_MAX < float(dentro.mean()) < CASILLA_RELLENA_MIN
                and min(lado_h(y0), lado_h(y1 - 1)) >= FILA_LADO_MIN):
            return False
        media = max(3, (x1 - x0) // 2)
        izq, der = acaba(x0 - media, x0 - 2), acaba(x1 + 2, x1 + media)
        return (izq and der) or (izq and vertical(x0)) or (der and vertical(x1 - 1))
    malas: set[int] = set()
    faltan = 0
    hechas: set[int] = set()
    cajas = [c.caja for c in lista]
    for i, c in enumerate(lista):
        if i in hechas:
            continue
        fila = sorted({i} | _alineadas(c.caja, cajas, (True,), renglon=True))   # su grupo en el renglón
        hechas.update(fila)
        caja, lado = c.caja, c.caja.w
        cerca = ETIQUETA_RECUADRO_MAX * lado
        # Las palabras de su renglón hasta la casilla más cercana de otro grupo (no hay otra en medio).
        x0_f, x1_f = min(cajas[k].x for k in fila), max(cajas[k].x + cajas[k].w for k in fila)
        otras = [cajas[k] for k in range(len(cajas)) if k not in fila and misma_fila(caja, cajas[k])]
        desde = max((o.x + o.w for o in otras if o.x + o.w <= x0_f), default=-1.0)
        hasta = min((o.x for o in otras if o.x >= x1_f), default=2.0)
        for w, _ in palabras:
            if not (caja.y <= w.y + w.h / 2 <= caja.y + caja.h) or w.h > 2 * caja.h or \
                    w.x + w.w < desde or w.x > hasta:
                continue
            if any(misma_fila(caja, v) and v.x + v.w >= w.x - cerca and v.x <= w.x + w.w + cerca for v in vistos):
                continue                          # su recuadro se vio
            huecos = [w.x - lado - k * lado / 8 for k in range(int(8 * ETIQUETA_RECUADRO_MAX) + 1)] + \
                [w.x + w.w + k * lado / 8 for k in range(int(8 * ETIQUETA_RECUADRO_MAX) + 1)]
            if any(recuadro_en(x, caja) for x in huecos):
                faltan += 1
                malas.update(fila)
    if not faltan:
        return casillas
    out = _con_estados(casillas, [replace(c, marcada=None, regla="fila_sin_recuadro") if k in malas else c
                                  for k, c in enumerate(lista)])
    out.descartar("falta_recuadro", faltan)
    return out


def _separadores_leidos(tsv: str, pagina_tsv: int | None = None) -> list[Caja]:
    """Cajas (normalizadas sobre la imagen) de las palabras del TSV que separan dos grupos de recuadros: con un
    separador (`SEPARADORES_DE_RECUADROS`) o una etiqueta (dos letras o más: «Mes»), leídas con confianza
    (`RECUADROS_CONFIANZA_MIN`): lo leído sin ella sobre un recuadro no visto no separa nada."""
    filas = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    ancho = alto = None
    for f in filas:
        if f.get("level") == "1" and (pagina_tsv is None or f.get("page_num") == str(pagina_tsv)):
            try:
                ancho, alto = int(f["width"]), int(f["height"])
            except (KeyError, TypeError, ValueError):
                pass
            break
    out = []
    for f in filas:
        if not ancho or not alto or f.get("level") != "5" or \
                (pagina_tsv is not None and f.get("page_num") != str(pagina_tsv)):
            continue
        texto = f.get("text") or ""
        try:
            conf = float(f.get("conf") or -1) / 100.0
        except ValueError:
            conf = -1.0
        if conf < RECUADROS_CONFIANZA_MIN:
            continue
        if any(ch in SEPARADORES_DE_RECUADROS for ch in texto) or sum(ch.isalpha() for ch in texto) >= 2:
            try:
                out.append(Caja(int(f["left"]) / ancho, int(f["top"]) / alto, int(f["width"]) / ancho,
                                int(f["height"]) / alto))
            except (KeyError, TypeError, ValueError):
                continue
    return out


#: Entre dos trozos de una fila cabe un recuadro si el hueco es al menos esta fracción de su lado; más de
#: `RECUADRO_CABE_MAX` lados de hueco ya son dos grupos (sin medir: se declaran).
RECUADRO_CABE_MIN = 0.8
RECUADRO_CABE_MAX = 3.0


def _junto_a_recuadro_sin_ver(img, tsv: str, pagina_tsv: int | None, cajas: Sequence[Caja],
                              de_tira: Sequence[Sequence[CasillaDibujada]]) -> set[int]:
    """Tiras (índices de `cajas`) junto a un recuadro que el detector no vio: dos trozos de la misma fila con un
    hueco donde cabe un recuadro de su tamaño (sin pasar de `RECUADRO_CABE_MAX` lados) y, en él, los lados de arriba
    y abajo de un recuadro en la imagen, con tinta o sin ella (diga lo que diga el texto), o ningún separador ni
    etiqueta leídos con confianza (`_separadores_leidos`) (los dos); o un trozo con, a su paso (antes del primero o tras el último), un recuadro de
    su tamaño con sus lados de arriba y abajo y tinta dentro.

    Fuera de alcance (declarado): un recuadro suelto (sin paso conocido) junto a un recuadro no visto, y huecos de
    más de `RECUADRO_CABE_MAX` lados (se toman por dos grupos)."""
    if img is None or not cajas:
        return set()
    alto, ancho = img.shape[:2]
    tinta = img < UMBRAL_TINTA
    seps = _separadores_leidos(tsv, pagina_tsv)
    out: set[int] = set()

    def misma(a: Caja, b: Caja) -> bool:
        return abs((a.y + a.h / 2) - (b.y + b.h / 2)) < min(a.h, b.h) / 2
    def recuadro_con_tinta(x: float, c: Caja, con_tinta: bool = True) -> bool:
        x0, y0 = int(x * ancho), int(c.y * alto)
        x1, y1 = int((x + c.w) * ancho) + 1, int((c.y + c.h) * alto) + 1
        if x0 < 0 or x1 > ancho:
            return False
        m = max(2, round(RECUADROS_MARGEN * (x1 - x0)))
        dentro = tinta[y0 + m:y1 - m, x0 + m:x1 - m]

        def lado_h(y: int) -> float:
            banda = tinta[max(0, y - 2):min(alto, y + 3), x0:x1]
            return float(banda.any(axis=0).mean()) if banda.size else 0.0
        return ((not con_tinta or (dentro.size > 0 and float(dentro.mean()) > CASILLA_VACIA_MAX))
                and min(lado_h(y0), lado_h(y1 - 1)) >= FILA_LADO_MIN)
    orden = sorted(range(len(cajas)), key=lambda i: cajas[i].x)
    for n, i in enumerate(orden):
        a = cajas[i]
        j = next((j for j in orden[n + 1:] if misma(a, cajas[j])), None)
        if j is None:
            continue
        b = cajas[j]
        lado_x = a.h * alto / ancho
        hueco = Caja(a.x + a.w, a.y, b.x - (a.x + a.w), a.h)
        if not RECUADRO_CABE_MIN * lado_x <= hueco.w <= RECUADRO_CABE_MAX * lado_x:
            continue
        # Primero la imagen: un recuadro (sus lados de arriba y abajo, con tinta dentro o sin ella) en el hueco, diga
        # lo que diga el texto («El» leído sobre él no lo separa). Si no, un separador o una etiqueta con confianza.
        uno = Caja(hueco.x, a.y, lado_x, a.h)
        pasos = max(1, int((hueco.w - lado_x) / (lado_x / 4)) + 1)
        en_hueco = any(recuadro_con_tinta(hueco.x + k * lado_x / 4, uno, con_tinta=False) for k in range(pasos))
        if en_hueco or not any(_solape(s, hueco) > 0 for s in seps):
            out.update({i, j})

    for i, recs in enumerate(de_tira):
        if len(recs) < 2:                      # sin paso conocido (un recuadro solo): no se adivina
            continue
        recs = sorted(recs, key=lambda c: c.caja.x)
        paso = (recs[-1].caja.x - recs[0].caja.x) / (len(recs) - 1)
        if recuadro_con_tinta(recs[0].caja.x - paso, recs[0].caja) or \
                recuadro_con_tinta(recs[-1].caja.x + paso, recs[-1].caja):
            out.add(i)
    return out


def _filas_incompletas(cajas: Sequence[Caja], buenas: Sequence[bool], vacias: Sequence[Caja] = ()) -> list[bool]:
    """Para cada tira (`cajas`, en orden de lectura), si está en una fila de trozos (tiras a la misma altura:
    centros a menos de media altura) donde otra tira no se aceptó (`buenas`) o hay una tira vacía (`vacias`) entre
    la primera y la última: esa fila no entra entera. Una tira sola, o vacías solo a los lados, no cuentan."""
    def misma(a: Caja, b: Caja) -> bool:
        return abs((a.y + a.h / 2) - (b.y + b.h / 2)) < min(a.h, b.h) / 2
    out = []
    for i, a in enumerate(cajas):
        fila = [j for j, b in enumerate(cajas) if misma(a, b)]
        izq = min(cajas[j].x for j in fila)
        der = max(cajas[j].x + cajas[j].w for j in fila)
        out.append(len(fila) > 1 and not all(buenas[j] for j in fila)
                   or any(misma(a, v) and izq < v.x + v.w / 2 < der for v in vacias))
    return out


def tira_de_recuadros(img, fila: Sequence[CasillaDibujada]):
    """El interior de cada recuadro con tinta de la tira, sin su borde (`RECUADROS_MARGEN`), uno tras otro sobre
    blanco con medio alto de separación: `(imagen, recuadros puestos)`, o `(None, 0)` si no hay ninguno."""
    import numpy as np

    alto_i, ancho_i = img.shape[:2]
    trozos = []
    for c in fila:
        if not CASILLA_VACIA_MAX < c.tinta < CASILLA_RELLENA_MIN:
            continue
        x0, y0 = round(c.caja.x * ancho_i), round(c.caja.y * alto_i)
        x1, y1 = round((c.caja.x + c.caja.w) * ancho_i), round((c.caja.y + c.caja.h) * alto_i)
        m = max(2, round(RECUADROS_MARGEN * min(x1 - x0, y1 - y0)))
        t = img[max(0, y0 + m):max(0, y1 - m), max(0, x0 + m):max(0, x1 - m)]
        if t.size:
            trozos.append(t)
    if not trozos:
        return None, 0
    alto = max(t.shape[0] for t in trozos)
    sep = max(4, alto // 2)
    tira = np.full((alto + 2 * sep, sum(t.shape[1] for t in trozos) + sep * (len(trozos) + 1)), 255, np.uint8)
    x = sep
    for t in trozos:
        tira[sep:sep + t.shape[0], x:x + t.shape[1]] = t
        x += t.shape[1] + sep
    return tira, len(trozos)


def _lectura_de_tira(tsv: str | None) -> tuple[str | None, float]:
    """Lo leído en una tira, sin espacios, y la confianza mínima de sus palabras; `(None, 0.0)` si nada."""
    palabras = _palabras_de_tira(tsv)
    if not palabras:
        return None, 0.0
    return "".join(t for t, _ in palabras), round(min(c for _, c in palabras), 4)


def _palabras_de_tira(tsv: str | None) -> list[tuple[str, float]]:
    """Las palabras no vacías leídas en una tira, con su confianza (0–1), en orden."""
    palabras: list[tuple[str, float]] = []
    for f in csv.DictReader(io.StringIO(tsv or ""), delimiter="\t", quoting=csv.QUOTE_NONE):
        if f.get("level") != "5":
            continue
        texto = (f.get("text") or "").strip()
        try:
            conf = float(f["conf"])
        except (KeyError, TypeError, ValueError):
            continue
        if texto and conf >= 0:
            palabras.append((texto, conf / 100.0))
    return palabras


class PresupuestoRecuadros:
    """El tiempo común de una página para las lecturas aparte (`RECUADROS_PLAZO_S` desde su primer uso), sin pasar
    del límite de la página. `pedir()`: segundos para la próxima lectura, o None si ya no queda (y queda agotado)."""

    def __init__(self, limite_pagina: float | None = None, plazo_s: float = RECUADROS_PLAZO_S) -> None:
        self.limite_pagina, self.plazo_s = limite_pagina, plazo_s
        self.inicio: float | None = None
        self.agotado = False

    def pedir(self) -> float | None:
        if self.agotado:
            return None
        ahora = time.monotonic()
        if self.inicio is None:
            self.inicio = ahora
        fin = self.inicio + self.plazo_s
        if self.limite_pagina is not None:
            fin = min(fin, self.limite_pagina)
        if fin - ahora <= 0.5:
            self.agotado = True
            return None
        return fin - ahora


#: Lo que Tesseract lee en un visto sin confianza y no lo veta: se confunde con su forma. Nunca una cifra.
CONFUSIONES_DE_VISTO = frozenset("VvY/")


def _exenta(c: "CasillaDibujada", texto: str | None) -> bool:
    """Una letra leída sin confianza no veta una marca clara: un aspa clara, con cualquier letra; un visto, solo si
    lo leído se confunde con un visto (`CONFUSIONES_DE_VISTO`), nunca una cifra ni otra letra."""
    if not c.clara:
        return False
    if c.forma == "visto":
        return bool(texto) and all(ch in CONFUSIONES_DE_VISTO for ch in texto.strip())
    return True


def letra_en_marca(texto: str | None, confianza: float) -> bool:
    """Lo leído aparte dentro de una casilla dada por marcada es una letra o una cifra (no `MARCAS_LEIDAS`) y con
    confianza (`RECUADROS_CONFIANZA_MIN`): un recuadro con una letra dentro («A», «K», «N»), no un aspa."""
    return (texto is not None and confianza >= RECUADROS_CONFIANZA_MIN
            and any(ch.isalnum() and ch not in MARCAS_LEIDAS for ch in texto))


def aceptar_lectura_recuadros(libre: str, cifras: str | None, n: int) -> tuple[str | None, float, str | None]:
    """Lo que entra de una tira de `n` recuadros con tinta: `(texto, confianza, None)` si es seguro, o
    `(None, confianza, motivo)`. `libre`: TSV de la lectura sin restricciones; `cifras`: con solo cifras
    (`LISTA_DE_CIFRAS`), o None.

    - La lectura libre entra si tiene `n` caracteres, letras o cifras, ninguno ambiguo (O, D, I, l…), una cifra si
      es un recuadro solo, y confianza ≥ `RECUADROS_CONFIANZA_MIN`.
    - Si no, la de solo cifras entra si tiene `n` cifras con esa confianza y coincide con la libre posición a
      posición, salvo letras que se leen por una cifra (`CIFRA_POR_LETRA`, como mucho `RECUADROS_SUSTITUCIONES_MAX`
      de ellas). Una posición que la libre da como otra letra («C», «K») es una letra: no entra (la lista de
      cifras no convierte letras en cifras).

    Motivos: `sin_lectura`, `caracteres`, `confianza`, `letra`, `ambiguo`."""
    t_l, c_l = _lectura_de_tira(libre)
    if t_l is None:
        return None, 0.0, "sin_lectura"
    segura = len(t_l) == n and t_l.isalnum() and not set(t_l) & _AMBIGUOS_EN_RECUADRO and (n > 1 or t_l.isdigit())
    if segura and c_l >= RECUADROS_CONFIANZA_MIN:
        return t_l, c_l, None
    motivo = "confianza" if segura else "caracteres" if len(t_l) != n else "ambiguo"
    t_c, c_c = _lectura_de_tira(cifras)
    if t_c is None or len(t_c) != n or not t_c.isdigit() or len(t_l) != n:
        return None, c_l, motivo
    cambios = 0
    for a, b in zip(t_l, t_c):
        if a == b:
            continue
        if CIFRA_POR_LETRA.get(a) != b:
            return None, c_l, "letra"
        cambios += 1
    if cambios > max(1, int(n * RECUADROS_SUSTITUCIONES_MAX)):
        return None, c_l, "letra"
    if c_c < RECUADROS_CONFIANZA_MIN:
        return None, c_c, "confianza"
    return t_c, c_c, None


def _escribir_pgm(ruta: Path, img) -> None:
    alto, ancho = img.shape[:2]
    ruta.write_bytes(b"P5\n%d %d\n255\n" % (ancho, alto) + img.astype("uint8").tobytes())


#: Lo que sobresale de las tiras en una palabra que las toca, para conservarse (fracción del ancho de la palabra).
RECUADROS_PARTE_FUERA_MIN = 0.2
#: Lo que Tesseract lee como el borde de un recuadro.
GLIFOS_DE_RECUADRO = "|[]{}()_"


def _contiene_en_orden(texto: str, trozos: Sequence[str]) -> bool:
    """Los trozos, uno tras otro y en su orden, dentro de los caracteres alfanuméricos del texto."""
    resto = "".join(ch for ch in texto if ch.isalnum())
    for t in trozos:
        k = resto.find(t)
        if not t or k < 0:
            return False
        resto = resto[k + len(t):]
    return True


#: Una palabra que cae sobre las tiras menos que esto (fracción de su ancho) solo las roza: se queda entera y la tira
#: entra (sin medir: se declara).
RECUADROS_ROCE_MAX = 0.2
_PREFIJO_DE_LETRAS = re.compile(r"[^\W\d_]+")


def _parte_de_fuera(texto: str, leidas: Sequence[str], izq: float, der: float) -> str | None:
    """De una palabra que toca las tiras leídas (`leidas`, de izquierda a derecha), lo que se queda, o None si no se
    puede separar (la palabra se queda entera y la tira NO entra: no se escriben dos lecturas del mismo sitio).

    - Sobresale menos de `RECUADROS_PARTE_FUERA_MIN` por cada lado: nada (es lo leído encima de las tiras).
    - Contiene lo leído: la palabra sin lo leído ni los bordes (`GLIFOS_DE_RECUADRO`) a su lado («Nº|7|» -> «Nº»).
    - Sobresale por la izquierda: si solo roza las tiras (menos de `RECUADROS_ROCE_MAX` encima), entera
      («Referencia»); si no, la etiqueta: hasta «:» o las letras del principio («CP28O» con «280» -> «CP»); sin
      etiqueta que separar («Expediente» sobre media tira), None.
    - Sobresale solo por la derecha: sale si la mitad o más cae sobre las tiras; si no, entera (no se recorta a
      ojo). Una etiqueta pegada a la derecha de la tira no se separa (fuera de alcance, declarado)."""
    if izq < RECUADROS_PARTE_FUERA_MIN and der < RECUADROS_PARTE_FUERA_MIN:
        return ""
    g = GLIFOS_DE_RECUADRO
    i0 = texto.find(leidas[0]) if leidas and leidas[0] else -1
    i1 = texto.rfind(leidas[-1]) if leidas and leidas[-1] else -1
    if i0 >= 0 and i1 >= i0 and _contiene_en_orden(texto[i0:i1 + len(leidas[-1])], leidas):
        return " ".join(x for x in (texto[:i0].rstrip(g), texto[i1 + len(leidas[-1]):].lstrip(g)) if x)
    if izq >= RECUADROS_PARTE_FUERA_MIN:
        if 1 - izq - der < RECUADROS_ROCE_MAX:
            return texto
        dos_puntos = texto.find(":")
        m = _PREFIJO_DE_LETRAS.match(texto)
        prefijo = texto[:dos_puntos + 1] if dos_puntos >= 0 else m.group(0) if m else ""
        if prefijo and texto[len(prefijo):].strip(g):
            return prefijo
        return None
    return "" if 1 - izq - der >= 0.5 else texto


def tsv_con_recuadros(tsv: str, lecturas: Sequence[tuple[Caja, str, float]], pagina_tsv: int | None = None,
                      sin_entrar: list[int] | None = None) -> tuple[str, list[str]]:
    """El TSV de la página con lo leído en las tiras (`lecturas`: caja de la tira normalizada sobre la imagen, texto,
    confianza): las palabras que Tesseract leyó encima (la mitad de la palabra o más dentro de las tiras) salen, y la
    lectura entra como una palabra en la línea de su etiqueta (la palabra de su fila más cercana a su izquierda),
    en su sitio. Entre dos tiras seguidas de la misma fila, el separador que hubiera leído encima («/», «:») se
    conserva. Devuelve el TSV y, por lectura, lo que había leído Tesseract encima. Una lectura que no entra porque
    la palabra de encima no se puede separar de su etiqueta (`_parte_de_fuera` da None) va a `sin_entrar` (índices
    de `lecturas`)."""
    renglones = tsv.splitlines()
    if not renglones or not lecturas:
        return tsv, ["" for _ in lecturas]
    cab = renglones[0].split("\t")
    col = {k: i for i, k in enumerate(cab)}
    filas = [r.split("\t") for r in renglones[1:]]
    if not all(k in col for k in ("level", "page_num", "block_num", "par_num", "line_num", "word_num", "left",
                                     "top", "width", "height", "conf", "text")):
        return tsv, ["" for _ in lecturas]

    def campo(f, k):
        return f[col[k]] if col[k] < len(f) else ""
    ancho = alto = None
    for f in filas:
        if campo(f, "level") == "1" and (pagina_tsv is None or campo(f, "page_num") == str(pagina_tsv)):
            try:
                ancho, alto = int(campo(f, "width")), int(campo(f, "height"))
            except ValueError:
                pass
            break
    if not ancho or not alto:
        return tsv, ["" for _ in lecturas]
    palabras: dict[int, Caja] = {}
    for i, f in enumerate(filas):
        if campo(f, "level") != "5" or not campo(f, "text").strip() or \
                (pagina_tsv is not None and campo(f, "page_num") != str(pagina_tsv)):
            continue
        try:
            palabras[i] = Caja(int(campo(f, "left")) / ancho, int(campo(f, "top")) / alto,
                               int(campo(f, "width")) / ancho, int(campo(f, "height")) / alto)
        except ValueError:
            continue
    # Cada palabra que toca las tiras: si ya dice con confianza lo leído en ellas, se queda y la lectura no entra
    # («28013» no se vuelve «28 13»); si casi toda cae sobre ellas, sale; si sobresale (una etiqueta pegada, «Nº|7|»,
    # «Planta:0»), se queda solo la parte de fuera, sin lo leído en las tiras (no se duplica).
    quitar: set[int] = set()
    recortes: dict[int, tuple[str, Caja]] = {}
    ya_en_pagina: set[int] = set()
    en_conflicto: set[int] = set()
    for i, p in palabras.items():
        # Toca si se solapa con la tira y su centro vertical cae en ella (no el roce de una palabra de arriba o de
        # abajo, «Día» impreso bajo los recuadros).
        toca = sorted((k for k, (c, _, _) in enumerate(lecturas)
                       if _solape(p, c) > 0 and c.y <= p.y + p.h / 2 <= c.y + c.h), key=lambda k: lecturas[k][0].x)
        if not toca or p.w <= 0:
            continue
        texto = campo(filas[i], "text").strip()
        try:
            conf_p = float(campo(filas[i], "conf") or 0) / 100.0
        except ValueError:
            conf_p = 0.0
        izq = max(0.0, min(lecturas[k][0].x for k in toca) - p.x) / p.w
        der = max(0.0, p.x + p.w - max(lecturas[k][0].x + lecturas[k][0].w for k in toca)) / p.w
        if (conf_p >= RECUADROS_CONFIANZA_MIN and max(izq, der) < RECUADROS_PARTE_FUERA_MIN
                and _contiene_en_orden(texto, [lecturas[k][1] for k in toca])):
            ya_en_pagina.update(toca)
            continue
        resto = _parte_de_fuera(texto, [lecturas[k][1] for k in toca], izq, der)
        if resto is None:                          # no se separa: la palabra se queda y la tira no entra
            en_conflicto.update(toca)
        elif not resto:
            quitar.add(i)
        elif resto != texto:
            recortes[i] = (resto, Caja(p.x, p.y, p.w * izq, p.h) if izq >= RECUADROS_PARTE_FUERA_MIN
                           else Caja(p.x + p.w * (1 - der), p.y, p.w * der, p.h))
    tocadas = sorted({*quitar, *recortes}, key=lambda i: palabras[i].x)
    encima = [" ".join(campo(filas[i], "text").strip() for i in tocadas if _solape(palabras[i], caja) > 0)
              for caja, _, _ in lecturas]
    for i, (resto, c) in recortes.items():
        f = list(filas[i])
        f[col["text"]], f[col["left"]] = resto, str(round(c.x * ancho))
        f[col["width"]] = str(max(1, round(c.w * ancho)))
        filas[i] = f
        palabras[i] = c
    if sin_entrar is not None:
        sin_entrar.extend(sorted(en_conflicto - ya_en_pagina))
    lecturas = [x for k, x in enumerate(lecturas) if k not in ya_en_pagina | en_conflicto]
    nuevas = list(lecturas)
    orden = sorted(range(len(lecturas)), key=lambda k: lecturas[k][0].x)
    for a, b in zip(orden, orden[1:]):             # separador leído encima, entre dos tiras de la misma fila
        ca, cb = lecturas[a][0], lecturas[b][0]
        if abs((ca.y + ca.h / 2) - (cb.y + cb.h / 2)) >= ca.h / 2 or cb.x - (ca.x + ca.w) > 3 * ca.h * alto / ancho:
            continue
        hueco = Caja(ca.x + ca.w, ca.y, max(cb.x - (ca.x + ca.w), 1e-6), ca.h)
        for i in sorted(quitar, key=lambda i: palabras[i].x):
            p = palabras[i]
            sep = next((ch for ch in campo(filas[i], "text") if ch in SEPARADORES_DE_RECUADROS), None)
            if sep and p.x < hueco.x + hueco.w and p.x + p.w > hueco.x:
                nuevas.append((hueco, sep, float(campo(filas[i], "conf") or 0) / 100.0))
                break
    puestas: list[tuple[float, list[str]]] = [(float(i), f) for i, f in enumerate(filas) if i not in quitar]
    for k, (caja, texto, conf) in enumerate(nuevas):
        cy = caja.y + caja.h / 2
        fila = [i for i, p in palabras.items() if i not in quitar and p.y <= cy <= p.y + p.h]
        izquierda = [i for i in fila if palabras[i].x < caja.x]
        if izquierda:
            ref = max(izquierda, key=lambda i: palabras[i].x)
            misma = [i for i in fila if campo(filas[i], "line_num") == campo(filas[ref], "line_num") and
                     campo(filas[i], "block_num") == campo(filas[ref], "block_num") and
                     campo(filas[i], "par_num") == campo(filas[ref], "par_num") and palabras[i].x < caja.x]
            pos, clave = max(misma) + 0.5, filas[ref]
        elif fila:
            ref = min(fila, key=lambda i: palabras[i].x)
            pos, clave = ref - 0.5, filas[ref]
        else:
            ref = next((i for i, p in sorted(palabras.items()) if i not in quitar and p.y > caja.y), len(filas))
            pos, clave = ref - 0.5, None
        nueva = [""] * len(cab)
        valores = {"level": "5", "page_num": campo(clave, "page_num") if clave else str(pagina_tsv or 1),
                   "block_num": campo(clave, "block_num") if clave else str(9000 + k),
                   "par_num": campo(clave, "par_num") if clave else "1",
                   "line_num": campo(clave, "line_num") if clave else "1", "word_num": str(PALABRA_DE_RECUADRO + k),
                   "left": str(round(caja.x * ancho)), "top": str(round(caja.y * alto)),
                   "width": str(max(1, round(caja.w * ancho))), "height": str(max(1, round(caja.h * alto))),
                   "conf": f"{conf * 100:.2f}", "text": texto}
        for kk, v in valores.items():
            nueva[col[kk]] = v
        puestas.append((pos + caja.x * 1e-3, nueva))
    puestas.sort(key=lambda t: t[0])
    return "\n".join(["\t".join(cab), *("\t".join(f) for _, f in puestas)]), encima


def casillas_contadas(casillas: Sequence[CasillaDibujada], region: Caja = PAGINA_ENTERA) -> dict:
    """Contadores de formularios de una zona: casillas escritas, dudosas (incluidas las descartadas, con motivo), y
    el detalle de cada casilla vista (caja sobre la página, estado, tinta, pareja y regla que la decidió)."""
    descartadas = dict(getattr(casillas, "descartadas", None) or {})
    detalle = [{"caja": [round(region.x + c.caja.x * region.w, 4), round(region.y + c.caja.y * region.h, 4),
                         round(c.caja.w * region.w, 4), round(c.caja.h * region.h, 4)],
                "marcada": c.marcada, "tinta": c.tinta, "pareja": c.pareja, "regla": c.regla,
                **({"toca": c.toca} if c.toca else {})} for c in casillas]
    return {"casillas": sum(1 for c in casillas if c.marcada is not None),
            "casillas_dudosas": sum(1 for c in casillas if c.marcada is None) + sum(descartadas.values()),
            "casillas_descartadas": descartadas, "casillas_detalle": detalle}


def _solape(a: Caja, b: Caja) -> float:
    """Fracción de `a` cubierta por `b`."""
    w = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    h = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    return (w * h) / (a.w * a.h) if w > 0 and h > 0 and a.w * a.h > 0 else 0.0


#: Etiqueta y valor en la misma fila, leídos como dos líneas (el valor lejos, en su recuadro o subrayado): se unen
#: si la etiqueta acaba en «:» y el valor empieza a su derecha a menos de esta fracción del ancho.
UNION_ETIQUETA_VALOR_MAX = 0.45
#: Zona donde se mira si hay estructura de formulario o un medianil: esta altura de líneas arriba y abajo.
ZONA_FORMULARIO_LINEAS = 6
#: Una línea que empieza por «Etiqueta:» de una a tres palabras (otra etiqueta, no un valor ni una frase).
_EMPIEZA_POR_ETIQUETA = re.compile(r"^[^\W\d_][\w.'/()-]*(?: [\w.'/()-]+){0,2}:(\s|$)")


def _es_etiqueta(texto: str) -> bool:
    t = texto.strip()
    return t.endswith(":") or bool(_EMPIEZA_POR_ETIQUETA.match(t))


def _misma_fila(a: LineaOcr, b: LineaOcr) -> bool:
    arriba, abajo = max(a.caja.y, b.caja.y), min(a.caja.y + a.caja.h, b.caja.y + b.caja.h)
    return abajo - arriba >= 0.5 * min(a.caja.h, b.caja.h)


def _banda(e: LineaOcr, lineas: Sequence[LineaOcr]) -> list[LineaOcr]:
    """Las líneas del mismo bloque que `e`: de altura parecida y sin un salto vertical mayor que una línea entre una
    y la siguiente. Un título (más alto o separado) es de otra banda."""
    h = max(e.caja.h, 1e-6)
    parecidas = sorted((x for x in lineas if 0.7 * h <= x.caja.h <= 1.4 * h), key=lambda x: x.caja.y)
    if e not in parecidas:
        parecidas = sorted(parecidas + [e], key=lambda x: x.caja.y)
    k = parecidas.index(e)
    ini = fin = k
    while ini > 0 and parecidas[ini].caja.y - (parecidas[ini - 1].caja.y + parecidas[ini - 1].caja.h) <= h:
        ini -= 1
    while fin + 1 < len(parecidas) and parecidas[fin + 1].caja.y - (parecidas[fin].caja.y + parecidas[fin].caja.h) <= h:
        fin += 1
    return parecidas[ini:fin + 1]


#: Renglones seguidos a la derecha sin etiqueta a su izquierda a partir de los cuales es una columna de texto ajena.
COLUMNA_AJENA_RENGLONES = 2


def _se_puede_unir(e: LineaOcr, v: LineaOcr, otras: Sequence[LineaOcr]) -> bool:
    """«Etiqueta:» y la línea `v` a su derecha: solo si `v` no es otra etiqueta, hay estructura de formulario en la
    zona (otra etiqueta cerca), la columna de `v` no es texto ajeno (dos o más renglones seguidos sin etiqueta a su
    izquierda) y el hueco entre las dos no es un medianil (una columna de texto que no es de etiquetas a su izquierda
    y nada de su misma banda que lo cruce). Ante la duda, no."""
    if _es_etiqueta(v.texto):
        return False
    h = max(e.caja.h, 1e-6)
    yc = e.caja.y + e.caja.h / 2
    zona = [x for x in otras if abs(x.caja.y + x.caja.h / 2 - yc) <= ZONA_FORMULARIO_LINEAS * h]
    if not any(_es_etiqueta(x.texto) for x in zona):
        return False
    g0, g1 = e.caja.x + e.caja.w, v.caja.x
    todas = list(otras) + [e, v]
    # La columna de `v` (alineada a su izquierda, el bloque seguido que la contiene, aunque salga de la zona):
    # renglones seguidos sin una etiqueta a su izquierda en su fila.
    columna = sorted((x for x in todas if abs(x.caja.x - v.caja.x) <= 2 * h), key=lambda x: x.caja.y)
    k = next(i for i, x in enumerate(columna) if x is v)
    ini = fin = k
    while ini > 0 and columna[ini].caja.y - (columna[ini - 1].caja.y + columna[ini - 1].caja.h) <= 1.5 * h:
        ini -= 1
    while fin + 1 < len(columna) and columna[fin + 1].caja.y - (columna[fin].caja.y + columna[fin].caja.h) <= 1.5 * h:
        fin += 1
    seguidos = 0
    for x in columna[ini:fin + 1]:
        con_etiqueta = any(o is not x and o.caja.x + o.caja.w <= x.caja.x + 1e-6 and _misma_fila(o, x)
                           and _es_etiqueta(o.texto) for o in todas)
        seguidos = 0 if con_etiqueta else seguidos + 1
        if seguidos >= COLUMNA_AJENA_RENGLONES:
            return False
    banda = _banda(e, zona + [e, v])
    if any(x.caja.x < g0 and x.caja.x + x.caja.w > g1 for x in zona if x in banda):
        return True                              # algo de su banda cruza el hueco: no es un medianil
    izquierda = [x for x in zona if x.caja.x + x.caja.w <= g0 + 1e-6]
    no_etiquetas = sum(1 for x in izquierda if not _es_etiqueta(x.texto))
    return not (no_etiquetas >= 2 and no_etiquetas > len(izquierda) - no_etiquetas)


def unir_etiqueta_valor(lineas: Sequence[LineaOcr]) -> tuple[list[LineaOcr], int]:
    """Une «Etiqueta:» con la línea que tiene a su derecha en la MISMA fila (solapan en altura más de la mitad) cuando
    Tesseract las ha separado y `_se_puede_unir` lo permite (sin medianil, valor que no es otra etiqueta y estructura
    de formulario en la zona). La línea unida conserva la caja de las dos, la confianza media ponderada y el texto
    INTACTO de las dos; queda señalada (`valor_unido`): el ruido de los extremos del valor se quita solo al sacar el
    campo (`estructura.casillas_y_campos`). Una línea que no acaba en «:», sin vecina en su fila o en duda no se
    toca."""
    out = list(lineas)
    unidas = 0
    i = 0
    while i < len(out):
        e = out[i]
        if not e.texto.rstrip().endswith(":"):
            i += 1
            continue
        mejor, dist = None, UNION_ETIQUETA_VALOR_MAX
        for j, v in enumerate(out):
            if j == i or v.caja.x < e.caja.x + e.caja.w - 1e-6 or v.sin_su_linea or e.sin_su_linea:
                continue
            arriba, abajo = max(e.caja.y, v.caja.y), min(e.caja.y + e.caja.h, v.caja.y + v.caja.h)
            if abajo - arriba < 0.5 * min(e.caja.h, v.caja.h):
                continue
            d = v.caja.x - (e.caja.x + e.caja.w)
            if d < dist:
                mejor, dist = j, d
        if mejor is None or not _se_puede_unir(e, out[mejor], [x for k, x in enumerate(out) if k not in (i, mejor)]):
            i += 1
            continue
        v = out[mejor]
        antes = e.antes_de_casillas
        if antes is None and v.antes_de_casillas is not None:
            antes = f"{e.texto.rstrip()} {v.antes_de_casillas}"
        x0, y0 = min(e.caja.x, v.caja.x), min(e.caja.y, v.caja.y)
        x1, y1 = max(e.caja.x + e.caja.w, v.caja.x + v.caja.w), max(e.caja.y + e.caja.h, v.caja.y + v.caja.h)
        n = e.palabras + v.palabras
        nueva = LineaOcr(f"{e.texto.rstrip()} {v.texto.strip()}",
                         round((e.confianza * e.palabras + v.confianza * v.palabras) / n, 4) if n else e.confianza,
                         Caja(x0, y0, x1 - x0, y1 - y0), n, e.parrafo, e.lectura,
                         tuple(e.casillas_pos) + tuple(v.casillas_pos), antes_de_casillas=antes, valor_unido=True)
        out[i] = nueva
        del out[mejor]
        unidas += 1
        if mejor < i:
            i -= 1
    return out, unidas


#: Resolución que se supone a una imagen que no la declara (el tamaño de una casilla se mide en mm).
DPI_IMAGEN_SUPUESTO = 300


def _pdf_una_imagen(dic_imagen: str, datos: bytes, ancho: int, alto: int) -> bytes:
    """PDF de una página de `ancho`×`alto` puntos con la imagen a página completa (dibujada a 72 ppp, un píxel
    por punto). Los datos van tal cual, sin decodificar."""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {ancho} {alto}] /Resources << /XObject << /Im 4 0 R >> >> "
            f"/Contents 5 0 R >>".encode(),
            f"<< /Type /XObject /Subtype /Image /Width {ancho} /Height {alto} {dic_imagen} /Length {len(datos)} >>\n"
            "stream\n".encode() + datos + b"\nendstream"]
    flujo = f"q {ancho} 0 0 {alto} 0 0 cm /Im Do Q".encode()
    objs.append(f"<< /Length {len(flujo)} >>\nstream\n".encode() + flujo + b"\nendstream")
    out, offs = b"%PDF-1.5\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def envolver_imagen(datos: bytes) -> tuple[bytes, int, bool]:
    """PNG o JPEG -> (PDF de una página con la imagen SIN decodificar, ppp, ppp supuesto).

    PDF admite el JPEG tal cual (DCTDecode) y los datos de un PNG tal cual (FlateDecode con predictor PNG). Así
    pdftoppm, ya declarado, puede dibujarlo en gris sin Pillow. No se admiten (ValueError con el motivo): PNG con
    transparencia o entrelazado, JPEG CMYK y cualquier otro formato."""
    import struct

    if datos[:8] == b"\x89PNG\r\n\x1a\n":
        i, idat, paleta, dpi = 8, [], None, None
        ancho = alto = prof = tipo = entrelazado = None
        while i + 8 <= len(datos):
            largo, clase = struct.unpack(">I4s", datos[i:i + 8])
            cuerpo = datos[i + 8:i + 8 + largo]
            if clase == b"IHDR":
                ancho, alto, prof, tipo, _, _, entrelazado = struct.unpack(">IIBBBBB", cuerpo[:13])
            elif clase == b"PLTE":
                paleta = cuerpo
            elif clase == b"IDAT":
                idat.append(cuerpo)
            elif clase == b"pHYs" and len(cuerpo) >= 9 and cuerpo[8] == 1:
                dpi = round(struct.unpack(">I", cuerpo[:4])[0] * 0.0254) or None
            elif clase == b"IEND":
                break
            i += 12 + largo
        if not ancho or not alto or not idat:
            raise ValueError("png_ilegible")
        if entrelazado:
            raise ValueError("png_entrelazado")
        if tipo in (4, 6):
            raise ValueError("png_con_transparencia")
        colores = {0: 1, 2: 3, 3: 1}.get(tipo)
        if colores is None:
            raise ValueError("png_tipo_desconocido")
        if tipo == 3:
            if not paleta:
                raise ValueError("png_ilegible")
            espacio = f"/ColorSpace [/Indexed /DeviceRGB {len(paleta) // 3 - 1} <{paleta.hex()}>]"
        else:
            espacio = "/ColorSpace /DeviceGray" if tipo == 0 else "/ColorSpace /DeviceRGB"
        dic = (f"{espacio} /BitsPerComponent {prof} /Filter /FlateDecode "
               f"/DecodeParms << /Predictor 15 /Colors {colores} /BitsPerComponent {prof} /Columns {ancho} >>")
        return _pdf_una_imagen(dic, b"".join(idat), ancho, alto), dpi or DPI_IMAGEN_SUPUESTO, dpi is None
    if datos[:2] == b"\xff\xd8":
        i, dpi, comp, ancho, alto = 2, None, None, None, None
        while i + 4 <= len(datos):
            if datos[i] != 0xFF:
                raise ValueError("jpeg_ilegible")
            marca = datos[i + 1]
            if marca == 0xFF:                       # bytes de relleno entre segmentos
                i += 1
                continue
            if marca in (0xD8, 0x01) or 0xD0 <= marca <= 0xD7:
                i += 2
                continue
            largo = struct.unpack(">H", datos[i + 2:i + 4])[0]
            seg = datos[i + 4:i + 2 + largo]
            if marca == 0xE0 and seg[:5] == b"JFIF\x00" and len(seg) >= 12:
                unidad, dx = seg[7], struct.unpack(">H", seg[8:10])[0]
                dpi = dx if unidad == 1 else round(dx * 2.54) if unidad == 2 else None
            if 0xC0 <= marca <= 0xCF and marca not in (0xC4, 0xC8, 0xCC):
                alto, ancho = struct.unpack(">HH", seg[1:5])
                comp = seg[5]
                break
            i += 2 + largo
        if not ancho or not alto:
            raise ValueError("jpeg_ilegible")
        espacio = {1: "/DeviceGray", 3: "/DeviceRGB"}.get(comp)
        if espacio is None:
            raise ValueError("jpeg_cmyk_o_desconocido")
        dic = f"/ColorSpace {espacio} /BitsPerComponent 8 /Filter /DCTDecode"
        return _pdf_una_imagen(dic, datos, ancho, alto), dpi or DPI_IMAGEN_SUPUESTO, not dpi
    raise ValueError("formato_sin_conversion")


# ------------------------------------------------------------- resultado OCR
@dataclass(frozen=True)
class LineaOcr:
    texto: str
    confianza: float          # media de sus palabras, 0-1
    caja: Caja                # normalizada sobre la PÁGINA
    palabras: int
    parrafo: tuple[int, int, int]   # (página tesseract, bloque, párrafo) para agrupar
    #: Procedencia: qué lectura la dio (`ocr@300ppp`, `relectura@400ppp`); None = la única lectura.
    lectura: str | None = None
    #: Cada casilla escrita en la línea, en orden: `(etiqueta, x, y, w, h)` (caja de la casilla sobre la página y su
    #: etiqueta por posición, `casillas_por_posicion`). Vacío = sin casillas o sin posiciones (solo texto).
    casillas_pos: tuple = ()
    #: Solo lecturas aparte de recuadros cuya línea (la de su etiqueta) se descartó por confianza o por no tener
    #: letras, con las palabras con letras de esa línea: tramo propio y señalado (`PaginaOcr.recuadros_sin_su_linea`);
    #: no se une con ninguna etiqueta.
    sin_su_linea: bool = False
    #: Con casillas vistas en la línea (escritas o dudosas): lo leído claramente ANTES de la primera (a más de
    #: `ETIQUETA_HUECO_MAX` anchos de casilla, sin ninguna palabra en ese hueco; si no, ""), lo único que puede dar
    #: un campo `etiqueta: valor` (`estructura.casillas_y_campos`). None = línea sin casillas vistas.
    antes_de_casillas: str | None = None
    #: La línea es «Etiqueta:» unida con su valor (`unir_etiqueta_valor`): al sacar el campo, el valor pierde el
    #: ruido de sus extremos (`estructura.sin_ruido_en_los_bordes`); el texto de la línea queda intacto.
    valor_unido: bool = False


@dataclass
class PaginaOcr:
    """Lo leído de una página (o de sus regiones)."""

    pagina: int
    lineas: list[LineaOcr] = field(default_factory=list)
    diagnostico: str | None = None            # None = leída con texto
    segundos: float = 0.0
    ancho_px: int | None = None
    alto_px: int | None = None
    dpi: int | None = None
    lineas_descartadas: int = 0               # baja confianza / sin alfanuméricos
    reanudada: bool = False
    psm: int | None = None
    casillas: int = 0                         # casillas dibujadas detectadas (escritas como [X] / [ ])
    casillas_dudosas: int = 0                 # detectadas sin poder decidir si están marcadas: no se escriben
    uniones_etiqueta_valor: int = 0           # «Etiqueta:» unida con su valor de la misma fila
    #: Por qué no se pudieron buscar casillas dibujadas (imagen suelta en un formato que no se convierte sin
    #: dependencias nuevas, sin pdftoppm…); None = se buscaron o no aplica.
    casillas_no_buscadas: str | None = None
    #: Recuadros vistos y no escritos, por motivo (`rellena`, `peine`, `tope`); ya sumados en `casillas_dudosas`.
    casillas_descartadas: dict = field(default_factory=dict)
    #: Contadores de formularios por zona (región) de la lectura elegida: la relectura de una zona trae los suyos.
    contadores_zona: list = field(default_factory=list)
    #: Cada casilla dibujada vista (diagnóstico de la medición): caja en la página, estado, tinta, regla.
    casillas_detalle: list = field(default_factory=list)
    #: Recuadros con contenido en los que Tesseract no leyó nada (`recuadros_sin_leer`); None = no se miró.
    recuadros_sin_leer: int | None = None
    #: Segundos de esa búsqueda sin formularios (dibujo en gris aparte): su coste, medido.
    segundos_recuadros: float = 0.0
    #: Recuadros con contenido leídos aparte y escritos en el texto (`MotorOcr._leer_recuadros`); None = no se miró.
    recuadros_leidos: int | None = None
    #: Segundos de esa lectura aparte (tiras de recuadros y, sin formularios, su dibujo en gris): su coste, medido.
    segundos_lectura_recuadros: float = 0.0
    #: Diagnóstico de cada tira leída aparte: caja, recuadros, lo leído (libre y con cifras), confianza, lo que entró
    #: o el motivo por el que no, y lo que Tesseract había leído encima.
    recuadros_tiras: list = field(default_factory=list)
    #: El tiempo común de las lecturas aparte se agotó (`PresupuestoRecuadros`): la página es provisional.
    recuadros_sin_tiempo: bool = False
    #: Sin formularios: por qué no se buscaron los recuadros con contenido (`plazo_agotado`, `demasiado_ruido`…);
    #: None = se buscaron. (Con formularios lo dice `casillas_no_buscadas`.)
    recuadros_no_buscados: str | None = None

    @property
    def palabras(self) -> int:
        return sum(x.palabras for x in self.lineas)

    @property
    def recuadros_sin_su_linea(self) -> int:
        """Lecturas de recuadros que quedan en el texto sin su etiqueta (su línea no se leyó con confianza)."""
        return sum(1 for x in self.lineas if x.sin_su_linea)

    @property
    def confianza_media(self) -> float | None:
        n = self.palabras
        return round(sum(x.confianza * x.palabras for x in self.lineas) / n, 4) if n else None

    def a_json(self) -> dict:
        d = asdict(self)
        d["lineas"] = [{**asdict(x), "caja": asdict(x.caja), "parrafo": list(x.parrafo)} for x in self.lineas]
        return d

    @classmethod
    def de_json(cls, d: dict) -> "PaginaOcr":
        lineas = [LineaOcr(x["texto"], x["confianza"], Caja(**x["caja"]), x["palabras"], tuple(x["parrafo"]),
                           x.get("lectura"), tuple(tuple(c) for c in x.get("casillas_pos") or ()),
                           bool(x.get("sin_su_linea")), x.get("antes_de_casillas"), bool(x.get("valor_unido")))
                  for x in d.pop("lineas", [])]
        return cls(lineas=lineas, **{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def lineas_de_tsv(tsv: str, *, region: Caja = PAGINA_ENTERA, confianza_minima: float = 0.0,
                  pagina_tsv: int | None = None, casillas: Sequence[CasillaDibujada] = (),
                  _etiquetas: dict | None = None) -> tuple[list[LineaOcr], int, int | None, int | None]:
    """TSV de Tesseract -> (líneas, descartadas, ancho_px, alto_px).

    Las cajas salen normalizadas sobre la imagen leída y se proyectan sobre la
    página con `region` (la caja de la región dentro de la página). Una línea
    sin ningún carácter alfanumérico o con confianza media por debajo de
    `confianza_minima` se descarta (y se cuenta).

    `casillas` (detectadas en la misma imagen, `casillas_dibujadas`, y conciliadas con `conciliar_casillas`): se
    AÑADEN escritas como en los formularios PDF (`[X]` o `[ ]`) en su sitio de la fila. Un recuadro da UNA
    casilla: el glifo que Tesseract leyó en él y que haría otra casilla en el texto (☐, ☒, «[X]», «[» y «]») se
    junta con ella y sale del texto; lo demás leído no se borra (la «D» o la «X» que lee en un recuadro se quedan).
    Una casilla dudosa no se escribe (y su glifo tampoco). Cada línea trae la etiqueta de cada casilla por posición
    (`LineaOcr.casillas_pos`). Una casilla sin
    texto en su fila forma su propia línea. La casilla no es una palabra de Tesseract: no cuenta en `palabras` ni
    en la confianza de la línea; una línea solo de casillas tiene 0 palabras y confianza 0.0, que no pesa en
    ninguna media (las medias ponderan por palabras) ni la descarta el suelo de confianza.
    """
    filas = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    ancho = alto = None
    for f in filas:
        if f.get("level") == "1" and (pagina_tsv is None or f.get("page_num") == str(pagina_tsv)):
            try:
                ancho, alto = int(f["width"]), int(f["height"])
            except (KeyError, TypeError, ValueError):
                pass
            break
    if not ancho or not alto:
        return [], 0, None, None
    grupos: dict[tuple[int, int, int, int], list[tuple[str, float, Caja]]] = {}
    orden: list[tuple[int, int, int, int]] = []
    for f in filas:
        if f.get("level") != "5":
            continue
        if pagina_tsv is not None and f.get("page_num") != str(pagina_tsv):
            continue
        texto = (f.get("text") or "").strip()
        if not texto:
            continue
        try:
            conf = float(f["conf"])
            clave = tuple(int(f[k]) for k in ("page_num", "block_num", "par_num", "line_num"))
            x, y, w, h = (int(f[k]) for k in ("left", "top", "width", "height"))
        except (KeyError, TypeError, ValueError):
            continue
        if conf < 0:
            continue
        caja = Caja(region.x + x / ancho * region.w, region.y + y / alto * region.h,
                    w / ancho * region.w, h / alto * region.h)
        if clave not in grupos:
            grupos[clave] = []
            orden.append(clave)
        de_recuadro = (f.get("word_num") or "").isdigit() and int(f["word_num"]) >= PALABRA_DE_RECUADRO
        grupos[clave].append((texto, conf / 100.0, caja, True, "t", "recuadro" if de_recuadro else None))
    proyectadas = [Caja(region.x + c.caja.x * region.w, region.y + c.caja.y * region.h, c.caja.w * region.w,
                        c.caja.h * region.h) for c in casillas]
    # Un recuadro, una casilla: el glifo o los trozos que Tesseract leyó de un recuadro dibujado («☐», «[X]», «[» y
    # «]») no son otra casilla; salen del texto y el recuadro se escribe una vez (o ninguna, si es dudoso).
    for clave in orden:
        quedan = []
        for p in grupos[clave]:
            if set(p[0]) & _HACE_CASILLA and any(_toca(p[2], cc) for cc in proyectadas):
                resto = _sin_glifos(p[0])
                # Lo que se leyó de un recuadro dado por vacío («E]», «[7]»: sin tinta dentro) tampoco es texto.
                if _lectura_de_borde(p[0]) and any(c.marcada is False and _toca(p[2], cc)
                                                    for c, cc in zip(casillas, proyectadas)):
                    resto = ""
                if not resto:
                    continue
                p = (resto, *p[1:])
            quedan.append(p)
        grupos[clave] = quedan
    con_casilla: set = set()
    for k, (c, caja) in enumerate(zip(casillas, proyectadas)):
        centro = caja.y + caja.h / 2
        fila = [g for g in orden if any(p[2].y <= centro <= p[2].y + p[2].h for p in grupos[g])]
        destino = min(fila, key=lambda g: min(abs(p[2].x - caja.x) for p in grupos[g])) if fila else None
        if c.marcada is None:                      # dudosa: no se escribe, pero separa etiquetas (posición)
            if destino is not None:
                grupos[destino].append(("", 0.0, caja, False, "d", k))
                grupos[destino].sort(key=lambda p: (p[2].x, p[3]))
            continue
        if destino is None:
            destino = (0, -1, -1, k)
            grupos[destino] = []
            orden.append(destino)
        grupos[destino].append(("[X]" if c.marcada else "[ ]", 0.0, caja, False, "c", k))   # no es lectura de Tesseract
        grupos[destino].sort(key=lambda p: (p[2].x, p[3]))
        con_casilla.add(destino)
    if casillas:
        orden.sort(key=lambda g: min((p[2].y for p in grupos[g]), default=0.0) if g[1] == -1 else -1.0)
    lineas: list[LineaOcr] = []
    descartadas = 0
    for clave in orden:
        pos, por_indice = _etiquetas_de_grupo(grupos[clave])
        if _etiquetas is not None:
            _etiquetas.update(por_indice)
        pal = [p for p in grupos[clave] if p[4] != "d"]
        if not pal:
            continue
        texto = " ".join(p[0] for p in pal)
        leidas = [p for p in pal if p[3]]
        conf = sum(p[1] for p in leidas) / len(leidas) if leidas else 0.0
        if leidas and ((not any(c.isalnum() for c in texto) and clave not in con_casilla) or conf < confianza_minima):
            descartadas += 1
            # Lo leído aparte en recuadros (aceptado con su propia prueba) no se pierde porque la línea de su
            # etiqueta sea ilegible: queda como tramo propio y señalado, con las palabras con letras de su línea
            # (desde recuadros-v5: un texto, aunque dudoso, no se pierde por llevar un recuadro leído).
            propias = [p for p in pal if p[4] == "t" and p[5] == "recuadro"]
            if any(c.isalnum() for p in propias for c in p[0]):
                conservar = [p for p in pal if p[4] == "t" and (p[5] == "recuadro" or any(c.isalpha() for c in p[0]))]
                lineas.append(_linea_de_palabras(conservar, clave, (), sin_su_linea=True))
            continue
        lineas.append(_linea_de_palabras(pal, clave, pos, antes=_antes_de_casillas(grupos[clave])))
    return lineas, descartadas, ancho, alto


def _antes_de_casillas(grupo: Sequence[tuple]) -> str | None:
    """Ver `LineaOcr.antes_de_casillas`: de las entradas de una línea (`lineas_de_tsv`), None si no hay casillas
    vistas (`c` escrita, `d` dudosa sin lectura aparte de recuadro dentro); si las hay, el texto de las palabras
    que acaban a más de `ETIQUETA_HUECO_MAX` anchos de casilla antes de la primera, o "" si alguna palabra cae en ese hueco (no se sabe si es la etiqueta de
    la casilla o el final de un valor: mejor perder el campo que inventarlo) o si la línea acaba en una casilla (las
    etiquetas van delante de sus casillas, «Sí [X] No [ ]», y lo de antes puede ser la de la primera)."""
    leido = [p[2] for p in grupo if p[4] == "t" and p[5] == "recuadro"]
    # Una dudosa cuyo contenido entró por la lectura aparte de recuadros («Piso: [3]») no es una casilla.
    cas = [p[2] for p in grupo if p[4] == "c" or (p[4] == "d" and not any(_toca(r, p[2]) for r in leido))]
    if not cas:
        return None
    primera = min(cas, key=lambda c: c.x)
    limite = primera.x - ETIQUETA_HUECO_MAX * primera.w
    antes = [p for p in grupo if p[4] == "t" and p[2].x < primera.x]
    if any(p[2].x + p[2].w > limite for p in antes) or max(grupo, key=lambda p: p[2].x)[2] in cas:
        return ""
    return " ".join(p[0] for p in sorted(antes, key=lambda p: p[2].x))


def _linea_de_palabras(pal: Sequence[tuple], clave: tuple, pos: tuple, sin_su_linea: bool = False,
                       antes: str | None = None) -> LineaOcr:
    """La línea de `lineas_de_tsv` con estas entradas (`(texto, confianza, caja, leída, tipo, …)`), su caja y la
    confianza media de las leídas."""
    leidas = [p for p in pal if p[3]]
    conf = sum(p[1] for p in leidas) / len(leidas) if leidas else 0.0
    x0 = min(p[2].x for p in pal)
    y0 = min(p[2].y for p in pal)
    x1 = max(p[2].x + p[2].w for p in pal)
    y1 = max(p[2].y + p[2].h for p in pal)
    caja = Caja(x0, y0, max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)).recortada() or Caja(x0, y0, 1e-6, 1e-6)
    return LineaOcr(" ".join(p[0] for p in pal), round(conf, 4), caja, len(leidas), clave[:3], casillas_pos=pos,
                    sin_su_linea=sin_su_linea, antes_de_casillas=antes)


def casillas_por_posicion(grupo: Sequence[tuple]) -> tuple:
    """Ver `_etiquetas_de_grupo`: `(etiqueta|None, x, y, w, h)` por cada casilla escrita, en el orden del texto."""
    return _etiquetas_de_grupo(grupo)[0]


def _etiquetas_de_grupo(grupo: Sequence[tuple]) -> tuple[tuple, dict]:
    """Etiqueta de cada casilla de una línea por POSICIÓN, no por orden en la línea: un error (una casilla de más o
    de menos) no desplaza las etiquetas de las demás.

    `grupo`: `(texto, confianza, caja, leída, tipo)` ordenadas por x; tipo `c` = casilla escrita, `d` = dudosa (no
    se escribe, pero separa), `t` = palabra (una palabra con glifo de casilla, ☐ o [X], también es casilla). Entre
    dos casillas, el texto va a la más cercana (si hay un hueco grande dentro, se parte: el trozo izquierdo a la
    izquierda, el derecho a la derecha); antes de la primera, lo que sigue al último «Etiqueta:» (el título del grupo
    no es etiqueta de la casilla); tras la última, a ella. Nada más lejos de `ETIQUETA_HUECO_MAX` anchos de casilla.
    Devuelve `(etiqueta|None, x, y, w, h)` por cada casilla escrita, en el orden del texto, y la etiqueta de cada
    casilla dibujada por su índice (sexto elemento de su entrada), escrita o dudosa."""
    from .estructura import normalizar_casillas

    toks: list[list] = []                          # [caja, tipo, texto propio, casillas que escribe, índice]
    for p in grupo:
        if p[4] in ("c", "d"):
            toks.append([p[2], "a", "", 1 if p[4] == "c" else 0, p[5] if len(p) > 5 else None])
            continue
        _, est = normalizar_casillas(p[0])
        if est:
            resto = _GLIFO_EN_PALABRA.sub(" ", p[0]).strip()
            toks.append([p[2], "a", resto if any(ch.isalnum() for ch in resto) else "", len(est), None])
        else:
            toks.append([p[2], "t", p[0], 0, None])
    anclas = [i for i, t in enumerate(toks) if t[1] == "a"]
    if not anclas:
        return (), {}
    anchos = sorted(toks[i][0].w for i in anclas)
    hueco_max = ETIQUETA_HUECO_MAX * anchos[len(anchos) // 2]

    def hueco(a: Caja, b: Caja) -> float:          # de `a` (izquierda) a `b` (derecha)
        return b.x - (a.x + a.w)

    def trozos(ini: int, fin: int) -> list[list[int]]:   # palabras seguidas, partidas por huecos grandes
        out: list[list[int]] = []
        for i in range(ini, fin):
            if out and hueco(toks[out[-1][-1]][0], toks[i][0]) <= hueco_max:
                out[-1].append(i)
            else:
                out.append([i])
        return out
    elegida: dict[int, tuple[float, list[int]]] = {}

    def asigna(ancla: int, palabras: list[int], d: float) -> None:
        if palabras and d <= hueco_max and (ancla not in elegida or d < elegida[ancla][0]):
            elegida[ancla] = (d, palabras)
    bordes = [-1, *anclas, len(toks)]
    for izq, der in zip(bordes, bordes[1:]):
        ts = trozos(izq + 1, der)
        if not ts:
            continue
        if izq == -1:                              # antes de la primera: lo que sigue al último «Etiqueta:»
            ult = ts[-1]
            dos_puntos = [k for k, i in enumerate(ult) if toks[i][2].endswith(":")]
            ult = ult[dos_puntos[-1] + 1:] if dos_puntos else ult
            if ult:
                asigna(der, ult, hueco(toks[ult[-1]][0], toks[der][0]))
        elif der == len(toks):                     # tras la última
            asigna(izq, ts[0], hueco(toks[izq][0], toks[ts[0][0]][0]))
        elif len(ts) == 1:                         # entre dos: a la más cercana
            d_izq, d_der = hueco(toks[izq][0], toks[ts[0][0]][0]), hueco(toks[ts[0][-1]][0], toks[der][0])
            asigna(izq, ts[0], d_izq) if d_izq <= d_der else asigna(der, ts[0], d_der)
        else:
            asigna(izq, ts[0], hueco(toks[izq][0], toks[ts[0][0]][0]))
            asigna(der, ts[-1], hueco(toks[ts[-1][-1]][0], toks[der][0]))
    out, por_indice = [], {}
    for i in anclas:
        caja, _, propio, n, k = toks[i]
        etiqueta = propio or (" ".join(toks[j][2] for j in elegida[i][1]) if i in elegida else None)
        out += [(etiqueta, round(caja.x, 4), round(caja.y, 4), round(caja.w, 4), round(caja.h, 4))] * n
        if k is not None:
            por_indice[k] = etiqueta
    return tuple(out), por_indice


def texto_de_lineas(lineas: Sequence[LineaOcr]) -> tuple[str, list[tuple[int, int, int]]]:
    """Texto de la página y tramos `(inicio, fin, índice de línea)`.

    Líneas del mismo párrafo separadas por salto; párrafos por línea en blanco.
    Las posiciones son exactas en el texto devuelto (la unión de líneas partidas
    que aplica luego `join_wrapped_lines` conserva la longitud).
    """
    partes: list[str] = []
    tramos: list[tuple[int, int, int]] = []
    cursor = 0
    anterior = None
    for i, linea in enumerate(lineas):
        if partes:
            sep = "\n" if linea.parrafo == anterior else "\n\n"
            partes.append(sep)
            cursor += len(sep)
        partes.append(linea.texto)
        tramos.append((cursor, cursor + len(linea.texto), i))
        cursor += len(linea.texto)
        anterior = linea.parrafo
    return "".join(partes), tramos


# --------------------------------------------------------------- configuración
@dataclass(frozen=True)
class ConfigOcr:
    idiomas: tuple[str, ...] = (IDIOMA_POR_DEFECTO,)
    psm: int = 3                   # segmentación automática de página (columnas, títulos)
    dpi: int = 300                 # recomendado por Tesseract para texto impreso
    lado_maximo_px: int = 4200     # tope del lado largo dibujado (memoria y tiempo)
    procesos: int = 2              # páginas en paralelo (≤ 4; 6 vCPU / 8 GB)
    plazo_pagina_s: float = 180.0
    plazo_total_s: float | None = None
    #: Regiones de imagen en páginas mixtas: lo que Tesseract «lee» encima de un dibujo sale con
    #: confianza baja. La V3 usaba 0.6 (CONFIANZA_DE_TEXTO); medido en páginas mixtas reales, 0.6 deja
    #: pasar basura de ilustración (p. ej. una línea de 0.63 sin sentido) y se sube a 0.7.
    confianza_minima_region: float = 0.7
    #: Suelo para cualquier línea (página escaneada o imagen): por debajo es ruido de lectura
    #: (medido: el mapa de Molins da líneas de 0.0-0.09; un escaneo de libro, ~0.9). Se cuenta.
    confianza_minima_linea: float = 0.4
    #: Imagen con poco texto legible con `psm` (mapa, cartel): se reintenta con texto disperso.
    psm_disperso: int | None = 11
    #: Formularios: casillas dibujadas detectadas en la imagen y «Etiqueta:» unida con su valor en la misma fila.
    #: Análisis de formularios escaneados (casillas dibujadas, unión etiqueta-valor). Apagado por defecto: el texto, la
    #: versión y los ids son los de siempre; se activa por configuración.
    formularios: bool = False
    #: Lectura aparte de los recuadros con contenido (dígitos de un código o una fecha) escrita en el texto, y
    #: comprobación de las marcas. Apagada de serie (el texto, la versión y los ids de siempre, sin una llamada más
    #: a Tesseract); los formularios la encienden (`lee_recuadros`).
    leer_recuadros: bool = False
    dir_reanudacion: Path | None = None
    tesseract: str | None = None
    pdftoppm: str | None = None
    pdftotext: str | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.procesos <= 4:
            raise ValueError("procesos debe estar entre 1 y 4")

    @property
    def lee_recuadros(self) -> bool:
        return self.formularios or self.leer_recuadros

    def clave(self, version: str) -> str:
        """Lo que cambia el resultado del OCR (para no reanudar con otra configuración)."""
        base = [version, "+".join(self.idiomas), str(self.psm), str(self.dpi), str(self.lado_maximo_px),
                str(self.confianza_minima_region), str(self.confianza_minima_linea)]
        # Sin formularios ni lectura de recuadros, la clave de siempre; aun así, una página guardada con el formato
        # anterior (sin los recuadros mirados, `_formato_sin_recuadros`) se relee una vez. Con ellos, el detector y la
        # versión de la lectura de recuadros entran en la clave.
        return "|".join(base + ([DETECTOR_FORMULARIOS, CAMPOS_DE_FORMULARIO] if self.formularios else [])
                        + ([LECTURA_RECUADROS] if self.lee_recuadros else []))


class MotorOcr:
    """Tesseract + pdftoppm locales. `OcrNoDisponible` si falta algo."""

    nombre = "tesseract"

    def __init__(self, config: ConfigOcr | None = None) -> None:
        self.config = config or ConfigOcr()
        self.tesseract = _which("tesseract", self.config.tesseract)
        if not self.tesseract:
            raise OcrNoDisponible("tesseract no está instalado")
        salida = _ejecutar([self.tesseract, "--version"], plazo_s=30)
        primera = ((salida.stdout or salida.stderr).decode("utf-8", "replace").splitlines() or [""])[0]
        self.version = primera.removeprefix("tesseract ").strip() or "desconocida"
        listado = _ejecutar([self.tesseract, "--list-langs"], plazo_s=30)
        instalados = {x.strip() for x in (listado.stdout + listado.stderr).decode("utf-8", "replace").splitlines()[1:]}
        faltan = [i for i in self.config.idiomas if i not in instalados]
        if faltan:
            raise OcrNoDisponible(f"idiomas de Tesseract no instalados: {faltan}")
        self.pdftoppm = _which("pdftoppm", self.config.pdftoppm)
        self.pdftotext = _which("pdftotext", self.config.pdftotext)

    @classmethod
    def si_disponible(cls, config: ConfigOcr | None = None) -> "MotorOcr | None":
        try:
            return cls(config)
        except (OcrNoDisponible, OSError, subprocess.SubprocessError):
            return None

    @property
    def descripcion(self) -> dict:
        return {"motor": self.nombre, "version": self.version, "idiomas": list(self.config.idiomas),
                "psm": self.config.psm, "dpi": self.config.dpi}

    # ------------------------------------------------------------ primitivas
    def _tsv(self, imagen: Path, dpi: int | None, psm: int | None = None, plazo_s: float | None = None,
             config: str | None = None) -> str:
        argv = [self.tesseract, str(imagen), "stdout", "-l", "+".join(self.config.idiomas),
                "--psm", str(psm or self.config.psm)]
        if dpi:
            argv += ["--dpi", str(dpi)]
        if config:
            argv += ["-c", config]
        with carga_pesada("ocr", "OCR con Tesseract", vigente=True):
            return _ejecutar(argv + ["tsv"], plazo_s=plazo_s or self.config.plazo_pagina_s).stdout.decode(
                "utf-8", "replace")

    def leer_imagen(self, imagen: Path) -> list[PaginaOcr]:
        """Imagen con texto (PNG/JPG/TIFF; un TIFF multipágina da una página por fotograma)."""
        t0 = time.monotonic()
        suelo = self.config.confianza_minima_linea
        try:
            tsv = self._tsv(imagen, None)
        except subprocess.TimeoutExpired:
            return [PaginaOcr(1, diagnostico=OCR_TIEMPO_AGOTADO, segundos=time.monotonic() - t0)]
        except (subprocess.CalledProcessError, OSError):
            return [PaginaOcr(1, diagnostico=OCR_FALLIDO, segundos=time.monotonic() - t0)]
        paginas_tsv = sorted({int(f.split("\t")[1]) for f in tsv.splitlines()[1:]
                              if f.startswith("1\t") and f.split("\t")[1].isdigit()}) or [1]
        leidas = {n: lineas_de_tsv(tsv, pagina_tsv=n, confianza_minima=suelo) for n in paginas_tsv}
        psm_usado = {n: self.config.psm for n in paginas_tsv}
        pobres = [n for n, (lin, *_) in leidas.items() if sum(x.palabras for x in lin) < PALABRAS_POBRE]
        tsv2 = None
        if pobres and self.config.psm_disperso and self.config.psm_disperso != self.config.psm:
            # Poco texto con la segmentación de página (mapa, cartel): texto disperso, y se queda
            # la lectura con más palabras fiables.
            try:
                tsv2 = self._tsv(imagen, None, self.config.psm_disperso)
            except (subprocess.SubprocessError, OSError):
                tsv2 = None
            for n in pobres if tsv2 else []:
                # Texto disperso = rótulos sobre un dibujo: el mismo umbral que las regiones de imagen.
                otra = lineas_de_tsv(tsv2, pagina_tsv=n,
                                     confianza_minima=max(suelo, self.config.confianza_minima_region))
                if sum(x.palabras for x in otra[0]) > sum(x.palabras for x in leidas[n][0]):
                    leidas[n] = otra
                    psm_usado[n] = self.config.psm_disperso
        # Casillas dibujadas: la imagen (PNG o JPEG) se envuelve en un PDF sin decodificarla y pdftoppm la
        # dibuja en gris; con las casillas se vuelve a agrupar la lectura (misma imagen, mismas coordenadas).
        casillas: list[CasillaDibujada] = []
        no_buscadas = gris = dpi_gris = None
        if self.config.formularios:
            if paginas_tsv != [1]:
                no_buscadas = "imagen_multipagina"
            else:
                casillas, no_buscadas, gris, dpi_gris = self._casillas_de_imagen(imagen)
        sin_leer = leidos = 0
        tiras: list[dict] = []
        s_lec = s_letras = 0.0
        presupuesto = PresupuestoRecuadros(t0 + self.config.plazo_pagina_s)
        if self.config.formularios and casillas:          # una letra leída dentro de una «marcada»: dudosa
            casillas, s_letras = self._letras_en_marcadas(gris, dpi_gris, casillas, presupuesto=presupuesto)
        if casillas or getattr(casillas, "descartadas", None) or getattr(casillas, "quitadas", None):
            for n in paginas_tsv:                    # una sola página (las multipágina no buscan casillas)
                fuente = tsv2 if psm_usado[n] != self.config.psm else tsv
                suelo_n = suelo if psm_usado[n] == self.config.psm else max(suelo, self.config.confianza_minima_region)
                halladas = falta_recuadro_junto_a_etiqueta(gris, fuente, casillas, pagina_tsv=n)
                casillas, leidas[n] = casillas_en_lineas(fuente, halladas, pagina_tsv=n, confianza_minima=suelo_n)
                halladas, otra, s = self._comprobar_marcas_leidas(gris, dpi_gris, casillas, halladas, presupuesto)
                s_letras += s
                if otra:
                    casillas, leidas[n] = casillas_en_lineas(fuente, halladas, pagina_tsv=n, confianza_minima=suelo_n)
                fuente, leidos, tiras, s_lec = self._leer_recuadros(gris, dpi_gris, fuente, casillas, pagina_tsv=n,
                                                                    presupuesto=presupuesto)
                s_lec += s_letras
                if leidos:
                    casillas, leidas[n] = casillas_en_lineas(fuente, halladas, pagina_tsv=n, confianza_minima=suelo_n)
                sin_leer = recuadros_sin_leer(fuente, casillas, pagina_tsv=n)
        segundos = (time.monotonic() - t0) / len(paginas_tsv)
        out = []
        for n in paginas_tsv:
            lineas, desc, w, h = leidas[n]
            unidas = 0
            if self.config.formularios:
                lineas, unidas = unir_etiqueta_valor(lineas)
            p = PaginaOcr(n, lineas, None if lineas else OCR_SIN_TEXTO, round(segundos, 3), w, h, None, desc)
            p.psm = psm_usado[n]
            if self.config.formularios:
                p.recuadros_sin_leer = sin_leer
                p.recuadros_leidos, p.segundos_lectura_recuadros, p.recuadros_tiras = leidos, round(s_lec, 3), tiras
                p.recuadros_sin_tiempo = presupuesto.agotado
                contadores_de_zonas(p, [{**casillas_contadas(casillas), "uniones_etiqueta_valor": unidas,
                                         **({"casillas_no_buscadas": no_buscadas} if no_buscadas else {})}])
            out.append(p)
        return out

    def _casillas_de_imagen(self, imagen: Path) -> tuple[list[CasillaDibujada], str | None, object, int | None]:
        """Casillas de una imagen suelta. PNG y JPEG se envuelven en un PDF (sin decodificarlos) y pdftoppm, ya
        declarado, los dibuja en gris a su tamaño; otro formato, o sin pdftoppm, se dice por qué no se buscaron.
        Devuelve también la imagen en gris y su resolución (para leer aparte los recuadros sin leer)."""
        if not self.pdftoppm:
            return [], "sin_pdftoppm", None, None
        try:
            pdf, dpi, dpi_supuesto = envolver_imagen(Path(imagen).read_bytes())
        except ValueError as exc:
            return [], str(exc), None, None
        with tempfile.TemporaryDirectory(prefix="s9k-cas-") as carpeta:
            ruta = Path(carpeta) / "i.pdf"
            ruta.write_bytes(pdf)
            raiz = Path(carpeta) / "i"
            argv = [self.pdftoppm, "-gray", "-r", "72", "-singlefile", str(ruta), str(raiz)]
            try:
                with carga_pesada("ocr", "dibujado de una imagen para buscar casillas", vigente=True):
                    _ejecutar(argv, plazo_s=self.config.plazo_pagina_s)
            except (subprocess.SubprocessError, OSError):
                return [], "imagen_no_rasterizable", None, None
            img = leer_pgm(raiz.with_suffix(".pgm")) if raiz.with_suffix(".pgm").is_file() else None
        if img is None:
            return [], "imagen_no_rasterizable", None, None
        cs = casillas_dibujadas(img, dpi)
        if cs.motivo:
            return [], cs.motivo, None, None
        return cs, ("resolucion_supuesta" if dpi_supuesto else None), img, dpi

    def _recuadros_de_region(self, pdf: Path, pagina: int, reg: Caja, ancho_pt: float, alto_pt: float,
                             plazo: float) -> ResultadoCasillas:
        """Sin formularios: la región dibujada en gris a `RECUADROS_DPI` solo para ver si tiene recuadros con
        contenido (`recuadros_sin_leer`). No cambia lo que lee Tesseract (el PNG de siempre)."""
        img = self._gris(pdf, pagina, reg, ancho_pt, alto_pt, RECUADROS_DPI, plazo)
        if img is None:
            return ResultadoCasillas.sin_buscar("no_rasterizable")
        return casillas_dibujadas(img, RECUADROS_DPI)

    def _gris(self, pdf: Path, pagina: int, reg: Caja, ancho_pt: float, alto_pt: float, dpi: int, plazo: float):
        """La región de la página dibujada en gris (PGM) a `dpi`, o None si no se pudo."""
        ancho_px, alto_px = max(1, round(ancho_pt / 72.0 * dpi)), max(1, round(alto_pt / 72.0 * dpi))
        with tempfile.TemporaryDirectory(prefix="s9k-rec-") as carpeta:
            raiz = Path(carpeta) / "r"
            argv = [self.pdftoppm, "-gray", "-hide-annotations", "-r", str(dpi), "-f", str(pagina), "-l", str(pagina),
                    "-singlefile"]
            if reg != PAGINA_ENTERA:
                argv += ["-x", str(int(reg.x * ancho_px)), "-y", str(int(reg.y * alto_px)),
                         "-W", str(max(1, round(reg.w * ancho_px))), "-H", str(max(1, round(reg.h * alto_px)))]
            try:
                with carga_pesada("ocr", "dibujado en gris para buscar recuadros", vigente=True):
                    _ejecutar(argv + [str(pdf), str(raiz)], plazo_s=plazo)
            except (subprocess.SubprocessError, OSError):
                return None
            pgm = raiz.with_suffix(".pgm")
            return leer_pgm(pgm) if pgm.is_file() else None

    def _letras_en_marcadas(self, img, dpi: int | None, casillas: Sequence[CasillaDibujada], *,
                            plazo_s: float | None = None, presupuesto: "PresupuestoRecuadros | None" = None
                            ) -> tuple[Sequence[CasillaDibujada], float]:
        """Cada casilla dada por marcada se lee aparte (su interior sin borde, un carácter). Una letra o una cifra
        (no `MARCAS_LEIDAS`) leída con confianza (`letra_en_marca`) la deja dudosa (`letra_leida`): una letra con
        trazos en diagonal (A, K, N, V…) puede tener forma de aspa. Leída sin confianza, también, salvo un aspa
        clara o un visto (`letra_dudosa`). Sin comprobar (error de Tesseract o sin tiempo en `presupuesto`), dudosa
        (`letra_sin_comprobar`): ante la duda, no [X]. Devuelve las casillas y los segundos."""
        t0 = time.monotonic()
        marcadas = [k for k, c in enumerate(casillas) if c.marcada]
        if img is None or not marcadas:
            return casillas, time.monotonic() - t0
        presupuesto = presupuesto or PresupuestoRecuadros(None if plazo_s is None else t0 + plazo_s)
        nuevas = list(casillas)
        with tempfile.TemporaryDirectory(prefix="s9k-marca-") as carpeta:
            for k in marcadas:
                tira, _ = tira_de_recuadros(img, [casillas[k]])
                if tira is None:
                    continue
                ruta = Path(carpeta) / f"m{k}.pgm"
                _escribir_pgm(ruta, tira)
                plazo = presupuesto.pedir()
                regla = None
                if plazo is None:
                    regla = "letra_sin_comprobar"
                else:
                    try:
                        texto, conf = _lectura_de_tira(self._tsv(ruta, dpi, 10, plazo_s=plazo))
                    except subprocess.TimeoutExpired:
                        presupuesto.agotado = True
                        regla = "letra_sin_comprobar"
                    except (subprocess.SubprocessError, OSError):
                        regla = "letra_sin_comprobar"
                    else:
                        if letra_en_marca(texto, conf):
                            regla = "letra_leida"
                        elif letra_en_marca(texto, 1.0) and not _exenta(casillas[k], texto):
                            regla = "letra_dudosa"
                if regla:
                    nuevas[k] = replace(casillas[k], marcada=None, regla=regla)
        return _con_estados(casillas, nuevas), time.monotonic() - t0

    def _comprobar_marcas_leidas(self, img, dpi: int | None, casillas: Sequence[CasillaDibujada],
                                 halladas: Sequence[CasillaDibujada], presupuesto: "PresupuestoRecuadros"
                                 ) -> tuple[Sequence[CasillaDibujada], bool, float]:
        """Las casillas marcadas por una marca leída en la página (`marca_leida`, sin forma de marca) pasan por la
        misma lectura aparte que las demás (`_letras_en_marcadas`, nunca como aspa clara). Las que no la pasan se
        señalan en `halladas` (su regla, que `conciliar_casillas` ya no promueve): `(halladas, cambió, segundos)`."""
        leidas = [replace(c, clara=False) for c in casillas if c.regla == "marca_leida" and c.marcada]
        if not leidas:
            return halladas, False, 0.0
        revisadas, s = self._letras_en_marcadas(img, dpi, leidas, presupuesto=presupuesto)
        vetadas = [r for r in revisadas if r.marcada is None]
        if not vetadas:
            return halladas, False, s
        nuevas = [next((replace(h, regla=v.regla) for v in vetadas if _solape(h.caja, v.caja) >= 0.5), h)
                  for h in halladas]
        return _con_estados(halladas, nuevas), True, s

    def _leer_recuadros(self, img, dpi: int | None, tsv: str, casillas: Sequence[CasillaDibujada], *,
                        region: Caja = PAGINA_ENTERA, pagina_tsv: int | None = None, plazo_s: float | None = None,
                        presupuesto: "PresupuestoRecuadros | None" = None) -> tuple[str, int, list[dict], float]:
        """Lee aparte, tira a tira (`filas_de_recuadros`), los recuadros con tinta que no son casillas escritas (los
        quitados por peine y los dudosos): el interior de cada uno sin su borde (`tira_de_recuadros`), con Tesseract
        (una línea; un carácter si es un recuadro solo) dos veces, libre y con solo cifras. Lo seguro
        (`aceptar_lectura_recuadros`) sustituye en el TSV a lo que Tesseract leyó encima (`tsv_con_recuadros`); lo
        demás no entra y, si no se leyó nada, queda el aviso. Devuelve el TSV, los recuadros leídos, el diagnóstico
        de cada tira (caja sobre la página, lo leído en la página, libre y con cifras, confianza, lo que entró o el
        motivo) y los segundos. Con el tiempo común de la página (`presupuesto`): agotado, la tira se queda sin leer
        (`tiempo_agotado`) y no se lee ninguna más."""
        t0 = time.monotonic()
        # Las dudosas solo por su grupo (`grupo_dudoso`: una [X] o un [ ]) no son recuadros con contenido.
        cand = [*(getattr(casillas, "quitadas", None) or []),
                *(c for c in casillas if c.marcada is None and c.regla != "grupo_dudoso")]
        if img is None or not cand:
            return tsv, 0, [], time.monotonic() - t0
        presupuesto = presupuesto or PresupuestoRecuadros(None if plazo_s is None else t0 + plazo_s)
        lecturas: list[tuple[Caja, str, float]] = []
        tiras: list[dict] = []
        cajas: list[Caja] = []                       # la caja (en la imagen) de cada tira de `tiras`
        vacias: list[Caja] = []                      # tiras sin tinta: un hueco entre dos trozos de una fila
        de_tira: list[list[CasillaDibujada]] = []     # los recuadros con tinta de cada tira de `tiras`
        with tempfile.TemporaryDirectory(prefix="s9k-tira-") as carpeta:
            for k, fila in enumerate(filas_de_recuadros(cand)):
                tinta = [CASILLA_VACIA_MAX < c.tinta < CASILLA_RELLENA_MIN for c in fila]
                con_tinta = [c for c, t in zip(fila, tinta) if t]
                if not con_tinta:
                    vacias.append(_caja_de(fila))
                    continue
                # Un recuadro vacío entre dos con tinta («2 8 _ 0»): la tira no se lee junta (no es «280»).
                hueco = False in tinta[tinta.index(True):len(tinta) - tinta[::-1].index(True)]
                tira, n = (None, 0) if hueco else tira_de_recuadros(img, fila)
                if hueco:
                    x0, y0 = min(c.caja.x for c in con_tinta), min(c.caja.y for c in con_tinta)
                    x1 = max(c.caja.x + c.caja.w for c in con_tinta)
                    y1 = max(c.caja.y + c.caja.h for c in con_tinta)
                    tiras.append({"caja": [round(v, 4) for v in (region.x + x0 * region.w, region.y + y0 * region.h,
                                                                 (x1 - x0) * region.w, (y1 - y0) * region.h)],
                                  "recuadros": len(fila), "con_tinta": len(con_tinta), "motivo": "hueco"})
                    cajas.append(Caja(x0, y0, x1 - x0, y1 - y0))
                    de_tira.append(con_tinta)
                    continue
                if tira is None:
                    continue
                x0, y0 = min(c.caja.x for c in con_tinta), min(c.caja.y for c in con_tinta)
                x1 = max(c.caja.x + c.caja.w for c in con_tinta)
                y1 = max(c.caja.y + c.caja.h for c in con_tinta)
                caja = Caja(x0, y0, x1 - x0, y1 - y0)
                diag: dict = {"caja": [round(v, 4) for v in (region.x + x0 * region.w, region.y + y0 * region.h,
                                                             (x1 - x0) * region.w, (y1 - y0) * region.h)],
                              "recuadros": len(fila), "con_tinta": n}
                tiras.append(diag)
                cajas.append(caja)
                de_tira.append(con_tinta)
                ruta = Path(carpeta) / f"t{k}.pgm"
                _escribir_pgm(ruta, tira)
                psm = 7 if n > 1 else 10
                try:
                    plazo = presupuesto.pedir()
                    libre = self._tsv(ruta, dpi, psm, plazo_s=plazo) if plazo else None
                    plazo = presupuesto.pedir() if plazo else None
                    cifras = self._tsv(ruta, dpi, psm, plazo_s=plazo, config=LISTA_DE_CIFRAS) if plazo else None
                except subprocess.TimeoutExpired:
                    presupuesto.agotado = True
                    libre = cifras = None
                except (subprocess.SubprocessError, OSError):
                    diag["motivo"] = "error"
                    continue
                if cifras is None:                   # sin tiempo: se para aquí (se avisa en la página)
                    diag["motivo"] = "tiempo_agotado"
                    break
                texto, conf, motivo = aceptar_lectura_recuadros(libre, cifras, n)
                diag.update(libre=_lectura_de_tira(libre)[0], cifras=_lectura_de_tira(cifras)[0], confianza=conf,
                            entra=texto, motivo=motivo,
                            # Cada trozo con su confianza: si la mínima viene de un trozo suelto o de toda la tira.
                            palabras={k: [[t, round(c, 4)] for t, c in _palabras_de_tira(v)]
                                      for k, v in (("libre", libre), ("cifras", cifras))})
                diag["_conf"] = conf
        # Trozos de una misma fila: si entre dos hay uno sin leer (rechazado, con hueco, con error o sin tiempo) o
        # una tira vacía, no entra ninguno (un código a trozos no se escribe incompleto como si fuera entero).
        # Un recuadro que el detector no vio: entre dos trozos cabe uno sin separador leído, o junto a un trozo, a su
        # paso, hay un recuadro (sus lados) con tinta. El número estaría incompleto: no entra (ni su fila).
        for i in _junto_a_recuadro_sin_ver(img, tsv, pagina_tsv, cajas, de_tira):
            if tiras[i].get("entra") is not None:
                tiras[i].update(entra=None, motivo="recuadro_sin_ver")
        incompletas = _filas_incompletas(cajas, [d.get("entra") is not None for d in tiras], vacias)
        leidos = 0
        for d, caja, mala in zip(tiras, cajas, incompletas):
            conf = d.pop("_conf", 0.0)
            if d.get("entra") is None:
                continue
            if mala:
                d.update(entra=None, motivo="fila_incompleta")
                continue
            lecturas.append((caja, d["entra"], conf))
            leidos += d["con_tinta"]
        for d in tiras:
            d.pop("_conf", None)
        sin_entrar: list[int] = []
        nuevo, encima = tsv_con_recuadros(tsv, lecturas, pagina_tsv, sin_entrar)
        entran = [d for d in tiras if d.get("entra") is not None]
        for d, en in zip(entran, encima):
            d["en_pagina"] = en
        for k in sin_entrar:                         # la palabra de encima no se separa de su etiqueta
            entran[k].update(entra=None, motivo="etiqueta_pegada")
            leidos -= entran[k]["con_tinta"]
        return nuevo, leidos, tiras, time.monotonic() - t0

    def dpi_para(self, ancho_pt: float, alto_pt: float) -> int:
        lado_pulgadas = max(ancho_pt, alto_pt) / 72.0
        if lado_pulgadas <= 0:
            return self.config.dpi
        return max(72, min(self.config.dpi, int(self.config.lado_maximo_px / lado_pulgadas)))

    def leer_pagina_pdf(self, pdf: Path, pagina: int, regiones: Sequence[Caja], ancho_pt: float,
                        alto_pt: float, *, confianza_minima: float = 0.0, dpi: int | None = None,
                        plazo_s: float | None = None) -> PaginaOcr:
        """Dibuja la página (o cada región) con pdftoppm y la lee con Tesseract. Una página, un fallo.

        `dpi` y `plazo_s`: los de una relectura (`releer_mayor_resolucion`, que ya aplica sus topes)."""
        if not self.pdftoppm:
            return PaginaOcr(pagina, diagnostico=OCR_PAGINA_NO_RASTERIZABLE)
        t0 = time.monotonic()
        dpi = self.dpi_para(ancho_pt, alto_pt) if dpi is None else dpi
        plazo = plazo_s or self.config.plazo_pagina_s
        ancho_px = max(1, round(ancho_pt / 72.0 * dpi))
        alto_px = max(1, round(alto_pt / 72.0 * dpi))
        resultado = PaginaOcr(pagina, dpi=dpi, ancho_px=ancho_px, alto_px=alto_px, psm=self.config.psm)
        zonas: list[dict] = []
        sin_leer, no_mirados, s_rec = 0, False, 0.0
        n_leidos, s_lec = 0, 0.0
        todas_tiras: list[dict] = []
        no_buscados: str | None = None
        presupuesto = PresupuestoRecuadros(t0 + plazo)    # común a tiras y marcas de toda la página
        with tempfile.TemporaryDirectory(prefix="s9k-ocr-") as carpeta:
            for i, reg in enumerate(regiones):
                raiz = Path(carpeta) / f"r{i}"
                # Con formularios, PGM (gris sin comprimir): Tesseract lo lee y la detección de casillas también, sin
                # Pillow. Sin ellos, el PNG de siempre (mismo dibujo, misma lectura).
                formato = [] if self.config.formularios else ["-png"]
                argv = [self.pdftoppm, *formato, "-gray", "-hide-annotations", "-r", str(dpi),
                        "-f", str(pagina), "-l", str(pagina), "-singlefile"]
                completa = reg == PAGINA_ENTERA
                if not completa:
                    x, y = int(reg.x * ancho_px), int(reg.y * alto_px)
                    w, h = max(1, round(reg.w * ancho_px)), max(1, round(reg.h * alto_px))
                    argv += ["-x", str(x), "-y", str(y), "-W", str(w), "-H", str(h)]
                    # La caja de lo que se dibuja de verdad (redondeo a píxeles).
                    reg = Caja(x / ancho_px, y / alto_px, w / ancho_px, h / alto_px)
                try:
                    with carga_pesada("ocr", "rasterizado con pdftoppm", vigente=True):
                        _ejecutar(argv + [str(pdf), str(raiz)], plazo_s=plazo)
                except subprocess.TimeoutExpired:
                    return _con(resultado, OCR_TIEMPO_AGOTADO, t0)
                except (subprocess.CalledProcessError, OSError):
                    return _con(resultado, OCR_PAGINA_NO_RASTERIZABLE, t0)
                png = raiz.with_suffix(".pgm" if self.config.formularios else ".png")
                if not png.is_file():
                    return _con(resultado, OCR_PAGINA_NO_RASTERIZABLE, t0)
                zona: dict = {}
                img = None
                try:
                    img = leer_pgm(png) if self.config.formularios else None
                    casillas = casillas_dibujadas(img, dpi) if self.config.formularios else []
                    if getattr(casillas, "motivo", None):          # plazo, trabajo o ruido: se dice, ninguna
                        zona["casillas_no_buscadas"] = casillas.motivo
                        casillas = []
                    # Sin formularios no se escribe ninguna casilla, pero se mira si hay recuadros con contenido que
                    # Tesseract no lee (dígitos en recuadros): se avisa, no se pierden callando.
                    t_rec = time.monotonic()
                    recuadros = ([] if self.config.formularios
                                 else self._recuadros_de_region(pdf, pagina, reg, ancho_pt, alto_pt, plazo))
                    s_rec += time.monotonic() - t_rec
                    tsv = self._tsv(png, dpi, plazo_s=plazo)
                except subprocess.TimeoutExpired:
                    return _con(resultado, OCR_TIEMPO_AGOTADO, t0)
                except (subprocess.CalledProcessError, OSError):
                    return _con(resultado, OCR_FALLIDO, t0)
                finally:
                    png.unlink(missing_ok=True)
                if self.config.formularios:              # una letra leída dentro de una «marcada»: dudosa
                    casillas, s = self._letras_en_marcadas(img, dpi, casillas, presupuesto=presupuesto)
                    s_lec += s
                    # Un recuadro de la fila que no se vio, junto a su etiqueta: la fila no se da por contestada.
                    casillas = falta_recuadro_junto_a_etiqueta(img, tsv, casillas)
                halladas = casillas
                casillas, (lineas, desc, _, _) = casillas_en_lineas(tsv, halladas, region=reg, dpi=dpi,
                                                                    confianza_minima=confianza_minima)
                if self.config.formularios:              # una marca leída en la página, también comprobada
                    halladas, otra, s = self._comprobar_marcas_leidas(img, dpi, casillas, halladas, presupuesto)
                    s_lec += s
                    if otra:
                        casillas, (lineas, desc, _, _) = casillas_en_lineas(tsv, halladas, region=reg, dpi=dpi,
                                                                            confianza_minima=confianza_minima)
                # Los recuadros con tinta que no son casillas escritas se leen aparte; lo seguro sustituye en el TSV a
                # lo leído encima y se vuelve a agrupar; lo demás no entra y se avisa. Sin formularios, la región en
                # gris a la resolución de lectura, solo si hay alguno.
                leidos = 0
                tiras = []
                if self.config.formularios:
                    tsv, leidos, tiras, s = self._leer_recuadros(img, dpi, tsv, casillas, region=reg,
                                                                 presupuesto=presupuesto)
                    s_lec += s
                elif getattr(recuadros, "motivo", None):          # búsqueda cortada: se guarda por qué y se avisa
                    no_mirados = True
                    if recuadros.motivo in BUSQUEDA_CORTADA:
                        no_buscados = no_buscados or recuadros.motivo
                    # Encendida, lo que no se buscó por reloj tampoco se leyó: la página es provisional.
                    if self.config.leer_recuadros and recuadros.motivo == CASILLAS_PLAZO_AGOTADO:
                        presupuesto.agotado = True
                elif self.config.leer_recuadros:        # apagada (de serie): el texto de siempre, ni una lectura más
                    if any(c.marcada is None and CASILLA_VACIA_MAX < c.tinta < CASILLA_RELLENA_MIN
                           for c in [*(getattr(recuadros, "quitadas", None) or []), *recuadros]):
                        t_lec = time.monotonic()
                        gris = self._gris(pdf, pagina, reg, ancho_pt, alto_pt, dpi, plazo)
                        tsv, leidos, tiras, _ = self._leer_recuadros(gris, dpi, tsv, recuadros, region=reg,
                                                                     presupuesto=presupuesto)
                        s_lec += time.monotonic() - t_lec
                if leidos:
                    casillas, (lineas, desc, _, _) = casillas_en_lineas(tsv, halladas, region=reg, dpi=dpi,
                                                                        confianza_minima=confianza_minima)
                if self.config.formularios:
                    sin_leer += recuadros_sin_leer(tsv, casillas)
                elif not getattr(recuadros, "motivo", None):
                    sin_leer += recuadros_sin_leer(tsv, recuadros, todas=True)
                n_leidos += leidos
                todas_tiras += tiras
                if self.config.formularios:
                    lineas, unidas = unir_etiqueta_valor(lineas)
                    zona.update(casillas_contadas(casillas, reg), uniones_etiqueta_valor=unidas)
                zonas.append(zona)
                # Párrafos de regiones distintas no se mezclan.
                resultado.lineas += [replace(x, parrafo=(i, *x.parrafo[1:])) for x in lineas]
                resultado.lineas_descartadas += desc
        if self.config.formularios:
            contadores_de_zonas(resultado, zonas)
        resultado.recuadros_sin_leer = None if no_mirados else sin_leer
        resultado.segundos_recuadros = round(s_rec, 3)
        resultado.recuadros_leidos = None if no_mirados else n_leidos
        resultado.segundos_lectura_recuadros = round(s_lec, 3)
        resultado.recuadros_tiras = todas_tiras
        resultado.recuadros_sin_tiempo = presupuesto.agotado
        resultado.recuadros_no_buscados = no_buscados
        resultado.diagnostico = None if resultado.lineas else OCR_SIN_TEXTO
        resultado.segundos = round(time.monotonic() - t0, 3)
        return resultado

    def cajas_nativas(self, pdf: Path, pagina: int) -> list[Caja]:
        """Cajas de las palabras con texto nativo de la página (`pdftotext -bbox`). [] si no se puede."""
        from .paginas_pdf import cajas_de_pdftotext_bbox

        if not self.pdftotext:
            return []
        try:
            r = _ejecutar([self.pdftotext, "-bbox", "-f", str(pagina), "-l", str(pagina), str(pdf), "-"], plazo_s=60)
        except (subprocess.SubprocessError, OSError):
            return []
        return cajas_de_pdftotext_bbox(r.stdout.decode("utf-8", "replace"))


def contadores_de_zonas(p: PaginaOcr, zonas: Sequence[dict]) -> None:
    """Pone en la página los totales de formularios de sus zonas (los de la lectura elegida en cada una)."""
    p.contadores_zona = [dict(z) for z in zonas]
    p.casillas = sum(z.get("casillas", 0) for z in zonas)
    p.casillas_dudosas = sum(z.get("casillas_dudosas", 0) for z in zonas)
    p.uniones_etiqueta_valor = sum(z.get("uniones_etiqueta_valor", 0) for z in zonas)
    descartadas: dict = {}
    for z in zonas:
        for k, v in (z.get("casillas_descartadas") or {}).items():
            descartadas[k] = descartadas.get(k, 0) + v
    p.casillas_descartadas = descartadas
    p.casillas_detalle = [c for z in zonas for c in z.get("casillas_detalle", [])]
    motivos = [z["casillas_no_buscadas"] for z in zonas if z.get("casillas_no_buscadas")]
    # El que obliga a más: el del reloj (no definitivo) antes que los deterministas.
    p.casillas_no_buscadas = (CASILLAS_PLAZO_AGOTADO if CASILLAS_PLAZO_AGOTADO in motivos
                              else motivos[0] if motivos else None)


#: Búsqueda de casillas cortada por el reloj: lo leído depende de la carga de la máquina.
CASILLAS_PLAZO_AGOTADO = "plazo_agotado"
#: Búsqueda de recuadros cortada (por reloj, por trabajo o por ruido): se guarda por qué y se avisa.
BUSQUEDA_CORTADA = (CASILLAS_PLAZO_AGOTADO, "demasiado_trabajo", "demasiado_ruido")


def lectura_provisional(p: PaginaOcr) -> bool:
    """La lectura dependió del reloj (búsqueda de casillas cortada por plazo): no se guarda como definitiva."""
    return p.casillas_no_buscadas == CASILLAS_PLAZO_AGOTADO or p.recuadros_sin_tiempo or any(
        z.get("casillas_no_buscadas") == CASILLAS_PLAZO_AGOTADO for z in p.contadores_zona)


def _con(resultado: PaginaOcr, diagnostico: str, t0: float) -> PaginaOcr:
    resultado.lineas = []
    resultado.diagnostico = diagnostico
    resultado.segundos = round(time.monotonic() - t0, 3)
    return resultado


# ------------------------------------------------------- trabajo por páginas
@dataclass(frozen=True)
class TrabajoPagina:
    pagina: int
    regiones: tuple[Caja, ...]
    ancho_pt: float
    alto_pt: float
    confianza_minima: float = 0.0


def escribir_privado(ruta: Path, texto: str) -> None:
    """Escritura atómica de un intermedio con texto del documento: solo quien ejecuta lo lee (0600)."""
    tmp = ruta.with_name(f".{ruta.name}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(texto)
    tmp.replace(ruta)


def directorio_privado(d: Path) -> Path:
    """Crea (o corrige) un directorio de intermedios: 0700."""
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _formato_sin_recuadros(d: dict) -> bool:
    """Página guardada con el formato anterior, sin mirar los recuadros sin leer: se vuelve a leer (darla por mirada
    callaría lo que haya en sus recuadros)."""
    return "recuadros_sin_leer" not in d or "recuadros_leidos" not in d


class Reanudacion:
    """Una página terminada se guarda en `<dir>/<clave>/p<n>.json` (escritura atómica, 0600 en un directorio 0700).
    Contiene texto del documento: la retención la aplica el worker (`Worker.limpiar_intermedios`)."""

    def __init__(self, raiz: Path | None, source_hash: str, clave_config: str) -> None:
        self.dir = None
        if raiz is not None:
            h = hashlib.sha256(f"{source_hash}|{clave_config}".encode()).hexdigest()[:24]
            directorio_privado(Path(raiz))
            self.dir = directorio_privado(Path(raiz) / h)

    def cargar(self, pagina: int) -> PaginaOcr | None:
        if self.dir is None:
            return None
        f = self.dir / f"p{pagina}.json"
        if not f.is_file():
            return None
        try:
            d = json.loads(f.read_text("utf-8"))
            if _formato_sin_recuadros(d):
                return None
            p = PaginaOcr.de_json(d)
        except (ValueError, KeyError, TypeError):
            return None
        p.reanudada = True
        return p

    def guardar(self, p: PaginaOcr) -> None:
        # Solo lo definitivo: un tiempo agotado o un fallo se reintentan en la siguiente pasada.
        # Tampoco una página cuya búsqueda de casillas cortó el reloj (otra pasada puede leer otro texto).
        if self.dir is None or p.diagnostico not in (None, OCR_SIN_TEXTO) or lectura_provisional(p):
            return
        escribir_privado(self.dir / f"p{p.pagina}.json", json.dumps(p.a_json(), ensure_ascii=False))

    def _ruta_relectura(self, pagina: int, clave: str) -> Path:
        return self.dir / f"r{pagina}-{hashlib.sha256(clave.encode()).hexdigest()[:16]}.json"

    def cargar_relectura(self, pagina: int, clave: str) -> tuple[PaginaOcr, dict] | None:
        """Relectura ya hecha de la página con los mismos topes (`clave`): página resultante e informe."""
        if self.dir is None:
            return None
        f = self._ruta_relectura(pagina, clave)
        if not f.is_file():
            return None
        try:
            d = json.loads(f.read_text("utf-8"))
            if _formato_sin_recuadros(d["pagina"]):
                return None
            p = PaginaOcr.de_json(d["pagina"])
        except (ValueError, KeyError, TypeError):
            return None
        p.reanudada = True
        return p, {**d["informe"], "reanudada": True}

    def guardar_relectura(self, pagina: int, clave: str, p: PaginaOcr, informe: dict) -> None:
        """Solo una relectura ejecutada (no una omitida por un tope, que se reintenta en la siguiente pasada) y que no
        dependió del reloj."""
        # La que agotó su plazo completo de página se guarda (se agotaría siempre); la recortada por el tope total, no.
        if self.dir is None or lectura_provisional(p) or informe.get("omitida") == "tope_de_tiempo_total" \
                or (informe.get("diagnostico_relectura") == OCR_TIEMPO_AGOTADO and informe.get("plazo_recortado")):
            return
        escribir_privado(self._ruta_relectura(pagina, clave),
                         json.dumps({"pagina": p.a_json(), "informe": informe}, ensure_ascii=False))


def leer_paginas_pdf(motor: MotorOcr, pdf: Path, trabajos: Iterable[TrabajoPagina], *,
                     reanudacion: Reanudacion | None = None) -> dict[int, PaginaOcr]:
    """OCR de las páginas pedidas, con `procesos` en paralelo, plazo total y reanudación."""
    cfg = motor.config
    limite = time.monotonic() + cfg.plazo_total_s if cfg.plazo_total_s else None
    out: dict[int, PaginaOcr] = {}
    pendientes: list[TrabajoPagina] = []
    for t in trabajos:
        previa = reanudacion.cargar(t.pagina) if reanudacion else None
        if previa is not None:
            out[t.pagina] = previa
        else:
            pendientes.append(t)

    def uno(t: TrabajoPagina) -> PaginaOcr:
        if limite is not None and time.monotonic() >= limite:
            return PaginaOcr(t.pagina, diagnostico=OCR_FUERA_DE_PLAZO)
        p = motor.leer_pagina_pdf(pdf, t.pagina, t.regiones, t.ancho_pt, t.alto_pt,
                                  confianza_minima=t.confianza_minima)
        if reanudacion:
            reanudacion.guardar(p)
        return p

    if cfg.procesos == 1 or len(pendientes) <= 1:
        for t in pendientes:
            out[t.pagina] = uno(t)
    else:
        with ThreadPoolExecutor(max_workers=cfg.procesos) as ex:
            for p in ex.map(uno, pendientes):
                out[p.pagina] = p
    return out


# ------------------------------------------------------------ relectura a mayor resolución
@dataclass(frozen=True)
class TopesRelectura:
    """Topes de la relectura de páginas o zonas de mala calidad. Provisionales hasta medirlos con OCR real."""

    dpi: int = 400                    # resolución pedida (`estructura.DPI_RELECTURA`)
    lado_maximo_px: int = 6000        # lado largo dibujado
    #: ancho × alto dibujado: acota la memoria de pdftoppm y de Tesseract (≈ 30 MB por imagen en gris).
    pixeles_max: int = 30_000_000
    plazo_pagina_s: float = 240.0     # por página releída (pdftoppm y Tesseract, cada uno)
    plazo_total_s: float = 900.0      # para todas las relecturas del documento
    paginas_max: int = 20             # páginas releídas como máximo por documento
    #: La relectura sustituye a la original solo si su confianza media gana al menos esto y conserva al menos
    #: `palabras_minimas` de sus palabras (más confianza perdiendo texto no es mejor lectura).
    mejora_minima: float = 0.02
    palabras_minimas: float = 0.8
    #: Releer también las páginas o zonas que piden revisión humana (no solo las de «releer»). Apagado por defecto
    #: hasta medirlo; aunque la relectura gane, la página sigue marcada para revisión humana.
    releer_revision: bool = False

    def dpi_para(self, ancho_pt: float, alto_pt: float) -> int:
        """Resolución de la relectura respetando el lado máximo y los píxeles máximos (0 si no se puede)."""
        w, h = ancho_pt / 72.0, alto_pt / 72.0
        if w <= 0 or h <= 0:
            return 0
        return max(0, min(self.dpi, int(self.lado_maximo_px / max(w, h)), int((self.pixeles_max / (w * h)) ** 0.5)))


#: Una línea con letras de la lectura original tiene equivalente en la relectura si las líneas con letras de esta
#: cubren al menos esta fracción de su caja (sumando, sobre la página). Provisional, sin medir.
RELECTURA_EQUIVALENTE_MIN = 0.5
#: Versión de la elección entre lectura original y relectura (entra en la clave de la relectura guardada): v2, la
#: relectura no gana una zona si deja sin equivalente una línea con una palabra de la original. Cuando el veto cambia
#: la elección (`vetada` en la zona), la versión entra también en la del texto (`documentos._versiones_texto`).
ELECCION_RELECTURA = "eleccion-v2"


def _clave_relectura(topes: "TopesRelectura") -> str:
    return f"{ELECCION_RELECTURA}|{topes!r}"


#: Una palabra: al menos tres letras seguidas. Solo una línea con una palabra veta la relectura (una mancha con una
#: letra suelta, «a», «l |», no).
_PALABRA_QUE_PROTEGE = re.compile(r"[^\W\d_]{3,}")


def _sin_equivalente(vieja: Sequence[LineaOcr], otra: Sequence[LineaOcr]) -> tuple[int, int]:
    """Líneas con letras de `vieja` (la lectura original de una zona) que ninguna línea con letras de `otra` (la
    relectura) cubre en `RELECTURA_EQUIVALENTE_MIN` de su caja: texto que la relectura perdería. Devuelve
    `(las que vetan, las demás)`: veta la que tiene una palabra (`_PALABRA_QUE_PROTEGE`), sin mirar su confianza (la
    línea que se protege puede ser poco fiable); las demás (una letra suelta, una mancha) solo se cuentan."""
    cajas = [y.caja for y in otra if any(c.isalpha() for c in y.texto)]
    perdidas = [x for x in vieja if any(c.isalpha() for c in x.texto)
                and sum(_solape(x.caja, c) for c in cajas) < RELECTURA_EQUIVALENTE_MIN]
    vetan = sum(1 for x in perdidas if _PALABRA_QUE_PROTEGE.search(x.texto))
    return vetan, len(perdidas) - vetan


def _media(lineas: Sequence[LineaOcr]) -> tuple[float | None, int]:
    n = sum(x.palabras for x in lineas)
    return (round(sum(x.confianza * x.palabras for x in lineas) / n, 4) if n else None), n


def _con_lectura(lineas: Sequence[LineaOcr], lectura: str, region: int | None = None) -> list[LineaOcr]:
    return [replace(x, lectura=x.lectura or lectura,
                    parrafo=x.parrafo if region is None else (region, *x.parrafo[1:])) for x in lineas]


def _recuadros_de_la_eleccion(previa: PaginaOcr, nueva: PaginaOcr, ganadoras: Sequence[Caja]) -> dict:
    """Tras la relectura, las tiras de recuadros (y los recuadros leídos) de la lectura elegida en cada zona: las de
    la relectura dentro de una zona que ganó, las de la original fuera de ellas (el centro de la tira decide)."""
    def en(t: dict) -> bool:
        x, y, w, h = t["caja"]
        cx, cy = x + w / 2, y + h / 2
        return any(z.x <= cx <= z.x + z.w and z.y <= cy <= z.y + z.h for z in ganadoras)
    tiras = [t for t in previa.recuadros_tiras if not en(t)] + [t for t in nueva.recuadros_tiras if en(t)]
    leidos = sum(t.get("con_tinta", 0) for t in tiras if t.get("entra") is not None)
    return {"recuadros_tiras": tiras,
            "recuadros_leidos": None if previa.recuadros_leidos is None and nueva.recuadros_leidos is None else leidos,
            "recuadros_sin_tiempo": previa.recuadros_sin_tiempo or nueva.recuadros_sin_tiempo}


def releer_mayor_resolucion(motor: "MotorOcr", pdf: Path, trabajos: Iterable[TrabajoPagina],
                            previas: dict[int, PaginaOcr], topes: TopesRelectura,
                            reloj=time.monotonic, reanudacion: "Reanudacion | None" = None
                            ) -> tuple[dict[int, PaginaOcr], dict[int, dict]]:
    """Relee a más resolución solo las páginas o zonas (regiones) cuya calidad pide `releer_mayor_resolucion`.

    Por zona se queda con UNA lectura completa (la original o la relectura), nunca mezcla líneas de dos; la
    relectura no gana si deja sin equivalente una línea con letras de la original (`_sin_equivalente`). Cada
    línea conserva su caja sobre la página y su procedencia (`lectura`: `ocr@300ppp`, `relectura@400ppp`).
    Devuelve las páginas (las no releídas, sin tocar) y un informe por página con lo intentado y lo elegido.
    Con `reanudacion`, una relectura ya hecha con los mismos topes no se repite: se recupera con su informe."""
    from .estructura import calidad_ocr

    limite = reloj() + topes.plazo_total_s
    out, informe, releidas = dict(previas), {}, 0
    for t in trabajos:
        previa = previas.get(t.pagina)
        if previa is None or previa.diagnostico is not None:
            continue
        guardada = reanudacion.cargar_relectura(t.pagina, _clave_relectura(topes)) if reanudacion else None
        if guardada is not None:
            out[t.pagina], informe[t.pagina] = guardada
            releidas += 1                          # cuenta para el tope: al continuar no se releen otras
            continue
        zonas = {i: [x for x in previa.lineas if x.parrafo[0] == i] for i in range(len(t.regiones))}
        un_bloque = len(t.regiones) == 1
        piden = {"releer_mayor_resolucion"} | ({"revision_humana"} if topes.releer_revision else set())
        malas = [i for i, lin in zonas.items()
                 if calidad_ocr(lin, previa.dpi, previa.lineas_descartadas if un_bloque else 0)["decision"] in piden]
        if not malas:
            continue
        fila: dict = {"zonas_releidas": malas, "dpi_original": previa.dpi,
                      "calidad_inicial": calidad_ocr(previa.lineas, previa.dpi, previa.lineas_descartadas)}
        informe[t.pagina] = fila
        dpi = topes.dpi_para(t.ancho_pt, t.alto_pt)
        if dpi <= (previa.dpi or 0):
            fila["omitida"] = "tope_de_resolucion"
            continue
        if releidas >= topes.paginas_max:
            fila["omitida"] = "tope_de_paginas"
            continue
        if reloj() >= limite:
            fila["omitida"] = "tope_de_tiempo_total"
            continue
        releidas += 1
        nueva = motor.leer_pagina_pdf(pdf, t.pagina, [t.regiones[i] for i in malas], t.ancho_pt, t.alto_pt,
                                      confianza_minima=t.confianza_minima, dpi=dpi,
                                      plazo_s=(plazo := min(topes.plazo_pagina_s, max(1.0, limite - reloj()))))
        fila.update({"plazo_recortado": plazo < topes.plazo_pagina_s, "dpi_relectura": dpi, "pixeles": (nueva.ancho_px or 0) * (nueva.alto_px or 0),
                     "segundos": nueva.segundos, "diagnostico_relectura": nueva.diagnostico, "zonas": []})
        original = f"ocr@{previa.dpi}ppp" if previa.dpi else "ocr"
        lineas: list[LineaOcr] = []
        zonas_cont: list[dict] = []
        con_zonas = len(previa.contadores_zona) == len(t.regiones)
        cambio = False
        ganadoras: list[int] = []
        for i in range(len(t.regiones)):
            vieja = _con_lectura(zonas[i], original)
            cont_vieja = previa.contadores_zona[i] if con_zonas else {}
            if i not in malas:
                lineas += vieja
                zonas_cont.append(cont_vieja)
                continue
            j = malas.index(i)
            otra = [x for x in nueva.lineas if x.parrafo[0] == j] if nueva.diagnostico is None else []
            (mv, pv), (mo, po) = _media(vieja), _media(otra)
            # Ni pierde una línea con letras de la original (sin equivalente por solape de cajas).
            sin_equivalente, sin_equivalente_sin_veto = _sin_equivalente(vieja, otra)
            habria_ganado = (mo is not None and (mv is None or mo >= mv + topes.mejora_minima)
                             and po >= topes.palabras_minimas * pv)
            gana = habria_ganado and not sin_equivalente
            zona = {"region": i, "confianza_original": mv, "palabras_original": pv,
                    "confianza_relectura": mo, "palabras_relectura": po,
                    "lineas_sin_equivalente": sin_equivalente,
                    "lineas_sin_equivalente_sin_veto": sin_equivalente_sin_veto,
                    "elegida": "relectura" if gana else "original"}
            if habria_ganado and not gana:
                # El veto cambió la elección: el texto es otro que con la elección anterior (`_versiones_texto`).
                zona["vetada"] = True
            fila["zonas"].append(zona)
            lineas += _con_lectura(otra, f"relectura@{dpi}ppp", i) if gana else vieja
            # Los contadores de formularios, los de la lectura elegida en esa zona.
            nuevas = nueva.contadores_zona
            zonas_cont.append((nuevas[j] if j < len(nuevas) else {}) if gana else cont_vieja)
            cambio |= gana
            if gana:
                ganadoras.append(i)
        if cambio:
            todo = un_bloque or len(malas) == len(t.regiones)
            out[t.pagina] = replace(previa, lineas=lineas, dpi=dpi if todo else previa.dpi,
                                    ancho_px=nueva.ancho_px if todo else previa.ancho_px,
                                    alto_px=nueva.alto_px if todo else previa.alto_px,
                                    lineas_descartadas=nueva.lineas_descartadas if todo else previa.lineas_descartadas,
                                    recuadros_sin_leer=(nueva.recuadros_sin_leer if todo
                                                        else previa.recuadros_sin_leer),
                                    segundos=round(previa.segundos + (nueva.segundos or 0.0), 3),
                                    **_recuadros_de_la_eleccion(previa, nueva, [t.regiones[i] for i in ganadoras]))
            if con_zonas:
                contadores_de_zonas(out[t.pagina], zonas_cont)
        if reanudacion is not None:
            reanudacion.guardar_relectura(t.pagina, _clave_relectura(topes), out[t.pagina], fila)
    return out, informe
