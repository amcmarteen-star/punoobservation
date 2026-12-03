"""
Survival site by site: the table under each survival figure.

The figure and its table follow one rule, the one site_figures() and the
CENRO dashboard already use: a site's survival is the average of its
planting records, and the figure is the plain average of the sites. Each
site counts once, whatever its size. Sites with no survival are listed but
not averaged.
"""

from sqlalchemy import func

from app.extensions import db
from app.models import (
    Location, MonitoringReport, ReforestationRecord, Site,
)
from app.services.monitoring import DENR_THRESHOLD

FIELD = 'Field-monitored'
DENR = 'DENR-reported'


def pct(value):
    """A percentage for people. Whole numbers, unless rounding would hide
    which side of the target the value is on (84.6 must not read 85%)."""
    if (value < DENR_THRESHOLD) != (round(value) < DENR_THRESHOLD):
        # 84.96 would still read 85.0 with one decimal
        one = f"{value:.1f}"
        return one if float(one) < DENR_THRESHOLD else "84.9"
    return f"{value:.0f}"


def _sources(site_ids):
    """{site_id: source}. A record's survival comes from the field once an
    approved monitoring report set it (admin.review_report); otherwise it
    is the figure in the DENR contract file."""
    from_field = {r for (r,) in db.session.query(MonitoringReport.record_id)
                  .join(ReforestationRecord, ReforestationRecord.record_id
                        == MonitoringReport.record_id)
                  .filter(ReforestationRecord.site_id.in_(site_ids),
                          MonitoringReport.approval_status == 'Approved',
                          MonitoringReport.survival_rate.isnot(None))}
    kinds = {}
    for site_id, record_id in db.session.query(
            ReforestationRecord.site_id, ReforestationRecord.record_id
    ).filter(ReforestationRecord.site_id.in_(site_ids),
             ReforestationRecord.survival_rate.isnot(None)):
        kinds.setdefault(site_id, set()).add(
            FIELD if record_id in from_field else DENR)
    return {s: (k.pop() if len(k) == 1 else f'{FIELD} and {DENR}')
            for s, k in kinds.items()}


def survival_rows(site_ids):
    """One row per site, lowest survival first, sites without one last."""
    if not site_ids:
        return []
    figures = {s: (int(target or 0), survival) for s, target, survival in
               db.session.query(
                   ReforestationRecord.site_id,
                   func.sum(ReforestationRecord.target_quantity),
                   func.avg(ReforestationRecord.survival_rate))
               .filter(ReforestationRecord.site_id.in_(site_ids))
               .group_by(ReforestationRecord.site_id)}
    sources = _sources(site_ids)
    rows = []
    for site, loc in (db.session.query(Site, Location)
                      .join(Location, Site.location_id == Location.location_id)
                      .filter(Site.site_id.in_(site_ids))):
        target, survival = figures.get(site.site_id, (0, None))
        rows.append({
            'site_id': site.site_id,
            'name': site.site_name,
            'code': site.site_code,
            'barangay': f"{loc.barangay}, {loc.municipality}",
            'seedlings': target,
            'survival': survival,
            'survival_text': f"{pct(survival)}%" if survival is not None else None,
            'below': survival is not None and survival < DENR_THRESHOLD,
            'source': sources.get(site.site_id),
            'year': site.year_contracted,
        })
    rows.sort(key=lambda r: (r['survival'] is None, r['survival'] or 0,
                             r['name'], r['site_id']))
    return rows


def survival_note(rows):
    """One line: how the figure above the table is worked out."""
    counted = sum(r['survival'] is not None for r in rows)
    if not counted:
        return None
    note = (f"The figure is the plain average of {counted} "
            f"site{'' if counted == 1 else 's'} with a survival rate. Each "
            "site counts once, whatever its number of seedlings.")
    left = len(rows) - counted
    if left:
        note += (f" {left} site{'' if left == 1 else 's'} without one "
                 f"{'is' if left == 1 else 'are'} not counted.")
    return note
