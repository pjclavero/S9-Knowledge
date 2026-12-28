"use strict";
/* Las horas llegan en UTC, y dicho. Aquí pasan a la de quien mira; también las de lo que se añade después («s9k:nuevo»). */
(() => {
  const aLaSuya = (raiz) => raiz.querySelectorAll("time[datetime]").forEach((t) => {
    const d = new Date(t.dateTime);
    if (Number.isNaN(d.getTime())) return;
    const dos = (n) => String(n).padStart(2, "0");
    t.title = `${t.textContent}`;
    t.textContent = `${dos(d.getDate())}-${dos(d.getMonth() + 1)}-${d.getFullYear()} ${dos(d.getHours())}:${dos(d.getMinutes())}`;
    t.dataset.local = "si";
  });
  aLaSuya(document);
  document.addEventListener("s9k:nuevo", (e) => aLaSuya(e.target));
})();
