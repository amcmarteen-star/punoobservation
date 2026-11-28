"""
load_species_categories.py: dry run, --apply and --sync.

Runs the real loader against a throwaway SQLite database.

WHAT IS UNDER TEST

    1  dry run (no --apply) writes nothing, with or without --sync
    2  --apply adds tags the CSV lists
    3  --sync --apply adds a missing tag AND removes a tag the CSV no
       longer lists, so the table matches the CSV exactly
    4  an inactive duplicate copy (same scientific name) is synced too
    5  --sync refuses to remove anything when a row is rejected

RUN

    python tests/test_species_categories_sync.py
"""

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402  (sets up the temp DB)
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import SpeciesCategory, TreeSpecie       # noqa: E402
from scripts.tools.load_species_categories import load   # noqa: E402

RESULTS = []
CSV_DIR = tempfile.mkdtemp(prefix='puno_cat_sync_')


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def write_csv(name, rows):
    path = os.path.join(CSV_DIR, name)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        f.write('scientific_name,category,category_source\n')
        for sci, cat in rows:
            f.write(f'{sci},{cat},Researcher-assigned\n')
    return path


def tags():
    return {(db.session.get(TreeSpecie, sc.species_id).specie_name, sc.category)
            for sc in SpeciesCategory.query.all()}


def run():
    db.session.add_all([
        TreeSpecie(specie_name='Api-api', scientific_name='Avicennia marina',
                   is_reference=True),
        TreeSpecie(specie_name='Narra', scientific_name='Pterocarpus indicus',
                   is_reference=True),
        # an older inactive copy sharing Narra's scientific name
        TreeSpecie(specie_name='Narra (old)',
                   scientific_name='Pterocarpus indicus', is_reference=False),
    ])
    db.session.commit()

    first = write_csv('first.csv', [
        ('Avicennia marina', 'Agroforestry'),
        ('Avicennia marina', 'Fuel wood'),
        ('Pterocarpus indicus', 'Timber'),
    ])

    load(first)
    check('dry run writes nothing', tags() == set(), tags())

    load(first, apply=True)
    check('--apply adds the CSV tags', tags() == {
        ('Api-api', 'Agroforestry'), ('Api-api', 'Fuel wood'),
        ('Narra', 'Timber'), ('Narra (old)', 'Timber'),
    }, tags())

    # Api-api loses Agroforestry; Narra gains Agroforestry
    second = write_csv('second.csv', [
        ('Avicennia marina', 'Fuel wood'),
        ('Pterocarpus indicus', 'Timber'),
        ('Pterocarpus indicus', 'Agroforestry'),
    ])
    before = tags()
    load(second, sync=True)
    check('--sync dry run writes nothing', tags() == before, tags())

    load(second, apply=True)
    check('--apply without --sync never removes',
          ('Api-api', 'Agroforestry') in tags(), tags())

    load(second, apply=True, sync=True)
    expected = {
        ('Api-api', 'Fuel wood'),
        ('Narra', 'Timber'), ('Narra', 'Agroforestry'),
        ('Narra (old)', 'Timber'), ('Narra (old)', 'Agroforestry'),
    }
    check('--sync --apply removes the dropped tag',
          ('Api-api', 'Agroforestry') not in tags(), tags())
    check('--sync --apply adds the new tag, inactive copy included',
          tags() == expected, tags())

    bad = write_csv('bad.csv', [
        ('Avicennia marina', 'Fuel wood'),
        ('Pterocarpus indicuss', 'Timber'),      # misspelt
    ])
    load(bad, apply=True, sync=True)
    check('--sync removes nothing when a row is rejected',
          tags() == expected, tags())


def main():
    app = create_app()
    app.config['TESTING'] = True
    try:
        with app.app_context():
            db.create_all()
            run()
    finally:
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
        shutil.rmtree(CSV_DIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
