"""
How many Eastern Pangasinan barangays each species fits, OLD vs NEW.

READ-ONLY for the database. It writes one CSV file.

RUN FROM PROJECT ROOT:
    python -m scripts.tools.species_coverage
    python -m scripts.tools.species_coverage --old path/to/backup.xlsx

WHAT IT COUNTS
    For each of the active reference species, the number of the 478
    Eastern Pangasinan barangays (Districts 5 and 6) that fall inside ALL
    of its ranges: rainfall, temperature, elevation, soil texture and
    salinity. The test is the recommender's own is_within_ranges(), the
    same rule the evaluation metrics use.

    OLD  ranges parsed from the backup species spreadsheet (--old).
    NEW  ranges as they are now in the database.

    Soil and salinity for OLD come from the CURRENT SOIL_MAP and SALINITY
    in seed_reference_data.py (keyed by common name), because the old
    spreadsheet holds only prose. So an OLD vs NEW difference shows the
    range changes, not the soil-map edits.

OUTPUT
    docs/appendix_species_coverage.csv, sorted by NEW descending, and a
    printed summary. Species with NEW = 0 are flagged.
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
import os
import sys
from types import SimpleNamespace

import pandas as pd

from app.models import Location, TreeSpecie
from app.services.recommender import is_within_ranges
from scripts.common import PROJECT_ROOT, SOURCE_DIR, app_context
from scripts.pipeline.seed_reference_data import SALINITY, SOIL_MAP, parse_range
from scripts.tools.eval_split import eastern_keys

DEFAULT_OLD = os.path.join(
    SOURCE_DIR, "Philippine_Tree_main_species_Database.backup-2026-11-28.xlsx"
)
OUTPUT = os.path.join(PROJECT_ROOT, "docs", "appendix_species_coverage.csv")


def old_species(path):
    """{common name lower: species-like object} from the backup spreadsheet."""
    df = pd.read_excel(path, header=0)
    df.columns = ["name", "sci", "alt", "temp", "rain", "soil", "src"][:len(df.columns)]
    out = {}
    for _, r in df.iterrows():
        name = str(r["name"]).strip()
        if not name or name.lower() == "nan":
            continue
        a_lo, a_hi = parse_range(r["alt"])
        t_lo, t_hi = parse_range(r["temp"])
        p_lo, p_hi = parse_range(r["rain"])
        out[name.lower()] = SimpleNamespace(
            specie_name=name,
            min_elevation_m=a_lo, max_elevation_m=a_hi,
            min_temp_c=t_lo, max_temp_c=t_hi,
            min_rainfall_mm=p_lo, max_rainfall_mm=p_hi,
            preferred_soil=SOIL_MAP.get(name),
            salinity_requirement=SALINITY.get(name, 0),
        )
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--old", default=DEFAULT_OLD,
                    help="backup species spreadsheet for the OLD ranges")
    args = ap.parse_args()

    if not os.path.exists(args.old):
        print("MISSING OLD FILE:", args.old)
        return 1
    old = old_species(args.old)
    keys = eastern_keys()

    with app_context():
        species = TreeSpecie.query.filter_by(is_reference=True).all()
        eastern = [
            loc for loc in Location.query.filter(
                Location.elevation_m.isnot(None)).all()
            if (loc.municipality.lower(), loc.barangay.lower()) in keys
        ]
        n = len(eastern)

        rows = []
        for sp in species:
            new = sum(1 for loc in eastern if is_within_ranges(loc, sp))
            o = old.get(sp.specie_name.lower())
            old_n = (sum(1 for loc in eastern if is_within_ranges(loc, o))
                     if o else None)
            rows.append({
                "common_name": sp.specie_name,
                "scientific_name": sp.scientific_name,
                "old_count": "" if old_n is None else old_n,
                "old_pct": "" if old_n is None else round(100 * old_n / n, 1),
                "new_count": new,
                "new_pct": round(100 * new / n, 1),
                "change": "" if old_n is None else new - old_n,
                "flag": "NEW = 0" if new == 0 else "",
            })

    rows.sort(key=lambda r: (-r["new_count"], r["common_name"]))
    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    with open(OUTPUT, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print(f"Eastern barangays : {n}")
    print(f"Active species    : {len(rows)}")
    print(f"{'Species':<20} {'OLD':>5} {'NEW':>5} {'Change':>7}")
    for r in rows:
        print(f"{r['common_name']:<20} {str(r['old_count']):>5} "
              f"{r['new_count']:>5} {str(r['change']):>7}  {r['flag']}")
    zero = [r["common_name"] for r in rows if r["new_count"] == 0]
    missing = [r["common_name"] for r in rows if r["old_count"] == ""]
    print(f"\nNEW = 0 ({len(zero)}): {', '.join(zero) or 'none'}")
    if missing:
        print(f"Not in the OLD file: {', '.join(missing)}")
    print("Saved:", OUTPUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
