"""Revision 1 del motor: lo descubierto se VE en el visor.

El alta de una entidad escribe `entity_subtype` (clase fina, conocida o
descubierta) y `attributes` (datos literales del texto); la arista de una
relacion generica lleva `relation_label`. Sin estas proyecciones el visor
mostraria solo "Concepto" o "relacionado con" y lo descubierto quedaria oculto.
"""
from app.serializers import serialize_edge, serialize_node


def test_el_subtipo_acompana_al_tipo():
    nodo = serialize_node({"id": "n1", "type": "Faction", "entity_subtype": "Family"})
    assert nodo["subtype"] == "Family"
    assert "Family" in nodo["type_label"]


def test_sin_subtipo_el_tipo_de_siempre():
    nodo = serialize_node({"id": "n1", "type": "Faction"})
    assert nodo["subtype"] == ""
    assert "·" not in nodo["type_label"]
    assert serialize_node({"id": "n1", "type": "Faction", "entity_subtype": "Other"})[
        "type_label"] == nodo["type_label"]


def test_los_atributos_se_publican():
    nodo = serialize_node({"id": "n1", "type": "Character",
                           "attributes": ["edad: cuarenta años", " "]})
    assert nodo["attributes"] == ["edad: cuarenta años"]
    assert serialize_node({"id": "n2"})["attributes"] == []


def test_la_etiqueta_de_la_relacion_generica_nombra_la_arista():
    from app.providers import neo4j_provider

    class Rel:
        element_id = "r1"
        type = "RELATED_TO"
        start_node = None
        end_node = None

        def __init__(self, props):
            self._props = props

        def get(self, key, default=None):
            return self._props.get(key, default)

        def items(self):
            return self._props.items()

        def keys(self):
            return self._props.keys()

        def __getitem__(self, key):
            return self._props[key]

        def __iter__(self):
            return iter(self._props)

    convertir = getattr(neo4j_provider, "_rel_to_dict")
    arista = convertir(Rel({"relation_label": "mentor_de"}), "a", "b")
    assert arista["label"] == "mentor de"
    assert serialize_edge(arista)["label"] == "mentor de"
    sin = convertir(Rel({}), "a", "b")
    assert sin["label"] == ""
