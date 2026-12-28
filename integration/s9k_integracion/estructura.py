"""Estructura documental que no necesita ejecutar OCR: formularios PDF y calidad de una página OCR.

Formularios. Los valores de los campos de un formulario PDF (AcroForm) no están en el flujo de
contenido de la página: `extract_text` y `pdftotext` no los ven. Aquí se leen de las anotaciones
`/Widget` de cada página, con su caja (`/Rect`), y se devuelven como líneas posicionadas para que el
orden de lectura los coloque junto a su etiqueta (que sí es texto de la página). Una casilla se
escribe `[X]` (marcada) o `[ ]` (sin marcar). Solo se lee lo que el PDF declara; nada se infiere.

Formularios escaneados. En las líneas OCR, las casillas leídas como glifo (☐ ☒ ☑, `[x]`) se escriben como en
los formularios PDF y se listan casillas y campos `etiqueta: valor` con página, caja, confianza y procedencia.

Calidad OCR. Con las confianzas por línea que ya da Tesseract se clasifica la página (o cada zona) en
`aceptar`, `releer_mayor_resolucion` o `revision_humana`. La relectura la ejecuta
`ocr.releer_mayor_resolucion`, con topes de resolución, píxeles y tiempo. Los umbrales son provisionales
hasta medirlos con OCR real (ver `PENDIENTE_DE_MEDIR`).
"""
from __future__ import annotations

import dataclasses
import re
from typing import Any, Sequence

from .paginas_pdf import Caja, _caja_de_pagina, caja_de_ctm, giro_de

MARCADA, SIN_MARCAR = "[X]", "[ ]"
_APAGADO = ("/Off", "Off", "")


def _obj(x: Any) -> Any:
    return x.get_object() if hasattr(x, "get_object") else x


def _heredado(campo: Any, clave: str) -> Any:
    """Valor del campo o de sus padres (los widgets de un campo con varios hijos heredan /FT, /V)."""
    vistos = 0
    while campo is not None and vistos < 16:
        if clave in campo:
            return _obj(campo[clave])
        campo = _obj(campo.get("/Parent")) if "/Parent" in campo else None
        vistos += 1
    return None


def lineas_de_formulario(page: Any) -> list[tuple[str, Caja]]:
    """(texto, caja normalizada) de los campos de formulario con valor de una página."""
    anotaciones = _obj(page.get("/Annots")) if hasattr(page, "get") else None
    if not anotaciones:
        return []
    caja_pagina, giro = _caja_de_pagina(page), giro_de(page)
    out: list[tuple[str, Caja]] = []
    for a in anotaciones:
        w = _obj(a)
        if w is None or w.get("/Subtype") != "/Widget" or "/Rect" not in w:
            continue
        tipo, valor = _heredado(w, "/FT"), _heredado(w, "/V")
        if tipo == "/Btn":
            estado = w.get("/AS", valor)
            texto = SIN_MARCAR if estado is None or str(estado) in _APAGADO else MARCADA
        elif tipo in ("/Tx", "/Ch"):
            if valor is None:
                continue
            if isinstance(valor, (list, tuple)):
                valor = ", ".join(str(_obj(v)) for v in valor)
            texto = " ".join(str(valor).split())
            if not texto:
                continue
        else:
            continue
        x0, y0, x1, y1 = (float(v) for v in w["/Rect"])
        caja = caja_de_ctm([abs(x1 - x0), 0.0, 0.0, abs(y1 - y0), min(x0, x1), min(y0, y1)], caja_pagina, giro)
        caja = caja.recortada()
        if caja is not None:
            out.append((texto, caja))
    return out


# --------------------------------------------------------------------------- calidad de una página OCR
#: Provisionales (sin medir con OCR real): una línea por debajo de `LINEA_BAJA` es dudosa.
LINEA_BAJA = 0.6
#: Confianza media (ponderada por palabras) por debajo de la cual se propone releer a más resolución.
RELEER_SI_MEDIA_MENOR = 0.75
#: Por debajo de esto, o con más de `FRACCION_DUDOSA_MAX` de líneas dudosas, revisión humana.
REVISION_SI_MEDIA_MENOR = 0.6
FRACCION_DUDOSA_MAX = 0.5
DPI_RELECTURA = 400

PENDIENTE_DE_MEDIR = (
    "umbrales LINEA_BAJA, RELEER_SI_MEDIA_MENOR, REVISION_SI_MEDIA_MENOR y FRACCION_DUDOSA_MAX contra CER real",
    "si releer a 400 ppp mejora el CER en páginas de baja calidad y cuánto tiempo y memoria cuesta "
    "(topes de `ocr.TopesRelectura`: píxeles, tiempo por página y total, páginas por documento)",
    "criterio de la mejor lectura (mejora mínima de confianza y fracción de palabras conservadas)",
    "formularios escaneados: casillas leídas por Tesseract (glifos ☐/☒, X sueltas) frente a la verdad",
    "formularios: pares etiqueta-valor en la misma fila leídos como tabla por el orden de lectura",
    "varias columnas con OCR: orden (tau de Kendall) en páginas de baja calidad, no solo en limpias",
)


def calidad_ocr(lineas: Sequence[Any], dpi: int | None, descartadas: int = 0) -> dict[str, Any]:
    """Clasifica una página OCR por sus confianzas. `lineas`: objetos con `confianza` (0-1) y `palabras`."""
    palabras = sum(x.palabras for x in lineas)
    lineas = [x for x in lineas if x.palabras]       # una línea solo de casillas dibujadas no es lectura OCR
    total = len(lineas) + descartadas
    if not palabras:
        return {"decision": "revision_humana", "motivo": "sin_palabras_legibles", "confianza_media": None,
                "fraccion_dudosa": 1.0 if total else None}
    media = sum(x.confianza * x.palabras for x in lineas) / palabras
    dudosas = sum(1 for x in lineas if x.confianza < LINEA_BAJA) + descartadas
    fraccion = dudosas / total
    if media < REVISION_SI_MEDIA_MENOR or fraccion > FRACCION_DUDOSA_MAX:
        decision, motivo = "revision_humana", "confianza_insuficiente"
    elif media < RELEER_SI_MEDIA_MENOR and (dpi or 0) < DPI_RELECTURA:
        decision, motivo = "releer_mayor_resolucion", f"confianza_media_baja: releer a {DPI_RELECTURA} ppp"
    else:
        decision, motivo = "aceptar", None
    return {"decision": decision, "motivo": motivo, "confianza_media": round(media, 4),
            "fraccion_dudosa": round(fraccion, 4), "provisional": True}


# --------------------------------------------------------------------------- formularios escaneados (OCR)
#: Glifos de casilla tal como los devuelve el OCR. Solo se normaliza lo que se lee como casilla: un recuadro
#: dibujado que Tesseract lee como «O» o «D» no se interpreta (nada se infiere). «■» y «✓» sueltos no se
#: toman como casilla (también son viñetas y marcas de texto).
_CASILLA_VACIA = "☐□❏❑"
_CASILLA_MARCADA = "☒☑⊠"
_CASILLA_ASCII = re.compile(r"\[\s*([xX✓✔])?\s*\]")
_CAMPO = re.compile(r"^\s*(?P<etiqueta>[^:\[\]]{1,60}?)\s*:\s*(?P<valor>.*?)\s*$")
_RELLENO = re.compile(r"^[\s_.·…\-]*$")
CAMPOS_MAX_POR_PAGINA = 200


def normalizar_casillas(texto: str) -> tuple[str, list[bool]]:
    """Casillas del texto OCR escritas como en los formularios PDF (`[X]` / `[ ]`) y su estado, en orden."""
    estados: list[bool] = []

    def ascii_(m: re.Match) -> str:
        estados.append(bool(m.group(1)))
        return MARCADA if m.group(1) else SIN_MARCAR
    partes = []
    for trozo in re.split(f"([{_CASILLA_VACIA}{_CASILLA_MARCADA}])", texto):
        if trozo and trozo in _CASILLA_VACIA:
            estados.append(False)
            partes.append(SIN_MARCAR)
        elif trozo and trozo in _CASILLA_MARCADA:
            estados.append(True)
            partes.append(MARCADA)
        else:
            partes.append(_CASILLA_ASCII.sub(ascii_, trozo))
    return "".join(partes), estados


#: Un trozo entre «|» que es solo una etiqueta («Nombre:») o empieza por una en mayúscula de 1 a 3 palabras
#: («Nombre: Víctor»). Los dos puntos van seguidos de blanco o del final: ni horas (10:30) ni rutas (C:/…, http://).
_ETIQUETA_SOLA = re.compile(r"^(?P<etiqueta>[^\W\d_][\w.'/()-]*(?: [\w.'/()-]+){0,2})\s*:$")
_ETIQUETA_Y_VALOR = re.compile(r"^(?P<etiqueta>[^\W\d_a-zà-ÿ][\w.'/()-]*(?: [\w.'/()-]+){0,2})\s*:\s+(?P<valor>\S.*)$")


#: Forma de etiqueta de un campo (`_forma_de_etiqueta`): como mucho estas palabras («Fecha de nacimiento», «Lugar y
#: fecha de expedición»; una frase con dos puntos es más larga). Provisional, sin medir.
ETIQUETA_PALABRAS_MAX = 6
#: Un párrafo del OCR (mismo `parrafo`) de al menos estas líneas sin casillas, de las que menos de la mitad tienen
#: forma de campo, es prosa: ninguna de sus líneas da campo (su texto se queda). Provisional, sin medir.
PARRAFO_PROSA_LINEAS = 3
#: Lo que puede ir delante de la primera letra de una etiqueta sin quitarle la forma («¿Tiene hijos?», «(*) Nombre»).
_ANTES_DE_ETIQUETA = "¿¡(*) "


def _forma_de_etiqueta(etiqueta: str) -> bool:
    """Una etiqueta de campo es corta (`ETIQUETA_PALABRAS_MAX`) y empieza por mayúscula o cifra («Nombre», «2º
    apellido», «DNI»; delante solo `_ANTES_DE_ETIQUETA`): lo que empieza en minúscula sigue una frase («dijo», «sin
    decir nada») y lo que empieza por raya o comillas abre un diálogo o una cita. Sin vocabulario: solo forma."""
    palabras = etiqueta.split()
    if not palabras or len(palabras) > ETIQUETA_PALABRAS_MAX:
        return False
    inicio = etiqueta.lstrip(_ANTES_DE_ETIQUETA)[:1]
    return inicio.isdigit() or inicio.isupper()


def _campo_simple(texto: str) -> tuple[str, str | None] | None:
    m = _CAMPO.match(texto)
    hora = m and m.group("etiqueta")[-1:].isdigit() and m.group("valor")[:1].isdigit()   # «a las 10:30»
    forma = m and _forma_de_etiqueta(m.group("etiqueta"))
    if m and not hora and forma and any(c.isalpha() for c in m.group("etiqueta")):
        valor = m.group("valor")
        return " ".join(m.group("etiqueta").split()), None if _RELLENO.match(valor) else valor
    return None


#: Caracteres que, solos en un trozo (separado por espacios) de un extremo del valor unido, son ruido de la lectura
#: («+ | Camino Viejo 50», «266 759 889 *»). Un trozo con letras o cifras («+34», «-5», «(s/n)»), un signo que forma
#: parte del valor («%», «€») o una casilla («[ ]», «[» y «]») no lo es.
_RUIDO_DE_BORDE = frozenset("|+*·•.,;:_=~^<>«»\"'`!?¡¿-–—/\\(){}#")
#: Signos que se quedan si les sigue una cifra, aunque haya un espacio («- 5 °C», «< 10», «+ 34 600», «( 91 ) 555»).
_SIGNO_DE_CIFRA = frozenset("-+<>(")


def sin_ruido_en_los_bordes(valor: str) -> str:
    """El valor sin los trozos de ruido (`_RUIDO_DE_BORDE`) de sus extremos; lo de dentro no se toca."""
    trozos = valor.split()
    while trozos and set(trozos[0]) <= _RUIDO_DE_BORDE and not (
            trozos[0][-1] in _SIGNO_DE_CIFRA and len(trozos) > 1 and trozos[1][:1].isdigit()):
        trozos.pop(0)
    while trozos and set(trozos[-1]) <= _RUIDO_DE_BORDE:
        trozos.pop()
    return " ".join(trozos)


def campos_de_linea(texto: str) -> list[tuple[str, str | None]]:
    """Campos `etiqueta: valor` de una línea. Si la línea tiene trozos separados por «|» (una raya vertical que el
    OCR lee así entre dos pares) y alguno, que no es el primero, es otra etiqueta, cada etiqueta abre su campo: el
    primero no se traga al segundo. «Etiqueta:» sola toma como valor el trozo siguiente si no es otra etiqueta; otro
    trozo que no es etiqueta sigue en el valor del campo anterior (`a | b`: nada se pierde de los campos). Sin
    «|», o sin otra etiqueta tras él, la regla de siempre (una línea, un campo)."""
    trozos = [t.strip() for t in texto.split("|")]
    trozos = [t for t in trozos if t]
    def es_etiqueta(t: str) -> bool:
        return bool(_ETIQUETA_SOLA.match(t) or _ETIQUETA_Y_VALOR.match(t))
    if len(trozos) < 2 or not any(es_etiqueta(t) for t in trozos[1:]):
        campo = _campo_simple(texto)
        return [campo] if campo else []
    out: list[tuple[str, str | None]] = []
    i = 0
    while i < len(trozos):
        t = trozos[i]
        sola, con_valor = _ETIQUETA_SOLA.match(t), _ETIQUETA_Y_VALOR.match(t)
        if sola:
            siguiente = trozos[i + 1] if i + 1 < len(trozos) else None
            if siguiente is not None and not es_etiqueta(siguiente):
                out.append((" ".join(sola.group("etiqueta").split()),
                            None if _RELLENO.match(siguiente) else siguiente))
                i += 2
                continue
            out.append((" ".join(sola.group("etiqueta").split()), None))
        elif con_valor or (i == 0 and _campo_simple(t)):
            campo = _campo_simple(t)
            if campo:
                out.append(campo)
        elif out and not _RELLENO.match(t):         # un trozo que no es etiqueta sigue al valor del campo anterior
            etq, val = out[-1]
            out[-1] = (etq, f"{val} | {t}" if val is not None else t)
        i += 1
    return [c for c in out if _forma_de_etiqueta(c[0])]


def _etiquetas_de_casillas(texto: str, n: int) -> tuple[str | None, list[str | None]]:
    """Título del grupo y etiqueta de cada casilla de una línea ya normalizada, solo con el texto (cuando no hay
    posiciones). Lo de antes de la primera casilla hasta el último «:» es el título; si tras él queda texto, las
    etiquetas van delante de su casilla («Sí [X] No [ ]»); si no, detrás («[X] Sí [ ] No»)."""
    trozos = [t.strip() for t in re.split(r"\[X\]|\[ \]", texto)]
    if len(trozos) != n + 1:
        return None, [None] * n
    titulo, _, delante = trozos[0].rpartition(":")
    grupo = " ".join(titulo.split()) or None
    delante = delante.strip()
    propias = [delante, *trozos[1:n]] if delante else trozos[1:]
    return grupo, [t or None for t in propias]


def _parrafos_de_prosa(lineas: Sequence[Any]) -> set:
    """Párrafos del OCR (`parrafo`) que son prosa: `PARRAFO_PROSA_LINEAS` o más líneas sin casillas (ni vistas ni
    escritas) y menos de la mitad con forma de campo. Una línea sin `parrafo` no forma párrafo."""
    cuenta: dict = {}
    for x in lineas:
        clave = getattr(x, "parrafo", None)
        texto, estados = normalizar_casillas(x.texto)
        if clave is None or estados or getattr(x, "antes_de_casillas", None) is not None:
            continue
        n, con_forma = cuenta.get(clave, (0, 0))
        cuenta[clave] = (n + 1, con_forma + bool(campos_de_linea(texto)))
    return {k for k, (n, con_forma) in cuenta.items() if n >= PARRAFO_PROSA_LINEAS and 2 * con_forma < n}


def casillas_y_campos(lineas: Sequence[Any], pagina: int) -> tuple[list[Any], list[dict[str, Any]]]:
    """Formulario escaneado: normaliza las casillas de las líneas OCR y lista casillas y campos `etiqueta: valor`.

    Devuelve las líneas (las que tienen casillas, con el texto normalizado; el resto, iguales) y los campos con
    página, caja, confianza y procedencia. Un campo sin valor (`Fecha: ____`) sale con `valor` None. Cada casilla
    lleva SU etiqueta (por posición si la lectura trae la caja de cada casilla, `caja_casilla`; si no, por el texto)
    y el título de su grupo (`grupo`): un error en una no desplaza las etiquetas de las demás.

    Una línea con casillas vistas (escritas o dudosas, `antes_de_casillas` no None): lo que va desde la primera
    casilla no da campos, ni la etiqueta que las encabeza («Estado civil: Soltero Casado» con las casillas dudosas
    no es un campo); solo un campo con valor que acaba claramente antes de ellas («Fecha: 3 de mayo    [ ] Urgente»).
    Sin casillas vistas (y siempre con formularios apagados), como siempre; si la línea es una etiqueta unida con su
    valor (`valor_unido`, solo con formularios), el valor del campo sale sin el ruido de sus extremos
    (`sin_ruido_en_los_bordes`) y el texto de la línea queda intacto («Observaciones: —» da el campo sin valor).
    Un campo exige forma de etiqueta (`_forma_de_etiqueta`) y no sale de un párrafo de prosa (`_parrafos_de_prosa`),
    salvo una etiqueta unida con su valor (`valor_unido`: ya tiene su prueba geométrica); ni de una lectura aparte de
    recuadros conservada sin su línea (`sin_su_linea`). Ante la duda, la línea queda solo como texto (se pierde el
    campo, nunca el texto). Campos reales que se pierden así: etiqueta en minúscula inicial, de más de
    `ETIQUETA_PALABRAS_MAX` palabras, con una viñeta o una letra delante («- Nombre:», «a) Nombre:») y los de un
    párrafo del OCR con pocos campos entre muchas líneas sin forma. Por eso las cifras de campos medidas antes de
    esta regla (medidor anterior a 1.18.0) no son comparables con las de después."""
    prosa = _parrafos_de_prosa(lineas)
    out, campos = [], []
    for x in lineas:
        texto, estados = normalizar_casillas(x.texto)
        if estados:
            x = dataclasses.replace(x, texto=texto)
        # Una línea solo de casillas dibujadas no tiene lectura de Tesseract (0 palabras): sin confianza.
        conf = round(x.confianza, 4) if getattr(x, "palabras", 1) else None
        base = {"pagina": pagina, "caja": dataclasses.asdict(x.caja), "confianza": conf,
                "procedencia": getattr(x, "lectura", None) or "ocr"}
        antes = getattr(x, "antes_de_casillas", None)
        if antes is not None:
            campos += [{"tipo": "campo", "etiqueta": etiqueta, "valor": valor, **base}
                       for etiqueta, valor in campos_de_linea(antes) if valor is not None]
        if estados:
            grupo, propias = _etiquetas_de_casillas(texto, len(estados))
            pos = tuple(getattr(x, "casillas_pos", ()) or ())
            por_posicion = len(pos) == len(estados)        # si no cuadra, la regla del texto (sin posiciones)
            for k, e in enumerate(estados):
                c = {"tipo": "casilla", "marcada": e, "etiqueta": pos[k][0] if por_posicion else propias[k],
                     "grupo": grupo, **base}
                if por_posicion:
                    c["caja_casilla"] = dict(zip(("x", "y", "w", "h"), pos[k][1:5]))
                campos.append(c)
        elif antes is None and not getattr(x, "sin_su_linea", False) and (
                getattr(x, "valor_unido", False) or getattr(x, "parrafo", None) not in prosa):
            unida = getattr(x, "valor_unido", False)
            for etiqueta, valor in campos_de_linea(texto):
                if unida and valor is not None:          # el valor unido, sin el ruido de sus extremos
                    valor = sin_ruido_en_los_bordes(valor) or None
                campos.append({"tipo": "campo", "etiqueta": etiqueta, "valor": valor, **base})
        out.append(x)
    return out, campos[:CAMPOS_MAX_POR_PAGINA]
