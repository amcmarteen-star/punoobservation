"""
Which barangay a GPS point is in ("Use my location").

No PostGIS (dropped on purpose). The barangay outlines are the GeoJSON
files in app/static/geojson/, read once and kept in memory. A point is
tested with point_in_ring() (ray casting, the same test as ringContains()
in static/js/request-mode.js), and the feature's names are matched to a
Location row with place_key(), which folds the spelling differences
between the map files and the database ("ZoneI" / "Zone I").
"""

import json
import os

from app.models import Location
from app.services.monitoring import point_in_ring
from app.utils.jurisdiction import (
    CENRO_GEOJSON, barangay_geojson_names, place_key,
)

OUTSIDE_MESSAGE = "Your location is outside the covered area."

# static folder -> list of (bbox, outer rings, NAME_2, NAME_3)
_CACHE = {}


def _polygons(geometry):
    if not geometry:
        return []
    if geometry.get('type') == 'Polygon':
        return [geometry['coordinates']]
    if geometry.get('type') == 'MultiPolygon':
        return geometry['coordinates']
    return []


def _features(static_dir):
    """Every barangay outline of every CENRO, read once per static folder."""
    if static_dir in _CACHE:
        return _CACHE[static_dir]
    out, seen = [], set()
    for cenro in CENRO_GEOJSON:
        for name in barangay_geojson_names(cenro):
            path = os.path.join(static_dir, name)
            if not os.path.exists(path):
                continue
            with open(path, encoding='utf8') as f:
                data = json.load(f)
            for feat in data.get('features', []):
                p = feat.get('properties') or {}
                key = place_key(p.get('NAME_2'), p.get('NAME_3'))
                if key in seen:          # a whole-folder file and a district
                    continue             # file may both hold the barangay
                seen.add(key)
                rings = [poly[0] for poly in _polygons(feat.get('geometry'))
                         if poly and poly[0]]
                if not rings:
                    continue
                xs = [c[0] for r in rings for c in r]
                ys = [c[1] for r in rings for c in r]
                out.append(((min(xs), min(ys), max(xs), max(ys)), rings,
                            p.get('NAME_2'), p.get('NAME_3')))
    _CACHE[static_dir] = out
    return out


def feature_at(static_dir, lat, lng):
    """(map municipality, map barangay) of the outline holding the point,
    or None."""
    for (x0, y0, x1, y1), rings, muni, brgy in _features(static_dir):
        if lng < x0 or lng > x1 or lat < y0 or lat > y1:
            continue
        if any(point_in_ring(lng, lat, r) for r in rings):
            return muni, brgy
    return None


def locate(static_dir, lat, lng):
    """
    {'found': True, municipality, barangay, location_id} with the
    database's spelling, or {'found': False, 'message': ...}.
    """
    hit = feature_at(static_dir, lat, lng)
    if hit is None:
        return {'found': False, 'message': OUTSIDE_MESSAGE}
    key = place_key(*hit)
    for loc in Location.query.filter(Location.province == 'Pangasinan'):
        if place_key(loc.municipality, loc.barangay) == key:
            return {'found': True, 'municipality': loc.municipality,
                    'barangay': loc.barangay, 'location_id': loc.location_id}
    # An outline with no barangay record: name it the map's way.
    return {'found': True, 'municipality': hit[0], 'barangay': hit[1],
            'location_id': None}
