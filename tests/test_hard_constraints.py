"""
Recommender hard constraints.

Runs the real recommender against a throwaway SQLite database.

WHAT IS UNDER TEST

    1  a tidal species (salinity 3, e.g. Api-api) is never recommended
       for an inland barangay - not in the top 5, not in all_scores
    2  a salt-tolerant species (salinity 1, e.g. Ipil) still appears for
       an inland barangay
    3  the tidal species is still offered where the barangay is tidal
    4  the relevance label (is_within_ranges) uses the same rule:
       Ipil is within ranges inland, Api-api is not inland, Api-api is
       within ranges at a tidal barangay
    5  the plain summary of the detail panel says the same as the label,
       with no technical words

RUN

    python tests/test_hard_constraints.py
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402  (sets up the temp DB)
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import Location, TreeSpecie              # noqa: E402
from app.services.recommender import (                  # noqa: E402
    is_within_ranges, recommend_for_location,
)

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def place(barangay, exposure):
    loc = Location(region='I', province='Pangasinan', municipality='Test',
                   barangay=barangay, elevation_m=50, avg_temp_c=27,
                   annual_rainfall_mm=2400, soil_texture='sandy loam',
                   coastal_exposure=exposure)
    db.session.add(loc)
    return loc


def species(name, salinity):
    sp = TreeSpecie(specie_name=name, is_reference=True,
                    min_elevation_m=0, max_elevation_m=600,
                    min_temp_c=20, max_temp_c=34,
                    min_rainfall_mm=1000, max_rainfall_mm=4000,
                    preferred_soil='sandy loam',
                    salinity_requirement=salinity)
    db.session.add(sp)
    return sp


def names(rows):
    return {r['specie_name'] for r in rows}


def run():
    inland = place('Inland', 0)
    tidal = place('Tidal', 3)
    api = species('Api-api', 3)
    ipil = species('Ipil', 1)
    species('Narra', 0)
    db.session.commit()

    r = recommend_for_location(inland, top_k=5)
    check('Api-api not in top 5 for an inland barangay',
          'Api-api' not in names(r['recommendations']), names(r['recommendations']))
    check('Api-api not scored at all for an inland barangay',
          'Api-api' not in names(r['all_scores']), names(r['all_scores']))
    check('Ipil (salinity 1) still recommended for an inland barangay',
          'Ipil' in names(r['recommendations']), names(r['recommendations']))
    check('ordinary species still recommended',
          'Narra' in names(r['recommendations']))

    check('label: Ipil within ranges for an inland barangay',
          is_within_ranges(inland, ipil))
    check('label: Api-api NOT within ranges for an inland barangay',
          not is_within_ranges(inland, api))
    check('label: Api-api within ranges for a tidal barangay',
          is_within_ranges(tidal, api))

    r = recommend_for_location(tidal, top_k=5)
    check('Api-api still offered for a tidal barangay',
          'Api-api' in names(r['recommendations']), names(r['recommendations']))


def run_summary(client):
    tidal = Location.query.filter_by(barangay='Tidal').one()
    inland = Location.query.filter_by(barangay='Inland').one()
    dry = place('Dry', 0)
    dry.annual_rainfall_mm = 900
    no_soil = place('No soil', 0)
    no_soil.soil_texture = None
    bare = TreeSpecie(specie_name='Bare', is_reference=True)
    db.session.add(bare)
    db.session.commit()
    ids = {sp.specie_name: sp.tree_id for sp in TreeSpecie.query.all()}

    def panel(name, loc):
        d = client.get(f'/api/species-evaluation/{ids[name]}'
                       f'?location_id={loc.location_id}').get_json()
        s = d['summary']
        return d, s['level'], s['title'] + ' ' + ' '.join(s['sentences'])

    everything = ''
    for name in ids:
        for loc in (tidal, inland, dry, no_soil):
            d, level, text = panel(name, loc)
            everything += text.lower()
            check(f'summary agrees with the label: {name}, {loc.barangay}',
                  ('can grow in ' + loc.barangay + '.' in text
                   and 'not enough' not in text)
                  == d['site']['within_all_ranges'], text)
    check('summary has no technical words', not any(
        w in everything for w in ('cosine', 'precision', 'recall', 'f1',
                                  'similarity', 'normalis', 'none,', 'nan')))
    _, level, text = panel('Narra', dry)
    check('summary names what is outside, with both values',
          level == 'poor' and 'rainfall (this barangay: 900 mm, the tree: '
          '1000 – 4000 mm)' in text, text)
    _, level, text = panel('Api-api', inland)
    check('summary: a tidal tree inland', level == 'poor'
          and 'exposure to sea water (this barangay: inland' in text, text)
    _, level, text = panel('Narra', no_soil)
    check('summary says what has no data', level == 'check'
          and 'no data to compare the soil type' in text, text)
    _, level, text = panel('Bare', inland)
    check('summary: nothing to compare',
          level == 'check' and 'not enough information' in text, text)


def main():
    app = create_app()
    app.config['TESTING'] = True
    try:
        with app.app_context():
            db.create_all()
            run()
            run_summary(app.test_client())
    finally:
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
