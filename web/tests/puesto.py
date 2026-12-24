"""El servidor montado de verdad sobre la bóveda de `mundo`: base de cuentas, accesos, lectura y órdenes."""
from __future__ import annotations

import os
import time

from mundo import ANA, BRUNO, CAMPANA, P1_, P2_, R, T, V, Mundo, TODOS
from s9k_integracion.administracion_proveedores import AdministracionProveedores
from s9k_integracion.cola import Cola
from s9k_integracion.lector_bovedas import LectorBovedas
from s9k_integracion.origenes import AdministracionOrigenes
from s9k_web import (AdministracionAccesos, Autenticacion, Base, DirectorioPersistente, Seleccion, ServicioLectura, ServicioOrdenes,
                     Trabajos)
from s9k_web.primer_administrador import crear

CLAVE = "clave falsa de prueba"
C_ = CAMPANA.ambito_id
CASI = sorted(p.value for p in TODOS)


class Puesto:
    def __init__(self, ruta, mundo: Mundo) -> None:
        self.ahora, self.mundo, self.ruta = 1_000_000.0, mundo, ruta / "web.db"
        self.raiz = crear(self.ruta, "Raíz", CLAVE)
        self.base = Base(self.ruta, lambda: self.ahora)
        self.cuentas, self.directorio = Autenticacion(self.base), DirectorioPersistente(self.base)
        self.lectura = ServicioLectura(mundo.almacen, self.directorio, self.directorio.ver_como, reloj=lambda: T)
        self.accesos = AdministracionAccesos(self.base, self.lectura).en(Seleccion())
        (ruta / "montaje" / V).mkdir(parents=True)
        self.origen = ruta / "montaje" / V            # así la carpeta tiene el mismo id que la bóveda publicada
        self.cola = Cola(ruta / "cola.db")
        self.lector = LectorBovedas(ruta / "montaje", ruta / "inventario.db", self.cola, estable_s=0)
        self.proveedores = AdministracionProveedores(ruta / "proveedores", env={})
        self.ordenes = ServicioOrdenes(self.lectura, mundo.esc, self.base, proveedores=self.proveedores,
                                       trabajos=Trabajos(self.cola, self.lector, mundo.esc, self.proveedores.historial),
                                       origenes=AdministracionOrigenes(ruta / "origenes", env={}), reloj=lambda: T).en(Seleccion())
        a = self.accesos
        self.ids = {}
        for n in ("general", "directora", "directora2", "jugador", "administradora", "ajena"):
            self.ids[n] = self.crear(n)
            if n != "ajena":
                a.fijar_acceso(self.raiz, V, self.ids[n], True, "prueba")
        for n, amb, permisos in (("general", R, CASI), ("directora", P1_, CASI), ("directora2", P2_, CASI), ("administradora", R, ["administrar"])):
            a.fijar_permisos(self.raiz, V, self.ids[n], amb, permisos, "prueba")
        for n, ambs in (("general", (C_, P1_, P2_)), ("directora", (C_, P1_)), ("directora2", (C_, P2_)), ("jugador", (C_, P1_))):
            for x in ambs:
                a.fijar_pertenencia(self.raiz, V, self.ids[n], x, True, "prueba")
        for n, amb, orden in (("general", P1_, 6), ("general", P2_, 6), ("directora", P1_, 6), ("directora2", P2_, 6), ("jugador", P1_, 4)):
            a.fijar_tope(self.raiz, V, self.ids[n], amb, orden, "prueba")
        for x, orden in ((ANA, 4), (BRUNO, 6)):
            a.registrar_personaje(self.ids["directora"], V, x, P1_, "prueba")
            a.fijar_tope(self.ids["directora"], V, x, P1_, orden, "prueba", personaje_de=P1_)
        a.vincular(self.ids["directora"], V, self.ids["jugador"], ANA, P1_, True, "prueba")

    def __getitem__(self, nombre: str) -> str:
        return self.ids[nombre]

    def crear(self, nombre: str) -> str:
        x = self.cuentas.crear_cuenta(self.raiz, nombre, "prueba")
        self.cuentas.canjear_codigo(nombre, x.codigo, CLAVE, f"alta de {nombre}")
        return x.persona_id

    def abrir(self, quien, **sel):
        return self.lectura.abrir(V, self.ids.get(quien, quien), Seleccion(**sel))

    def registro(self) -> list[dict]:
        with self.base.leer() as c:
            return [dict(r) for r in c.execute("SELECT * FROM registro ORDER BY n")]

    def fichero(self, nombre: str, texto: str = "texto") -> None:
        p = self.origen / nombre
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(texto, encoding="utf-8")
        os.utime(p, (time.time() - 3600,) * 2)

    def pasadas(self) -> None:
        self.lector.pasada()
        self.lector.pasada()                                  # la segunda, ya estable


__all__ = [n for n in dir() if not n.startswith("__")]
