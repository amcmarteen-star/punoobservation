/* The shared place picker: type-to-search municipality and barangay boxes.
 *
 * The standard is the Species Recommendation page's picker. Every page that
 * asks for a municipality and barangay uses this file and the macro in
 * templates/partials/_place_picker.html. Nothing here is copied elsewhere.
 *
 * Two layers:
 *
 *   PlacePicker.makeCombo(opts)   one search box over a list of names
 *       opts: input, list, items, noun ("municipality"), onPick(name),
 *             onType() (optional, after every keystroke),
 *             render(name, q) (optional) inner HTML of one option,
 *             empty(q) (optional) the text when nothing matches,
 *             allowEmpty (optional) emptying the box clears the choice
 *             and calls onPick("")
 *       Typing filters the names: names that start with the text come first,
 *       then names that contain it. Spaces, dots and dashes are ignored, so
 *       "sanman" finds "San Manuel". Arrow keys move, Enter picks, Escape
 *       puts back the last choice. Leaving the box with text that names
 *       exactly one place picks it.
 *
 *   PlacePicker.get(root)         a municipality box and a barangay box,
 *       joined, for a [data-place-picker] element the macro wrote. The
 *       barangay list follows the municipality. A hidden location id is
 *       kept in step when the page asks for one. Events on root:
 *         place:municipality  {municipality}
 *         place:barangay      {municipality, barangay, id}
 *       Returns {municipality(), barangay(), id(), setByName(m, b), clear()}.
 *       setByName fires no events; it returns {municipality: bool,
 *       barangay: bool} for what it found.
 */
(function () {
  "use strict";

  function fold(s) { return String(s).toLowerCase().replace(/[\s.\-']/g, ""); }
  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // Bold the typed text inside the name, when it appears as typed.
  function highlight(name, q) {
    const i = q ? name.toLowerCase().indexOf(q.toLowerCase()) : -1;
    if (i < 0) return esc(name);
    return esc(name.slice(0, i)) + "<mark>" + esc(name.slice(i, i + q.length))
      + "</mark>" + esc(name.slice(i + q.length));
  }

  function makeCombo(opts) {
    const input = opts.input;
    const list = opts.list;
    let items = opts.items;
    let chosen = input.value;   // the last name picked from the list
    let shown = [];
    let active = -1;

    function matches(q) {
      const key = fold(q);
      if (!key) return items.slice();
      const starts = [], contains = [];
      items.forEach(function (t) {
        const f = fold(t);
        if (f.startsWith(key)) starts.push(t);
        else if (f.indexOf(key) !== -1) contains.push(t);
      });
      return starts.concat(contains);
    }

    function open() {
      if (input.disabled) return;
      const q = input.value.trim();
      // Right after a pick the box holds the full name; show every name
      // then, so clicking it again works like a dropdown.
      const all = q === chosen;
      shown = all ? items.slice() : matches(q);
      active = shown.length ? Math.max(0, all ? shown.indexOf(chosen) : 0) : -1;
      list.innerHTML = shown.length
        ? shown.map(function (t, i) {
            return '<li role="option" id="' + list.id + '-opt-' + i + '" data-i="' + i + '">'
              + (opts.render ? opts.render(t, all ? "" : q) : highlight(t, all ? "" : q))
              + "</li>";
          }).join("")
        : '<li class="place-combo-empty">'
          + esc(opts.empty ? opts.empty(q) : "No " + opts.noun + " matches “" + q + "”.")
          + "</li>";
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      syncActive();
    }

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function syncActive() {
      list.querySelectorAll("li[data-i]").forEach(function (li) {
        const on = Number(li.dataset.i) === active;
        li.classList.toggle("is-active", on);
        li.setAttribute("aria-selected", on ? "true" : "false");
        if (on) li.scrollIntoView({ block: "nearest" });
      });
      if (active >= 0) input.setAttribute("aria-activedescendant", list.id + "-opt-" + active);
    }

    function pick(name) {
      input.value = name;
      close();
      if (name !== chosen) {
        chosen = name;
        opts.onPick(name);
      }
    }

    input.addEventListener("focus", function () { input.select(); open(); });
    input.addEventListener("click", open);
    input.addEventListener("input", function () {
      open();
      if (opts.onType) opts.onType();
    });

    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (list.hidden) { open(); return; }
        if (!shown.length) return;
        active = (active + (e.key === "ArrowDown" ? 1 : -1) + shown.length) % shown.length;
        syncActive();
      } else if (e.key === "Enter") {
        // Enter picks the highlighted name instead of submitting the form.
        if (!list.hidden && active >= 0) {
          e.preventDefault();
          pick(shown[active]);
        } else if (input.value.trim() !== chosen) {
          e.preventDefault();
        }
      } else if (e.key === "Escape") {
        input.value = chosen;
        close();
        if (opts.onType) opts.onType();
      }
    });

    // mousedown, not click: it fires before the input loses focus
    list.addEventListener("mousedown", function (e) {
      const li = e.target.closest("li[data-i]");
      e.preventDefault();
      if (li) pick(shown[Number(li.dataset.i)]);
    });

    // Leaving the box with half-typed text: take the name if the text
    // names exactly one, else put back the name already chosen.
    input.addEventListener("blur", function () {
      close();
      const q = input.value.trim();
      if (q === chosen) return;
      if (!q && opts.allowEmpty) { pick(""); return; }
      const exact = items.find(function (t) { return fold(t) === fold(q); });
      const only = matches(q);
      if (exact) pick(exact);
      else if (q && only.length === 1) pick(only[0]);
      else {
        input.value = chosen;
        if (opts.onType) opts.onType();
      }
    });

    return {
      chosen: function () { return chosen; },
      setChosen: function (name) { chosen = name; input.value = name; },
      // a new list of names (e.g. another town's barangays) and its value
      reset: function (newItems, value) {
        items = newItems;
        chosen = value || "";
        input.value = chosen;
        close();
      },
    };
  }

  // ---- a municipality box and a barangay box, joined ---------------------
  function attach(root) {
    const places = JSON.parse(root.querySelector('[data-role="places"]').textContent);
    const muniInput = root.querySelector('[data-role="municipality"]');
    const brgyInput = root.querySelector('[data-role="barangay"]');
    const idInput = root.querySelector('[data-role="location-id"]');
    const muniOnly = !brgyInput;
    // data-clearable: emptying a box clears it (and fires its event with "")
    const clearable = root.hasAttribute("data-clearable");

    const municipalities = [];
    places.forEach(function (p) {
      if (municipalities.indexOf(p.municipality) === -1) municipalities.push(p.municipality);
    });
    municipalities.sort();

    function barangaysOf(m) {
      return places.filter(function (p) { return p.municipality === m; })
        .map(function (p) { return p.barangay; }).sort();
    }
    function placeOf(m, b) {
      return places.find(function (p) { return p.municipality === m && p.barangay === b; });
    }
    function fire(name, detail) {
      root.dispatchEvent(new CustomEvent(name, { detail: detail, bubbles: true }));
    }
    function setBrgyEnabled(on) {
      if (muniOnly) return;
      brgyInput.disabled = !on;
      brgyInput.placeholder = on ? "Search a barangay…" : "Pick a municipality first";
    }

    let brgyCombo = null;
    const muniCombo = makeCombo({
      input: muniInput,
      list: root.querySelector('[data-role="municipality-list"]'),
      items: municipalities,
      noun: "municipality",
      allowEmpty: clearable,
      onPick: function (m) {
        if (brgyCombo) brgyCombo.reset(barangaysOf(m), "");
        setBrgyEnabled(!!m);
        if (idInput) idInput.value = "";
        fire("place:municipality", { municipality: m });
      },
    });
    if (!muniOnly) {
      brgyCombo = makeCombo({
        input: brgyInput,
        list: root.querySelector('[data-role="barangay-list"]'),
        items: barangaysOf(muniInput.value),
        noun: "barangay",
        allowEmpty: clearable,
        onPick: function (b) {
          const p = placeOf(muniCombo.chosen(), b);
          if (idInput) idInput.value = p ? p.id : "";
          brgyInput.setCustomValidity("");
          fire("place:barangay", { municipality: muniCombo.chosen(), barangay: b,
                                   id: p ? p.id : null });
        },
      });
      setBrgyEnabled(!!muniInput.value);
    }

    // A required picker needs a real place, not half-typed text.
    const form = root.closest("form");
    if (form && root.hasAttribute("data-required")) {
      form.addEventListener("submit", function (e) {
        const ok = muniOnly ? !!muniCombo.chosen()
                            : !!(muniCombo.chosen() && brgyCombo.chosen());
        if (!ok) {
          e.preventDefault();
          const box = muniOnly || !muniCombo.chosen() ? muniInput : brgyInput;
          box.setCustomValidity("Choose a " + (box === muniInput ? "municipality" : "barangay") + " from the list.");
          box.reportValidity();
          box.addEventListener("input", function clear() {
            box.setCustomValidity("");
            box.removeEventListener("input", clear);
          });
        }
      });
    }

    return {
      municipality: function () { return muniCombo.chosen(); },
      barangay: function () { return brgyCombo ? brgyCombo.chosen() : ""; },
      id: function () { return idInput ? idInput.value : ""; },
      // Choose by name, ignoring spacing and case: the map spells
      // "SanManuel" where the database has "San Manuel". No events.
      setByName: function (m, b) {
        const muni = municipalities.find(function (x) { return fold(x) === fold(m || ""); });
        if (!muni) return { municipality: false, barangay: false };
        muniCombo.setChosen(muni);
        let brgy = null;
        if (brgyCombo) {
          const names = barangaysOf(muni);
          brgy = names.find(function (x) { return fold(x) === fold(b || ""); }) || null;
          brgyCombo.reset(names, brgy || "");
          setBrgyEnabled(true);
          const p = brgy ? placeOf(muni, brgy) : null;
          if (idInput) idInput.value = p ? p.id : "";
        }
        return { municipality: true, barangay: !!brgy };
      },
      clear: function () {
        muniCombo.setChosen("");
        if (brgyCombo) brgyCombo.reset([], "");
        setBrgyEnabled(false);
        if (idInput) idInput.value = "";
      },
    };
  }

  function get(root) {
    if (!root) return null;
    if (!root.placePicker) root.placePicker = attach(root);
    return root.placePicker;
  }

  function attachAll() {
    document.querySelectorAll("[data-place-picker]").forEach(get);
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", attachAll);
  } else {
    attachAll();
  }

  // ---- "Use my location" (the macro's locate=true) -----------------------
  // The browser's position goes to /api/locate, which names the barangay
  // it falls in. Both boxes are filled; nothing is submitted, so the
  // person checks the place and continues as usual.
  //   Joined pickers: filled with setByName, then place:municipality and
  //   place:barangay fire as if the person had picked them.
  //   Other pickers (Species Recommendation): a place:locate event
  //   {municipality, barangay} on the root; the page fills its own boxes.
  const LOCATE_MSG = {
    insecure: "Location only works on a secure (https) page. Pick the place by hand.",
    unsupported: "This browser cannot share your location. Pick the place by hand.",
    denied: "Location permission was denied. Allow it in your browser settings, or pick the place by hand.",
    failed: "Your location could not be found. Try again, or pick the place by hand.",
    approx: "Approximate location, please check.",
    notListed: "is not one of the places you can choose here. Pick the place by hand.",
  };

  function locateMessage(root, text, tone) {
    const msg = root.querySelector('[data-role="locate-msg"]');
    if (!msg) return;
    msg.textContent = text || "";
    msg.className = "place-locate-msg" + (tone ? " is-" + tone : "");
  }

  function fillFrom(root, place) {
    if (root.hasAttribute("data-place-picker")) {
      const picker = get(root);
      const got = picker.setByName(place.municipality, place.barangay);
      if (!got.municipality || !got.barangay) {
        picker.clear();
        return false;
      }
      root.dispatchEvent(new CustomEvent("place:municipality",
        { detail: { municipality: picker.municipality() } }));
      root.dispatchEvent(new CustomEvent("place:barangay", {
        detail: { municipality: picker.municipality(),
                  barangay: picker.barangay(), id: picker.id() } }));
      return true;
    }
    root.dispatchEvent(new CustomEvent("place:locate", {
      detail: { municipality: place.municipality, barangay: place.barangay } }));
    return true;
  }

  function useMyLocation(btn) {
    const root = btn.closest(".place-picker");
    if (!root) return;
    if (!window.isSecureContext) { locateMessage(root, LOCATE_MSG.insecure, "error"); return; }
    if (!navigator.geolocation) { locateMessage(root, LOCATE_MSG.unsupported, "error"); return; }

    btn.setAttribute("aria-busy", "true");
    btn.disabled = true;
    locateMessage(root, "Finding your location…");
    function done() { btn.removeAttribute("aria-busy"); btn.disabled = false; }

    navigator.geolocation.getCurrentPosition(function (pos) {
      const c = pos.coords;
      fetch("/api/locate?lat=" + encodeURIComponent(c.latitude)
            + "&lng=" + encodeURIComponent(c.longitude),
            { headers: { "Accept": "application/json" } })
        .then(function (r) { return r.json(); })
        .then(function (place) {
          done();
          if (!place.found) { locateMessage(root, place.message || LOCATE_MSG.failed, "error"); return; }
          const where = place.barangay + ", " + place.municipality;
          if (!fillFrom(root, place)) {
            locateMessage(root, where + " " + LOCATE_MSG.notListed, "error");
            return;
          }
          if (c.accuracy > 1000) {
            locateMessage(root, LOCATE_MSG.approx + " (" + where + ", within about "
              + (c.accuracy / 1000).toFixed(1) + " km)", "warn");
          } else {
            locateMessage(root, "Filled in: " + where + ". Please check it.");
          }
        })
        .catch(function () { done(); locateMessage(root, LOCATE_MSG.failed, "error"); });
    }, function (err) {
      done();
      locateMessage(root, err && err.code === 1 ? LOCATE_MSG.denied : LOCATE_MSG.failed, "error");
    }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
  }

  document.addEventListener("click", function (e) {
    const btn = e.target.closest && e.target.closest('[data-role="locate"]');
    if (btn) { e.preventDefault(); useMyLocation(btn); }
  });

  window.PlacePicker = { makeCombo: makeCombo, get: get, fold: fold };
})();
