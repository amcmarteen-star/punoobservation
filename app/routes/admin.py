# app/routes/admin.py
from flask import Blueprint, render_template, request, flash, redirect, url_for, session, jsonify, current_app, send_file, g
from app.extensions import db
from app.models import OrganizationRegistration, User, Location, Organization, Site, TreeSpecie, ReforestationRecord, Request, Notification, MonitoringReport, MonitoringPlot, MonitoringPhoto,ReforestationRecord,Site,AuditLog, SiteVisit, VisitAssignment
from app.utils.decorators import admin_required, superadmin_required
from app.utils.audit import log_action
from app.services.request_stage import AT_ORGANIZATION, cenro_problem
from app.services.notify import active_leader_ids, notify
from app.services.org_registration import (
    mark_verified, recorded_organization,
)
from app.services.request_timeline import build_timeline
import pandas as pd
from datetime import datetime as dt
from datetime import datetime, timedelta
from dateutil import parser as date_parser
from sqlalchemy import or_, func
from sqlalchemy.orm import joinedload, selectinload
from zoneinfo import ZoneInfo
from app.models import Request as ReforestationRequest
from app.utils.jurisdiction import (
    scope_sites, scope_locations, allowed_municipalities,
    can_see_municipality, current_cenro, is_superadmin, scope_label,
    CENRO_LIST, CENRO_MUNICIPALITIES, place_key, boundary_publishers,
    official_sites,
)
from app.utils.decorators import superadmin_required
from app.services.monitoring import (
    save_species_photo, delete_species_photo, survival_text,
)
from app.services.wikipedia import refresh_species_summary, WikipediaUnavailable
from app.services.request_site import (
    boundary_dict, barangay_point, request_view, SITE_REQUEST_TYPES,
)
from app.services.export_report import build_sites_workbook
from app.services.mailer import send_template, external_url, email_link
from app.services.boundary_publication import (
    NOT_SUITABLE, PUBLICATION_ACTIONS, apply_publication, cenro_admin_ids,
    publication_problem,
)
from app.services.visit_assignment import (
    VISIT_TYPES, assign_officer, assignment_problem, close_site,
    email_assignment, officers_for,
)
from app.utils.simulated import real_reports, real_requests, real_sites
from app.utils.timeutil import group_by_day, manila_now
from app.utils.security import password_problem
from sqlalchemy.exc import IntegrityError
from app.routes.dashboard import _load_barangay_geometry

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

@admin_bp.route('/users/create', methods=['POST'])
@superadmin_required
def create_field_officer():
    """
    Create a staff account.

    TWO RULES:
      1. Only a superadmin may create an admin or another superadmin.
         Without this the hierarchy is decorative - any admin could
         promote themselves by creating a superadmin account.
      2. A CENRO admin can only create users inside their own CENRO.
         A superadmin chooses.
    """
    username = (request.form.get('username') or '').strip()
    email = (request.form.get('email_address') or '').strip()
    password = request.form.get('password') or ''
    role = (request.form.get('role') or 'field_officer').strip()

    if not username or not email or not password:
        flash("Username, email and password are all required.", "danger")
        return redirect(url_for('admin.user_management'))

    problem = password_problem(password)
    if problem:
        flash(problem, "danger")
        return redirect(url_for('admin.user_management'))

    # Staff only. Everyone else joins through an invite link or registers
    # an organization.
    VALID_ROLES = ('superadmin', 'admin', 'field_officer')
    if role not in VALID_ROLES:
        flash("Invalid role.", "danger")
        return redirect(url_for('admin.user_management'))

    if role in ('superadmin', 'admin') and not is_superadmin():
        flash("Only provincial administrators can create that role.",
              "danger")
        return redirect(url_for('admin.user_management'))

    if User.query.filter_by(username=username).first():
        flash("That username is already taken.", "danger")
        return redirect(url_for('admin.user_management'))

    if User.query.filter_by(email_address=email).first():
        flash("That email address is already registered.", "danger")
        return redirect(url_for('admin.user_management'))

    # a superadmin picks the CENRO; anyone else can only create within
    # their own
    if is_superadmin():
        cenro = (request.form.get('cenro') or '').strip() or None
    else:
        cenro = current_cenro()

    # A superadmin has no CENRO by definition - they oversee all of them.
    if role == 'superadmin':
        cenro = None

    # The jurisdiction must be a real CENRO.
    #
    # Nothing checked this before, so any string the form carried went
    # straight into users.cenro. That fails silently and permanently:
    # scope_locations() reads CENRO_MUNICIPALITIES.get(cenro, []), gets an
    # empty list, and returns query.filter(False). The account then sees
    # zero sites and zero barangays with no error message anywhere, and
    # nothing on screen explains why.
    #
    # The select only offers CENRO_LIST, so this can only be reached by a
    # hand-posted form or a renamed CENRO. Both should be refused loudly
    # rather than stored.
    if cenro is not None and cenro not in CENRO_LIST:
        flash(f"Unknown jurisdiction '{cenro}'. Choose one of: "
              + ", ".join(CENRO_LIST) + ".", "danger")
        return redirect(url_for('admin.user_management'))

    # A field officer with no jurisdiction is province-wide, which is
    # almost never intended - they are assigned to one office. This warns
    # rather than blocks, because the account is still usable and the
    # jurisdiction can be corrected later.
    if role == 'field_officer' and cenro is None:
        flash("Field officer created with no jurisdiction, so they can see "
              "every site in the province. Assign a CENRO if that is not "
              "what you wanted.", "warning")

    new_user = User(
        username=username,
        email_address=email,
        role=role,
        cenro=cenro,
        # the administrator's password is temporary and works once
        must_change_password=True,
    )
    new_user.set_password(password)

    db.session.add(new_user)
    db.session.flush()
    log_action('create_user', 'users', new_user.user_id,
               f"Created {role} '{username}'"
               + (f" for CENRO {cenro}" if cenro else " (province-wide)"))
    db.session.commit()

    # The address is told an account exists. The temporary password is
    # never emailed: the administrator hands it over directly.
    send_template(
        'account_created', to=email,
        subject="Your PuNoObservation account was created",
        name=username, username=username,
        login_url=email_link('auth.login'),
    )

    scope = f"CENRO {cenro}" if cenro else "province-wide (PENRO)"
    flash(f"Created {role} account '{username}' — {scope}.", "success")
    return redirect(url_for('admin.user_management'))
# ============================================================
# DENR NGP EXCEL IMPORT -- "Reference Dataset" page
# ============================================================

# any sheet whose row-3 header contains these columns is treated as a
# DENR NGP contract-profile sheet -- no need to hardcode year names like
# '2021', '2022'... future sheets (2024, 2025, etc) get picked up automatically
REQUIRED_DENR_COLUMNS = {'BARANGAY', 'MUNICIPALITY', 'SITE CODE'}

DEFAULT_REGION = 'Region I'
DEFAULT_PROVINCE = 'Pangasinan'

PLACEHOLDER_SPECIES_NAME = 'Unspecified (Pending Match)'

def _clean(value):
    """Turn NaN / NaT / blank string into real None, strip whitespace on strings."""
    if value is None or pd.isna(value):
        return None
    if isinstance(value, str):
        value = value.strip()
        return value if value else None
    return value


def _parse_date(value):
    """Handle both real datetime cells and messy text dates like '22/03/2021'."""
    value = _clean(value)
    if value is None:
        return None
    if hasattr(value, 'date'):  # datetime / pandas Timestamp
        res = value.date()
        return None if pd.isna(res) else res
    try:
        return date_parser.parse(str(value), dayfirst=True).date()
    except Exception:
        return None

def _to_float(value):
    value = _clean(value)
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _to_int(value):
    value = _to_float(value)
    return int(value) if value is not None else None


def _to_percent(value):
    """
    A survival rate as a percentage (0-100).

    The DENR sheet formats this column as an Excel percentage, so pandas
    hands back the underlying fraction: 86% arrives as 0.86. Monitoring
    reports store the same measure as 86.0, and the dashboard compares
    both against the 85% threshold. Anything above 0 and up to 1 is read
    as a fraction and scaled up so both sources agree. Text such as
    "86%" is accepted too.
    """
    value = _clean(value)
    if value is None:
        return None
    if isinstance(value, str):
        value = value.rstrip('%').strip()
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    if 0 < number <= 1:
        number *= 100
    return round(number, 2)


def _get_or_create_location(barangay, municipality):
    barangay = _clean(barangay)
    municipality = _clean(municipality)
    if not barangay or not municipality:
        return None

    # Matched with place_key(), not on the exact name. An exact match
    # (lowercase only) turned "SanVicente" and "Sta. Maria East" into
    # second copies of "San Vicente" and "Santa Maria East", with no map
    # point and no climate data. The existing record and its spelling win.
    key = place_key(municipality, barangay)
    location = _indexed_location(key)

    if not location:
        location = Location(
            region=DEFAULT_REGION,
            province=DEFAULT_PROVINCE,
            municipality=municipality,
            barangay=barangay
        )
        db.session.add(location)

    _fill_location_point(location)
    db.session.flush()  # get location_id without full commit yet
    g._location_index[key] = location.location_id
    return location


def _indexed_location(key):
    """
    The Location for a place_key, or None.

    The index (key -> location_id) is built once per request, so a long
    import reads the barangay list once instead of once per row. Where two
    records share a key, the older one wins: the later one is a copy. A
    record created by a row that then failed was rolled back, so a miss on
    its id rebuilds the index from the database.
    """
    for _ in (1, 2):
        index = getattr(g, '_location_index', None)
        if index is None:
            index = {}
            for loc in Location.query.order_by(Location.location_id):
                index.setdefault(place_key(loc.municipality, loc.barangay),
                                 loc.location_id)
            g._location_index = index
        location_id = index.get(key)
        if location_id is None:
            return None
        location = db.session.get(Location, location_id)
        if location is not None:
            return location
        g._location_index = None   # stale after a rollback; rebuild once
    return None


def _fill_location_point(location):
    """
    Give a barangay with no coordinates a point from its map outline.

    The map places sites at their barangay's coordinates, and skips a
    barangay without them. The DENR sheet has no coordinates, so a
    barangay first created by an import got none and its sites never
    showed. Existing coordinates are left alone. Returns True if filled.
    """
    if location.latitude is not None and location.longitude is not None:
        return False
    point = barangay_point(
        _load_barangay_geometry(location.municipality, location.barangay)
    )
    if point is None:
        return False
    location.latitude, location.longitude = point
    return True


def _get_or_create_organization(name, cenro=None):
    name = _clean(name) or "Unspecified Partner"

    org = Organization.query.filter(
        db.func.lower(Organization.organization_name) == name.lower()
    ).first()

    # The contract files spell one organization in several ways ("X, Inc."
    # and "X,Inc."). Another spelling is the same organization.
    if org is None:
        org = recorded_organization(name)

    if org:
        return org

    org = Organization(
        organization_name=name,
        organization_type='Partner/Contractor',
        # the CENRO of the site this organization is created with
        cenro=cenro,
    )
    db.session.add(org)
    db.session.flush()
    return org


def _imported_planting(site, tree_id, contract_date, target, actual,
                       was_undated):
    """
    The planting record this contract row already made, or None.

    With a contract date: the record of that date. Otherwise the record of
    the same quantities, whatever its date: the file repeats a contract on
    two sheets, sometimes without its date. Survival and its validation
    date are not compared, because an approved monitoring report changes
    them on the record.

    A date that arrives later is written on the record that had none, or
    that an older import dated with the day of the import (was_undated).
    """
    rows = (ReforestationRecord.query
            .filter_by(site_id=site.site_id, tree_id=tree_id)
            .order_by(ReforestationRecord.record_id).all())
    same = [r for r in rows if (r.target_quantity, r.actual_quantity_planted)
            == (target, actual)]
    if contract_date is None:
        return same[0] if same else None
    for r in rows:
        if r.date_planted == contract_date:
            return r
    for r in same:
        if r.date_planted_unknown or was_undated:
            r.date_planted = contract_date
            r.date_planted_unknown = False
            return r
    return None


def _get_placeholder_tree_specie():
    """
    ReforestationRecord.tree_id is NOT NULL, but species matching
    is not built yet -- use one shared placeholder row for now.
    Swap real species in later once that feature is ready.
    """
    tree = TreeSpecie.query.filter_by(specie_name=PLACEHOLDER_SPECIES_NAME).first()
    if tree:
        return tree
    tree = TreeSpecie(specie_name=PLACEHOLDER_SPECIES_NAME)
    db.session.add(tree)
    db.session.flush()
    return tree


def _is_denr_contract_sheet(df_columns):
    """Row-3 header must contain all required columns to count as a valid sheet."""
    return REQUIRED_DENR_COLUMNS.issubset(set(df_columns))
@admin_bp.route('/user-management')
@superadmin_required
def user_management():
    q = request.args.get('q', '').strip()
    """
    User list.

    A CENRO admin sees users in their own office, plus unassigned
    accounts, and never sees the superadmin. A superadmin sees everyone.
    """
    query = User.query

    if not is_superadmin():
        query = query.filter(User.role != 'superadmin')

        cenro = current_cenro()
        if cenro is not None:
            query = query.filter(
                db.or_(User.cenro == cenro, User.cenro.is_(None))
            )

    users = query.order_by(User.role, User.username).all()

    return render_template(
        'Usermanagement.html',
        active_page='users',
        users=users,
        search=q, 
        cenro_list=CENRO_LIST,
        is_super=is_superadmin(),
        scope=scope_label(),
    )

# ======================================================================
# Accounts are deactivated, not deleted - with one narrow exception,
# delete_user() below, for accounts that have no work attached.
#
# WHY DEACTIVATING IS THE NORMAL WAY OUT
#
# Eight foreign keys point at users.user_id: audit_log.user_id,
# notification.user_id, monitoring_report.user_id / reviewed_by /
# published_by, request.user_id / reviewed_by, and
# site.boundary_published_by. Every one is ON DELETE NO ACTION.
#
# 10 of 11 existing accounts could not be deleted at all - Postgres
# raised ForeignKeyViolation and Flask returned a 500 with no message.
# The only deletable account was one that had never done anything.
#
# The three ways out of that were all worse than deactivating:
#
#   cascade    destroys the audit trail, and deleting a user is exactly
#              the event an audit log exists to record
#   set null   loses who approved a report, and cannot work at all for
#              the NOT NULL columns without a further migration
#   delete     orphans official records whose survival rates are already
#              written into the planting record
#
# Deactivating keeps every reference intact and simply stops the account
# signing in. See the is_active check in app/routes/auth.py.
# ======================================================================


def _set_user_active(user_id, active):
    """Shared body for deactivate and reactivate."""
    action = "reactivate" if active else "deactivate"

    # Deactivating yourself would lock you out of the page that undoes it.
    if user_id == session.get('user_id'):
        flash(f"You cannot {action} your own account.", "danger")
        return redirect(url_for('admin.user_management'))

    user = User.query.get_or_404(user_id)

    # The last active system administrator must stay active, or nobody
    # can reach user management, the reference dataset or the audit log
    # again. The self-check above already prevents most of this; this
    # covers the rest.
    if not active and user.role == 'superadmin':
        remaining = User.query.filter(
            User.role == 'superadmin',
            User.is_active.is_(True),
            User.user_id != user.user_id,
        ).count()
        if remaining == 0:
            flash("That is the last active system administrator. "
                  "Create another one before deactivating this account.",
                  "danger")
            return redirect(url_for('admin.user_management'))

    if user.is_active == active:
        flash(f"'{user.username}' is already "
              + ("active" if active else "deactivated") + ".", "warning")
        return redirect(url_for('admin.user_management'))

    user.is_active = active

    log_action(f'{action}_user', 'users', user.user_id,
               f"{action.capitalize()}d {user.role} '{user.username}'"
               + (f" ({user.cenro})" if user.cenro else ""))
    db.session.commit()

    if active:
        flash(f"'{user.username}' can sign in again.", "success")
    else:
        flash(f"'{user.username}' can no longer sign in. "
              "Their records are unchanged.", "success")

    return redirect(url_for('admin.user_management'))


@admin_bp.route('/users/<int:user_id>/deactivate', methods=['POST'])
@superadmin_required
def deactivate_user(user_id):
    """Stop an account signing in. Keeps every record it is attached to."""
    return _set_user_active(user_id, False)


@admin_bp.route('/users/<int:user_id>/reactivate', methods=['POST'])
@superadmin_required
def reactivate_user(user_id):
    """Let a deactivated account sign in again."""
    return _set_user_active(user_id, True)


@admin_bp.route('/users/<int:user_id>/verify-email', methods=['POST'])
@superadmin_required
def mark_email_verified(user_id):
    """For a sign-up whose verification email never arrived, or a server
    that sends none. The administrator vouches for the address."""
    user = User.query.get_or_404(user_id)
    if user.email_verified:
        flash(f"The email of '{user.username}' is already verified.",
              "warning")
        return redirect(url_for('admin.user_management'))
    mark_verified(user)
    log_action('mark_email_verified', 'users', user.user_id,
               f"Marked the email of '{user.username}' "
               f"({user.email_address}) as verified")
    db.session.commit()
    flash(f"'{user.username}' can sign in now.", "success")
    return redirect(url_for('admin.user_management'))


def _user_work_counts(user):
    """
    Official records that point at this account, by kind. Any of these
    makes the account undeletable (see the note above deactivation).
    Notifications and audit rows are not counted: delete_user() handles
    both without losing anything.
    """
    uid = user.user_id
    counts = {
        "monitoring reports submitted": MonitoringReport.query.filter_by(user_id=uid).count(),
        "monitoring reports reviewed": MonitoringReport.query.filter_by(reviewed_by=uid).count(),
        "monitoring reports published": MonitoringReport.query.filter_by(published_by=uid).count(),
        "requests submitted": ReforestationRequest.query.filter_by(user_id=uid).count(),
        "requests reviewed": ReforestationRequest.query.filter_by(reviewed_by=uid).count(),
        "site boundaries published": Site.query.filter_by(boundary_published_by=uid).count(),
        "site visits recorded": SiteVisit.query.filter_by(user_id=uid).count(),
        "site visits reviewed": SiteVisit.query.filter_by(reviewed_by=uid).count(),
        "site visit boundaries published": SiteVisit.query.filter_by(published_by=uid).count(),
        "site visits assigned to them": VisitAssignment.query.filter_by(officer_id=uid).count(),
        "site visits they assigned": VisitAssignment.query.filter_by(assigned_by=uid).count(),
        "organization applications sent": OrganizationRegistration.query.filter_by(applicant_id=uid).count(),
        "organization applications reviewed": OrganizationRegistration.query.filter_by(reviewed_by=uid).count(),
    }
    return {k: v for k, v in counts.items() if v}


@admin_bp.route('/users/<int:user_id>/delete', methods=['POST'])
@superadmin_required
def delete_user(user_id):
    """
    Permanently remove an account that has no work attached - a test
    account, a duplicate, one created by mistake.

    Anything with reports, requests or published boundaries is refused
    and pointed at Deactivate instead, so no official record loses the
    person behind it.

    What happens to the rest:
      notifications  deleted - they were this user's own inbox
      audit log      kept. Each row already holds the username, role and
                     CENRO as text (see app/utils/audit.py), so only the
                     link to the account is cleared and the log reads
                     exactly as before.
    """
    if user_id == session.get('user_id'):
        flash("You cannot delete your own account.", "danger")
        return redirect(url_for('admin.user_management'))

    user = User.query.get_or_404(user_id)

    # The typed name is the confirmation; the dialog only enables the
    # button once it matches, and this repeats the check for a hand-posted
    # form.
    if (request.form.get('confirm_username') or '').strip() != user.username:
        flash("The username typed did not match, so nothing was deleted.",
              "danger")
        return redirect(url_for('admin.user_management'))

    if user.role == 'superadmin':
        remaining = User.query.filter(
            User.role == 'superadmin',
            User.is_active.is_(True),
            User.user_id != user.user_id,
        ).count()
        if remaining == 0:
            flash("That is the last active system administrator and cannot "
                  "be deleted.", "danger")
            return redirect(url_for('admin.user_management'))

    work = _user_work_counts(user)
    if work:
        listed = ", ".join(f"{n} {kind}" for kind, n in work.items())
        flash(f"'{user.username}' cannot be deleted: the account has "
              f"{listed}. Deactivate it instead - that stops it signing in "
              "and keeps those records intact.", "danger")
        return redirect(url_for('admin.user_management'))

    username, role, cenro = user.username, user.role, user.cenro

    Notification.query.filter_by(user_id=user_id).delete(
        synchronize_session=False)
    AuditLog.query.filter_by(user_id=user_id).update(
        {AuditLog.user_id: None}, synchronize_session=False)
    db.session.delete(user)

    log_action('delete_user', 'users', user_id,
               f"Deleted {role} '{username}'"
               + (f" ({cenro})" if cenro else ""))
    db.session.commit()

    flash(f"Deleted the account '{username}'.", "success")
    return redirect(url_for('admin.user_management'))


@admin_bp.route('/users/<int:user_id>/reset-password', methods=['POST'])
@superadmin_required
def reset_password(user_id):
    """
    Give a user a new temporary password after they forget theirs.

    must_change_password is set to True, so the password the
    administrator types here works exactly once - the holder is forced to
    choose their own on the next request. Without that flag this route
    would hand a working permanent password to whoever asked for it.

    password_changed_at is cleared so My Account reports the account as
    back on an administrator-set password.
    """
    # A superadmin resetting themselves would skip the current-password
    # check that protects an unlocked machine. My Account is the right
    # place for that.
    if user_id == session.get('user_id'):
        flash("Change your own password from My Account, where your "
              "current password is required.", "danger")
        return redirect(url_for('admin.user_management'))

    user = User.query.get_or_404(user_id)

    new_password = request.form.get('new_password') or ''
    problem = password_problem(new_password)
    if problem:
        flash(problem, "danger")
        return redirect(url_for('admin.user_management'))

    user.set_password(new_password)
    user.must_change_password = True
    # the administrator vouches for the holder, so a sign-up whose
    # verification email never arrived is not stuck
    mark_verified(user)
    user.password_changed_at = None
    # A reset is also how an administrator unlocks a locked login.
    user.failed_login_count = 0
    user.locked_until = None

    # The password value is never written to the log, only the fact.
    log_action('reset_password', 'users', user_id,
               f"Password reset for '{user.username}'")
    db.session.commit()

    flash(f"Temporary password for '{user.username}' is: {new_password} "
          "- give it to them directly. They must choose their own the "
          "next time they sign in.", "success")
    return redirect(url_for('admin.user_management'))
# Upload excel file
# What the export dialog on Reforestation Sites can include, in sheet order.
EXPORT_PARTS = {
    'sites': "Sites (DENR contract profile)",
    'reports': "Approved monitoring reports",
    'requests': "Reforestation requests",
}
EXPORT_REQUEST_STATUSES = {
    'Pending': ('Submitted', 'Under Review'),
    'Approved': ('Approved',),
    'Rejected': ('Rejected',),
    'Cancelled': ('Cancelled',),
}


@admin_bp.route('/export/sites.xlsx')
@admin_required
def export_sites_excel():
    """
    Download the user's sites as an Excel file, in the DENR contract
    profile layout (see app/services/export_report.py).

    Scoped like the rest of the system: a CENRO admin gets their own
    CENRO, PENRO and superadmin get the province. Reports follow the
    exported sites; requests follow the CENRO's municipalities, the same
    rule Review Requests uses.

    Simulated sites are never exported, nor are their reports and requests.

    The export dialog on Reforestation Sites narrows it down. Every option
    is optional, and a plain link with none exports everything:
      include         sites, reports, requests (repeated); the dialog
                      also sends options=1, so ticking nothing is refused
                      instead of read as "everything"
      year            contract years to keep, 'none' for sites without
                      one (repeated). Applies to sites and their reports.
      municipality    one municipality inside the user's scope
      request_status  Pending, Approved, Rejected or Cancelled; anything
                      else is all
    """
    back = redirect(url_for('dashboard.Reforestation_sites'))
    args = request.args

    include = [p for p in EXPORT_PARTS if p in args.getlist('include')]
    if not include:
        if args.get('options'):
            flash("Choose at least one thing to export.", "warning")
            return back
        include = list(EXPORT_PARTS)

    municipality = (args.get('municipality') or '').strip()
    if municipality and not can_see_municipality(municipality):
        flash("That municipality is outside your jurisdiction.", "danger")
        return back

    # None in years means "sites with no contract year"; years itself is
    # None when every year is wanted.
    years = None
    raw_years = args.getlist('year')
    if raw_years:
        years = set()
        for y in raw_years:
            if y == 'none':
                years.add(None)
            elif y.isdigit():
                years.add(int(y))

    status = args.get('request_status')
    if status not in EXPORT_REQUEST_STATUSES:
        status = None

    # --- sites: always worked out, because reports follow them ---
    sites_query = real_sites(official_sites(scope_sites(
        Site.query.join(Location, Site.location_id == Location.location_id))))
    if municipality:
        sites_query = sites_query.filter(Location.municipality == municipality)
    if years is not None:
        wanted = [Site.year_contracted.in_([y for y in years if y is not None])]
        if None in years:
            wanted.append(Site.year_contracted.is_(None))
        sites_query = sites_query.filter(or_(*wanted))
    sites = (sites_query
             .order_by(Site.year_contracted, Location.municipality,
                       Location.barangay, Site.site_name)
             .all())
    site_ids = [s.site_id for s in sites]

    reports = None
    if 'reports' in include:
        reports = []
        if site_ids:
            reports = (
                MonitoringReport.query
                .filter(MonitoringReport.site_id.in_(site_ids),
                        MonitoringReport.approval_status == 'Approved')
                .order_by(MonitoringReport.monitoring_date.desc())
                .all()
            )

    requests_list = None
    if 'requests' in include:
        requests_query = real_requests(Request.query.join(
            Location, Request.location_id == Location.location_id))
        munis = allowed_municipalities()
        if munis is not None:
            requests_query = requests_query.filter(
                Location.municipality.in_(munis))
        if municipality:
            requests_query = requests_query.filter(
                Location.municipality == municipality)
        if status:
            requests_query = requests_query.filter(
                Request.status.in_(EXPORT_REQUEST_STATUSES[status]))
        requests_list = requests_query.order_by(
            Request.date_submitted.desc()).all()

    # The choices, in words, for the Summary sheet and the audit log.
    filters = [("Included", ", ".join(EXPORT_PARTS[p] for p in include))]
    if municipality:
        filters.append(("Municipality", municipality))
    if years is not None:
        names = [str(y) for y in sorted(y for y in years if y is not None)]
        if None in years:
            names.append("no contract year")
        filters.append(("Contract years", ", ".join(names) or "none"))
    if requests_list is not None and status:
        filters.append(("Request status", status))

    scope = scope_label()
    workbook = build_sites_workbook(
        sites if 'sites' in include else None, reports, requests_list,
        exported_by=session.get('username'), scope=scope, filters=filters,
    )

    counts = []
    if 'sites' in include:
        counts.append(f"{len(sites)} site(s)")
    if reports is not None:
        counts.append(f"{len(reports)} report(s)")
    if requests_list is not None:
        counts.append(f"{len(requests_list)} request(s)")
    detail = f"Exported {', '.join(counts)} to Excel ({scope}"
    for label, value in filters[1:]:
        detail += f"; {label}: {value}"
    log_action('export_sites', 'site', None, detail + ")", commit=True)

    # The file name says what is inside when only one part was chosen.
    what = {'sites': "Sites", 'reports': "Monitoring Reports",
            'requests': "Requests"}[include[0]] if len(include) == 1 else "Export"
    where = f"{scope} - {municipality}" if municipality else scope
    stamp = datetime.now(ZoneInfo("Asia/Manila")).strftime('%Y-%m-%d')
    return send_file(
        workbook,
        as_attachment=True,
        download_name=f"PuNoObservation {what} - {where} - {stamp}.xlsx",
        mimetype=("application/vnd.openxmlformats-officedocument."
                  "spreadsheetml.sheet"),
    )


@admin_bp.route('/reference-dataset', methods=['GET'])
@superadmin_required
def reference_dataset():
    return render_template('Referencedataset.html')


@admin_bp.route('/reference-dataset/import', methods=['POST'])
@superadmin_required
def import_denr_data():
    uploaded_file = request.files.get('excel_file')

    if not uploaded_file or uploaded_file.filename == '':
        flash("No file selected.", "danger")
        return redirect(url_for('admin.reference_dataset'))

    if not uploaded_file.filename.lower().endswith(('.xlsx', '.xls')):
        flash("File must be .xlsx or .xls", "danger")
        return redirect(url_for('admin.reference_dataset'))

    try:
        xl = pd.ExcelFile(uploaded_file)
    except Exception as e:
        flash(f"Could not read file: {e}", "danger")
        return redirect(url_for('admin.reference_dataset'))

    placeholder_tree = _get_placeholder_tree_specie()
    db.session.commit()  # lock this in now, so a later row's rollback can't undo it

    sites_created = 0
    sites_updated = 0
    records_created = 0
    rows_skipped = 0
    error_samples = []
    sheets_processed = []
    sheets_ignored = []

    for sheet_name in xl.sheet_names:
        df = xl.parse(sheet_name, header=2)  # real headers sit on row 3
        df.columns = [str(c).strip() for c in df.columns]

        if not _is_denr_contract_sheet(df.columns):
            sheets_ignored.append(sheet_name)
            continue  # not a contract-profile sheet (e.g. Summary) -- skip quietly

        sheets_processed.append(sheet_name)

        for idx, row in df.iterrows():
            try:
                municipality = _clean(row.get('MUNICIPALITY'))
                barangay = _clean(row.get('BARANGAY'))
                site_code = _clean(row.get('SITE CODE'))

                if not municipality or not barangay:
                    rows_skipped += 1
                    continue

                location = _get_or_create_location(barangay, municipality)
                if not location:
                    rows_skipped += 1
                    continue

                organization = _get_or_create_organization(
                    row.get('NAME OF PARTNER/CONTRACTOR (GROUP OR INDIVIDUAL)')
                )

                area_planted = _to_float(row.get('ACTUAL AREA PLANTED (HA)'))
                area_contracted = _to_float(row.get('AREA CONTRACTED (HA)'))
                date_executed = _parse_date(
                    row.get('DATE OF EXECUTION OF CONTRACT (MM/DD/YR) 15 DAYS UPON ISSUANCE OF NTP)')
                )

                # upsert by site_code when we have one, otherwise always create new
                site = Site.query.filter_by(site_code=site_code).first() if site_code else None
                is_new_site = site is None
                # imported before, when its contract had no date
                was_undated = (not is_new_site
                               and site.date_contract_executed is None
                               and site.source_request_id is None)

                if is_new_site:
                    site = Site(
                        location_id=location.location_id,
                        organization_id=organization.organization_id,
                        site_name=f"{barangay}, {municipality} Reforestation Site",
                        area_size_ha=area_planted or area_contracted or 0.0,
                        date_established=date_executed or dt.utcnow().date(),
                    )

                # fill/refresh the DENR-sourced fields either way
                site.site_code = site_code or site.site_code
                site.zone_type = _clean(row.get('ZONE (PRODUCTION OR PROTECTION)')) or site.zone_type
                site.loa_contract_code = _clean(
                    row.get('LOA/CONTRACT CODE (YEAR-CENRO CODE-3 DIGITS)')
                ) or site.loa_contract_code
                site.year_contracted = _to_int(row.get('YEAR CONTRACTED')) or site.year_contracted
                site.area_contracted_ha = area_contracted or site.area_contracted_ha
                site.date_contract_executed = date_executed or site.date_contract_executed
                site.date_contract_expiry = _parse_date(
                    row.get('DATE OF EXPIRY OF CONTRACT (END DATE AT YEAR 3)')
                ) or site.date_contract_expiry
                site.project_cost_3yr = _to_float(row.get('PROJECT COST (3 YEARS)')) or site.project_cost_3yr
                site.retention_fee_amount_paid = _to_float(
                    row.get('RETENTION FEE at 3rd YEAR (Amount paid)')
                ) or site.retention_fee_amount_paid
                site.retention_fee_date_paid = _parse_date(
                    row.get('RETENTION FEE at 3rd YEAR (Date paid)')
                ) or site.retention_fee_date_paid
                site.amount_under_land_improvement = _to_float(
                    row.get('AMOUNT UNDER LAND IMPROVEMENT')
                ) or site.amount_under_land_improvement
                site.amount_still_in_cip = _to_float(
                    row.get('AMOUNT STILL IN CIP')
                ) or site.amount_still_in_cip
                site.penro = _clean(row.get('PENRO')) or site.penro
                site.cenro = _clean(row.get('IMPLEMENTING CENRO')) or site.cenro
                site.congressional_district = _clean(row.get('CONGRESSIONAL DISTRICT')) or site.congressional_district
                site.land_classification = _clean(row.get('IDENTIFY IF WATERSHED, PA OR REGULAR')) or site.land_classification
                site.major_land_use = _clean(row.get('MAJOR LAND-USE LOCATION (Name of Watershed,PA or NA)')) or site.major_land_use
                site.contact_person = _clean(row.get('NAME OF GROUP CONTACT PERSON OF THE PARTNER GROUP')) or site.contact_person
                site.component = _clean(row.get('COMPONENT')) or site.component
                site.commodity = _clean(row.get('COMMODITY (if mixed,specify all commodities within the contracted Site)')) or site.commodity
                if is_new_site:
                    db.session.add(site)
                    db.session.flush()
                    sites_created += 1
                else:
                    sites_updated += 1

                # --- reforestation record (seedlings + survival rate) ---
                target_qty = _to_int(row.get('NO. OF SEEDLINGS TO BE PLANTED'))
                if target_qty:
                    actual_qty = _to_int(row.get('NO. OF SEEDLINGS PLANTED'))
                    existing_record = _imported_planting(
                        site, placeholder_tree.tree_id, date_executed,
                        target_qty, actual_qty, was_undated)

                    if not existing_record:
                        record = ReforestationRecord(
                            site_id=site.site_id,
                            tree_id=placeholder_tree.tree_id,
                            date_planted=date_executed,
                            date_planted_unknown=date_executed is None,
                            target_quantity=target_qty,
                            actual_quantity_planted=actual_qty,
                            survival_rate=_to_percent(row.get('SURVIVAL RATE ON THE 3RD YEAR')),
                            date_validated=_parse_date(
                                row.get('DATE OF PERFORMANCE VALIDATION REPORT (IAC REPORT)')
                            )
                        )
                        db.session.add(record)
                        records_created += 1

                db.session.commit()  # save THIS row's work now, before moving to the next row

            except Exception as e:
                db.session.rollback()  # undo just this row's half-done work, keep session usable
                rows_skipped += 1
                if len(error_samples) < 5:
                    error_samples.append(f"Sheet '{sheet_name}' row {idx + 4}: {e}")
                continue

    log_action('import_dataset', 'dataset', None,
               f"Imported '{uploaded_file.filename}': "
               f"{len(sheets_processed)} sheet(s), "
               f"{sites_created} site(s) created, "
               f"{sites_updated} updated, {records_created} record(s), "
               f"{rows_skipped} row(s) skipped",
               commit=True)    
    
    db.session.commit()

    flash(
        f"Import done. Sheets processed: {', '.join(sheets_processed) or 'none'}. "
        f"Sites created: {sites_created}, updated: {sites_updated}. "
        f"Reforestation records created: {records_created}. Rows skipped: {rows_skipped}.",
        "success"
    )
    if sheets_ignored:
        flash(
            f"Ignored (not contract-profile format): {', '.join(sheets_ignored)}",
            "warning"
        )
    if error_samples:
        flash("Sample issues: " + " | ".join(error_samples), "warning")

    return redirect(url_for('admin.reference_dataset'))


NEEDS_ACTION = ('Submitted', 'Under Review')
# Closed requests: decided, or withdrawn when the member left (Cancelled).
FINISHED = ('Approved', 'Rejected', 'Cancelled')


def _request_groups(requests, status_filter):
    """The Review Requests groups, in page order.

    Needs your action (open), At organization (read-only, collapsed),
    Finished (collapsed, newest decision first, by month). A group is
    left out when the filter cannot contain it; a group the filter does
    contain is shown even when empty ("Nothing here.").
    """
    def when(r):
        return r.date_reviewed or r.date_submitted

    needs = [r for r in requests if r.status in NEEDS_ACTION]
    at_org = [r for r in requests if r.status in AT_ORGANIZATION]
    finished = sorted((r for r in requests if r.status in FINISHED),
                      key=lambda r: when(r) or datetime.min, reverse=True)
    # the shared date-group headers, by decision day (timeutil.group_by_day)
    months = [{'label': g['label'], 'rows': g['items']}
              for g in group_by_day(finished, when)]

    show_all = not status_filter or status_filter == 'all'
    groups = []
    if show_all or status_filter == 'Pending':
        groups.append({'key': 'needs', 'title': 'Needs your action',
                       'open': True, 'count': len(needs),
                       'months': [{'label': None, 'rows': needs}]})
    if show_all or status_filter == 'At organization':
        groups.append({'key': 'org', 'title': 'At organization',
                       'note': 'Read-only: the organization is deciding.',
                       'open': status_filter == 'At organization',
                       'count': len(at_org),
                       'months': [{'label': None, 'rows': at_org}]})
    if show_all or status_filter in ('Finished',) + FINISHED:
        groups.append({'key': 'finished', 'title': 'Finished',
                       'open': status_filter in ('Finished',) + FINISHED,
                       'count': len(finished), 'months': months})
    return groups


@admin_bp.route('/requests')
@admin_required
def review_requests():
    """
    Requests awaiting review, newest first.

    An admin sees only requests from barangays inside their CENRO. A
    superadmin sees all of them. Request has a location_id, so the scope
    is applied through a join on Location.municipality.
    """
    # approval is a CENRO function; the province observes outcomes
    if current_cenro() is None:
        flash("Request and report review is a CENRO function.", "warning")
        return redirect(url_for('admin.provincial_overview'))
    status_filter = request.args.get('status', 'all')
    munis = allowed_municipalities()

    def base():
        """A scoped query. Used for the table and every count, so the
        chips can never disagree with the rows."""
        q = Request.query
        if munis is not None:
            q = (
                q.join(Location, Request.location_id == Location.location_id)
                 .filter(Location.municipality.in_(munis))
            )
        return q

    query = base()

    if status_filter == 'all':
        pass
    elif status_filter == 'Pending':
        query = query.filter(Request.status.in_(NEEDS_ACTION))
    elif status_filter == 'Finished':
        query = query.filter(Request.status.in_(FINISHED))
    elif status_filter == 'At organization':
        # read-only for the CENRO: the organization is deciding
        query = query.filter(Request.status.in_(AT_ORGANIZATION))
    elif status_filter:
        query = query.filter(Request.status == status_filter)

    all_requests = query.order_by(Request.date_submitted.desc()).all()

    # Filter menu: (value, label, count). 'Pending' stays the stored value
    # of "Needs action" so old links keep working.
    counts = {
        'Pending': base().filter(Request.status.in_(NEEDS_ACTION)).count(),
        'At organization': base().filter(
            Request.status.in_(AT_ORGANIZATION)).count(),
        'Finished': base().filter(Request.status.in_(FINISHED)).count(),
        'Cancelled': base().filter(Request.status == 'Cancelled').count(),
    }
    filter_labels = {'Pending': 'Needs action',
                     'At organization': 'At organization',
                     'Finished': 'Finished',
                     'Approved': 'Approved', 'Rejected': 'Rejected',
                     'Cancelled': 'Cancelled (withdrawn)'}

    return render_template(
        'Requestsadmin.html',
        active_page='review_requests',
        all_requests=all_requests,
        groups=_request_groups(all_requests, status_filter),
        filter_labels=filter_labels,
        counts=counts,
        total_count=base().count(),
        status_filter=status_filter,
        scope=scope_label(),
    )

@admin_bp.route('/requests/<int:request_id>/review', methods=['POST'])
@admin_required
def review_request(request_id):
    # approval is a CENRO function; the province observes outcomes
    if current_cenro() is None:
        flash("Request and report review is a CENRO function.", "warning")
        return redirect(url_for('admin.provincial_overview'))
    req = Request.query.get_or_404(request_id)

    # a direct POST must respect jurisdiction too. Without this an admin
    # could act on a request they cannot see.
    munis = allowed_municipalities()
    if munis is not None:
        if not req.location or req.location.municipality not in munis:
            flash("That request is outside your CENRO jurisdiction.",
                  "danger")
            return redirect(url_for('admin.review_requests'))

    new_status = (request.form.get('status') or '').strip()
    # ... rest of the function unchanged ...
    note = (request.form.get('review_note') or '').strip()

    problem = cenro_problem(req, new_status)
    if problem:
        flash(problem, "danger")
        return redirect(url_for('admin.review_requests'))

    if new_status == 'Rejected' and not note:
        flash("Give a reason when rejecting a request.", "danger")
        return redirect(url_for('admin.review_requests'))

    # Once a site exists its status can still move, with three limits: a
    # closed site stays closed, a published site is an official record so
    # its request stays Approved, and a request cannot go back to Submitted.
    # Rejecting while the site is still temporary closes the site.
    site = req.created_site
    if site is not None:
        stop = None
        if site.site_status == NOT_SUITABLE:
            stop = (f"The site for request #{req.request_id} is closed, so "
                    "its status can no longer change.")
        elif site.boundary_published and new_status != 'Approved':
            stop = (f"Request #{req.request_id} has an official site "
                    f"({site.site_name}), so it must stay Approved.")
        elif new_status == 'Submitted':
            stop = (f"Request #{req.request_id} already has a site, so it "
                    "cannot go back to Submitted.")
        if stop:
            flash(stop, "danger")
            return redirect(url_for('admin.review_request_detail',
                                    request_id=req.request_id))
        if new_status == 'Rejected':
            close_site(site, f"request #{req.request_id} was rejected.",
                       session.get('user_id'))

    old_status = req.status
    req.status = new_status
    req.review_note = note or None
    req.reviewed_by = session.get('user_id')
    req.date_reviewed = manila_now()

    where = "your requested site"
    if req.location:
        where = f"{req.location.barangay}, {req.location.municipality}"

    message = f"Your reforestation request for {where} is now {new_status}."
    if note:
        message += f" Note: {note}"

    actor = session.get('user_id')
    told = notify([req.user_id], message, 'Request Update', actor_id=actor,
                  request_id=req.request_id)
    # the organization's leaders hear the decision (milestones only)
    if new_status in ('Approved', 'Rejected'):
        who = req.requester.username if req.requester else "A member"
        notify(active_leader_ids(req.organization_id),
               f"{who}'s request for {where} was {new_status.lower()} by "
               "the CENRO.", 'Request Update', actor_id=actor, exclude=told,
               request_id=req.request_id)

    log_action('review_request', 'request', req.request_id,
               f"Marked {new_status} (was {old_status})"
               + (f": {note}" if note else ""))

    db.session.commit()

    # After the commit: the decision stands whether or not the email
    # goes out, and a slow mail server must not hold the record open.
    _email_request_status(req, new_status, note)

    flash(f"Request #{req.request_id} marked {new_status}.", "success")
    return redirect(url_for('admin.review_requests'))


def _email_request_status(req, status, note):
    """
    Tell the requester by email, alongside the in-app notification.

    Requesters are often residents who rarely sign in, so the email is how
    most of them hear the outcome. It goes to the account's address, with
    the contact person on the form copied in when that is someone else.
    """
    requester = req.requester
    to = requester.email_address if requester else None
    contact = (req.contact_email or '').strip().lower()
    if not to and not contact:
        return
    where = (f"{req.location.barangay}, {req.location.municipality}"
             if req.location else "your requested site")
    send_template(
        'request_status',
        to=to or contact,
        cc=contact if to and contact != (to or '').lower() else None,
        subject=f"Your reforestation request is now {status}",
        name=req.contact_name or (requester.username if requester else "there"),
        status=status,
        note=note,
        request_id=req.request_id,
        request_type=req.request_type,
        where=where,
        requests_url=email_link('dashboard.requests_page'),
    )

"""
DATASET PREVIEW - dry run before import

PASTE AT THE BOTTOM OF: app/routes/admin.py

WHAT THIS DOES
--------------
Parses the uploaded Excel exactly as the importer would, but writes
nothing. Returns what WOULD happen so the admin can check before
committing.

WHY IT MATTERS
--------------
The current importer accepts any text in the BARANGAY column. A section
header in the source file became a real 25-hectare site attached to a
location that does not exist, and it counted toward municipal totals
until it was found by accident.

The preview flags those rows before they reach the database.

NO TEMPORARY STORAGE
--------------------
The file is parsed and discarded. The browser still holds it in the file
input, so confirming submits the same file to the existing import route.
Nothing is written to disk or session.
"""

import re

# ======================================================================
# PASTE FROM HERE
# ======================================================================


@admin_bp.route('/reference-dataset/preview', methods=['POST'])
@superadmin_required
def preview_denr_data():
    """
    Dry run. Reports what an import would do. Writes nothing.
    """
    uploaded_file = request.files.get('excel_file')

    if not uploaded_file or uploaded_file.filename == '':
        return jsonify({"ok": False, "error": "No file selected."}), 400

    if not uploaded_file.filename.lower().endswith(('.xlsx', '.xls')):
        return jsonify({"ok": False, "error": "File must be .xlsx or .xls"}), 400

    try:
        xl = pd.ExcelFile(uploaded_file)
    except Exception as e:
        return jsonify({"ok": False, "error": f"Could not read file: {e}"}), 400

    # every barangay with map data, indexed by normalised municipality +
    # barangay. An empty copy left by an earlier import (no elevation, so
    # no site characteristics) does not count: otherwise the warning
    # disappears the second time the same file is previewed, while the
    # barangay is still missing from the map.
    known = set()
    for loc in Location.query.filter(Location.elevation_m.isnot(None)):
        known.add(place_key(loc.municipality, loc.barangay))

    # site codes already in the database - these will be UPDATED not created
    existing_codes = {
        s.site_code for s in Site.query.filter(Site.site_code.isnot(None)).all()
    }

    sheets = []
    total_rows = 0
    would_create = 0
    would_update = 0
    would_skip = 0

    unmatched = {}        # (muni, brgy) -> row count
    duplicate_codes = {}  # site_code -> row count within this file
    samples = []

    for sheet_name in xl.sheet_names:
        try:
            df = xl.parse(sheet_name, header=2)
        except Exception as e:
            sheets.append({
                "name": sheet_name,
                "used": False,
                "reason": f"could not parse: {e}",
                "rows": 0,
            })
            continue

        df.columns = [str(c).strip() for c in df.columns]

        if not _is_denr_contract_sheet(df.columns):
            sheets.append({
                "name": sheet_name,
                "used": False,
                "reason": "no contract-profile headers on row 3",
                "rows": len(df),
            })
            continue

        sheet_rows = 0

        for idx, row in df.iterrows():
            municipality = _clean(row.get('MUNICIPALITY'))
            barangay = _clean(row.get('BARANGAY'))
            site_code = _clean(row.get('SITE CODE'))

            if not municipality or not barangay:
                would_skip += 1
                continue

            sheet_rows += 1
            total_rows += 1

            # the same rule the import uses, so "known" here means reused there
            key = place_key(municipality, barangay)
            is_known = key in known

            if not is_known:
                label = f"{barangay}, {municipality}"
                unmatched[label] = unmatched.get(label, 0) + 1

            if site_code:
                if site_code in existing_codes:
                    would_update += 1
                else:
                    would_create += 1
                    existing_codes.add(site_code)
                duplicate_codes[site_code] = duplicate_codes.get(site_code, 0) + 1
            else:
                would_create += 1

            if len(samples) < 8:
                samples.append({
                    "sheet": sheet_name,
                    "row": idx + 4,          # header on row 3, pandas is 0-based
                    "municipality": municipality,
                    "barangay": barangay,
                    "site_code": site_code or "—",
                    "site_name": _clean(row.get('SITE NAME')) or "—",
                    "area": _clean(row.get('AREA (HAS.)')) or "—",
                    "known_location": is_known,
                })

        sheets.append({
            "name": sheet_name,
            "used": True,
            "reason": "",
            "rows": sheet_rows,
        })

    repeats = {k: v for k, v in duplicate_codes.items() if v > 1}

    warnings = []

    if unmatched:
        n = sum(unmatched.values())
        warnings.append({
            "level": "danger",
            "title": f"{n} row(s) name a barangay that is not in the map data",
            "detail": (
                "These rows will be placed on a barangay with no coordinates "
                "and no site characteristics (an earlier import may already "
                "have added it as an empty copy). Their sites will not appear "
                "on the map and will not receive species recommendations. "
                "Check for spelling differences, or for section headers that "
                "are not barangay names."
            ),
            "items": [f"{k} ({v} row{'s' if v > 1 else ''})"
                      for k, v in sorted(unmatched.items(),
                                         key=lambda x: -x[1])][:15],
        })

    if repeats:
        warnings.append({
            "level": "warning",
            "title": f"{len(repeats)} site code(s) appear more than once in this file",
            "detail": (
                "Site code is unique, so later rows overwrite earlier ones. "
                "Only the last occurrence will survive."
            ),
            "items": [f"{k} ({v} rows)" for k, v in
                      sorted(repeats.items(), key=lambda x: -x[1])][:15],
        })

    if would_update:
        warnings.append({
            "level": "info",
            "title": f"{would_update} existing site(s) will be overwritten",
            "detail": (
                "These site codes already exist. Their current values will be "
                "replaced by whatever is in this file."
            ),
            "items": [],
        })

    if not total_rows:
        warnings.append({
            "level": "danger",
            "title": "No importable rows found",
            "detail": (
                "No sheet had the expected headers on row 3, or every row was "
                "missing a municipality or barangay."
            ),
            "items": [],
        })

    return jsonify({
        "ok": True,
        "filename": uploaded_file.filename,
        "sheets": sheets,
        "summary": {
            "total_rows": total_rows,
            "would_create": would_create,
            "would_update": would_update,
            "would_skip": would_skip,
            "unmatched_rows": sum(unmatched.values()),
        },
        "warnings": warnings,
        "samples": samples,
    })


# ======================================================================
# admin side reforestation monitoring/ reports
# 
# ======================================================================


@admin_bp.route('/reports')
@admin_required
def review_reports():
    """
    Monitoring reports awaiting review.

    Reports carry a site_id, and Site carries the CENRO the DENR
    importer recorded, so the scope is applied directly on Site.cenro.
    """
    # approval is a CENRO function; the province observes outcomes
    if current_cenro() is None:
        flash("Request and report review is a CENRO function.", "warning")
        return redirect(url_for('admin.provincial_overview'))
    status_filter = request.args.get('status', 'Pending')
    cenro = current_cenro()

    def base():
        q = MonitoringReport.query
        if cenro is not None:
            q = (
                q.join(Site, MonitoringReport.site_id == Site.site_id)
                 .filter(Site.cenro == cenro)
            )
        return q

    query = base()
    if status_filter and status_filter != 'all':
        query = query.filter(MonitoringReport.approval_status == status_filter)

    reports = query.order_by(MonitoringReport.submitted_at.desc()).all()

    counts = {
        'Pending': base().filter(
            MonitoringReport.approval_status == 'Pending').count(),
        'Approved': base().filter(
            MonitoringReport.approval_status == 'Approved').count(),
        'Rejected': base().filter(
            MonitoringReport.approval_status == 'Rejected').count(),
    }

    return render_template(
        'Reportsadmin.html',
        active_page='review_reports',
        reports=reports,
        counts=counts,
        total_count=base().count(),
        status_filter=status_filter,
        scope=scope_label(),
    )
 
@admin_bp.route('/reports/<int:report_id>')
@admin_required
def review_report_detail(report_id):
    """Full preview of one report before deciding on it."""
    # approval is a CENRO function; the province observes outcomes
    if current_cenro() is None:
        flash("Request and report review is a CENRO function.", "warning")
        return redirect(url_for('admin.provincial_overview'))
    report = MonitoringReport.query.get_or_404(report_id)

    cenro = current_cenro()
    if cenro is not None and report.site and report.site.cenro != cenro:
        flash("That report is outside your CENRO jurisdiction.", "danger")
        return redirect(url_for('admin.review_reports'))

    plot_photos = [p for p in report.photos if p.photo_type == 'plot']
    boundary_photos = [p for p in report.photos if p.photo_type == 'boundary']

    return render_template(
        'Reportdetail.html',
        active_page='review_reports',
        report=report,
        plots=sorted(report.plots, key=lambda p: p.plot_number),
        plot_photos=plot_photos,
        boundary_photos=boundary_photos,
        can_review=True,
    )
 
 
@admin_bp.route('/reports/<int:report_id>/review', methods=['POST'])
@admin_required
def review_report(report_id):
    # approval is a CENRO function; the province observes outcomes
    if current_cenro() is None:
        flash("Request and report review is a CENRO function.", "warning")
        return redirect(url_for('admin.provincial_overview'))
    report = MonitoringReport.query.get_or_404(report_id)

    cenro = current_cenro()
    if cenro is not None and report.site and report.site.cenro != cenro:
        flash("That report is outside your CENRO jurisdiction.", "danger")
        return redirect(url_for('admin.review_reports'))

    new_status = (request.form.get('status') or '').strip()
    note = (request.form.get('review_note') or '').strip()
    # update_boundary = request.form.get('update_boundary') == 'yes'
 
    if new_status not in {'Pending', 'Approved', 'Rejected'}:
        flash("Invalid status.", "danger")
        return redirect(url_for('admin.review_report_detail',
                                report_id=report_id))
 
    if new_status == 'Rejected' and not note:
        flash("Give a reason when rejecting a report.", "danger")
        return redirect(url_for('admin.review_report_detail',
                                report_id=report_id))
 
    report.approval_status = new_status
    report.review_note = note or None
    report.reviewed_by = session.get('user_id')
    report.date_reviewed = manila_now()
 
    if new_status == 'Approved':
        # survival data is CENRO's call and takes effect immediately.
        # An unknown rate (no planted figure) leaves the record as it
        # is: it says nothing new, and must not wipe a real figure.
        record = ReforestationRecord.query.get(report.record_id)
        if record and report.survival_rate is not None:
            record.survival_rate = report.survival_rate
            record.date_validated = report.monitoring_date

        # the boundary does not. It is queued for provincial review,
        # because publishing a site boundary changes what every user of
        # the map sees.
        if report.boundary_geojson:
            report.publication_status = 'Pending Publication'

        # Tell the account that can actually act on it.
        #
        # A boundary waiting for publication is only actionable by a
        # provincial administrator - role 'admin' with no CENRO.
        # publications() refuses superadmin, which is MIS rather than
        # PENRO, so sending the notice there left the publication queue
        # filling up with nobody told about it.
        #
        # An approval with no boundary is oversight information, not a
        # task, so that one still goes to superadmin.
        if report.boundary_geojson:
            # provincial admins, or superadmins when there are none
            recipients = boundary_publishers()
            message = (
                f"Boundary awaiting publication: "
                f"{report.site.site_name if report.site else 'a site'} "
                f"({report.captured_area_ha} ha captured)."
            )
        else:
            recipients = User.query.filter_by(
                role='superadmin', is_active=True
            ).all()
            message = (
                f"Monitoring report #{report.report_id} was approved."
            )

        for u in recipients:
            db.session.add(Notification(
                user_id=u.user_id,
                notification_type='Report',
                message=message,
                report_id=report.report_id,
                is_read=False,
            ))

    elif new_status == 'Rejected':
        # a rejected report cannot be published later
        report.publication_status = 'Not Applicable'

    where = (
        f"{report.site.location.barangay}, {report.site.location.municipality}"
        if report.site and report.site.location else "the site"
    )
 
    message = (
        f"Your monitoring report for {where} was {new_status.lower()}."
    )
    if note:
        message += f" Note: {note}"
 
    db.session.add(Notification(
        user_id=report.user_id,
        notification_type='Report',
        message=message,
        report_id=report.report_id,
        is_read=False,
    ))

    log_action('review_report', 'monitoring_report', report.report_id,
               f"Marked {new_status} "
               f"(survival {survival_text(report.survival_rate)})"
               + (f": {note}" if note else ""))

    db.session.commit()
 
    flash(f"Report #{report.report_id} marked {new_status}.", "success")
    return redirect(url_for('admin.review_reports'))
 
@admin_bp.route('/publications')
@admin_required
def publications():
    """
    Boundaries validated by a CENRO and awaiting provincial publication.

    Publishing makes a boundary visible on the map to every user, so it
    is deliberately a separate decision from approving the field work.
    """
    # superadmin is MIS, not PENRO. current_cenro() returns None for
    # both, so the province-wide check below cannot tell them apart -
    # this has to come first.
    if session.get('role') == 'superadmin':
        flash("That is an operational function, not a system one.", "warning")
        return redirect(url_for('admin.user_management'))

    # publishing a boundary changes the official record province-wide
    if current_cenro() is not None:
        flash("Boundary publication is a provincial function.", "danger")
        return redirect(url_for('admin.provincial_overview'))
    status_filter = request.args.get('status', 'Pending Publication')

    # Boundaries come from two kinds of field work: monitoring reports and
    # site visits (app/routes/visits.py). Both are listed together, newest
    # decision first, and publish through the same steps.
    def report_query():
        return MonitoringReport.query.filter(
            MonitoringReport.approval_status == 'Approved',
            MonitoringReport.boundary_geojson.isnot(None),
        )

    def visit_query():
        return SiteVisit.query.filter(
            SiteVisit.status == 'Approved',
            SiteVisit.finding == 'Suitable',
            SiteVisit.boundary_geojson.isnot(None),
        )

    # Everything a card shows comes with the list, not one query per card.
    reports = report_query().options(
        selectinload(MonitoringReport.photos),
        joinedload(MonitoringReport.officer),
        joinedload(MonitoringReport.reviewer),
        joinedload(MonitoringReport.site).joinedload(Site.location),
    )
    visits = visit_query().options(
        selectinload(SiteVisit.photos),
        joinedload(SiteVisit.officer),
        joinedload(SiteVisit.reviewer),
        joinedload(SiteVisit.site).joinedload(Site.location),
    )
    if status_filter:
        reports = reports.filter(MonitoringReport.publication_status == status_filter)
        visits = visits.filter(SiteVisit.publication_status == status_filter)

    items = [_publication_item(r) for r in reports] + \
            [_publication_item(v) for v in visits]
    items.sort(key=lambda i: i['date_reviewed'] or datetime.min, reverse=True)

    def count(status):
        return (report_query().filter(
                    MonitoringReport.publication_status == status).count()
                + visit_query().filter(
                    SiteVisit.publication_status == status).count())

    counts = {
        'Pending Publication': count('Pending Publication'),
        'Published': count('Published'),
        'Returned': count('Returned'),
        'Declined': count('Declined'),
    }

    published_sites = Site.query.filter_by(boundary_published=True).count()

    return render_template(
        'Publications.html',
        active_page='publications',
        items=items,
        counts=counts,
        status_filter=status_filter,
        published_sites=published_sites,
    )


def _publication_item(source):
    """One card on Boundary Publications, from a report or a site visit,
    with the same keys either way so the template needs no branches."""
    is_visit = isinstance(source, SiteVisit)
    corners = [p for p in source.photos if p.photo_type == 'boundary']
    if is_visit:
        label = f"Site visit #{source.visit_id}"
        detail_url = url_for('visits.visit_detail', visit_id=source.visit_id)
        action_url = url_for('visits.publish_visit_boundary', visit_id=source.visit_id)
        key = f"v{source.visit_id}"
    else:
        label = f"Report #{source.report_id}"
        detail_url = url_for('admin.review_report_detail', report_id=source.report_id)
        action_url = url_for('admin.publish_boundary', report_id=source.report_id)
        key = f"r{source.report_id}"
    return {
        'key': key,
        'label': label,
        'kind': 'Site visit' if is_visit else 'Monitoring report',
        'detail_url': detail_url,
        'action_url': action_url,
        'site': source.site,
        'officer': source.officer,
        'reviewer': source.reviewer,
        'date_reviewed': source.date_reviewed,
        'field_date': source.field_date,
        'captured_area_ha': source.captured_area_ha,
        'area_difference_pct': source.area_difference_pct,
        # a visit records no survival; a report's may be unknown
        'survival': None if is_visit else source.survival_rate,
        'show_survival': not is_visit,
        'corners_flagged': sum(1 for p in corners if p.flags),
        'corners_total': len(corners),
        'publication_status': source.publication_status,
        'publication_note': source.publication_note,
        'boundary_geojson': source.boundary_geojson,
    }


@admin_bp.route('/publications/<int:report_id>/publish', methods=['POST'])
@admin_required
def publish_boundary(report_id):
    """
    Publish or decline a captured boundary.

    Publishing writes the polygon onto the Site and marks it visible.
    Declining leaves the report intact but keeps the boundary off the
    map.
    """
    # superadmin is MIS, not PENRO. current_cenro() returns None for
    # both, so the province-wide check below cannot tell them apart -
    # this has to come first.
    if session.get('role') == 'superadmin':
        flash("That is an operational function, not a system one.", "warning")
        return redirect(url_for('admin.user_management'))

    # publishing a boundary changes the official record province-wide
    if current_cenro() is not None:
        flash("Boundary publication is a provincial function.", "danger")
        return redirect(url_for('admin.provincial_overview'))
    report = MonitoringReport.query.get_or_404(report_id)

    action = (request.form.get('action') or '').strip()
    note = (request.form.get('publication_note') or '').strip()

    if action not in PUBLICATION_ACTIONS:
        flash("Invalid action.", "danger")
        return redirect(url_for('admin.publications'))

    if report.approval_status != 'Approved':
        flash("Only CENRO-approved reports can be published.", "danger")
        return redirect(url_for('admin.publications'))

    if not report.boundary_geojson or not report.site:
        flash("This report has no captured boundary.", "danger")
        return redirect(url_for('admin.publications'))

    if action == 'return' and not note:
        flash("Give the reason for returning the boundary to the CENRO.", "danger")
        return redirect(url_for('admin.publications'))

    problem = publication_problem(report, action)
    if problem:
        flash(problem, "danger")
        return redirect(url_for('admin.publications'))

    site = report.site
    # the same steps a site visit's boundary goes through
    msg = apply_publication(report, action, note, session.get('user_id'),
                            manila_now())

    # tell the officer and the reviewing admin
    recipients = {report.user_id}
    if report.reviewed_by:
        recipients.add(report.reviewed_by)
    if action == 'return' and site:
        recipients |= cenro_admin_ids(site)      # the CENRO redoes it

    for uid in recipients:
        db.session.add(Notification(
            user_id=uid,
            notification_type='Report',
            message=(
                f"{msg}"
                + (f" Note: {note}" if note and action != 'return' else "")
            ),
            report_id=report.report_id,
            is_read=False,
        ))

    log_action('publish_boundary', 'site',
               site.site_id if site else None,
               f"{action.title()} boundary for "
               f"{site.site_name if site else 'unknown site'} "
               f"({report.captured_area_ha} ha)"
               + (f": {note}" if note else ""))    

    db.session.commit()
    flash(msg, "success")
    return redirect(url_for('admin.publications'))

@admin_bp.route('/requests/<int:request_id>')
@admin_required
def review_request_detail(request_id):
    """
    Full view of one request, with its attached documents.

    The jurisdiction check is repeated here because a list filter does
    not prevent someone typing the URL directly.
    """
    # approval is a CENRO function; the province observes outcomes
    if current_cenro() is None:
        flash("Request and report review is a CENRO function.", "warning")
        return redirect(url_for('admin.provincial_overview'))
    req = Request.query.get_or_404(request_id)

    munis = allowed_municipalities()
    if munis is not None:
        if not req.location or req.location.municipality not in munis:
            flash("That request is outside your CENRO jurisdiction.",
                  "danger")
            return redirect(url_for('admin.review_requests'))

    # any other requests from the same barangay, for context
    related = []
    if req.location:
        related = (
            Request.query
            .filter(Request.location_id == req.location_id,
                    Request.request_id != req.request_id)
            .order_by(Request.date_submitted.desc())
            .limit(5).all()
        )

    # sites already in that barangay
    existing_sites = []
    if req.location:
        existing_sites = Site.query.filter_by(
            location_id=req.location_id
        ).all()

    # The requester's pin and drawn area, over the barangay outline.
    site_boundary = boundary_dict(req.boundary_geojson)
    barangay_geometry = None
    if req.location and (req.latitude is not None or site_boundary):
        barangay_geometry = _load_barangay_geometry(
            req.location.municipality, req.location.barangay)

    return render_template(
        'Requestdetail.html',
        active_page='review_requests',
        req=req,
        rv=request_view(req),
        timeline=build_timeline(req),
        related=related,
        existing_sites=existing_sites,
        site_boundary=site_boundary,
        barangay_geometry=barangay_geometry,
        site_request_types=SITE_REQUEST_TYPES,
        created_site=req.created_site,
    )


# ======================================================================
# creating a reforestation site from an approved request
# ======================================================================

SITE_ZONE_CHOICES = ('Production', 'Protection')


def _request_for_site_creation(request_id):
    """
    The request, if the current admin may create a site from it.

    Returns (req, None) when allowed, or (None, redirect) when not. Every
    refusal is checked on POST as well as GET, because a form can be
    posted without the page that shows the button.
    """
    if current_cenro() is None:
        flash("Creating a site from a request is a CENRO function.", "warning")
        return None, redirect(url_for('admin.provincial_overview'))

    req = Request.query.get_or_404(request_id)
    back = redirect(url_for('admin.review_request_detail',
                            request_id=request_id))

    munis = allowed_municipalities()
    if munis is not None and (
            not req.location or req.location.municipality not in munis):
        flash("That request is outside your CENRO jurisdiction.", "danger")
        return None, redirect(url_for('admin.review_requests'))

    if req.status not in ('Under Review', 'Approved'):
        flash("Mark the request Under Review before creating a temporary "
              "site from it.", "warning")
        return None, back

    if req.request_type not in SITE_REQUEST_TYPES:
        flash(f"A {req.request_type} request does not create a "
              "reforestation site.", "warning")
        return None, back

    if req.created_site is not None:
        flash("A site was already created from this request: "
              f"{req.created_site.site_name}.", "info")
        return None, back

    if req.location is None:
        flash("This request has no barangay, so a site cannot be placed.",
              "danger")
        return None, back

    return req, None


def _parse_iso_date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


@admin_bp.route('/requests/<int:request_id>/create-site',
                methods=['GET', 'POST'])
@admin_required
def create_site_from_request(request_id):
    """
    Turn a request under review into a temporary site, and send an officer.

    The site comes first so a field officer has something to visit: the
    visit is what shows whether the request should be approved. A person
    does this, not a status button, because a request does not carry
    everything a site needs (a name, an organisation, a planting date).
    Approved requests with no site yet can still use this.

    The site stays temporary, hidden from the public and left out of the
    official figures, until its request is approved and its boundary
    published.

    Created:
      - a Site in the request's barangay, under this admin's CENRO,
        linked back to the request through source_request_id
      - a ReforestationRecord holding the target seedlings. Monitoring
        reports are refused for a site without one, so without it the
        site could never receive a GPS boundary.
      - a VisitAssignment for the chosen field officer, who is notified
        and emailed. Later visits are assigned from the site's visits page.

    The organisation list works like sign-up: only organisations with a
    site in this barangay, plus the requester's own. A new one can be typed.

    Not copied: the requester's drawn area. It stays on the request and
    shows on site pages as a proposed area until the province publishes a
    GPS boundary. Site.boundary_geojson is left empty, so the first GPS
    capture fills it exactly as it does for any other site.
    """
    req, stop = _request_for_site_creation(request_id)
    if stop is not None:
        return stop

    requester_org = req.requester.organization if req.requester else None
    today = datetime.now(ZoneInfo("Asia/Manila")).date()

    defaults = {
        "site_name": (f"{req.location.barangay}, {req.location.municipality} "
                      "Reforestation Site"),
        "site_code": "",
        "organization_id": (str(requester_org.organization_id)
                            if requester_org else ""),
        "new_organization": "",
        "area_size_ha": (f"{req.proposed_area_ha:g}"
                         if req.proposed_area_ha else ""),
        "date_established": today.isoformat(),
        "zone_type": "",
        "target_seedlings": (str(req.estimated_seedlings)
                             if req.estimated_seedlings else ""),
        "date_planted": today.isoformat(),
        "contact_person": req.contact_name or (req.requester.username
                                               if req.requester else ""),
        "officer_id": "",
        "visit_type": VISIT_TYPES[0],
        "target_date": "",
        "assignment_note": "",
    }

    organizations = (
        Organization.query
        .join(Site, Site.organization_id == Organization.organization_id)
        .filter(Site.location_id == req.location_id)
        .distinct()
        .order_by(Organization.organization_name)
        .all()
    )
    if requester_org and requester_org not in organizations:
        organizations.insert(0, requester_org)
    officers = officers_for(current_cenro())

    def render(form):
        return render_template(
            'Createsite.html',
            active_page='review_requests',
            req=req,
            form=form,
            organizations=organizations,
            requester_org=requester_org,
            zone_choices=SITE_ZONE_CHOICES,
            officers=officers,
            visit_types=VISIT_TYPES,
            today=today.isoformat(),
            attachments=req.attachments,
        )

    if request.method == 'GET':
        return render(defaults)

    form = {k: (request.form.get(k) or '').strip() for k in defaults}
    errors = []

    site_name = form['site_name']
    if not site_name:
        errors.append("Enter a site name.")
    elif len(site_name) > 150:
        errors.append("The site name can be 150 characters at most.")

    site_code = form['site_code'] or None
    if site_code:
        if len(site_code) > 50:
            errors.append("The site code can be 50 characters at most.")
        elif Site.query.filter_by(site_code=site_code).first():
            errors.append(f"Site code {site_code} is already used by "
                          "another site.")

    try:
        area = float(form['area_size_ha'])
        if not area > 0:
            raise ValueError
    except ValueError:
        area = None
        errors.append("Enter the site area in hectares, greater than zero.")

    try:
        target = int(form['target_seedlings'])
        if target <= 0:
            raise ValueError
    except ValueError:
        target = None
        errors.append("Enter the target seedlings as a whole number "
                      "greater than zero.")

    date_established = _parse_iso_date(form['date_established'])
    if date_established is None:
        errors.append("Enter a valid date established.")

    date_planted = _parse_iso_date(form['date_planted'])
    if date_planted is None:
        errors.append("Enter a valid planned planting date.")

    zone = form['zone_type'] or None
    if zone and zone not in SITE_ZONE_CHOICES:
        errors.append("Choose a zone from the list.")

    new_org_name = form['new_organization']
    organization = None
    if new_org_name:
        if len(new_org_name) > 150:
            errors.append("The organisation name can be 150 characters "
                          "at most.")
    elif form['organization_id'].isdigit():
        organization = next(
            (o for o in organizations
             if o.organization_id == int(form['organization_id'])), None)
        if organization is None:
            errors.append("Choose an organisation registered in this "
                          "barangay, or type the name of a new one.")
    else:
        errors.append("Choose an organisation, or type the name of a new "
                      "one.")

    if len(form['contact_person']) > 120:
        errors.append("The contact person can be 120 characters at most.")

    # the field officer sent to the site, checked against a site of this
    # CENRO (it does not exist yet, so a stand-in carries the two fields read)
    target_date = _parse_iso_date(form['target_date'])
    problem = assignment_problem(
        Site(cenro=current_cenro(), site_status='Active'),
        int(form['officer_id']) if form['officer_id'].isdigit() else None,
        form['visit_type'], target_date, today)
    if problem:
        errors.append(problem)

    if errors:
        for e in errors:
            flash(e, "danger")
        return render(form)

    try:
        if organization is None:
            organization = _get_or_create_organization(
                new_org_name, cenro=current_cenro())

        site = Site(
            location_id=req.location_id,
            organization_id=organization.organization_id,
            site_name=site_name,
            site_code=site_code,
            area_size_ha=area,
            date_established=date_established,
            site_status='Active',
            zone_type=zone,
            penro=DEFAULT_PROVINCE,
            # Sites are scoped by this column everywhere, so it must be
            # the creating office or its officers would never see it.
            cenro=current_cenro(),
            contact_person=form['contact_person'] or None,
            source_request_id=req.request_id,
        )
        db.session.add(site)
        db.session.flush()

        db.session.add(ReforestationRecord(
            site_id=site.site_id,
            tree_id=_get_placeholder_tree_specie().tree_id,
            date_planted=date_planted,
            target_quantity=target,
        ))

        where = f"{req.location.barangay}, {req.location.municipality}"
        db.session.add(Notification(
            user_id=req.user_id,
            notification_type='Request Update',
            request_id=req.request_id,
            message=(f"A field officer has been assigned to visit the site "
                     f"for your reforestation request in {where}."),
            is_read=False,
        ))

        assignment = assign_officer(
            site, int(form['officer_id']), form['visit_type'], target_date,
            form['assignment_note'], session.get('user_id'))

        log_action('create_site_from_request', 'site', site.site_id,
                   f"Created site '{site_name}' from request "
                   f"#{req.request_id}")
        db.session.commit()
    except IntegrityError:
        # The unique source_request_id or site_code caught a race: another
        # admin saved first. Nothing from this attempt is kept.
        db.session.rollback()
        flash("Nothing was saved. A site was just created from this request "
              "by someone else, or the site code was taken.", "danger")
        return redirect(url_for('admin.review_request_detail',
                                request_id=request_id))

    email_assignment(assignment)
    flash(f"Temporary site created: {site_name}. "
          f"{assignment.officer.username} was assigned the visit and told.",
          "success")
    return redirect(url_for('admin.review_request_detail',
                            request_id=request_id))

@admin_bp.route('/audit-log')
@superadmin_required
def audit_log():
    """
    System activity, newest first.

    Provincial oversight only. A CENRO administrator seeing the full log
    would see actions outside their jurisdiction, and an administrator
    able to read the record of their own actions is a weaker control.
    """
    action_filter = request.args.get('action', '')
    user_filter = request.args.get('user', '')
    days = request.args.get('days', '7')

    query = AuditLog.query

    if action_filter:
        query = query.filter(AuditLog.action == action_filter)

    if user_filter:
        query = query.filter(AuditLog.username == user_filter)

    if days and days != 'all':
        try:
            # naive, to compare like with like against the stored times
            cutoff = manila_now() - timedelta(
                days=int(days)
            )
            query = query.filter(AuditLog.created_at >= cutoff)
        except ValueError:
            pass

    entries = query.order_by(AuditLog.created_at.desc()).limit(500).all()

    # counts per action, for the filter chips
    action_counts = dict(
        db.session.query(AuditLog.action, func.count(AuditLog.log_id))
        .group_by(AuditLog.action)
        .order_by(func.count(AuditLog.log_id).desc())
        .all()
    )

    usernames = [
        u[0] for u in db.session.query(AuditLog.username)
        .filter(AuditLog.username.isnot(None))
        .distinct().order_by(AuditLog.username).all()
    ]

    failed_logins = AuditLog.query.filter_by(action='login_failed').count()

    return render_template(
        'Auditlog.html',
        active_page='audit_log',
        entries=entries,
        action_counts=action_counts,
        usernames=usernames,
        action_filter=action_filter,
        user_filter=user_filter,
        days=days,
        failed_logins=failed_logins,
        total=AuditLog.query.count(),
    )


# ======================================================================
# provincial oversight (PENRO)
#
# Read-only. The province observes; the CENRO that made a decision keeps
# it. Nothing on this page approves, rejects or edits anything.
# ======================================================================

# Municipality -> CENRO, inverted from CENRO_MUNICIPALITIES once.
#
# Request has no cenro column, so a request's CENRO has to be derived
# from its barangay's municipality. Building the reverse map at import
# time keeps that a dict lookup instead of a scan per row.
#
# Site DOES have a cenro column, filled by the DENR importer from the
# IMPLEMENTING CENRO field. For reports we trust that column first and
# fall back to the municipality lookup only when it is NULL. Deriving
# both from municipality would also have been reasonable and would give
# one consistent rule, but it would silently overwrite what DENR
# actually recorded, so the recorded value wins.
_MUNICIPALITY_TO_CENRO = {
    municipality: cenro
    for cenro, municipalities in CENRO_MUNICIPALITIES.items()
    for municipality in municipalities
}

# DENR reference threshold for a passing survival rate.
SURVIVAL_THRESHOLD = 85.0

# A municipality no CENRO claims, or a site with no CENRO recorded.
# Bucketed rather than dropped: a province-wide view that silently hides
# rows is worse than one that shows them as unassigned.
UNASSIGNED_CENRO = "Unassigned"

# The tables are for reading, not for bulk export, so they are capped.
# The summary figures are computed from EVERY approved row, not from
# this slice, so the cards and the per-CENRO table stay correct even when
# the tables below them are truncated.
OVERVIEW_ROW_LIMIT = 100


def _cenro_for_municipality(municipality):
    """CENRO that covers a municipality, or the unassigned bucket."""
    if not municipality:
        return UNASSIGNED_CENRO
    return _MUNICIPALITY_TO_CENRO.get(municipality, UNASSIGNED_CENRO)


def _cenro_for_report(report):
    """
    CENRO for a monitoring report.

    Site.cenro first, municipality lookup second. See the note on
    _MUNICIPALITY_TO_CENRO for why the recorded value wins.
    """
    site = report.site
    if site is None:
        return UNASSIGNED_CENRO
    if site.cenro:
        return site.cenro
    location = site.location
    return _cenro_for_municipality(location.municipality if location else None)


@admin_bp.route('/provincial-overview')
@admin_required
def provincial_overview():
    """
    PENRO oversight: approved work across every CENRO, in one place.

    Read-only by design. Boundary publication has its own page, so this
    one only reports whether a boundary is published, never changes it.

    Simulated sites are left out of everything here, with their reports,
    requests and boundaries. The page says how many were left out.
    """

    # superadmin is MIS, not PENRO. current_cenro() returns None for
    # both, so the province-wide check below cannot tell them apart -
    # this has to come first.
    if session.get('role') == 'superadmin':
        flash("That is an operational function, not a system one.", "warning")
        return redirect(url_for('admin.user_management'))

    # A CENRO admin sees their own jurisdiction only. None means PENRO,
    # which sees the province. The scope matches Review Reports (on
    # Site.cenro) and Review Requests (on the CENRO's municipalities), so
    # a row here is always one the View link will let the user open.
    cenro = current_cenro()

    # ------------------------------------------------------------------
    # Approved monitoring reports
    # ------------------------------------------------------------------
    #
    # Ordered by review date. An approved report should always have one,
    # but coalescing to submitted_at means a row with a missing review
    # date still sorts sensibly instead of landing wherever Postgres puts
    # NULLs in a DESC sort, which is first.
    reports_query = MonitoringReport.query
    if cenro is not None:
        reports_query = (
            reports_query
            .join(Site, MonitoringReport.site_id == Site.site_id)
            .filter(Site.cenro == cenro)
        )

    reports_query = reports_query.filter(
        MonitoringReport.approval_status == 'Approved')
    approved_reports = (
        real_reports(reports_query)
        .order_by(
            func.coalesce(
                MonitoringReport.date_reviewed,
                MonitoringReport.submitted_at,
            ).desc()
        )
        .all()
    )

    # ------------------------------------------------------------------
    # Approved requests
    # ------------------------------------------------------------------
    requests_query = Request.query
    munis = allowed_municipalities()
    if munis is not None:
        requests_query = (
            requests_query
            .join(Location, Request.location_id == Location.location_id)
            .filter(Location.municipality.in_(munis))
        )

    requests_query = requests_query.filter(Request.status == 'Approved')
    approved_requests = (
        real_requests(requests_query)
        .order_by(
            func.coalesce(
                Request.date_reviewed,
                Request.date_submitted,
            ).desc()
        )
        .all()
    )

    # ------------------------------------------------------------------
    # Rows for the template
    # ------------------------------------------------------------------
    #
    # The CENRO is resolved here rather than in Jinja. The template should
    # not be doing dictionary lookups against a jurisdiction map.
    report_rows = []
    for r in approved_reports:
        site = r.site
        location = site.location if site else None
        report_rows.append({
            "report": r,
            "cenro": _cenro_for_report(r),
            "site_name": site.site_name if site else None,
            "barangay": location.barangay if location else None,
            "municipality": location.municipality if location else None,
            # Publication is a property of the SITE, not the report: the
            # province publishes a site boundary once, however many
            # reports captured it.
            "boundary_published": bool(site.boundary_published) if site else False,
            "has_boundary": bool(r.boundary_geojson),
        })

    request_rows = []
    for q in approved_requests:
        location = q.location
        municipality = location.municipality if location else None
        request_rows.append({
            "request": q,
            "cenro": _cenro_for_municipality(municipality),
            "barangay": location.barangay if location else None,
            "municipality": municipality,
        })

    # ------------------------------------------------------------------
    # Per-CENRO summary
    # ------------------------------------------------------------------
    #
    # Seeded with every CENRO in CENRO_LIST so an office with no approved
    # work still appears as a zero row. A CENRO missing from the table
    # reads as an oversight; a zero row reads as a finding.
    def empty_cell(name):
        return {
            "cenro": name,
            "reports": 0,
            "requests": 0,
            "survival_sum": 0.0,
            "survival_n": 0,
            "below_threshold": 0,
        }

    # A CENRO admin gets their own office only, never the other CENROs.
    summary_cenros = CENRO_LIST if cenro is None else [cenro]
    summary = {name: empty_cell(name) for name in summary_cenros}

    def bucket(name):
        """Summary row for a CENRO, creating the unassigned one on demand."""
        if name not in summary:
            summary[name] = empty_cell(name)
        return summary[name]

    for row in report_rows:
        cell = bucket(row["cenro"])
        cell["reports"] += 1
        rate = row["report"].survival_rate
        if rate is not None:
            cell["survival_sum"] += rate
            cell["survival_n"] += 1
            if rate < SURVIVAL_THRESHOLD:
                cell["below_threshold"] += 1

    for row in request_rows:
        bucket(row["cenro"])["requests"] += 1

    cenro_summary = []
    for cell in summary.values():
        # None, not 0.0, when a CENRO has no survival figures. Zero would
        # render as a failing 0% and read as though every site had died.
        mean_survival = (
            cell["survival_sum"] / cell["survival_n"]
            if cell["survival_n"] else None
        )
        cenro_summary.append({
            "cenro": cell["cenro"],
            "reports": cell["reports"],
            "requests": cell["requests"],
            "mean_survival": (round(mean_survival, 1)
                              if mean_survival is not None else None),
            "below_threshold": cell["below_threshold"],
            "municipalities": len(CENRO_MUNICIPALITIES.get(cell["cenro"], [])),
        })

    # Busiest office first. The unassigned bucket sinks to the bottom on
    # its own because it is normally empty.
    cenro_summary.sort(
        key=lambda c: (-c["reports"], -c["requests"], c["cenro"])
    )

    # ------------------------------------------------------------------
    # Headline figures
    # ------------------------------------------------------------------
    survival_values = [
        r.survival_rate for r in approved_reports
        if r.survival_rate is not None
    ]
    province_survival = (
        sum(survival_values) / len(survival_values)
        if survival_values else None
    )

    headline = {
        "approved_reports": len(approved_reports),
        "approved_requests": len(approved_requests),
        "mean_survival": (round(province_survival, 1)
                          if province_survival is not None else None),
        "survival_n": len(survival_values),
        "below_threshold": sum(1 for v in survival_values
                               if v < SURVIVAL_THRESHOLD),
        # Counted straight from Site, not from the reports above. A
        # published boundary stays published whether or not the report
        # that captured it is still in this list.
        "published_boundaries": real_sites(scope_sites(Site.query.filter(
            Site.boundary_published.is_(True)
        ))).count(),
        "cenros": len(summary_cenros),
    }

    return render_template(
        'Provincialoverview.html',
        active_page='provincial_overview',
        scoped_cenro=cenro,
        scope=scope_label(),
        headline=headline,
        # approved work on simulated sites, not in any figure above or below
        left_out={"report": reports_query.count() - len(approved_reports),
                  "request": requests_query.count() - len(approved_requests)},
        cenro_summary=cenro_summary,
        report_rows=report_rows[:OVERVIEW_ROW_LIMIT],
        request_rows=request_rows[:OVERVIEW_ROW_LIMIT],
        report_total=len(report_rows),
        request_total=len(request_rows),
        row_limit=OVERVIEW_ROW_LIMIT,
        threshold=SURVIVAL_THRESHOLD,
    )


# ======================================================================
# species photos
#
# Superadmin only. The thumbnail is reference data shared by every CENRO,
# so it is a provincial function, not an operational one.
# ======================================================================

def _safe_back_url(target):
    """
    Where to return after the upload.

    Only a same-site path is accepted. Anything else, such as
    "//evil.example" or a full URL, falls back to the recommendations page.
    """
    if (target and target.startswith('/')
            and not target.startswith('//') and '\\' not in target):
        return target
    return url_for('dashboard.recommendations')


@admin_bp.route('/species/<int:tree_id>/photo', methods=['POST'])
@superadmin_required
def species_photo(tree_id):
    """Upload, replace or remove the thumbnail for one species."""
    back = _safe_back_url(request.form.get('next'))

    specie = db.session.get(TreeSpecie, tree_id)
    if specie is None:
        flash("That species no longer exists.", "danger")
        return redirect(back)

    old_path = specie.photo_url

    if request.form.get('action') == 'remove':
        if not old_path:
            return redirect(back)
        specie.photo_url = None
        log_action('remove_species_photo', 'tree_specie', tree_id,
                   f"Removed the photo for {specie.specie_name}")
        db.session.commit()
        delete_species_photo(current_app.static_folder, old_path)
        flash(f"Photo removed for {specie.specie_name}.", "success")
        return redirect(back)

    upload = request.files.get('photo')
    if upload is None or not upload.filename:
        flash("Choose a photo to upload.", "warning")
        return redirect(back)

    new_path, error = save_species_photo(
        upload, current_app.static_folder, tree_id)
    if error:
        flash(f"Photo not saved for {specie.specie_name}. {error}", "danger")
        return redirect(back)

    specie.photo_url = new_path
    log_action('upload_species_photo', 'tree_specie', tree_id,
               f"{'Replaced' if old_path else 'Added'} the photo for "
               f"{specie.specie_name}")
    db.session.commit()

    # Only after the commit, so a failed commit never leaves the row
    # pointing at a file that was already deleted.
    delete_species_photo(current_app.static_folder, old_path)

    flash(f"Photo saved for {specie.specie_name}.", "success")
    return redirect(back)


@admin_bp.route('/species/<int:tree_id>/wikipedia', methods=['POST'])
@superadmin_required
def species_wikipedia_refresh(tree_id):
    """
    Re-fetch the saved Wikipedia summary for one species.

    Called from the species info panel, so it answers in JSON. Useful
    after a scientific name is corrected, or when Wikipedia was down the
    first time the panel was opened.
    """
    specie = db.session.get(TreeSpecie, tree_id)
    if specie is None:
        return jsonify({"ok": False, "reason": "Species not found."}), 404

    try:
        summary = refresh_species_summary(specie)
    except WikipediaUnavailable as exc:
        db.session.rollback()
        return jsonify({"ok": False, "reason": str(exc)}), 502

    log_action('refresh_species_wikipedia', 'tree_specie', tree_id,
               f"Refreshed the Wikipedia summary for {specie.specie_name}"
               + ("" if summary else " (no article found)"))
    db.session.commit()
    return jsonify({"ok": True, "found": summary is not None})
