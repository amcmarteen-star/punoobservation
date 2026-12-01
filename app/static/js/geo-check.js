/*
 * Point-in-polygon for the browser. One copy, shared by:
 *   request-mode.js   the request form's pin and plot (warnings only)
 *   border-check.js   site visit and monitoring photos (blocks Submit)
 *
 * The same tests as the server: point_in_ring(), point_in_geojson() and
 * metres_outside() in app/services/monitoring.py, so the form and the
 * server agree on every point.
 */
(function () {
  "use strict";

  // Ray casting on one ring of [lng, lat] points.
  function ringContains(ring, x, y) {
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = ring[i][0], yi = ring[i][1];
      const xj = ring[j][0], yj = ring[j][1];
      if ((yi > y) !== (yj > y) &&
          x < (xj - xi) * (y - yi) / (yj - yi + 1e-300) + xi) {
        inside = !inside;
      }
    }
    return inside;
  }

  function polygonsOf(geometry) {
    if (!geometry) return [];
    if (geometry.type === "Feature") geometry = geometry.geometry;
    if (!geometry) return [];
    if (geometry.type === "Polygon") return [geometry.coordinates];
    if (geometry.type === "MultiPolygon") return geometry.coordinates;
    return [];
  }

  function contains(geometry, lat, lng) {
    return polygonsOf(geometry).some(function (p) {
      return p && p[0] && ringContains(p[0], lng, lat);
    });
  }

  // 0 inside, else metres to the nearest edge; null with no outline.
  function metresOutside(geometry, lat, lng) {
    const polys = polygonsOf(geometry);
    if (!polys.length) return null;
    if (contains(geometry, lat, lng)) return 0;
    const mLat = 111132.0, mLon = 111320.0 * Math.cos(lat * Math.PI / 180);
    let best = null;
    polys.forEach(function (p) {
      const ring = (p && p[0]) || [];
      for (let i = 0; i < ring.length - 1; i++) {
        const ax = (ring[i][0] - lng) * mLon, ay = (ring[i][1] - lat) * mLat;
        const bx = (ring[i + 1][0] - lng) * mLon, by = (ring[i + 1][1] - lat) * mLat;
        const dx = bx - ax, dy = by - ay, seg = dx * dx + dy * dy;
        const t = seg === 0 ? 0 : Math.max(0, Math.min(1, -(ax * dx + ay * dy) / seg));
        const d = Math.hypot(ax + t * dx, ay + t * dy);
        if (best === null || d < best) best = d;
      }
    });
    return best;
  }

  window.GeoCheck = {
    TOLERANCE_M: 30,       // BORDER_TOLERANCE_M on the server
    ringContains: ringContains,
    polygonsOf: polygonsOf,
    contains: contains,
    metresOutside: metresOutside,
  };
})();
