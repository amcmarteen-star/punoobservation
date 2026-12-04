/* Charts follow the theme. A canvas cannot read CSS variables by itself, so
   the axis text, grid lines and neutral fills were drawn for the light theme
   and disappeared on the dark one. Load after chart.umd.min.js and before
   the page's own charts. dashToken("--line") reads a token; give it to a
   chart as a function, so it is read again after the theme changes. */
(function () {
  window.dashToken = function (name) {
    return getComputedStyle(document.body).getPropertyValue(name).trim();
  };
  if (!window.Chart) return;

  function apply() {
    Chart.defaults.color = dashToken("--text-2");
    Chart.defaults.borderColor = dashToken("--line");
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
  }

  apply();
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    Chart.defaults.animation = false;
  }
  window.addEventListener("pno-theme-change", function () {
    apply();
    Object.values(Chart.instances).forEach(function (c) {
      // a chart copies the axis defaults when it is made, so set them again
      Object.values(c.options.scales || {}).forEach(function (s) {
        s.ticks.color = s.title.color = Chart.defaults.color;
        s.grid.color = s.border.color = Chart.defaults.borderColor;
      });
      c.update("none");
    });
  });
})();
