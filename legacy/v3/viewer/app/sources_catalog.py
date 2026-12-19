"""Catalogo de fuentes ingeribles: lo que el operador ELIGE, por su nombre.

EL PROBLEMA QUE RESUELVE
------------------------
`USABLE` en el Slice 2 significa CERO CONOCIMIENTO INTERNO: sin `plan_id`, sin
`workspace`, sin `partida_id`, sin rutas del servidor y sin mandos de backend.
Si el operador tiene que saber algo de eso para completar el paso, el paso no
esta hecho.

La CLI de ingesta exige hoy, como minimo, una ruta de fichero y un `--perfil`.
Ninguna de las dos cosas puede aparecer en una pantalla de operador. Este
modulo es la traduccion:

    lo que ve el operador          lo que el servidor resuelve solo
    ---------------------------    --------------------------------
    "Nota de la Cofradia de        fichero de la fuente
     Ambar" (Markdown, 2 KB)       perfil del workspace
                                   catalogo de entidades
                                   workspace

EL IDENTIFICADOR NO ES UNA RUTA
-------------------------------
El formulario viaja con un `handle`: un slug estable derivado del nombre del
fichero, NO la ruta. Dos razones, y la segunda es la importante:

  1. una ruta en un formulario es una ruta en el HTML, y este repo es publico;
  2. una ruta en un formulario es una ruta que el CLIENTE elige. Aceptarla
     seria dejar que el navegador nombre cualquier fichero del servidor.

La resolucion va siempre en el sentido seguro: se ENUMERA el directorio y se
busca el handle entre los que el servidor mismo genero. Un handle que no salga
de esa enumeracion no existe, y con el no se resuelve ninguna ruta —ni siquiera
para comprobarla—. Por construccion no hay nada que recorrer hacia arriba: no
se concatena nunca la entrada del cliente con un directorio.

DE DONDE SALE EL DIRECTORIO
---------------------------
`S9K_INGEST_SOURCES_DIR`, y si no esta, `examples/ingesta-v3` del repositorio,
que es el material de prueba que el Corte 1 usa. El operador no lo escribe ni
lo ve.

EL UNICO AMBITO QUE NO SALE DE UNA RUTA CLASIFICADA: `AMBITO_PLANO`
-------------------------------------------------------------------
Se nombra aqui, arriba y con todas las letras, porque es EL sitio del arbol
donde alguien podria apoyarse manana sin entender por que es seguro.

En modo boveda todo ambito lo produce `vault_scope.clasificar` a partir de la
ruta. En el catalogo PLANO heredado no hay arbol del que derivar nada, asi que
la fuente se construye con `AMBITO_PLANO`. NO es «el ambito por defecto» ni una
puerta trasera del invariante, y estas son las tres razones, comprobables:

  1. es lo mas RESTRICTIVO —`visibility="secret"`, el mismo defecto fail-closed
     que aplica el estampador—, asi que no puede sobreexponer nada;
  2. lleva `regla="catalogo-plano-sin-boveda"`, que se PINTA en la pantalla:
     no se disfraza de ruta clasificada, se ve que no lo es;
  3. no trae `workspace`, y el alta lo vuelve a EXIGIR
     (`SOURCE_WORKSPACE_UNDECLARED` si el perfil no lo declara), asi que
     tampoco inventa ambito.

Lo que NO debe hacerse con el: usarlo para «rellenar» un ambito en modo boveda.
Si una ruta no se sabe clasificar, la respuesta es un rechazo con su motivo, no
este objeto.
"""
from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app import config

try:  # modo normal: el visor importa esto como parte del paquete `app`
    from . import boveda_juegos, vault_mount
    from .vault_scope import CARPETA_PLANTILLA, Ambito, NoIngerible, clasificar
except ImportError:  # pragma: no cover - cargado POR RUTA, sin paquete padre
    # COSTURA REAL, no defensa hipotetica. El preflight del ensayo RC
    # (`deploy/scripts/preflight_ensayo_rc.py`) carga ESTE fichero con
    # `spec_from_file_location`, sin paquete padre, para comprobar que el
    # catalogo del producto ve fuentes. Mientras este modulo no tuvo imports
    # relativos eso funciono; al partirlo en tres, los imports dejaron de
    # resolver y el preflight paso a decir PENDIENTE —«no se pudo cargar el
    # catalogo»— en vez de medir. Las dos piezas estaban verdes por separado.
    #
    # Se resuelven los hermanos por RUTA, desde el directorio de este fichero,
    # que es la unica referencia fiable cuando no hay paquete. No se toca
    # `sys.path`: eso alteraria la resolucion de imports del proceso que nos
    # carga, que no es nuestro.
    import importlib.util as _importlib_util

    def _hermano(_nombre: str):
        _ruta = Path(__file__).resolve().parent / f"{_nombre}.py"
        _spec = _importlib_util.spec_from_file_location(
            f"_s9k_sources_catalog_{_nombre}", _ruta)
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError(str(_ruta))
        _modulo = _importlib_util.module_from_spec(_spec)
        # Registrado ANTES de ejecutar: los `@dataclass` del modulo cargado
        # resuelven sus anotaciones por `sys.modules[__module__]`.
        sys.modules[_spec.name] = _modulo
        _spec.loader.exec_module(_modulo)
        return _modulo

    vault_mount = _hermano("vault_mount")
    boveda_juegos = _hermano("boveda_juegos")
    _vault_scope = _hermano("vault_scope")
    Ambito = _vault_scope.Ambito
    NoIngerible = _vault_scope.NoIngerible
    clasificar = _vault_scope.clasificar
    CARPETA_PLANTILLA = _vault_scope.CARPETA_PLANTILLA

__all__ = [
    "FuenteDisponible",
    "CatalogoNoDisponible",
    "directorio_de_fuentes",
    "raiz_de_bovedas",
    "modo_boveda",
    "listar_fuentes",
    "listar_fuentes_boveda",
    "rechazos_de_boveda",
    "partidas_descubiertas_en_boveda",
    "resolver",
    "EXTENSIONES_SOPORTADAS",
    "NOMBRE_PERFIL",
    "NOMBRE_CATALOGO",
    "AMBITO_PLANO",
    "MOTIVO_AUXILIAR",
    "ENV_RAIZ_BOVEDAS",
    "ENV_DIRECTORIO_DE_FUENTES",
    "ubicacion_declarada",
    "ENV_EXIGIR_MONTAJE",
    "NOMBRE_MANIFIESTO_PARTIDA",
]

#: Extensiones que el nucleo de ingesta declara saber leer
#: (`knowledge_v3.pipeline.ingest_cli.KIND_BY_EXTENSION`). Se listan aqui en vez
#: de importarse porque el visor no debe depender de data-engine para PINTAR una
#: lista: si el motor no esta, el panel sigue sabiendo decir que hay.
EXTENSIONES_SOPORTADAS = {
    ".md": "Markdown",
    ".markdown": "Markdown",
    ".txt": "Texto",
    ".text": "Texto",
    ".note": "Nota",
    # PDF (P2, F-3). Se OFRECE igual que el texto, con su ambito. Las paginas
    # escaneadas se leen con el OCR local (Tesseract); si ni el OCR lee nada,
    # la ingesta termina con `PDF_SIN_TEXTO_EXTRAIBLE` y la pantalla lo explica.
    ".pdf": "PDF",
    # F-1. Imagenes con texto impreso: las lee el OCR LOCAL. Mismo ambito y
    # misma politica que cualquier fuente (N-1: las de carpetas privadas nunca
    # van a un proveedor externo). Sin texto: `IMAGEN_SIN_TEXTO`.
    ".png": "Imagen",
    ".jpg": "Imagen",
    ".jpeg": "Imagen",
    ".webp": "Imagen",
    ".tif": "Imagen",
    ".tiff": "Imagen",
    # F-5 / C. El SVG ahora entra con su contexto (nombre, carpeta y los
    # `<title>`/`<desc>`/`<text>` que el propio SVG declara) y la corrida
    # declara la carencia de vision que corresponda (`VISION_NO_CONFIGURADA`,
    # `VISION_FORMATO_NO_ADMITIDO`...). No se pueden mandar sus pixeles a un
    # modelo de vision: el dibujo en si no se interpreta.
    ".svg": "Dibujo (SVG)",
}

#: Ficheros de configuracion del workspace: acompanan a las fuentes, pero NO son
#: fuentes. Ofrecerlos en el desplegable seria ofrecer al operador que ingiera
#: la ontologia del propio workspace.
NOMBRE_PERFIL = "perfil-operador.json"
NOMBRE_CATALOGO = "catalogo-workspace.json"
#: CORTE 6B-1. El manifiesto de una partida vive junto a la carpeta que
#: origina su `partida_id` (`<juego>/partidas/<p>/manifiesto-partida.json`) y
#: declara, como mucho, `metadata.label`: el nombre humano de esa partida para
#: presentacion. Es la MISMA exencion de lista blanca que ya tiene
#: `perfil-operador.json`: un auxiliar de configuracion, no una fuente
#: ingerible, y no crea una segunda autoridad (`partida_access` no gana una
#: columna, y no hay tabla `partidas`).
NOMBRE_MANIFIESTO_PARTIDA = "manifiesto-partida.json"
_NO_SON_FUENTES = {NOMBRE_PERFIL, NOMBRE_CATALOGO, NOMBRE_MANIFIESTO_PARTIDA, "README.md"}

#: CORTE 6B-2. `vault_writer.py` deja caer, DENTRO de una carpeta de juego,
#: canarios de su sonda de destino seguro y temporales de su escritura
#: atómica — ambos con este prefijo. Son ruido transitorio de infraestructura,
#: no material del operador: si una sonda se interrumpe a mitad (proceso
#: matado, disco lleno) y deja un residuo, ese residuo NO debe colarse en el
#: catálogo de ingesta ni como fuente ni como rechazo. Se descarta en
#: silencio, a diferencia de `_NO_SON_FUENTES` (que sí se declara): esto no es
#: configuración del workspace, es basura de un escritor que falló.
PREFIJO_EFIMERO_ESCRITOR = ".s9k-probe-"
#: H-06/H-08 ronda 2 (H-2): respaldo de una escritura EN EL SITIO de un perfil de
#: otro dueño (``.<nombre>.s9k-respaldo``). Existe solo durante la escritura o tras un
#: SIGKILL (la siguiente escritura lo restaura y lo borra): mismo trato que un efímero.
SUFIJO_RESPALDO_ESCRITOR = ".s9k-respaldo"
#: P3 (A12/A47): copia de la VERSION ANTERIOR del perfil o del catalogo de un
#: juego que la web acaba de reescribir (``.<nombre>.s9k-anterior``, una sola,
#: la ultima). Es del escritor (`vault_writer.escribir_documento_de_juego`), no
#: material del operador: mismo trato que un efimero, ni fuente ni rechazo.
SUFIJO_COPIA_ANTERIOR_ESCRITOR = ".s9k-anterior"
#: Y la copia de lo que habia ANTES de la primera escritura web
#: (``.<nombre>.s9k-original``): el original del operador. Mismo trato.
SUFIJO_COPIA_ORIGINAL_ESCRITOR = ".s9k-original"

#: Motivo con el que se DECLARA un fichero auxiliar (perfil, catalogo, README)
#: encontrado durante el recorrido de una boveda. Existe para que no haya
#: ninguna salida muda: ver el comentario en `listar_fuentes_boveda`.
MOTIVO_AUXILIAR = "AUXILIAR_NO_ES_FUENTE"

#: N-4 (M-1): la carpeta declara un juego que tambien declara otra carpeta.
#: Ninguna de las dos aporta fuentes hasta que quede una sola.
MOTIVO_JUEGO_REPETIDO = "JUEGO_REPETIDO"

#: N-4 (M-1): carpeta de primer nivel que NO es de juego (`_copia/`, oculta o
#: enlace simbolico; `boveda_juegos.es_carpeta_de_juego`). No aporta fuentes
#: aunque traiga un perfil, y se dice una vez por carpeta.
MOTIVO_NO_ES_JUEGO = "CARPETA_QUE_NO_ES_DE_JUEGO"


class CatalogoNoDisponible(RuntimeError):
    """El directorio de fuentes no existe o no se puede leer.

    Ausencia declarada, NO lista vacia: "no hay fuentes" y "no se puede mirar"
    son dos afirmaciones distintas sobre produccion, y la segunda no se pinta
    como la primera (misma doctrina que `AUSENCIA != CERO` en el panel B).
    """


#: El ambito de una fuente del catalogo PLANO heredado (un unico directorio sin
#: estructura de boveda: el material de ejemplo del repositorio). No hay arbol
#: del que derivar nada, asi que se declara lo mas restrictivo —`secret`, el
#: mismo defecto fail-closed que el estampador— y se dice POR QUE REGLA se
#: obtuvo. No es una ruta clasificada: es la ausencia de boveda, nombrada.
AMBITO_PLANO = Ambito(
    carpeta_juego="",
    partida_id=None,
    visibility="secret",
    regla="catalogo-plano-sin-boveda",
)

#: Raiz del arbol de bovedas (el MONTAJE rclone). Su presencia es lo que
#: enciende el modo boveda: descubrimiento jerarquico + clasificacion.
ENV_RAIZ_BOVEDAS = "S9K_VAULT_ROOT"
#: Interruptor EXPLICITO para no exigir montaje activo (suites, y despliegues
#: donde la raiz es un directorio local). El defecto es exigirlo.
ENV_EXIGIR_MONTAJE = "S9K_VAULT_REQUIRE_MOUNT"


@dataclass(frozen=True)
class FuenteDisponible:
    """Una fuente elegible, tal y como se le ofrece al operador.

    `ruta` NO se serializa a la pantalla: existe para que el servidor resuelva.
    Lo que viaja al navegador son `handle`, `titulo`, `formato`, `tamano` y el
    AMBITO —que si se pinta, y a proposito: es lo que el operador necesita para
    ver que va a ingerir algo marcado `secret` de la partida que cree—.

    EL INVARIANTE, HECHO IMPOSIBLE DE SEPARAR
    -----------------------------------------
    `ambito` es un campo OBLIGATORIO y SIN DEFECTO. No es una convencion ni una
    comprobacion que alguien pueda olvidarse de llamar: es la firma del
    constructor. Ninguna rama de este modulo —ni de ningun otro— puede producir
    una fuente sin ambito, porque `FuenteDisponible(...)` sin `ambito` es un
    `TypeError` antes de que exista el objeto.

    Es exactamente la garantia que pide el encargo: hacer el catalogo recursivo
    sin activar la clasificacion no da un resultado peor, no da NINGUN
    resultado.
    """

    handle: str
    titulo: str
    formato: str
    tamano_bytes: int
    ruta: Path
    ambito: Ambito
    #: `None` = carpeta de juego SIN perfil (`docs/89`: un juego es su
    #: carpeta); el worker usa entonces el perfil neutro por defecto.
    perfil: Optional[Path]
    catalogo: Optional[Path] = None

    def para_pantalla(self) -> dict:
        """La fuente SIN nada del servidor dentro. Es lo unico que se pinta."""
        return {
            "handle": self.handle,
            "titulo": self.titulo,
            "formato": self.formato,
            "tamano_bytes": self.tamano_bytes,
            # EL AMBITO SE VE. Una garantia que no se pinta no la puede
            # comprobar quien opera: `workspace`, `partida_id` y `visibility`
            # inicial viajan a la pantalla. No son datos internos del servidor
            # —no hay rutas aqui—, son lo que el operador esta autorizando.
            "ambito": self.ambito.para_pantalla(),
        }


def _slug(nombre: str) -> str:
    """Handle estable y opaco derivado del NOMBRE del fichero, sin la ruta."""
    base = unicodedata.normalize("NFKD", Path(nombre).stem)
    base = base.encode("ascii", "ignore").decode("ascii").lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    return base or "fuente"


def _titulo(nombre: str) -> str:
    """Nombre humano: el del fichero, sin extension y con espacios."""
    base = Path(nombre).stem.replace("_", " ").replace("-", " ").strip()
    return base[:1].upper() + base[1:] if base else nombre


def _valor_gobernado(env: Optional[dict], clave: str) -> Optional[str]:
    """Valor EFECTIVO de ``clave`` para esta familia S9K_* del catalogo.

    Cuando el llamador no pasa un ``env`` explicito (el caso real: un proceso
    en marcha), la autoridad es `config.effective_env_value` — la MISMA que
    ya usan `S9K_PANEL_*`/`S9K_AUTH_ENABLED` — con su precedencia
    entorno > `.env` > nada. Un ``env`` explicito (un dict, tipicamente de
    test) se respeta tal cual: es la suite fijando el entorno que quiere
    ejercitar, no una lectura real de proceso, y NO debe ademas leer `.env`
    del disco.
    """
    if env is not None:
        return env.get(clave)
    return config.effective_env_value(clave)


def directorio_de_fuentes(env: Optional[dict] = None) -> Path:
    """Directorio de donde salen las fuentes elegibles."""
    crudo = _valor_gobernado(env, "S9K_INGEST_SOURCES_DIR")
    if crudo:
        return Path(crudo)
    # `viewer/app/sources_catalog.py` -> raiz del repositorio.
    return Path(__file__).resolve().parents[2] / "examples" / "ingesta-v3"


#: Variable con la que el operador declara donde estan las fuentes cuando no
#: hay arbol de bovedas.
ENV_DIRECTORIO_DE_FUENTES = "S9K_INGEST_SOURCES_DIR"

#: P2-1. Tamano maximo de una fuente que se OFRECE, en MB. Es la MISMA variable
#: y el MISMO defecto que vuelve a comprobar el worker antes de la corrida
#: (`jobs/handlers/ingest_v3.py`, `DEFECTO_MAX_FICHERO_MB`); una prueba compara
#: los dos defectos. 256 MB: un PDF de ese tamano casi siempre es imagen, y su
#: texto cabe con holgura en el presupuesto de memoria del worker
#: (`S9K_INGEST_MAX_MEMORY_MB`, 1024 MB por defecto). Un valor invalido usa el
#: defecto: el tope no se apaga. Subirlo obliga a revisar la cuenta de memoria
#: del worker (`jobs/limites.py`, `MemoryHigh`/`MemoryMax` de su unidad): la
#: cache de paginas del fichero cuenta en el cgroup del servicio.
ENV_MAX_FICHERO_MB = "S9K_INGEST_MAX_FILE_MB"
DEFECTO_MAX_FICHERO_MB = 256
MOTIVO_DEMASIADO_GRANDE = "FUENTE_DEMASIADO_GRANDE"


def max_fichero_mb(env: Optional[dict] = None) -> int:
    """El tope efectivo, en MB. Ausente, vacio, no entero o <= 0 -> el defecto."""
    crudo = _valor_gobernado(env, ENV_MAX_FICHERO_MB)
    try:
        valor = int(str(crudo).strip()) if crudo is not None else 0
    except ValueError:
        valor = 0
    return valor if valor > 0 else DEFECTO_MAX_FICHERO_MB


def ubicacion_declarada(env: Optional[dict] = None) -> bool:
    """¿Ha DECLARADO el operador donde esta la boveda de este despliegue?

    EL MATERIAL DE EJEMPLO DEL REPOSITORIO NO ES UNA DECLARACION
    ------------------------------------------------------------
    `directorio_de_fuentes()` cae en `examples/ingesta-v3/` cuando no se
    declara nada, y ese directorio trae un `perfil-operador.json`. Sin este
    predicado, el workspace de un fichero de EJEMPLO gobierna un despliegue.

    Este predicado es la UNICA definicion de «hay boveda declarada», y lo
    consultan LOS DOS LADOS del camino:

      - la autoridad de workspace (`authz/autoridad_workspace.py`), para no
        dejar que el perfil del ejemplo mande en los permisos;
      - el catalogo de fuentes (`listar_fuentes`), para no derivar de el el
        ambito de una ingesta.

    Tenerlo en un solo lado fue exactamente el defecto: authz respetaba la
    regla y la ingesta segui­a derivando del ejemplo, con lo que la DOBLE
    AUTORIDAD volvia intacta y ademas muda. Medido con la configuracion de
    fabrica: authz `leyenda`, ambito de la fuente `ws-cofradia`.

    Es coherente con lo que el preflight ya exige por su cuenta:
    `S9K_INGEST_SOURCES_DIR` sin declarar es ROJO porque «el catalogo caeria en
    los ejemplos del repositorio».
    """
    for clave in (ENV_RAIZ_BOVEDAS, ENV_DIRECTORIO_DE_FUENTES):
        valor = _valor_gobernado(env, clave)
        if isinstance(valor, str) and valor.strip():
            return True
    return False


def raiz_de_bovedas(env: Optional[dict] = None) -> Optional[Path]:
    """Raiz del arbol de bovedas, si este despliegue tiene una."""
    crudo = _valor_gobernado(env, ENV_RAIZ_BOVEDAS)
    return Path(crudo) if crudo else None


def modo_boveda(env: Optional[dict] = None) -> bool:
    """`True` si hay arbol de bovedas: descubrimiento jerarquico."""
    return raiz_de_bovedas(env) is not None


def _exigir_montaje(env: Optional[dict] = None) -> bool:
    valor = _valor_gobernado(env, ENV_EXIGIR_MONTAJE)
    crudo = str(valor if valor is not None else "1").strip().lower()
    return crudo not in {"0", "false", "no", ""}


def _workspace_declarado(perfil: Path) -> str:
    """El workspace que el PERFIL declara (boveda plana). No se infiere nunca.

    Si `l5r/` corresponde al workspace `leyenda` es una DECLARACION del
    operador en el perfil, no algo que el codigo deduzca. En el ARBOL de
    bovedas, una carpeta de juego SIN perfil es el juego de su nombre
    (`docs/89` §2, `boveda_juegos.workspace_de_carpeta`); con perfil, manda el
    perfil. No hay ninguna tabla global carpeta -> workspace.

    Se reutiliza el mecanismo que YA existe (el alta lee `workspace` de un
    perfil JSON), no se inventa otro.
    """
    return workspace_de_perfil(json.loads(perfil.read_text(encoding="utf-8")))


def workspace_de_perfil(datos: object) -> str:
    """La MISMA regla que `_workspace_declarado`, ya leido el JSON.

    Existe para que quien tenga el perfil en memoria (el resolvedor de
    etiquetas memoiza sus lecturas por peticion) no vuelva a escribir por su
    cuenta "donde declara el perfil su workspace": eso seria una segunda
    autoridad sobre la misma pregunta, aunque hoy coincidiera.
    """
    if not isinstance(datos, dict):
        raise ValueError("el perfil de la boveda no es un objeto JSON")
    ws = datos.get("workspace")
    if not isinstance(ws, str) or not ws.strip():
        raise ValueError("el perfil de la boveda no declara `workspace`")
    return ws.strip()


def _perfiles_por_juego(raiz: Path, carpetas: list[str]) -> tuple[dict, list[dict]]:
    """Perfil (y catalogo) de cada carpeta de juego, mas los rechazos.

    `carpetas` son las carpetas de juego que decidio `boveda_juegos` (quien
    llama no decide por su cuenta).

    UN JUEGO ES SU CARPETA (`docs/89` §2-§3): sin perfil, el workspace es el
    nombre de la carpeta y la fuente viaja SIN perfil (`perfil=None`; el worker
    usa el perfil neutro por defecto). Con perfil, manda el perfil. Lo decide
    `boveda_juegos.workspace_de_carpeta`, la misma regla que la autoridad, la
    pantalla de juegos y el worker. Una carpeta con un perfil que no declara
    juego, o sin perfil y con un nombre que no es identificador, no aporta
    ninguna fuente: FALLA CERRADO.
    """
    perfiles: dict[str, dict] = {}
    rechazos: list[dict] = []
    for carpeta in carpetas:
        perfil = raiz / carpeta / NOMBRE_PERFIL
        catalogo = raiz / carpeta / NOMBRE_CATALOGO
        con_perfil = boveda_juegos.tiene_perfil(raiz / carpeta)
        try:
            ws = boveda_juegos.workspace_de_carpeta(raiz / carpeta)
        except (OSError, ValueError) as exc:
            rechazos.append({
                "motivo": "PERFIL_DE_BOVEDA_INVALIDO",
                "ruta": carpeta,
                "detalle": (
                    "el perfil de esta boveda no declara a que juego "
                    "corresponde la carpeta (%s): un perfil roto no se "
                    "sustituye por el nombre de la carpeta. Corrige el perfil "
                    "o retiralo; sin esa declaracion no se ingiere nada de "
                    "esta boveda" % type(exc).__name__
                ) if con_perfil else (
                    "la carpeta no tiene perfil y su nombre no es un "
                    "identificador de juego valido (letras, cifras, «.», «_» "
                    "o «-», hasta 64, empezando por letra o cifra). Renombrala "
                    "o anade un perfil; no se ingiere nada de ella"
                ),
            })
            continue
        perfiles[carpeta] = {
            "workspace": ws,
            "perfil": perfil if con_perfil else None,
            "catalogo": catalogo if catalogo.is_file() else None,
        }

    # N-4 (M-1): DOS CARPETAS QUE DECLARAN EL MISMO JUEGO. Ninguna de las dos
    # aporta fuentes hasta que quede una sola: elegir una seria inventar cual
    # es «la buena», y mezclar las dos seria juntar en un juego material que el
    # operador tiene separado. La regla de que es un juego repetido NO se
    # escribe aqui: es `boveda_juegos.repetidos`, la MISMA que usan la
    # autoridad de workspace, la pantalla de juegos y el worker.
    for ws, carpetas_del_juego in boveda_juegos.repetidos(raiz).items():
        for carpeta in carpetas_del_juego:
            perfiles.pop(carpeta, None)
            rechazos.append({
                "motivo": MOTIVO_JUEGO_REPETIDO,
                "ruta": carpeta,
                "detalle": (
                    "otra carpeta de la boveda (%s) declara el mismo juego. "
                    "No se ingiere nada de ninguna de las dos hasta que quede "
                    "una sola por juego"
                    % ", ".join(c for c in sorted(carpetas_del_juego) if c != carpeta)
                ),
            })
    return perfiles, rechazos


def listar_fuentes_boveda(
    env: Optional[dict] = None,
) -> tuple[list[FuenteDisponible], list[dict]]:
    """DESCUBRIMIENTO JERARQUICO con clasificacion, indivisibles.

    Devuelve `(fuentes, rechazos)`. Todo FICHERO recorrido acaba en uno de los
    dos sitios: o es una fuente CON ambito, o es un rechazo CON motivo. No hay
    tercera salida, y en particular no existe la que habia antes —descartado en
    silencio, sin warning y con `stderr` vacio—.

    El alcance de esa afirmacion, acotado a proposito para que no prometa de
    mas: se refiere a los FICHEROS que el recorrido visita. Un DIRECTORIO no
    genera entrada por si mismo —lo hacen los ficheros que contiene—, y un
    directorio vacio no produce ni fuente ni rechazo porque no hay nada que
    ingerir en el.

    Los auxiliares (`_NO_SON_FUENTES`) tampoco son una excepcion: se declaran
    con `MOTIVO_AUXILIAR`. Lo fueron hasta que un revisor encontro que un
    `README.md` anidado salia en silencio.

    El orden es el que impone la frontera: primero se VERIFICA el montaje
    (`vault_mount.inspeccionar`), y solo despues se enumera. Un mountpoint sin
    montaje activo parece un directorio vacio; aqui levanta.
    """
    raiz = raiz_de_bovedas(env)
    if raiz is None:  # pragma: no cover - lo decide `listar_fuentes`
        raise CatalogoNoDisponible("no hay raiz de bovedas configurada")

    montaje = vault_mount.inspeccionar(raiz, exigir_montaje=_exigir_montaje(env))
    if not montaje.utilizable:
        # AUSENCIA DECLARADA. `MONTAJE_AUSENTE` no se degrada a lista vacia:
        # es el caso por el que existe todo este modulo.
        raise CatalogoNoDisponible(f"{montaje.estado.value}: {montaje.detalle}")

    # M-1 / N-4: QUE CARPETA ES UN JUEGO lo decide `boveda_juegos`, la regla
    # unica (`docs/v3/66`, N-4). Una carpeta `_copia/`, una oculta o un enlace
    # simbolico NO es un juego aunque traiga un perfil que declare uno: no
    # aporta fuentes, y se dice con su motivo en vez de saltarla en silencio.
    carpetas = [c.name for c in boveda_juegos.carpetas_de_juego(raiz)]
    perfiles, rechazos = _perfiles_por_juego(raiz, carpetas)
    no_son_juego = {
        n for n in boveda_juegos.carpetas_que_no_son_de_juego(raiz)
        if n != CARPETA_PLANTILLA
    }
    for nombre in sorted(no_son_juego):
        rechazos.append({
            "motivo": MOTIVO_NO_ES_JUEGO,
            "ruta": nombre,
            "detalle": (
                "no es una carpeta de juego (empieza por «_» o por «.», o es "
                "un enlace simbolico): no se ingiere nada de ella, aunque "
                "traiga un perfil que declare un juego"
            ),
        })

    fuentes: list[FuenteDisponible] = []
    vistos: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(raiz):
        dirnames.sort()
        if Path(dirpath) == raiz:
            # Solo se entra en las carpetas de juego: lo demas no se ofrece en
            # ningun juego. `_plantilla/` si se recorre, para que cada fichero
            # salga con su rechazo de siempre (`RUTA_RESERVADA`).
            dirnames[:] = [d for d in dirnames
                           if d in carpetas or d == CARPETA_PLANTILLA]
        for nombre in sorted(filenames):
            if (nombre.startswith(PREFIJO_EFIMERO_ESCRITOR) or nombre.endswith(SUFIJO_RESPALDO_ESCRITOR)
                    or nombre.endswith((SUFIJO_COPIA_ANTERIOR_ESCRITOR,
                                        SUFIJO_COPIA_ORIGINAL_ESCRITOR))):
                # Residuo del escritor (canario de sonda o temporal de
                # escritura atómica): ni fuente ni rechazo, se ignora.
                continue
            absoluta = Path(dirpath) / nombre
            relativa = absoluta.relative_to(raiz).as_posix()
            if nombre in _NO_SON_FUENTES:
                # AUXILIAR, PERO DECLARADO. Antes esto era un `continue` mudo, y
                # era la TERCERA SALIDA que el docstring negaba: un `README.md`
                # con contenido real dentro de `compartido/lore/` se iba sin ser
                # fuente ni rechazo, en silencio, a cualquier profundidad. Es el
                # defecto de este corte en forma residual —no puede producir un
                # ambito erroneo ni sobreexponer, porque excluye; pero descartar
                # sin avisar es exactamente lo que se vino a corregir—.
                #
                # Ahora se emite un rechazo. Cuesta una linea en la pantalla y
                # convierte un silencio en un hecho visible: el operador ve que
                # su `README.md` no se ingiere, en vez de preguntarse por que no
                # aparece.
                rechazos.append({
                    "motivo": MOTIVO_AUXILIAR,
                    "ruta": relativa,
                    "detalle": (
                        "acompana a las fuentes pero NO es una fuente: es "
                        "material auxiliar del workspace. No se ingiere, y se "
                        "dice para que no desaparezca sin explicacion"
                    ),
                })
                continue

            # CLASIFICAR ES EL PASO 1, NO UN FILTRO POSTERIOR. Se hace antes de
            # mirar la extension o el tamano: una ruta que no se sabe clasificar
            # no llega siquiera a evaluarse como candidata.
            try:
                ambito = clasificar(relativa)
            except NoIngerible as exc:
                rechazos.append(exc.para_pantalla())
                continue

            declarado = perfiles.get(ambito.carpeta_juego)
            if declarado is None:
                # Su carpeta de juego ya fue rechazada por perfil invalido: la
                # boveda entera esta rechazada y no se repite fila por fila.
                continue
            ambito = ambito.con_workspace(declarado["workspace"])

            formato = EXTENSIONES_SOPORTADAS.get(absoluta.suffix.lower())
            if formato is None:
                rechazos.append({
                    "motivo": "FORMATO_NO_SOPORTADO",
                    "ruta": relativa,
                    "detalle": (
                        "la extension `%s` no esta entre las que el nucleo "
                        "declara saber leer"
                        % (absoluta.suffix.lower() or "(ninguna)")
                    ),
                })
                continue
            try:
                tamano = absoluta.stat().st_size
            except OSError as exc:
                rechazos.append({
                    "motivo": "FUENTE_ILEGIBLE",
                    "ruta": relativa,
                    "detalle": f"no se pudo medir la fuente: {type(exc).__name__}",
                })
                continue

            tope = max_fichero_mb(env)
            if tamano > tope * 1024 * 1024:
                # P2-1. Un libro que no cabe en el presupuesto de memoria del
                # worker no se ofrece: se DECLARA, con su tamano y el tope.
                rechazos.append({
                    "motivo": MOTIVO_DEMASIADO_GRANDE,
                    "ruta": relativa,
                    "detalle": (
                        "pesa %d MB y el maximo para una ingesta es %d MB "
                        "(%s): dividela en partes o pide que se amplie el limite"
                        % (tamano // (1024 * 1024), tope, ENV_MAX_FICHERO_MB)
                    ),
                })
                continue

            handle = _slug(nombre)
            if handle in vistos:
                vistos[handle] += 1
                handle = f"{handle}-{vistos[handle]}"
            else:
                vistos[handle] = 1

            fuentes.append(FuenteDisponible(
                handle=handle,
                titulo=_titulo(nombre),
                formato=formato,
                tamano_bytes=tamano,
                ruta=absoluta,
                ambito=ambito,
                perfil=declarado["perfil"],
                catalogo=declarado["catalogo"],
            ))

    return (sorted(fuentes, key=lambda f: (f.ambito.workspace or "", f.titulo)),
            sorted(rechazos, key=lambda r: r["ruta"]))


def rechazos_de_boveda(env: Optional[dict] = None) -> list[dict]:
    """Solo los rechazos. Para pintarlos: lo que NO entra tiene que verse."""
    if not modo_boveda(env):
        return []
    return listar_fuentes_boveda(env)[1]


def partidas_descubiertas_en_boveda(
    workspace: Optional[str], env: Optional[dict] = None,
) -> list[str]:
    """`partida_id` que la BOVEDA REAL conoce para `workspace`, sin depender
    de ninguna concesion previa (Corte 6A).

    Esta es la ENUMERACION AUTORIZADA del punto 1 del corte: sale del arbol
    real (`listar_fuentes_boveda` -> `vault_scope.clasificar`), no de
    `partida_access`. Antes de este corte, la unica lista que el admin veia
    (`partidas_conocidas` en `routers/admin.py`) era un eco de lo que YA se
    habia concedido: para conceder la primera partida habia que teclearla de
    memoria, y esa misma lista fingia ser un censo. Esta funcion rompe esa
    circularidad: enumera lo que EXISTE en la boveda, no lo que YA se
    concedio, asi que el primer grant no depende de ningun grant anterior.

    Sin `workspace` efectivo -> lista vacia, fail-closed (misma doctrina que
    el resto de `authz.existencia`). `CatalogoNoDisponible` (montaje ausente,
    boveda no configurada, etc.) SE PROPAGA: quien llama decide como pintar
    ese estado, igual que hace `_fuentes()` en `chassis_operations.py`; no se
    degrada aqui a lista vacia, que se leeria como "boveda vacia" en vez de
    "boveda no disponible".

    RONDA 2 DE REVISION (H2): `modo_boveda(env) == False` es EXACTAMENTE ese
    caso de "no disponible" -- no hay ningun arbol de bovedas que preguntar,
    NO "hay un arbol y esta vacio de partidas"-- y antes de esta correccion se
    degradaba en silencio a `[]`, contradiciendo el parrafo de arriba: la
    pantalla de fabrica (sin `S9K_VAULT_ROOT`) decia «el arbol no tiene
    material clasificable» cuando la afirmacion correcta es «no hay arbol
    declarado». Se levanta aqui, con la MISMA excepcion que ya usa el resto de
    este modulo para «no disponible», para que ambos estados de verdad
    -bóveda ausente, boveda real pero sin partidas- tengan su propio camino y
    su propio mensaje.
    """
    if not workspace or not isinstance(workspace, str) or not workspace.strip():
        return []
    ws = workspace.strip()
    if not modo_boveda(env):
        # Sin arbol de boveda declarado no hay descubrimiento jerarquico que
        # ofrecer: el catalogo plano no lleva partida (AMBITO_PLANO). Esto NO
        # es "boveda vacia": es "no hay boveda que preguntar".
        raise CatalogoNoDisponible(
            "no hay arbol de bovedas declarado (S9K_VAULT_ROOT): el catalogo "
            "esta en modo plano y el modo plano nunca declara partida"
        )
    fuentes, _rechazos = listar_fuentes_boveda(env)
    vistos: set[str] = set()
    for f in fuentes:
        pid = f.ambito.partida_id
        ws_fuente = f.ambito.workspace
        if pid and ws_fuente == ws:
            vistos.add(pid)
    # UNA PARTIDA ES SU CARPETA (`docs/89` §2-§3), aunque este vacia. Las
    # fuentes solo descubren partidas con material; una recien creada
    # (`<juego>/partidas/<p>/` sin nada dentro) existe igual. La carpeta del
    # juego es la UNICA que lo declara (`boveda_juegos.carpeta_del_juego`): si
    # dos lo declaran (N-4) no se elige ninguna, como en el resto del producto.
    raiz = raiz_de_bovedas(env)
    carpeta = boveda_juegos.carpeta_del_juego(raiz, ws) if raiz is not None else None
    if carpeta is not None:
        vistos.update(boveda_juegos.partidas_de_juego(carpeta))
    return sorted(vistos)


def listar_fuentes(env: Optional[dict] = None) -> list[FuenteDisponible]:
    """Fuentes elegibles, ordenadas por titulo. Levanta si no se puede mirar.

    Con raiz de bovedas configurada delega en `listar_fuentes_boveda`: el modo
    jerarquico. Sin ella conserva el catalogo PLANO heredado, que sigue siendo
    NO recursivo A PROPOSITO —un directorio suelto no tiene esquema del que
    derivar ambito, asi que recorrerlo en profundidad seria justamente la
    recursion sin clasificacion que el invariante prohibe—.

    Un handle repetido (dos ficheros cuyo nombre produce el mismo slug) se
    desambigua con un sufijo numerico: dos entradas con el mismo handle harian
    que la eleccion del operador fuera ambigua y se resolviera "la primera que
    aparezca", que es un resultado que depende del orden del sistema de
    ficheros.
    """
    if modo_boveda(env):
        return listar_fuentes_boveda(env)[0]

    raiz = directorio_de_fuentes(env)
    try:
        if not raiz.is_dir():
            raise CatalogoNoDisponible(f"{raiz}: no es un directorio")
        entradas = sorted(raiz.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        raise CatalogoNoDisponible(f"{raiz}: {exc}") from exc

    perfil_raiz = raiz / NOMBRE_PERFIL
    catalogo_raiz = raiz / NOMBRE_CATALOGO
    catalogo_raiz = catalogo_raiz if catalogo_raiz.is_file() else None

    # EL CATALOGO PLANO TAMBIEN DECLARA SU AMBITO. No porque tenga arbol, sino
    # porque `FuenteDisponible` no admite fuentes sin el: aqui se ve que el
    # invariante no tiene puerta trasera ni siquiera en el camino heredado.
    try:
        if not ubicacion_declarada(env):
            # EL OTRO LADO DE LA MISMA REGLA. Sin ubicacion declarada, el
            # perfil que hay bajo `examples/` es material del repositorio, no
            # una declaracion del operador: no da ambito a nada. El ambito se
            # queda SIN workspace y el alta falla cerrada con su codigo
            # (`SOURCE_WORKSPACE_UNDECLARED`), que es donde el operador ya sabe
            # leerlo. AUSENCIA DECLARADA, no cero.
            raise ValueError("ubicacion de boveda sin declarar")
        ambito_plano = AMBITO_PLANO.con_workspace(_workspace_declarado(perfil_raiz))
    except (OSError, ValueError):
        # Sin perfil legible no hay workspace declarado. Se conserva el ambito
        # sin workspace: el alta lo vuelve a exigir y falla con su codigo, que
        # es donde el operador ya sabe leerlo.
        ambito_plano = AMBITO_PLANO

    fuentes: list[FuenteDisponible] = []
    vistos: dict[str, int] = {}
    for entrada in entradas:
        if not entrada.is_file() or entrada.name in _NO_SON_FUENTES:
            continue
        formato = EXTENSIONES_SOPORTADAS.get(entrada.suffix.lower())
        if formato is None:
            continue
        handle = _slug(entrada.name)
        if handle in vistos:
            vistos[handle] += 1
            handle = f"{handle}-{vistos[handle]}"
        else:
            vistos[handle] = 1
        try:
            tamano = entrada.stat().st_size
        except OSError:
            continue
        fuentes.append(FuenteDisponible(
            handle=handle,
            titulo=_titulo(entrada.name),
            formato=formato,
            tamano_bytes=tamano,
            ruta=entrada,
            ambito=ambito_plano,
            perfil=perfil_raiz,
            catalogo=catalogo_raiz,
        ))
    return sorted(fuentes, key=lambda f: f.titulo)


def resolver(handle: str, env: Optional[dict] = None) -> Optional[FuenteDisponible]:
    """La fuente cuyo handle coincide, o ``None``.

    Se resuelve ENUMERANDO y comparando, nunca componiendo una ruta con lo que
    llego del cliente. Un handle con `../`, una ruta absoluta o un nombre
    inventado simplemente no coincide con nada y sale `None`: no hay ninguna
    rama en la que la cadena del cliente llegue a tocar el sistema de ficheros.
    """
    if not handle:
        return None
    for fuente in listar_fuentes(env):
        if fuente.handle == handle:
            return fuente
    return None


def perfil_y_catalogo(env: Optional[dict] = None) -> tuple[Path, Optional[Path]]:
    """Perfil (obligatorio) y catalogo (opcional) del workspace de las fuentes.

    Los elige el SERVIDOR a partir del directorio, no el operador: son
    exactamente el tipo de dato interno que el Slice 2 prohibe pedirle.
    """
    raiz = directorio_de_fuentes(env)
    perfil = raiz / NOMBRE_PERFIL
    catalogo = raiz / NOMBRE_CATALOGO
    return perfil, (catalogo if catalogo.is_file() else None)
