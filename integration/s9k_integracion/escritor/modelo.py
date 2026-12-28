"""Modelo del grafo canónico: etiquetas, referencias entre registros y claves internas.

Conjunto CERRADO y con el prefijo `ESPACIO_CANONICO`: es lo único que se interpola en
Cypher (Neo4j no admite etiquetas como parámetro); todo valor viaja como parámetro.
Las relaciones del grafo son una proyección de las propiedades de referencia: se declaran
aquí una vez y el plan las deriva, de modo que nunca divergen de los registros.

Idea de esquema (identidad única por bóveda, restricciones declaradas en un solo sitio) de
`legacy/v3/data-engine/app/knowledge_v3/writer/schema.py@v3-archivada`; no se hereda su
identidad ni su semántica de aceptación.
"""
from __future__ import annotations

import hashlib

BOVEDA = "S9KBoveda"
AMBITO = "S9KAmbito"
SESION = "S9KSesion"
GRUPO = "S9KGrupo"
MEMBRESIA = "S9KMembresia"
DOCUMENTO = "S9KDocumento"
FRAGMENTO = "S9KFragmento"
EVIDENCIA = "S9KEvidencia"
ENTIDAD = "S9KEntidad"
NOMBRE = "S9KNombre"                      # nombre preferido y alias: un elemento por texto y ámbito
DESCRIPCION = "S9KDescripcion"            # todas las que den las fuentes; cuál se enseña se elige al leer
AFIRMACION = "S9KAfirmacion"
APOYO = "S9KApoyo"                        # (afirmación, evidencia) con la afirmación original del lote
EVENTO = "S9KEvento"
PARTICIPACION = "S9KParticipacion"
EQUIVALENCIA = "S9KEquivalencia"          # dos entidades que siguen separadas
CONTRADICCION = "S9KContradiccion"
CLASIFICACION = "S9KClasificacion"        # historial: solo se añade
PROPUESTA = "S9KPropuesta"
REVELACION = "S9KRevelacion"
CONCESION = "S9KConcesion"                # solo se añade
REVOCACION = "S9KRevocacion"              # solo se añade
CORRECCION = "S9KCorreccion"
BLOQUEO_FUSION = "S9KBloqueoFusion"       # una persona separó este par: el motor no lo vuelve a fundir
CLAVE_HISTORICA = "S9KClaveHistorica"     # clave con que la ingesta conoce una afirmación y que ya no es la suya
AVISO = "S9KAviso"                        # una fuente nueva tiene otro nivel que lo publicado: solo para quien clasifica
MIGRACION = "S9KMigracion"                # quién migró las claves, por qué y con qué resultado: solo se añade
RECIBO = "S9KRecibo"
TEXTO = "S9KTexto"                        # huellas del texto de un fragmento (mismo id): `ocultacion`
LOTE = "S9KLote"                          # el lote tal como llegó, sin textos: permite reclasificar su documento

ETIQUETAS: tuple[str, ...] = (
    BOVEDA, AMBITO, SESION, GRUPO, MEMBRESIA, DOCUMENTO, FRAGMENTO, EVIDENCIA, ENTIDAD, NOMBRE, DESCRIPCION,
    AFIRMACION, APOYO, EVENTO, PARTICIPACION, EQUIVALENCIA, CONTRADICCION, CLASIFICACION, PROPUESTA, REVELACION,
    CONCESION, REVOCACION, CORRECCION, BLOQUEO_FUSION, CLAVE_HISTORICA, AVISO, MIGRACION,
    RECIBO, LOTE, TEXTO)

#: Llevan en `cambio_revision` la última que las creó o cambió: por ella se sabe si alguien las ha tocado desde que se miraron.
SELLADAS = (SESION, GRUPO, MEMBRESIA, PROPUESTA)
#: Contabilidad del documento para no recorrerlo entero con cada lote (`repaso`): cambiarla no cambia lo que ve nadie.
DE_REPASO = ("confirmados", "repasado", "por_repasar", "con_oculto")
#: Su id lleva la revisión que los crea: no pueden existir ya, y si existieran la unicidad del almacén revertiría la orden.
SIN_MIRAR = frozenset({CLASIFICACION, PARTICIPACION})

#: Lo que hay que ver para leer una cita. Llevan en `cerrada_en` la revisión de la última orden que las cerró; 0, si la última las devolvió al
#: nivel de su fuente (`citas`). Las demás piezas llevan solo ese 0; y las que no tienen apoyos, en `propio_de_su_fuente`, lo que las restringía.
#: `nivel_al_llegar`: el que les dio su fuente, si por lo que alguien cerró después ya no se deduce de `niveles_origen`.
DE_UNA_CITA = frozenset({DOCUMENTO, FRAGMENTO, EVIDENCIA})
#: Registros que solo se añaden: el borrador rechaza cualquier cambio posterior.
SOLO_SE_ANADEN = frozenset({CLASIFICACION, CONCESION, REVOCACION, MIGRACION, RECIBO, LOTE, TEXTO})

#: propiedad de referencia -> (tipo de relación, etiqueta de destino). La propiedad puede ser una lista.
REFERENCIAS: dict[str, dict[str, tuple[str, str]]] = {
    AMBITO: {"padre_id": ("S9K_DENTRO_DE", AMBITO)},
    SESION: {"ambito_id": ("S9K_EN_AMBITO", AMBITO)},
    GRUPO: {"ambito_id": ("S9K_EN_AMBITO", AMBITO)},
    MEMBRESIA: {"grupo_id": ("S9K_DE_GRUPO", GRUPO), "personaje_id": ("S9K_DE_PERSONAJE", ENTIDAD)},
    DOCUMENTO: {"ambito_id": ("S9K_EN_AMBITO", AMBITO)},
    FRAGMENTO: {"document_id": ("S9K_FRAGMENTO_DE", DOCUMENTO)},
    EVIDENCIA: {"chunk_id": ("S9K_CITA_DE", FRAGMENTO)},
    ENTIDAD: {"ambito_id": ("S9K_EN_AMBITO", AMBITO), "fusionada_en": ("S9K_FUSIONADA_EN", ENTIDAD),
              "evidencias": ("S9K_RESPALDADA_POR", EVIDENCIA)},
    NOMBRE: {"titular_id": ("S9K_NOMBRA", ENTIDAD), "evidencias": ("S9K_RESPALDADA_POR", EVIDENCIA)},
    DESCRIPCION: {"titular_id": ("S9K_DESCRIBE", ENTIDAD), "evidencias": ("S9K_RESPALDADA_POR", EVIDENCIA)},
    AFIRMACION: {"separada_de": ("S9K_SEPARADA_DE", AFIRMACION), "ambito_id": ("S9K_EN_AMBITO", AMBITO), "sujeto_id": ("S9K_SUJETO", ENTIDAD),
                 "objeto_id": ("S9K_OBJETO", ENTIDAD), "precisa_a": ("S9K_PRECISA", AFIRMACION),
                 "unida_a": ("S9K_UNIDA_A", AFIRMACION)},
    APOYO: {"afirmacion_id": ("S9K_APOYA", AFIRMACION), "evidencia_id": ("S9K_USA_EVIDENCIA", EVIDENCIA)},
    EVENTO: {"entidad_id": ("S9K_ES_EVENTO", ENTIDAD), "lugar_id": ("S9K_LUGAR", ENTIDAD),
             "evidencias": ("S9K_RESPALDADA_POR", EVIDENCIA)},
    PARTICIPACION: {"evento_id": ("S9K_EN_EVENTO", EVENTO), "entidad_id": ("S9K_PARTICIPANTE", ENTIDAD),
                    "afirmacion_id": ("S9K_SUSTENTADA_POR", AFIRMACION),
                    "evidencias": ("S9K_RESPALDADA_POR", EVIDENCIA)},
    EQUIVALENCIA: {"entidades": ("S9K_EQUIPARA", ENTIDAD), "evidencias": ("S9K_RESPALDADA_POR", EVIDENCIA)},
    CONTRADICCION: {"afirmaciones": ("S9K_CONTRAPONE", AFIRMACION), "evidencias": ("S9K_RESPALDADA_POR", EVIDENCIA)},
    CONCESION: {"revelacion_id": ("S9K_CONCEDIDA_POR", REVELACION)},
    REVOCACION: {"concesion_id": ("S9K_REVOCA", CONCESION)},
    PROPUESTA: {"revelacion_id": ("S9K_RESUELTA_EN", REVELACION)},
}

#: Propiedades por las que se puede buscar (además de `id`). `True` = la propiedad es una lista.
BUSQUEDAS: dict[str, dict[str, bool]] = {
    AMBITO: {"padre_id": False},
    SESION: {"ambito_id": False},
    GRUPO: {"ambito_id": False},
    MEMBRESIA: {"grupo_id": False, "ambito_id": False},
    FRAGMENTO: {"document_id": False, "texto_huella": False},
    EVIDENCIA: {"clave_cita": False, "document_id": False, "cita_huella": False},
    LOTE: {"documentos": True},
    NOMBRE: {"titular_id": False, "elemento_clave": False, "evidencias": True},
    DESCRIPCION: {"titular_id": False, "elemento_clave": False},
    AFIRMACION: {"clave_logica": False, "clave_sin_tiempo": False, "referidos": True, "clave_logica_version": False,
                 "unida_a": False},
    APOYO: {"afirmacion_id": False, "document_id": False, "afirmacion_origen_id": False},
    EVENTO: {"entidad_id": False, "referidos": True},
    PARTICIPACION: {"evento_id": False, "entidad_id": False, "afirmacion_id": False},
    EQUIVALENCIA: {"clave_par": False, "entidades": True, "entidades_ingesta": True},
    CONTRADICCION: {"afirmaciones": True},
    CLASIFICACION: {"elemento_clave": False},
    ENTIDAD: {"ambito_id": False, "fusionada_en": False},
    CORRECCION: {"vale_para": True},
    BLOQUEO_FUSION: {"entidades": True},
    CLAVE_HISTORICA: {"clave_logica_version": False, "registro_id": False, "referidos": True},
    PROPUESTA: {"session_id": False},
    REVELACION: {"base_id": False, "revoca_a": False},
    CONCESION: {"elemento_clave": False, "revelacion_id": False},
    AVISO: {"elemento_clave": False, "ambito_id": False},
}

#: Unicidades además de (vault_id, id). La clave lógica incluye bóveda y ámbito en su material.
UNICAS: dict[str, tuple[tuple[str, ...], ...]] = {
    AFIRMACION: (("clave_logica",),),
    SESION: (("ambito_id", "orden"),),
    EQUIVALENCIA: (("clave_par",),),
}


#: Versión de lo que el escritor guarda de cada pieza (`S9KBoveda.formato`, puesta con la primera escritura y nunca después).
#: Súbela cuando se dependa de un dato que lo ya publicado no tenga: lo escrito con otra versión solo se puede leer. También si cambia
#: una clave por la que la ingesta reconoce lo publicado. 3: clave propia de las notas, y qué registro se clasificó o se reveló. 4: los
#: apoyos de cada equivalencia y de cada descripción (`niveles`), y todas las descripciones. 5: los apoyos que tenía cada pieza antes y
#: después de cada corrección (`apoyos_calculados_*`), y lo que cada cita de una afirmación sostiene por sí sola, con sus palabras.
#: 6: qué abrió quien decidió el nivel de una pieza o la reveló (`nivel_abierto`, `CONCESION.niveles`); sin ello, ninguno de sus apoyos.
#: 7: los apoyos de cada acontecimiento, y su lugar y su fecha siempre aparte (`detalle_de`), con los suyos. 8: para qué piezas, de las que
#: entonces eran una, vale lo que alguien decide nombrando a otra (`CORRECCION.vale_para`, `fundidas`). 9: las palabras con que se reveló un
#: hecho (`CONCESION.palabras`; sin ellas, a quien ya no alcance ninguna de sus fuentes no se le dice nada), qué fuentes dicen cada papel y
#: cada contradicción (`dicho_por`) y los apoyos de cada nombre. 10: el de quien no tiene acontecimientos con apoyos. 11:
#: `CORRECCION.vale_para` también dice para qué hechos vale lo que alguien decide sobre otro del que son parte.
FORMATO = 11

#: Lo que se sostiene en sus apoyos: su nivel es el de ellos (`niveles`). Las afirmaciones los llevan en sus `APOYO`; las demás, en ellas.
CON_APOYOS = (EQUIVALENCIA, DESCRIPCION, AFIRMACION, EVENTO)
#: Las clases de las que una pieza puede pasar a ser parte de otra, y dónde consta de cuál. Lo que alguien cierra o retira mientras lo es vale
#: también para ella cuando vuelve: de entidades y hechos se ocupa `fundidas`; de equivalencias, `equivalencias.cerradas_mientras`.
#: La prueba que lo comprueba (`test_lo_cerrado_siendo_uno_vale_para_todo_lo_que_era_parte_de_otra_pieza`) solo ve las clases que se unen al
#: fundir dos entidades que tienen piezas de esa clase, y que dejan de estar vigentes al unirse. No ve una clase nueva sin piezas en ese ejemplo,
#: ni la que se una por otro camino (al editar, al trasladar) o sin cambiar de estado: esa hay que añadirla aquí a mano.
SE_UNEN = {ENTIDAD: "fusionada_en", AFIRMACION: "unida_a", EQUIVALENCIA: "absorbida_en"}
#: Las que siguen siendo dos registros, pero se leen como uno mientras lo son sus entidades: con su lugar y su fecha, también `fundidas`.
SE_LEEN_JUNTAS = (EVENTO,)
#: Las demás que alguien puede cerrar nombrándolas: cada una es siempre ella.
NUNCA_SE_UNEN = (DOCUMENTO, FRAGMENTO, EVIDENCIA, NOMBRE, DESCRIPCION)
#: Llevan apoyos, y por tanto qué abrió quien decidió su nivel (`nivel_abierto`). El de un nombre no sale aún de ellos: dicen qué citas ve cada uno.
SE_ABREN = (*CON_APOYOS, NOMBRE)


def huella(*partes: str | None) -> str:
    """Id interno determinista de un registro que no tiene id en el contrato."""
    return hashlib.sha256("\x1f".join("" if p is None else p for p in partes).encode("utf-8")).hexdigest()[:40]
