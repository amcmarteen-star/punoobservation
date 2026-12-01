/*
 * Date-group headers (partials/_date_head.html): a header row whose rows
 * a search or filter has all hidden is hidden too, and shown again when
 * one of its rows comes back. Works on every table with tr.date-head, so
 * a page's own search script needs no changes. Loaded once, in Base.html.
 */
(function () {
  "use strict";

  function isShown(row) {
    return !row.hidden && row.style.display !== "none"
      && getComputedStyle(row).display !== "none";
  }

  function refresh(tbody) {
    let head = null, any = false;
    function close() { if (head) head.hidden = !any; }
    Array.prototype.forEach.call(tbody.rows, function (row) {
      if (row.classList.contains("date-head")) {
        close();
        head = row; any = false;
      } else if (head && !any && isShown(row)) {
        any = true;
      }
    });
    close();
  }

  const pending = new Set();
  function schedule(tbody) {
    if (pending.has(tbody)) return;
    pending.add(tbody);
    requestAnimationFrame(function () { pending.delete(tbody); refresh(tbody); });
  }

  function watch(tbody) {
    if (tbody.dataset.dateHeads) return;
    tbody.dataset.dateHeads = "1";
    refresh(tbody);
    new MutationObserver(function (list) {
      // ignore our own changes to the header rows
      if (list.every(function (m) { return m.target.classList && m.target.classList.contains("date-head"); })) return;
      schedule(tbody);
    }).observe(tbody, { subtree: true, childList: true,
                        attributes: true, attributeFilter: ["hidden", "style", "class"] });
  }

  function init() {
    document.querySelectorAll("tr.date-head").forEach(function (h) {
      if (h.parentElement) watch(h.parentElement);
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
  window.DateHeads = { init: init, refresh: refresh };
})();
