"""
Tag tree species with CENRO use categories, from a CSV filled in by hand.

RUN FROM PROJECT ROOT:
    python -m scripts.tools.load_species_categories            (dry run)
    python -m scripts.tools.load_species_categories --apply    (writes)
    python -m scripts.tools.load_species_categories --sync     (dry run, + removals)
    python -m scripts.tools.load_species_categories --sync --apply
    python -m scripts.tools.load_species_categories --csv path/to/other.csv

DRY RUN BY DEFAULT. Without --apply nothing is written; it prints what
would be added. Extra columns (e.g. category_source) are ignored.

THE CSV (scripts/data/source/species_categories.csv):
    scientific_name,category
    Pterocarpus indicus,Timber
    Pterocarpus indicus,Agroforestry     <- a second category is a second row
    Gmelina arborea,                     <- empty category: skipped

RULES
- A row with an empty category is skipped.
- A category not in SPECIES_CATEGORIES (app/services/recommender.py) is
  rejected and printed. Add a new category there first.
- A scientific_name not in the species table is rejected and printed.
- A pair already in the table is skipped, so running it twice is safe.
- Names match ignoring case and spaces at the ends. A scientific name held
  by more than one species (an older copy and the reference one) tags all
  of them, so the tag holds whichever row the recommender scores.
- Valid rows are saved even when other rows are rejected. The script
  exits with status 1 if anything was rejected.

--sync
- Also REMOVES every tag in the database that the CSV does not list, so
  the table ends up matching the CSV exactly (inactive duplicate copies
  included, since they are tagged the same way).
- Refuses to remove anything if any row was rejected: a misspelt name
  would otherwise wipe that species' tags.
- Like adding, removing only happens with --apply.
"""

# Lets the file run with VS Code's Run button (python path/to/file.py)
# as well as with python -m scripts....: puts the project root on the
# path, and imports `scripts` so .env is loaded before the app is.
if __package__ in (None, ""):
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(
        _os.path.abspath(__file__)))))
    import scripts  # noqa: F401

import argparse
import csv
import sys

from app.extensions import db
from app.models import SpeciesCategory, TreeSpecie
from app.services.recommender import SPECIES_CATEGORIES
from scripts.common import SPECIES_CATEGORIES_CSV, app_context


def key(name):
    return (name or "").strip().lower()


def load(path, apply=False, sync=False):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))

    species_by_name = {}
    names_by_id = {}
    for sp in TreeSpecie.query.all():
        names_by_id[sp.tree_id] = sp.specie_name
        if sp.scientific_name:
            species_by_name.setdefault(key(sp.scientific_name), []).append(sp)

    current = {(sc.species_id, sc.category): sc
               for sc in SpeciesCategory.query.all()}

    wanted = set()
    empty = 0
    errors = []

    # header is line 1, so the first data row is line 2
    for line, row in enumerate(rows, start=2):
        name = (row.get("scientific_name") or "").strip()
        category = (row.get("category") or "").strip()

        if not category:
            empty += 1
            continue
        if category not in SPECIES_CATEGORIES:
            errors.append(f"line {line}: unknown category '{category}' "
                          f"for '{name}' (allowed: "
                          f"{', '.join(SPECIES_CATEGORIES)})")
            continue
        matches = species_by_name.get(key(name))
        if not matches:
            errors.append(f"line {line}: no species with scientific name "
                          f"'{name}'")
            continue
        for sp in matches:
            wanted.add((sp.tree_id, category))

    to_add = sorted(wanted - set(current))
    to_remove = sorted(set(current) - wanted) if sync else []

    if sync and errors and to_remove:
        print(f"NOT REMOVING {len(to_remove)} tag(s): fix the rejected "
              f"rows first.")
        to_remove = []

    def label(pair):
        return f"{names_by_id.get(pair[0], pair[0])} - {pair[1]}"

    for pair in to_add:
        print(("ADD    " if apply else "WOULD ADD    ") + label(pair))
        if apply:
            db.session.add(SpeciesCategory(species_id=pair[0],
                                           category=pair[1]))
    for pair in to_remove:
        print(("REMOVE " if apply else "WOULD REMOVE ") + label(pair))
        if apply:
            db.session.delete(current[pair])

    if apply:
        db.session.commit()
    else:
        db.session.rollback()

    for e in errors:
        print("REJECTED", e)
    print()
    print("APPLIED - changes saved." if apply
          else "DRY RUN - nothing written. Re-run with --apply to save.")
    counts = [("Rows read", len(rows)),
              ("Added" if apply else "Would add", len(to_add)),
              ("Already present", len(wanted & set(current))),
              ("Skipped (no category)", empty)]
    if sync:
        counts.append(("Removed" if apply else "Would remove",
                       len(to_remove)))
    counts.append(("Errors", len(errors)))
    for name, n in counts:
        print(f"{name:<22}: {n}")
    return len(errors)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=SPECIES_CATEGORIES_CSV,
                    help="CSV to read (default: %(default)s)")
    ap.add_argument("--apply", action="store_true",
                    help="write to the database (default: dry run)")
    ap.add_argument("--sync", action="store_true",
                    help="also remove tags the CSV does not list")
    args = ap.parse_args()

    with app_context():
        failed = load(args.csv, apply=args.apply, sync=args.sync)
    sys.exit(1 if failed else 0)
