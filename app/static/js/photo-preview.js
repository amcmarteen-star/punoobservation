/*
 * Photo preview cards for file fields.
 *
 * Markup: an upload drop zone (upload.js) whose input also has
 *     data-photo-preview
 *     data-photo-label="Corner photographs"   name used in warnings
 *     data-photo-gps                          show the GPS badge
 *     data-photo-min="4"                      corner counter, "2 of 4 ..."
 *     data-photo-unit="corners"               word for the counter
 *
 * upload.js keeps the chosen files and fires "upload:files"; this script
 * draws them as a grid of thumbnail cards and asks upload.js to remove a
 * file with "upload:remove". The server side is unchanged: it still reads
 * GPS from every photo and decides. The badges here are a preview only.
 *
 * Each card: thumbnail (click for a larger view), shortened name, size,
 * remove button, and with data-photo-gps a badge read in the browser by
 * exifr (static/vendor/exifr): "GPS ✓", "No GPS", or "GPS checked after
 * upload" when the file cannot be read. HEIC and files the browser cannot
 * draw get a placeholder; they still upload.
 *
 * The same photo (same name and size) in two fields of one form, or
 * twice in one field, gets a warning naming the field that has it first.
 * It is a warning only; nothing is blocked.
 *
 * Object URLs are revoked when a card goes away and when the form is
 * sent.
 */
(function () {
  "use strict";

  var ICON_X = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>';
  var ICON_IMG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg>';
  var ICON_DOC = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>';

  var NO_PREVIEW = "Preview not available, the file will still upload";

  // ---- small helpers (pure) -------------------------------------------------

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function fmtBytes(n) {
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / 1024 / 1024).toFixed(1) + " MB";
  }

  // "IMG_20241102_093011.jpg" -> "IMG_2024…3011.jpg"
  function shortName(name, max) {
    max = max || 18;
    if (name.length <= max) return name;
    var dot = name.lastIndexOf(".");
    var ext = dot > 0 && name.length - dot <= 6 ? name.slice(dot) : "";
    var base = ext ? name.slice(0, dot) : name;
    var room = Math.max(4, max - ext.length - 1);
    var head = Math.ceil(room / 2), tail = Math.floor(room / 2);
    return base.slice(0, head) + "…" + base.slice(base.length - tail) + ext;
  }

  function kind(file) {
    var name = file.name.toLowerCase(), type = (file.type || "").toLowerCase();
    if (/\.(heic|heif)$/.test(name) || /hei[cf]/.test(type)) return "heic";
    if (type === "application/pdf" || /\.pdf$/.test(name)) return "pdf";
    if (type.indexOf("image/") === 0 || /\.(jpe?g|png|gif|webp|bmp)$/.test(name)) return "image";
    return "other";
  }

  /*
   * Duplicates across the photo fields of one form.
   *
   * fields: [{label: "Site photographs", files: [{name, size}, ...]}, ...]
   * Returns {"<fieldIndex>:<fileIndex>": "<label of the field that has it
   * first>"} for every copy after the first. Same file = same name and
   * size. Exported as PNOPhotoPreview.findDuplicates.
   */
  function findDuplicates(fields) {
    var first = {}, out = {};
    fields.forEach(function (field, fi) {
      (field.files || []).forEach(function (f, j) {
        var k = f.name + "|" + f.size;
        if (Object.prototype.hasOwnProperty.call(first, k)) {
          out[fi + ":" + j] = first[k];
        } else {
          first[k] = field.label;
        }
      });
    });
    return out;
  }

  function counterText(n, min, unit) {
    return n + " of " + min + " " + unit + " (minimum)";
  }

  // ---- state -----------------------------------------------------------------

  var urls = new Map();       // File -> object URL
  var gps = new WeakMap();    // File -> "yes" | "no" | "unknown" | Promise

  function urlFor(file) {
    if (!urls.has(file)) urls.set(file, URL.createObjectURL(file));
    return urls.get(file);
  }

  function revoke(file) {
    if (urls.has(file)) {
      URL.revokeObjectURL(urls.get(file));
      urls.delete(file);
    }
  }

  function revokeAll() {
    urls.forEach(function (u) { URL.revokeObjectURL(u); });
    urls.clear();
  }

  function readGps(file) {
    var known = gps.get(file);
    if (known && typeof known === "string") return Promise.resolve(known);
    if (known) return known;
    var p;
    if (!window.exifr || typeof window.exifr.gps !== "function") {
      p = Promise.resolve("unknown");
    } else {
      p = window.exifr.gps(file).then(function (g) {
        return g && isFinite(g.latitude) && isFinite(g.longitude) ? "yes" : "no";
      }, function () { return "unknown"; });
    }
    p = p.then(function (r) { gps.set(file, r); return r; });
    gps.set(file, p);
    return p;
  }

  var GPS_BADGE = {
    wait: '<span class="pp-gps pp-gps-wait">Reading GPS…</span>',
    yes: '<span class="pp-gps pp-gps-yes">GPS ✓</span>',
    no: '<span class="pp-gps pp-gps-no">No GPS</span>',
    unknown: '<span class="pp-gps pp-gps-unknown">GPS checked after upload</span>'
  };

  // ---- one field ---------------------------------------------------------------

  var fields = [];   // {input, label, files, grid, counter}

  function labelOf(input) {
    if (input.dataset.photoLabel) return input.dataset.photoLabel;
    var lab = input.id && document.querySelector('label[for="' + input.id + '"]');
    var text = lab ? lab.textContent : input.name;
    return text.replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").trim();
  }

  function setUp(input) {
    if (input.dataset.photoPreviewReady) return;
    input.dataset.photoPreviewReady = "1";

    var zone = input.closest(".up-zone") || input.parentNode;
    var field = {
      input: input,
      label: labelOf(input),
      files: [],
      gps: input.hasAttribute("data-photo-gps"),
      min: parseInt(input.dataset.photoMin || "0", 10),
      unit: input.dataset.photoUnit || "photos"
    };

    if (field.min) {
      field.counter = document.createElement("p");
      field.counter.className = "pp-count";
      field.counter.setAttribute("aria-live", "polite");
      zone.appendChild(field.counter);
    }
    field.grid = document.createElement("ul");
    field.grid.className = "pp-grid";
    field.grid.hidden = true;
    zone.appendChild(field.grid);

    input.addEventListener("upload:files", function (e) {
      var now = (e.detail && e.detail.files) || [];
      field.files.forEach(function (f) {
        if (now.indexOf(f) === -1) revoke(f);
      });
      field.files = now;
      renderForm(input.form);
    });

    field.grid.addEventListener("click", function (e) {
      var rm = e.target.closest(".pp-remove");
      if (rm) {
        input.dispatchEvent(new CustomEvent("upload:remove", {
          detail: { index: parseInt(rm.dataset.i, 10) }
        }));
        return;
      }
      var th = e.target.closest(".pp-thumb[data-i]");
      if (th) openModal(field.files[parseInt(th.dataset.i, 10)]);
    });

    fields.push(field);
    if (input.form && !input.form.dataset.photoPreviewForm) {
      input.form.dataset.photoPreviewForm = "1";
      // upload.js sends forms with files itself and says so; a form it
      // does not take over posts normally and the page unloads (pagehide)
      input.form.addEventListener("upload:sending", revokeAll);
    }
    render(field, {});
  }

  function cardHtml(field, file, i, dupOf) {
    var k = kind(file);
    var thumb;
    if (k === "image") {
      thumb = '<button type="button" class="pp-thumb" data-i="' + i + '" aria-label="Preview ' +
        esc(file.name) + '"><img src="' + esc(urlFor(file)) + '" alt="" loading="lazy" ' +
        'decoding="async" data-pp-img></button>';
    } else if (k === "pdf") {
      thumb = '<div class="pp-thumb pp-ph">' + ICON_DOC + '<span>PDF document</span></div>';
    } else {
      thumb = '<div class="pp-thumb pp-ph">' + ICON_IMG + '<span>' + NO_PREVIEW + '</span></div>';
    }
    var badge = field.gps && k !== "pdf"
      ? '<span class="pp-gps-slot" data-gps-i="' + i + '">' + GPS_BADGE.wait + '</span>' : "";
    return '<li class="pp-card' + (dupOf ? " is-dup" : "") + '">' + thumb +
      '<button type="button" class="pp-remove" data-i="' + i + '" aria-label="Remove ' +
      esc(file.name) + '" title="Remove">' + ICON_X + '</button>' +
      '<div class="pp-meta"><span class="pp-name" title="' + esc(file.name) + '">' +
      esc(shortName(file.name)) + '</span><span class="pp-size">' + fmtBytes(file.size) +
      '</span>' + badge + '</div>' +
      (dupOf ? '<p class="pp-dup" role="status">This photo is already added in ' +
        esc(dupOf) + '</p>' : "") +
      '</li>';
  }

  function render(field, dups) {
    var fi = fields.indexOf(field);
    field.grid.hidden = field.files.length === 0;
    field.grid.innerHTML = field.files.map(function (f, i) {
      return cardHtml(field, f, i, dups[fi + ":" + i]);
    }).join("");

    // an image the browser cannot draw becomes the placeholder
    Array.prototype.forEach.call(field.grid.querySelectorAll("img[data-pp-img]"), function (img) {
      img.addEventListener("error", function () {
        var btn = img.parentNode;
        var ph = document.createElement("div");
        ph.className = "pp-thumb pp-ph";
        ph.innerHTML = ICON_IMG + "<span>" + NO_PREVIEW + "</span>";
        btn.parentNode.replaceChild(ph, btn);
      }, { once: true });
    });

    if (field.gps) {
      field.files.forEach(function (f, i) {
        if (kind(f) === "pdf") return;
        readGps(f).then(function (r) {
          var slot = field.grid.querySelector('[data-gps-i="' + i + '"]');
          if (slot && field.files[i] === f) slot.innerHTML = GPS_BADGE[r];
        });
      });
    }

    if (field.counter) {
      var n = field.files.length;
      field.counter.textContent = counterText(n, field.min, field.unit);
      field.counter.classList.toggle("is-met", n >= field.min);
    }
  }

  function renderForm(form) {
    var group = fields.filter(function (f) { return f.input.form === form; });
    var dupsByGroup = findDuplicates(group.map(function (f) {
      return { label: f.label, files: f.files };
    }));
    // findDuplicates indexes by position in the group; render() by position
    // in all fields, so translate.
    var dups = {};
    Object.keys(dupsByGroup).forEach(function (k) {
      var parts = k.split(":");
      dups[fields.indexOf(group[+parts[0]]) + ":" + parts[1]] = dupsByGroup[k];
    });
    group.forEach(function (f) { render(f, dups); });
  }

  // ---- larger preview -----------------------------------------------------------

  var modal = null;

  function openModal(file) {
    if (!file) return;
    modal = modal || document.getElementById("pp-modal");
    if (!modal) return;
    var img = modal.querySelector("[data-pp-modal-img]");
    img.src = urlFor(file);
    img.alt = file.name;
    modal.querySelector("[data-pp-modal-name]").textContent =
      file.name + " · " + fmtBytes(file.size);
    modal.hidden = false;
    modal.querySelector("[data-pp-modal-close]").focus();
  }

  // The same larger view for a photo already on the server (a stored
  // request document), by URL instead of a picked File.
  function openUrl(url, name) {
    modal = modal || document.getElementById("pp-modal");
    if (!modal || !url) return;
    var img = modal.querySelector("[data-pp-modal-img]");
    img.src = url;
    img.alt = name || "";
    modal.querySelector("[data-pp-modal-name]").textContent = name || "";
    modal.hidden = false;
    modal.querySelector("[data-pp-modal-close]").focus();
  }

  // Buttons marked data-pp-open="<url>" open it (request documents). A
  // button, not a link, so there is no navigation to stop.
  document.addEventListener("click", function (e) {
    var t = e.target.closest && e.target.closest("button[data-pp-open]");
    if (!t) return;
    openUrl(t.getAttribute("data-pp-open"), t.getAttribute("data-pp-name"));
  });

  function closeModal() {
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    modal.querySelector("[data-pp-modal-img]").removeAttribute("src");
  }

  document.addEventListener("click", function (e) {
    if (!modal || modal.hidden) return;
    if (e.target.closest("[data-pp-modal-close]") || e.target === modal) closeModal();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeModal();
  });
  window.addEventListener("pagehide", revokeAll);

  // ---- start ----------------------------------------------------------------------

  function init() {
    Array.prototype.forEach.call(
      document.querySelectorAll("input[type=file][data-photo-preview]"), setUp);
  }

  window.PNOPhotoPreview = {
    init: init,
    findDuplicates: findDuplicates,
    shortName: shortName,
    counterText: counterText,
    openUrl: openUrl
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
