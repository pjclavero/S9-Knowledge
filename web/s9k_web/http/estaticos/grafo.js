"use strict";
/* El dibujo del grafo. Pide vecindades al servidor, que ya solo da lo que quien mira puede ver, y las coloca.
   Todo texto entra como texto (textContent) y toda dirección viene del servidor. */
(() => {
  const raiz = document.getElementById("grafo");
  if (!raiz || !window.fetch) return;
  const SVG = "http://www.w3.org/2000/svg";
  const TOPE = Number(raiz.dataset.tope), PASO = Number(raiz.dataset.paso);
  const RADIO = 11, LARGO = 130, CON_TEXTO = 24, LETRA = 14;
  const estado = raiz.querySelector(".estado"), lienzo = raiz.querySelector(".lienzo"), panel = raiz.querySelector(".panel");
  const tabla = document.querySelector("#relaciones tbody"), recorte = document.getElementById("recorte");
  const nodos = new Map(), aristas = new Map();
  let lineas = [];                                  // lo que se dibuja: las que dicen lo mismo de las mismas dos van en una
  const vista = { x: 0, y: 0, escala: 1 };
  let centro = null, elegido = null, activo = null, ocupado = false, arrastre = null;

  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("role", "group");
  svg.setAttribute("aria-label", "Dibujo del grafo");
  const capaAristas = document.createElementNS(SVG, "g"), capaNodos = document.createElementNS(SVG, "g");
  svg.append(capaAristas, capaNodos);
  lienzo.append(svg);

  const de = (etiqueta, texto, clase) => {
    const e = document.createElement(etiqueta);
    if (texto !== undefined) e.textContent = texto;
    if (clase) e.className = clase;
    return e;
  };
  const enSvg = (etiqueta, clase) => {
    const e = document.createElementNS(SVG, etiqueta);
    if (clase) e.setAttribute("class", clase);
    return e;
  };
  const enlace = (texto, direccion) => {
    const a = de("a", texto);
    a.href = direccion;
    return a;
  };
  const orden = new Intl.Collator("es", { numeric: true });     // «Vecina 2» antes que «Vecina 10»
  const cuantas = (n, una, varias) => `${n} ${n === 1 ? una : varias}`;
  const suyas = (id) => [...aristas.values()].filter((a) => a.de === id || a.a === id);
  const relacion = (a) => (a.niega ? "no " : "") + a.relacion;
  /* En pantalla, la letra y los círculos no bajan de su tamaño por mucho que se aleje. */
  const letra = () => LETRA / vista.escala, radio = () => RADIO / Math.min(1, vista.escala);
  const corto = (t) => (t.length > 26 ? `${t.slice(0, 25)}…` : t);

  function decir(extra) {
    const partes = [`${cuantas(nodos.size, "entidad", "entidades")} y ${cuantas(aristas.size, "relación", "relaciones")} en el dibujo; como mucho, ${TOPE} entidades.`];
    if (extra) partes.push(extra);
    estado.textContent = partes.join(" ");
  }

  /* ---------------------------------------------------------------- datos */
  async function pedir(direccion, limite) {
    const u = new URL(direccion, location.href);
    u.searchParams.set("limite", String(limite));
    const r = await fetch(u, { headers: { accept: "application/json" }, credentials: "same-origin" });
    if (!r.ok || !(r.headers.get("content-type") || "").includes("application/json")) throw new Error("sin datos");
    return r.json();
  }

  /* Devuelve cuántas entidades no han cabido. */
  function juntar(datos) {
    const origen = nodos.get(datos.centro), nuevos = datos.nodos.filter((n) => !nodos.has(n.id));
    nuevos.sort((p, q) => (q.id === datos.centro) - (p.id === datos.centro));
    const caben = nuevos.slice(0, Math.max(0, TOPE - nodos.size));
    caben.forEach((n, i) => {
      const giro = i * 2.399963, lejos = LARGO * (0.6 + 0.12 * Math.sqrt(i));
      const primero = !origen && n.id === datos.centro;
      nodos.set(n.id, { ...n, limite: 0, recortado: false,
        x: primero ? 0 : (origen ? origen.x : 0) + Math.cos(giro) * lejos,
        y: primero ? 0 : (origen ? origen.y : 0) + Math.sin(giro) * lejos });
    });
    const nombre = (i) => nodos.get(i)?.nombre || "";
    datos.aristas.sort((p, q) => orden.compare(nombre(p.de) + p.relacion + nombre(p.a), nombre(q.de) + q.relacion + nombre(q.a)));
    for (const a of datos.aristas) if (nodos.has(a.de) && nodos.has(a.a)) aristas.set(a.id, a);
    const n = nodos.get(datos.centro);
    n.limite = datos.limite;
    n.recortado = datos.recortado;
    return nuevos.length - caben.length;
  }

  const recortes = (n) => (n.recortado ? ` De ${n.nombre} hay más a tu vista: ${n.limite < TOPE ? "vuelve a ampliarla" : "míralas en su ficha"}.` : "");

  async function ampliar(n) {
    if (ocupado) return;
    ocupado = true;
    decir(`Pidiendo las relaciones de ${n.nombre}…`);
    try {
      const antes = nodos.size, datos = await pedir(n.vecindad, Math.min(TOPE, n.limite ? n.limite * 2 : PASO));
      if (!nodos.has(n.id)) return;                 // se quitó mientras llegaba
      const fuera = juntar(datos);
      colocar();
      pintar();
      elegir(n.id);
      encajar();
      const mas = nodos.size - antes;
      decir((mas ? `${cuantas(mas, "entidad nueva", "entidades nuevas")}.` : "No hay entidades nuevas.") +
        (fuera ? ` ${cuantas(fuera, "entidad no cabe", "entidades no caben")}: quita alguna o empieza por otra.` : "") + recortes(n));
      n.grupo.focus({ preventScroll: true });
    } catch {
      decir("No se ha podido ampliar. Vuelve a cargar la página e inténtalo de nuevo.");
    } finally {
      ocupado = false;
    }
  }

  function quitar(n) {
    nodos.delete(n.id);
    for (const a of suyas(n.id)) aristas.delete(a.id);
    for (const i of [...nodos.keys()]) if (i !== centro && !suyas(i).length) nodos.delete(i);
    colocar();
    pintar();
    elegir(centro);
    encajar();
    decir(`Has quitado ${n.nombre} del dibujo. En la bóveda no cambia nada.`);
    nodos.get(centro).grupo.focus({ preventScroll: true });
  }

  /* ------------------------------------------------------------ colocación */
  function colocar() {
    const ns = [...nodos.values()], es = [...aristas.values()].filter((a) => a.de !== a.a);
    for (let paso = 0, calor = 40; paso < 260; paso++, calor *= 0.982) {
      for (const n of ns) { n.fx = -n.x * 0.012; n.fy = -n.y * 0.012; }
      for (let i = 0; i < ns.length; i++) {
        for (let j = i + 1; j < ns.length; j++) {
          const p = ns[i], q = ns[j];
          let dx = p.x - q.x, dy = p.y - q.y;
          if (!dx && !dy) { dx = 0.1 * (i + 1); dy = 0.1; }
          const d2 = Math.max(dx * dx + dy * dy, 100), f = (LARGO * LARGO * 0.09) / d2;
          p.fx += dx * f; p.fy += dy * f;
          q.fx -= dx * f; q.fy -= dy * f;
        }
      }
      for (const a of es) {
        const p = nodos.get(a.de), q = nodos.get(a.a), dx = q.x - p.x, dy = q.y - p.y, d = Math.hypot(dx, dy) || 1;
        const f = ((d - LARGO) / d) * 0.08;
        p.fx += dx * f; p.fy += dy * f;
        q.fx -= dx * f; q.fy -= dy * f;
      }
      for (const n of ns) {
        const d = Math.hypot(n.fx, n.fy) || 1, m = Math.min(d, calor);
        n.x += (n.fx / d) * m;
        n.y += (n.fy / d) * m;
      }
    }
  }

  /* ---------------------------------------------------------------- dibujo */
  function trazar(a) {
    const p = nodos.get(a.de), q = nodos.get(a.a), { camino, texto, punta, aspa, fondo } = a.piezas, R = radio(), u = R / RADIO;
    /* El texto va sobre un fondo: si no, la línea asoma entre las palabras. */
    const tapar = () => {
      const c = texto.getBBox();
      for (const [k, v] of Object.entries({ x: c.x - 3 * u, y: c.y - u, width: c.width + 6 * u, height: c.height + 2 * u })) fondo.setAttribute(k, v);
    };
    const tachar = (x, y) => { if (aspa) aspa.setAttribute("d", `M ${x - 6 * u} ${y - 6 * u} L ${x + 6 * u} ${y + 6 * u} M ${x - 6 * u} ${y + 6 * u} L ${x + 6 * u} ${y - 6 * u}`); };
    if (p === q) {
      camino.setAttribute("d", `M ${p.x - 6 * u} ${p.y - R} C ${p.x - 40 * u} ${p.y - 60 * u}, ${p.x + 40 * u} ${p.y - 60 * u}, ${p.x + 6 * u} ${p.y - R}`);
      texto.setAttribute("x", p.x);
      texto.setAttribute("y", p.y - 52 * u);
      tachar(p.x + 23 * u, p.y - 40 * u);
      tapar();
      return;
    }
    /* Las que unen las mismas dos entidades se separan en curvas. El lado no depende de cuál es el origen. */
    const signo = a.de < a.a ? 1 : -1, dx = q.x - p.x, dy = q.y - p.y, d = Math.hypot(dx, dy) || 1;
    const cx = (p.x + q.x) / 2 - (dy / d) * a.curva * signo, cy = (p.y + q.y) / 2 + (dx / d) * a.curva * signo;
    const hacia = (n, r) => {
      const ex = cx - n.x, ey = cy - n.y, l = Math.hypot(ex, ey) || 1;
      return [n.x + (ex / l) * r, n.y + (ey / l) * r, ex / l, ey / l];
    };
    const [ax, ay] = hacia(p, R + u), [bx, by, ux, uy] = hacia(q, R + (a.dirigida ? 3 : 1) * u);
    camino.setAttribute("d", `M ${ax} ${ay} Q ${cx} ${cy} ${bx} ${by}`);
    texto.setAttribute("x", (ax + 2 * cx + bx) / 4);
    texto.setAttribute("y", (ay + 2 * cy + by) / 4 + letra() * 0.3);
    tapar();
    const t = 0.78, enCurva = (desde, medio, fin) => (1 - t) * (1 - t) * desde + 2 * t * (1 - t) * medio + t * t * fin;
    tachar(enCurva(ax, cx, bx), enCurva(ay, cy, by));             // cerca del destino, lejos del texto
    if (punta) {                                    // de la base, a 10 del borde, a la entidad de destino
      const x = bx + ux * 10 * u, y = by + uy * 10 * u;
      punta.setAttribute("points", `${bx},${by} ${x - uy * 5 * u},${y + ux * 5 * u} ${x + uy * 5 * u},${y - ux * 5 * u}`);
    }
  }

  function mover(n) {
    n.grupo.setAttribute("transform", `translate(${n.x} ${n.y})`);
  }

  function pintar() {
    capaAristas.replaceChildren();
    capaNodos.replaceChildren();
    const iguales = new Map(), pares = new Map();
    for (const a of aristas.values()) {
      const extremos = a.dirigida ? [a.de, a.a] : [a.de, a.a].sort(), clave = JSON.stringify([extremos, a.dirigida, relacion(a), a.matices]);
      if (iguales.has(clave)) iguales.get(clave).suyas.push(a);
      else iguales.set(clave, { ...a, suyas: [a] });
    }
    lineas = [...iguales.values()];
    for (const a of lineas) {
      const par = [a.de, a.a].sort().join(" ");
      pares.set(par, [...(pares.get(par) || []), a]);
    }
    for (const varias of pares.values()) varias.forEach((a, i) => { a.curva = (i - (varias.length - 1) / 2) * 44; });
    for (const a of lineas) {
      const g = enSvg("g", `arista${a.matices.length ? " matizada" : ""}${a.niega ? " negada" : ""}`);
      const camino = enSvg("path"), texto = enSvg("text"), punta = a.dirigida && a.de !== a.a ? enSvg("polygon") : null;
      const aspa = a.niega ? enSvg("path", "aspa") : null, fondo = enSvg("rect");
      texto.textContent = corto(relacion(a)) + (a.matices.length ? ` (${a.matices.join(", ")})` : "") + (a.suyas.length > 1 ? ` × ${a.suyas.length}` : "");
      g.setAttribute("aria-hidden", "true");
      g.append(camino, ...(punta ? [punta] : []), ...(aspa ? [aspa] : []), fondo, texto);
      a.piezas = { camino, texto, punta, aspa, fondo };
      a.grupo = g;
      capaAristas.append(g);
    }
    if (!nodos.has(activo)) activo = centro;
    for (const n of nodos.values()) {
      const g = enSvg("g", `nodo${n.id === centro ? " centro" : ""}`), punto = enSvg("circle"), foco = enSvg("circle", "foco"), texto = enSvg("text");
      n.piezas = { punto, foco, texto };
      texto.textContent = corto(n.nombre);
      g.setAttribute("role", "button");
      g.setAttribute("tabindex", n.id === activo ? "0" : "-1");
      g.setAttribute("aria-pressed", String(n.id === elegido));
      g.setAttribute("aria-label", `${n.nombre}, ${n.tipo}, ${cuantas(suyas(n.id).length, "relación", "relaciones")} en el dibujo`);
      g.append(foco, punto, texto);
      g.addEventListener("keydown", (ev) => tecla(ev, n));
      g.addEventListener("pointerdown", (ev) => coger(ev, n));
      n.grupo = g;
      capaNodos.append(g);
      mover(n);
    }
    filas();
  }

  function filas() {
    if (!tabla) return;
    if (recorte) recorte.hidden = !nodos.get(centro).recortado;
    const celda = (titulo, ...hijos) => {
      const td = de("td");
      td.dataset.titulo = titulo;
      td.append(...hijos);
      return td;
    };
    tabla.replaceChildren(...[...aristas.values()].map((a) => {
      const tr = de("tr"), p = nodos.get(a.de), q = nodos.get(a.a);
      tr.append(celda("De", enlace(p.nombre, p.grafo)), celda("Relación", ...(a.niega ? [de("strong", "no"), " "] : []), a.relacion),
        celda("A", enlace(q.nombre, q.grafo)), celda("Matices", ...a.matices.flatMap((x) => [de("span", x, "marca-matiz"), " "])),
        celda("Afirmación", enlace("Ver su cita", a.afirmacion)));
      return tr;
    }));
  }

  /* ------------------------------------------------------------- etiquetas */
  /* Primero las de lo elegido; después, las que quepan sin pisar otra ni un círculo. Las demás salen al acercar o al elegir. */
  function rotular() {
    const puestas = [], R = radio(), margen = 2 / vista.escala;
    const caja = (t, x, y) => {
      const c = t.getBBox();
      return [c.x + x - margen, c.y + y - margen, c.x + x + c.width + margen, c.y + y + c.height + margen];
    };
    const pisa = (p, q) => p[0] < q[2] && q[0] < p[2] && p[1] < q[3] && q[1] < p[3];
    const cabe = (c, propio) => {
      if (puestas.some((p) => pisa(c, p)) || [...nodos.values()].some((n) => n !== propio && pisa(c, [n.x - R, n.y - R, n.x + R, n.y + R]))) return false;
      puestas.push(c);
      return true;
    };
    const vecinas = new Set(suyas(elegido).flatMap((a) => [a.de, a.a]));
    const peso = (n) => (n.id === elegido ? 1e6 : 0) + (n.id === centro ? 1e5 : 0) + (vecinas.has(n.id) ? 1e4 : 0) + suyas(n.id).length;
    for (const n of [...nodos.values()].sort((p, q) => peso(q) - peso(p))) {
      const c = caja(n.piezas.texto, n.x, n.y), forzada = n.id === elegido;
      if (forzada) puestas.push(c);
      n.grupo.classList.toggle("callado", !forzada && !cabe(c, n));
    }
    const cerca = (a) => a.de === elegido || a.a === elegido;
    for (const a of [...lineas].sort((p, q) => (q.niega - p.niega) || (cerca(q) - cerca(p)))) {
      const toca = lineas.length <= CON_TEXTO || cerca(a);
      a.grupo.classList.toggle("rotulada", toca && cabe(caja(a.piezas.texto, 0, 0), null));
    }
  }

  function medir() {
    const R = radio(), t = letra();
    svg.setAttribute("font-size", t);
    capaAristas.setAttribute("font-size", t * 0.93);
    for (const n of nodos.values()) {
      n.piezas.punto.setAttribute("r", R);
      n.piezas.foco.setAttribute("r", R * 1.55);
      n.piezas.texto.setAttribute("y", R + t * 1.05);
    }
    lineas.forEach(trazar);
    rotular();
  }

  /* ---------------------------------------------------------------- vista */
  let medida = 0;
  function mirar() {
    const w = lienzo.clientWidth || 600, h = svg.clientHeight || 400;
    svg.setAttribute("viewBox", `${vista.x - w / vista.escala / 2} ${vista.y - h / vista.escala / 2} ${w / vista.escala} ${h / vista.escala}`);
    if (medida !== vista.escala) {
      medida = vista.escala;
      medir();
    }
  }

  function encajar() {
    const xs = [...nodos.values()].map((n) => n.x), ys = [...nodos.values()].map((n) => n.y);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    vista.x = (x0 + x1) / 2;
    vista.y = (y0 + y1) / 2;
    vista.escala = Math.max(0.15, Math.min(1.3, ((lienzo.clientWidth || 600) - 110) / (x1 - x0 || 1), ((svg.clientHeight || 400) - 90) / (y1 - y0 || 1)));
    medida = 0;                                     // aunque la escala no cambie, lo dibujado sí
    mirar();
  }

  function acercar(cuanto) {
    vista.escala = Math.max(0.15, Math.min(4, vista.escala * cuanto));
    mirar();
  }

  /* -------------------------------------------------------------- elección */
  function elegir(id) {
    elegido = activo = id;
    for (const n of nodos.values()) {
      n.grupo.classList.toggle("elegido", n.id === id);
      n.grupo.setAttribute("aria-pressed", String(n.id === id));
      n.grupo.setAttribute("tabindex", n.id === id ? "0" : "-1");
    }
    for (const a of lineas) a.grupo.classList.toggle("cercana", a.de === id || a.a === id);
    if (medida) rotular();
    const n = nodos.get(id), lista = de("ul"), acciones = de("p", undefined, "acciones"), botones = de("p");
    for (const a of lineas.filter((x) => x.de === id || x.a === id)) {
      const li = de("li");
      li.append(`${nodos.get(a.de).nombre} — ${relacion(a)} — ${nodos.get(a.a).nombre} `);
      for (const x of a.matices) li.append(de("span", x, "marca-matiz"), " ");
      a.suyas.forEach((x, i) => li.append(i ? " " : "", enlace(a.suyas.length > 1 ? `Ver la cita ${i + 1}` : "Ver su cita", x.afirmacion)));
      lista.append(li);
    }
    acciones.append(enlace("Ver su ficha", n.ficha));
    if (id !== centro) acciones.append(enlace("Empezar aquí", n.grafo));
    const boton = (texto, clase, hacer) => {
      const b = de("button", texto, clase);
      b.type = "button";
      b.addEventListener("click", hacer);
      botones.append(b);
      return b;
    };
    if (!n.limite || (n.recortado && n.limite < TOPE)) boton(n.limite ? "Ampliar más" : "Ampliar desde aquí", undefined, () => ampliar(n)).dataset.orden = "ampliar";
    if (id !== centro) boton("Quitar del dibujo", "discreto", () => quitar(n));
    panel.replaceChildren(de("h3", n.nombre), de("p", n.tipo, "tipo"), acciones, botones, lista);
    panel.hidden = false;
  }

  const TECLAS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  function tecla(ev, n) {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      elegir(n.id);
      return;
    }
    const hacia = TECLAS[ev.key];
    if (!hacia) return;
    ev.preventDefault();
    let mejor = null, coste = Infinity;
    for (const q of nodos.values()) {
      const dx = q.x - n.x, dy = q.y - n.y, avance = dx * hacia[0] + dy * hacia[1], lado = Math.abs(dx * hacia[1]) + Math.abs(dy * hacia[0]);
      if (q !== n && avance > 1 && avance + 2 * lado < coste) { mejor = q; coste = avance + 2 * lado; }
    }
    if (!mejor) return;
    n.grupo.setAttribute("tabindex", "-1");
    mejor.grupo.setAttribute("tabindex", "0");
    activo = mejor.id;
    mejor.grupo.focus({ preventScroll: true });
    vista.x = mejor.x;
    vista.y = mejor.y;
    mirar();
  }

  /* ---------------------------------------------------------- ratón y dedo */
  function coger(ev, n) {
    if (arrastre || ev.button) return;
    ev.stopPropagation();
    arrastre = { n, x: ev.clientX, y: ev.clientY, movido: false, quien: ev.pointerId };
    svg.setPointerCapture(ev.pointerId);
  }
  svg.addEventListener("pointerdown", (ev) => coger(ev, null));
  svg.addEventListener("pointermove", (ev) => {
    if (!arrastre || ev.pointerId !== arrastre.quien) return;
    const px = ev.clientX - arrastre.x, py = ev.clientY - arrastre.y, dx = px / vista.escala, dy = py / vista.escala;
    if (!arrastre.movido && Math.hypot(px, py) < 5) return;
    arrastre.movido = true;
    arrastre.x = ev.clientX;
    arrastre.y = ev.clientY;
    if (arrastre.n) {
      arrastre.n.x += dx;
      arrastre.n.y += dy;
      mover(arrastre.n);
      lineas.filter((a) => a.de === arrastre.n.id || a.a === arrastre.n.id).forEach(trazar);
    } else {
      vista.x -= dx;
      vista.y -= dy;
      mirar();
    }
  });
  svg.addEventListener("pointerup", (ev) => {
    if (!arrastre || ev.pointerId !== arrastre.quien) return;
    const { n, movido } = arrastre;
    arrastre = null;
    if (n && !movido) elegir(n.id);
    else if (n) rotular();
  });
  svg.addEventListener("pointercancel", () => { arrastre = null; });
  raiz.querySelector(".mandos").addEventListener("click", (ev) => {
    const mando = ev.target.dataset.orden;
    if (mando === "acercar") acercar(1.3);
    if (mando === "alejar") acercar(1 / 1.3);
    if (mando === "encajar") encajar();
  });
  window.addEventListener("resize", () => { if (nodos.size) mirar(); });

  /* ---------------------------------------------------------------- inicio */
  pedir(raiz.dataset.vecindad, PASO).then((datos) => {
    centro = datos.centro;
    juntar(datos);
    raiz.hidden = false;
    colocar();
    pintar();
    elegir(centro);
    encajar();
    decir(recortes(nodos.get(centro)).trim());
    raiz.dataset.listo = "si";
  }).catch(() => {
    raiz.hidden = false;
    raiz.querySelector(".mandos").hidden = true;
    lienzo.hidden = true;
    estado.textContent = "No se ha podido hacer el dibujo. Debajo tienes lo mismo en una tabla.";
    raiz.dataset.listo = "no";
  });
})();
