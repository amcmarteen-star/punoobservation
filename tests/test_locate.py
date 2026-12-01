"""
"Use my location": /api/locate names the barangay a GPS point is in.

Runs the real Flask route against a throwaway SQLite database. The
barangay outlines are the real GeoJSON files in app/static/geojson/.

WHAT IS UNDER TEST

    1  a point inside Bacag, Villasis gives Bacag, Villasis and its
       location id, with the database's spelling
    2  a point outside Pangasinan gives "Your location is outside the
       covered area."
    3  a point inside one of the 29 numeral barangays (the map file says
       "ZoneI", the database "Zone I") gives the database's "Zone I"
    4  bad input is refused (400)

RUN

    python tests/test_locate.py

Exit code 0 when every check passes, 1 otherwise.
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import Location                          # noqa: E402
from app.services.locate import OUTSIDE_MESSAGE, _features, feature_at  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def point_inside(static_dir, muni, brgy):
    """A point that falls inside the named map outline: a grid search
    over its box, checked with the same test the endpoint uses."""
    for (x0, y0, x1, y1), _rings, m, b in _features(static_dir):
        if (m, b) != (muni, brgy):
            continue
        steps = 40
        for i in range(1, steps):
            for j in range(1, steps):
                lng = x0 + (x1 - x0) * i / steps
                lat = y0 + (y1 - y0) * j / steps
                if feature_at(static_dir, lat, lng) == (muni, brgy):
                    return lat, lng
    return None


def run(app):
    base.seed()
    static = app.static_folder
    bacag = Location.query.filter_by(municipality='Villasis', barangay='Bacag').first()
    zone1 = Location(region='Region I', province='Pangasinan',
                     municipality='Villasis', barangay='Zone I')
    db.session.add(zone1)
    db.session.commit()
    client = app.test_client()

    # 1 inside a known barangay
    p = point_inside(static, 'Villasis', 'Bacag')
    check('1 found a point inside the Bacag outline', p is not None)
    if p:
        r = client.get(f'/api/locate?lat={p[0]}&lng={p[1]}')
        d = r.get_json()
        check('1 Bacag, Villasis with its location id',
              r.status_code == 200 and d['found']
              and (d['municipality'], d['barangay']) == ('Villasis', 'Bacag')
              and d['location_id'] == bacag.location_id, d)

    # 2 outside Pangasinan (Manila)
    r = client.get('/api/locate?lat=14.5995&lng=120.9842')
    d = r.get_json()
    check('2 Manila is outside the covered area',
          r.status_code == 200 and d['found'] is False
          and d['message'] == OUTSIDE_MESSAGE, d)
    check('2 the message reads as asked',
          OUTSIDE_MESSAGE == 'Your location is outside the covered area.')

    # 3 a numeral barangay: map "ZoneI", database "Zone I"
    p = point_inside(static, 'Villasis', 'ZoneI')
    check('3 found a point inside the Villasis "ZoneI" outline', p is not None)
    if p:
        d = client.get(f'/api/locate?lat={p[0]}&lng={p[1]}').get_json()
        check('3 gives the database spelling "Zone I" and its id',
              d['found'] and d['barangay'] == 'Zone I'
              and d['location_id'] == zone1.location_id, d)

    # 4 bad input
    check('4 missing numbers: 400',
          client.get('/api/locate?lat=abc&lng=1').status_code == 400)
    check('4 out-of-range position: 400',
          client.get('/api/locate?lat=95&lng=1').status_code == 400)


def main():
    app = create_app()
    app.config['TESTING'] = True
    try:
        with app.app_context():
            db.create_all()
            run(app)
    finally:
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
