"""Consultas de lectura. Trabajan SOLO sobre la proyección del lector: cuando se cuenta, se ordena, se
pagina, se recorta o se puntúa, lo oculto ya no está. Mismo lector y mismo grafo visible, misma respuesta."""
from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from typing import Any, Callable, Iterable, Protocol, Sequence, TypeVar

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.comun import (
    ElementoRef,
    Modelo,
    TemporalPrecision,
    TemporalValue,
    TipoElemento,
    normalizar_texto,
)
from s9k_contrato.ids import sesion_id
from s9k_contrato.publicacion import EstadoRevelacion, PublishedState
from s9k_contrato.web import (
    AuditEntry,
    ClaimView,
    DimensionTemporal,
    EntityCard,
    GraphNode,
    Permiso,
    TimelineItem,
    TreeNode,
    VaultSummary,
)

from .acceso import Seleccion
from .errores import NoEncontrado, PeticionInvalida
from .proyeccion import AfirmacionVisible, EntidadVisible, Proyeccion
from .vistas import (
    CitaView,
    CorreccionView,
    DocumentoLeidoView,
    AmbitoView,
    AristaView,
    AvisoView,
    ContradiccionView,
    ElementoPublicadoView,
    EquivalenciaView, EsperaDocumentoView,
    DocumentoView,
    EventoView,
    NotaSueltaView,
    GrafoView,
    GrupoView,
    Pagina,
    PropuestaRevelacionView,
    ResultadoBusqueda,
    RevelacionView,
    SesionView,
    Sugerencia,
)

T = TypeVar("T")
LIMITE_MAXIMO = 200
SALTOS_MAXIMOS = 4


class Puntuador(Protocol):
    """Vía semántica opcional: recibe la consulta y SOLO textos visibles para el lector. Lo que calcule
    con todos ellos (frecuencias, normalización) tampoco puede depender de lo oculto."""

    def puntuar(self, consulta: str, textos: Sequence[str]) -> Sequence[float]: ...


def _entero(v: Any, minimo: int, maximo: int | None = None) -> int:
    if type(v) is not int or v < minimo or (maximo is not None and v > maximo):
        raise PeticionInvalida
    return v


def paginar(elementos: Iterable[T], desde: int, limite: int) -> Pagina[T]:
    _entero(desde, 0), _entero(limite, 1, LIMITE_MAXIMO)
    todos = list(elementos)
    return Pagina(elementos=todos[desde: desde + limite], total=len(todos), desde=desde, limite=limite)


def _orden(texto: str) -> tuple[str, str]:
    return normalizar_texto(texto), texto


# ----------------------------------------------------------------- tiempo
_FECHA = re.compile(r"^(-?\d{1,6})(?:-(\d{2}))?(?:-(\d{2}))?")


def _clave_tiempo(t: TemporalValue) -> tuple:
    """Orden dentro de un calendario. Entre calendarios no se compara: cada uno va seguido. Lo que no tiene
    fecha numérica va al final de su calendario, por orden narrativo y luego por texto."""
    calendario = normalizar_texto(t.calendar) or "desconocido"
    m = _FECHA.match((t.start or t.end or "").strip())
    if m:
        return calendario, 0, int(m[1]), int(m[2] or 0), int(m[3] or 0), 0, ""
    return calendario, 1, 0, 0, 0, t.narrative_index if t.narrative_index is not None else 1 << 30, t.original_text or ""


class _PorNodo(dict):
    """Aristas de cada nodo, calculadas al llegar a él: no hace falta recorrer la bóveda para ver una vecindad."""

    def __init__(self, p: Proyeccion) -> None:
        super().__init__()
        self._p = p

    def __missing__(self, i: str) -> list[AristaView]:
        res = []
        for a in self._p.por_entidad.get(i, ()):
            c = a.vista
            if c.object_entity_id is None or c.state != PublishedState.vigente or not {
                    c.subject_id, c.object_entity_id} <= self._p.entidades.keys():      # sin nombre no hay nodo que dibujar
                continue
            res.append(AristaView(claim_id=c.claim_id, source=c.subject_id, target=c.object_entity_id, predicate=c.predicate,
                                  directed=not a.simetrica, polarity=c.polarity, texto_es=a.frase,
                                  modality=c.modality, attribution=c.attribution, state=c.state))
        self[i] = res
        return res


class Consultas:
    def __init__(self, vault_id: str, proyeccion: Proyeccion, ambitos: list[AmbitoView], cadena: list[str],
                 puntuador: Puntuador | None = None, al_dia: Callable[[], Proyeccion] | None = None,
                 advertencia_es: str | None = None, seleccion: Seleccion = Seleccion()) -> None:
        """`al_dia`: la proyección de lo último publicado, para la lista de trabajo de quien decide. Lo demás admite retraso.
        `advertencia_es`: lo que la pantalla tiene que decir siempre a quien mira como otro o con un acceso excepcional.
        `seleccion`: la que se abrió, para `ServicioOrdenes.en`."""
        self.advertencia_es, self.seleccion = advertencia_es, seleccion
        self._al_dia = al_dia or (lambda: proyeccion)
        self.vault_id, self._p, self._ambitos, self._cadena, self._puntuador = vault_id, proyeccion, ambitos, cadena, puntuador

    def permisos(self) -> frozenset[Permiso]:
        """Con los que puede dar órdenes en el ámbito activo. Al ver como otro o con un acceso excepcional, ninguno: no se dan."""
        return self._p.permisos if self.advertencia_es is None else frozenset()

    # ------------------------------------------------------------- común
    def _entidad(self, entity_id: str) -> EntidadVisible:
        e = self._p.entidades.get(entity_id) if isinstance(entity_id, str) else None
        if e is None:
            raise NoEncontrado
        return e

    def _afirmaciones(self, entity_id: str | None = None) -> list[AfirmacionVisible]:
        if entity_id is None:
            return self._p.ordenadas
        self._entidad(entity_id)
        return self._p.por_entidad.get(entity_id, [])

    # ------------------------------------------------------------- bóveda y árbol
    def ambitos(self) -> list[AmbitoView]:
        """Ámbitos que este lector puede elegir."""
        return self._ambitos

    def resumen(self) -> VaultSummary:
        p = self._p
        return VaultSummary(vault_id=self.vault_id, name=p.nombre_boveda, documents=len(p.documentos),
                            entities=len(p.entidades), claims=len(p.afirmaciones))

    def arbol(self) -> list[TreeNode]:
        """Entidades por tipo. El recuento de una entidad es el de sus afirmaciones visibles."""
        por_tipo: dict[str, list[EntidadVisible]] = defaultdict(list)
        for e in self._p.entidades.values():
            por_tipo[e.tipo.code].append(e)
        nodos = [TreeNode(key=codigo, label_es=min(e.tipo.label_es for e in es), count=len(es), children=[
            TreeNode(key=e.entity_id, label_es=e.label, count=len(self._p.por_entidad.get(e.entity_id, ())), entity_id=e.entity_id)
            for e in sorted(es, key=lambda e: (_orden(e.label), e.entity_id))]) for codigo, es in por_tipo.items()]
        return sorted(nodos, key=lambda n: (_orden(n.label_es), n.key))

    # ------------------------------------------------------------- fichas
    def ficha(self, entity_id: str) -> EntityCard:
        e = self._entidad(entity_id)
        vistas = [a.vista for a in self._afirmaciones(entity_id)]
        ligadas = {i for c in vistas for i in (c.subject_id, c.object_entity_id)}
        suyos = {v.event_id: v for v in [*self._p.eventos_de.get(entity_id, ()), *(self._p.eventos[i] for i in ligadas if i in self._p.eventos)]
                 if v.event_id != entity_id}
        eventos = sorted(suyos.values(), key=lambda v: (_orden(v.label), v.event_id))
        return EntityCard(
            entity_id=e.entity_id, vault_id=self.vault_id, ambito_id=e.ambito_id, preferred_label=e.label,
            entity_type=e.tipo, is_event=e.es_evento, description_es=e.descripcion, aliases=list(e.aliases),
            attributes=[c for c in vistas if c.object_entity_id is None],
            outgoing=[c for c in vistas if c.object_entity_id is not None and c.subject_id == entity_id],
            incoming=[c for c in vistas if c.object_entity_id == entity_id], events=[v.event_id for v in eventos])

    def afirmaciones(self, entity_id: str | None = None, desde: int = 0, limite: int = 50) -> Pagina[ClaimView]:
        return paginar((a.vista for a in self._afirmaciones(entity_id)), desde, limite)

    def afirmacion(self, claim_id: str) -> ClaimView:
        i = self._p.canonica(claim_id) if isinstance(claim_id, str) else None
        if i is None:
            raise NoEncontrado
        return self._p.afirmaciones[i].vista

    def evento(self, event_id: str) -> EventoView:
        """También con el id de uno de sus lugares o de sus fechas (`PiezaEventoView`), si lo ve."""
        v = self._p.eventos.get(event_id) or self._p.evento_del_dato(event_id) if isinstance(event_id, str) else None
        if v is None:
            raise NoEncontrado
        return v

    def equivalencias(self, entity_id: str | None = None) -> list[EquivalenciaView]:
        if entity_id is not None:
            self._entidad(entity_id)
        return sorted((q for q in self._p.equivalencias.values() if entity_id is None or entity_id in q.entidades),
                      key=lambda q: (q.nombres, q.equivalencia_id))

    def notas_sueltas(self) -> list[NotaSueltaView]:
        """Las notas personales de quien lee sobre algo que se ha retirado: no salen en ninguna ficha y no se pierden."""
        return self._p.notas_sueltas

    def contradicciones(self) -> list[ContradiccionView]:
        return self._p.contradicciones

    def auditoria(self) -> list[AuditEntry]:
        return self._p.auditoria

    def historial(self, elemento: ElementoRef) -> list[CorreccionView]:
        """Las correcciones que tocaron el elemento, de la primera a la última. Las que tocaron además algo que no ve, no salen; las
        revelaciones, en `revelaciones`. Sin ninguna que enseñar, vacío, exista o no el elemento: una cita pública cuyo contenido está
        oculto se puede leer, pero que conste como cita delata que de ahí se sacó algo, y su id se deduce del texto."""
        if not isinstance(elemento, ElementoRef):
            raise PeticionInvalida
        return self._correcciones(elemento)

    def correcciones(self) -> list[CorreccionView]:
        """Todas las que podría haber dado y de las que ve todo lo que tocaron, de la primera a la última. `auditoria` tiene además las que ve
        sin poder deshacerlas."""
        return self._correcciones()

    def _correcciones(self, elemento: ElementoRef | None = None) -> list[CorreccionView]:
        vs = self._p.historial(elemento)
        return vs if self.advertencia_es is None else [v.model_copy(update={"deshacible": False, "copias": []}) for v in vs]

    def elemento(self, elemento: ElementoRef) -> list[ElementoPublicadoView]:
        """Uno por cada ámbito en el que lo ve publicado, con su texto y, si clasifica o dirige allí, su nivel."""
        if not isinstance(elemento, ElementoRef):
            raise PeticionInvalida
        if not (vs := self._p.publicado_en(elemento)):
            raise NoEncontrado
        return vs

    def nombres_y_descripciones(self, entity_id: str) -> list[ElementoPublicadoView]:
        """Los de una entidad, para clasificarlos: la ficha no dice de qué registro sale cada uno."""
        return self._p.nombres_y_descripciones(self._entidad(entity_id).entity_id)

    def documentos_de(self, evidence_ids: Iterable[str]) -> dict[str, str]:
        """De cada una de esas citas, su documento. Solo de citas de algo que ve; las demás no salen."""
        citadas = self._p.citadas
        return {i: citadas[i][0] for i in evidence_ids if isinstance(i, str) and i in citadas and citadas[i][0] in self._p.fuentes}

    def avisos(self) -> list[AvisoView]:
        return self._al_dia().avisos

    def esperas(self) -> list[EsperaDocumentoView]:
        return self._al_dia().esperas

    # ------------------------------------------------------------- grafo
    def _aristas(self) -> _PorNodo:
        """Relaciones vigentes por extremo, en orden estable. Lo reemplazado se consulta en la ficha."""
        return _PorNodo(self._p)

    def _grafo(self, nodos: Iterable[str], aristas: Iterable[AristaView], recortado: bool = False) -> GrafoView:
        vistos = {a.claim_id: a for a in aristas}
        es = sorted((self._p.entidades[i] for i in set(nodos)), key=lambda e: (_orden(e.label), e.entity_id))
        return GrafoView(vault_id=self.vault_id, truncated=recortado,
                         nodes=[GraphNode(entity_id=e.entity_id, label=e.label, entity_type=e.tipo) for e in es],
                         edges=[vistos[i] for i in sorted(vistos)])

    def vecindad(self, entity_id: str, saltos: int = 1, limite: int = 50) -> GrafoView:
        """`truncated` dice que el recorte dejó fuera nodos que este lector SÍ puede ver."""
        _entero(saltos, 1, SALTOS_MAXIMOS), _entero(limite, 1, LIMITE_MAXIMO)
        self._entidad(entity_id)
        por_nodo = self._aristas()
        distancia, cola, recortado = {entity_id: 0}, deque([entity_id]), False
        while cola:
            i = cola.popleft()
            if distancia[i] == saltos:
                continue
            for a in por_nodo[i]:
                otro = a.target if a.source == i else a.source
                if otro in distancia:
                    continue
                if len(distancia) >= limite:
                    recortado = True
                    continue
                distancia[otro] = distancia[i] + 1
                cola.append(otro)
        return self._grafo(distancia, [a for i in distancia for a in por_nodo[i]
                                       if a.source in distancia and a.target in distancia], recortado)

    def rutas(self, origen: str, destino: str, saltos: int = SALTOS_MAXIMOS, limite: int = 5) -> list[GrafoView]:
        """Las rutas más cortas entre dos entidades por nodos y aristas visibles. Si no hay, lista vacía: no se
        dice que exista una por donde no se puede ver."""
        _entero(saltos, 1, 2 * SALTOS_MAXIMOS), _entero(limite, 1, 20)
        self._entidad(origen), self._entidad(destino)
        por_nodo = self._aristas()
        distancia, cola = {destino: 0}, deque([destino])
        while cola:
            i = cola.popleft()
            for a in por_nodo[i]:
                otro = a.target if a.source == i else a.source
                if otro not in distancia and distancia[i] < saltos:
                    distancia[otro] = distancia[i] + 1
                    cola.append(otro)
        if origen == destino or origen not in distancia:
            return []
        res: list[GrafoView] = []

        def seguir(i: str, nodos: list[str], aristas: list[AristaView]) -> None:
            if len(res) >= limite:
                return
            if i == destino:
                res.append(self._grafo(nodos, aristas))
                return
            for a in por_nodo[i]:
                otro = a.target if a.source == i else a.source
                if distancia.get(otro) == distancia[i] - 1:
                    seguir(otro, [*nodos, otro], [*aristas, a])
        seguir(origen, [origen], [])
        return res

    # ------------------------------------------------------------- línea temporal
    def linea_temporal(self, dimension: DimensionTemporal, entity_id: str | None = None, desde: int = 0,
                       limite: int = 50) -> Pagina[TimelineItem]:
        """Una dimensión cada vez: nunca se mezclan en un eje."""
        try:
            d = DimensionTemporal(dimension)
        except ValueError:
            raise PeticionInvalida from None
        filas: list[tuple[tuple, TimelineItem]] = []

        def poner(a: AfirmacionVisible, t: TemporalValue, clave: tuple, orden: int | None = None) -> None:
            item = TimelineItem(time=t, claim_id=a.vista.claim_id, label_es=a.frase, dimension=d, session_order=orden)
            filas.append(((*clave, _orden(a.frase), a.vista.claim_id), item))
        for a in self._afirmaciones(entity_id):
            c = a.vista
            if d in (DimensionTemporal.mundo, DimensionTemporal.vigencia):
                t = c.valid_time if d == DimensionTemporal.mundo else c.vigencia
                if t is not None:
                    poner(a, t, _clave_tiempo(t))
            elif d == DimensionTemporal.sesion_origen:
                for ambito, orden in a.sesiones_origen:
                    poner(a, self._tiempo_sesion(ambito, orden), (self._cadena.index(ambito), orden), orden)
            elif d == DimensionTemporal.registro and c.registrado_en is not None:
                dia = c.registrado_en.date().isoformat()
                poner(a, TemporalValue(precision=TemporalPrecision.exacta, calendar="gregoriano", start=dia),
                      (c.registrado_en.isoformat(),))
        if d == DimensionTemporal.mundo:
            for v in self._p.eventos.values():
                suyo = entity_id is None or entity_id in (v.event_id, *(x.lugar_id for x in v.lugares), *(q.entity_id for q in v.participantes))
                filas += [((*_clave_tiempo(x.tiempo), _orden(v.label), v.event_id), TimelineItem(time=x.tiempo, event_id=v.event_id, label_es=v.label))
                          for x in v.fechas if suyo]         # si las fuentes no coinciden, en cada una de sus fechas
        if d == DimensionTemporal.revelacion:
            filas += self._reveladas(entity_id)
        return paginar((item for _, item in sorted(filas, key=lambda f: f[0])), desde, limite)

    def _tiempo_sesion(self, ambito: str, orden: int) -> TemporalValue:
        return TemporalValue(precision=TemporalPrecision.orden_sesion, session_id=sesion_id(self.vault_id, ambito, orden),
                             session_order=orden)

    def _reveladas(self, entity_id: str | None) -> list[tuple[tuple, TimelineItem]]:
        """De las revelaciones que ve el lector: las suyas o, si dirige, las de su ámbito."""
        filas = []
        for orden, r in self._p.reveladas:
            if orden is None or r.estado not in (None, EstadoRevelacion.vigente):
                continue
            for v in r.elementos:
                e, claim, evento = v.elemento, None, None
                implicadas = {e.id}
                if e.tipo == TipoElemento.afirmacion:
                    claim = self._p.canonica(e.id)
                    c = self._p.afirmaciones[claim].vista
                    implicadas = {c.subject_id, c.object_entity_id}
                elif e.tipo == TipoElemento.evento:
                    evento = self._p.evento_de(e.id).event_id
                if entity_id is not None and entity_id not in implicadas:
                    continue
                item = TimelineItem(time=self._tiempo_sesion(r.ambito_id, orden), claim_id=claim, event_id=evento,
                                    label_es=v.texto_es, dimension=DimensionTemporal.revelacion, session_order=orden)
                filas.append(((self._cadena.index(r.ambito_id), orden, _orden(v.texto_es), r.revelacion_id,
                               e.tipo.value, e.id, e.subclave or ""), item))
        return filas

    # ------------------------------------------------------------- búsqueda
    @staticmethod
    def _lexica(palabras: list[str], entera: str, textos: Sequence[str]) -> float:
        """0 a 1 con los textos de UN elemento: no hay estadísticas del corpus que filtrar."""
        normales = [normalizar_texto(t) for t in textos if t]
        if entera in normales:
            return 1.0
        sueltas = [w for t in normales for w in re.findall(r"\w+", t)]
        puntos = [1.0 if q in sueltas else 0.6 if any(w.startswith(q) for w in sueltas) else 0.0 for q in palabras]
        return round(0.9 * sum(puntos) / len(puntos), 6) if puntos and all(puntos) else 0.0

    def buscar(self, consulta: str, desde: int = 0, limite: int = 20) -> Pagina[ResultadoBusqueda]:
        if not isinstance(consulta, str) or not 0 < len(consulta.strip()) <= 500:
            raise PeticionInvalida
        entera = normalizar_texto(consulta)
        palabras = re.findall(r"\w+", entera)
        fichas: list[tuple[ElementoRef, str, str, list[str]]] = []
        for e in self._p.entidades.values():
            fichas.append((ElementoRef(tipo=TipoElemento.entidad, id=e.entity_id), e.label, e.tipo.label_es,
                           [e.label, *(a.text for a in e.aliases), e.tipo.label_es, e.descripcion or ""]))
        for a in self._p.afirmaciones.values():
            fichas.append((ElementoRef(tipo=TipoElemento.afirmacion, id=a.vista.claim_id), a.frase, "Afirmación",
                           [a.frase, *(c.quote for c in a.vista.evidences)]))
        puntos = [self._lexica(palabras, entera, f[3]) for f in fichas]
        if self._puntuador is not None and fichas:
            semanticos = self._puntuador.puntuar(consulta, ["; ".join(t for t in f[3] if t) for f in fichas])
            puntos = [max(p, round(float(s), 6)) for p, s in zip(puntos, semanticos, strict=True)]
        filas = sorted(((-p, _orden(f[1]), f[0].id, f) for p, f in zip(puntos, fichas) if p > 0), key=lambda x: x[:3])
        return paginar((ResultadoBusqueda(elemento=f[0], titulo_es=f[1], detalle_es=f[2], puntuacion=-p)
                        for p, _, _, f in filas), desde, limite)

    def autocompletar(self, prefijo: str, limite: int = 10) -> list[Sugerencia]:
        _entero(limite, 1, 50)
        if not isinstance(prefijo, str) or not 0 < len(prefijo.strip()) <= 100:
            raise PeticionInvalida
        buscado = normalizar_texto(prefijo)
        filas = []
        for e in self._p.entidades.values():
            for t in [e.label, *(a.text for a in e.aliases)]:
                n = normalizar_texto(t)
                if n.startswith(buscado) or any(w.startswith(buscado) for w in n.split()):
                    filas.append((not n.startswith(buscado), _orden(t), e.entity_id, t, e.label))
        return [Sugerencia(entity_id=i, texto=t, etiqueta=n) for _, _, i, t, n in sorted(filas)[:limite]]

    # ------------------------------------------------------------- sesiones y revelaciones
    def sesiones(self) -> list[SesionView]:
        return self._p.sesiones

    def grupos(self) -> list[GrupoView]:
        return self._p.grupos

    def documentos(self, desde: int = 0, limite: int = 50) -> Pagina[DocumentoView]:
        return paginar(sorted(self._p.fuentes.values(), key=lambda d: (_orden(d.titulo), d.ruta, d.document_id)), desde, limite)

    def etiqueta(self, entity_id: str) -> str | None:
        """El nombre con que este lector ve la entidad, o `None`."""
        e = self._p.entidades.get(entity_id) if isinstance(entity_id, str) else None
        return e.label if e else None

    def cita(self, evidence_id: str) -> CitaView:
        """Una cita de algo que ve, con su documento."""
        documento, cita = self._p.citadas.get(evidence_id, (None, None)) if isinstance(evidence_id, str) else (None, None)
        if cita is None or documento not in self._p.fuentes:
            raise NoEncontrado
        return CitaView(cita=cita, documento=self._p.fuentes[documento])

    def documento(self, document_id: str) -> DocumentoLeidoView:
        """El documento y, en orden, las citas de lo que ve. No da el texto entero de un fragmento visible: dentro puede haber una cita
        oculta; darlo la contaría, y quitarlo diría que está."""
        d = self._p.fuentes.get(document_id) if isinstance(document_id, str) else None
        if d is None:
            raise NoEncontrado
        return DocumentoLeidoView(documento=d, citas=[c for i, c in self._p.citadas.values() if i == document_id])

    def revelaciones(self) -> list[RevelacionView]:
        return self._p.revelaciones

    def propuestas(self) -> list[PropuestaRevelacionView]:
        return self._al_dia().propuestas

    # ------------------------------------------------------------- exportación
    def exportar(self) -> bytes:
        """Todo lo que este lector ve, en JSON estable. Son las mismas vistas: no hay otra vía de salida."""
        partes: dict[str, Any] = {
            "formato": "s9k-lectura", "contrato": CONTRACT_VERSION, "boveda": self.resumen(), "ambitos": self.ambitos(),
            "entidades": [self.ficha(i) for i in sorted(self._p.entidades)],
            "afirmaciones": [a.vista for a in self._afirmaciones()],
            "eventos": [self._p.eventos[i] for i in sorted(self._p.eventos)], "equivalencias": self.equivalencias(),
            "contradicciones": self.contradicciones(), "sesiones": self.sesiones(), "revelaciones": self.revelaciones(),
            "propuestas": self._p.propuestas, "grupos": self.grupos(),
            "documentos": [self._p.fuentes[i] for i in sorted(self._p.fuentes)], "auditoria": self.auditoria(), "avisos": self._p.avisos,
            "notas_sueltas": self.notas_sueltas()}
        return a_json(partes)


def a_json(valor: Any) -> bytes:
    def volcar(v: Any) -> Any:
        if isinstance(v, Modelo):
            return v.model_dump(mode="json")
        if isinstance(v, dict):
            return {k: volcar(x) for k, x in v.items()}
        return [volcar(x) for x in v] if isinstance(v, list) else v
    return json.dumps(volcar(valor), ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8")
