"""
Rename the old site-visit status 'Rejected' to 'Revisit requested'.

"Reject" on a site visit became "Request revisit": the visit is kept and
sent back to the field (app/routes/visits.py). Visits reviewed before
that still say 'Rejected'. This renames them so every visit uses the one
status. Request statuses are a different column and are not touched.

RUN FROM PROJECT ROOT:
    python -m scripts.tools.normalize_visit_status            (dry run)
    python -m scripts.tools.normalize_visit_status --apply    (writes)

DRY RUN BY DEFAULT. Without --apply it only lists the visits it would
change. Safe to run twice: the second run finds nothing.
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
import sys

from app.extensions import db
from app.models import SiteVisit
from scripts.common import app_context

OLD = 'Rejected'
NEW = 'Revisit requested'


def normalize(apply=False):
    rows = (SiteVisit.query.filter(SiteVisit.status == OLD)
            .order_by(SiteVisit.visit_id).all())
    for v in rows:
        site = v.site.site_name if v.site else f"site {v.site_id}"
        print(("RENAMED   " if apply else "WOULD RENAME ")
              + f"visit #{v.visit_id} ({site}): {OLD} -> {NEW}")
        if apply:
            v.status = NEW
    if apply:
        db.session.commit()
    else:
        db.session.rollback()
    print()
    print("APPLIED - changes saved." if apply
          else "DRY RUN - nothing written. Re-run with --apply to save.")
    print(f"{'Renamed' if apply else 'Would rename'}: {len(rows)}")
    return len(rows)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true",
                    help="write to the database (default: dry run)")
    args = ap.parse_args()
    with app_context():
        normalize(apply=args.apply)
    sys.exit(0)
