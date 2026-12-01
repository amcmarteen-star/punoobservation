"""
place_key(): barangay names from the map files and the database match.

The map files glue a Roman numeral onto the name ("ZoneI",
"PoblacionIV"); the database writes it with a space ("Zone I"). Both must
give the same key, or the 29 barangays below get no outline (synthetic
areas, the dataset import's map point).

WHAT IS UNDER TEST

    1  each of the 29 glued map names matches its database spelling
    2  names that merely end in i/v/x are not split ("Bani", "Malasiqui")
    3  the older folds still work (spaced numerals, "2.0", Sta./Sto.)
    4  every barangay in the map files has a distinct key

RUN

    python tests/test_place_key.py

Exit code 0 when every check passes, 1 otherwise.
"""

import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.utils.jurisdiction import place_key   # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


ROMAN = ['I', 'II', 'III', 'IV', 'V', 'VI', 'VII']

# (map municipality, map barangay, database municipality, database barangay)
PAIRS = (
    [('Bayambang', 'Ambayat' + r, 'Bayambang', 'Ambayat ' + r) for r in ROMAN[:2]]
    + [('Bayambang', 'Zone' + r, 'Bayambang', 'Zone ' + r) for r in ROMAN]
    + [('DagupanCity', 'Barangay' + r, 'Dagupan City', 'Barangay ' + r)
       for r in ('I', 'II', 'IV')]
    + [('Pozzorubio', 'Poblacion' + r, 'Pozorrubio', 'Poblacion ' + r) for r in ROMAN[:4]]
    + [('Villasis', 'Zone' + r, 'Villasis', 'Zone ' + r) for r in ROMAN[:5]]
    + [('Rosales', 'Zone' + r, 'Rosales', 'Zone ' + r) for r in ROMAN[:5]]
    + [('SanQuintin', 'PoblacionZone' + r, 'San Quintin', 'Poblacion Zone ' + r)
       for r in ROMAN[:3]]
)


def main():
    check('1 there are 29 glued names', len(PAIRS) == 29, len(PAIRS))
    bad = [(a, b, c, d) for a, b, c, d in PAIRS if place_key(a, b) != place_key(c, d)]
    check('1 every glued map name matches the database spelling', not bad, bad[:3])
    check('1 ZoneI and ZoneII stay different',
          place_key('Villasis', 'ZoneI') != place_key('Villasis', 'ZoneII'))

    for name in ('Bani', 'Malasiqui', 'Macalong', 'Lux', 'Navaluan'):
        check(f'2 "{name}" is not split', place_key('X', name)[1] == name.lower())

    check('3 spaced numeral still folds',
          place_key('Bolinao', 'Luciente II') == place_key('Bolinao', 'Luciente2.0'))
    check('3 Sta. still expands',
          place_key('Urdaneta City', 'Sta. Maria East')
          == place_key('UrdanetaCity', 'Santa Maria East'))

    keys = []
    for path in glob.glob(os.path.join(ROOT, 'app', 'static', 'geojson', '*',
                                       '*_barangay.geojson')):
        with open(path, encoding='utf8') as f:
            for feat in json.load(f)['features']:
                p = feat['properties']
                keys.append(place_key(p.get('NAME_2'), p.get('NAME_3')))
    check('4 1,365 map barangays, each with its own key',
          len(keys) == 1365 and len(set(keys)) == 1365, f'{len(keys)} / {len(set(keys))}')

    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
