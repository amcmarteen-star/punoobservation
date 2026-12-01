/*
 * Photo rules for site visit and monitoring photos. Block only, no
 * confirm dialog:
 *   - a photo with no GPS location:
 *       "Photo 2 has no location. Retake it with a GPS camera app."
 *   - a photo more than 30 m outside the site's barangay outline
 *     (outlines are approximate, phone GPS drifts): "Photo 3 is outside Bacag."
 * While anything is blocked, Save is disabled (greyed, not-allowed cursor)
 * and the reasons are listed beside it. The server refuses the same cases
 * with the same messages (border_problems() in app/services/monitoring.py),
 * so turning the script off changes nothing.
 * A file the browser cannot read (not a JPEG) is left to the server.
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

  // File -> Promise<{lat, lng} | "none" | "unknown">
  const gpsCache = new WeakMap();
  function gpsOf(file) {
    if (!gpsCache.has(file)) {
      const p = (window.exifr && typeof window.exifr.gps === "function")
        ? window.exifr.gps(file).then(function (g) {
            return g && isFinite(g.latitude) && isFinite(g.longitude)
              ? { lat: g.latitude, lng: g.longitude } : "none";
          }, function () { return "unknown"; })
        : Promise.resolve("unknown");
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
        const label = input.dataset.borderLabel + " " + (i + 1);
        jobs.push(gpsOf(file).then(function (g) {
          if (g === "none") return label + " has no location. Retake it with a GPS camera app.";
          if (g === "unknown" || !outline) return null;
          const out = window.GeoCheck.metresOutside(outline, g.lat, g.lng);
          return out !== null && out > window.GeoCheck.TOLERANCE_M
            ? label + " is outside " + name + "."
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
    head.textContent = "Save is turned off until these photos are fixed. "
      + "Remove them, or retake them on the site with a GPS camera app "
      + "(photos must be inside " + name + ", or within "
      + window.GeoCheck.TOLERANCE_M + " m of its outline).";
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
