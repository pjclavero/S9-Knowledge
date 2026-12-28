"use strict";
/* Mientras haya algo en marcha, la página se pone al día sola. Sin esto sigue valiendo recargarla.
   Nunca toca un formulario abierto ni lo que tiene el foco: entonces solo cambia el estado y el avance de cada fila. Pide una dirección
   aparte, que no cuenta como uso: dejarla abierta no alarga la sesión. */
(() => {
  const CADA_S = 20;
  const dicho = document.querySelector("#frescura");
  let ocupada = false, timbre = null;
  const vivo = () => document.querySelector("#vivo");
  if (!dicho || !vivo() || vivo().dataset.enMarcha !== "si") return;

  const hora = () => new Date().toLocaleTimeString("es", { hour12: false });
  const parar = (texto) => { clearInterval(timbre); timbre = null; dicho.textContent = texto; };
  const enUso = (e) => e.contains(document.activeElement) || e.querySelector("details[open]") !== null;

  function poner(nuevo) {
    const viejo = vivo();
    if (!enUso(viejo)) {
      const suyo = document.importNode(nuevo, true);
      viejo.replaceWith(suyo);
      suyo.dispatchEvent(new CustomEvent("s9k:nuevo", { bubbles: true }));
      return true;
    }
    const nuevos = new Map([...nuevo.querySelectorAll("[data-vivo]")].map((e) => [e.dataset.vivo, e]));
    viejo.querySelectorAll("[data-vivo]").forEach((e) => {
      const otro = nuevos.get(e.dataset.vivo);
      if (!otro || e.contains(document.activeElement)) return;
      e.replaceChildren(...document.importNode(otro, true).childNodes);
      e.dispatchEvent(new CustomEvent("s9k:nuevo", { bubbles: true }));
    });
    return false;
  }

  async function mirar() {
    if (document.hidden || ocupada) return;
    ocupada = true;
    try {
      const r = await fetch(vivo().dataset.alDia, { credentials: "same-origin", cache: "no-store" });
      if (r.redirected || (r.status >= 400 && r.status < 500)) {
        parar("Ha dejado de actualizarse: vuelve a cargar la página.");
        return;
      }
      const nuevo = r.ok ? new DOMParser().parseFromString(await r.text(), "text/html").querySelector("#vivo") : null;
      if (!nuevo) throw new Error("sin respuesta");
      const entero = poner(nuevo);
      if (entero && nuevo.dataset.enMarcha !== "si") parar(`Ya no hay nada en marcha. Actualizado a las ${hora()}.`);
      else dicho.textContent = `Se actualiza sola cada ${CADA_S} segundos. Última vez, a las ${hora()}.`;
    } catch {
      dicho.textContent = `No se ha podido actualizar a las ${hora()}. Se vuelve a intentar en ${CADA_S} segundos.`;
    } finally {
      ocupada = false;
    }
  }

  dicho.textContent = `Se actualiza sola cada ${CADA_S} segundos.`;
  timbre = setInterval(mirar, CADA_S * 1000);
})();
