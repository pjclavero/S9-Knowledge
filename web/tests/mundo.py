"""Una bóveda publicada con el escritor real, por PARTES: el mismo mundo con o sin cada secreto."""
from __future__ import annotations

from datetime import datetime, timezone

from escritor_almacen_memoria import AlmacenMemoria
import escritor_fabrica as fabrica
from escritor_fabrica import (CAMPANA, P1, P2, R, RAIZ, V, elemento, ent, grupo, membresia, revelacion, sesion)
from s9k_contrato.comun import AmbitoRef
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction, Destinatario
from s9k_contrato.web import AccesoBoveda, Permiso
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.contexto import ref_de
from s9k_web import Cuenta, Perspectiva, Seleccion, ServicioLectura
from s9k_web.acceso import Sujetos

T = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
ANA, BRUNO, EVA, PUERTO, TREGUA, SOMBRA = (ent(n) for n in ("Ana", "Bruno", "Eva", "Puerto", "la tregua", "Sombra"))
CUERVO = ent("El Cuervo")
OBRA = AmbitoRef(ambito_id=derive_id("amb", V, "obra"), nivel="obra", cadena=[R])
TODOS = {Permiso.dirigir, Permiso.ver_secreto, Permiso.ver_futuro, Permiso.ver_referencia, Permiso.clasificar}


def usr(n: str) -> str:
    return derive_id("usr", V, n)


class Lote(fabrica.Lote):
    """Cada documento con su propia ruta, como en una bóveda real."""

    def __init__(self, nombre="l1", ambito=RAIZ, nivel="general", sesion=None, doc="d1", **kw):
        super().__init__(nombre, ambito, nivel, sesion, doc, **kw)
        self.ruta = f"notas/{doc}.txt"

    def lote(self, validar=True):
        b, chunks = super().lote(validar)
        return b, {i: c.model_copy(update={"source_ref": c.source_ref.model_copy(update={"vault_path": self.ruta})}) for i, c in chunks.items()}


# ----------------------------------------------------------------- partes
PASAJE = "Ulises esconde el mapa del heredero bajo la noria vieja, y nadie más lo sabe"
PASAJE_CORTO = "Ulises calla"


def _mixto(e, pasaje):
    """Lo oculto va ANTES de lo público: en el orden de publicación, en el mismo lote y en el mismo documento."""
    l = Lote("mixto", doc="mixto")
    s = l.frase(pasaje, nivel="secreto")
    a = l.frase("Tomás vive en el molino")
    l.afirma(l.entidad("Ulises", s), "oculta", pasaje, s, clave="mixto-oculto")
    l.afirma(l.entidad("Tomás", a), "vive_en", "el molino", a, clave="mixto")
    e.lote(l)
    # Un documento con algo secreto nace secreto entero: una persona lo abre, y dentro sigue oculto lo suyo.
    corregir(e, "cambiar_visibilidad", [l.doc], {"nivel": "general"}, "documento mixto")


def _general(e):
    l = Lote("general", doc="cronica")
    a, b = l.frase("Ana vive en Puerto"), l.frase("Bruno, el Herrero, vive en Puerto")
    c = l.frase("Ana y Bruno firmaron la tregua en 1302")
    l.entidad("Ana", a, c, description_es="Vecina de Puerto", description_evidence_ids=[a])
    l.entidad("Bruno", b, c, alias=[("el Herrero", [b])])
    l.entidad("Puerto", a, b)
    l.entidad("la tregua", c, is_event=True)
    l.entidad("la feria", b, is_event=True)
    l.afirma(ANA, "vive_en", PUERTO, a, clave="ana-puerto")
    l.afirma(BRUNO, "vive_en", PUERTO, b, clave="bruno-puerto")
    fecha = {"precision": "exacta", "calendar": "de Puerto", "start": "1302", "original_text": "en 1302"}
    f = l.afirma(ANA, "firma", TREGUA, c, clave="ana-tregua", valid_time=fecha)
    g = l.afirma(BRUNO, "firma", TREGUA, c, clave="bruno-tregua")
    rol = {"code": "firmante", "label_es": "firmante"}
    l.eventos.append({"event_id": TREGUA, "place_entity_id": PUERTO, "evidence_ids": [c], "claim_ids": [f, g], "time": fecha,
                      "decision": l.claims[0]["decision"], "participants": [
                          {"entity_id": ANA, "role": rol, "claim_id": f}, {"entity_id": BRUNO, "role": rol, "claim_id": g}]})
    e.lote(l)


def _versiones(e):
    """La revisión 2 de una crónica deja sin sostén lo que decía la 1."""
    for n, valor in ((1, "la llave"), (2, "el anillo")):
        l = Lote(f"inventario{n}", doc="inventario", revision=n)
        l.afirma(l.referir(ANA), "guarda", valor, l.frase(f"Ana guarda {valor}"), clave=f"guarda-{n}")
        e.lote(l)


def _p1(e):
    l = Lote("p1", ambito=P1, nivel="partida", sesion=1, doc="diario1")
    a, b = l.frase("Eva llegó a Puerto"), l.frase("Dicen que Bruno robó el grano")
    l.entidad("Eva", a)
    l.afirma(EVA, "llega_a", l.referir(PUERTO), a, clave="eva-puerto")
    l.afirma(l.referir(BRUNO), "roba", "el grano", b, clave="rumor", modality="hecho",
             attribution={"kind": "rumor", "stance": "rumorea"})
    l.afirma(BRUNO, "desea_a", EVA, l.frase("Bruno querría a Eva a su lado"), clave="deseo", modality="deseo")
    e.lote(l)


def _personal(e):
    """Cuatro hechos ocultos de P1: para Ana (sesión 3, de nivel personaje: tampoco lo abre dirigir), para
    Bruno (5), para el grupo (2) y para nadie."""
    l = Lote("personal", ambito=P1, nivel="secreto", sesion=1, doc="cartas")
    for clave, valor in (("ana", "la contraseña"), ("bruno", "el mapa"), ("grupo", "el santo y seña"), ("nadie", "la verdad")):
        l.afirma(l.referir(BRUNO) if clave == "ana" else BRUNO, "conoce", valor,
                 l.frase(f"Bruno conoce {valor}", nivel="personaje" if clave == "ana" else None), clave=f"conoce-{clave}")
    e.lote(l)


def _revela(clave, quien, orden):
    def f(e):
        d = Destinatario(tipo="grupo", id=grupo(P1).grupo_id) if quien is None else Destinatario(tipo="personaje", id=quien)
        e.ok(e.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", derive_id("clm", V, f"conoce-{clave}"))], d, orden)))
    return f


def _p2(e):
    l = Lote("p2", ambito=P2, nivel="partida", sesion=1, doc="diario2")
    x = l.frase("Marta gobierna Puerto en la otra partida")
    l.afirma(l.entidad("Marta", x), "gobierna", l.referir(PUERTO), x)
    e.lote(l)


def _obra(e):
    l = Lote("obra", ambito=OBRA, doc="libro")
    x = l.frase("El Faro ilumina la costa")
    l.afirma(l.entidad("El Faro", x), "ilumina", "la costa", x)
    e.lote(l)


def _secreto(e):
    """Un documento secreto: entidad, atajo en el grafo, alias, descripción, identidad y la MISMA afirmación
    que ya es pública; además la llave, que para los demás quedó en una versión anterior."""
    l = Lote("secreto", nivel="secreto", doc="archivo")
    a, b = l.frase("Ana es hija de Sombra"), l.frase("Bruno sirve a Sombra")
    c, d = l.frase("Ana, la Heredera, vive en Puerto"), l.frase("Ana guarda la llave")
    f, g = l.frase("El Cuervo es Bruno"), l.frase("Bruno no robó el grano")
    l.entidad("Sombra", a, b)
    l.entidad("Ana", a, c, alias=[("la Heredera", [c])], description_es="Heredera de Sombra", description_evidence_ids=[a])
    l.afirma(ANA, "hija_de", SOMBRA, a, clave="ana-sombra")
    l.afirma(l.referir(BRUNO), "sirve_a", SOMBRA, b, clave="bruno-sombra")
    l.afirma(ANA, "vive_en", l.referir(PUERTO), c, clave="s-ana-puerto")
    l.afirma(ANA, "guarda", "la llave", d, clave="s-llave")
    l.afirma(BRUNO, "roba", "el grano", g, clave="verdad", polarity="negativa")
    l.opera("equivalencia", [BRUNO, l.entidad("El Cuervo", f)], f)
    # Esta fuente ve también una contradicción y un papel nuevo entre cosas que ya son públicas.
    t = l.frase("Ana y Bruno firmaron la tregua a traición")
    ids = [l.afirma(x, "firma", l.entidad("la tregua", t, is_event=True), t, clave=f"s-firma-{x}") for x in (ANA, BRUNO)]
    l.contras.append({"contradiction_id": derive_id("ctr", V, "s"), "claim_ids": ids, "kind": "incompatibles",
                      "note_es": "Sombra lo desmiente"})
    l.eventos.append({"event_id": TREGUA, "evidence_ids": [t], "claim_ids": ids, "decision": l.claims[0]["decision"],
                      "participants": [{"entity_id": BRUNO, "role": {"code": "traidor", "label_es": "traidor"}, "claim_id": ids[1]}]})
    e.lote(l)


def corregir(e, op, objetivos, payload=None, motivo="prueba", **kw):
    cid = derive_id("cor", V, op, motivo)
    e.ok(e.esc.apply_correction(Correction(schema_version="1.2.0", correction_id=cid, vault_id=V, op=op, target_ids=objetivos,
                                           payload=payload or {}, reason_es=motivo, author="direccion", created_at=T, **kw)))
    return cid


def _correccion(e):
    e.ok(e.esc.registrar_membresia(membresia(grupo(P1), SOMBRA, 0)))
    corregir(e, "editar", [derive_id("clm", V, "ana-sombra")], {"cambios": {"polarity": "negativa"}}, "Sombra no es su madre")


_APOCRIFO = ("Ana, la Exiliada, busca a Zoe", "Bruno teme a Dora", "Ana y Dora son la misma; Ana y Bruno, también",
             "La feria fue en Puerto y Ana mintió")


def _apocrifo_leido(e):
    """El mismo documento, que es público y se ve, sin nada extraído de él: lo que queda si falta `cerrado`."""
    l = Lote("cerrado", doc="apocrifo")
    for t in _APOCRIFO:
        l.frase(t, citada=False)
    e.lote(l)


def _cerrado(e):
    """Un documento general del que una persona cierra, DESPUÉS y por separado, cada cosa. Las citas siguen
    siendo públicas: aquí nada se oculta por arrastre."""
    l = Lote("cerrado", doc="apocrifo")
    a, b, c, d = map(l.frase, _APOCRIFO)
    l.entidad("Ana", a, alias=[("la Exiliada", [a])], clave="Ana")
    l.entidad("Bruno", b, description_es="Espía", description_evidence_ids=[b])
    zoe, dora, feria = l.entidad("Zoe", a), l.entidad("Dora", b, c), l.entidad("la feria", d, is_event=True)
    l.afirma(BRUNO, "teme_a", dora, b)
    miente = l.afirma(ANA, "miente", "siempre", d, clave="miente")
    l.opera("equivalencia", [ANA, dora], c)
    l.opera("equivalencia", [ANA, BRUNO], c)
    l.eventos.append({"event_id": feria, "place_entity_id": l.referir(PUERTO), "evidence_ids": [d], "decision": l.claims[0]["decision"]})
    e.lote(l)
    k = Lote("copia", doc="copia")                # otra fuente de la llave: se cierra el documento y se vuelve a abrir solo la cita
    copia = k.frase("Ana guarda la llave, dicen")
    k.afirma(k.referir(ANA), "guarda", "la llave", copia, clave="copia-llave")
    e.lote(k)

    def cierra(motivo, objetivo, *elementos):
        extra = {"elementos": [x.model_dump(mode="json") for x in elementos], "ambito_id": R} if elementos else {}
        corregir(e, "cambiar_visibilidad", [objetivo], {"nivel": "secreto", **extra}, motivo)
    cierra("alias", ANA, elemento("alias", ANA, "la Exiliada"))
    cierra("descripción", BRUNO, *[ref_de(r) for (t, _, _), r in e.almacen.nodos.items()
                                   if t == M.DESCRIPCION and r["titular_id"] == BRUNO])
    cierra("solo el nombre", zoe, elemento("nombre", zoe, "Zoe"))
    cierra("solo la entidad", dora)
    cierra("afirmación", miente)
    cierra("evento", feria, elemento("evento", feria))
    cierra("documento", k.doc)
    corregir(e, "cambiar_visibilidad", [copia], {"nivel": "general"}, "la cita de la copia")
    par = {frozenset(r["entidades"]): r["id"] for (t, _, _), r in e.almacen.nodos.items() if t == M.EQUIVALENCIA}
    cierra("identidad", par[frozenset({ANA, BRUNO})])


def _tardio(e):
    """Otro fragmento, secreto, de la crónica ya publicada."""
    l = Lote("tardio", doc="cronica")
    for t in ("Ana vive en Puerto", "Bruno, el Herrero, vive en Puerto", "Ana y Bruno firmaron la tregua en 1302"):
        l.frase(t, citada=False)
    l.afirma(l.referir(ANA), "teme", "al mar", l.frase("Ana teme al mar", nivel="secreto"), clave="teme")
    b, chunks = l.lote(validar=False)
    viejos = {x["id"] for x in l.frases[:3]}
    b = b.model_copy(update={"chunk_ids_processed": [i for i in b.chunk_ids_processed if i not in viejos],
                             "metrics": b.metrics.model_copy(update={"chunks_received": 1, "chunks_processed": 1})})
    e.ok(e.esc.publish(b, {i: c for i, c in chunks.items() if i not in viejos}))


def _futuro(e):
    l = Lote("futuro", ambito=P1, nivel="futuro", doc="guion")
    l.afirma(l.referir(BRUNO), "traiciona_a", l.referir(ANA), l.frase("Bruno traicionará a Ana"), clave="traicion")
    e.lote(l)


def _sesion9(e):
    e.ok(e.esc.registrar_sesion(sesion(P1, 9, compartida=True)))
    e.ok(e.esc.registrar_membresia(membresia(grupo(P1), EVA, 9)))


#: Orden de publicación. Lo oculto se publica DESPUÉS de lo que podría alterar.
PARTES = {"versiones": _versiones, "p1": _p1, "personal": _personal,
          "rev_ana": _revela("ana", ANA, 3), "rev_bruno": _revela("bruno", BRUNO, 5), "rev_grupo": _revela("grupo", None, 2),
          "p2": _p2, "obra": _obra, "secreto": _secreto, "correccion": _correccion, "cerrado": _cerrado, "tardio": _tardio, "futuro": _futuro, "sesion9": _sesion9}


class Mundo:
    def __init__(self, sin=(), pasaje=PASAJE) -> None:
        self.almacen = AlmacenMemoria()
        self.esc = EscritorCanonico(self.almacen, lambda: T)
        for a, n in ((RAIZ, "Bóveda de prueba"), (CAMPANA, "Campaña"), (P1, "Partida 1"), (P2, "Partida 2"), (OBRA, "El libro")):
            self.ok(self.esc.registrar_ambito(a, n, "direccion"))
        _mixto(self, pasaje)
        _general(self)
        self.catalogo()
        for nombre, parte in PARTES.items():
            if nombre not in sin:
                parte(self)
            elif nombre == "cerrado":
                _apocrifo_leido(self)

    def catalogo(self) -> None:
        """Sesiones y un grupo con Ana y Bruno."""
        for o in range(1, 7):
            self.ok(self.esc.registrar_sesion(sesion(P1, o, (ANA,), compartida=o % 2 == 0)))
        self.ok(self.esc.registrar_sesion(sesion(P2, 1)))
        g = grupo(P1)
        self.ok(self.esc.registrar_grupo(g))
        for x in (ANA, BRUNO):
            self.ok(self.esc.registrar_membresia(membresia(g, x, 0)))

    @staticmethod
    def ok(r):
        assert getattr(r, "state", "publicado") == "publicado", r
        return r

    def lote(self, l):
        return self.ok(self.esc.publish(*l.lote()))


# ----------------------------------------------------------------- lectores
class Accesos:
    """Directorio de prueba: una cuenta por papel."""

    def __init__(self) -> None:
        c, p1, p2 = CAMPANA.ambito_id, P1.ambito_id, P2.ambito_id
        self.publica = True
        self.perspectivas = {ANA: Perspectiva(ANA, p1, {p1: 4}), BRUNO: Perspectiva(BRUNO, p1, {p1: 6}), PUERTO: None}
        self.cuentas = {usr(k): Cuenta(usr(k), **v) for k, v in {
            "jugador": dict(pertenencias=frozenset({c, p1}), topes={p1: 4}, personajes=frozenset({ANA, BRUNO})),
            "otra": dict(pertenencias=frozenset({c, p2}), topes={p2: 1}),
            "director": dict(pertenencias=frozenset({c, p1}), topes={p1: 6}, permisos={p1: frozenset(TODOS)}),
            "director2": dict(pertenencias=frozenset({c, p2}), topes={p2: 6}, permisos={p2: frozenset(TODOS)}),
            "general": dict(pertenencias=frozenset({c, p1, p2}), topes={p1: 99, p2: 99}, permisos={R: frozenset(TODOS)}),
            "admin": dict(permisos={R: frozenset({Permiso.administrar})}),
            "miembro": {}, "expulsada": dict(acceso=AccesoBoveda.ninguno, permisos={R: frozenset(TODOS)}),
        }.items()}

    def es_publica(self, vault_id):
        return self.publica

    def cuenta(self, vault_id, usuario_id):
        return self.cuentas.get(usuario_id)

    def perspectiva(self, vault_id, personaje_id):
        return self.perspectivas.get(personaje_id)

    def sujetos(self, vault_id, ambito_id):
        return Sujetos(tuple(i for i, p in self.perspectivas.items() if p and p.ambito_id == ambito_id),
                       tuple((i, i) for i, c in self.cuentas.items() if c.acceso == AccesoBoveda.miembro))


def servicio(almacen, accesos=None, **kw):
    registro: list = []
    s = ServicioLectura(almacen, accesos or Accesos(), registro.append, reloj=lambda: T, **kw)
    s.registro = registro
    return s


P1_, P2_ = P1.ambito_id, P2.ambito_id
_NIVEL = {"secreto", "correccion", "cerrado", "tardio"}
_DE_P1 = {"p1", "personal", "rev_ana", "rev_bruno", "rev_grupo", "futuro", "sesion9"}
#: lector -> (usuario, selección, partes que no puede ver y de las que nada debe notar)
LECTORES = {
    "ana": (usr("jugador"), Seleccion(personaje_id=ANA), _NIVEL | {"futuro", "p2", "rev_bruno", "obra", "sesion9"}),
    "ana en la sesión 2": (usr("jugador"), Seleccion(personaje_id=ANA, sesiones={P1_: 2}),
                           _NIVEL | {"futuro", "p2", "rev_ana", "rev_bruno", "obra", "sesion9"}),
    "bruno": (usr("jugador"), Seleccion(personaje_id=BRUNO), _NIVEL | {"futuro", "p2", "rev_ana", "obra", "sesion9"}),
    "jugador sin personaje": (usr("jugador"), Seleccion(ambito_id=P1_),
                              _NIVEL | {"futuro", "p2", "personal", "rev_ana", "rev_bruno", "rev_grupo", "sesion9"}),
    "otra partida": (usr("otra"), Seleccion(ambito_id=P2_), _NIVEL | _DE_P1),
    "directora de P1": (usr("director"), Seleccion(ambito_id=P1_), _NIVEL | {"p2", "rev_ana"}),
    "directora de P2": (usr("director2"), Seleccion(ambito_id=P2_), _NIVEL | _DE_P1),
    "miembro sin partida": (usr("miembro"), Seleccion(), _NIVEL | _DE_P1 | {"p2"}),
    "administradora": (usr("admin"), Seleccion(), _NIVEL | _DE_P1 | {"p2"}),
    "anónimo": (None, Seleccion(), _NIVEL | _DE_P1 | {"p2"}),
    "dirección general": (usr("general"), Seleccion(ambito_id=P1_), {"p2", "rev_ana"}),
}
#: Quitar lo revelado sin quitar la revelación no es posible: van juntos.
for _n, (_u, _s, _o) in LECTORES.items():
    assert "personal" not in _o or {"rev_ana", "rev_bruno", "rev_grupo"} <= _o

__all__ = [n for n in dir() if not n.startswith("__")]
