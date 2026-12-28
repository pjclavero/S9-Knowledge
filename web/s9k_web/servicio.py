"""Entrada de la capa de lectura: un `usuario_id` ya autenticado y una `Seleccion` -> `Consultas`.

Solo lectura: no hay ninguna operación que escriba en el grafo. «Ver como» se audita antes de abrir; si
el registro falla, no se abre."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, TypeVar

from s9k_contrato.ids import ambito_raiz
from s9k_contrato.web import ContextoLector, Permiso
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.estado import Borrador

from . import textos
from .acceso import Auditar, Directorio, Lector, Seleccion, acceso_de, compartidos, resolver
from .consultas import Consultas, Puntuador
from .errores import NoEncontrado, SinPermiso
from .instantanea import AlmacenLectura, Instantanea, Instantaneas, Registro
from .cache import CACHE_BYTES, Proyecciones
from .proyeccion import Proyeccion, vista_ambito
from .vistas import AmbitoView, PerspectivaView


T = TypeVar("T")


def _reloj() -> datetime:
    return datetime.now(timezone.utc)


def _decide(lector: Lector) -> bool:
    """¿Puede tener algo pendiente de decidir?"""
    return any(p in (Permiso.clasificar, Permiso.dirigir) for ps in lector.ctx.permisos_por_ambito.values() for p in ps)


class ServicioLectura:
    def __init__(self, almacen: AlmacenLectura, directorio: Directorio, auditar: Auditar,
                 puntuador: Puntuador | None = None, reloj: Callable[[], datetime] = _reloj, *, cache_bytes: int = CACHE_BYTES) -> None:
        self._instantaneas, self._directorio, self._auditar = Instantaneas(almacen), directorio, auditar
        self._almacen = almacen
        self._puntuador, self._reloj, self._proyecciones = puntuador, reloj, Proyecciones(cache_bytes)

    def abrir(self, vault_id: str, usuario_id: str | None, seleccion: Seleccion = Seleccion()) -> Consultas:
        """`usuario_id`: la persona, tal como la conoce el directorio."""
        _, lector, p, ambitos = self.perspectiva(vault_id, usuario_id, seleccion, margen_s=Instantaneas.MARGEN_S)
        if lector.ver_como is not None:
            self._auditar(lector.ver_como)

        def al_dia() -> Proyeccion:
            return self.perspectiva(vault_id, usuario_id, seleccion, respaldo=False)[2]
        r = lector.ver_como
        return Consultas(vault_id, p, ambitos, lector.ctx.cadena(), self._puntuador, al_dia if _decide(lector) else None,
                         None if r is None else textos.EXCEPCIONAL if r.clase == "excepcional" else textos.VER_COMO, seleccion)

    def perspectivas(self, vault_id: str, usuario_id: str, ambito_id: str) -> list[PerspectivaView]:
        """Para elegir en «ver como»: los personajes, grupos y personas de un ámbito que quien pregunta dirige."""
        b, _, p, _ = self.perspectiva(vault_id, usuario_id, Seleccion(ambito_id=ambito_id), margen_s=Instantaneas.MARGEN_S)
        if not p.dirige(ambito_id):
            raise SinPermiso
        s = self._directorio.sujetos(vault_id, ambito_id)

        def cabe(persona: str) -> bool:
            try:
                return bool(resolver(b, self._directorio, usuario_id, Seleccion(ambito_id=ambito_id, ver_como=persona), self._reloj(),
                                     recortar=False))
            except NoEncontrado:
                return False
        personajes = sorted((p.entidades[i].label, i) for i in s.personajes if i in p.entidades)
        personas = sorted((n, i) for i, n in s.personas if i != usuario_id and cabe(i))
        return [*(PerspectivaView(id=i, clase="personaje", nombre=n) for n, i in personajes),
                *(PerspectivaView(id=g.grupo_id, clase="grupo", nombre=g.nombre) for g in p.grupos if g.ambito_id == ambito_id),
                *(PerspectivaView(id=i, clase="persona", nombre=n) for n, i in personas)]

    def publicado(self, vault_id: str, *, respaldo: bool = False) -> Instantanea | None:
        """Sin filtrar: solo para que el propio servidor compruebe el catálogo. Sin `respaldo`, lo último o `NoDisponible`: para
        saber si una orden quedó aplicada."""
        return self._instantaneas.de(vault_id, respaldo=respaldo)

    def contesta(self) -> bool:
        """¿Se puede leer ahora lo publicado? No mira ninguna bóveda: el identificador no es de ninguna."""
        try:
            self._almacen.leer_con("salud", lambda tx: tx.leer(M.BOVEDA, [tx.vault_id]))
        except Exception:                                     # el fallo de un almacén que no se conoce aquí
            return False
        return True

    def ensayar(self, vault_id: str, trabajo: Callable[[Borrador], T]) -> T:
        """Sin filtrar: `trabajo` planifica sobre un borrador de lo publicado, que nunca se escribe."""
        return self._almacen.leer_con(vault_id, lambda tx: trabajo(Borrador(tx)))

    def alcance(self, b: Instantanea, persona_id: str, ambito_id: str) -> tuple[Lector, Proyeccion]:
        """Perspectiva de un ámbito sin proyectarlo, para comprobar permisos. No mira si hay algo en él."""
        lector = resolver(b, self._directorio, persona_id, Seleccion(ambito_id=ambito_id), self._reloj())
        return lector, Proyeccion(b, lector.ctx)

    def lectores(self, b: Instantanea, persona_id: str) -> list[ContextoLector]:
        """Con qué ojos mira esa persona: un contexto por ámbito que alcanza, sin personaje, que es como se dan las órdenes. Es lo que el
        escritor necesita para no decirle nada de lo que no ve. Salen de su cuenta: no hay forma de pedirlos."""
        ahora, res = self._reloj(), []
        propios = resolver(b, self._directorio, persona_id, Seleccion(), ahora).propios
        for a in sorted({*propios, *compartidos(b)}):
            try:
                res.append(resolver(b, self._directorio, persona_id, Seleccion(ambito_id=a), ahora).ctx)
            except NoEncontrado:
                continue
        return res

    def perspectiva(self, vault_id: str, usuario_id: str | None, seleccion: Seleccion, *, margen_s: float = 0.0,
                    respaldo: bool = True) \
            -> tuple[Instantanea, Lector, Proyeccion, list[AmbitoView]]:
        """`NoEncontrado` tanto si la bóveda, el ámbito o el personaje no existen como si no son suyos. `margen_s`: solo al leer; una
        orden parte de lo último y, si no se consigue cargar, el escritor comprueba si lo que se miró ha cambiado. Sin `respaldo`,
        lo último o `NoDisponible`."""
        seleccion.comprobar_forma()
        acceso_de(self._directorio, vault_id, usuario_id, seleccion)
        b = self._instantaneas.de(vault_id, margen_s, respaldo=respaldo)
        if b is None:
            raise NoEncontrado
        return b, *self._en(b, usuario_id, seleccion)

    def quien_ve(self, b: Instantanea) -> Callable[[str, str, Registro], bool]:
        """(persona, ámbito, aviso o documento sin clasificar): ¿le sale en su lista de trabajo de ese ámbito? Mira solo eso: no proyecta la
        bóveda ni pasa por la caché, que es de quien lee."""
        miradas: dict[tuple[str, str], Proyeccion | None] = {}
        elegibles: dict[tuple[str, str], bool] = {}

        def mirada(persona: str, ambito: str) -> Proyeccion | None:
            if (persona, ambito) not in miradas:
                try:
                    miradas[persona, ambito] = self.alcance(b, persona, ambito)[1]
                except NoEncontrado:
                    miradas[persona, ambito] = None
            return miradas[persona, ambito]

        def puede_elegir(persona: str, ambito: str) -> bool:
            """Lo mismo que estar en `_ambitos`."""
            if (persona, ambito) not in elegibles:
                elegibles[persona, ambito] = ambito in resolver(b, self._directorio, persona, Seleccion(), self._reloj()).propios or any(
                    (p := mirada(persona, c)) is not None and p.con_algo_en(c) for c in compartidos(b)
                    if ambito in (c, *(b.nodo(M.AMBITO, c).get("cadena") or [])))
            return elegibles[persona, ambito]

        def le_sale(persona: str, ambito: str, x: Registro) -> bool:
            p = mirada(persona, ambito)
            return p is not None and (p.le_sale(x) if "clase" in x else p.ve_registro(M.DOCUMENTO, x["id"])) and puede_elegir(persona, ambito)
        return le_sale

    def _en(self, b: Instantanea, usuario_id: str | None, seleccion: Seleccion) -> tuple[Lector, Proyeccion, list[AmbitoView]]:
        if b.nodo(M.AMBITO, ambito_raiz(b.vault_id)) is None:
            raise NoEncontrado
        elige = seleccion.ambito_id is not None and seleccion.personaje_id is None and seleccion.ver_como is None and not seleccion.excepcional
        # Lo que puede elegir se calcula sin mirar qué pide: un ámbito ajeno, uno compartido en el que no ve nada y uno que
        # no existe cuestan lo mismo.
        lector = resolver(b, self._directorio, usuario_id, Seleccion() if elige else seleccion, self._reloj())
        ambitos = self._ambitos(b, usuario_id, lector, seleccion)
        if (seleccion.ambito_id if elige else lector.ctx.ambito_activo_id) not in {a.ambito_id for a in ambitos}:
            raise NoEncontrado
        if elige:
            lector = resolver(b, self._directorio, usuario_id, seleccion, self._reloj())
        return lector, self._proyecciones.de(b, lector.ctx, lector.leida, lector.variante), ambitos

    def _ambitos(self, b: Instantanea, usuario_id: str | None, lector: Lector, sel: Seleccion) -> list[AmbitoView]:
        """Los suyos y, sin personaje, los compartidos (mundo, obra…) en los que ve algo: el nombre de uno en
        el que no ve nada delataría que existe."""
        ids = set(lector.propios)
        if lector.ctx.personaje_activo_id is None and not sel.excepcional:
            for a in compartidos(b):
                if a in ids:
                    continue
                try:
                    otro = resolver(b, self._directorio, usuario_id, Seleccion(ambito_id=a, ver_como=sel.ver_como), self._reloj())
                except NoEncontrado:                          # al ver como alguien con quien no se comparte nada
                    continue
                if self._proyecciones.con_algo_en(b, otro.ctx, a, otro.leida, otro.variante):
                    ids |= {*otro.ctx.cadena()}
        raiz = ambito_raiz(b.vault_id)
        return sorted((vista_ambito(b, i) for i in ids), key=lambda v: (v.ambito_id != raiz, v.nombre, v.ambito_id))
