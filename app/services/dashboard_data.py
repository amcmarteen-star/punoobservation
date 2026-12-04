"""
The figures for each role's dashboard.

Everything here reuses the rules the official figures already follow:
  - official_sites(): a site counts once its request is approved, and an
    archived site is left out. Temporary sites under review are not official.
  - DENR_THRESHOLD (85%) is the survival target.
  - Survival is averaged per site first, then across sites, as the
    analytics endpoint does.

No new metric is defined here. A figure with no data is None, never 0.
"""

from datetime import date, timedelta

from flask import url_for
from sqlalchemy import func

from app.extensions import db
from app.models import (
    Location, Organization, ReforestationRecord, Request, Site, SiteVisit,
    User, VisitAssignment,
)
from app.services.monitoring import DENR_THRESHOLD
from app.services.request_site import site_position
from app.services.request_stage import AT_ORGANIZATION, CENRO_ACTIONABLE
from app.services.request_timeline import build_timeline
from app.services.site_survival import pct, survival_note, survival_rows
from app.utils.jurisdiction import official_sites
from app.utils.timeutil import manila_now


# ----------------------------------------------------------------------
# site sets and their figures
# ----------------------------------------------------------------------

def official_site_ids(*criteria):
    q = db.session.query(Site.site_id).join(
        Location, Site.location_id == Location.location_id)
    if criteria:
        q = q.filter(*criteria)
    return [row[0] for row in official_sites(q).all()]


def site_figures(site_ids):
    """Seedlings targeted and planted, and survival over the sites."""
    if not site_ids:
        return {'sites': 0, 'target': 0, 'actual': 0,
                'survival': None, 'monitored': 0}
    target, actual = db.session.query(
        func.coalesce(func.sum(ReforestationRecord.target_quantity), 0),
        func.coalesce(func.sum(ReforestationRecord.actual_quantity_planted), 0),
    ).filter(ReforestationRecord.site_id.in_(site_ids)).one()
    per_site = (db.session.query(ReforestationRecord.site_id,
                                 func.avg(ReforestationRecord.survival_rate))
                .filter(ReforestationRecord.site_id.in_(site_ids),
                        ReforestationRecord.survival_rate.isnot(None))
                .group_by(ReforestationRecord.site_id).all())
    values = [v for _, v in per_site if v is not None]
    return {
        'sites': len(site_ids),
        'target': int(target),
        'actual': int(actual),
        'survival': (sum(values) / len(values)) if values else None,
        'monitored': len(values),
    }


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def story_for(fig, where):
    """One sentence about the figures. `where` reads like 'for X Association'."""
    if fig['sites'] == 0:
        return f"No reforestation sites {where} yet."
    if fig['survival'] is None:
        return (f"{_plural(fig['sites'], 'site')} {where}. "
                "No monitoring reports yet.")
    return (f"{_plural(fig['sites'], 'site')} {where} "
            f"{'has' if fig['sites'] == 1 else 'have'} "
            f"{fig['target']:,} contracted seedlings. Survival is "
            f"{pct(fig['survival'])}%, against the "
            f"{DENR_THRESHOLD:.0f}% target.")


MEMBER_SECTIONS = {'sites': '#dash-sites', 'seedlings': '#dash-sites',
                   'survival': '#dash-sites'}
# Each target shows exactly what its tile counts. The leader's "Sites"
# tile used to open the organization table, which also lists sites under
# review; the map section counts official sites only, like the tile.
LEADER_SECTIONS = {'sites': '#dash-sites', 'seedlings': '#dash-years',
                   'survival': '#dash-survival'}


def tiles_for(fig, sections=MEMBER_SECTIONS):
    """The three KPI tiles every member and leader sees. Each jumps to
    its section on the same dashboard."""
    if fig['survival'] is None:
        survival = {'label': 'Survival', 'value': 'No reports yet',
                    'sub': f"Target {DENR_THRESHOLD:.0f}%", 'tone': 'neutral'}
    else:
        below = fig['survival'] < DENR_THRESHOLD
        survival = {'label': 'Survival', 'value': f"{pct(fig['survival'])}%",
                    'sub': f"Target {DENR_THRESHOLD:.0f}%",
                    'tone': 'below' if below else 'ok'}
    survival['href'] = sections['survival']
    return [
        {'label': 'Sites', 'value': f"{fig['sites']:,}", 'count': fig['sites'],
         'sub': 'official sites', 'tone': 'neutral',
         'href': sections['sites'], 'go': 'See map'},
        {'label': 'Seedlings (contracted)', 'value': f"{fig['target']:,}",
         'count': fig['target'],
         'sub': 'in the contracts', 'tone': 'neutral',
         'href': sections['seedlings']},
        survival,
    ]


def _barangay(user):
    if not user.location_id:
        return None
    return db.session.get(Location, user.location_id)


def _points(site_ids, home_location_id=None):
    """Map markers for sites.

    A site with real coordinates gets its own solid dot. Sites without
    (every DENR-imported site) are grouped: one hollow marker per barangay
    centre, `approx` True, with `count` sites. `home` marks the viewer's
    own barangay, drawn with a dark ring.
    """
    if not site_ids:
        return []
    out, groups = [], {}
    for site in Site.query.filter(Site.site_id.in_(site_ids)).all():
        home = bool(home_location_id) and site.location_id == home_location_id
        pos = site_position(site)
        if pos:
            out.append({'lat': pos[0], 'lon': pos[1], 'name': site.site_name,
                        'home': home, 'approx': False, 'count': 1})
            continue
        loc = site.location
        if loc is None or loc.latitude is None or loc.longitude is None:
            continue                      # nowhere to draw it; counted apart
        g = groups.setdefault(loc.location_id, {
            'lat': loc.latitude, 'lon': loc.longitude,
            'name': f"{loc.barangay}, {loc.municipality}",
            'home': home, 'approx': True, 'count': 0})
        g['count'] += 1
    return out + list(groups.values())


def _timeline_for(user):
    req = (Request.query.filter_by(user_id=user.user_id)
           .order_by(Request.date_submitted.desc()).first())
    return (req, build_timeline(req)) if req else (None, None)


# ----------------------------------------------------------------------
# member (also the base of the leader page)
# ----------------------------------------------------------------------

def member_context(user):
    """An active member's dashboard: their organization's official sites.
    The species card is for their own barangay."""
    barangay = _barangay(user)
    org = db.session.get(Organization, user.organization_id)
    ids = official_site_ids(Site.organization_id == org.organization_id)
    fig = site_figures(ids)
    where = f"for {org.organization_name}"

    species = None
    if barangay is not None:
        # The request form's own rule, as on the request page: only species
        # inside every reference range for the barangay.
        from app.routes.dashboard import suggest_species
        species = suggest_species(barangay, range_filter=True)
        species['recommendations'] = (species.get('recommendations') or [])[:3]

    # The map section shows the same sites as the tiles, with the member's
    # own barangay highlighted.
    map_points = _points(ids, barangay.location_id if barangay else None)
    map_section = {
        'title': "Your organization's sites",
        'unmapped': len(ids) - sum(p['count'] for p in map_points),
    }

    req, timeline = _timeline_for(user)
    return {
        'org': org,
        'barangay': barangay,
        'figures': fig,
        'kpis': tiles_for(fig),
        'story': story_for(fig, where),
        'request': req,
        'timeline': timeline,
        'species': species,
        'points': map_points,
        'map_section': map_section,
    }


# ----------------------------------------------------------------------
# leader
# ----------------------------------------------------------------------

def _gap(survival):
    """'0.3 points below the 85% target'. Worked out from the figure as it
    is shown, so the two always add up."""
    diff = float(pct(survival)) - DENR_THRESHOLD
    target = f"the {DENR_THRESHOLD:.0f}% target"
    if not diff:
        return f"exactly {target}"
    size = f"{abs(diff):.1f}".removesuffix('.0')
    return (f"{size} {'point' if size == '1' else 'points'} "
            f"{'below' if diff < 0 else 'above'} {target}")


def leader_findings(fig, rows, years, no_year, municipalities):
    """What the leader's figures say, in words: the headline and the title
    of each section. `rows` are the survival_rows of the same sites."""
    total, measured = len(rows), fig['monitored']
    below = sum(r['below'] for r in rows)
    missing = total - measured
    bare = sum(not r['seedlings'] for r in rows)
    target = f"{DENR_THRESHOLD:.0f}%"

    if not total:
        headline = "Your organization has no official sites yet"
        detail = "A site appears here once the CENRO approves its request."
    elif not measured:
        headline = (f"No survival figure yet for your {_plural(total, 'site')}")
        detail = ("Survival appears here after a monitoring report is "
                  "approved.")
    else:
        survival = f"Survival is {pct(fig['survival'])}%"
        if measured * 2 < total:
            headline = (f"{survival}, but only {measured} of {total} sites "
                        f"{'has' if measured == 1 else 'have'} a figure")
        else:
            headline = f"{survival}, {_gap(fig['survival'])}"
        parts = []
        if below:
            worst = next(r for r in rows if r['below'])
            parts.append(
                f"{_plural(below, 'site')} {'is' if below == 1 else 'are'} "
                f"below {target}" + (": " if below == 1 else ", the lowest is ")
                + f"{worst['name']} ({worst['survival_text']}).")
        else:
            parts.append(f"Every site with a figure meets {target}.")
        if missing:
            parts.append(
                f"{_plural(missing, 'site')} {'has' if missing == 1 else 'have'}"
                " no survival figure yet, so the average does not speak for "
                f"{'it' if missing == 1 else 'them'}.")
        detail = " ".join(parts)

    if not measured:
        survival_title = "No site has a survival figure yet"
    elif measured == 1:
        survival_title = ("The only measured site "
                          f"{'is below' if below else 'meets'} {target}")
    elif below:
        survival_title = (f"{below} of {_plural(measured, 'measured site')} "
                          f"{'is' if below == 1 else 'are'} below {target}")
    else:
        survival_title = f"Every measured site meets {target}"

    filled = [y for y in years if y['target']]
    if not filled:
        years_title = "No contracted seedlings with a year yet"
    elif len(filled) == 1 and not no_year:
        years_title = f"All contracted seedlings are from {filled[0]['year']}"
    elif len(filled) == 1:
        years_title = (f"{filled[0]['target']:,} seedlings are from "
                       f"{filled[0]['year']}")
    else:
        top = max(filled, key=lambda y: y['target'])
        years_title = (f"{top['year']} was the biggest year, with "
                       f"{top['target']:,} seedlings")

    if not total:
        map_title = "No sites to show yet"
    elif municipalities == 1:
        map_title = f"Your {_plural(total, 'site')} in one municipality"
    else:
        map_title = f"Your {total} sites are in {municipalities} municipalities"

    return {
        'headline': headline, 'detail': detail,
        'survival_title': survival_title, 'years_title': years_title,
        'map_title': map_title, 'filled_years': filled,
        'total': total, 'measured': measured, 'below': below,
        'meets': measured - below, 'missing': missing, 'bare': bare,
    }

def leader_context(user, org):
    member = member_context(user)
    fig = member['figures']
    member['kpis'] = tiles_for(fig, LEADER_SECTIONS)
    site_tile, seedling_tile, survival_tile = member['kpis']

    waiting_members = (User.query
                       .filter(User.organization_id == org.organization_id,
                               User.org_status == 'pending',
                               User.email_verified.is_(True))
                       .order_by(User.username).all())
    requests_to_review = (Request.query
                          .filter(Request.organization_id == org.organization_id,
                                  Request.status.in_(AT_ORGANIZATION))
                          .order_by(Request.date_submitted).all())

    # seedlings per year, official sites only
    sites = (Site.query.join(Location, Site.location_id == Location.location_id)
             .filter(Site.site_id.in_(official_site_ids(
                 Site.organization_id == org.organization_id))).all())
    by_year = {}
    no_year = 0
    for site in sites:
        year = site.year_contracted
        if not year:
            no_year += site_figures([site.site_id])['target']
            continue
        f = site_figures([site.site_id])
        bucket = by_year.setdefault(int(year), {'year': int(year),
                                                'target': 0, 'actual': 0})
        bucket['target'] += f['target']
        bucket['actual'] += f['actual']
    years = [by_year[y] for y in sorted(by_year)]

    # Not decided yet: the organization's requests, and sites already made
    # for a request that is still open. None of them is in the figures.
    org_site = Request.created_site.has(
        Site.organization_id == org.organization_id)
    under_review = (Request.query
                    .filter(db.or_(Request.organization_id
                                   == org.organization_id, org_site),
                            Request.status.in_(AT_ORGANIZATION
                                               + CENRO_ACTIONABLE))
                    .order_by(Request.date_submitted.desc()).all())

    # the official sites behind the survival figure, the same set it uses
    by_site = survival_rows([s.site_id for s in sites])

    findings = leader_findings(
        fig, by_site, years, no_year,
        len({s.location.municipality for s in sites}))
    member['map_section']['title'] = findings['map_title']
    if findings['total']:
        planted_at = findings['total'] - findings['bare']
        site_tile['sub'] = f"{findings['measured']} with a survival figure"
        seedling_tile['sub'] = f"contracted at {_plural(planted_at, 'site')}"
    if fig['survival'] is not None:
        survival_tile['sub'] = _gap(fig['survival'])

    invite_url = (url_for('organization.join_page', token=org.join_token,
                          _external=True) if org.join_token else None)
    return {
        **member,
        'queue': {
            'waiting_members': waiting_members,
            'requests': requests_to_review,
        },
        'gauge': fig['survival'],
        'gauge_text': (pct(fig['survival'])
                       if fig['survival'] is not None else None),
        'findings': findings,
        'survival_rows': by_site,
        'survival_note': survival_note(by_site),
        'years': years,
        'years_no_year': no_year,
        'under_review': under_review,
        'invite_url': invite_url,
    }


# ----------------------------------------------------------------------
# field officer
# ----------------------------------------------------------------------

def _visited_since_assigned(assignment):
    since = (assignment.created_at.date() if assignment.created_at
             else date.min)
    return SiteVisit.query.filter(
        SiteVisit.site_id == assignment.site_id,
        SiteVisit.user_id == assignment.officer_id,
        SiteVisit.visit_date >= since,
    ).first() is not None


def officer_context(user):
    today = manila_now().date()
    week_start = today - timedelta(days=today.weekday())

    open_assignments = (VisitAssignment.query
                        .filter_by(officer_id=user.user_id, status='Open')
                        .all())
    todo = []
    for a in open_assignments:
        site = db.session.get(Site, a.site_id)
        if site is None:
            continue
        overdue = (a.target_date is not None and a.target_date < today
                   and not _visited_since_assigned(a))
        todo.append({
            'site': site,
            'site_name': site.site_name,
            'visit_type': a.visit_type,
            'target_date': a.target_date,
            'overdue': overdue,
        })
    todo.sort(key=lambda t: (not t['overdue'],
                             t['target_date'] or date.max))

    overdue_count = sum(1 for t in todo if t['overdue'])
    # The visits behind the "this week" and "awaiting approval" tiles,
    # listed on the dashboard so each tile opens exactly what it counts.
    week_visits = (SiteVisit.query.filter(
        SiteVisit.user_id == user.user_id,
        SiteVisit.visit_date >= week_start,
        SiteVisit.visit_date <= today,
    ).order_by(SiteVisit.visit_date.desc()).all())
    visits_this_week = len(week_visits)
    # Awaiting approval is the CENRO's step: a neutral tile, not an alert.
    pending_visits = (SiteVisit.query
                      .filter_by(user_id=user.user_id, status='Pending')
                      .order_by(SiteVisit.submitted_at.desc()).all())
    awaiting = len(pending_visits)

    tiles = [
        {'label': 'Visits this week', 'value': f"{visits_this_week:,}",
         'count': visits_this_week,
         'sub': 'recorded since Monday', 'tone': 'neutral',
         'href': '#dash-week', 'go': 'See list'},
        {'label': 'Overdue', 'value': f"{overdue_count:,}",
         'count': overdue_count,
         'sub': 'past the target date, no visit yet',
         'tone': 'below' if overdue_count else 'ok',
         'href': '#dash-todo', 'go': 'See list'},
        {'label': 'Awaiting approval', 'value': f"{awaiting:,}",
         'count': awaiting,
         'sub': 'with your CENRO', 'tone': 'neutral',
         'href': '#dash-awaiting', 'go': 'See list'},
    ]
    if not todo and not visits_this_week and not awaiting:
        story = "No visits are assigned to you yet."
    else:
        story = (f"You have {_plural(len(todo), 'open visit')}"
                 + (f", {overdue_count} overdue." if overdue_count else "."))
    return {
        'story': story,
        'tiles': tiles,
        'todo': todo,
        'week_visits': week_visits,
        'pending_visits': pending_visits,
        'points': _points([t['site'].site_id for t in todo]),
    }
