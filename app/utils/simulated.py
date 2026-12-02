"""Simulated data: made-up sites that show a province-wide rollout, and test
organizations. Site.is_simulated and Organization.is_simulated mark them.

The rules, in one place:

- No total, average, export or map shading counts a simulated site. Use
  real_sites(), real_reports() and real_requests().
- A simulated site or organization says "Simulated" wherever it is listed
  or drawn.
- A whole town says "(Simulated)" only when its CENRO has no real site at
  all: simulated_municipalities(). In a CENRO with real sites, only the
  simulated site itself is labelled.
"""

from flask import session

from app.extensions import db
from app.models import (
    Location, MonitoringReport, Organization, Request, Site,
)

STAFF_ROLES = ('admin', 'superadmin')


# ----------------------------------------------------------------------
# leaving them out
# ----------------------------------------------------------------------

def real_sites(query):
    """Leave out simulated sites. The query must include Site."""
    return query.filter(Site.is_simulated.is_(False))


def real_reports(query):
    """Leave out monitoring reports of a simulated site."""
    return query.filter(~MonitoringReport.site.has(
        Site.is_simulated.is_(True)))


def real_requests(query):
    """Leave out requests about a simulated site: the site was made from
    the request, or the request is to adopt it."""
    return query.filter(
        ~Request.created_site.has(Site.is_simulated.is_(True)),
        ~Request.adopted_site.has(Site.is_simulated.is_(True)))


# ----------------------------------------------------------------------
# labelling towns
# ----------------------------------------------------------------------

def cenros_with_real_sites(without=()):
    """The CENROs with at least one real official site. The same answer for
    everyone, whatever sites they may see. `without` is site IDs to treat
    as simulated (scripts/tools/mark_simulated.py)."""
    from app.utils.jurisdiction import cenro_for_municipality, official_sites
    q = (db.session.query(Location.municipality).select_from(Site)
         .join(Location, Site.location_id == Location.location_id))
    if without:
        q = q.filter(Site.site_id.notin_(list(without)))
    return {cenro_for_municipality(m)
            for (m,) in real_sites(official_sites(q)).distinct()} - {None}


def simulated_municipalities():
    """The towns that say "(Simulated)" on the maps, of those the user can
    see: every site there is simulated, and the town's CENRO has no real
    site at all."""
    from app.utils.jurisdiction import cenro_for_municipality, scope_sites
    q = (db.session.query(Location.municipality, Site.is_simulated)
         .select_from(Site)
         .join(Location, Site.location_id == Location.location_id))
    kinds = {}
    for muni, simulated in scope_sites(q).all():
        kinds.setdefault(muni, set()).add(bool(simulated))
    real = cenros_with_real_sites()
    return sorted(m for m, k in kinds.items()
                  if k == {True} and cenro_for_municipality(m) not in real)


# ----------------------------------------------------------------------
# the banner
# ----------------------------------------------------------------------

# Pages that draw or list simulated sites themselves.
SITE_PAGES = {'dashboard.gis_map', 'dashboard.Reforestation_sites'}
ORG_PAGES = {'organization.organizations_list'}

# For someone who sees a CENRO that has no real sites.
NOTE_DISTRICTS = ("Includes simulated data for districts without real "
                  "records. Simulated figures are for demonstration only.")
# For a CENRO that has real sites, where only single records are simulated.
NOTE_RECORDS = ('Includes simulated records, for demonstration only. Each '
                'one is labelled "Simulated".')


def _shows_simulated(endpoint):
    """True when this page shows the user something simulated."""
    from app.utils.jurisdiction import current_cenro, scope_sites
    if endpoint == 'dashboard.index':
        # Members, leaders and officers see their own area only. The figures
        # leave simulated sites out, so a CENRO sees something simulated
        # only when its towns are; the province also counts them apart.
        if session.get('role') not in STAFF_ROLES:
            return False
        if current_cenro() is not None and not simulated_municipalities():
            return False
    elif endpoint in ORG_PAGES:
        q = db.session.query(Organization.organization_id).filter(
            Organization.is_simulated.is_(True))
        cenro = current_cenro()
        if cenro is not None:
            q = q.filter(Organization.cenro == cenro)
        return q.first() is not None
    elif endpoint not in SITE_PAGES:
        return False
    q = db.session.query(Site.site_id).filter(Site.is_simulated.is_(True))
    return scope_sites(q).first() is not None


def simulated_note(endpoint):
    """What the banner says on this page, or None for no banner."""
    if not _shows_simulated(endpoint):
        return None
    return NOTE_DISTRICTS if simulated_municipalities() else NOTE_RECORDS
