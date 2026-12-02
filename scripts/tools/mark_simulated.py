"""
Mark organizations, and all their sites, as simulated.

For test organizations that came in through the normal import, and were
counted like real ones. A simulated site is left out of the findings on
the dashboards (the story, the totals, survival, the ranking, the charts)
and labelled on the maps. Nothing is deleted: its reports, visits and
requests stay.

DRY RUN BY DEFAULT. Nothing is changed unless --apply is given.

    python -m scripts.tools.mark_simulated 225 226            # report only
    python -m scripts.tools.mark_simulated 225 226 --apply    # mark, one transaction

The numbers are organization IDs. They are different in every database, so
read the names in the dry run first.

Refused: an organization that an account belongs to, or that somebody has
an open application for. Real people use those.

remove_synthetic deletes everything that is simulated before the system is
handed over. Marked sites go then too, with their reports and visits.
Take a backup first.
"""

# Lets the file run with VS Code's Run button as well as python -m.
if __package__ in (None, ""):
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(
        _os.path.abspath(__file__)))))
    import scripts  # noqa: F401

import argparse
import sys
from collections import defaultdict

import sqlalchemy as sa

from app.extensions import db
from app.models import (
    AuditLog, Location, MonitoringReport, Organization,
    OrganizationRegistration, Site, SiteVisit, User,
)
from app.services.dashboard_data import official_site_ids, site_figures
from app.services.org_registration import OPEN
from scripts.common import app_context


def find(org_ids):
    """[(organization, its sites that are not marked yet)]. ValueError,
    with the reason, when one of them must not be marked."""
    out = []
    for org_id in dict.fromkeys(org_ids):
        org = db.session.get(Organization, org_id)
        if org is None:
            raise ValueError(f"there is no organization {org_id}")
        people = User.query.filter_by(organization_id=org_id).count()
        if people:
            raise ValueError(f"{people} account(s) belong to {org_id} "
                             f"{org.organization_name}, so it is in use")
        waiting = OrganizationRegistration.query.filter(
            OrganizationRegistration.claimed_organization_id == org_id,
            OrganizationRegistration.status.in_(OPEN)).count()
        if waiting:
            raise ValueError(f"somebody has applied to lead {org_id} "
                             f"{org.organization_name}")
        out.append((org, Site.query.filter(
            Site.organization_id == org_id, Site.is_simulated.is_(False))
            .order_by(Site.site_id).all()))
    return out


def _figures(site_ids):
    fig = site_figures(site_ids)
    survival = (f"{fig['survival']:.2f}%" if fig['survival'] is not None
                else "none")
    return fig, survival


def report(found):
    sites = [s for _, mine in found for s in mine]
    ids = {s.site_id for s in sites}
    print(f"\nMARK AS SIMULATED: {len(found)} organization(s), "
          f"{len(sites)} site(s)")
    for org, mine in found:
        print(f"\n   {org.organization_id}  {org.organization_name}"
              f"{'  (already marked)' if org.is_simulated else ''}")
        for s in mine:
            fig, survival = _figures([s.site_id])
            reports = MonitoringReport.query.filter_by(site_id=s.site_id).count()
            visits = SiteVisit.query.filter_by(site_id=s.site_id).count()
            print(f"      site {s.site_id}  {s.location.barangay}, "
                  f"{s.location.municipality}  {s.site_code or 'no code'}  "
                  f"{s.site_status}")
            print(f"         {fig['target']:,} seedlings, survival "
                  f"{survival}, {reports} report(s), {visits} visit(s)")
        if not mine:
            print("      no site left to mark")

    print("\nDASHBOARD FIGURES, real official sites, now -> after")
    for cenro in sorted({s.cenro or '' for s in sites}):
        now = official_site_ids(Site.is_simulated.is_(False),
                                Site.cenro == (cenro or None))
        a, survival_now = _figures(now)
        b, survival_after = _figures([i for i in now if i not in ids])
        print(f"   CENRO {cenro or 'not set'}")
        print(f"      sites                 {a['sites']:>10,} -> {b['sites']:>10,}")
        print(f"      contracted seedlings  {a['target']:>10,} -> {b['target']:>10,}")
        print(f"      survival              {survival_now:>10} -> {survival_after:>10}")

    # The same rule as simulated_municipalities(), for the sites after.
    print("\nON THE MAPS, after")
    places = defaultdict(set)
    for site_id, simulated, town in db.session.query(
            Site.site_id, Site.is_simulated, Location.municipality).join(
            Location, Site.location_id == Location.location_id):
        places[town].add(simulated or site_id in ids)
    for town in sorted({s.location.municipality for s in sites}):
        print(f"   {town}: " + ('"Simulated", it has no real site left'
                                if places[town] == {True}
                                else '"includes simulated"'))


def apply(found):
    """Mark them. All or nothing. Returns how many sites were marked."""
    try:
        done = 0
        for org, mine in found:
            if org.is_simulated and not mine:
                continue
            org.is_simulated = True
            for site in mine:
                site.is_simulated = True
            done += len(mine)
            # Written directly: log_action() needs a web request.
            db.session.add(AuditLog(
                username='mark_simulated', action='mark_simulated',
                entity_type='organization', entity_id=org.organization_id,
                detail=(f'Marked "{org.organization_name}" as simulated, with '
                        'site(s): '
                        + (', '.join(str(s.site_id) for s in mine) or 'none'))))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return done


def main():
    parser = argparse.ArgumentParser(
        description="Mark organizations and their sites as simulated.")
    parser.add_argument('organizations', nargs='+', type=int, metavar='ID',
                        help="organization IDs")
    parser.add_argument('--apply', action='store_true',
                        help="mark them (default: report only)")
    args = parser.parse_args()
    with app_context():
        if not args.apply and db.engine.dialect.name == 'postgresql':
            # the database itself refuses any change in a dry run
            db.session.execute(sa.text('SET TRANSACTION READ ONLY'))
        url = db.engine.url
        print(f"Database: {url.database} on {url.host or 'this computer'}")
        try:
            found = find(args.organizations)
        except ValueError as problem:
            print(f"\nSTOPPED: {problem}. Nothing was changed.")
            return 1
        report(found)
        if not args.apply:
            print("\nDRY RUN. Nothing was changed. "
                  "Back up, then run again with --apply.")
            return 0
        done = apply(found)
        print(f"\nDONE. {len(found)} organization(s) and {done} site(s) "
              "marked as simulated.")
        return 0


if __name__ == '__main__':
    sys.exit(main())
