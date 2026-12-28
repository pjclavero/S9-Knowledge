"""Ejecución del escritor: Cypher parametrizado y cerrado (sin servidor) y Neo4j real (esquema,
atomicidad, concurrencia y proyección de relaciones). Los casos funcionales se ejecutan en ambos
almacenes desde `test_escritor.py`."""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from escritor_almacen_neo4j import abrir_puerto, almacen_neo4j
from escritor_fabrica import CAMPANA, P1, RAIZ, V, Lote, Reloj, ent
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import ESPACIO_CANONICO, RESERVADOS_GRAPHITI
from s9k_integracion.escritor import EscritorCanonico, migrar_claves, modelo as M, preparar_esquema, reclasificar_ambito
from s9k_integracion.escritor.estado import Borrador, Enlace, Plan, _enlaces
from s9k_integracion.escritor.lectura import cadena_del_catalogo
from s9k_integracion.escritor.neo4j_almacen import (
    TIPOS_RELACION,
    AlmacenNeo4j,
    EscrituraIncoherente,
    EsquemaIncompleto,
    _presentes,
    _Transaccion,
    comprobar_esquema,
    definiciones_esquema,
    migrar,
)

from test_escritor import corregir

VENENO = "x'}) DETACH DELETE n //"


# ----------------------------------------------------------------- sin servidor
class PuertoGrabador:
    """Registra cada sentencia; responde como un grafo vacío que acepta todas las filas."""

    def __init__(self, esquema=True) -> None:
        self.sentencias: list[tuple[str, dict]] = []
        self.esquema = [{"name": n, "type": "UNIQUENESS" if clase == "unica" else "RANGE", "labelsOrTypes": list(e), "properties": list(p)}
                        for n, (clase, e, p) in definiciones_esquema().items()] if esquema else []

    def _ejecutar(self, q, p):
        self.sentencias.append((q, p))
        if q.startswith("SHOW"):
            return self.esquema
        return [{"n": len(p["filas"])}] if "filas" in p else []

    def escribir(self, trabajo):
        return trabajo(self._ejecutar)

    leer = escribir


def _lote_con_veneno():
    l = Lote(nivel="partida")
    e = l.frase(f"Ana dice {VENENO}")
    l.afirma(l.entidad(f"Ana {VENENO}", e), "dice", VENENO, e)
    return l


def test_cypher_sin_datos_interpolados_y_siempre_por_boveda():
    puerto = PuertoGrabador()
    r = EscritorCanonico(AlmacenNeo4j(puerto), Reloj()).publish(*_lote_con_veneno().lote())
    datos = [q for q, _ in puerto.sentencias if not q.startswith("SHOW")]
    assert r.state == "publicado" and any("CREATE (n:S9KAfirmacion)" in q for q in datos)
    for q in datos:
        assert "DETACH" not in q and V not in q and "Ana" not in q and "'" not in q and '"' not in q
        assert "$boveda" in q or "CREATE (n:" in q
    creados = [f for q, p in puerto.sentencias if "CREATE (n:" in q for f in p["filas"]]
    assert creados and all(f["vault_id"] == V for f in creados)


def test_todo_el_plan_se_ejecuta_solo_en_su_boveda():
    puerto = PuertoGrabador()
    plan = Plan(V, cambiar={M.AFIRMACION: [("a", {"clave_logica": "k", "nivel": None})]},
                enlazar=[Enlace("S9K_SUJETO", M.AFIRMACION, "a", M.ENTIDAD, "e")],
                desenlazar=[Enlace("S9K_SUJETO", M.AFIRMACION, "a", M.ENTIDAD, "x")])
    puerto.escribir(lambda ejecutar: _Transaccion(ejecutar, V).ejecutar(plan))
    qs = [q for q, _ in puerto.sentencias]
    puerto.leer(lambda ejecutar: _Transaccion(ejecutar, V).listar(M.ENTIDAD))
    assert ["REMOVE" in qs[0], "SET n +=" in qs[1], "DELETE r" in qs[2], "MERGE (a)" in qs[3], len(qs)] == [True] * 4 + [4]
    for q, p in puerto.sentencias:                                # un filtro por cada nodo que se casa
        assert q.count("vault_id = $boveda") == q.count("MATCH (n:") + q.count("MATCH (a:") + q.count("MATCH (b:") > 0
        assert p["boveda"] == V
    with pytest.raises(EscrituraIncoherente):
        _Transaccion(puerto._ejecutar, "otra").ejecutar(plan)


def test_etiquetas_y_relaciones_son_un_conjunto_cerrado_y_propio():
    assert all(e.startswith(ESPACIO_CANONICO) for e in [*M.ETIQUETAS, *TIPOS_RELACION])
    assert not RESERVADOS_GRAPHITI & {*M.ETIQUETAS, *TIPOS_RELACION}
    tx = _Transaccion(lambda q, p: [], V)
    for f in (lambda: tx.leer("S9KEntidad) DETACH DELETE (n", ["x"]), lambda: tx.buscar(M.ENTIDAD, "id = 1 OR n.x", ["x"])):
        with pytest.raises((ValueError, KeyError)):
            f()


def test_sin_esquema_no_se_escribe_y_un_efecto_parcial_se_rechaza():
    puerto = PuertoGrabador(esquema=False)
    with pytest.raises(EsquemaIncompleto):
        EscritorCanonico(AlmacenNeo4j(puerto), Reloj()).publish(*_lote_con_veneno().lote())
    assert all(q.startswith("SHOW") for q, _ in puerto.sentencias)
    # El mismo nombre sobre otra propiedad no protege nada: cuenta como que falta.
    puerto = PuertoGrabador()
    falsa = next(d for d in puerto.esquema if d["name"] == "s9kafirmacion_clave_logica_unico")
    falsa["properties"] = ["nivel"]
    with pytest.raises(EsquemaIncompleto, match="s9kafirmacion_clave_logica_unico"):
        comprobar_esquema(puerto)
    tx = _Transaccion(lambda q, p: [{"n": 0}] if "filas" in p else [], V)
    b = Borrador(tx)
    b.crear(M.GRUPO, "g", nombre="x")
    with pytest.raises(EscrituraIncoherente):
        tx.ejecutar(b.plan())


def test_en_una_transaccion_cada_cosa_se_pide_una_vez_y_se_ve_lo_planificado():
    publicado = [{"id": i, "vault_id": V, "titular_id": t} for i, t in (("n1", "a"), ("n2", "b"))]
    pedidas = []

    def ejecutar(q, p):
        pedidas.append(p)
        return [{"p": r} for r in publicado if not p.get("valores") or r["titular_id"] in p["valores"]]
    b = Borrador(_Transaccion(ejecutar, V))

    def de(*titulares):
        return [r["id"] for r in b.buscar(M.NOMBRE, "titular_id", titulares)]
    assert de("a") == ["n1"] and de("a") == ["n1"] and de("a", "b") == ["n1", "n2"]
    assert [p["valores"] for p in pedidas] == [["a"], ["b"]]                # solo lo que aún no se había pedido
    b.crear(M.NOMBRE, "n3", titular_id="a")
    b.cambiar(M.NOMBRE, "n1", titular_id="b")
    assert de("a") == ["n3"] and de("b") == ["n1", "n2"]
    assert [r["id"] for r in b.listar(M.NOMBRE)] == ["n1", "n2", "n3"]
    n = len(pedidas)
    assert b.nodo(M.NOMBRE, "otro") is None and de("c") == [] and len(b.listar(M.NOMBRE)) == 3
    assert len(pedidas) == n                                                 # leída entera, no hay nada más que pedir


# ----------------------------------------------------------------- Neo4j real
@pytest.fixture
def real():
    yield from almacen_neo4j()


def test_migracion_repetible_y_detecta_lo_que_falta():
    puerto, nombre = abrir_puerto(), "s9kafirmacion_clave_logica_unico"
    try:
        assert migrar(puerto) == []
        puerto.escribir(lambda ej: ej(f"DROP CONSTRAINT {nombre}", {}))
        with pytest.raises(EsquemaIncompleto, match=nombre):
            comprobar_esquema(puerto)
        puerto.escribir(lambda ej: ej(f"CREATE CONSTRAINT {nombre} FOR (n:S9KAfirmacion) REQUIRE n.otra IS UNIQUE", {}))
        with pytest.raises(EsquemaIncompleto, match=nombre):      # existe, pero no es la que protege
            comprobar_esquema(puerto)
        puerto.escribir(lambda ej: ej(f"DROP CONSTRAINT {nombre}", {}))
        assert migrar(puerto) == [nombre]
    finally:                                                 # el esquema es el de toda la sesión: se deja completo
        if nombre not in _presentes(puerto):
            puerto.escribir(lambda ej: ej(f"DROP CONSTRAINT {nombre} IF EXISTS", {}))
        migrar(puerto)


@pytest.mark.parametrize("hay", ["nada", "lo de otros"])
def test_la_orden_prepara_el_esquema_sin_tocar_lo_de_otros(real, monkeypatch, capsys, hay):
    """De punta a punta por su `main`: en un servidor vacío, y en uno con nodos y esquema ajenos, también con el id de esta bóveda."""
    puerto, nombre = real.puerto, "s9kafirmacion_clave_logica_unico"
    monkeypatch.setenv("S9K_NEO4J_URL", os.environ["S9K_NEO4J_PRUEBAS_URL"])
    monkeypatch.delenv("S9K_NEO4J_CLAVE_FICHERO", raising=False)

    def orden():
        return preparar_esquema.main([]), json.loads(capsys.readouterr().out)

    def ajeno():
        return puerto.leer(lambda ej: [*ej("MATCH (n:Ajena) RETURN properties(n) AS p, COUNT { (n)--() } AS r ORDER BY n.id", {}),
                                       *ej("SHOW CONSTRAINTS YIELD name, labelsOrTypes, properties WHERE name = 'ajena_unica' "
                                           "RETURN name, labelsOrTypes, properties", {})])
    try:
        for n in definiciones_esquema():
            puerto.escribir(lambda ej, n=n: ej(f"DROP {'CONSTRAINT' if n.endswith('_unico') else 'INDEX'} {n} IF EXISTS", {}))
        if hay == "lo de otros":
            puerto.escribir(lambda ej: ej("CREATE CONSTRAINT ajena_unica FOR (n:Ajena) REQUIRE n.id IS UNIQUE", {}))
            puerto.escribir(lambda ej: ej("CREATE (:Ajena {id: $v, vault_id: $v})-[:AJENA]->(:Ajena {id: 'x', vault_id: $v})", {"v": V}))
        antes = ajeno()
        assert len(antes) == (3 if hay == "lo de otros" else 0)
        assert orden() == (0, {"creado": sorted(definiciones_esquema())})
        assert orden() == (0, {"creado": []})
        l = Lote()
        l.entidad("Ana", l.frase("Ana acecha"))
        assert EscritorCanonico(AlmacenNeo4j(puerto), Reloj()).publish(*l.lote()).state == "publicado"
        assert ajeno() == antes
        puerto.escribir(lambda ej: ej(f"DROP CONSTRAINT {nombre}", {}))
        puerto.escribir(lambda ej: ej(f"CREATE CONSTRAINT {nombre} FOR (n:Ajena) REQUIRE n.otra IS UNIQUE", {}))
        rc, dicho = orden()
        assert rc == 1 and dicho["error"] == "esquema_incompleto" and nombre in dicho["mensaje"] and ajeno() == antes
    finally:                                                 # el esquema es el de toda la sesión: se deja completo
        for n in ("ajena_unica", nombre):
            puerto.escribir(lambda ej, n=n: ej(f"DROP CONSTRAINT {n} IF EXISTS", {}))
        migrar(puerto)


def test_el_servidor_impide_duplicar_una_clave_logica(real):
    q = "CREATE (n:S9KAfirmacion {vault_id: $v, id: $i, clave_logica: 'k'})"
    real.puerto.escribir(lambda ej: ej(q, {"v": V, "i": "a"}))
    with pytest.raises(Exception, match="(?i)already exists"):
        real.puerto.escribir(lambda ej: ej(q, {"v": V, "i": "b"}))


def test_una_orden_rechazada_en_una_boveda_nueva_no_deja_nada(real):
    l = Lote(ambito=P1, nivel="partida")
    l.entidad("Ana", l.frase("Ana acecha"))
    assert EscritorCanonico(real, Reloj()).publish(*l.lote()).state == "rechazado"      # ámbito sin registrar
    assert real.volcado(V) == {}


def test_dos_publicaciones_simultaneas_de_lo_mismo_no_duplican(real):
    esc = EscritorCanonico(real, Reloj())
    lotes = []
    for n in range(6):
        l = Lote(f"l{n}", doc=f"d{n}")
        e = l.frase("Ana vive en Bruma")
        l.afirma(l.entidad("Ana", e), "vive_en", l.entidad("Bruma", e), e)
        lotes.append(l.lote())
    with ThreadPoolExecutor(6) as ex:
        recibos = list(ex.map(lambda x: esc.publish(*x), lotes))
    assert sorted(r.claims_written for r in recibos) == [0, 0, 0, 0, 0, 1]
    assert sorted(r.graph_revision for r in recibos) == [1, 2, 3, 4, 5, 6]
    v = real.volcado(V)
    assert len([1 for e, _ in v if e == M.AFIRMACION]) == 1 and len([1 for e, _ in v if e == M.APOYO]) == 6


def test_las_relaciones_del_grafo_son_las_de_los_registros_tras_fusionar_y_deshacer(real):
    esc = EscritorCanonico(real, Reloj())
    l = Lote()
    e = l.frase("Ana y Anita viven en Bruma")
    ana, anita, bruma = l.entidad("Ana", e), l.entidad("Anita", e), l.entidad("Bruma", e)
    c = l.afirma(anita, "vive_en", bruma, e)
    l.afirma(ana, "vive_en", bruma, e)
    esc.publish(*l.lote())

    def coherente():
        esperados = {(x.de_etiqueta, x.de, x.tipo, x.a_etiqueta, x.a) for (et, _), r in real.volcado(V).items() for x in _enlaces(et, r)}
        assert real.enlaces() == esperados
    coherente()
    corregir(esc, "fusionar", [anita], {"superviviente": ana, "revela_identidad": True})
    coherente()
    assert not any(t == "S9K_SUJETO" and b == ent("Anita") for _, _, t, _, b in real.enlaces())
    corregir(esc, "deshacer", [anita], undo_of=derive_id("cor", V, "fusionar", "1"))
    coherente()
    assert (M.AFIRMACION, c, "S9K_SUJETO", M.ENTIDAD, anita) in real.enlaces()


def test_catalogo_y_lectura_en_una_sola_transaccion(real):
    esc = EscritorCanonico(real, Reloj())
    for a in (RAIZ, CAMPANA, P1):
        assert esc.registrar_ambito(a, "x", "direccion").state == "publicado"
    cadena, _ = real.leer_con(V, lambda tx: cadena_del_catalogo(Borrador(tx), P1.ambito_id))
    assert cadena == P1.cadena


@pytest.mark.parametrize("modo", ["simular", "ejecutar"])
def test_las_ordenes_de_administracion_se_conectan_por_entorno(real, monkeypatch, tmp_path, capsys, modo):
    """Las dos órdenes, de punta a punta por su `main`, contra el servidor de pruebas."""
    e = EscritorCanonico(real, Reloj())
    for a in (RAIZ, CAMPANA, P1):
        e.registrar_ambito(a, "x", "d")
    l = Lote(nivel="partida")
    c = l.frase("Dora canta")
    l.afirma(l.entidad("Dora", c), "canta", "bien", c)
    e.publish(*l.lote())
    monkeypatch.setenv("S9K_NEO4J_URL", os.environ["S9K_NEO4J_PRUEBAS_URL"])
    monkeypatch.delenv("S9K_NEO4J_CLAVE_FICHERO", raising=False)
    firma = ["--boveda", V, "--autor", "dirección", "--motivo", "prueba"]
    ordenes = [(migrar_claves, []), (reclasificar_ambito, ["--documento", l.doc, "--destino", P1.ambito_id])]
    for orden, propios in ordenes:
        antes = real.volcado(V)
        assert orden.main([*firma, *propios]) == 0
        simulado = json.loads(capsys.readouterr().out)
        assert simulado["simulada"] and real.volcado(V) == antes
        if modo == "ejecutar":
            assert orden.main([*firma, *propios, "--ejecutar", "--huella", simulado["huella"]]) == 0
            hecho = json.loads(capsys.readouterr().out)
            assert not hecho["simulada"] and hecho["huella"] == simulado["huella"]
    movido = real.volcado(V)[(M.DOCUMENTO, l.doc)]["ambito_id"] == P1.ambito_id
    assert movido == (modo == "ejecutar")
    abierta = tmp_path / "clave"
    abierta.write_text("x", encoding="utf-8")
    abierta.chmod(0o644)
    monkeypatch.setenv("S9K_NEO4J_CLAVE_FICHERO", str(abierta))
    with pytest.raises(SystemExit, match="solo por su dueño"):
        migrar_claves.main(firma)
