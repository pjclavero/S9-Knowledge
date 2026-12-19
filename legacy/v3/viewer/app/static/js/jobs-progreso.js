/**
 * jobs-progreso.js — refresco del progreso de un trabajo EN CURSO (carril D).
 *
 * Pide `/api/jobs/{id}` cada pocos segundos y rellena los elementos
 * `[data-progreso-campo]` de la ficha con el bloque `progreso` que el
 * servidor ya ha curado (`app.jobs_progreso`). Solo `textContent`: nunca
 * HTML. Cuando el trabajo deja de estar en curso, recarga la página UNA vez
 * para que aparezcan el resultado final y las acciones que correspondan.
 */
(function () {
  "use strict";

  var caja = document.querySelector('[data-role="progreso-trabajo"]');
  if (!caja || caja.getAttribute("data-en-curso") !== "si") return;
  var jobId = caja.getAttribute("data-job-id");
  if (!jobId) return;

  var INTERVALO_MS = 5000;
  var CAMPOS = [
    "fragmentos_hechos", "fragmentos_total", "porcentaje",
    "entidades_propuestas", "entidades_aplicadas",
    "relaciones_propuestas", "relaciones_aplicadas",
    "en_revision", "proveedor", "modelo", "segundos_por_fragmento",
    "modelo_llamadas", "modelo_contexto", "modelo_tokens_prompt",
    "modelo_tokens_generados", "modelo_segundos_carga", "modelo_segundos_prompt",
    "modelo_segundos_generacion", "modelo_errores", "modelo_texto_recortado",
    "modelo_respuestas_cortadas", "modelo_partes_perdidas",
    "modelo_esperas_de_carga", "modelo_segundos_esperando_carga",
    "modelo_entidades_omitidas", "diagnosticos"
  ];

  function texto(valor) {
    return (valor === null || valor === undefined || valor === "") ? "—" : String(valor);
  }

  function pintar(pr) {
    CAMPOS.forEach(function (campo) {
      var el = caja.querySelector('[data-progreso-campo="' + campo + '"]');
      if (el) el.textContent = texto(pr[campo]);
    });
    var err = caja.querySelector('[data-progreso-campo="errores"]');
    if (err) err.textContent = (pr.errores && pr.errores.length) ? pr.errores.join(", ") : "—";
    var barra = caja.querySelector("[data-progreso-barra]");
    if (barra) {
      if (typeof pr.porcentaje === "number") {
        barra.value = pr.porcentaje;
        barra.hidden = false;
      } else {
        barra.hidden = true;
      }
    }
  }

  function consultar() {
    fetch("/api/jobs/" + encodeURIComponent(jobId), {
      headers: { accept: "application/json" },
      credentials: "same-origin"
    })
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (data) {
        if (!data || !data.ok || !data.job) return;
        var pr = data.job.progreso || {};
        pintar(pr);
        if (pr.en_curso) {
          window.setTimeout(consultar, INTERVALO_MS);
        } else {
          window.location.reload();
        }
      })
      .catch(function () {
        // Fallo de red puntual: se vuelve a intentar sin romper la ficha.
        window.setTimeout(consultar, INTERVALO_MS * 2);
      });
  }

  window.setTimeout(consultar, INTERVALO_MS);
})();
