"""Calibración de las garantías de las rondas 2-4 con mutaciones (no forma parte de la suite).

Copia `integration/` y `contracts/` a un directorio temporal, aplica UNA
mutación cada vez sobre la copia (el árbol del repositorio no se toca), ejecuta
solo las pruebas que deben detectarla y exige que se pongan rojas. La línea
base (sin mutación) debe estar verde. Uso:

    python integration/herramientas/calibrar_mutaciones.py [PREFIJO …]

Con prefijos (p. ej. `K`) solo se aplican las mutaciones cuyo id empieza por ellos.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
T_PRIV = "tests/test_privacidad_multiproveedor.py"
T_PRES = "tests/test_presupuesto_comprobacion.py"
T_ORIG = "tests/test_origenes.py"
T_OCR = "tests/test_ocr.py"
T_ORD = "tests/test_orden_lectura.py"
T_PROV = "tests/test_proveedores_evaluacion.py"
T_REAN = "tests/test_reanudacion.py"
T_REC = "tests/test_recursos.py"
T_FAS = "tests/test_fases.py"
T_VIG = "tests/test_vigilancia.py"
T_NEG = "tests/test_negativos_gold.py"
T_EMB = "tests/test_embeddings_busqueda.py"
T_GUA = "tests/test_guarda.py"
T_CU = "tests/test_carga_unica.py"
T_EXT = "tests/test_externos_coste.py"
T_EST = "tests/test_estructura.py"
NEG = "../herramientas/negativos_gold.py"

# La regla «sin caída automática a externos» vive en ProveedorTrazado (P4); el
# filtro equivalente de construir_proveedores solo anota y evita instanciar: su
# mutación no cambia el comportamiento observable y no se calibra (comprobado).
# (id, garantía, fichero, texto original, texto mutado, pruebas que deben fallar)
MUTACIONES = [
    ("P1", "externos no habilitados no reciben datos", "politica.py",
     "        if not self.externos_permitidos:\n            return \"externos_no_habilitados_en_el_despliegue\"\n", "", T_PRIV),
    ("P2", "privado exige autorización expresa", "politica.py",
     "and cfg.provider_id not in self.privado_autorizado", "and False", T_PRIV),
    ("P3", "reservado nunca a externos (contrato)", "politica.py",
     "        if not puede_enviar(privacy, cfg):", "        if not cfg.enabled:", T_PRIV),
    ("P4", "sin caída automática a externos", "trazas.py",
     "[o for o in resto if o.cfg.local]", "list(resto)", T_PRIV),
    ("P5", "el externo aplica la política antes de conectar", "externos.py",
     "        self._comprobar(request.privacy)\n", "", T_PRIV),
    ("P6", "la carga con credencial no sale", "seguridad.py",
     "    if n:\n        raise SecretoEnCarga", "    if False:\n        raise SecretoEnCarga", T_PRIV),
    ("P7", "el lookup recorta contexto más restrictivo", "busqueda.py",
     "        if not self.filtrar_privacidad:\n            return c, False", "        return c, False", T_PRIV),
    ("P8", "credencial cifrada con dato asociado", "credenciales.py",
     "asociado.encode(\"utf-8\"))\n    return _PREFIJO", "b\"\")\n    return _PREFIJO", T_PRIV),
    ("C1", "una fase con llamadas rechazadas por presupuesto nunca queda completa", "comprobacion.py",
     "    if rechazadas_por_presupuesto:\n        defectos = []", "    if False:\n        defectos = []", T_PRES),
    ("C2", "el rechazo por presupuesto es distinguible y reintentable", "errores.py",
     '    codigo = "presupuesto_agotado"\n    retryable = True', '    codigo = "presupuesto_agotado"\n    retryable = False',
     T_PRES),
    ("B1", "al agotarse no se envía la llamada", "trazas.py",
     "            if self.agotado or self.consumido_s >= self.tope_s or estimado > self.restante_s:",
     "            if False:", T_PRES),
    ("B2", "la carga en frío no cuenta como inferencia", "trazas.py",
     "            self.consumido_s += max(0.0, inferencia_s)", "            self.consumido_s += max(0.0, inferencia_s + carga_s)", T_PRES),
    ("B3", "inferencia = prompt_eval + eval (no total)", "generacion.py",
     "inferencia = prefill + salida if (prefill or salida) else max(0.0, total - carga)", "inferencia = total", T_PRES),
    ("B4", "num_ctx 8192 fijo en la comprobación", "comprobacion.py", "NUM_CTX = 8192", "NUM_CTX = 4096", T_PRES),
    ("I1", "el id del documento no depende de la raíz", "origenes.py",
     "id_documento(vault_id, rel)", "id_documento(vault_id, str(b.carpeta / rel))", T_ORIG),
    ("I2", "desconexión no es borrado", "origenes.py",
     "Cambio(vault, d, r, EstadoDocumento.no_disponible", "Cambio(vault, d, r, EstadoDocumento.borrado", T_ORIG),
    # Ronda 3 (OCR)
    ("O1", "página sin texto nativo = escaneada", "paginas_pdf.py",
     "    if m.caracteres_nativos < MIN_CARACTERES_NATIVOS:\n", "    if False:\n", T_OCR),
    ("O2", "imagen apreciable en página con texto = mixta", "paginas_pdf.py",
     "            regiones.append(c)", "            pequenas += 1", T_OCR),
    ("O3", "fondo a página completa bajo texto abundante no es mixta", "paginas_pdf.py",
     "        elif c.area >= COBERTURA_DE_FONDO and m.caracteres_nativos > TEXTO_RESIDUAL_MAX:", "        elif False:", T_OCR),
    ("O4", "la línea OCR conserva su página", "documentos.py",
     "self.tramos.append(TramoPagina(base + a, base + b, pagina, ocr=ocr,",
     "self.tramos.append(TramoPagina(base + a, base + b, None if ocr else pagina, ocr=ocr,", T_OCR),
    ("O5", "caja de la región proyectada sobre la página", "ocr.py",
     "caja = Caja(region.x + x / ancho * region.w, region.y + y / alto * region.h,",
     "caja = Caja(x / ancho * region.w, y / alto * region.h,", T_OCR),
    ("O6", "caja de imagen en coordenadas de pantalla (y hacia abajo)", "paginas_pdf.py",
     "    return u, 1.0 - v\n", "    return u, v\n", T_OCR),
    ("O7", "mixta: el OCR solo añade lo que no está en el texto nativo", "documentos.py",
     "                lineas = filtrado.conservadas\n", "", T_OCR),
    ("O8", "no duplicación geométrica (línea OCR sobre palabras nativas)", "paginas_pdf.py",
     "if (cajas and solapada_con_nativo(linea.caja, cajas)) or", "if False or", T_OCR),
    ("O9", "no duplicación textual (línea entera con erratas)", "paginas_pdf.py",
     "or (nativas and linea_repetida(linea.texto, nativas)):", "or False:", T_OCR),
    ("O10", "un fragmento no mezcla texto nativo y OCR", "fragmentacion.py",
     " and not cruza:", ":", T_OCR),
    ("O11", "el offset_map enlaza cada línea con su región", "fragmentacion.py",
     "region_id=(regiones or {}).get(region) if region else None,", "region_id=None,", T_OCR),
    ("O12", "suelo de confianza por línea", "ocr.py",
     " or conf < confianza_minima:", ":", T_OCR),
    ("O13", "reanudación por página", "ocr.py",
     "        if self.dir is None:\n            return None\n        f = self.dir",
     "        if True:\n            return None\n        f = self.dir", T_OCR),
    # Ronda 4: orden de lectura por columnas (nativo y OCR) y cabeceras/pies.
    ("R1", "columnas por huecos de la proyección en x", "orden_lectura.py",
     "huecos = [h for h in _huecos(lineas, contenido) if _apoyado(lineas, h)]", "huecos = []", T_ORD),
    ("R2", "pocas líneas que cruzan no anulan el hueco", "orden_lectura.py",
     "tope = int(CRUCES_MAXIMOS * len(lineas))", "tope = 0", T_ORD),
    ("R3", "los medianiles se buscan de menos a más cubiertos (viñetas al borde)", "orden_lectura.py",
     "    for nivel in sorted({c for c in cubierta if c <= tope}):", "    for nivel in [tope]:", T_ORD),
    ("R4", "un blanco horizontal a todo el ancho separa secciones", "orden_lectura.py",
     "if len(grupos) > 1:", "if False:", T_ORD),
    ("R5", "una tabla se lee por filas", "orden_lectura.py",
     "if parece_tabla(columnas, bordes):", "if False:", T_ORD),
    ("R6", "texto a columnas con medianil ancho no es tabla", "orden_lectura.py",
     " and cortas", "", T_ORD),
    ("R7", "cabeceras y pies fuera del texto", "orden_lectura.py",
     "        if (en_franja(e) and (es_numero_de_pagina(e.texto) or _firma(e.texto) in repetidas)) \\\n",
     "        if False \\\n", T_ORD),
    ("R10", "los medianiles limpios mandan sobre los cruzados", "orden_lectura.py",
     "    if limpios:\n        huecos = limpios\n", "    if False:\n        huecos = limpios\n", T_ORD),
    ("R11", "sin medianil global, se parte por el mayor blanco", "orden_lectura.py",
     "mitades = _partir_por_el_mayor_blanco(lineas)", "mitades = None", T_ORD),
    ("R12", "un índice a columnas no es una tabla", "orden_lectura.py",
     "    if max(len(c) for c in columnas) > FILAS_MAXIMAS_TABLA:\n        return False\n", "", T_ORD),
    ("R13", "el corte horizontal se mide en pasos de línea, no en altura de caja", "orden_lectura.py",
     "corta = e.y0 > fondo and e.y0 - techo >= CORTE_HORIZONTAL * paso",
     "corta = e.y0 - fondo >= 1.5 * median(alturas)", T_ORD),
    ("T1", "el titulillo con folio de una página suelta sale del cuerpo", "orden_lectura.py",
     "                or es_titulillo_con_folio(e, id(e) in extremos):", "                or False:", T_ORD),
    ("T2", "solo la línea extrema puede ser titulillo", "orden_lectura.py",
     "    return (extremo and (e.y1", "    return (True and (e.y1", T_ORD),
    ("T3", "una línea en minúsculas con un año no es titulillo", "orden_lectura.py",
     "and _mayusculas(_CIFRAS.sub(\"\", t)) >= 0.7)", ")", T_ORD),
    ("T4", "el título interior se marca", "orden_lectura.py",
     "    res.titulos = titulos_interiores(cuerpo, h)", "    res.titulos = []", T_ORD),
    ("T5", "el título interior va en su propio párrafo", "orden_lectura.py",
     "                     or id(e) in ids_titulos or id(anterior) in ids_titulos)", "                     )", T_ORD),
    ("R14", "la procedencia registra el extractor orden-lectura-v2", "documentos.py",
     "extractor=EXTRACTOR_ORDEN if orden_por_columnas and (con_cajas or hay_ocr) else None)", "extractor=None)", T_ORD),
    ("R8", "el texto nativo se ordena por cajas", "documentos.py",
     "con_cajas = lineas_nativas(pdftotext, ruta, paginas) if (orden_por_columnas and pdftotext) else {}",
     "con_cajas = {}", T_ORD),
    ("R9", "el OCR se ordena con el mismo algoritmo", "documentos.py",
     "                if orden_por_columnas:\n", "                if False:\n", T_ORD),
    # Ronda 4: selección de proveedores (evaluación local, NVIDIA de la V3) y traza de Ollama.
    ("V1", "modo evaluación: ningún externo recibe nada", "politica.py",
     "        if self.modo_evaluacion:\n            return \"modo_evaluacion_solo_local\"\n", "", T_PROV),
    ("V2", "modo evaluación: ni se instancia el externo", "proveedores.py",
     "if not c.local and politica.modo_evaluacion:", "if False:", T_PROV),
    ("V3", "la comprobación B5 es una evaluación local", "comprobacion.py",
     "politica=PoliticaSalida(modo_evaluacion=True)", "politica=PoliticaSalida()", T_PROV),
    ("V4", "NVIDIA de la V3 se importa deshabilitado", "importacion_v3.py",
     "local=False, enabled=False,", "local=False, enabled=True,", T_PROV),
    ("V5", "NVIDIA de la V3 sin datos privados", "importacion_v3.py",
     "priority=200, allows_private_data=False,", "priority=200, allows_private_data=True,", T_PROV),
    ("V6", "la clave de la V3 va al almacén cifrado, no a la configuración", "importacion_v3.py",
     "\"modelos_revision\": modelos,", "\"modelos_revision\": modelos, \"clave\": e.get(\"S9K_NVIDIA_API_KEY\"),", T_PROV),
    # Coordinador de recursos y proceso único de modelos (orden del propietario del 20-12, §4)
    ("K1", "no se supera la capacidad de las tareas pesadas", "recursos.py",
     '        if sum(r.mib for r in e["reservas"]) + x.mib > self.capacidad_mib:\n            return False\n', "", T_REC),
    ("K2", "lo que las reservas vivas aún pueden crecer se descuenta", "recursos.py",
     "        crecimiento = sum(max(0, r.mib - self.rss([p for p, _ in r.procesos])) for r in e[\"reservas\"])",
     "        crecimiento = 0", T_REC),
    ("K3", "la memoria real (MemAvailable) decide la admisión", "recursos.py",
     "        return self.memoria() - crecimiento - self.margen_mib >= x.mib", "        return True", T_REC),
    ("K4", "la reserva de un proceso muerto se libera sola", "recursos.py",
     '        e["reservas"] = [x for x in e["reservas"] if x not in muertas]\n', "", T_REC),
    ("K5", "una petición en cola de un proceso muerto no bloquea", "recursos.py",
     '        e["cola"] = [x for x in e["cola"] if self._viva(x)]\n', "", T_REC),
    ("K6", "la reserva se libera si el trabajo falla", "recursos.py",
     "            yield t\n        finally:\n            self.liberar(t)", "            yield t\n        finally:\n            pass", T_REC),
    ("K7", "sin inanición: pasado el plazo nadie adelanta a la primera", "recursos.py",
     "            if mia is not cabeza and self.reloj() - cabeza.desde >= self.max_adelanto_s:", "            if False:", T_REC),
    ("K8", "una reserva que nunca cabe se rechaza al pedirla", "recursos.py",
     "        if mib > self.capacidad_mib:\n", "        if False:\n", T_REC),
    ("K9", "el hijo muere con el envoltorio", "recursos.py",
     '        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)   # PR_SET_PDEATHSIG', "        pass", T_REC),
    ("K11", "los modelos se cargan una sola vez", "servicio_modelos.py",
     "        if self._modelos is None:", "        if True:", T_REC),
    ("K12", "el proceso de modelos ocioso cede la memoria a quien espera", "servicio_modelos.py",
     "                    if ocioso >= self.ceder_s and self.coordinador.hay_espera_bloqueada(ticket):", "                    if False:", T_REC),
    # Separación Stanza / modelo generativo (orden del propietario del 20-12, §2 y §3)
    ("F1", "Stanza espera mientras el modelo del producto está cargado", "recursos.py",
     "        if t.usa_stanza and not t.usa_llm and self.motivo_llm():", "        if False:", T_FAS),
    ("F2", "sin saber el estado de Ollama, Stanza espera", "recursos.py",
     '            return f"estado_de_ollama_desconocido: {type(exc).__name__}"', "            return None", T_FAS),
    ("F3", "un modelo ajeno no bloquea con la regla del producto", "recursos.py",
     'if self.bloquean_stanza == "cualquiera" or m["name"] in self.modelos_producto]', "]", T_FAS),
    ("F4", "Stanza no entra con una fase LLM viva", "recursos.py",
     "        if t.usa_stanza and any(TIPOS[r.tipo].usa_llm for r in e[\"reservas\"]):\n            return True\n", "", T_FAS),
    ("F5", "la fase LLM no entra con Stanza viva", "recursos.py",
     "        if t.usa_llm and any(TIPOS[r.tipo].usa_stanza for r in e[\"reservas\"]):\n            return True\n", "", T_FAS),
    ("F6", "no se libera un modelo que ya estaba cargado", "fases.py",
     "    if modelo in presente_al_inicio:\n", "    if False:\n", T_FAS),
    ("F7", "no se libera si otro cliente lo usó después", "fases.py",
     "    if abs(_instante(actual[\"expires_at\"]) - (fin_ultima_llamada + keep_alive_s)) > tolerancia_s:", "    if False:", T_FAS),
    ("F8", "no se libera con otra fase LLM activa", "fases.py",
     "    if otras_fases_llm:\n", "    if False:\n", T_FAS),
    ("F9", "la fase 2 no puede cargar Stanza", "comprobacion.py",
     '        os.environ.pop("S9K_STANZA_DIR", None)', "        pass", T_FAS),
    ("F10", "un grupo ya analizado no se reanaliza", "comprobacion.py",
     "        if ruta.exists():\n", "        if False:\n", T_FAS),
    ("F11", "la fase 2 usa el análisis guardado", "comprobacion.py",
     "            pre = almacen_llm.analisis(chunks, *_config_linguistica(motor)) if almacen_llm else None", "            pre = None", T_FAS),
    ("F12", "los intermedios de un trabajo incompleto se conservan", "fases.py",
     '    out["intermedios"] = (cerrar_almacen(a.almacen, a.retener_intermedios_s) if estado_trabajo == "completo"',
     '    out["intermedios"] = (cerrar_almacen(a.almacen, a.retener_intermedios_s) if True', T_FAS),
    ("F13", "solo se borra lo marcado y vencido", "fases.py",
     '        if d.is_dir() and m.exists() and json.loads(m.read_text())["borrar_desde"] <= ahora:', "        if d.is_dir():", T_FAS),
    # Vigilancia previa a cada operación pesada (orden del propietario del 20-12, §4)
    ("W1", "sin señal fresca del vigilante no se admite nada pesado", "vigilancia.py",
     '        if not vigilada and self.sin_vigilancia != "conservador":', "        if False:", T_VIG),
    ("W2", "la señal caducada no cuenta como vigilancia", "vigilancia.py",
     "    if edad > max_edad_s or edad < -30:", "    if False:", T_VIG),
    ("W3", "PSI de memoria del hipervisor suspende", "vigilancia.py",
     '            if h.get("psi_memoria_some_avg10", 0) >= g("psi_memoria"):', "            if False:", T_VIG),
    ("W4", "histéresis: se reanuda solo tras estable_s", "vigilancia.py",
     '                if ahora - estado["estable_desde"] >= u.estable_s:', "                if True:", T_VIG),
    ("W5", "producción no sana suspende", "vigilancia.py",
     '            if prod != "ok":', "            if False:", T_VIG),
    ("W6", "enfriamiento tras Stanza antes de la fase LLM", "recursos.py",
     '        if t.usa_llm and ahora - e["fin_familia"].get("stanza", float("-inf")) < enfr:', "        if False:", T_VIG),
    ("W7", "el enfriamiento hacia Stanza cuenta desde que el modelo se ve descargado", "recursos.py",
     '            e["fin_familia"]["llm"] = self.reloj()\n            return True', "            return True", T_VIG),
    ("W8", "sin vigilancia, una operación pesada a la vez", "recursos.py",
     '        if not vigilada and any(TIPOS[r.tipo].pesada for r in e["reservas"]):', "        if False:", T_VIG),
    ("W9", "señales locales ilegibles bloquean", "vigilancia.py",
     '        susp = self._condiciones(loc, vig, "suspender") + ([err] if err else [])', '        susp = self._condiciones(loc, vig, "suspender")', T_VIG),
    ("W10", "robo de CPU suspende", "vigilancia.py",
     '        if loc.get("robo_cpu_pct", 0) >= g("robo_cpu"):', "        if False:", T_VIG),
    ("W11", "en producción la vigilancia es obligatoria", "recursos.py",
     '        kw["vigilancia"] = vigilancia.desde_entorno()', "        pass", T_VIG),
    ("X1", "una fase interrumpida se relanza sola", "fases.py",
     "        for intento in range(2 if unica else reintentos + 1):", "        for intento in range(1):", T_FAS),
    ("X2", "una fase sin terminar no da el trabajo por completo", "fases.py",
     '        if not _terminada(informe[fase]["rc"], informe[fase]["resumen"]):', "        if False:", T_FAS),
    ("X3", "la fase 2 se reanuda con las respuestas guardadas", "fases.py",
     '"--reanudacion", str(almacen / "llm"), ', "", T_FAS),
    ("S1", "el análisis guardado se separa por ámbito y clasificación", "fases.py",
     "                                 *_reutilizacion(c)[2:]]).encode())", "                                 ]).encode())", T_FAS),
    ("S2", "el punto de control de respuestas se separa por ámbito y clasificación", "trazas.py",
     "            cabeza.append(self.contexto)", "            pass", T_FAS),
    ("S3", "los fragmentos declaran el ámbito y la clasificación", "fragmentacion.py",
     "            ambito=ambito, session_id=ses, session_order=session_order,\n            visibilidad_documental=visibilidad_documental,\n",
     "", T_FAS),
    ("Q1", "nunca una partida hermana ni fuera de la cadena", "busqueda.py",
     "    if c.ambito_id not in {alcance.ambito_id, *alcance.cadena}:", "    if False:", T_EMB),
    ("Q2", "nada más restrictivo que el lote", "busqueda.py",
     '    return comparar_restriccion(nivel, alcance.nivel_lote) in ("menor", "igual")', "    return True", T_EMB),
    ("Q3", "sin alcance solo raíz y general", "busqueda.py",
     "        return c.ambito_id == ambito_raiz(vault_id) and nivel == NivelVisibilidad.general", "        return True", T_EMB),
    ("Q4", "lo no clasificado nunca", "busqueda.py",
     "    if nivel in _SIN_CLASIFICAR:\n        return False\n", "", T_EMB),
    ("Q5", "lote en cuarentena solo general", "busqueda.py",
     "        return nivel == NivelVisibilidad.general\n    return comparar", "        return True\n    return comparar", T_EMB),
    ("Q6", "filtro antes de la vía textual", "busqueda.py",
     "        for eid in (part.orden[i] for i in permitidas):", "        for eid in part.orden:", T_EMB),
    ("Q7", "filtro antes de la vía semántica", "busqueda.py",
     "            corpus = self._vectores(part)[permitidas]", "            corpus = self._vectores(part)", T_EMB),
    ("Q8", "get respeta el alcance", "busqueda.py",
     "\n                and en_alcance(part.candidatos[i], vault_id, alcance)]", "]", T_EMB),
    ("Q9", "la candidata devuelve su privacidad", "busqueda.py",
     '"privacy": self._priv(part, c.entity_id)})', "})", T_EMB),
    ("Q10", "alcance de otra bóveda rechazado", "busqueda.py",
     "    if alcance.vault_id != vault_id:", "    if False:", T_EMB),
    ("Q11", "el motor recibe el ámbito y el nivel del lote", "comprobacion.py",
     "                                ambito=ambito, nivel_lote=nivel_lote,\n                                config_snapshot_id=snapshot",
     "                                config_snapshot_id=snapshot", T_PRES),
    ("Q12", "nivel de candidata sin clasificar = pendiente", "comprobacion.py",
     "    if not niveles or any(n is None for n in niveles):", "    if not niveles:", T_FAS),
    ("Q13", "un lote no mezcla ámbitos", "comprobacion.py", "    if len(ambitos) > 1:", "    if False:", T_FAS),
    ("G1", "salida distinta de 0 = denegado", "vigilancia.py", "    if rc != 0:", "    if False:", T_GUA),
    ("G2", "la guarda se ejecuta sin shell", "vigilancia.py", "proc = subprocess.run(args,",
     "proc = subprocess.run(orden, shell=True,", T_GUA),
    ("G3", "tiempo agotado = denegado", "vigilancia.py",
     '"permitido": False, "motivo": "guarda_tiempo_agotado"', '"permitido": True, "motivo": "guarda_tiempo_agotado"', T_GUA),
    ("G4", "orden inexistente = denegado", "vigilancia.py",
     '"permitido": False, "motivo": f"guarda_no_ejecutable', '"permitido": True, "motivo": f"guarda_no_ejecutable', T_GUA),
    ("G5", "la guarda es una condición de la vigilancia", "vigilancia.py",
     '        if guarda["configurada"] and not guarda["permitido"]:', "        if False:", T_GUA),
    ("G7", "guarda antes de cada petición generativa", "recursos.py",
     "        guarda_acotada(que, vigente=vigente,", "        (lambda *a, **k: 0.0)(que, vigente=vigente,", T_GUA),
    ("G8", "guarda antes de consultar o descargar en Ollama", "recursos.py", "        exigir_guarda()", "        pass", T_GUA),
    ("G9", "la vigilancia real lee la guarda del entorno", "vigilancia.py",
     "guarda=os.environ.get(VARIABLE_GUARDA) or None)", "guarda=None)", T_GUA),
    ("G10", "corte de Ollama = pausa y repetición, no fallo", "generacion.py",
     "                except (SinConexion, ErrorServidor) as exc:", "                except (ZeroDivisionError,) as exc:", T_GUA),
    ("G11", "un corte a mitad de respuesta se reconoce", "generacion.py",
     "        except (ConnectionError, http.client.HTTPException) as exc:",
     "        except (ZeroDivisionError,) as exc:", T_GUA),
    ("G12", "al menos 60 s entre reintentos", "generacion.py",
     "    pausa_sin_conexion_s: float = PAUSA_S", "    pausa_sin_conexion_s: float = 1.0", T_GUA),
    ("G13", "guarda antes de cargar Stanza", "comprobacion.py",
     '    with carga_pesada(familia, f"motor {especificacion}"):', "    if True:", T_GUA),
    ("G14", "sin fichero de señal, la guarda basta", "vigilancia.py",
     '            vigilada = bool(guarda["configurada"] and guarda["permitido"])', "            vigilada = False", T_GUA),
    ("G15", "con señal y guarda se exigen las dos", "vigilancia.py",
     '            vigilada = bool(vig["fresca"]) and (not guarda["configurada"] or bool(guarda["permitido"]))',
     '            vigilada = bool(vig["fresca"]) or bool(guarda["permitido"])', T_GUA),
    ("G16", "una denegación vale 60 s y un permiso 15 s", "vigilancia.py",
     '        vigencia = VIGENCIA_PERMITIDO_S if previa[1]["permitido"] else VIGENCIA_DENEGADO_S',
     "        vigencia = VIGENCIA_PERMITIDO_S", T_GUA),
    ("G17", "plazo de la guarda: 120 s por defecto", "vigilancia.py", "PLAZO_GUARDA_S = 120.0", "PLAZO_GUARDA_S = 5.0", T_GUA),
    ("E1", "el vigía aborta el proceso de Stanza", "recursos.py", "        motivo = vigia()", "        motivo = None", T_FAS),
    ("E2", "la fase 1 se vigila con la guarda", "fases.py",
     'vigia = vigia_guarda if fase == "fase1" and os.environ.get(VARIABLE_GUARDA) else None', "vigia = None", T_FAS),
    ("E3", "SIGTERM en la fase LLM = pausa ordenada", "comprobacion.py",
     "        signal.signal(signal.SIGTERM, _pausar)", "        pass", T_FAS),
    ("E4", "una pausa no se reintenta", "fases.py",
     "            if rc in (SALIDA_ABORTADA_POR_VIGIA, SALIDA_PAUSA):", "            if rc == SALIDA_ABORTADA_POR_VIGIA:", T_FAS),
    ("E5", "el PID queda en la carpeta de resultados", "comprobacion.py",
     '        a.fichero_pid.write_text(f"{os.getpid()}\\n")', "        pass", T_FAS),
    ("E6", "la pausa sale con su código", "comprobacion.py", "        os._exit(SALIDA_PAUSA)", "        os._exit(1)", T_FAS),
    ("U1", "carga única: sin el modelo residente no se envía", "generacion.py",
     "        return motivo_no_residente(cargados, self.conexion.model, self.conexion.num_ctx)", "        return None", T_CU),
    ("U2", "contexto distinto = no residente", "recursos.py", '    if m.get("context_length") != num_ctx:', "    if False:", T_CU),
    ("U3", "menos de 60 s de vida = no residente", "recursos.py", "    if queda < margen_s:", "    if queda < 0:", T_CU),
    ("U4", "corte o 5xx = parada final", "generacion.py", "                    if unica:     # conexión",
     "                    if False:     # conexión", T_CU),
    ("U5", "un 5xx se reconoce", "generacion.py", "            if exc.code >= 500:", "            if exc.code >= 600:", T_CU),
    ("U6", "emergencia de la guarda = parada inmediata", "recursos.py", '        if clase == "emergencia":',
     "        if False:", T_CU),
    ("U7", "ambigua persistente = parada tras una espera", "recursos.py",
     '        if clase == "ambigua" and ambigua_previa:', "        if False:", T_CU),
    ("U8", "pausa por la guarda acotada a 20 min", "recursos.py", "PAUSA_GUARDA_MAX_S = 20 * 60.0",
     "PAUSA_GUARDA_MAX_S = 30 * 60.0", T_CU),
    ("U9", "tras cada espera se comprueba la residencia", "generacion.py",
     "tras_pausa=self._exigir_residencia if unica else None", "tras_pausa=None", T_CU),
    ("U10", "el tope cuenta la llamada que murió en curso", "trazas.py", '            if d.get("en_curso_desde"):',
     "            if False:", T_CU),
    ("U11", "solo el SIGKILL permite relanzar", "fases.py", "    if rc != -signal.SIGKILL:", "    if rc >= 0:", T_CU),
    ("U12", "el SIGKILL debe estar registrado con ese PID", "fases.py", "    if not re.search(rf",
     "    if False and re.search(rf", T_CU),
    ("U13", "como mucho un relanzamiento", "fases.py", "    if relanzados >= 1:", "    if relanzados >= 2:", T_CU),
    ("U14", "la parada final no se relanza", "fases.py", "                if motivo:", "                if False:", T_CU),
    ("U15", "la fase 2 recibe el modo de carga única", "fases.py",
     '*(["--carga-unica"] if unica else [])', "*([])", T_CU),
    ("E7", "el vigía de Stanza consulta sin pausa", "recursos.py",
     "        resto = max(intervalo_s, espaciado_min_s - (time.monotonic() - t0))",
     "        resto = max(2.0, espaciado_min_s - (time.monotonic() - t0))", T_FAS),
    ("E8", "por defecto, sin intervalo entre consultas", "fases.py", "intervalo_guarda_s: float = 0.0",
     "intervalo_guarda_s: float = 10.0", T_FAS),
    ("L1", "el tope de coste rechaza antes de enviar", "externos.py",
     "            if self.gastado_eur + estimado > self.tope_eur:", "            if False:", T_EXT),
    ("L2", "se cobra el coste real", "externos.py", "            self.gastado_eur += real", "            self.gastado_eur += 0.0", T_EXT),
    ("L3", "el gasto se conserva entre ejecuciones", "externos.py",
     "        if self.libro is not None and self.libro.exists():", "        if False:", T_EXT),
    ("L4", "un externo sin límite de coste no se usa", "proveedores.py",
     "            if not c.local:      # un externo sin límite", "            if False:      # un externo sin límite", T_EXT),
    ("L5", "la generación externa reserva antes de enviar", "externos.py",
     "        estimado = (self.coste.reservar(", "        estimado = (0.0 if True else self.coste.reservar(", T_EXT),
    ("M1", "casilla marcada o sin marcar según el PDF", "estructura.py",
     "            texto = SIN_MARCAR if estado is None or str(estado) in _APAGADO else MARCADA",
     "            texto = MARCADA", T_EST),
    ("M2", "un widget hereda tipo y valor de su campo", "estructura.py",
     '        campo = _obj(campo.get("/Parent")) if "/Parent" in campo else None', "        campo = None", T_EST),
    ("M3", "los campos llegan al texto del documento", "documentos.py",
     "                campos = lineas_de_formulario(reader.pages[n - 1])", "                campos = []", T_EST),
    ("M4", "muchas líneas dudosas = revisión humana", "estructura.py",
     "    if media < REVISION_SI_MEDIA_MENOR or fraccion > FRACCION_DUDOSA_MAX:",
     "    if media < REVISION_SI_MEDIA_MENOR:", T_EST),
    ("M5", "confianza media baja = releer a más resolución", "estructura.py",
     "    elif media < RELEER_SI_MEDIA_MENOR and (dpi or 0) < DPI_RELECTURA:", "    elif False:", T_EST),
    ("M6", "la caja del campo sale de su /Rect", "estructura.py",
     "caja_de_ctm([abs(x1 - x0), 0.0, 0.0, abs(y1 - y0),", "caja_de_ctm([abs(y1 - y0), 0.0, 0.0, abs(x1 - x0),", T_EST),
    ("D1", "se puede lanzar una sola fase", "fases.py",
     "        if solo_fase is not None and FASES[solo_fase] != fase:", "        if False:", T_FAS),
    ("D2", "D2 puede no descargar el modelo", "fases.py",
     '*(["--liberar-llm"] if liberar_llm else [])', '"--liberar-llm"', T_FAS),
    ("D3", "fase LLM sin análisis se niega", "comprobacion.py", "        if sin:", "        if False:", T_FAS),
    ("D4", "sin análisis no se reintenta", "fases.py", "            if rc == SALIDA_SIN_ANALISIS:", "            if False:", T_FAS),
    ("D5", "salida propia para el análisis ausente", "comprobacion.py",
     "sys.exit(SALIDA_SIN_ANALISIS if isinstance(exc, AnalisisAusente) else 2)", "sys.exit(2)", T_FAS),
    ("D6", "modo real sin guarda ni señal no empieza", "fases.py",
     '    return ("sin_proteccion:', '    return None and ("sin_proteccion:', T_FAS),
    ("D7", "la fase LLM no puede cargar Stanza", "comprobacion.py",
     '        os.environ.pop("S9K_STANZA_DIR", None)', "        pass", T_FAS),
    ("D8", "la fase LLM no espera por tener el modelo ya cargado", "recursos.py",
     "        if t.usa_stanza and not t.usa_llm and self.motivo_llm():", "        if self.motivo_llm():", T_FAS),
    ("N1", "un triple negativo afirmado como hecho se marca violado", NEG,
     '                fila["estado"] = "violado" if hits else', '                fila["estado"] = "no_violado" if hits else', T_NEG),
    ("N2", "la relación atribuida o negada no viola un negativo", NEG,
     'factuales = [c for c in claims if c.polarity.value == "afirmativa" and _factual(c)]', "factuales = claims", T_NEG),
    ("N3", "dos entidades del gold en una predicha = fusión", NEG,
     "if a in gs and b in gs]", "if a in gs and b in gs and len(gs) > 2]", T_NEG),
    ("N4", "una entidad del gold repartida en varias = partición", NEG,
     '"violado" if len(partes) > 1 else', '"violado" if len(partes) > 2 else', T_NEG),
    ("N5", "otro predicado sobre el par prohibido queda como sospechoso", NEG,
     '("sospechoso" if otros else "no_violado")', '"no_violado"', T_NEG),
    ("C3", "la continuación reutiliza las respuestas terminadas", "trazas.py",
     "            if previa is not None:   # continuación: ni llamada ni presupuesto", "            if False:", T_REAN),
    ("C4", "una respuesta cortada no se guarda en el punto de control", "trazas.py",
     "        if res.finish_reason != FinishReason.stop or not (res.text or \"\").strip():\n            return\n        destino",
     "        destino", T_REAN),
    ("C5", "el libro del presupuesto no se reinicia", "trazas.py",
     "            self.tope_s = float(d[\"tope_s\"])\n", "", T_REAN),
    ("C6", "el diario escribe cada llamada al momento", "trazas.py",
     "            if self.diario is not None:\n", "            if False:\n", T_REAN),
    ("V7", "la traza guarda lo que devuelve Ollama", "trazas.py",
     "ollama=m.get(\"ollama\")", "ollama=None", T_PROV),
]


def _pytest(dest: Path, prueba: str) -> int:
    env = {"PYTHONPATH": f"{dest / 'contracts'}:{dest / 'integration'}", "PATH": "/usr/bin:/bin",
           "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", prueba],
                       cwd=dest / "integration", env=env, capture_output=True, text=True, timeout=600)
    return r.returncode


def main() -> int:
    prefijos = tuple(sys.argv[1:])
    mutaciones = [m for m in MUTACIONES if not prefijos or m[0].startswith(prefijos)]
    # Antes de nada: toda mutación debe poder aplicarse (su texto, exactamente una vez). Si no, error inmediato:
    # una garantía cuyo código cambió y nadie recalibró no cuenta como comprobada.
    rotas = [(m[0], m[2], (RAIZ / "integration" / "s9k_integracion" / m[2]).read_text(encoding="utf-8").count(m[3]))
             for m in mutaciones]
    rotas = [r for r in rotas if r[2] != 1]
    for mid, fichero, n in rotas:
        print(f"{mid}: el texto original aparece {n} veces en {fichero} (debe ser 1): mutación no aplicable")
    if rotas:
        print(f"RESULTADO: {len(rotas)} mutación(es) no aplicable(s); no se ejecuta ninguna")
        return 2
    fallos = 0
    with tempfile.TemporaryDirectory(prefix="mut-b-") as tmp:
        base = Path(tmp) / "base"
        for d in ("integration", "contracts", "evaluation"):
            shutil.copytree(RAIZ / d, base / d, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        for prueba in sorted({m[5] for m in mutaciones}):
            rc = _pytest(base, prueba)
            print(f"BASE {prueba}: rc={rc} {'OK' if rc == 0 else 'FALLO (la base debe estar verde)'}")
            fallos += rc != 0
        for mid, garantia, fichero, orig, mut, prueba in mutaciones:
            dest = Path(tmp) / mid
            shutil.copytree(base, dest)
            f = dest / "integration" / "s9k_integracion" / fichero
            texto = f.read_text(encoding="utf-8")
            if texto.count(orig) != 1:
                print(f"{mid}: el texto original no aparece exactamente una vez en {fichero}: mutación no aplicable")
                fallos += 1
                continue
            f.write_text(texto.replace(orig, mut), encoding="utf-8")
            rc = _pytest(dest, prueba)
            detectada = rc != 0
            fallos += not detectada
            print(f"{mid} [{garantia}] {fichero}: rc={rc} -> {'DETECTADA' if detectada else 'NO DETECTADA'}")
    print(f"RESULTADO: {'todas detectadas' if fallos == 0 else f'{fallos} problema(s)'}")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
