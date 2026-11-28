"""
Recommender metrics for the whole study area and for Eastern Pangasinan.

READ-ONLY. Nothing is written to the database.

RUN FROM PROJECT ROOT:
    python -m scripts.tools.eval_split

WHAT IT PRINTS
    Precision@K and NDCG@K at K = 1, 3, 5 (Source A, published tolerance
    ranges as ground truth) for two sets of barangays:

    1  ALL      every barangay with site data that has ground truth
                (1,199 of 1,365 at the time of writing)
    2  EASTERN  Districts 5 and 6 only (478 barangays)

    The district of each barangay comes from
    scripts/data/generated/barangay_climate.csv, because the location
    table has no district column.

WHY IT EXISTS
    evaluate_recommender.py reports the whole study area only. The study
    is about Eastern Pangasinan, so this gives the same metrics for that
    subset. It reuses evaluate_recommender.py's own functions, so the two
    scripts cannot disagree on the maths.
"""

# Lets the file run with VS Code's Run button (python path/to/file.py)
# as well as with python -m scripts....: puts the project root on the
# path, and imports `scripts` so .env is loaded before the app is.
if __package__ in (None, ""):
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(
        _os.path.abspath(__file__)))))
    import scripts  # noqa: F401

import csv
import sys

from app.models import Location, TreeSpecie
from scripts.common import CLIMATE_CSV, app_context
from scripts.tools import evaluate_recommender as ev

EASTERN_DISTRICTS = {"5", "6"}


def eastern_keys():
    """{(municipality, barangay)} in lower case for Districts 5 and 6."""
    with open(CLIMATE_CSV, newline="", encoding="utf-8") as f:
        return {
            (r["municipality"].strip().lower(), r["barangay"].strip().lower())
            for r in csv.DictReader(f)
            if r["district"].strip() in EASTERN_DISTRICTS
        }


def main():
    keys = eastern_keys()
    with app_context():
        species = TreeSpecie.query.filter_by(is_reference=True).all()
        locations = Location.query.filter(
            Location.elevation_m.isnot(None)
        ).all()

        print(f"Active reference species : {len(species)}")
        if not species:
            print("No reference species. Run seed_reference_data first.")
            return 1

        def truth(loc):
            return ev.ground_truth_from_ranges(loc, species)

        eastern = [
            loc for loc in locations
            if (loc.municipality.lower(), loc.barangay.lower()) in keys
        ]

        ev.evaluate("ALL BARANGAYS", locations, truth, species)
        ev.evaluate("EASTERN PANGASINAN (Districts 5 and 6)",
                    eastern, truth, species)
    return 0


if __name__ == "__main__":
    sys.exit(main())
