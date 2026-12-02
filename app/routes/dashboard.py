# app/routes/dashboard.py
from flask import Blueprint, render_template, session, jsonify, redirect, url_for, request, flash, current_app, abort
from app.extensions import db
from app.utils.decorators import login_required
from app.models import (
    Site, ReforestationRecord, MonitoringReport, MonitoringPlot,
    MonitoringPhoto, Location, Notification, Request, RequestAttachment,
    User, TreeSpecie, AuditLog, SpeciesCategory, SyntheticSiteArea,
)
from app.utils.audit import log_action
from app.utils.documents import send_private_document
from app.utils.organization import needs_organization, request_block
from app.utils.tour import TOUR_VERSION
from app.services.request_stage import (
    ORG_PENDING, SUBMITTED, AT_ORGANIZATION, CENRO_ACTIONABLE,
    apply_resubmit, initial_status, notify_cenro, notify_org_leaders,
    org_has_active_leader, request_notice, resubmit_problem,
)
from app.models import Organization
from app.services.request_timeline import (
    build_timeline, can_see_contact, can_see_request,
)
from app.services.dashboard_data import (
    leader_context, member_context, officer_context,
)
from app.services.cenro_dashboard import build_context, waiting_counts
from app.utils.simulated import real_sites, simulated_municipalities
from app.services.notification_links import notification_icon, notification_url
from sqlalchemy import func
from collections import defaultdict
import math
from datetime import datetime
from zoneinfo import ZoneInfo
from app.services.recommender import (
    recommend_for_location, get_scale_bounds, reference_species,
    species_vector, _fmt, SALINITY_LABELS,
    SPECIES_CATEGORIES, PURPOSE_ALL, check_purpose,
)
from app.services.wikipedia import (
    refresh_species_summary, WikipediaUnavailable, LICENSE_NAME, LICENSE_URL,
)
from app.services.request_site import (
    SITE_REQUEST_TYPES, ADOPTION_REQUEST_TYPE, REQUEST_TYPES,
    DESCRIPTION_TEMPLATE, tidy_description,
    LAND_OWNERSHIP_CHOICES, LAND_COVER_CHOICES,
    parse_pin, parse_boundary, boundary_centre, boundary_points,
    points_outside, parse_spacing, density_from_spacing, estimate_seedlings,
    PLANTING_TYPES, proposed_area_for_site, request_view, site_position,
    geometry_bbox, approximate_position,
)
from app.utils.timeutil import day_label, format_time, manila_now, format_datetime
from app.utils.security import (
    password_problem, upload_problem,
)
from app.utils.jurisdiction import (
    normalize_municipality, cenro_for_municipality, reviewing_admins,
    can_see_unofficial_sites, can_see_site, region_label,
    CENRO_GEOJSON, CENRO_REGIONS, map_cenros, barangay_geojson_names,
)
from app.services.recommender_eval import species_evaluation
import json, os, re
from app.services.monitoring import (
    DENR_THRESHOLD, survival_text, inspect_photo, border_problems,
    extract_photo_metadata, check_timestamp, compute_survival,
    build_boundary, point_in_geojson, haversine_m, save_photo, save_request_file,
    is_request_document,
)
from app.utils.jurisdiction import (
    scope_sites, scope_locations, allowed_municipalities, official_sites,
    without_archived,
    can_see_municipality, canonical_municipality,
    current_cenro, is_superadmin, scope_label,
    CENRO_LIST, CENRO_MUNICIPALITIES,
)
from app.utils.decorators import login_required,field_officer_required

MANILA = ZoneInfo("Asia/Manila")

# A request is "pending" until a CENRO decides it. Same pair the admin
# review queue counts as Pending (admin.review_requests).
PENDING_REQUEST_STATUSES = ('Submitted', 'Under Review',
                            'Pending Org Approval', 'Returned')


def _time_ago(dt):
    """'3 hours ago' style label.

    The DB column has no timezone, so SQLAlchemy hands back a naive
    datetime holding Manila wall-clock time (that's what the model's
    default writes). Compare against Manila "now" with its own tzinfo
    stripped so both sides are naive.
    """
    if not dt:
        return ""
    now = datetime.now(MANILA).replace(tzinfo=None)
    if dt.tzinfo is not None:
        dt = dt.astimezone(MANILA).replace(tzinfo=None)
    delta = now - dt
    seconds = delta.total_seconds()
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = int(seconds // 3600)
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = int(seconds // 86400)
    if days < 7:
        return f"{days} day{'s' if days != 1 else ''} ago"
    return dt.strftime('%b %d, %Y')


def _day_label(dt):
    """Section header for a notification's date: Today / Yesterday / date."""
    if not dt:
        return "Earlier"
    today = datetime.now(MANILA).date()
    if dt.tzinfo is not None:
        dt = dt.astimezone(MANILA)
    d = dt.date()
    if d == today:
        return "Today"
    if (today - d).days == 1:
        return "Yesterday"
    return dt.strftime('%B %d, %Y')


dashboard_bp = Blueprint('dashboard', __name__)

@dashboard_bp.route('/')
def home():
    if session.get('user_id'):
        return redirect(url_for('dashboard.index'))
    return render_template('Landing.html')

def _geometry(barangay):
    """The barangay's outline for the mini map, or None."""
    if barangay is None:
        return None
    return _load_barangay_geometry(barangay.municipality, barangay.barangay)


def _home_dashboard():
    """Members, leaders and field officers each get their own page. The
    admin analytics page is for CENRO and provincial staff only."""
    user = db.session.get(User, session.get('user_id'))
    if session.get('role') == 'field_officer':
        return render_template('DashboardOfficer.html',
                               active_page='dashboard',
                               d=officer_context(user), geometry=None)
    if (user.organization_id and user.org_role == 'leader'
            and user.org_status == 'active'):
        org = db.session.get(Organization, user.organization_id)
        d = leader_context(user, org)
        return render_template('DashboardLeader.html',
                               active_page='dashboard', d=d,
                               geometry=_geometry(d['barangay']))
    d = member_context(user)
    return render_template('DashboardMember.html',
                           active_page='dashboard', d=d,
                           geometry=_geometry(d['barangay']))


@dashboard_bp.route('/dashboard')
@login_required
def index():
    if session.get('role') not in ('admin', 'superadmin'):
        return _home_dashboard()
    # CENRO and provincial staff. The figures come from the analytics
    # endpoint, already limited to the user's CENRO (the province for
    # provincial staff and superadmins).
    analytics = api_dashboard_analytics().get_json()
    cenro = current_cenro()
    scope_name = f"CENRO {cenro}" if cenro else "the province"
    districts, _barangays, _areas = _map_files()
    return render_template(
        'Dashboard.html',
        active_page='dashboard',
        c=build_context(analytics, scope_name),
        waiting=waiting_counts(),
        districts=districts,
        scope_name=scope_name,
    )

@dashboard_bp.route('/gis-map')
def gis_map():
    """
    Renders the full interactive GIS Map page. Open to guests.

    /gis-map?request=1 opens it in request mode for a signed-in user:
    they find the place, drop a pin or draw the plot (or pick a site to
    adopt), then continue to the request form with it filled in.
    """
    request_mode = (request.args.get('request') == '1'
                    and bool(session.get('user_id')))
    if request_mode and request_block(
            db.session.get(User, session['user_id'])):
        # The requests page explains why the button is off.
        return redirect(url_for('dashboard.requests_page'))
    district_files, barangay_urls, map_areas = _map_files()
    return render_template(
        'GIS_map.html',
        # Staff get the proposed boundary layer and its key. The API
        # checks the role again, so this flag only decides what is drawn.
        can_see_proposed=can_see_unofficial_sites(),
        # Title in the top bar: the user's part of the province.
        region_label=region_label(),
        # District and barangay outlines for the user's CENRO, or for the
        # whole province when they have none.
        district_files=district_files,
        barangay_urls=barangay_urls,
        # The area filter's choices, west to east.
        map_areas=map_areas,
        # towns drawn dashed and labelled "Simulated", as on the dashboard map
        simulated_munis=simulated_municipalities(),
        # toolbar search: the shared place picker, over the user's area
        map_places=[{'id': l.location_id, 'municipality': l.municipality,
                     'barangay': l.barangay}
                    for l in scope_locations(Location.query)
                    .order_by(Location.municipality, Location.barangay)],
        request_mode=request_mode,
        request_config={
            "requestTypes": list(REQUEST_TYPES),
            "siteTypes": list(SITE_REQUEST_TYPES),
            "adoption": ADOPTION_REQUEST_TYPE,
            "municipalities": _request_municipalities(),
            # True for CENRO staff, so the map blames jurisdiction; for
            # everyone else a missing town just has no data yet.
            "limited": current_cenro() is not None,
            "geojsonUrls": barangay_urls,
            "formUrl": url_for('dashboard.requests_page'),
        } if request_mode else None,
    )


def _map_files():
    """
    The map files the current user's GIS map loads, from CENRO_GEOJSON.

    Returns (districts, barangay_urls, areas).
      districts  {"district": 5, "cenro": "Urdaneta City", "url": ...},
                 in district order
      areas      one per CENRO, for the area filter:
                 {"cenro": ..., "region": "Eastern Pangasinan",
                  "label": "Eastern", "districts": [5, 6]},
                 ordered by district number, which runs west to east
    Barangay files are listed only when they exist (either layout, see
    CENRO_GEOJSON), so a CENRO without any still shows its districts.
    """
    districts, barangay_urls, areas = [], [], []
    for cenro in map_cenros():
        folder = CENRO_GEOJSON[cenro]["folder"]
        numbers = sorted(CENRO_GEOJSON[cenro]["districts"])
        for n in numbers:
            districts.append({
                "district": n,
                "cenro": cenro,
                "url": url_for('static',
                               filename=f'geojson/{folder}/district{n}.geojson'),
            })
        region = CENRO_REGIONS.get(cenro, cenro)
        areas.append({
            "cenro": cenro,
            "region": region,
            "label": region.replace(" Pangasinan", ""),
            "districts": numbers,
        })
        barangay_urls.extend(url_for('static', filename=name)
                             for name in _barangay_files(cenro))
    districts.sort(key=lambda d: d["district"])
    areas.sort(key=lambda a: a["districts"][0] if a["districts"] else 99)
    return districts, barangay_urls, areas


def _request_municipalities():
    """Municipalities the current user may submit a request in."""
    q = (
        db.session.query(Location.municipality)
        .filter(Location.elevation_m.isnot(None))
    )
    q = scope_locations(q)
    return [m[0] for m in q.distinct().order_by(Location.municipality).all()]


def _request_places():
    """Every barangay the current user may submit a request in, for the
    shared place picker. The same rule as _request_municipalities()."""
    q = Location.query.filter(Location.elevation_m.isnot(None))
    q = scope_locations(q)
    return [{'id': l.location_id, 'municipality': l.municipality,
             'barangay': l.barangay}
            for l in q.order_by(Location.municipality, Location.barangay)]


@dashboard_bp.route('/api/locate')
def locate_point():
    """
    "Use my location": the municipality and barangay a GPS point is in.
    Open to everyone, like the map's outlines (Register uses the picker
    too). The page fills its boxes; the person still confirms and submits.
    """
    from app.services.locate import locate
    try:
        lat = float(request.args.get('lat', ''))
        lng = float(request.args.get('lng', ''))
    except ValueError:
        return jsonify({'found': False,
                        'message': 'Send lat and lng as numbers.'}), 400
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return jsonify({'found': False,
                        'message': 'That is not a valid position.'}), 400
    return jsonify(locate(current_app.static_folder, lat, lng))


@dashboard_bp.route('/api/barangay-outline')
@login_required
def barangay_outline():
    """The barangay's outline (GeoJSON geometry) for the monitoring form's
    border check (static/js/border-check.js). null when there is none."""
    muni = (request.args.get('municipality') or '').strip()
    brgy = (request.args.get('barangay') or '').strip()
    if not muni or not brgy:
        return jsonify({'geometry': None}), 400
    return jsonify({'geometry': _load_barangay_geometry(muni, brgy),
                    'barangay': brgy})


@dashboard_bp.route('/api/municipality/<name>')
def municipality_info(name):
    if not can_see_municipality(name):
        return jsonify({
            "found": False,
            "municipality": name,
            "reason": "Outside your CENRO jurisdiction.",
        })   
    
    # The map sends the GeoJSON spelling ("UrdanetaCity"), which does not
    # match the Location rows. Resolve it to the database spelling first.
    lookup = canonical_municipality(name) or name

    locations = Location.query.filter(
        func.lower(Location.municipality) == lookup.lower()
    ).all()

    if not locations:
        return jsonify({"found": False, "municipality": name})

    sites_data = []
    for location in locations:
        for site in location.sites:
            # guests and normal users see official sites only
            if not can_see_site(site):
                continue

            # The site's own position when it has one, so Locate lands on
            # its tree; else the centre of its approximate area (its tree
            # stands there too); otherwise the barangay centroid.
            position = site_position(site)
            approx = None if position else approximate_position(site)
            spot = position or approx
            totals = db.session.query(
                func.sum(ReforestationRecord.target_quantity),
                func.sum(ReforestationRecord.actual_quantity_planted)
            ).filter(ReforestationRecord.site_id == site.site_id).first()

            sites_data.append({
                "site_id": site.site_id,
                "site_name": site.site_name,
                "barangay": location.barangay,
                "municipality": location.municipality,
                "site_code": site.site_code,
                "area_size_ha": site.area_size_ha,
                "year_contracted": site.year_contracted,
                "date_established": site.date_established.strftime('%Y-%m-%d') if site.date_established else None,
                "target_trees": totals[0] or 0,
                "actual_trees": totals[1] or 0,
                "lat": spot[0] if spot else location.latitude,
                "lon": spot[1] if spot else location.longitude,
                # False: lat/lon is the barangay centre or a made-up
                # spot in the barangay, not the site's surveyed position.
                "exact": position is not None,
                # True: lat/lon is the centre of a synthetic area
                "approximate": approx is not None,
                # made from a request: the map offers Site visits to staff
                "from_request": site.source_request_id is not None,
                "simulated": bool(site.is_simulated),
            })

    first = locations[0]
    # Simulated sites are listed but not counted, unless the whole town is
    # simulated and says so on the map.
    counted = [s for s in sites_data if not s["simulated"]]
    if (len(counted) < len(sites_data)
            and first.municipality in simulated_municipalities()):
        counted = sites_data
    return jsonify({
        "found": True,
        "municipality": first.municipality,
        "province": first.province,
        "region": first.region,
        "site_count": len(counted),
        "tree_total": sum(s["target_trees"] for s in counted),
        "sites": sites_data
    })

#Reforestation Sites
@dashboard_bp.route('/sites')
@login_required
def Reforestation_sites():
    q = (
        Site.query
        .join(Location)
        .order_by(Location.municipality, Location.barangay, Site.site_name)
    )
    q = scope_sites(q)
    # "Our organization's sites": for an active member of an organization,
    # only the sites that organization holds (?ours=1).
    me = db.session.get(User, session.get('user_id'))
    org_member = bool(me and me.organization_id and me.org_status == 'active'
                      and me.role == 'normal_user')
    ours = org_member and request.args.get('ours') == '1'
    if ours:
        q = q.filter(Site.organization_id == me.organization_id)
    # Archived sites (closed as not suitable) are left out; the page says
    # how many and where to find them.
    archived_count = q.filter(Site.site_status == 'Not Suitable').count()
    sites = without_archived(q).all()

    grouped = defaultdict(lambda: defaultdict(list))
    for s in sites:
        grouped[s.location.municipality][s.location.barangay].append(s)

    # seedling totals per site
    totals = db.session.query(
        ReforestationRecord.site_id,
        func.sum(ReforestationRecord.target_quantity).label('target_total'),
        func.sum(ReforestationRecord.actual_quantity_planted).label('actual_total')
    ).group_by(ReforestationRecord.site_id).all()

    site_totals = {t.site_id: t for t in totals}

    # Choices for the export dialog: the contract years of the sites it
    # exports. Simulated ones are listed here, never exported.
    real = [s for s in sites if not s.is_simulated]
    export_years = sorted({s.year_contracted for s in real
                           if s.year_contracted is not None})
    export_has_no_year = any(s.year_contracted is None for s in real)

    return render_template('Sites.html', grouped=grouped, site_totals=site_totals, scope = scope_label(),
                           org_member=org_member, ours=ours,
                           archived_count=archived_count,
                           export_years=export_years,
                           export_has_no_year=export_has_no_year,
                           has_simulated=len(real) < len(sites))

@dashboard_bp.route('/notifications')
@login_required
def notifications_page():
    user_id = session.get('user_id')
    tab = request.args.get('tab', 'unread')

    REQUEST_TYPES = ['Request Update', 'New Request']

    query = Notification.query.filter_by(user_id=user_id)

    if tab == 'unread':
        query = query.filter(Notification.is_read.is_(False))
    elif tab == 'read':
        query = query.filter(Notification.is_read.is_(True))
    elif tab == 'requests':
        query = query.filter(Notification.notification_type.in_(REQUEST_TYPES))
    elif tab == 'reports':
        # field work: monitoring reports and site visits
        query = query.filter(Notification.notification_type.in_(
            ('Report', 'Site Visit')))

    notifications = query.order_by(Notification.created_at.desc()).all()

    # --- group by day, and add a relative time string ---
    now = datetime.now(ZoneInfo("Asia/Manila"))
    today = now.date()

    def time_ago(dt):
        if not dt:
            return ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("Asia/Manila"))
        secs = (now - dt).total_seconds()
        if secs < 60:
            return "just now"
        if secs < 3600:
            return f"{int(secs // 60)} min ago"
        if secs < 86400:
            return f"{int(secs // 3600)} hr ago"
        return dt.strftime('%d %b, %I:%M %p')

    groups = []
    current = None

    for n in notifications:
        n.time_ago = time_ago(n.created_at)          # attached for the template

        label = day_label(n.created_at)      # the shared date-group header

        if current is None or current["label"] != label:
            current = {"label": label, "notifications": []}
            groups.append(current)
        current["notifications"].append(n)

    base = Notification.query.filter_by(user_id=user_id)
    counts = {
        'unread': base.filter(Notification.is_read.is_(False)).count(),
        'all': base.count(),
        # field work, the same two types the Reports tab lists
        'reports': base.filter(Notification.notification_type.in_(
            ('Report', 'Site Visit'))).count(),
        'requests': base.filter(
            Notification.notification_type.in_(REQUEST_TYPES)).count(),
    }

    return render_template(
        'Notifications.html',
        active_page='notifications',
        grouped=groups,
        counts=counts,
        unread=counts['unread'],
        tab=tab,
    )

@dashboard_bp.route('/api/notifications')
@login_required
def api_notifications():
    """Used by the topbar bell dropdown: unread first (newest first), then
    the most recent read ones, 8 at most, and the unread count. The full
    history stays on the notifications page."""
    user_id = session.get('user_id')
    LIMIT = 8

    def newest(read):
        return (Notification.query
                .filter_by(user_id=user_id, is_read=read)
                .order_by(Notification.created_at.desc(),
                          Notification.notification_id.desc()))
    unread = newest(False).limit(LIMIT).all()
    recent = unread + (newest(True).limit(LIMIT - len(unread)).all()
                       if len(unread) < LIMIT else [])
    unread_count = Notification.query.filter_by(
        user_id=user_id, is_read=False
    ).count()

    return jsonify({
        "unread_count": unread_count,
        "notifications": [
            {
                "id": n.notification_id,
                "type": n.notification_type,
                "message": n.message,
                "is_read": n.is_read,
                "report_id": n.report_id,
                "visit_id": n.visit_id,
                "site_id": n.site_id,
                "request_id": n.request_id,
                "link": notification_url(n),
                "created_at": (
                    n.created_at.strftime('%b %d, %I:%M %p')
                    if n.created_at else ""
                ),
                # the shared date-group header, and the time under it
                "day": day_label(n.created_at),
                # one icon table (notification_links.NOTIF_ICONS)
                "icon_cls": notification_icon(n)[0],
                "icon_svg": notification_icon(n)[1],
                "time": format_time(n.created_at),
            }
            for n in recent
        ]
    })


@dashboard_bp.route('/api/notifications/<int:notification_id>/read',
                    methods=['POST'])
@login_required
def mark_notification_read(notification_id):
    """Mark one notification read. Called from the dropdown or full page."""
    user_id = session.get('user_id')
    notif = Notification.query.filter_by(
        notification_id=notification_id, user_id=user_id
    ).first()

    if not notif:
        return jsonify({"error": "not found"}), 404

    notif.is_read = True
    db.session.commit()
    return jsonify({"success": True})


@dashboard_bp.route('/api/notifications/<int:notification_id>/unread',
                    methods=['POST'])
@login_required
def mark_notification_unread(notification_id):
    """Mark one notification unread. Mirrors mark_notification_read."""
    user_id = session.get('user_id')
    notif = Notification.query.filter_by(
        notification_id=notification_id, user_id=user_id
    ).first()

    if not notif:
        return jsonify({"error": "not found"}), 404

    notif.is_read = False
    db.session.commit()
    return jsonify({"success": True})


@dashboard_bp.route('/api/notifications/<int:notification_id>/delete',
                    methods=['POST'])
@login_required
def delete_notification(notification_id):
    """Delete one notification. Only its owner may delete it."""
    user_id = session.get('user_id')
    notif = Notification.query.filter_by(
        notification_id=notification_id, user_id=user_id
    ).first()

    if not notif:
        return jsonify({"error": "not found"}), 404

    db.session.delete(notif)
    db.session.commit()
    return jsonify({"success": True})


@dashboard_bp.route('/api/notifications/mark-all-read', methods=['POST'])
@login_required
def mark_all_notifications_read():
    """Mark every unread notification for this user as read. Called from
    the 'Mark all as read' action in the dropdown and the full page."""
    user_id = session.get('user_id')
    Notification.query.filter_by(user_id=user_id, is_read=False).update(
        {"is_read": True}
    )
    db.session.commit()
    return jsonify({"success": True})


@dashboard_bp.route('/api/tour/done', methods=['POST'])
@login_required
def tour_done():
    """Record that this user finished or skipped the first-time tour, so
    the Dashboard stops starting it (partials/_tour.html). Replaying it
    from the help panel calls this again, which changes nothing."""
    user = db.session.get(User, session.get('user_id'))
    if user is not None:
        if user.tour_completed_at is None:
            user.tour_completed_at = manila_now()
        user.tour_version = TOUR_VERSION
        db.session.commit()
    return jsonify({"success": True})

def _sign_up_barangay():
    """
    The Location picked at sign-up by the signed-in user, or None.

    None for guests, for accounts made before the sign-up barangay was
    saved, and when that barangay has no elevation data (the picker
    cannot show it, so it is not a usable default).
    """
    user_id = session.get('user_id')
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if user is None or user.location_id is None:
        return None
    location = db.session.get(Location, user.location_id)
    if location is None or location.elevation_m is None:
        return None
    return location


@dashboard_bp.route('/recommendations')
def recommendations():
    """
    Species recommendation page.
 
    Shows a municipality/barangay picker. When a barangay is chosen,
    runs the engine and shows the ranked species.
 
    Open to guests, same as the GIS map, so the panel can see it
    without logging in.

    Province-wide for every role: a recommendation is reference
    information, not a CENRO record, so jurisdiction does not limit it.
    """
    q = (
        db.session.query(Location.municipality)
        .filter(Location.elevation_m.isnot(None))
    )
    municipalities = [
        m[0] for m in q.distinct().order_by(Location.municipality).all()
    ]
    # barangays with data, for the "Recommendations cover all N" note
    barangay_total = (
        Location.query.filter(Location.elevation_m.isnot(None)).count()
    )

    selected_muni = request.args.get('municipality', '')
    selected_brgy = request.args.get('barangay', '')
    # A user starts on the barangay they picked at sign-up. This applies
    # only when the page is opened with no picker values at all. The
    # picker always sends both fields, so a cleared picker stays cleared
    # and the user's own choice is never overwritten.
    if 'municipality' not in request.args and 'barangay' not in request.args:
        home = _sign_up_barangay()
        if home is not None:
            selected_muni = home.municipality
            selected_brgy = home.barangay
    # Purpose filter: which CENRO category to score (default: all species).
    # An unknown value is refused, not ignored.
    selected_purpose = request.args.get('purpose') or PURPOSE_ALL
    try:
        check_purpose(selected_purpose)
    except ValueError as e:
        abort(400, description=str(e))

    # The Purpose dropdown offers only categories with at least one
    # reference species tagged (scripts/tools/load_species_categories.py).
    # An untagged category would score nothing, so until species are
    # tagged the dropdown is not shown at all.
    tagged = {
        c for (c,) in db.session.query(SpeciesCategory.category)
        .join(TreeSpecie, TreeSpecie.tree_id == SpeciesCategory.species_id)
        .filter(TreeSpecie.is_reference.is_(True))
        .distinct()
    }
    purpose_choices = [c for c in SPECIES_CATEGORIES if c in tagged]

    barangays = []
    if selected_muni:
        barangays = (
            Location.query
            .filter(Location.municipality == selected_muni)
            .filter(Location.elevation_m.isnot(None))
            .order_by(Location.barangay)
            .all()
        )
 
    result = None
    if selected_muni and selected_brgy:
        location = (
            Location.query
            .filter(Location.municipality == selected_muni)
            .filter(Location.barangay == selected_brgy)
            .first()
        )
        if location:
            result = recommend_for_location(location, top_k=5,
                                            purpose=selected_purpose)
 
    return render_template(
        'Recommendations.html',
        active_page='recommendations',
        municipalities=municipalities,
        barangay_total=barangay_total,
        barangays=barangays,
        selected_muni=selected_muni,
        selected_brgy=selected_brgy,
        species_categories=SPECIES_CATEGORIES,
        purpose_choices=purpose_choices,
        purpose_all=PURPOSE_ALL,
        selected_purpose=selected_purpose,
        result=result,
    )
 
 
@dashboard_bp.route('/api/recommend/<int:location_id>')
def api_recommend(location_id):
    """
    JSON recommendations for one barangay.
 
    Used by the GIS map info panel. Open to guests.
    """
    location = Location.query.get(location_id)
    if location is None:
        return jsonify({"found": False, "reason": "Barangay not found."}), 404
 
    return jsonify(recommend_for_location(location, top_k=5))
 
 
@dashboard_bp.route('/api/recommend')
def api_recommend_by_name():
    """
    JSON recommendations looked up by municipality and barangay name.
 
    Used by the GIS map, which knows names but not location ids.
    Matching is case-insensitive and ignores spaces, because
    barangay.geojson writes 'SanManuel' while the database may hold
    'San Manuel'.
    """
    muni = request.args.get('municipality', '')
    brgy = request.args.get('barangay', '')
 
    if not muni or not brgy:
        return jsonify({
            "found": False,
            "reason": "Provide both municipality and barangay."
        }), 400
    # Province-wide, like the recommendation page: no jurisdiction check.

    def squash(col):
        """Strip spaces, dots and dashes, then lowercase - in SQL."""
        expr = func.lower(col)
        for ch in (' ', '.', '-'):
            expr = func.replace(expr, ch, '')
        return expr
 
    def squash_py(s):
        return s.lower().replace(' ', '').replace('.', '').replace('-', '')
 
    location = (
        Location.query
        .filter(squash(Location.municipality) == squash_py(muni))
        .filter(squash(Location.barangay) == squash_py(brgy))
        .first()
    )
 
    if location is None:
        return jsonify({
            "found": False,
            "reason": f"No data for {brgy}, {muni}."
        }), 404
 
    # Optional purpose (the request form's planting type). Unknown values
    # are refused, not ignored.
    purpose = request.args.get('purpose') or PURPOSE_ALL
    try:
        check_purpose(purpose)
    except ValueError as e:
        return jsonify({"found": False, "reason": str(e)}), 400

    return jsonify(suggest_species(location, purpose))


def suggest_species(location, purpose=PURPOSE_ALL, range_filter=None):
    """
    The New Request form's species suggestion, also shown again on the
    request detail page ("Suitable species for this site").

    With a purpose, only species that fit the barangay are suggested:
    inside every reference range, by is_within_ranges(), the same rule as
    the evaluation label and the hard filter. They keep their cosine
    order, top 5. Without a purpose nothing is dropped (the full ranking
    marks the misfits instead), unless range_filter=True.
    """
    result = recommend_for_location(location, top_k=5, purpose=purpose)
    if range_filter is None:
        range_filter = purpose != PURPOSE_ALL
    if range_filter and result.get("found"):
        fit = [r for r in result["all_scores"] if r["within_all_ranges"]]
        result["recommendations"] = fit[:5]
        result["fitting_species"] = len(fit)
        what = purpose.lower() if purpose != PURPOSE_ALL else ""
        if purpose != PURPOSE_ALL and not reference_species(purpose):
            result["reason"] = f"No {what} species in our reference list yet."
        elif not fit:
            result["reason"] = (f"No {what + ' ' if what else ''}species in our "
                                f"list fit this barangay's conditions.")
        elif len(fit) < 5:
            result["note"] = (f"Only {len(fit)} {what + ' ' if what else ''}species "
                              f"in our list fit this barangay's conditions.")
    return result


@dashboard_bp.route('/api/species-evaluation/<int:tree_id>')
def api_species_evaluation(tree_id):
    """
    Evaluation metrics for one species, opened from one barangay.

    Backs the detail panel on the recommendation page. Returns three
    things: why THIS barangay scored the way it did, how the species
    performs as a classifier across every barangay in the user's scope
    (precision, recall, F1, confusion matrix), and the engine-wide
    Precision@K / NDCG@K for context.

    Open to guests, same as the recommendation page itself. Province-wide
    for every role: metrics are computed over every barangay with data.
    """
    species = TreeSpecie.query.get(tree_id)
    if species is None:
        return jsonify({"found": False, "reason": "Species not found."}), 404

    location_id = request.args.get('location_id', type=int)
    if location_id is None:
        return jsonify({
            "found": False,
            "reason": "Provide location_id.",
        }), 400

    location = Location.query.get(location_id)
    if location is None:
        return jsonify({"found": False, "reason": "Barangay not found."}), 404

    species_list = TreeSpecie.query.filter_by(is_reference=True).all()
    if not species_list:
        return jsonify({
            "found": False,
            "reason": "No reference species to evaluate against.",
        }), 404

    locations = Location.query.filter(Location.elevation_m.isnot(None)).all()

    payload = species_evaluation(species, location, locations, species_list)
    payload["scope"] = scope_label()
    return jsonify(payload)


@dashboard_bp.route('/api/species-info/<int:tree_id>')
def api_species_info(tree_id):
    """
    Species details for the info panel opened from a thumbnail.

    Open to guests, same as the recommendation page.

    Wikipedia is contacted only when this species has never been looked
    up. After that the saved copy is served, so the panel still works
    without internet and Wikipedia is not called on every click. A failed
    lookup is not saved, so the next open simply tries again. A
    superadmin can refresh the saved copy from the panel.
    """
    species = db.session.get(TreeSpecie, tree_id)
    if species is None:
        return jsonify({"found": False, "reason": "Species not found."}), 404

    wiki_error = None
    if species.wiki_fetched_at is None and species.scientific_name:
        try:
            refresh_species_summary(species)
            db.session.commit()
        except WikipediaUnavailable as exc:
            db.session.rollback()
            wiki_error = str(exc)

    wikipedia = None
    if species.wiki_extract:
        wikipedia = {
            "title": species.wiki_title,
            "extract": species.wiki_extract,
            "url": species.wiki_url,
            "retrieved": species.wiki_fetched_at.strftime('%Y-%m-%d'),
            "license": LICENSE_NAME,
            "license_url": LICENSE_URL,
        }

    return jsonify({
        "found": True,
        "species": {
            "tree_id": species.tree_id,
            "specie_name": species.specie_name,
            "scientific_name": species.scientific_name,
            "native_to": species.native_to,
            "habitat": SALINITY_LABELS.get(species.salinity_requirement),
            "elevation_range": _fmt(species.min_elevation_m,
                                    species.max_elevation_m, "m"),
            "temperature_range": _fmt(species.min_temp_c,
                                      species.max_temp_c, "C"),
            "rainfall_range": _fmt(species.min_rainfall_mm,
                                   species.max_rainfall_mm, "mm"),
            "preferred_soil": species.preferred_soil,
            "source": species.source,
        },
        "wikipedia": wikipedia,
        "wiki_error": wiki_error,
        "can_refresh": is_superadmin(),
    })


"""
ADD THIS ROUTE TO: app/routes/dashboard.py

Paste at the BOTTOM, after api_recommend_by_name().

Serves reforestation sites for the map, GROUPED BY BARANGAY.

WHY GROUPED
-----------
Site has no coordinates of its own. Sites are located through their
Location, which carries the barangay centroid. Several sites in one
barangay therefore share an identical coordinate.

Plotting them individually stacks every marker on the same pixel, so a
barangay with five sites looks like one. Grouping gives one marker per
barangay carrying its site count, which is both accurate and readable.
"""

# ======================================================================
# PASTE FROM HERE
# ======================================================================


@dashboard_bp.route('/api/sites-geo')
def api_sites_geo():
    """
    Reforestation site markers for the map.

    A site with a real position gets its own marker there (see
    site_position): the centre of its published GPS boundary, or else
    the requester's pin for a site made from a request.

    Every other site is grouped into one marker at its barangay
    centroid, as before. The DENR contract profile records no site
    coordinates, so scattering those across the barangay would invent
    spatial data we do not have.

    Each marker has a kind: "proposed" for a site made from a request
    whose boundary is not published yet, otherwise "official". The two
    kinds are never grouped into one marker. Proposed markers only reach
    staff, because scope_sites() hides those sites from everyone else.

    Nor are real and simulated sites: "simulated" is True for a marker of
    simulated ones, and its totals are theirs alone.

    Open to guests, same as the rest of the map. The response keeps the
    "barangays" key the map already reads; each entry is one marker.
    """
    q = (
        db.session.query(Location, Site)
        .join(Site, Site.location_id == Location.location_id)
        .filter(Location.latitude.isnot(None))
    )
    rows = scope_sites(q).all()

    # sum planting figures per site in one query rather than per row
    totals = dict(
        db.session.query(
            ReforestationRecord.site_id,
            func.sum(ReforestationRecord.target_quantity),
        )
        .group_by(ReforestationRecord.site_id)
        .all()
    )

    actuals = dict(
        db.session.query(
            ReforestationRecord.site_id,
            func.sum(ReforestationRecord.actual_quantity_planted),
        )
        .group_by(ReforestationRecord.site_id)
        .all()
    )

    grouped = {}

    for loc, site in rows:
        # closed: the requester was offered another site
        if site.site_status == 'Not Suitable':
            continue
        kind = ("proposed"
                if site.source_request_id and not site.boundary_published
                else "official")
        position = site_position(site)
        # No position of its own: the centre of its synthetic area, so
        # every site still gets its own tree (labelled approximate).
        approx = None
        if position is None:
            approx = approximate_position(site)
            if approx is not None:
                position = (approx[0], approx[1], "approximate area")

        bbox = None
        if position is not None:
            key = ("site", site.site_id)
            lat, lon, placed_by = position
            # The boundary this site's tree stands for, so the map can
            # hide the tree once that boundary is large on screen.
            if placed_by == "published boundary":
                bbox = geometry_bbox(site.boundary_geojson)
            elif approx is not None:
                bbox = geometry_bbox(site.synthetic_area.geometry_geojson)
            elif site.source_request is not None:
                bbox = geometry_bbox(site.source_request.boundary_geojson)
        else:
            key = ("barangay", loc.location_id, kind)
            if site.is_simulated:
                key += ("simulated",)
            lat, lon, placed_by = loc.latitude, loc.longitude, None

        if key not in grouped:
            grouped[key] = {
                "marker_id": "-".join(str(k) for k in key),
                "location_id": loc.location_id,
                "municipality": loc.municipality,
                "barangay": loc.barangay,
                "lat": lat,
                "lon": lon,
                "kind": kind,
                "simulated": bool(site.is_simulated),
                # True: this marker is one site at its own position.
                # False: sites grouped at the barangay centroid.
                "exact": position is not None,
                # True: the position is the centre of a synthetic area,
                # made up inside the barangay, not surveyed
                "approximate": approx is not None,
                "placed_by": placed_by,
                # [south, west, north, east], or None when the tree has
                # no boundary of its own to give way to
                "bbox": bbox,
                "site_count": 0,
                "total_area_ha": 0.0,
                "total_target": 0,
                "total_actual": 0,
                "sites": [],
            }

        g = grouped[key]
        target = int(totals.get(site.site_id) or 0)
        actual = int(actuals.get(site.site_id) or 0)

        g["site_count"] += 1
        g["total_area_ha"] += float(site.area_size_ha or 0)
        g["total_target"] += target
        g["total_actual"] += actual

        g["sites"].append({
            "site_id": site.site_id,
            "site_name": site.site_name,
            "site_code": site.site_code,
            "area_size_ha": site.area_size_ha,
            "year_contracted": site.year_contracted,
            "zone_type": site.zone_type,
            "target_trees": target,
            "actual_trees": actual,
            # made from a request: the map offers Site visits to staff
            "from_request": site.source_request_id is not None,
            "simulated": bool(site.is_simulated),
        })

    out = list(grouped.values())
    # real sites already have a marker at this barangay centre, so the
    # simulated one is drawn beside it
    centres = {g["location_id"] for g in out
               if not g["exact"] and not g["simulated"]}
    for g in out:
        g["total_area_ha"] = round(g["total_area_ha"], 2)
        g["beside"] = (g["simulated"] and not g["exact"]
                       and g["location_id"] in centres)

    return jsonify({
        "count": len(out),
        "total_sites": sum(g["site_count"] for g in out),
        "barangays": out,
    })


# ======================================================================
# PASTE TO HERE
# ======================================================================
#
# IMPORTS NEEDED at the top of dashboard.py:
#
#     from app.models import Location, Site, ReforestationRecord
#     from sqlalchemy import func
#
# Site and ReforestationRecord are probably already imported for
# municipality_info(). Check before adding duplicates.

"""
HEATMAP ROUTE

PASTE AT THE BOTTOM OF: app/routes/dashboard.py

Returns a value per barangay for one metric, plus the colour breaks the
legend needs.

WHY BREAKS ARE COMPUTED SERVER-SIDE
-----------------------------------
The legend must show the same thresholds the map uses. Computing them in
two places invites drift. The API returns both the values and the breaks,
so the JavaScript never decides anything numeric.

Quantile breaks are used rather than equal intervals. Reforestation data
is heavily skewed - a handful of barangays hold most of the seedlings -
so equal intervals would put nearly everything in the lowest band and
the map would look empty.
"""

# ======================================================================
# PASTE FROM HERE
# ======================================================================


@dashboard_bp.route('/api/heatmap')
def api_heatmap():
    """
    Per-barangay values for the map shading.

    ?metric=sites      number of reforestation sites
    ?metric=seedlings  total seedlings actually planted
    ?metric=target     total target seedlings
    ?metric=area       total hectares under contract

    Simulated sites are left out: a barangay with no other site is not
    shaded.
    """
    metric = request.args.get('metric', 'sites')

    valid = {'sites', 'seedlings', 'target', 'area'}
    if metric not in valid:
        return jsonify({
            "error": f"Unknown metric. Use one of: {', '.join(sorted(valid))}"
        }), 400

    q = (
        db.session.query(Location, Site)
        .join(Site, Site.location_id == Location.location_id)
    )
    rows = real_sites(official_sites(scope_sites(q))).all()

    planted = dict(
        db.session.query(
            ReforestationRecord.site_id,
            func.sum(ReforestationRecord.actual_quantity_planted),
        )
        .group_by(ReforestationRecord.site_id)
        .all()
    )

    targets = dict(
        db.session.query(
            ReforestationRecord.site_id,
            func.sum(ReforestationRecord.target_quantity),
        )
        .group_by(ReforestationRecord.site_id)
        .all()
    )

    # accumulate per barangay
    values = {}
    for loc, site in rows:
        key = (loc.municipality, loc.barangay)

        if key not in values:
            values[key] = {
                "municipality": loc.municipality,
                "barangay": loc.barangay,
                "sites": 0,
                "seedlings": 0,
                "target": 0,
                "area": 0.0,
            }

        v = values[key]
        v["sites"] += 1
        v["seedlings"] += int(planted.get(site.site_id) or 0)
        v["target"] += int(targets.get(site.site_id) or 0)
        v["area"] += float(site.area_size_ha or 0)

    out = []
    for v in values.values():
        out.append({
            "municipality": v["municipality"],
            "barangay": v["barangay"],
            "value": round(v[metric], 2),
            "sites": v["sites"],
            "seedlings": v["seedlings"],
            "target": v["target"],
            "area": round(v["area"], 2),
        })

    breaks = _quantile_breaks([o["value"] for o in out if o["value"] > 0])

    labels = {
        "sites": "Reforestation sites",
        "seedlings": "Seedlings planted",
        "target": "Target seedlings",
        "area": "Area under contract (ha)",
    }

    units = {
        "sites": "sites",
        "seedlings": "seedlings",
        "target": "seedlings",
        "area": "ha",
    }

    return jsonify({
        "metric": metric,
        "label": labels[metric],
        "unit": units[metric],
        "breaks": breaks,
        "with_data": len(out),
        "barangays": out,
    })


SYNTHETIC_NOTE = ("Approximate areas are synthetic, for visualization: each "
                  "has the site's real hectares, but its shape and place "
                  "in the barangay are made up.")


@dashboard_bp.route('/api/site-areas')
def api_site_areas():
    """
    One shape per site for the "Site areas" view of the GIS map heat map,
    coloured by a metric.

    ?metric=sites|seedlings|target|area    the value each shape carries
                                           (default: seedlings)
    ?municipality=...  ?barangay=...        optional filters

    The shape is the site's published GPS boundary when it has one
    ("synthetic": false), else the square made by
    scripts/tools/make_synthetic_areas.py ("synthetic": true): the site's
    size, at an INVENTED position inside its barangay. Sites with neither
    are left out.

    Same sites as /api/heatmap: scope_sites (CENRO staff see their own
    CENRO; unofficial sites hidden from the public), official_sites (no
    sites still under review or closed as not suitable) and real_sites (no
    simulated ones). "breaks" are quantile breaks over the sites, as
    /api/heatmap gives per barangay.
    """
    metric = request.args.get('metric', 'seedlings')
    valid = {'sites', 'seedlings', 'target', 'area'}
    if metric not in valid:
        return jsonify({
            "error": f"Unknown metric. Use one of: {', '.join(sorted(valid))}"
        }), 400

    q = (
        db.session.query(Site, Location)
        .join(Location, Location.location_id == Site.location_id)
    )
    q = real_sites(official_sites(scope_sites(q)))

    municipality = (request.args.get('municipality') or '').strip()
    if municipality:
        name = canonical_municipality(municipality) or municipality
        q = q.filter(func.lower(Location.municipality) == name.lower())
    barangay = (request.args.get('barangay') or '').strip()
    if barangay:
        q = q.filter(func.lower(Location.barangay) == barangay.lower())

    rows = q.all()
    ids = [site.site_id for site, _loc in rows]

    squares = {}
    planted, targets = {}, {}
    if ids:
        squares = {
            a.site_id: a for a in
            SyntheticSiteArea.query.filter(SyntheticSiteArea.site_id.in_(ids))
        }
        for sid, p, t in (
            db.session.query(
                ReforestationRecord.site_id,
                func.sum(ReforestationRecord.actual_quantity_planted),
                func.sum(ReforestationRecord.target_quantity),
            )
            .filter(ReforestationRecord.site_id.in_(ids))
            .group_by(ReforestationRecord.site_id)
        ):
            planted[sid], targets[sid] = int(p or 0), int(t or 0)

    features = []
    for site, loc in rows:
        geometry, synthetic, note, drawn = None, False, None, None
        if site.boundary_published and site.boundary_geojson:
            try:
                geometry = json.loads(site.boundary_geojson)
            except ValueError:
                geometry = None
            drawn = site.boundary_area_ha
        if geometry is None and site.site_id in squares:
            sq = squares[site.site_id]
            geometry = json.loads(sq.geometry_geojson)
            synthetic, note, drawn = True, sq.placement_note, sq.area_ha
        if geometry is None:
            continue

        seedlings = planted.get(site.site_id, 0)
        target = targets.get(site.site_id, 0)
        value = {
            'sites': 1,
            'seedlings': seedlings,
            'target': target,
            'area': round(float(site.area_size_ha or 0), 2),
        }[metric]

        features.append({
            "type": "Feature",
            "geometry": geometry,
            "properties": {
                "site_id": site.site_id,
                "site_name": site.site_name,
                "municipality": loc.municipality,
                "barangay": loc.barangay,
                "synthetic": synthetic,
                "area_ha": site.area_size_ha,
                "drawn_ha": drawn,
                "placement_note": note,
                "seedlings": seedlings,
                "target": target,
                "value": value,
            },
        })

    labels = {
        "sites": "Reforestation sites",
        "seedlings": "Seedlings planted",
        "target": "Target seedlings",
        "area": "Area under contract (ha)",
    }

    return jsonify({
        "type": "FeatureCollection",
        "metric": metric,
        "label": labels[metric],
        "breaks": _quantile_breaks(
            [f["properties"]["value"] for f in features
             if f["properties"]["value"] > 0]),
        "note": SYNTHETIC_NOTE,
        "sites": len(features),
        "synthetic_sites": sum(1 for f in features if f["properties"]["synthetic"]),
        "sites_without_shape": len(rows) - len(features),
        "features": features,
    })


def _quantile_breaks(values, bands=5):
    """
    Four thresholds splitting the data into five bands of roughly equal
    membership.

    Quantiles rather than equal intervals: one barangay with 80,000
    seedlings would otherwise dominate the scale and flatten everything
    else into the bottom band.

    Duplicate thresholds are removed. With few distinct values you get
    fewer bands, which is honest - inventing thresholds the data cannot
    support would mislead the legend.
    """
    if not values:
        return []

    s = sorted(values)
    n = len(s)

    cuts = []
    for i in range(1, bands):
        idx = int(round(i * n / bands)) - 1
        idx = max(0, min(n - 1, idx))
        cuts.append(s[idx])

    seen = []
    for c in cuts:
        if c not in seen:
            seen.append(c)

    return seen


""" 
REQUEST REFORESTATION SITE - routes

TWO BLOCKS. They go in different files.
Read the headers carefully.
"""


@dashboard_bp.route('/requests', methods=['GET', 'POST'])
@login_required
def requests_page():
    """
    Where a user submits a reforestation site request and sees their own.

    Any logged-in user may submit. Admins and field officers review them
    on a separate page.
    """
    user_id = session.get('user_id')

    if request.method == 'POST':
        # Checked first, on the server. The form's page hides the button,
        # but a direct POST must fail too. Nothing is saved on refusal.
        member = db.session.get(User, user_id)
        block = request_block(member)
        if block:
            flash(block[1], "danger")
            return redirect(url_for('dashboard.requests_page'))

        municipality = (request.form.get('municipality') or '').strip()
        barangay = (request.form.get('barangay') or '').strip()
        request_type = (request.form.get('request_type') or '').strip()
        description = tidy_description(request.form.get('description'))
        area_raw = (request.form.get('proposed_area_ha') or '').strip()
        contact = (request.form.get('contact_number') or '').strip()
        contact_name = (request.form.get('contact_name') or '').strip()
        contact_email = (request.form.get('contact_email') or '').strip()

        # --- validate before touching the database ---
        # Contact name, number and email are all required.
        if not contact_name or len(contact_name) > 120:
            flash("Enter the contact person's name.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        # Spaces and dashes are allowed while typing; 7 to 15 digits,
        # with an optional leading +, e.g. 09171234567 or +639171234567.
        contact = re.sub(r'[\s\-]', '', contact)
        if not re.fullmatch(r'\+?\d{7,15}', contact):
            flash("Enter a valid contact number, e.g. 09171234567.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        if (len(contact_email) > 120 or
                not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', contact_email)):
            flash("Enter a valid email address, e.g. name@gmail.com.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        if not municipality or not barangay:
            flash("Choose a municipality and barangay.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        if request_type not in REQUEST_TYPES:
            flash("Choose a request type.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        area = None
        if area_raw:
            try:
                area = float(area_raw)
            except ValueError:
                flash("Proposed area must be a number.", "danger")
                return redirect(url_for('dashboard.requests_page'))

            if area <= 0:
                flash("Proposed area must be greater than zero.", "danger")
                return redirect(url_for('dashboard.requests_page'))

        location = (
            Location.query
            .filter(Location.municipality == municipality)
            .filter(Location.barangay == barangay)
            .first()
        )

        if location is None:
            flash("That barangay was not found.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        # --- files: count and size, before anything is saved ---
        problem = upload_problem(
            request.files.getlist('attachments'),
            max_files=current_app.config['MAX_REQUEST_FILES'])
        if problem:
            flash(problem, "danger")
            return redirect(url_for('dashboard.requests_page'))

        # At least one document the CENRO can open is required. Checked by
        # type too, because a file of another type would not be attached.
        if not any(is_request_document(f)
                   for f in request.files.getlist('attachments')):
            flash("Attach your Indicative Management Plan or another "
                  "supporting document, as an image or PDF.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        # --- adoption: the existing site being taken on ---
        adopted_site = None
        if request_type == ADOPTION_REQUEST_TYPE:
            site_raw = (request.form.get('adopted_site_id') or '').strip()
            adopted_site = (db.session.get(Site, int(site_raw))
                            if site_raw.isdigit() else None)
            if (adopted_site is None or not can_see_site(adopted_site)
                    or adopted_site.location_id != location.location_id):
                flash(f"Choose the site to adopt from the sites in "
                      f"{barangay}, {municipality}.", "danger")
                return redirect(url_for('dashboard.requests_page'))
            # The site's recorded area stands in when none was typed.
            if area is None:
                area = adopted_site.area_size_ha

        # --- map: pin and drawn area ---
        try:
            pin = parse_pin(request.form.get('latitude'),
                            request.form.get('longitude'))
            boundary, boundary_area = parse_boundary(
                request.form.get('boundary_geojson'))
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for('dashboard.requests_page'))

        # A pin and a plot must describe the same place: the pin goes
        # inside the plot. Checked on the map too (request-mode.js).
        if pin is not None and boundary and not point_in_geojson(
                pin[1], pin[0], json.loads(boundary)):
            flash("The pin is outside the plot you drew. Change it on the "
                  "map: move the pin inside the plot, or redraw the plot "
                  "around the pin.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        # An area with no pin still marks the site: its centre stands in.
        if pin is None and boundary:
            pin = boundary_centre(boundary)

        if pin is None and request_type in SITE_REQUEST_TYPES:
            flash(f"Mark the site on the map for a {request_type} request. "
                  "Click the map once to drop a pin.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        map_warnings = []
        if pin is not None:
            geometry = _load_barangay_geometry(municipality, barangay)
            # No outline on file means nothing to check against, which is
            # not the requester's fault, so the pin is accepted as sent.
            if geometry is not None:
                if not point_in_geojson(pin[1], pin[0], geometry):
                    flash(f"The pin is outside {barangay}, {municipality}. "
                          "Move it inside the outlined barangay, or choose "
                          "the barangay it is in.", "danger")
                    return redirect(url_for('dashboard.requests_page'))
                if boundary:
                    outside = points_outside(boundary_points(boundary),
                                             geometry)
                    if outside:
                        map_warnings.append(
                            f"{outside} corner(s) of the drawn area fall "
                            f"outside the {barangay} outline. Barangay "
                            "outlines are approximate, so the request was "
                            "still submitted.")

        # A drawn area is measured, so it replaces a typed estimate.
        if boundary_area is not None:
            area = round(boundary_area, 2)

        # --- about the land ---
        land_ownership = (request.form.get('land_ownership') or '').strip() or None
        land_cover = (request.form.get('land_cover') or '').strip() or None
        if land_ownership and land_ownership not in LAND_OWNERSHIP_CHOICES:
            flash("Choose a land ownership option from the list.", "danger")
            return redirect(url_for('dashboard.requests_page'))
        if land_cover and land_cover not in LAND_COVER_CHOICES:
            flash("Choose a land cover option from the list.", "danger")
            return redirect(url_for('dashboard.requests_page'))

        # --- seedlings needed ---
        # Seedlings = area / spacing. Each planting type has a fixed
        # spacing; Custom takes the two spacings the requester typed.
        row_m = plant_m = None
        planting_type = (request.form.get('planting_type') or '').strip()
        if planting_type == 'custom':
            try:
                row_m, plant_m = parse_spacing(
                    request.form.get('spacing_row_m'),
                    request.form.get('spacing_plant_m'))
            except ValueError as exc:
                flash(str(exc), "danger")
                return redirect(url_for('dashboard.requests_page'))
        elif planting_type:
            if planting_type not in PLANTING_TYPES:
                flash("Choose a planting type from the list.", "danger")
                return redirect(url_for('dashboard.requests_page'))
            row_m = PLANTING_TYPES[planting_type]['row_m']
            plant_m = PLANTING_TYPES[planting_type]['plant_m']

        density = density_from_spacing(row_m, plant_m) if row_m else None
        estimated_seedlings = estimate_seedlings(area, row_m, plant_m)

        new_request = Request(
            user_id=user_id,
            location_id=location.location_id,
            request_type=request_type,
            description=description,
            proposed_area_ha=area,
            contact_number=contact,
            contact_name=contact_name,
            contact_email=contact_email.lower(),
            latitude=pin[0] if pin else None,
            longitude=pin[1] if pin else None,
            boundary_geojson=boundary,
            boundary_area_ha=boundary_area,
            land_ownership=land_ownership,
            land_cover=land_cover,
            planting_density_per_ha=density,
            estimated_seedlings=estimated_seedlings,
            adopted_site_id=adopted_site.site_id if adopted_site else None,
            # From the account's membership only. Any organization_id in
            # the posted form is ignored.
            organization_id=member.organization_id,
            status=initial_status(member),
        )
        db.session.add(new_request)
        db.session.flush()          # assigns request_id before commit
                # --- attachments ---
        saved = 0
        rejected = []

        for i, f in enumerate(request.files.getlist('attachments'), start=1):
            if not f or not f.filename:
                continue

            result = save_request_file(
                f, current_app.static_folder, new_request.request_id, i
            )

            if result is None:
                rejected.append(f.filename)
                continue

            rel, digest, mime = result
            db.session.add(RequestAttachment(
                request_id=new_request.request_id,
                file_url=rel,
                original_name=f.filename[:255],
                file_hash=digest,
                mime_type=mime,
            ))
            saved += 1

        what = (f"Adoption of {adopted_site.site_name}" if adopted_site
                else request_type)

        # Who hears about it depends on where it starts. A request that
        # starts with the organization goes to its leaders. The CENRO hears
        # about it when it starts at the CENRO, or when the organization
        # has no active leader to act on it.
        org = (db.session.get(Organization, member.organization_id)
               if member.organization_id else None)
        if new_request.status == SUBMITTED or not org_has_active_leader(org):
            notify_cenro(
                new_request,
                request_notice(new_request, session.get('username')) + ".")
        if new_request.status == ORG_PENDING:
            notify_org_leaders(
                org,
                request_notice(new_request, session.get('username')) + ".",
                request_id=new_request.request_id)
        elif org is not None:
            # a leader's request goes straight to the CENRO; the other
            # leaders still hear about it
            from app.services.notify import active_leader_ids, notify
            notify(active_leader_ids(org.organization_id),
                   request_notice(new_request, session.get('username'))
                   + ". Sent by a leader straight to the CENRO.",
                   'Request Update', actor_id=member.user_id,
                   request_id=new_request.request_id)

        log_action('submit_request', 'request', new_request.request_id,
                f"{what} for {barangay}, {municipality}")
            
        db.session.commit()

        flash(
            (f"Request sent to your organization for {barangay}, "
             f"{municipality}. Its leader reviews it first.")
            if new_request.status == ORG_PENDING else
            (f"Request submitted for {barangay}, {municipality}. "
             "You will be notified when it is reviewed."),
            "success",
        )
        for warning in map_warnings:
            flash(warning, "warning")
        if saved:
            flash(f"{saved} document(s) attached.", "info")
        if rejected:
            flash(
                "Not attached (images and PDF only): "
                + ", ".join(rejected),
                "warning",
            )
        return redirect(url_for('dashboard.requests_page'))

    # --- GET ---
    municipalities = _request_municipalities()

    # Pending is the default: what a requester usually wants to know is
    # what is still waiting. Approved, Rejected and All are one click away.
    status_filter = request.args.get('status', 'Pending')

    # Two tabs for an active member of an organization: their own requests,
    # and every request of the organization (read-only for members; leaders
    # act on the request page). Forwarded requests stay here through every
    # later status, because they keep the organization's id.
    me = db.session.get(User, user_id)
    in_org = bool(me and me.organization_id and me.org_status == 'active')
    tab = 'org' if (request.args.get('tab') == 'org' and in_org) else 'mine'
    is_leader = in_org and me.org_role == 'leader'

    def base():
        """The rows of the open tab. Used for the table and every count,
        so the filter counts can never disagree with the rows."""
        if tab == 'org':
            return Request.query.filter(
                Request.organization_id == me.organization_id)
        return Request.query.filter_by(user_id=user_id)

    query = base()
    if status_filter == 'Pending':
        query = query.filter(Request.status.in_(PENDING_REQUEST_STATUSES))
    elif status_filter in ('Approved', 'Rejected', 'Cancelled'):
        query = query.filter(Request.status == status_filter)
    else:
        status_filter = 'all'

    my_requests = query.order_by(Request.date_submitted.desc()).all()

    counts = {
        'Pending': base().filter(
            Request.status.in_(PENDING_REQUEST_STATUSES)).count(),
        'Approved': base().filter(Request.status == 'Approved').count(),
        'Rejected': base().filter(Request.status == 'Rejected').count(),
        'Cancelled': base().filter(Request.status == 'Cancelled').count(),
    }

    member_block = request_block(db.session.get(User, user_id))
    return render_template(
        'Requests.html',
        active_page='requests',
        # Contact prefill from the profile; empty stays empty (never the
        # username as a name).
        me=db.session.get(User, session.get('user_id')),
        request_places=_request_places(),
        request_block=member_block,
        municipalities=municipalities,
        my_requests=my_requests,
        tab=tab,
        in_org=in_org,
        is_org_leader=is_leader,
        left_organization_of=left_organization_of,
        counts=counts,
        total_count=base().count(),
        status_filter=status_filter,
        pending_statuses=PENDING_REQUEST_STATUSES,
        planting_types=PLANTING_TYPES,
        land_ownership_choices=LAND_OWNERSHIP_CHOICES,
        land_cover_choices=LAND_COVER_CHOICES,
        site_request_types=SITE_REQUEST_TYPES,
        request_types=REQUEST_TYPES,
        adoption_type=ADOPTION_REQUEST_TYPE,
        description_template=DESCRIPTION_TEMPLATE,
    )


def left_organization_of(user, req):
    """True when the request belongs to an organization the user is not in."""
    return bool(req.organization_id
                and (user is None
                     or user.organization_id != req.organization_id))


@dashboard_bp.route('/requests/<int:request_id>/cancel', methods=['POST'])
@login_required
def cancel_request(request_id):
    """
    Let a requester withdraw their own request before it is decided.

    Only the person who submitted it may cancel, and only while it is
    still pending (Submitted or Under Review). Once a CENRO has approved
    or rejected it, the decision is a record and stays.

    The request and its attachment rows are deleted (attachments
    cascade), the uploaded files are removed from disk, the admins who
    were told about the request are told it was withdrawn, and the audit
    log keeps a line saying it happened.
    """
    user_id = session.get('user_id')
    back = url_for('dashboard.requests_page',
                   status=request.form.get('status') or 'Pending')

    req = db.session.get(Request, request_id)
    if req is None:
        flash("That request no longer exists; it may have been cancelled. "
              "Your requests are listed below.", "warning")
        return redirect(back)

    if req.user_id != user_id:
        flash("You can only cancel requests you sent. Ask the person who "
              "sent it to cancel it.", "danger")
        return redirect(back)

    # It belongs to the organization it was sent from. Someone who has
    # left can read it; the organization's leader can withdraw it.
    if left_organization_of(db.session.get(User, user_id), req):
        flash("You left the organization this request belongs to, so you "
              "can only read it.", "danger")
        return redirect(back)

    if req.status not in PENDING_REQUEST_STATUSES:
        flash(
            f"This request was already {req.status.lower()} and can no "
            "longer be cancelled. Send a new request if you need to.",
            "warning",
        )
        return redirect(back)

    # A site points at this request, and an officer may be on the way.
    if req.created_site is not None:
        flash("A field visit is already arranged for this request, so it can "
              "no longer be cancelled here. Please contact your CENRO.",
              "warning")
        return redirect(back)

    where = (
        f"{req.location.barangay}, {req.location.municipality}"
        if req.location else "an unknown location"
    )
    label = f"{req.request_type} for {where}"
    files = [a.file_url for a in req.attachments]

    # the same admins submit_request notified: the reviewing CENRO
    municipality = req.location.municipality if req.location else None
    # Only a request the CENRO already holds tells the CENRO it was withdrawn.
    cenro_holds = req.status in CENRO_ACTIONABLE
    for admin in (reviewing_admins(cenro_for_municipality(municipality))
                  if cenro_holds else []):
        db.session.add(Notification(
            user_id=admin.user_id,
            notification_type='Request Update',
            message=f"{session.get('username')} cancelled their request: {label}.",
            is_read=False,
        ))

    log_action('cancel_request', 'request', req.request_id, label)
    db.session.delete(req)
    db.session.commit()

    # Files go only after the commit, so a failed delete never leaves a
    # request pointing at documents that are already gone. Paths are kept
    # inside the static folder.
    static_root = os.path.abspath(current_app.static_folder)
    for rel in files:
        path = os.path.abspath(os.path.join(static_root, rel))
        if not path.startswith(static_root + os.sep):
            continue
        try:
            os.remove(path)
        except OSError:
            pass

    flash(f"Request cancelled: {label}.", "success")
    return redirect(back)


@dashboard_bp.route('/requests/<int:request_id>/resubmit', methods=['POST'])
@login_required
def resubmit_request(request_id):
    """
    A returned request goes back to the organization with the documents the
    leader asked for. Only documents are added; the request itself stays as
    the member sent it.
    """
    back = url_for('dashboard.requests_page', status='Pending')
    member = db.session.get(User, session.get('user_id'))
    req = db.session.get(Request, request_id)
    if req is None:
        flash("That request no longer exists; it may have been cancelled. "
              "Your requests are listed below.", "warning")
        return redirect(back)

    problem = resubmit_problem(req, member)
    if problem:
        flash(problem, "danger")
        return redirect(back)

    files = [f for f in request.files.getlist('attachments')
             if f and f.filename]
    problem = upload_problem(
        files, max_files=current_app.config['MAX_REQUEST_FILES'])
    if problem:
        flash(problem, "danger")
        return redirect(back)
    if not any(is_request_document(f) for f in files):
        flash("Attach the document the leader asked for, as an image or PDF.",
              "danger")
        return redirect(back)

    saved = 0
    rejected = []
    first = len(req.attachments) + 1
    for offset, f in enumerate(files):
        result = save_request_file(
            f, current_app.static_folder, req.request_id, first + offset)
        if result is None:
            rejected.append(f.filename)
            continue
        rel, digest, mime = result
        db.session.add(RequestAttachment(
            request_id=req.request_id,
            file_url=rel,
            original_name=f.filename[:255],
            file_hash=digest,
            mime_type=mime,
        ))
        saved += 1

    if not saved:
        flash("Not attached (images and PDF only): " + ", ".join(rejected),
              "warning")
        return redirect(back)

    apply_resubmit(req)
    org = (db.session.get(Organization, req.organization_id)
           if req.organization_id else None)
    where = (f"{req.location.barangay}, {req.location.municipality}"
             if req.location else "an unknown location")
    notify_org_leaders(
        org,
        request_notice(req, member.username)
        + f". Sent back with {saved} document(s).",
        request_id=req.request_id)
    log_action('resubmit_request', 'request', req.request_id,
               f"Resubmitted to "
               f"{org.organization_name if org else 'the organization'} "
               f"with {saved} document(s)")
    db.session.commit()

    flash("Sent back to your organization's leader.", "success")
    if rejected:
        flash("Not attached (images and PDF only): " + ", ".join(rejected),
              "warning")
    return redirect(back)


def can_open_document(user, req):
    """Who may open a request's documents: whoever may see the request
    (the requester, the organization's members and leaders, the covering
    CENRO, the province), plus a field officer of the covering CENRO, who
    reads them on the site visit pages."""
    if can_see_request(user, req):
        return True
    municipality = req.location.municipality if req.location else None
    return (user is not None and user.role == 'field_officer'
            and user.cenro is not None
            and cenro_for_municipality(municipality) == user.cenro)


@dashboard_bp.route('/requests/documents/<int:attachment_id>')
@login_required
def request_document(attachment_id):
    """
    A request's document, served only to those who may see the request.
    The files stay under static/uploads/requests/, but the public static
    path to them is closed (app/__init__.py), so this is the only way in.
    ?download=1 asks for a download instead of a view.
    """
    att = db.session.get(RequestAttachment, attachment_id)
    if att is None:
        abort(404)
    user = db.session.get(User, session.get('user_id'))
    if not can_open_document(user, att.request):
        abort(403)
    return send_private_document(att)


def _request_back_link(user):
    """Where "Back" on the request page goes: the page the user came from,
    named by ?from= (a fixed list, never a free URL)."""
    staff = user is not None and user.role in ('admin', 'superadmin')
    places = {
        'org': (url_for('organization.members_page'), 'My Organization'),
        'dashboard': (url_for('dashboard.index'), 'Dashboard'),
        'notifications': (url_for('dashboard.notifications_page'), 'Notifications'),
        'org-requests': (url_for('dashboard.requests_page', tab='org'),
                         'Organization requests'),
    }
    default = ((url_for('admin.review_requests'), 'All requests') if staff
               else (url_for('organization.no_org'), 'My Organization')
               if needs_organization(user)
               else (url_for('dashboard.requests_page'), 'My requests'))
    url, label = places.get(request.args.get('from'), default)
    return {'url': url, 'label': label}


@dashboard_bp.route('/requests/<int:request_id>')
@login_required
def request_detail(request_id):
    """Where one request is, step by step. Open to the submitter, to the
    organization's active leaders, and to the CENRO that covers it."""
    user = db.session.get(User, session.get('user_id'))
    req = db.session.get(Request, request_id)
    if req is None:
        abort(404)
    if not can_see_request(user, req):
        abort(403)
    return render_template(
        'Requestmember.html',
        active_page='requests',
        req=req,
        rv=request_view(req),
        timeline=build_timeline(req),
        staff=user.role in ('admin', 'superadmin'),
        show_contact=can_see_contact(user, req),
        back_link=_request_back_link(user),
        # an active leader of the request's organization: forward / return /
        # reject while it waits for them, withdraw while it waits for the CENRO
        is_org_leader=bool(req.organization_id
                           and user.organization_id == req.organization_id
                           and user.org_role == 'leader'
                           and user.org_status == 'active'),
    )


@dashboard_bp.route('/account/profile', methods=['POST'])
@login_required
def set_profile():
    """Optional full name and contact number, from My Account."""
    from app.utils.profile import FULL_NAME_MAX, normalize_ph_mobile
    user = db.session.get(User, session.get('user_id'))
    name = ' '.join((request.form.get('full_name') or '').split())
    number = normalize_ph_mobile(request.form.get('contact_number'))
    back = url_for('dashboard.my_account') + '#profile'
    if len(name) > FULL_NAME_MAX:
        flash(f"Keep the full name under {FULL_NAME_MAX} characters.", "danger")
        return redirect(back)
    if number is None:
        flash("Enter a mobile number like 09171234567, or leave it empty.",
              "danger")
        return redirect(back)
    user.full_name = name or None
    user.contact_number = number or None
    log_action('set_profile', 'users', user.user_id, "Profile details updated")
    db.session.commit()
    flash("Your details are saved.", "success")
    return redirect(back)


@dashboard_bp.route('/account/barangay', methods=['POST'])
@login_required
def set_barangay():
    """The barangay a person chose in My Account. It decides which species
    and sites the dashboard shows. The id is checked against the database."""
    user = db.session.get(User, session.get('user_id'))
    raw = (request.form.get('location_id') or '').strip()
    location = db.session.get(Location, int(raw)) if raw.isdigit() else None
    if location is None:
        flash("Choose a barangay from the list.", "danger")
        return redirect(url_for('dashboard.my_account') + '#barangay')
    user.location_id = location.location_id
    log_action('set_barangay', 'users', user.user_id,
               f"Barangay set to {location.barangay}, {location.municipality}")
    db.session.commit()
    flash("Your barangay is saved.", "success")
    return redirect(url_for('dashboard.my_account') + '#barangay')


@dashboard_bp.route('/api/barangays/<municipality>')
def api_barangays(municipality):
    if not can_see_municipality(municipality):
        return jsonify([])    
    """
    Barangay names for one municipality.

    Feeds the dependent dropdown on the request form, so choosing a
    municipality does not require a page reload.
    """
    rows = (
        Location.query
        .filter(Location.municipality == municipality)
        .filter(Location.elevation_m.isnot(None))
        .order_by(Location.barangay)
        .all()
    )
    return jsonify([r.barangay for r in rows])

"""
FIELD MONITORING - routes
 
TWO BLOCKS, DIFFERENT FILES. Read the headers.
 
BLOCK 1 -> app/routes/dashboard.py   (field officer submits)
BLOCK 2 -> app/routes/admin.py       (admin reviews)
"""
 
@dashboard_bp.route('/reports')
@field_officer_required
def reports_page():
    """
    The submission form for a new monitoring report.

    Submitting and reviewing are separate tasks, so they are separate
    pages: past reports live on my_reports_page. An officer coming back
    to check a review decision should not have to scroll past a blank
    form to reach it.
    """
    q = (
        db.session.query(Location.municipality)
        .join(Site, Site.location_id == Location.location_id)
    )
    q = without_archived(scope_sites(q))
    municipalities = [
        m[0] for m in q.distinct().order_by(Location.municipality).all()
    ]

    return render_template(
        'Reports.html',
        active_page='reports',
        municipalities=municipalities,
        # optional pre-selection, sent from the GIS map
        preset_municipality=request.args.get('municipality', ''),
        preset_barangay=request.args.get('barangay', ''),
        preset_site_id=request.args.get('site_id', ''),
    )


@dashboard_bp.route('/my-reports')
@field_officer_required
def my_reports_page():
    """
    Everything this officer has submitted, newest first.

    The status filter defaults to 'all', not 'Pending' as the admin
    review queue does. This is an archive rather than a work queue: the
    officer usually wants the whole record, and the Pending view is one
    click away when they want to know what is still outstanding.
    """
    user_id = session.get('user_id')
    status_filter = request.args.get('status', 'all')

    def base():
        """Scoped to the caller. Used for the table and every count, so
        the chips can never disagree with the rows."""
        return MonitoringReport.query.filter_by(user_id=user_id)

    query = base()
    if status_filter and status_filter != 'all':
        query = query.filter(
            MonitoringReport.approval_status == status_filter
        )

    my_reports = query.order_by(MonitoringReport.submitted_at.desc()).all()

    counts = {
        'Pending': base().filter(
            MonitoringReport.approval_status == 'Pending').count(),
        'Approved': base().filter(
            MonitoringReport.approval_status == 'Approved').count(),
        'Rejected': base().filter(
            MonitoringReport.approval_status == 'Rejected').count(),
    }

    return render_template(
        'Myreports.html',
        active_page='my_reports',
        my_reports=my_reports,
        counts=counts,
        total_count=base().count(),
        status_filter=status_filter,
    )


@dashboard_bp.route('/reports/<int:report_id>')
@field_officer_required
def my_report_detail(report_id):
    """
    Read-only view of one report the officer submitted themselves.

    The summary table on /reports gives a row per report; this is the
    rest of it - the plot counts, the photographs with their GPS flags,
    the captured boundary, and the reviewer's note. An officer whose
    report was rejected needs the note to know what to correct, and the
    photo flags to know which photograph caused it.

    Restricted to the officer's OWN reports. Admins reviewing someone
    else's work go through admin.review_report_detail instead, which is
    the same page plus the decision form; this route deliberately has no
    way to approve anything.
    """
    report = MonitoringReport.query.get_or_404(report_id)

    if report.user_id != session.get('user_id'):
        flash("You can only view reports you submitted.", "danger")
        return redirect(url_for('dashboard.my_reports_page'))

    plot_photos = [p for p in report.photos if p.photo_type == 'plot']
    boundary_photos = [p for p in report.photos if p.photo_type == 'boundary']

    return render_template(
        'Reportdetail.html',
        active_page='my_reports',
        report=report,
        plots=sorted(report.plots, key=lambda p: p.plot_number),
        plot_photos=plot_photos,
        boundary_photos=boundary_photos,
        can_review=False,
    )


@dashboard_bp.route('/api/sites-in-barangay')
def api_sites_in_barangay():
    """
    Sites within one barangay, with the figures the officer needs.
 
    Feeds the site dropdown. Returns everything at once so choosing a
    site fills the panel with no second request.
    """
    muni = request.args.get('municipality', '')
    brgy = request.args.get('barangay', '')
 
    if not muni or not brgy:
        return jsonify([])
    if not can_see_municipality(muni):
        return jsonify([])
 
    # Archived sites are left out: the map panel and the report form's
    # site list both read this.
    rows = without_archived(
        db.session.query(Site, Location)
        .join(Location, Site.location_id == Location.location_id)
        .filter(Location.municipality == muni)
        .filter(Location.barangay == brgy)
    ).all()
 
    out = []
    for site, loc in rows:
        # This API is open to guests, so the official-only rule applies.
        if not can_see_site(site):
            continue
        totals = db.session.query(
            func.sum(ReforestationRecord.target_quantity),
            func.sum(ReforestationRecord.actual_quantity_planted),
        ).filter(ReforestationRecord.site_id == site.site_id).first()
 
        out.append({
            "site_id": site.site_id,
            "site_name": site.site_name,
            "site_code": site.site_code,
            "area_size_ha": site.area_size_ha,
            "zone_type": site.zone_type,
            "year_contracted": site.year_contracted,
            "date_established": (
                site.date_established.strftime('%Y-%m-%d')
                if site.date_established else None
            ),
            "target_trees": int(totals[0] or 0),
            "actual_planted": int(totals[1] or 0),
            "has_boundary": bool(site.boundary_geojson),
            "boundary_area_ha": site.boundary_area_ha,
            # The requester's drawn area, only until a boundary is published.
            "proposed_area": proposed_area_for_site(site),
            "from_request": site.source_request_id is not None,
            "barangay": loc.barangay,
            "municipality": loc.municipality,
        })
 
    return jsonify(out)
 
 
@dashboard_bp.route('/api/preview-survival', methods=['POST'])
@field_officer_required
def api_preview_survival():
    """
    Live survival calculation while the officer types.
 
    Computes nothing that is not also computed on submit, so the number
    shown on screen is the number that gets stored.
    """
    data = request.get_json(silent=True) or {}
 
    counts = []
    for c in data.get('counts', []):
        try:
            counts.append(int(c))
        except (TypeError, ValueError):
            continue
 
    try:
        area = float(data.get('site_area_ha') or 0)
        planted = int(data.get('seedlings_planted') or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "reason": "Invalid numbers."})
 
    # the plot size follows from the site area (sampling_plan)
    return jsonify(compute_survival(counts, area, planted))
 
 
@dashboard_bp.route('/reports/submit', methods=['POST'])
@field_officer_required
def submit_report():
    """
    Create a monitoring report.
 
    ORDER OF WORK
    -------------
    1. validate the site and the plot counts
    2. compute the survival rate from the counts
    3. create the report so photos have a report_id to attach to
    4. save photos, read their EXIF, flag anything odd
    5. build the site boundary from corner photos
    6. notify the admins
 
    Photos are never rejected for bad GPS. Every check is recorded as a
    flag and shown to the reviewing admin, who decides.
    """
    user_id = session.get('user_id')
 
    # ---------- 1. site ----------
    try:
        site_id = int(request.form.get('site_id') or 0)
    except ValueError:
        site_id = 0
 
    site = Site.query.get(site_id)
    if site is None:
        flash("Choose a site before submitting.", "danger")
        return redirect(url_for('dashboard.reports_page'))
    # The form only offers the officer's own CENRO's sites; a hand-made
    # post for another CENRO's site is refused too.
    if current_cenro() and site.cenro != current_cenro():
        flash("That site is not in your jurisdiction.", "danger")
        return redirect(url_for('dashboard.reports_page'))
    if site.site_status == 'Not Suitable':
        flash("That site is archived: a site visit found it not suitable "
              "for planting.", "warning")
        return redirect(url_for('dashboard.reports_page'))
 
    record = (
        ReforestationRecord.query
        .filter_by(site_id=site.site_id)
        .order_by(ReforestationRecord.date_planted.desc().nullslast())
        .first()
    )
    if record is None:
        flash(
            "This site has no planting record, so a survival rate cannot "
            "be calculated against it.",
            "danger",
        )
        return redirect(url_for('dashboard.reports_page'))
 
    # ---------- monitoring date ----------
    raw_date = (request.form.get('monitoring_date') or '').strip()
    try:
        monitoring_date = datetime.strptime(raw_date, '%Y-%m-%d').date()
    except ValueError:
        flash("Enter a valid monitoring date.", "danger")
        return redirect(url_for('dashboard.reports_page'))
 
    if monitoring_date > datetime.now(ZoneInfo("Asia/Manila")).date():
        flash("The monitoring date cannot be in the future.", "danger")
        return redirect(url_for('dashboard.reports_page'))
 
    # ---------- 2. plots ----------
    # No plot size from the form: the site's area decides it
    # (sampling_plan in app/services/monitoring.py).
    raw_counts = request.form.getlist('plot_count')
    raw_notes = request.form.getlist('plot_note')
 
    counts = []
    for c in raw_counts:
        c = (c or '').strip()
        if c == '':
            continue
        try:
            n = int(c)
        except ValueError:
            flash(f"'{c}' is not a whole number of seedlings.", "danger")
            return redirect(url_for('dashboard.reports_page'))
        if n < 0:
            flash("Seedling counts cannot be negative.", "danger")
            return redirect(url_for('dashboard.reports_page'))
        counts.append(n)
 
    if not counts:
        flash("Enter at least one count.", "danger")
        return redirect(url_for('dashboard.reports_page'))
 
    calc = compute_survival(
        counts, site.area_size_ha, record.actual_quantity_planted
    )
 
    if not calc['ok']:
        flash(calc['reason'], "danger")
        return redirect(url_for('dashboard.reports_page'))
 
    # Photo sizes, before the report exists, so a too-big photo is not
    # silently left out of the evidence.
    problem = upload_problem(request.files.getlist('plot_photos')
                             + request.files.getlist('boundary_photos'))
    if problem:
        flash(problem, "danger")
        return redirect(url_for('dashboard.reports_page'))

    # Photos with no GPS location, or taken outside the barangay (beyond
    # 30 m), are refused with the same messages the form shows
    # (static/js/border-check.js).
    blocked = border_problems(
        [("Photo", request.files.getlist('plot_photos')),
         ("Corner", request.files.getlist('boundary_photos'))],
        (_load_barangay_geometry(site.location.municipality,
                                 site.location.barangay)
         if site.location else None),
        site.location.barangay if site.location else "the barangay")
    if blocked:
        for msg in blocked:
            flash(msg, "danger")
        return redirect(url_for('dashboard.reports_page'))

    # ---------- 3. create the report ----------
    report = MonitoringReport(
        record_id=record.record_id,
        site_id=site.site_id,
        user_id=user_id,
        monitoring_date=monitoring_date,
        # None when the site has no planted figure (see the model)
        survival_rate=calc['survival_rate'],
        plots_recorded=calc['plots_recorded'],
        # None for a whole-site count: there are no plots
        plot_size_sqm=calc['plot_size_sqm'],
        total_counted=calc['total_counted'],
        mean_per_plot=calc['mean_per_plot'],
        stdev_per_plot=calc['stdev_per_plot'],
        density_per_ha=calc['density_per_ha'],
        estimated_survivors=calc['estimated_survivors'],
        sampling_intensity=calc['sampling_intensity'],
        remarks=(request.form.get('remarks') or '').strip() or None,
        approval_status='Pending',
    )
    db.session.add(report)
    db.session.flush()          # assigns report_id for the photos
 
    for i, n in enumerate(counts, start=1):
        note = raw_notes[i - 1].strip() if i - 1 < len(raw_notes) else ''
        db.session.add(MonitoringPlot(
            report_id=report.report_id,
            plot_number=i,
            seedlings_alive=n,
            plot_notes=note or None,
        ))
 
    # ---------- 4. photos ----------
    static_folder = current_app.static_folder
 
    # barangay outline, used to sanity-check where photos were taken
    barangay_geom = _load_barangay_geometry(
        site.location.municipality, site.location.barangay
    ) if site.location else None
 
    seen_hashes = set()
    photo_index = 0
 
    def handle_photos(files, photo_type):
        nonlocal photo_index
        saved = []
 
        for f in files:
            if not f or not f.filename:
                continue
 
            photo_index += 1
            # the same checks a site visit runs (services/monitoring.py)
            meta, flags, inside, distance = inspect_photo(
                f, monitoring_date, barangay_geom, site.location, seen_hashes)

            path = save_photo(f, static_folder, report.report_id, photo_index)
 
            photo = MonitoringPhoto(
                report_id=report.report_id,
                photo_url=path,
                file_hash=meta['file_hash'],
                photo_type=photo_type,
                latitude=meta['latitude'],
                longitude=meta['longitude'],
                date_time_taken=meta['date_time_taken'],
                inside_boundary=inside,
                distance_from_centroid_m=distance,
                flags=','.join(flags) if flags else None,
            )
            db.session.add(photo)
            saved.append((photo, meta))
 
        return saved
 
    handle_photos(request.files.getlist('plot_photos'), 'plot')
    corner_photos = handle_photos(
        request.files.getlist('boundary_photos'), 'boundary'
    )
 
    # ---------- 5. boundary ----------
    corner_points = [
        (m['longitude'], m['latitude'])
        for _, m in corner_photos
        if m['latitude'] is not None
    ]
 
    boundary_msg = None
 
    if corner_points:
        b = build_boundary(corner_points, site.area_size_ha)
 
        if b['ok']:
            report.boundary_geojson = b['geojson']
            report.captured_area_ha = b['area_ha']
            report.area_difference_pct = b['difference_pct']
 
            # only replace the stored site boundary if there is none yet.
            # An admin approving a later report can update it deliberately.
            if not site.boundary_geojson:
                site.boundary_geojson = b['geojson']
                site.boundary_area_ha = b['area_ha']
                site.boundary_captured_at = manila_now()
                boundary_msg = (
                    f"Site boundary captured: {b['area_ha']} ha "
                    f"from {b['points_used']} corners."
                )
            else:
                boundary_msg = (
                    f"Boundary recorded on this report "
                    f"({b['area_ha']} ha). The site already has a stored "
                    f"boundary, which an admin can update on review."
                )
        else:
            boundary_msg = b['reason']
 
    # ---------- 6. notify admins ----------
    where = (
        f"{site.location.barangay}, {site.location.municipality}"
        if site.location else site.site_name
    )
 
    # Only the CENRO that reviews this site. Review Reports scopes on
    # Site.cenro, so the notice uses the same column.
    for admin in reviewing_admins(site.cenro):
        db.session.add(Notification(
            user_id=admin.user_id,
            notification_type='Report',
            message=(
                f"{session.get('username')} submitted a monitoring report "
                f"for {where}. Survival {survival_text(report.survival_rate)}."
            ),
            report_id=report.report_id,
            is_read=False,
        ))

    log_action('submit_report', 'monitoring_report', report.report_id,
               f"Submitted for {site.site_name}: "
               f"{calc['plots_recorded']} plots, "
               f"survival {survival_text(report.survival_rate)}")
    db.session.commit()

    msg = (
        f"Report submitted. Survival {survival_text(report.survival_rate)} "
        f"from {calc['plots_recorded']} plots. Awaiting review."
    )
    flash(msg, "success")
 
    if boundary_msg:
        flash(boundary_msg, "info")
 
    for w in calc['warnings']:
        flash(w, "warning")

    # On success the officer lands on their own list, where the new
    # report is the top row with its Pending status visible. Validation
    # failures above stay on the form so the entry can be corrected.
    return redirect(url_for('dashboard.my_reports_page'))
 
 
def _barangay_files(cenro):
    """A CENRO's barangay outline files that exist, relative to static/."""
    return [
        name for name in barangay_geojson_names(cenro)
        if os.path.exists(os.path.join(current_app.static_folder, name))
    ]


# Parsed barangay files by path, each kept until the file changes on
# disk. An import looks up one outline per row, and re-reading several
# files for every row made a large import slow. Callers must not change
# the geometries they get back: they are shared.
_BARANGAY_FILE_CACHE = {}


def _read_barangay_file(path):
    mtime = os.path.getmtime(path)
    cached = _BARANGAY_FILE_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    with open(path, encoding='utf-8') as fh:
        data = json.load(fh)
    _BARANGAY_FILE_CACHE[path] = (mtime, data)
    return data


def _load_barangay_geometry(municipality, barangay):
    """
    Pull one barangay's polygon out of its CENRO's barangay files.

    Names are normalised on both sides because the geojson writes towns
    without spaces while the database does not.
    """
    # The town decides the CENRO, and so the files (CENRO_GEOJSON). A
    # town no CENRO lists has no outline to check against.
    cenro = cenro_for_municipality(municipality)
    files = _barangay_files(cenro)
    # A missing or broken file skips every check that uses the outline
    # (request pins, photo locations, publishing), so say so in the log.
    if not files:
        current_app.logger.warning(
            "No barangay outlines for %s (CENRO %s)", municipality, cenro)
        return None

    def squash(s):
        return re.sub(r'[\s.\-]', '', str(s or '')).lower()

    # The town goes through normalize_municipality() so the aliases apply
    # too: barangay.geojson spells Pozorrubio "Pozzorubio", and a plain
    # squash never matched any of its 34 barangays.
    target = (normalize_municipality(municipality), squash(barangay))

    for name in files:
        path = os.path.join(current_app.static_folder, name)
        try:
            data = _read_barangay_file(path)
        except Exception:
            current_app.logger.warning(
                "Barangay outlines could not be read from %s", path,
                exc_info=True,
            )
            continue

        for feat in data.get('features', []):
            p = feat.get('properties', {})
            if (normalize_municipality(p.get('NAME_2')),
                    squash(p.get('NAME_3'))) == target:
                return feat.get('geometry')

    return None

 
@dashboard_bp.route('/api/dashboard-analytics')
@login_required
def api_dashboard_analytics():
    """
    Every figure the dashboard charts need.
 
    Most of the time goes on the suitability scoring in section 3, which
    scores every barangay once. If that becomes a problem, store the
    section 3 results - the underlying data changes only when species or
    barangay characteristics are reseeded.
    """
    # ------------------------------------------------------------------
    # Admin figures only. Everyone else is refused here, not just hidden.
    if session.get('role') not in ('admin', 'superadmin'):
        abort(403)
    # base pull: every site with its location and planting figures
    # ------------------------------------------------------------------
    q = (
        db.session.query(Site, Location)
        .join(Location, Site.location_id == Location.location_id)
    )
    # official figures: no site still under review or closed
    rows = official_sites(scope_sites(q)).all()

    if not rows:
        return jsonify({
            "scope": scope_label(),
            "empty": True,
            "headline": {
                "sites": 0, "area_ha": 0, "target": 0, "actual": 0,
                "achievement": None,
                "barangays_covered": 0,
                "barangays_total": scope_locations(Location.query).count(),
                "coverage_pct": 0,
                "total_cost": 0, "cost_sites": 0, "avg_cost_per_ha": None,
            },
            "by_year": [], "by_municipality": [], "by_zone": [],
            "plant_next": _plant_next([]),
            "unplanted_top": [], "species_rank": [], "barangays_scored": 0,
        })
 
    targets = dict(
        db.session.query(
            ReforestationRecord.site_id,
            func.sum(ReforestationRecord.target_quantity),
        ).group_by(ReforestationRecord.site_id).all()
    )
 
    actuals = dict(
        db.session.query(
            ReforestationRecord.site_id,
            func.sum(ReforestationRecord.actual_quantity_planted),
        ).group_by(ReforestationRecord.site_id).all()
    )
 
    survivals = dict(
        db.session.query(
            ReforestationRecord.site_id,
            func.avg(ReforestationRecord.survival_rate),
        ).filter(ReforestationRecord.survival_rate.isnot(None))
        .group_by(ReforestationRecord.site_id).all()
    )
 
    # ------------------------------------------------------------------
    # SECTION 1 - WHAT HAS BEEN DONE
    # ------------------------------------------------------------------
    total_sites = len(rows)
    total_area = 0.0
    total_target = 0
    total_actual = 0
    total_cost = 0.0
    cost_sites = 0
 
    by_year = {}
    by_muni = {}
    by_zone = {}
    barangays_with_sites = set()
 
    for site, loc in rows:
        area = float(site.area_size_ha or 0)
        tgt = int(targets.get(site.site_id) or 0)
        act = int(actuals.get(site.site_id) or 0)
 
        total_area += area
        total_target += tgt
        total_actual += act
        barangays_with_sites.add((loc.municipality, loc.barangay))
 
        if site.project_cost_3yr:
            total_cost += float(site.project_cost_3yr)
            cost_sites += 1
 
        # --- by year ---
        yr = site.year_contracted
        if yr:
            y = by_year.setdefault(int(yr), {"sites": 0, "area": 0.0,
                                             "target": 0, "actual": 0})
            y["sites"] += 1
            y["area"] += area
            y["target"] += tgt
            y["actual"] += act
 
        # --- by municipality ---
        m = by_muni.setdefault(loc.municipality, {
            "sites": 0, "area": 0.0, "target": 0, "actual": 0,
            "survival_sum": 0.0, "survival_n": 0, "cost": 0.0,
            "cost_area": 0.0,
        })
        m["sites"] += 1
        m["area"] += area
        m["target"] += tgt
        m["actual"] += act
 
        sv = survivals.get(site.site_id)
        if sv is not None:
            m["survival_sum"] += float(sv)
            m["survival_n"] += 1
 
        if site.project_cost_3yr and area > 0:
            m["cost"] += float(site.project_cost_3yr)
            m["cost_area"] += area
 
        # --- by zone ---
        z = site.zone_type or "Unspecified"
        by_zone[z] = by_zone.get(z, 0) + 1
 
    total_barangays = scope_locations(Location.query).count()
 
    # ------------------------------------------------------------------
    # SECTION 2 - HOW WELL WAS IT DONE
    # ------------------------------------------------------------------
    #
    # Achievement rate normalises away contract size. A small barangay
    # delivering 100% outranks a large one delivering 62%, which a raw
    # volume chart would hide.
 
    muni_rows = []
    for name, m in by_muni.items():
        achievement = (m["actual"] / m["target"] * 100) if m["target"] else None
        survival = (m["survival_sum"] / m["survival_n"]) if m["survival_n"] else None
        cost_per_ha = (m["cost"] / m["cost_area"]) if m["cost_area"] else None
 
        muni_rows.append({
            "municipality": name,
            "sites": m["sites"],
            "area": round(m["area"], 2),
            "target": m["target"],
            "actual": m["actual"],
            "achievement": round(achievement, 1) if achievement is not None else None,
            "survival": round(survival, 1) if survival is not None else None,
            "cost_per_ha": round(cost_per_ha, 0) if cost_per_ha else None,
        })
 
    # ------------------------------------------------------------------
    # SECTION 3 - WHAT SHOULD BE DONE NEXT
    # ------------------------------------------------------------------
    #
    # Suitability is summarised as the mean of a barangay's top 5
    # similarity scores. A single top score would be dominated by
    # whichever species happens to be a generalist; the top 5 describes
    # how well the site suits the reference set as a whole.
 
    q_loc = Location.query.filter(Location.elevation_m.isnot(None))
    all_locations = scope_locations(q_loc).all()
 
    # A simulated site is not a site here: its barangay still needs one.
    planted_by_brgy = {}
    for site, loc in rows:
        if site.is_simulated:
            continue
        key = (loc.municipality, loc.barangay)
        planted_by_brgy[key] = planted_by_brgy.get(key, 0) + int(
            actuals.get(site.site_id) or 0
        )
 
    suitability_points = []
    unplanted = []
    species_hits = {}   # how often each species reaches a top 5

    # The scale, the species and their vectors are the same for every
    # barangay, so they are worked out once here rather than once per
    # barangay.
    bounds = get_scale_bounds()
    species_list = reference_species()
    profiles = {sp.tree_id: species_vector(sp, bounds) for sp in species_list}

    for loc in all_locations:
        result = recommend_for_location(
            loc, top_k=5, bounds=bounds,
            species_list=species_list, profiles=profiles,
        )
        if not result["found"] or not result["recommendations"]:
            continue

        top5 = result["recommendations"]
        for r in top5:
            species_hits[r["specie_name"]] = species_hits.get(
                r["specie_name"], 0
            ) + 1
        mean_sim = sum(r["similarity"] for r in top5) / len(top5)
 
        key = (loc.municipality, loc.barangay)
        planted = planted_by_brgy.get(key, 0)
 
        suitability_points.append({
            "municipality": loc.municipality,
            "barangay": loc.barangay,
            "suitability": round(mean_sim, 4),
            "planted": planted,
            "has_site": key in planted_by_brgy,
        })
 
        if key not in planted_by_brgy:
            unplanted.append({
                "municipality": loc.municipality,
                "barangay": loc.barangay,
                "suitability": round(mean_sim, 4),
                "top_species": top5[0]["specie_name"],
                "top_score": top5[0]["similarity"],
                "second_species": top5[1]["specie_name"] if len(top5) > 1 else None,
                "elevation_m": loc.elevation_m,
                "soil_texture": loc.soil_texture,
            })
 
    unplanted.sort(key=lambda x: -x["suitability"])

    species_rank = sorted(
        [{"species": k, "count": v} for k, v in species_hits.items()],
        key=lambda x: -x["count"],
    )[:12]
 
    # --- where should planting go next? ---
    plant_next = _plant_next(suitability_points)
 
    return jsonify({
        "scope": scope_label(),
        "headline": {
            "sites": total_sites,
            "area_ha": round(total_area, 1),
            "target": total_target,
            "actual": total_actual,
            "achievement": round(total_actual / total_target * 100, 1)
                           if total_target else None,
            "barangays_covered": len(barangays_with_sites),
            "barangays_total": total_barangays,
            "coverage_pct": round(
                len(barangays_with_sites) / total_barangays * 100, 1
            ) if total_barangays else 0,
            "total_cost": round(total_cost, 2),
            "cost_sites": cost_sites,
            "avg_cost_per_ha": round(total_cost / total_area, 0)
                               if total_area else None,
        },
        "by_year": [
            {"year": y, **v} for y, v in sorted(by_year.items())
        ],
        "by_municipality": sorted(muni_rows, key=lambda x: -x["area"]),
        "by_zone": [
            {"zone": k, "sites": v}
            for k, v in sorted(by_zone.items(), key=lambda x: -x[1])
        ],
        "plant_next": plant_next,
        "unplanted_top": unplanted[:15],
        "species_rank": species_rank,
        # barangays with a top five, the base species_rank counts over
        "barangays_scored": len(suitability_points),
    })
 
 
# "Highly suitable" is the top quarter of barangays by suitability score.
PLANT_NEXT_TOP_SHARE = 0.25


def _plant_next(points, top_share=PLANT_NEXT_TOP_SHARE):
    """
    The most suitable barangays that have no reforestation site yet.

    Answers the section's question directly: where should planting go
    next? It replaced two charts that asked readers to interpret a
    relationship between suitability and planting (a scatter plot, then
    suitability groups), which the panel and test users found unclear.

    "Highly suitable" is relative: a barangay whose score is in the top
    quarter of all barangays compared. Scores sit in a narrow band (about
    0.87 to 0.99), where a fixed number such as 0.95 would mean little to
    a reader. Barangays tied at the cut-off score are all included, so
    equal scores are never split.

    Returns the cut-off score, how many barangays are highly suitable,
    how many of those have no site, and that count per municipality,
    largest first.
    """
    result = {
        "top_share_pct": round(top_share * 100),
        "cutoff": None,
        "highly_suitable": 0,
        "without_site": 0,
        "by_municipality": [],
    }
    if not points:
        return result

    ordered = sorted(points, key=lambda p: -p["suitability"])
    top_n = max(1, math.ceil(len(ordered) * top_share))
    cutoff = ordered[top_n - 1]["suitability"]

    top = [p for p in ordered if p["suitability"] >= cutoff]
    open_sites = [p for p in top if not p["has_site"]]

    counts = defaultdict(int)
    for p in open_sites:
        counts[p["municipality"]] += 1

    result.update({
        "cutoff": cutoff,
        "highly_suitable": len(top),
        "without_site": len(open_sites),
        "by_municipality": sorted(
            ({"municipality": m, "barangays": c} for m, c in counts.items()),
            key=lambda r: (-r["barangays"], r["municipality"]),
        ),
    })
    return result
 
@dashboard_bp.route('/api/published-boundaries')
def api_published_boundaries():
    """
    Site boundaries approved by a CENRO and published by the province.

    Only published boundaries are served. A captured boundary that has
    not been through both stages is not an official record and does not
    appear here.
    """
    q = Site.query.filter(
        Site.boundary_published.is_(True),
        Site.boundary_geojson.isnot(None),
    )

    out = []
    for site in scope_sites(q).all():
        try:
            geom = json.loads(site.boundary_geojson)
        except Exception:
            continue

        out.append({
            "site_id": site.site_id,
            "site_name": site.site_name,
            "simulated": bool(site.is_simulated),
            "site_code": site.site_code,
            "municipality": site.location.municipality if site.location else None,
            "barangay": site.location.barangay if site.location else None,
            "contract_area_ha": site.area_size_ha,
            "captured_area_ha": site.boundary_area_ha,
            "captured_at": (site.boundary_captured_at.strftime('%Y-%m-%d')
                            if site.boundary_captured_at else None),
            "geometry": geom,
        })

    return jsonify({"count": len(out), "boundaries": out})

@dashboard_bp.route('/api/proposed-boundaries')
def api_proposed_boundaries():
    """
    Temporary boundaries for sites a CENRO created from an approved request.

    Staff only: field officers, CENRO and PENRO admins, superadmins.
    Guests and normal users get an empty list, because a proposed area
    was drawn by the requester and has not been surveyed.

    The published boundary always wins. proposed_area_for_site() returns
    None once the province publishes a GPS boundary for the site, so the
    site drops out of this list and /api/published-boundaries draws the
    official one in its place.
    """
    if not can_see_unofficial_sites():
        return jsonify({"count": 0, "boundaries": []})

    # A site a visit found not suitable keeps its record but loses its
    # outline: the requester has been offered another site instead.
    q = Site.query.filter(
        Site.source_request_id.isnot(None),
        Site.boundary_published.is_(False),
        Site.site_status != 'Not Suitable',
    )

    out = []
    for site in scope_sites(q).all():
        proposed = proposed_area_for_site(site)
        if proposed is None:
            continue
        out.append({
            "site_id": site.site_id,
            "site_name": site.site_name,
            "simulated": bool(site.is_simulated),
            "site_code": site.site_code,
            "municipality": site.location.municipality if site.location else None,
            "barangay": site.location.barangay if site.location else None,
            "request_id": proposed["request_id"],
            "area_ha": proposed["area_ha"],
            "geometry": proposed["geometry"],
            "pin": proposed["pin"],
        })

    return jsonify({"count": len(out), "boundaries": out})


@dashboard_bp.route('/api/approximate-areas')
def api_approximate_areas():
    """
    The synthetic areas (scripts/tools/make_synthetic_areas.py) for the
    "Site boundaries" layer: one per site that has no position of its own.

    Each is drawn at the site's recorded size, at a MADE-UP spot inside its
    barangay, and never overlaps another site. The map labels them as
    approximate. A site that gets a published boundary or a requester's
    pin is dropped here, so its real shape takes over.

    Same sites as the rest of the map: scope_sites and official_sites.
    """
    q = (
        db.session.query(Site, SyntheticSiteArea)
        .join(SyntheticSiteArea, SyntheticSiteArea.site_id == Site.site_id)
    )
    out = []
    for site, area in official_sites(scope_sites(q)).all():
        if site_position(site) is not None:
            continue
        try:
            geom = json.loads(area.geometry_geojson)
        except ValueError:
            continue
        out.append({
            "site_id": site.site_id,
            "site_name": site.site_name,
            "simulated": bool(site.is_simulated),
            "site_code": site.site_code,
            "municipality": site.location.municipality if site.location else None,
            "barangay": site.location.barangay if site.location else None,
            "area_ha": site.area_size_ha,
            "drawn_ha": area.area_ha,
            "placement_note": area.placement_note,
            "geometry": geom,
        })

    return jsonify({"count": len(out), "boundaries": out,
                    "note": SYNTHETIC_NOTE})


@dashboard_bp.route('/api/site-history/<int:site_id>')
def api_site_history(site_id):
    """
    Monitoring history for one site, newest visit first.

    ONLY APPROVED REPORTS ARE RETURNED.

    A pending report has not been validated by anyone. Showing it on a
    public map would present an unreviewed figure as though it were an
    official record. Rejected reports are excluded for the same reason.
    """
    site = Site.query.get(site_id)
    # A hidden site answers exactly like a missing one, so its id reveals
    # nothing to someone who is not allowed to see it.
    if site is None or not can_see_site(site):
        return jsonify({"found": False, "reason": "Site not found."}), 404

    # jurisdiction still applies
    cenro = current_cenro()
    if cenro is not None and site.cenro != cenro:
        return jsonify({
            "found": False,
            "reason": "Outside your CENRO jurisdiction.",
        }), 403

    reports = (
        MonitoringReport.query
        .filter(MonitoringReport.site_id == site.site_id,
                MonitoringReport.approval_status == 'Approved')
        .order_by(MonitoringReport.monitoring_date.desc())
        .all()
    )

    planted = db.session.query(
        func.sum(ReforestationRecord.actual_quantity_planted)
    ).filter(ReforestationRecord.site_id == site.site_id).scalar() or 0

    history = []
    for r in reports:
        photos = [
            {
                "url": p.photo_url,
                "type": p.photo_type,
                "lat": p.latitude,
                "lon": p.longitude,
                "taken": (p.date_time_taken.strftime('%d %b %Y, %I:%M %p')
                          if p.date_time_taken else None),
                "flags": p.flags,
                "inside": p.inside_boundary,
            }
            for p in r.photos
        ]

        history.append({
            "report_id": r.report_id,
            "monitoring_date": r.monitoring_date.strftime('%Y-%m-%d'),
            "date_display": r.monitoring_date.strftime('%d %B %Y'),
            "officer": r.officer.username if r.officer else None,
            # The monitoring date is the field visit and has no time; these
            # two record when the report was sent and when it was approved.
            "submitted_at": format_datetime(r.submitted_at, empty=None),
            "survival_rate": r.survival_rate,
            # None when the rate is unknown: neither met nor missed
            "meets_threshold": (r.survival_rate >= DENR_THRESHOLD
                                if r.survival_rate is not None else None),
            "plots_recorded": r.plots_recorded,
            "total_counted": r.total_counted,
            "mean_per_plot": r.mean_per_plot,
            "stdev_per_plot": r.stdev_per_plot,
            "sampling_intensity": r.sampling_intensity,
            "estimated_survivors": r.estimated_survivors,
            "remarks": r.remarks,
            "reviewed_by": r.reviewer.username if r.reviewer else None,
            "date_reviewed": format_datetime(r.date_reviewed, empty=None),
            "captured_area_ha": r.captured_area_ha,
            "photo_count": len(photos),
            "photos": photos,
            "plots": [
                {"n": p.plot_number, "alive": p.seedlings_alive,
                 "note": p.plot_notes}
                for p in sorted(r.plots, key=lambda x: x.plot_number)
            ],
        })

    # survival trend, oldest first, for the small chart. Visits with an
    # unknown rate have no bar to draw.
    trend = [
        {"date": h["monitoring_date"], "rate": h["survival_rate"]}
        for h in reversed(history)
        if h["survival_rate"] is not None
    ]

    return jsonify({
        "found": True,
        "site_id": site.site_id,
        "site_name": site.site_name,
        "simulated": bool(site.is_simulated),
        "site_code": site.site_code,
        "municipality": site.location.municipality if site.location else None,
        "barangay": site.location.barangay if site.location else None,
        "area_size_ha": site.area_size_ha,
        "year_contracted": site.year_contracted,
        "seedlings_planted": int(planted),
        "report_count": len(history),
        "latest_survival": history[0]["survival_rate"] if history else None,
        "trend": trend,
        "history": history,
    })


@dashboard_bp.route('/monitoring-reports/<int:report_id>')
def public_report_detail(report_id):
    """
    Read-only view of one APPROVED monitoring report, opened from the
    "View full report" link in the map's monitoring history panel.

    Same rules as api_site_history, because this page is the full
    version of a visit that panel already lists:
      - open to guests, like the map
      - approved reports only; pending and rejected ones 404, so an
        unreviewed figure is never shown as an official record
      - CENRO jurisdiction still applies

    The officer's view (my_report_detail) and the reviewer's view
    (admin.review_report_detail) stay separate. This route cannot
    approve anything, and the page hides the reviewer's note.
    """
    report = MonitoringReport.query.filter_by(
        report_id=report_id, approval_status='Approved'
    ).first_or_404()

    # A site made from a request is not public until its boundary is
    # published, and its reports follow the site.
    if report.site and not can_see_site(report.site):
        flash("That report is not public yet.", "warning")
        return redirect(url_for('dashboard.gis_map'))

    cenro = current_cenro()
    if cenro is not None and report.site and report.site.cenro != cenro:
        flash("That report is outside your CENRO jurisdiction.", "danger")
        return redirect(url_for('dashboard.gis_map'))

    plot_photos = [p for p in report.photos if p.photo_type == 'plot']
    boundary_photos = [p for p in report.photos if p.photo_type == 'boundary']

    return render_template(
        'Reportdetail.html',
        active_page='gis_map',
        report=report,
        plots=sorted(report.plots, key=lambda p: p.plot_number),
        plot_photos=plot_photos,
        boundary_photos=boundary_photos,
        can_review=False,
        public_view=True,
    )


def _org_requests_to_withdraw(user):
    from app.routes.organization import org_requests_to_withdraw
    return org_requests_to_withdraw(user)


@dashboard_bp.route('/account', methods=['GET', 'POST'])
@login_required
def my_account():
    """
    The account holder's own page: their details, a password form, and
    their recent activity.

    Requiring the current password is the point of the form. Without it
    anyone at an unlocked machine could set a new password and lock the
    owner out of their own account.
    """
    user = User.query.get_or_404(session.get('user_id'))

    if request.method == 'POST':
        current_password = request.form.get('current_password') or ''
        new_password = request.form.get('new_password') or ''
        confirm_password = request.form.get('confirm_password') or ''

        # Checked in order, first failure wins. Nothing below ever puts a
        # password value into a flash message or the audit log.
        if not current_password or not new_password or not confirm_password:
            flash("Fill in all three password fields.", "danger")
            return redirect(url_for('dashboard.my_account'))

        if not user.check_password(current_password):
            flash("Your current password is incorrect.", "danger")
            return redirect(url_for('dashboard.my_account'))

        problem = password_problem(new_password)
        if problem:
            flash(problem, "danger")
            return redirect(url_for('dashboard.my_account'))

        if new_password != confirm_password:
            flash("The two new passwords do not match.", "danger")
            return redirect(url_for('dashboard.my_account'))

        if new_password == current_password:
            flash("Choose a password different from your current one.",
                  "danger")
            return redirect(url_for('dashboard.my_account'))

        user.set_password(new_password)
        user.must_change_password = False
        user.password_changed_at = manila_now()

        # The before_request hook reads the session, so clearing the
        # column alone would keep the user trapped until they log out.
        session.pop('must_change_password', None)

        log_action('change_password', 'users', user.user_id,
                   'Password changed by the account holder')
        db.session.commit()

        flash("Your password has been changed.", "success")
        return redirect(url_for('dashboard.my_account'))

    recent_activity = (
        AuditLog.query
        .filter_by(user_id=user.user_id)
        .order_by(AuditLog.created_at.desc())
        .limit(10)
        .all()
    )

    return render_template(
        'Myaccount.html',
        active_page='account',
        user=user,
        places=[{'id': l.location_id, 'municipality': l.municipality,
                 'barangay': l.barangay}
                for l in Location.query.order_by(Location.municipality,
                                                 Location.barangay)],
        current_barangay=(db.session.get(Location, user.location_id)
                          if user.location_id else None),
        recent_activity=recent_activity,
        must_change=bool(session.get('must_change_password')),
        withdraw_count=len(_org_requests_to_withdraw(user)),
    )
