/*
 * Barangay border check for site visit and monitoring photos.
 *
 * Every photo with GPS must be inside the site's barangay, or within
 * 30 m of its outline (outlines are approximate, phone GPS drifts). A
 * photo further out is listed ("Photo 3 is outside Bacag.") and Submit
 * is disabled, with the reason shown beside it. The server refuses the
 * same case with the same message (border_problems() in
 * app/services/monitoring.py), so turning the script off changes nothing.
 * Photos with no GPS are not blocked; the server flags them, as before.
 *
 * Markup:
 *   <input type="file" data-border-label="Photo">   (or "Corner")
 *   <div data-border-msg hidden></div>              inside the same form
 * The outline comes from <script id="border-check-config"> {barangay,
 * barangayName}, or from BorderCheck.setOutline(geometry, name) on pages
 * that pick the site after loading (the monitoring report).
 * Needs geo-check.js and exifr (partials/_photo_preview.html).
 */
(function () {
  "use strict";

  let outline = null, name = "the barangay";
  try {
    const cfg = JSON.parse(document.getElementById("border-check-config").textContent) || {};
    outline = cfg.barangay || null;
    name = cfg.barangayName || name;
  } catch (e) { /* set later by setOutline */ }

  const gpsCache = new WeakMap();      // File -> Promise<{lat, lng} | null>
  function gpsOf(file) {
    if (!gpsCache.has(file)) {
      const p = (window.exifr && typeof window.exifr.gps === "function")
        ? window.exifr.gps(file).then(function (g) {
            return g && isFinite(g.latitude) && isFinite(g.longitude)
              ? { lat: g.latitude, lng: g.longitude } : null;
          }, function () { return null; })
        : Promise.resolve(null);
      gpsCache.set(file, p);
    }
    return gpsCache.get(file);
  }

  const forms = new Set();
  let token = 0;

  function check(form) {
    const mine = ++token;
    const inputs = Array.prototype.slice.call(form.querySelectorAll("input[data-border-label]"));
    const jobs = [];
    inputs.forEach(function (input) {
      Array.prototype.forEach.call(input.files || [], function (file, i) {
        jobs.push(gpsOf(file).then(function (g) {
          if (!g || !outline) return null;
          const out = window.GeoCheck.metresOutside(outline, g.lat, g.lng);
          return out !== null && out > window.GeoCheck.TOLERANCE_M
            ? input.dataset.borderLabel + " " + (i + 1) + " is outside " + name + "."
            : null;
        }));
      });
    });
    Promise.all(jobs).then(function (results) {
      if (mine !== token) return;                 // the photos changed meanwhile
      show(form, results.filter(Boolean));
    });
  }

  function show(form, problems) {
    const box = form.querySelector("[data-border-msg]");
    const blocked = problems.length > 0;
    form.querySelectorAll('button[type="submit"]').forEach(function (b) {
      b.disabled = blocked;
      if (blocked) b.setAttribute("aria-describedby", "border-check-reason");
      else b.removeAttribute("aria-describedby");
    });
    if (!box) return;
    box.hidden = !blocked;
    box.id = "border-check-reason";
    box.innerHTML = "";
    if (!blocked) return;
    const head = document.createElement("strong");
    head.textContent = "Submit is turned off: these photos were taken outside "
      + name + " (more than " + window.GeoCheck.TOLERANCE_M + " m from its outline). "
      + "Remove them, or retake them on the site.";
    const ul = document.createElement("ul");
    problems.forEach(function (p) {
      const li = document.createElement("li");
      li.textContent = p;
      ul.appendChild(li);
    });
    box.appendChild(head);
    box.appendChild(ul);
  }

  function watch(input) {
    const form = input.form;
    if (!form) return;
    forms.add(form);
    ["change", "upload:files"].forEach(function (ev) {
      input.addEventListener(ev, function () { check(form); });
    });
  }

  function init() {
    document.querySelectorAll("input[data-border-label]").forEach(watch);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();

  window.BorderCheck = {
    setOutline: function (geometry, barangayName) {
      outline = geometry || null;
      name = barangayName || "the barangay";
      forms.forEach(check);
    },
  };
})();
