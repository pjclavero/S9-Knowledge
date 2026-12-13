"""Construcción del ViewerContext a partir de la identidad y el rol.

Mapa rol -> capacidades (slice inicial; ampliable con datos reales de personaje):

  admin     : admin_full (ve todo).
  reviewer  : ve player/reference y sesiones futuras (necesita revisar), PERO
              ni la capa del narrador ni secretos RPG ajenos salvo permiso
              explícito. (Este docstring decía que el reviewer «ve narrator»
              mientras el código se lo denegaba; R-1 lo corrige.)
  viewer    : sólo conocimiento permitido: player + reference; nada de secreto,
              narrator ni futuro; acotado a su party y a lo que su personaje sabe.

  Narrador de la partida activa (R-2): no es un rol global, sino el rol que la
  CONCESIÓN de la partida activa declara (`partida_access.role`). Sobre el rol
  global (viewer o reviewer) añade `can_view_in_partida={narrator, secret}`,
  `can_view_future` y `can_view_reference` (ESP R-2, KV §5-§7): ve el material
  del narrador y los secretos de SU partida, y todas sus sesiones. NO recibe
  `can_view_narrator` ni `can_view_secret`, que abrirían también la capa de
  juego, donde `secret` es la cuarentena de lo no clasificado (`entrada/`):
  la capa de juego del narrador depende de una concesión propia de juego
  (ESPECIFICACIONES §3.4.5), pendiente. NUNCA añade `admin_full`: sigue
  sujeto a workspace y partida, así que no ve otra partida ni otro juego. El
  rol se ata al workspace de la concesión de la que se leyó.
  anonymous : NADA. Ni contenido protegido, ni la capa juego. Sin principal no
              hay autoridad, y la ausencia de partida no concede visibilidad:
              `can_view_lore=False` (LORE-ANÓNIMO-DENEGADO, V3 RC).

AUTORIDAD ÚNICA (P0-AUTH). Este módulo es el ÚNICO productor de
``ViewerContext``. La cadena entera de la dimensión más potente del sistema es:

    principal autenticado -> build_viewer_context() -> admin_full -> consumidores

y no hay ninguna otra. En particular:

  * ``role == "admin"`` es ENTRADA de este constructor, nunca una vía lateral
    evaluada de nuevo aguas abajo. `authz/scope.py` tenía
    ``bool(ctx.admin_full) or ctx.role == "admin"``: una segunda potestad de
    bypass total que sobrevivía aunque el campo desapareciera.
  * ``S9K_AUTH_ENABLED=false`` YA NO concede ``admin_full``. Desactivar la
    autenticación significa que no hay principal, y sin principal no hay
    autoridad: se aplica MÍNIMO PRIVILEGIO (contexto anónimo), no acceso total.
    Un flag de despliegue no puede ser autoridad de facto sobre la dimensión
    que se salta workspace, aislamiento entre partidas, nivel de visibilidad,
    ``known_by`` y el tope de sesión. No se sustituye por un "modo dev": un
    interruptor nuevo sería la misma autoridad lateral con otro nombre.
    Y desde LORE-ANÓNIMO-DENEGADO ese contexto anónimo tampoco recibe la capa
    juego: quedaba una concesión implícita --la ausencia de partida-- que
    entregaba el lore `player` a cualquiera con la autenticación apagada. El
    lore público, si algún día se quiere, será una capacidad EXPLÍCITA con sus
    pruebas, no lo que el sistema hace cuando nadie ha iniciado sesión.
  * los llamadores internos sin usuario (CLI, servicios) NO fabrican el
    contexto a mano: pasan por :func:`build_internal_context`, que es parte de
    este mismo productor y exige declarar un motivo.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

from app.auth.models import ROL_NARRADOR
from app.policies.models import (
    NARRATOR,
    NO_APLICA,
    NO_APLICABLE,
    SECRET,
    VALOR,
    ViewerContext,
    estado_de_entero_no_negativo,
)


def _ws_set(workspaces: Iterable[str]) -> frozenset[str]:
    return frozenset(w for w in workspaces if w)


def _tope_minimo(valor: Any) -> Any:
    """Tope de sesión del anónimo: mínimo privilegio, conservando el tri-estado.

    Un valor legible se respeta; ``NO_APLICA`` (declarado: sin partida activa)
    se conserva porque es un estado, no un hueco; cualquier otra cosa --incluido
    ``None``-- se convierte en 0. El anónimo nunca tiene partida activa, así que
    en la práctica no ve contenido de partida por ninguna de las tres vías.
    """
    estado = estado_de_entero_no_negativo(valor)
    if estado == VALOR:
        return valor
    if estado == NO_APLICABLE:
        return NO_APLICA
    return 0


#: R-2: niveles que el rol de narrador abre, SOLO en material de su partida.
_NIVELES_DEL_NARRADOR: frozenset[str] = frozenset({NARRATOR, SECRET})


def _narra_la_partida_activa(
    rol_en_partida: Any,
    active_partida: Optional[str],
    workspaces: frozenset[str],
    simulated: bool,
    workspace_del_rol: Any = None,
) -> bool:
    """¿Recibe este lector las llaves del narrador (R-2)? Solo si TODO se cumple.

    - la concesión de la partida activa dice LITERALMENTE ``narrador`` (otro
      valor, ``None`` o un tipo inesperado no conceden nada);
    - hay partida activa: el rol es de una partida, y sin partida no hay de qué
      ser narrador (la capa juego sin partida sigue el rol global);
    - el lector está acotado a UN solo workspace y ESE workspace es aquel del
      que se leyó el rol (``workspace_del_rol``). Las llaves de nivel valen
      para todo lo que el contexto deja ver: si el rol se leyó de la concesión
      de la partida ``P`` del juego A y el contexto es del juego B (otra
      partida con el mismo id), el rol de A abriría la capa del narrador y los
      secretos de B. Con el rol ATADO al workspace del contexto eso no puede
      ocurrir, venga de donde venga el juego activo (M-1). Sin workspace del
      rol, con varios workspaces o con uno distinto: falla cerrado;
    - no es una simulación de «ver como personaje», que es vista de jugador.
    """
    if simulated:
        return False
    if rol_en_partida != ROL_NARRADOR:
        return False
    if not isinstance(active_partida, str) or not active_partida.strip():
        return False
    if not isinstance(workspace_del_rol, str) or not workspace_del_rol:
        return False
    return workspaces == frozenset({workspace_del_rol})


def build_viewer_context(
    *,
    role: Optional[str],
    auth_enabled: bool,
    default_workspace: str,
    allowed_workspaces: Optional[Iterable[str]] = None,
    active_character: Optional[str] = None,
    max_visible_session: Any = None,
    party_membership: Optional[Iterable[str]] = None,
    character_knowledge: Optional[Iterable[str]] = None,
    simulated: bool = False,
    active_partida: Optional[str] = None,
    rol_en_partida: Optional[str] = None,
    workspace_del_rol: Optional[str] = None,
) -> ViewerContext:
    """Traduce identidad + parámetros de campaña a un ViewerContext inmutable.

    ``rol_en_partida``: rol que la concesión de la partida ACTIVA declara
    (R-2). Lo lee el servidor de ``partida_access``; nunca llega de la petición.
    ``workspace_del_rol``: el workspace de la concesión de la que se leyó. El
    rol solo actúa si coincide con el único workspace del contexto.

    ``active_partida``: partida seleccionada por el usuario en la sesión (M5a,
    docs/v3/49 §2.6). Solo la partida activa entra en ``allowed_partida_ids``
    -- un usuario con varias partidas asignadas ve, en cada momento, la que
    tiene activa (más la capa juego compartida), nunca varias a la vez. Sin
    partida activa -> solo capa juego.
    """

    workspaces = _ws_set(allowed_workspaces or [default_workspace])
    parties = frozenset(party_membership or [])
    knowledge = frozenset(character_knowledge or [])
    # Una partida en blanco ("" / espacios) NO es una partida: se normaliza a
    # None (capa juego) para que nunca entre en allowed_partida_ids y no pueda
    # actuar como comodín frente a datos con partida_id="" (M5a P1).
    if isinstance(active_partida, str) and not active_partida.strip():
        active_partida = None
    partidas = frozenset({active_partida}) if active_partida else frozenset()

    # Auth desactivada: NO hay principal, luego no hay autoridad. Antes se
    # devolvía aquí un contexto `admin_full=True` --un flag de despliegue
    # concediendo la potestad más alta del sistema-- y ese era el tercer camino
    # a la misma potestad, sin declarar en ninguna parte. Ahora se degrada a
    # mínimo privilegio: cualquier rol que llegue se ignora, porque sin
    # autenticación un rol no está verificado por nadie.
    if not auth_enabled and not simulated:
        role = "anonymous"

    role = (role or "anonymous").lower()

    # R-2. Se calcula una vez y solo lo consumen viewer y reviewer: el admin ya
    # lo ve todo y el anónimo no tiene concesión de la que leer un rol.
    narrador = _narra_la_partida_activa(
        rol_en_partida, active_partida, workspaces, simulated, workspace_del_rol
    )

    if role == "admin" and not simulated:
        return ViewerContext(
            role="admin",
            allowed_workspaces=workspaces,
            active_partida=active_partida,
            allowed_partida_ids=partidas,
            admin_full=True,
            session_public=True,
            can_view_narrator=True,
            can_view_secret=True,
            can_view_future=True,
            can_view_reference=True,
            can_view_lore=True,
        )

    if role == "reviewer":
        return ViewerContext(
            role="reviewer",
            allowed_workspaces=workspaces,
            active_partida=active_partida,
            allowed_partida_ids=partidas,
            active_character=active_character,
            max_visible_session=max_visible_session,
            # R-1/R-2: ni la capa del narrador ni secretos RPG en todo el
            # workspace; solo los de SU partida si la narra.
            can_view_narrator=False,
            can_view_secret=False,
            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),
            can_view_future=True,        # revisa material aún no publicado
            can_view_reference=True,
            can_view_lore=True,          # la capa juego es su material de trabajo
            party_membership=parties,
            character_knowledge=knowledge,
            session_public=True,
            simulated=simulated,
        )

    if role == "viewer":
        return ViewerContext(
            role="viewer",
            allowed_workspaces=workspaces,
            active_partida=active_partida,
            allowed_partida_ids=partidas,
            active_character=active_character,
            max_visible_session=max_visible_session,
            # R-2: el narrador de la partida activa ve el material del narrador
            # y los secretos de SU partida, y todas sus sesiones (ESP R-2, KV
            # §5-§7). Solo en material de partida: la capa de juego (y su
            # cuarentena) no. Nunca `admin_full`.
            can_view_narrator=False,
            can_view_secret=False,
            can_view_in_partida=_NIVELES_DEL_NARRADOR if narrador else frozenset(),
            can_view_future=narrador,
            can_view_reference=True,
            can_view_lore=True,          # el lore compartido es de los jugadores
            party_membership=parties,
            character_knowledge=knowledge,
            session_public=True,
            simulated=simulated,
        )

    # Anónimo / rol desconocido: mínimo privilegio. Sólo lo público de sesiones
    # ya publicadas; sin secretos, narrador, futuro ni referencia. Nunca tiene
    # partida activa: el anónimo solo ve la capa juego.
    return ViewerContext(
        role="anonymous",
        allowed_workspaces=workspaces,
        active_partida=None,
        allowed_partida_ids=frozenset(),
        active_character=None,
        max_visible_session=_tope_minimo(max_visible_session),
        can_view_narrator=False,
        can_view_secret=False,
        can_view_future=False,
        can_view_reference=False,
        # LORE-ANÓNIMO-DENEGADO. Explícito, no heredado del valor por defecto:
        # esta línea es la decisión, y tiene que poder leerse aquí.
        can_view_lore=False,
        party_membership=frozenset(),
        character_knowledge=frozenset(),
        session_public=True,
        simulated=simulated,
    )


def build_internal_context(*, motivo: str) -> ViewerContext:
    """Contexto de un llamador INTERNO sin usuario (CLI, servicios, tests de servicio).

    Existe para que ese caso deje de ser un ``ViewerContext(role="admin",
    admin_full=True)`` escrito a mano fuera del productor --que es una CUARTA
    vía a la potestad de bypass total, con la ventaja añadida de no aparecer en
    ninguna búsqueda de "quién concede admin"--. Aquí la vía es la misma que la
    del administrador autenticado: se entra por el constructor.

    ``motivo`` es obligatorio y no puede estar en blanco. No hace la llamada más
    segura; hace que en el punto de uso quede escrito POR QUÉ un camino sin
    usuario recibe la potestad máxima, que es lo que se podía revisar y no se
    podía antes.
    """
    if not isinstance(motivo, str) or not motivo.strip():
        raise ValueError(
            "build_internal_context exige un motivo declarado: un contexto sin "
            "usuario con potestad total no puede pedirse sin decir para qué"
        )
    return build_viewer_context(
        role="admin",
        auth_enabled=True,
        default_workspace="",
    )


def context_for_simulated_character(
    *,
    default_workspace: str,
    allowed_workspaces: Optional[Iterable[str]],
    active_character: str,
    max_visible_session: Any,
    party_membership: Optional[Iterable[str]],
    character_knowledge: Optional[Iterable[str]],
) -> ViewerContext:
    """Contexto que un admin usa para 'ver como' un personaje jugador concreto.

    Aplica exactamente las mismas restricciones que un ``viewer`` encarnando a
    ese personaje: admin_full queda DESACTIVADO. Es de solo lectura y se audita.
    """
    return build_viewer_context(
        role="viewer",
        auth_enabled=True,
        default_workspace=default_workspace,
        allowed_workspaces=allowed_workspaces,
        active_character=active_character,
        max_visible_session=max_visible_session,
        party_membership=party_membership,
        character_knowledge=character_knowledge,
        simulated=True,
    )
