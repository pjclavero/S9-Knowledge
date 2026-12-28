"""El idioma del documento, que decide con qué modelo se analiza."""
import pytest

from s9k_integracion.idioma import detectar_idioma


@pytest.mark.parametrize("texto,idioma", [
    ("El puerto abre al alba y los guardias cierran la puerta por la noche.", "es"),
    ("The gates open at dawn and the guards close them when it is dark.", "en"),
    ("Les portes s'ouvrent à l'aube et les gardes les ferment dans la nuit. C'est ainsi.", "fr"),
    ("", "es"), ("Roma 1999", "es"),
])
def test_idioma_del_documento(texto, idioma):
    assert detectar_idioma(texto) == idioma
