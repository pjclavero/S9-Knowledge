"""Lectores reales de un lote (B02.4, revisión de 070490f4, decisión A del organizador).

Quién ve qué no se repite en el motor: se pregunta a `s9k_contrato.web.decidir_visibilidad` (la misma decisión que
usan el escritor, la API y la web) con contextos de lector sintéticos:

- miembro de la bóveda que no pertenece a la partida, sin y con `ver_referencia`; y la bóveda pública;
- jugador de la partida, sin y con `ver_referencia`;
- con personaje activo, uno por cada documento de personaje o grupo del lote, con una concesión sobre lo de ese
  documento (E1: cada documento restringido aproxima lo concedido); sin permisos (N4, sin referencia);
- usuario: el jugador (sin y con referencia) más su propio documento;
- quien dirige: `dirigir` con cada combinación de `ver_referencia`, `ver_secreto` y `ver_futuro`, y concesiones sobre
  todo lo de grupo y personaje de su ámbito (DO-17), nunca lo de usuario;
- quien clasifica: todos los permisos de contenido y `clasificar` (lo único que ve `pendiente_clasificacion`).

Cada átomo (una pieza del lote o una entidad publicada) es (nivel, documento destinatario, ámbito). Cada lector da el
conjunto de átomos que ve; las vistas son los conjuntos distintos y no vacíos. Como mucho 14 + P + 2·U lectores (P
documentos de personaje o grupo, U de usuario) y, tras quitar los repetidos, normalmente muchos menos."""
from __future__ import annotations

from datetime import datetime, timezone

from s9k_contrato.comun import AMBITOS_PARTICULARES, ElementoRef, NivelAmbito, NivelVisibilidad, TipoElemento
from s9k_contrato.ids import ambito_raiz, derive_id
from s9k_contrato.publicacion import Beneficiario, Concesion, TipoBeneficiario, concesion_id
from s9k_contrato.web import (AccesoBoveda, ContextoLector, EstadoElemento, Permiso, TopeSesion,
                              decidir_visibilidad)

_RESTRINGIDOS = {"personaje", "grupo"}
_FECHA = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _cadena(vault: str, ambito) -> tuple[str, list[str], dict]:
    raiz = ambito_raiz(vault)
    if ambito is None or ambito.ambito_id == raiz:
        return raiz, [], {}
    previos = [a for a in ambito.cadena if a != raiz]
    niveles = {a: NivelAmbito.campana for a in previos}
    niveles[ambito.ambito_id] = ambito.nivel
    return ambito.ambito_id, [raiz, *previos], niveles


def vistas_de_lectores(vault: str, ambito, atomos: dict[str, tuple]) -> list[frozenset]:
    """`atomos[x] = (nivel | None, destinatario, ámbito | None)`. Devuelve las vistas (conjuntos de átomos que ve
    algún lector), distintas y no vacías, de menos a más átomos."""
    activo, previos, niveles = _cadena(vault, ambito)
    cadena = [*previos, activo]
    raiz = ambito_raiz(vault)
    pertenencias = [a for a in cadena if niveles.get(a) in AMBITOS_PARTICULARES]
    topes = {a: TopeSesion(estado="no_aplica") for a in cadena}

    def nivel_ambito(a):
        return NivelAmbito.boveda if a == raiz else niveles.get(a)

    # Los átomos con el mismo (nivel, destinatario, ámbito) los ve el mismo lector: se decide una vez por clave.
    claves = {x: (None if nivel_de(n) is None else str(nivel_de(n)), d or "", a if a in cadena else activo)
              for x, (n, d, a) in atomos.items()}
    ref = {k: ElementoRef(tipo=TipoElemento.entidad, id=derive_id("ent", vault, "lector", *map(str, k)))
           for k in set(claves.values())}
    rev = derive_id("rev", vault, "lector")

    def concesion(x, benef: Beneficiario) -> Concesion:
        return Concesion(concesion_id=concesion_id(rev, ref[x], benef), vault_id=vault, ambito_id=activo,
                         elemento=ref[x], beneficiario=benef, revelacion_id=rev, registrada_en=_FECHA)

    def estado(k, benef: Beneficiario | None, que) -> EstadoElemento:
        nivel, dest, amb = k
        conc = [concesion(k, benef)] if benef is not None and dest and que(nivel, dest) else []
        return EstadoElemento(elemento=ref[k], vault_id=vault, ambito_id=amb, nivel_ambito=nivel_ambito(amb),
                              nivel=nivel, concesiones=conc)

    def ve(ctx: ContextoLector, benef=None, que=lambda n, d: False) -> frozenset:
        vistas_k = {k for k in ref if decidir_visibilidad(estado(k, benef, que), ctx).visible}
        return frozenset(x for x in atomos if claves[x] in vistas_k)

    def lector(nombre: str, **kw) -> ContextoLector:
        return ContextoLector(vault_id=vault, usuario_id=derive_id("usr", vault, "lector", nombre),
                              ambito_activo_id=activo, cadena_ambitos=previos, niveles_ambito=niveles, topes=topes,
                              **kw)
    vistas: list[frozenset] = []
    con_ref = ({Permiso.ver_referencia}, set())
    for p in con_ref:                                           # miembro sin pertenencia a la partida
        vistas.append(ve(lector("miembro", acceso_boveda=AccesoBoveda.miembro, permisos_por_ambito={raiz: set(p)})))
    vistas.append(ve(ContextoLector(vault_id=vault, acceso_boveda=AccesoBoveda.publico, ambito_activo_id=activo,
                                    cadena_ambitos=previos, niveles_ambito=niveles, topes=topes)))
    for p in con_ref:                                           # jugador
        vistas.append(ve(lector("jugador", acceso_boveda=AccesoBoveda.miembro, pertenencias=pertenencias,
                                permisos_por_ambito={raiz: set(p)})))
    docs = sorted({(n, d) for n, d, _ in claves.values() if d and n is not None})
    for n, d in docs:
        if n in _RESTRINGIDOS:                                  # personaje activo: lo concedido de su documento
            pj = derive_id("ent", vault, "personaje", d)
            vistas.append(ve(lector("pj-" + d, acceso_boveda=AccesoBoveda.miembro, pertenencias=pertenencias,
                                    personaje_activo_id=pj),
                             Beneficiario(tipo=TipoBeneficiario.personaje, id=pj),
                             lambda n2, d2, d=d: d2 == d))
        elif n == "usuario":                                    # usuario: el jugador más su propio documento
            for p in con_ref:
                u = lector("usr-" + d, acceso_boveda=AccesoBoveda.miembro, pertenencias=pertenencias,
                           permisos_por_ambito={raiz: set(p)})
                vistas.append(ve(u, Beneficiario(tipo=TipoBeneficiario.usuario, id=u.usuario_id),
                                 lambda n2, d2, d=d: d2 == d))
    extra = (Permiso.ver_referencia, Permiso.ver_secreto, Permiso.ver_futuro)
    for k in range(8):                                          # quien dirige: cada combinación de permisos
        p = {Permiso.dirigir, *(x for i, x in enumerate(extra) if k >> i & 1)}
        u = lector("director", acceso_boveda=AccesoBoveda.miembro, pertenencias=pertenencias,
                   permisos_por_ambito={raiz: p})
        vistas.append(ve(u, Beneficiario(tipo=TipoBeneficiario.usuario, id=u.usuario_id),
                         lambda n2, d2: str(n2) in _RESTRINGIDOS))
    u = lector("clasifica", acceso_boveda=AccesoBoveda.miembro, pertenencias=pertenencias,
               permisos_por_ambito={raiz: {Permiso.dirigir, *extra, Permiso.clasificar}})
    vistas.append(ve(u, Beneficiario(tipo=TipoBeneficiario.usuario, id=u.usuario_id),
                     lambda n2, d2: str(n2) in _RESTRINGIDOS))
    return sorted({v for v in vistas if v}, key=lambda v: (len(v), sorted(v)))


def madres(vistas: list[frozenset]) -> dict[frozenset, list[frozenset]]:
    """Madres de cada vista: las vistas estrictamente contenidas en ella que no lo están en otra contenida."""
    out = {}
    for V in vistas:
        sub = [W for W in vistas if W < V]
        out[V] = [W for W in sub if not any(W < Z for Z in sub)]
    return out


def nivel_de(n) -> NivelVisibilidad | None:
    return None if n is None or str(n) == "pendiente_clasificacion" else NivelVisibilidad(n)
