"""Calibración de la web: una mutación por garantía (no forma parte de la suite).

Copia `web/`, `integration/` y `contracts/` a un directorio temporal, aplica UNA mutación cada vez sobre la
copia y exige que la suite se ponga roja. La línea base debe estar verde y el texto original aparecer una
sola vez. Uso: python web/herramientas/calibrar_mutaciones.py [PREFIJO …]
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
P, C, A, I, S = "proyeccion.py", "consultas.py", "acceso.py", "instantanea.py", "servicio.py"
D, N, B, X, O, J, K = "directorio.py", "autenticacion.py", "base.py", "primer_administrador.py", "ordenes.py", "trabajos.py", "cache.py"
Z, W, V = "contrasenas.py", "perspectivas.py", "vista.py"
#: Las que empiezan por estas letras se comprueban con las pruebas de cuentas y órdenes; el resto, con las de lectura.
DE_GESTION = ("D", "N", "O", "T", "A18")
# (id, fuga, fichero, original, mutado)
MUTACIONES = [
    ("B1", "entidad oculta", P, 'r["estado"] != "vigente" or not self._ve(M.ENTIDAD, r["id"])', 'r["estado"] != "vigente"'),
    ("B2", "nombre o alias oculto", P, "r for r in nombres_para(self._b, entidad_id, self._ctx)",
     'r for r in ({"evidencias": [], **x} for x in self._b.buscar(M.NOMBRE, "titular_id", [entidad_id]))'),
    ("B3", "descripción que resume algo oculto", P, "[entidad_id]) if self._legible(r)]", '[entidad_id]) if self._ve(M.DESCRIPCION, r["id"])]'),
    ("B4", "la regla única no decide", P, "d = ver_afirmacion(self._b, ident, self._ctx)",
     "d = DecisionVisibilidad(visible=r is not None, motivo='x', evidencias_visibles=[a['evidencia_id'] for a in self._apoyos(r)] if r else [])"),
    ("B5", "afirmación con un referido que no se muestra", P,
     'if not d.visible or not all(self._referido_visible(i) for i in r["referidos"]):', "if not d.visible:"),
    ("B6", "cita de un documento oculto", P, 'and all(self._citable(i) for i in {a["evidencia_id"], *a["evidencias_conjuntas"]})', ""),
    ("B7", "estado guardado en vez del que ve el lector", P,
     'return PublishedState(estado_para(_SoloCitables(self._b, citas), r["id"], self._ctx))',
     'return PublishedState(r["estado"])'),
    ("B8", "estado con citas que no ve", P, "estado_para(_SoloCitables(self._b, citas), ", "estado_para(_SoloCitables(self._b, [a['evidencia_id'] for a in self._apoyos(r)]), "),
    ("B9", "evento cerrado con citas públicas", P, 'return citas if self._ve(etiqueta, r["id"]) and (', "return citas if ("),
    ("B10", "papel sostenido por una fuente oculta", P, "for p in participantes_para(self._b, ident, self._ctx):",
     'for p in [{**x, "evidencias": datos[0][1]} for x in self._b.buscar(M.PARTICIPACION, "evento_id", [ident])]:'),
    ("B11", "contradicción que solo señala una fuente oculta", P,
     'if r is None or not any(self._citable(i) for i in r["evidencias"]):\n                continue', "r = x"),
    ("B28", "nota de una fuente que quizá no ve", P, 'r.get("nota_es") if self.sin_clasificar_visible(self._b.vault_id, r["ambito_id"]) else None', 'r.get("nota_es")'),
    ("B29", "documento o cita de una fuente retirada", P, 'if r is None or r["estado"] not in _PUBLICADO:', "if r is None:"),
    ("B12", "identidad oculta", P, 'if self._con_cita(M.EQUIVALENCIA, r) is not None and all(', "if all("),
    ("B13", "identidad con una de las dos entidades oculta", P,
     ' is not None and all(i in self.entidades for i in r["entidades"])', " is not None"),
    ("B14", "sesión ajena no compartida", P, "return self._en_tope(s.ambito_id, s.orden) and (", "return self._en_tope(s.ambito_id, s.orden) or ("),
    ("B15", "sesión posterior al tope", P, "            return orden <= tope.valor ", "            return True "),
    ("B16", "revelación ajena", P, 'not (dirige or r["id"] in concedidos)', "False"),
    ("B17", "destinatario de una revelación", P, "            if dirige:\n                quien", "            if True:\n                quien"),
    ("B18", "auditoría de algo oculto", P, 'for r in rs if visibles[r["id"]] and', "for r in rs if"),
    ("B19", "nivel de visibilidad a quien no dirige", P, 'if self._dirige(r["ambito_id"]) else None)\n        anonima', "if True else None)\n        anonima"),
    ("B22", "elementos ocultos dentro de una revelación", P, "if (t := self._texto_elemento(e)) is not None]", "if (t := self._texto_elemento(e) or e.id)]"),
    ("C1", "total anterior al filtro", C, "documents=len(p.documentos)", 'documents=len(p._b.todos("S9KDocumento"))'),
    ("C2", "la búsqueda mira nombres ocultos", C, "[e.label, *(a.text for a in e.aliases), e.tipo.label_es,",
     "[e.label, *(r['texto'] for r in self._p._b.buscar('S9KNombre', 'titular_id', [e.entity_id])), e.tipo.label_es,"),
    ("C3", "rumor servido sin decirlo", C, "texto_es=a.frase,\n", "texto_es=a.vista.predicate.label_es,\n"),
    ("C5", "historial que delata si consta algo que no se enseña", C, "        return self._correcciones(elemento)\n",
     "        if self._p.texto(elemento) is None:\n            raise NoEncontrado\n        return self._correcciones(elemento)\n"),
    ("C4", "dimensiones temporales mezcladas", C, "c.valid_time if d == DimensionTemporal.mundo else c.vigencia",
     "c.valid_time or c.vigencia"),
    ("A25", "ámbito particular ajeno", A, "a not in propios for a in completa):\n        raise NoEncontrado", "a not in propios for a in completa):\n        pass"),
    ("A2", "personaje no vinculado", A, "or sel.personaje_id not in cuenta.personajes", ""),
    ("A3", "«ver como» sin rol", A, "        raise SinPermiso", "        raise NoEncontrado"),
    ("A4", "«ver como» de un ámbito que no dirige", A,
     "if p is None or not _dirige(cuenta, _cadena(b, p.ambito_id)):", "if p is None:"),
    ("A18", "acceso excepcional de otro ámbito", A, "if cuenta is None or sel.ambito_id not in cuenta.excepcionales:", "if cuenta is None or not cuenta.excepcionales:"),
    ("A9", "administrar deja ver como otro", A, "not any(Permiso.dirigir in p for p in cuenta.permisos.values())", "not any(cuenta.permisos.values())"),
    ("A10", "ver como quien puede más", A, "if any(s - m for s, m in zip(suyos, mios)):", "if False:"),
    ("A19", "ver como: lo revelado que quien mira no ve", W, "return visible(leida, etiqueta, r[\"id\"], otro) and not suya.muestra(etiqueta, b.nodo(etiqueta, r[\"id\"]))", "return False"),
    ("A22", "ver como: lo que quien mira alcanza sin que se le muestre", W, 'not suya.muestra(etiqueta, b.nodo(etiqueta, r["id"]))', 'not visible(b, etiqueta, r["id"], mira)'),
    ("A23", "ver como: recorte guardado para otra persona o con otros permisos", A, '("recorte", l.variante, quien_mira, clave_lector(ctx))', '("recorte", l.variante, clave_lector(ctx))'),
    ("A24", "un recorrido de la bóveda por cada persona que se ofrece", S, "recortar=False", "recortar=True"),
    ("A20", "ver como: sesiones que quien mira no alcanza", A, 'menor(t, mira.topes.get(a, TopeSesion(estado="ausente")))', "t"),
    ("A21", "ver como: sesión no compartida de un ámbito que no dirige", W, 'if r["ambito_id"] not in dirigidos else r', "if False else r"),
    ("A18b", "acceso excepcional que da también lo de la campaña", A, "[a for a in ctx.pertenencias if a == sel.ambito_id]", "ctx.pertenencias"),
    ("A11", "notas personales al ver como su dueño", A, "leida = sin_notas(b, otra.usuario_id)", "leida = b"),
    ("A12", "ámbitos ajenos de la persona como la que se mira", A, "suyo.propios & alcanza", "suyo.propios"),
    ("A13", "miembro oculto que se nota en el grupo", A, "\n                       and visible(b, M.ENTIDAD, m.personaje_id, quien_mira)", ""),
    ("A14", "grupo de otra dirección", A, 'or not _dirige(cuenta, _cadena(b, g["ambito_id"])):', "or False:"),
    ("A15", "quien dirige no ve lo secreto de su partida", A, "        permisos[i] |= PERMISOS_DE_CONTENIDO", "        pass"),
    ("A16", "el grupo sabe lo de uno solo", W, "if set(suyas) != quienes:", "if False:"),
    ("A17", "el grupo lo sabe desde el primero", W, "desde = max(min(map(_orden, cs))", "desde = min(min(map(_orden, cs))"),
    ("A5", "«ver como» con permisos de quien mira", A, "    ctx = contexto_lector(\n        b, activo, usuario_id=usuario_id, acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=personaje_id,",
     "    ctx = contexto_lector(\n        b, activo, usuario_id=usuario_id, acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=None if registro else personaje_id,"),
    ("A6", "sin tope fijado se abre", A, 'else TopeSesion(estado="ausente")', 'else TopeSesion(estado="valor", valor=1 << 30)'),
    ("A7", "acceso retirado conserva permisos", A, "        cuenta = None\n    activo", "        pass\n    activo"),
    ("A8", "sesión pedida de otro ámbito delatada", A, "if set(sel.sesiones) - set(cadena):", "if False:"),
    ("S1", "«ver como» sin auditar", S, "            self._auditar(lector.ver_como)", "            pass"),
    ("S3", "cargar la bóveda sin mirar el acceso", S, "        acceso_de(self._directorio, vault_id, usuario_id, seleccion)\n", ""),
    ("S4", "ámbito que no puede elegir", S, "(seleccion.ambito_id if elige else lector.ctx.ambito_activo_id) not in", "lector.ctx.ambito_activo_id not in"),
    ("I4", "varias cargas a la vez", I, "        with turno:\n", "        if turno:\n"),
    ("K3", "caché sin límite de memoria", K, "sum(x[2] for x in self._hechas.values()) > self._maximo", "False"),
    ("B35", "la posición de una cita mide lo oculto", P, 'if self._mide(e["ambito_id"]) else', "if True else"),
    ("S2", "nombre de un ámbito en el que no ve nada", S, "if self._proyecciones.con_algo_en(b, otro.ctx, a, otro.leida, otro.variante):", "if True:"),
    ("I1", "una revocación no se nota", I, "if ya is not None and ya.revision == revision:", "if ya is not None:"),
    ("I2", "mezcla de dos revisiones", I, "if self._revision(tx) != revision:", "if False:"),
    ("B24", "grupo a quien no lo dirige", P, """            if not self._dirige(g["ambito_id"]):
                continue
            ms""", "            ms"),
    ("B25", "miembro oculto o posterior al tope", P, 'for m in ms if m.personaje_id in self.entidades and self._en_tope(m.ambito_id, m.desde_sesion_orden)', "for m in ms if m.personaje_id in self.entidades"),
    ("B26", "documento oculto en la lista", P, '            if self._ve(M.DOCUMENTO, d["id"]):\n                fs', "            if True:\n                fs"),
    ("B27", "recuento de fragmentos ocultos", P, 'if de_version(f, d["source_hash"], d["revision"]) and self._ve(M.FRAGMENTO, f["id"])]', 'if de_version(f, d["source_hash"], d["revision"])]'),
    ("B30", "id de una entidad sin nombre a la vista", P, "        if a.con_opacos:\n", "        if False:\n"),
    ("B31", "cuántas veces consta la misma frase", P, 'if (e["document_id"], e["cita"]) in dichas:', "if False:"),
    ("B32", "id de un evento sin nombre a la vista", P, "visto = ident if suyo else derive_id(", "visto = ident if True else derive_id("),
    ("B33", "id de un participante sin nombre a la vista", P, "entity_id=quien.entity_id if quien else None", 'entity_id=p["entidad_id"]'),
    ("B34", "pieza de un fragmento que no ve", P, "        if not self.ve_elemento(e, ambito_id):\n            return None\n        return PiezaView(", "        return PiezaView("),
    # cuentas y sesiones
    ("N1", "sesión cerrada sigue valiendo", N, "WHERE huella=? AND revocada IS NULL AND caduca > ?", "WHERE huella=? AND caduca > ?"),
    ("N2", "sesión sin caducidad", N, "revocada IS NULL AND caduca > ? AND vista", "revocada IS NULL AND ? > 0 AND vista"),
    ("N3", "sesión sin límite de inactividad", N, "ahora - INACTIVIDAD_S)", "0)"),
    ("N4", "cambiar la contraseña no cierra sesiones", N,
     '            self._revocar(c, persona_id)\n            self._b.anotar(c, persona_id, "cambiar_contrasena"', '            self._b.anotar(c, persona_id, "cambiar_contrasena"'),
    ("N5", "cuenta desactivada conserva la sesión", N, "personas WHERE activa=1)\", (huella", "personas)\", (huella"),
    ("N6", "sin freno por nombre y origen", N, "_espera(n_par, POR_NOMBRE)", "0"),
    ("N7", "sin freno por origen", N, "_espera(n_red, POR_ORIGEN)", "0"),
    ("N13", "fallar con el nombre de otra persona la frena", N, '_huella(f"{nombre}\\0{origen}")', "_huella(nombre)"),
    ("N14", "un cambio en curso gana a un restablecimiento", N,
     'contrasena=? AND activa=1",\n                             (cifrada, persona_id, p["contrasena"])', '? IS NOT NULL AND activa=1",\n                             (cifrada, persona_id, p["contrasena"])'),
    ("N15", "intento frenado sin anotar", N, 'self._b.anotar(c, p["persona_id"] if p else None, "inicio_de_sesion", resultado="frenada")', "pass"),
    ("N16", "sin tope global", N, "if n_red and fallos(todos, ahora - VENTANA_S)[0] >= TOPE_GLOBAL:", "if False:"),
    ("N17", "cada petición escribe en la base", N, 'if ahora - r["vista"] >= REFRESCO_S:', "if True:"),
    ("N8", "cuenta inexistente delatada por el tiempo", N,
     'bien = contrasenas.comprobar(contrasena, p["contrasena"] if p and p["contrasena"] else _NADIE)', 'bien = p is not None and contrasenas.comprobar(contrasena, p["contrasena"])'),
    ("N9", "cualquiera gestiona cuentas", N, ".fetchone():\n            raise SinPermiso\n\n    @interna\n    def exigir_sistema", ".fetchone():\n            pass\n\n    @interna\n    def exigir_sistema"),
    ("N12", "reactivar una cuenta revive sus sesiones", N, "            self._revocar(c, persona_id)\n            self._b.anotar(c, actor, \"cambiar_cuenta\"", "            self._b.anotar(c, actor, \"cambiar_cuenta\""),
    ("N10", "instalación sin administradores", N, "                raise OrdenNoAplicable\n            self._revocar", "                pass\n            self._revocar"),
    ("N11", "la sesión se guarda en claro", N, '    return hashlib.sha256(valor.encode("utf-8")).hexdigest()', "    return valor"),
    ("N23", "código que vale más de una vez", N, 'c.execute("DELETE FROM codigos WHERE persona_id=?", (persona,))', "pass"),
    ("N24", "código que no caduca", N, "huella=? AND caduca > ? AND activa=1", "huella=? AND ? > 0 AND activa=1"),
    ("N25", "restablecer deja valer la contraseña anterior", N, "SET contrasena='' WHERE persona_id=?", "SET contrasena=contrasena WHERE persona_id=?"),
    ("N26", "código guardado en claro", N, "(persona_id, _huella(codigo), caduca)", "(persona_id, codigo, caduca)"),
    ("N27", "código de una persona en la cuenta de otra", N, "WHERE nombre=? AND huella=?", "WHERE ? != '' AND huella=?"),
    ("N28", "acceso excepcional que sobrevive al restablecimiento", N, "SET revocada=? WHERE persona_id=? AND revocada IS NULL\", (self._b.reloj(), persona_id))\n        c",
     "SET revocada=? WHERE 0 AND persona_id=? AND revocada IS NULL\", (self._b.reloj(), persona_id))\n        c"),
    ("D23", "quien administra se da contenido", D, "            raise ConcesionPropia\n\n    def _sin_exc", "            return\n\n    def _sin_exc"),
    ("D24", "quien administra el sistema se da acceso a una bóveda", D, "actor == persona_id and cuenta_de(c, vault_id, actor) is None:", "False:"),
    ("D25", "quien administra sube las sesiones de su personaje", D, "suyo = sujeto_id == actor or c.execute(", "suyo = sujeto_id == actor or None and c.execute("),
    ("D26", "acceso excepcional sin contraseña", D, "        p = self._cuentas.reautenticar(actor, contrasena, origen)\n", "        with self._b.leer() as c:\n            p = c.execute(\"SELECT * FROM personas WHERE persona_id=?\", (actor,)).fetchone()\n"),
    ("D32", "hacer pública una bóveda sin contraseña", D, "p = self._cuentas.reautenticar(actor, contrasena, origen) if publica is True else None", "p = None"),
    ("D33", "bóveda pública sin constancia en ella", D, "                           ambito_id=ambito_raiz(vault_id), motivo=motivo)", "                           motivo=motivo)"),
    ("N29", "contraseña que dejó de valer mientras se comprobaba", N, "WHERE persona_id=? AND contrasena=? AND activa=1\", (p[\"persona_id\"], p[\"contrasena\"])).fetchone():", "WHERE persona_id=? AND ? != '' AND activa=1\", (p[\"persona_id\"], p[\"contrasena\"])).fetchone():"),
    ("N30", "bóveda hecha pública sin avisar a quien dirige", N, " AND permiso=?)) ORDER BY", " AND permiso=? AND 0)) ORDER BY"),
    ("D27", "acceso excepcional sin tope de tiempo", D, "0 < duracion_s <= EXCEPCIONAL_S", "0 < duracion_s"),
    ("D28", "acceso excepcional que no caduca ni se revoca", D, '_VIGENTE = "revocada IS NULL AND caduca > ?"', '_VIGENTE = "? > 0"'),
    ("D29", "acceso excepcional de quien ya no administra", D, "in tenia - {*nuevos}:", "in ():"),
    ("D30", "motivo de un acceso excepcional a quien solo administra", D, 'if dirige or r["persona_id"] == actor else None)', "if True else None)"),
    ("D31", "lo que tiene una persona en un ámbito ajeno", D, "if sistema or administra[v] & {*suya}", "if True"),
    ("D1", "base legible por otros", B, "or st.st_mode & 0o077 or", "or"),
    ("D2", "base de otra versión aceptada", B, "if version[0] != ESQUEMA_VERSION:", "if False:"),
    ("D3", "el registro se puede cambiar", B, "CREATE TRIGGER registro_sin_cambios BEFORE UPDATE ON registro BEGIN SELECT RAISE(ABORT, 'el registro solo se añade'); END;", ""),
    ("D4", "el registro se puede borrar", B, "CREATE TRIGGER registro_sin_borrados BEFORE DELETE ON registro BEGIN SELECT RAISE(ABORT, 'el registro solo se añade'); END;", ""),
    ("D5", "el registro se puede reemplazar", B, 'c.execute("PRAGMA recursive_triggers=ON")', 'c.execute("PRAGMA recursive_triggers=OFF")'),
    ("D6", "primera instalación repetible", X, "os.O_CREAT | os.O_EXCL | os.O_WRONLY", "os.O_CREAT | os.O_TRUNC | os.O_WRONLY"),
    ("D7", "«ver como» sin anotar", D,
     'self._b.anotar(c, persona, accion,', 'str((c, persona, accion)) or dict('),
    ("D8", "ámbito ajeno gestionable", D, "        if r is None or not (sistema or any(permisos & cuenta.permisos.get(a, frozenset())\n                                            for a in [*(r.get(\"cadena\") or []), ambito_id])):", "        if r is None:"),
    ("D9", "gestión sin rol", D, "        if not sistema and (cuenta is None or not any(permisos & p for p in cuenta.permisos.values())):\n            raise SinPermiso", "        if cuenta is None and not sistema:\n            raise SinPermiso"),
    ("D10", "dirigir reparte permisos", D, "self._autorizar(c, actor, vault_id, ambito_id, {Permiso.administrar})\n            self._miembro", "self._autorizar(c, actor, vault_id, ambito_id, GESTION)\n            self._miembro"),
    ("D11", "personaje que quien registra no ve", D, "if p is None or not isinstance(personaje_id, str) or personaje_id not in p.entidades:", "if False:"),
    ("D12", "vínculo con un personaje de otra partida", D, "WHERE vault_id=? AND personaje_id=? AND ambito_id=?\",\n                         (vault_id, personaje_id, ambito_id))", "WHERE vault_id=? AND personaje_id=?\",\n                         (vault_id, personaje_id))"),
    ("D13", "personajes a quien solo administra", D, "if dirige else None})", "})"),
    ("D14", "objeto del registro a quien administra", D,
     '"objeto": r["objeto"] if r["persona_id"] == actor or (', '"objeto": r["objeto"] if True or ('),
    ("D15", "acceso retirado que se recupera entero", D, 'for tabla in ("accesos", "permisos", "pertenencias", "vinculos"):', 'for tabla in ("accesos",):'),
    ("D16", "persona desactivada sigue leyendo", D, "WHERE vault_id=? AND persona_id=? AND activa=1\",\n                     (vault_id, persona_id))", "WHERE vault_id=? AND persona_id=?\",\n                     (vault_id, persona_id))"),
    # órdenes
    ("O1", "orden sin permiso", O, "            raise SinPermiso\n        return _Contexto", "            pass\n        return _Contexto"),
    ("O2", "permiso de otra rama del árbol", O, "for a in lector.ctx.cadena() for p_", "for a in lector.ctx.permisos_por_ambito for p_"),
    ("O3", "clasificar algo que no ve", O, "            if not cx.p.ve_elemento(elemento, ambito_id):\n                raise NoEncontrado", ""),
    ("O4", "clasificar desde otro ámbito", P, 'if r["ambito_id"] == ambito_id]\n        return bool(rs)', "]\n        return bool(rs)"),
    ("O5", "revelar algo que no ve", O, "            if any(p.texto(e) is None for e in elementos):\n                raise NoEncontrado", ""),
    ("O6", "destinatario que no ve", O, "            if not conocido():\n                raise NoEncontrado", ""),
    ("O7", "sesión que no ve", O, "            if session_id is not None and sesion is None:\n                raise NoEncontrado", ""),
    ("O8", "orden sin anotar antes", O, "            cx.solicitar = solicitar\n", ""),
    ("O9", "el rechazo repite el texto del escritor", O, "            e = _rechazo(sorted({str(x.code) for x in r.rejected}))\n", "            e = _rechazo(sorted({str(x.code) for x in r.rejected}))\n            e.args = tuple(x.message_es for x in r.rejected)\n"),
    ("O10", "la denegación apunta el objeto buscado", O, 'self._anotar(persona_id, accion, "denegada", orden=numero)', 'cerrar("denegada")'),
    ("O11", "volver a revelar sin citar la revocación", O, "            n += 1\n        return n, cita", "            n += 1\n        return 0, None"),
    ("O12", "proveedores sin ser del sistema", O, "        self._cuentas.exigir_sistema(persona_id)\n        if servicio", "        if servicio"),
    ("O13", "métodos internos de proveedores", O, "        if orden not in cambios:\n            raise PeticionInvalida\n", ""),
    ("O14", "aviso que no ve o ya resuelto", O, "            if a is None or not cx.p.ve_elemento(a.elemento, ambito_id):\n                raise NoEncontrado\n", "            if a is None:\n                raise PeticionInvalida\n"),
    # cola y desaparecidos
    ("T1", "trabajo sin publicar a quien no ve lo pendiente", J, "            return p.sin_clasificar_visible(b.vault_id, ambito_raiz(b.vault_id)), None", "            return True, None"),
    ("T2", "trabajo de un documento publicado a quien no ve lo pendiente", J, "p.veria_documento(i) and p.sin_clasificar_visible(b.vault_id, d[\"ambito_id\"])", "p.veria_documento(i)"),
    ("T3", "orden sobre un trabajo que no ve", O, "            if v is None:\n                raise NoEncontrado\n            if v.progreso.state", "            if v is None:\n                return hacer(cx, None)\n            if v.progreso.state"),
    ("T4", "reclasificar sin todos los permisos de contenido", O, "            if not cx.p.sin_clasificar_visible(vault_id, ambito_id):\n                raise SinPermiso\n", ""),
    ("T7", "reclasificar hacia un ámbito ajeno", O, "if not self._es_destino(cx.b, persona_id, destino_id):", "if False:"),
    ("T5", "desaparecido ya resuelto", J, 'if d["estado"] == "desaparecido" and self', "if self"),
    ("T6", "conservar retira", O, "(t.decisiones.conservar if conservar else", "(t.decisiones.confirmar_baja if conservar else"),
    ("O15", "un dato contradicho se resuelve como si fuera un nivel", O, 'if (a.clase in ("nivel", POR_DECIDIR)) != (n is not None):', "if False:"),
    ("O16", "fragmento decidido sin ver todo lo que arrastra", O, "            if set(piezas) - set(elegidos):\n                raise FaltaDecidir\n", ""),
    ("O17", "se decide lo que espera sin haberlo visto todo", O, "if {e.id for e in esperaban} != set(vistos):", "if False:"),
    ("O18", "levantar paradas que no se han visto", J, "motivo=motivo, vistas=vistas)", "motivo=motivo, vistas={x['n'] for x in self.cola.paradas()})"),
    ("O31", "otra parada contada como un fallo cualquiera", O, "OtraParada() if isinstance(e.__cause__, ParadasSinVer) else _rechazo", "_rechazo"),
    ("O32", "documento cerrado sin enseñar lo que cierra", O, "if cierre is not None and cierre.cerradas and vista != cierre.huella:", "if False:"),
    ("O33", "decisiones sustituidas sin decirlo", O, "        cx.sustituidas |= ", "        _ = "),
    ("O35", "regreso decidido con otro contenido", O, "            if v.huella != huella:\n                raise RegresoCambiado\n", ""),
    ("T10", "regreso decidido sin decir qué contenido se vio", J, "huella=v.huella)", 'huella="")'),
    ("O46", "de una vez, sin decir que algo sigue oculto", O, "update={\"siguen\": siguen, ", "update={"),
    ("O47", "rechazo de lo que se abre uno a uno sin explicarlo", O, "raise AbrirUnoAUno", "pass"),
    ("O48", "lo que dice algo ocultado, como texto nuevo", P, 'if self._b.nodo(M.FRAGMENTO, i).get("hereda_de")]', "if False]"),
    ("O49", "cita de otra versión que nadie sabe que espera", P, "*(ElementoRef(tipo=T.evidencia, id=i) for i in dudosas)", ""),
    ("B45", "aviso con una cita que no ve", P, "all(self._citable(i) for i in dudosas)", "True"),
    ("D20", "aviso que nadie ve y de nadie se sabe", D, "and not any(le_sale(p, i, a) for i in desde for p in personas):", "and False:"),
    ("O52", "deshacer sin haber visto lo que cambia", O, "            if v.huella != huella:\n                raise DeshacerSinVer\n", ""),
    ("O53", "deshacer lo que afecta a algo que no ve", O, "if not cx.p.ve_afectados(a, permiso):", "if False:"),
    ("O54", "corrección que tocó algo que no ve", P, "if all(self._alcanza(x, permiso if x in propios else None, ns, {}) for x, ns in niveles.items()):", "if True:"),
    ("O55", "deshacer con otro permiso", P, " and (permiso is None or self._tiene(permiso, r[\"ambito_id\"]))", ""),
    ("O56", "motivo de una corrección a quien no dirige", P, "r[\"motivo_es\"] if c.dirige else None", "r[\"motivo_es\"]"),
    ("O57", "orden posterior que no ve, delatada", O, " and a.deshacer_antes and all(cx.p.correccion(i) is not None for i in a.deshacer_antes):", ":"),
    ("O61", "traslado que no ve, delatado", O, " and self._ve_adonde_fue(cx, a):", ":"),
    ("O58", "deshacer sin decir qué se vio", O, "{\"vista\": {\"revision\": revision}}, motivo, correction_id", "{}, motivo, correction_id"),
    ("O59", "deshacer reenviado aunque cambie lo que ve", O, "if ahora.huella != v.huella:", "if False:"),
    ("O60", "decir que cambió algo que no ve, al deshacer", O, "if ahora.huella != v.huella:", "if True:"),
    ("D22", "lo denegado, sin decirlo", D, "[SIN_NADIE_DENEGADO] if denegados else []", "[]"),
    ("B46", "pieza que delata que espera otra que no ve", P, "if r[\"id\"] in piezas or", "if r[\"id\"] in self._esperan or"),
    ("I13", "una carga entera por lectura tras no conseguirlo", I, "if fallo is None or self._cronometro() - fallo >= self.PAUSA_S:", "if True:"),
    ("I14", "respaldo sin caducar tras un fallo", I, ">= self.PAUSA_S:", ">= 1e9:"),
    ("D21", "avisos de otro ámbito a quien no lo administra", D, "if ambito_id in cadenas.get(a[\"ambito_id\"], ()) and", "if"),
    ("O50", "aviso de algo que no ve entero", P, "all(self._ve(M.FRAGMENTO, i) for i in esperan)", "True"),
    ("O44", "cierre que cuenta un registro que no ve", O, "if not cx.p.ve_registro(x.etiqueta, x.id):", "if False:"),
    ("O45", "decisión sustituida en un registro que no ve", O, " and cx.p.ve_registro(e, i)]", "]"),
    ("N19", "cola de cálculos sin límite", Z, "if len(self._espera) >= self._cola:", "if False:"),
    ("N20", "espera sin plazo", Z, "yo.wait(self._plazo)", "yo.wait(self._plazo * 40)"),
    ("N21", "pasa antes el último en llegar", Z, "self._espera.pop(0)", "self._espera.pop()"),
    ("N22", "saturación contada como contraseña equivocada", N, 'c.execute("DELETE FROM intentos WHERE intento=?", (intento,))', "pass"),
    ("I5", "instantánea anterior a un cierre", I, "not exigible <= ya.revision < ultima", "not ya.revision < ultima"),
    ("I6", "instantánea sin límite de antigüedad", I, "self._cronometro() - al_dia <= antiguedad_s", "True"),
    ("I7", "una ingesta deja sin lectura", S, "respaldo: bool = True)", "respaldo: bool = False)"),
    ("I10", "lista de trabajo atrasada", S, "al_dia if _decide(lector) else None", "None"),
    ("I11", "lista de trabajo atrasada sin decirlo", S, "seleccion, respaldo=False)[2]", "seleccion)[2]"),
    ("I12", "quien no decide obliga a recargar", S, "al_dia if _decide(lector) else None", "al_dia"),
    ("I8", "respaldo sin volver a mirar si algo se cerró", I, "ya = self._servible(vault_id, self._almacen.leer_con(vault_id, self._marcas), self.LIMITE_S)", "ya = self._servible(vault_id, marcas, self.LIMITE_S)"),
    ("I9", "orden comprobada sobre una instantánea vieja", S, "self._instantaneas.de(vault_id, respaldo=respaldo)", "self._instantaneas.de(vault_id, respaldo=True)"),
    ("T20", "progreso que cuenta lo que no se ve", J, ' for d in r["por_documento"] if d["document_id"] in vistos]', ' for d in r["por_documento"] for vistos in [{d["document_id"]: d["ruta"]}]]'),
    ("T21", "procesar o seguir un documento que no ve", J, "            if self._visible(b, p, ruta, d[\"document_id\"])[0]:\n                res[", "            if True:\n                res["),
    ("T22", "incidencias recortadas antes de filtrar", J, "limite=_TODAS)", "limite=limite)"),
    ("T23", "incidencias de lo que no ve", J, "            if ve:\n                res.append(IncidenciaView(", "            if True:\n                res.append(IncidenciaView("),
    ("T24", "quién y por qué paró toda la cola", J, '{} if vault_id is not None and x["vault_id"] is None else {', "{"),
    ("O79", "recuentos de una bóveda a quien administra el sistema", O, "        if vault_id is None:\n            return m\n", "        return m\n"),
    ("O80", "llamadas con su bóveda y su trabajo", O, 'if k not in ("vault_id", "job_id")}', "}"),
    ("O81", "llamadas de una bóveda contadas en el resumen", O, "if de_una else r", "if False else r"),
    ("O102", "consumo de una bóveda por horas", O, "(x < 0 or x % _DIA)", "x < 0"),
    ("O103", "consumo de una bóveda en el día en curso", O, "hasta = hoy if hasta is None else hasta", "hasta = hoy + _DIA if hasta is None else hasta"),
    ("O104", "resumen de una bóveda por horas", O, "        if de_una:                                           # mismos", "        if False:                                           # mismos"),
    ("O82", "corregir sin ver o sin dirigir todo lo que cambia", O, "if not cx.p.ve_afectados(a, Permiso.dirigir) or a.codigo is not None:", "if a.codigo is not None:"),
    ("O93", "una nota personal ajena que impide retirar", O, " and not cx.p.nota_ajena(e, r)]", "]"),
    ("O94", "una nota personal ajena que cambia lo que responde fusionar", O, "            a, une = cx.p.sin_notas_ajenas(a)\n            if not", "            une = False\n            if not"),
    ("O95", "el nivel de la nota, a la vista en lo que se le uniría", P, 'if sin.get("nivel") == _USUARIO != antes.get("nivel"):', "if False:"),
    ("O96", "nota perdida al retirar aquello de lo que habla", P, 'or not any(map(retirada, r["referidos"]))', "or True"),
    ("O97", "confirmar sin que se compruebe lo que cambió", O, "                if op in _SOLO_VISTA_PREVIA or not self._admite_vista(cx, op, x.objetivos, payload):\n                    raise SoloVistaPrevia\n", ""),
    ("O105", "fusión confirmada antes de tiempo", O, "op in _SOLO_VISTA_PREVIA or not self._admite", "not self._admite"),
    ("O98", "corregir sin decir qué revisión se vio", O, 'payload = {**x.payload, "vista": {"revision": x.revision}}', "payload = x.payload"),
    ("O99", "reenvío de una corrección que ya no es la que se vio", O, "                    if x.vista.huella != huella:\n                        raise\n", ""),
    ("O83", "retirar una entidad de la que dice algo una partida que no ve", O, 'if not all(cx.p.ve_registro(e, r["id"]) for e, r in suyos):', "if False:"),
    ("O84", "referencia a algo que no ve al editar", O, " or not all(self._conoce(cx.p, i) for i in _ids_en(suyos))", ""),
    ("O85", "órdenes al ver como otro", V, "        if self._vista.ver_como is not None:\n            raise SoloLectura\n", ""),
    ("O100", "órdenes al mirar con un personaje", V, "        if self._vista.personaje_id is not None:\n            raise SoloLectura\n", ""),
    ("O101", "bóveda autorizada para un externo desde cualquier vista", O, "    @de_una_boveda\n    def autorizar_externo(", "    @del_sistema\n    def autorizar_externo("),
    ("O86", "órdenes con un acceso excepcional", V, "if self._vista.excepcional is not False and not desde_lo_excepcional:", "if False:"),
    ("O87", "orden sin decir desde qué vista", V, "        if self._vista is None:\n            raise SinSeleccion\n", "        if self._vista is None:\n            return f(self, *args, **kw)\n"),
    ("O88", "orden de una bóveda declarada del sistema", O, "    @de_una_boveda\n    def retirar(", "    @del_sistema\n    def retirar("),
    ("O89", "dar permisos al ver como otro", D, "    @de_una_boveda\n    def fijar_permisos(", "    @interna\n    def fijar_permisos("),
    ("O90", "cerrar desde dentro el acceso excepcional de otra persona", D, 'if r is None or (self._vista.excepcional and r["persona_id"] != actor):', "if r is None:"),
    ("O91", "accesos excepcionales ajenos desde dentro del propio", D, '                    if not self._vista.excepcional or r["persona_id"] == actor]', "                    ]"),
    ("O92", "método nuevo sin declarar de qué es", V, "    if faltan := [n for n, clase in declaradas(cls).items() if clase is None]:", "    if faltan := []:"),
    ("C6", "nivel de un elemento a quien no lo clasifica ni lo dirige", P, 'nivel=r["nivel"] if any(self._tiene(p, r["ambito_id"])', 'nivel=r["nivel"] if any(True'),
    ("O76", "métricas a quien no administra el sistema", O, "        self._cuentas.exigir_sistema(persona_id)\n        _periodo(desde, hasta)", "        _periodo(desde, hasta)"),
    ("O77", "la cola de una bóveda, a quien no la gestiona", O, "GESTION, accion, \"cola\", motivo=motivo, gestion=True)", "None, accion, \"cola\", motivo=motivo)"),
    ("O78", "pausas a quien no puede ponerlas", O, "            self._accesos.exigir(persona_id, vault_id, ambito_raiz(vault_id), GESTION)\n", ""),
    ("T9", "regreso a quien no ve lo pendiente", J, 'r["vault_id"] == b.vault_id and self._visible(b, p, r["ruta"], r["document_id"])[0]', 'r["vault_id"] == b.vault_id'),
    ("B36", "tipo que solo dice una fuente oculta", P, "tipo_visible(r, self._citable),", "tipo_visible(r, lambda i: True),"),
    ("O36", "orden de visibilidad sin decir qué se vio", O, '{**cambio, "vista": vista}', "cambio"),
    ("O37", "pasos anteriores de la misma orden tomados por ajenos", O, '"tras": list(cx.tras)}', '"tras": []}'),
    ("O38", "reenviada aunque ha cambiado lo que ve", O, "if not self._ve_lo_mismo(cx, ahora, mirar(cx), mirar(ahora)):", "if False:"),
    ("O39", "decir que cambió algo que no ve, a la primera", O, "if not self._ve_lo_mismo(cx, ahora, mirar(cx), mirar(ahora)):", "if True:"),
    ("O40", "decirlo al agotar los reenvíos", O, "raise NoDisponible from None", "raise"),
    ("O41", "lo cerrado que otra persona reabre a medias", O, 'return not any(x["revision"] > cx.b.revision', 'return True or not any(x["revision"] > cx.b.revision'),
    ("O42", "documento abierto sin mirar lo que contiene", O, "                v |= self._mirar_fragmentos(c.p.fragmentos(e.id, c.ambito_id))\n", "                pass\n"),
    ("O43", "lo que empieza a esperar entretanto", O, "for x in (*y.elementos, *y.uno_a_uno)]\n", "for x in (*y.elementos, *y.uno_a_uno) if x.id in vistos]\n"),
    ("O20", "la parada, a quien no administra el sistema", O, "    def _del_sistema(self, persona_id: str) -> _Contexto:\n        self._cuentas.exigir_sistema(persona_id)\n", "    def _del_sistema(self, persona_id: str) -> _Contexto:\n"),
    ("O21", "nombre ocultado que se sigue leyendo en citas sin avisar", O, "            raise FaltanPiezas\n", "            pass\n"),
    ("O22", "citas de los ámbitos que cuelgan del nombre", O, '*(r["id"] for r in cx.b.todos(M.AMBITO) if cx.ambito_id in (r.get("cadena") or []))', ""),
    ("O23", "una orden a medias que no lo dice", O, "            raise parte from None", "            raise e"),
    ("O24", "una confirmación perdida contada como fallo", O, "            if cx.consta:\n                return publicado\n", ""),
    ("O28", "no se mira lo publicado entretanto", O, "_Contexto(self._lectura.publicado(cx.vault_id), None, cx.vault_id, cx.ambito_id, cx.persona_id, cx.nombre)", "cx"),
    ("O29", "una orden dudosa consta como fallida", O, "dudosa = cx is not None and cx.solicitada and cx.consta is not False", "dudosa = False"),
    ("O30", "el nombre del ámbito en el registro", O, "            cx.objeto = a.ambito_id ", "            cx.objeto = nombre "),
    ("D17", "se averigua que un personaje es de otra partida", D, "                raise NoEncontrado                           # nadie", "                raise PeticionInvalida                       # nadie"),
    ("D18", "orden de accesos sin su motivo en el registro", D, "vinculado=vinculado is True, motivo=motivo)", "vinculado=vinculado is True)"),
    ("N18", "contraseña restablecida sin su motivo en el registro", N,
     '"restablecer_contrasena", objeto=persona_id, motivo=motivo)', '"restablecer_contrasena", objeto=persona_id)'),
    ("D19", "orden con el motivo vacío", B, "not 0 < len(motivo.strip()) <= 500", "len(motivo) > 500"),
    ("O25", "nombre legible en el valor de una afirmación", P, "            if any(_nombra_en(x, nombre) for x in leidos):", "            if False:"),
    ("O26", "nombre legible en una descripción", P, 'if textos.nombra(r["texto"], nombre) and r["titular_id"]', 'if False and r["titular_id"]'),
    ("O27", "nombre legible en un título sin avisar", O, "([NOMBRE_EN_TITULOS] if titulos else [])", "[]"),
    ("O19", "gestionar sin administrar", O, "        self._accesos.exigir(persona_id, vault_id, ambito_id, {permiso} if isinstance(permiso, Permiso) else permiso)\n", ""),
    ("K1", "proyección de otro lector", K, "return b.vault_id, b.revision, f\"{ctx.model_dump_json()}{variante}\"", "return b.vault_id, b.revision, ctx.usuario_id or ''"),
    ("K2", "proyección de otra revisión", K, "            if par is None or par[0] is not b:\n                return None", "            if par is None:\n                return None"),
    ("I3", "registros de otra bóveda", I, 'if any(r.get("vault_id") != vault_id for r in rs):', "if False:"),
]


def ejecutar(raiz: Path, *pruebas: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, "-m", "pytest", *(f"web/tests/test_{p}.py" for p in pruebas), "-q", "-x", "--tb=line", "-p", "no:cacheprovider"], cwd=raiz,
                       capture_output=True, text=True, timeout=600,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})      # un .pyc del mismo segundo y tamaño taparía la mutación
    fallo = " ".join(x for x in r.stdout.splitlines() if x.startswith(("FAILED", "ERROR", "E  ")) or "Error" in x[:200])
    return r.returncode, fallo


def main() -> int:
    prefijos = tuple(sys.argv[1:])
    elegidas = [m for m in MUTACIONES if not prefijos or m[0].startswith(prefijos)]
    malas = [m[0] for m in elegidas if (RAIZ / "web/s9k_web" / m[2]).read_text(encoding="utf-8").count(m[3]) != 1]
    if malas:
        print(f"RESULTADO: mutaciones no aplicables: {malas}")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        raiz = Path(tmp)
        for d in ("web", "integration", "contracts"):
            shutil.copytree(RAIZ / d, raiz / d, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.egg-info"))
        rc, fallo = ejecutar(raiz, "cuentas", "ordenes", "no_interferencia", "lectura", "direccion")
        print(f"BASE: rc={rc} {fallo}", flush=True)
        if rc:
            return 2
        vivas = []
        for ident, fuga, fichero, original, mutado in elegidas:
            f = raiz / "web/s9k_web" / fichero
            limpio = f.read_text(encoding="utf-8")
            f.write_text(limpio.replace(original, mutado), encoding="utf-8")
            rc, fallo = ejecutar(raiz, *(("cuentas", "ordenes") if ident.startswith(DE_GESTION) else ("no_interferencia", "lectura", "direccion")))
            f.write_text(limpio, encoding="utf-8")
            if rc != 1:
                vivas.append(ident)
            print(f"{ident} [{fuga}]: {'DETECTADA' if rc == 1 else f'NO DETECTADA (rc={rc})'} {fallo[:260]}", flush=True)
    print(f"RESULTADO: {'todas detectadas' if not vivas else f'sin detectar {vivas}'} ({len(elegidas)})")
    return 1 if vivas else 0


if __name__ == "__main__":
    raise SystemExit(main())
