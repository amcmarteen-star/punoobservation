"""
New Request form: suggested species narrowed by planting type (Step 3).

Runs the real /api/recommend route against a throwaway SQLite database.

WHAT IS UNDER TEST

    1  purpose=Timber returns only Timber-tagged species; Fuel wood and
       Agroforestry likewise; no purpose returns every species
    2  a species with two uses appears under both
    3  purpose=Bamboo (no species tagged) returns no species and the
       message "No bamboo species in our reference list yet."
    4  an unknown purpose is refused (400), not ignored
    5  every planting type on the form maps to a known purpose
    6  the form shows rank only: no similarity score in the page script
    7  the form suggests only species inside every reference range
       (is_within_ranges), still in cosine order
    8  fewer than 5 fitting: only those, plus "Only N <purpose> species
       in our list fit this barangay's conditions."; none fitting: "No
       <purpose> species in our list fit this barangay's conditions."
    9  the full ranking (no purpose) drops nothing and the ranking page
       marks a misfit "Outside reference range"

RUN

    python tests/test_request_species_purpose.py
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402  (sets up the temp DB)
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import Location, SpeciesCategory, TreeSpecie  # noqa: E402
from app.services.recommender import SPECIES_CATEGORIES  # noqa: E402
from app.services.request_site import PLANTING_TYPES     # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def species(name, *categories, max_rain=4000):
    sp = TreeSpecie(specie_name=name, is_reference=True,
                    min_elevation_m=0, max_elevation_m=800,
                    min_temp_c=20, max_temp_c=34,
                    min_rainfall_mm=1000, max_rainfall_mm=max_rain,
                    preferred_soil='sandy loam', salinity_requirement=0)
    db.session.add(sp)
    db.session.flush()
    for c in categories:
        db.session.add(SpeciesCategory(species_id=sp.tree_id, category=c))
    return sp


def names(client, purpose=None):
    url = '/api/recommend?municipality=Test&barangay=Inland'
    if purpose:
        url += '&purpose=' + purpose
    res = client.get(url)
    return res, {r['specie_name'] for r in res.get_json().get('recommendations', [])}


def run(app):
    db.session.add(Location(region='I', province='Pangasinan',
                            municipality='Test', barangay='Inland',
                            elevation_m=50, avg_temp_c=27,
                            annual_rainfall_mm=2400,
                            soil_texture='sandy loam', coastal_exposure=0))
    species('Narra', 'Timber', 'Agroforestry')
    species('Mahogany', 'Timber')
    species('Mangga', 'Agroforestry')
    species('Kakawate', 'Fuel wood')
    db.session.commit()

    c = app.test_client()

    _, got = names(c, 'Timber')
    check('Timber: only Timber species', got == {'Narra', 'Mahogany'}, got)
    _, got = names(c, 'Fuel%20wood')
    check('Fuel wood: only Fuel wood species', got == {'Kakawate'}, got)
    _, got = names(c, 'Agroforestry')
    check('Agroforestry: Narra (two uses) and Mangga',
          got == {'Narra', 'Mangga'}, got)
    _, got = names(c)
    check('no purpose: every species',
          got == {'Narra', 'Mahogany', 'Mangga', 'Kakawate'}, got)

    res, got = names(c, 'Bamboo')
    data = res.get_json()
    check('Bamboo: no species', res.status_code == 200 and got == set(),
          (res.status_code, got))
    check('Bamboo: "No bamboo species in our reference list yet."',
          data.get('reason') == 'No bamboo species in our reference list yet.',
          data.get('reason'))

    res, _ = names(c, 'Shrubs')
    check('unknown purpose refused with 400', res.status_code == 400,
          res.status_code)

    check('every planting type maps to a known purpose',
          all(t.get('purpose') in SPECIES_CATEGORIES
              for t in PLANTING_TYPES.values()),
          {k: t.get('purpose') for k, t in PLANTING_TYPES.items()})

    with open(os.path.join(ROOT, 'app', 'templates', 'Requests.html'),
              encoding='utf-8') as f:
        page = f.read()
    check('form shows rank only (no similarity score)',
          'similarity ' not in page and 'r.similarity' not in page)
    check('form sends the planting type purpose',
          'data-purpose="{{ t.purpose }}"' in page and '&purpose=' in page)
    check('form shows the fewer-than-5 note',
          'data.note' in page)
    check('helper text says "reference growing conditions"',
          'reference growing conditions' in page
          and 'published growing conditions' not in page)

    # --- 7-9: species outside the reference ranges -------------------
    # Rainfall here is 2400 mm, so a 1000-2000 mm species is a misfit.
    species('Dry Timber', 'Timber', max_rain=2000)
    species('Dry Fuel', 'Fuel wood', max_rain=2000)
    species('Dry Agro', 'Agroforestry', max_rain=2000)
    species('Dry Agro 2', 'Agroforestry', max_rain=2000)
    db.session.commit()

    for purpose in ('Timber', 'Fuel%20wood', 'Agroforestry'):
        res = c.get('/api/recommend?municipality=Test&barangay=Inland'
                    '&purpose=' + purpose).get_json()
        recs = res['recommendations']
        check(f'7 {purpose}: no misfit in the form suggestions',
              recs and all(r['within_all_ranges'] for r in recs),
              [(r['specie_name'], r['within_all_ranges']) for r in recs])
        order = [r['specie_name'] for r in res['all_scores']
                 if r['within_all_ranges']]
        check(f'7 {purpose}: fitting species keep their cosine order',
              [r['specie_name'] for r in recs] == order[:5])

    res = c.get('/api/recommend?municipality=Test&barangay=Inland'
                '&purpose=Timber').get_json()
    check('8 fewer than 5: only the 2 fitting Timber species',
          {r['specie_name'] for r in res['recommendations']}
          == {'Narra', 'Mahogany'}, res['recommendations'])
    check('8 fewer than 5: "Only 2 timber species ..." note',
          res.get('note') == "Only 2 timber species in our list fit this "
                             "barangay's conditions.", res.get('note'))

    # a purpose whose only species is a misfit
    db.session.delete(SpeciesCategory.query.join(
        TreeSpecie, TreeSpecie.tree_id == SpeciesCategory.species_id
    ).filter(TreeSpecie.specie_name == 'Kakawate').first())
    db.session.commit()
    res = c.get('/api/recommend?municipality=Test&barangay=Inland'
                '&purpose=Fuel%20wood').get_json()
    check('8 none fitting: empty list and "No fuel wood species ..." message',
          res['recommendations'] == []
          and res.get('reason') == "No fuel wood species in our list fit "
                                   "this barangay's conditions.",
          (res['recommendations'], res.get('reason')))

    res = c.get('/api/recommend?municipality=Test&barangay=Inland').get_json()
    check('9 full ranking (no purpose) keeps the misfits',
          'Dry Timber' in {r['specie_name'] for r in res['all_scores']})
    html = c.get('/recommendations?municipality=Test&barangay=Inland'
                 ).get_data(as_text=True)
    check('9 ranking page marks a misfit "Outside reference range"',
          'Dry Timber' in html and 'Outside reference range' in html)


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
