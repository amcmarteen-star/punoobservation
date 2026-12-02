import time

import click
from flask import (
    Flask, session, request, flash, redirect, url_for, jsonify,
)
from werkzeug.exceptions import RequestEntityTooLarge
from flask_wtf.csrf import CSRFError
from urllib.parse import urlparse
from app.config import Config
from app.extensions import db, csrf
from flask_migrate import Migrate

migrate = Migrate()  # no app yet

def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    db.init_app(app)
    csrf.init_app(app)

    migrate.init_app(app,db)

    # One way of writing dates and times on every page, in Philippine time:
    #   {{ value|datetime_ph }}  ->  17 Sep 2026, 10:19 PM
    #   {{ value|date_ph }}      ->  17 Sep 2026
    from app.utils.timeutil import format_datetime, format_date
    app.jinja_env.filters['datetime_ph'] = format_datetime
    app.jinja_env.filters['date_ph'] = format_date
    # Date-group headers on newest-first lists (see timeutil.py):
    #   {{ value|day_label }} -> Today / Yesterday / 28 Nov / 28 Nov 2025
    #   {{ value|time_ph }}   -> 10:19 PM
    from app.utils.timeutil import day_label, format_time
    app.jinja_env.filters['day_label'] = day_label
    app.jinja_env.filters['time_ph'] = format_time

    # A report's survival rate: {{ r.survival_rate|survival }} -> 87.5%,
    # or "Unknown" when the site has no planted figure.
    from app.services.monitoring import survival_text
    app.jinja_env.filters['survival'] = (
        lambda rate: survival_text(rate).capitalize()
        if rate is None else survival_text(rate))

    # The current user's area in words, for page subtitles:
    #   {{ area_label() }}  ->  Districts 5 and 6, Eastern Pangasinan
    from app.utils.jurisdiction import area_label
    from app.services.request_stage import request_label
    app.jinja_env.filters['request_label'] = request_label
    from app.services.org_registration import MEANING, proof_label
    app.jinja_env.filters['registration_meaning'] = (
        lambda status: MEANING.get(status, status))
    app.jinja_env.filters['proof_label'] = proof_label
    from app.services.notification_links import notification_url
    app.jinja_env.globals['notification_url'] = notification_url
    from app.services.notification_links import notification_icon
    app.jinja_env.globals['notification_icon'] = notification_icon
    from app.services.request_site import planting_type_label
    app.jinja_env.globals['planting_type_label'] = planting_type_label
    app.jinja_env.globals['area_label'] = area_label

    # Role words, one source: app/utils/roles.py.
    from app.utils import roles
    from app.utils.tour import TOUR_VERSION
    app.jinja_env.globals['tour_version'] = TOUR_VERSION

    # True once any species has a purpose (SpeciesCategory rows). The
    # Recommendations FAQ says the Purpose filter is not available before.
    def purposes_classified():
        from app.models import SpeciesCategory
        return db.session.query(SpeciesCategory.query.exists()).scalar()
    app.jinja_env.globals['purposes_classified'] = purposes_classified
    for _name in ('system_role_label', 'org_position_label', 'org_position',
                  'user_role_label', 'user_org_label'):
        app.jinja_env.globals[_name] = getattr(roles, _name)

    # Map tile sources, from app/config.py. Base.html hands them to every
    # page's JavaScript as MAP_TILES, so no template hard-codes a server.
    # sampling_rule / sampling_plan: the DENR survey rule (whole-site count
    # under 20 ha, otherwise 10% in 100 m plots), so no template
    # hard-codes it either.
    from app.services.monitoring import (
        FULL_COUNT_BELOW_HA, TARGET_INTENSITY, SAMPLE_PLOT_SQM, sampling_plan,
        DENR_THRESHOLD,
    )

    @app.context_processor
    def _map_tiles():
        cfg = app.config
        satellite = None
        if cfg['MAP_SATELLITE_TILES']:
            satellite = {
                "url": cfg['MAP_SATELLITE_TILES'],
                "attribution": cfg['MAP_SATELLITE_ATTRIBUTION'],
                "maxNativeZoom": cfg['MAP_SATELLITE_MAX_ZOOM'],
            }
        return {"app_limits": {
            "maxFileMb": cfg['MAX_UPLOAD_MB'],
            "maxRequestFiles": cfg['MAX_REQUEST_FILES'],
            "passwordMin": cfg['PASSWORD_MIN_LENGTH'],
            "passwordMax": cfg['PASSWORD_MAX_LENGTH'],
            "sessionIdleMinutes": cfg['SESSION_IDLE_MINUTES'],
        }, "map_tiles": {
            "street": {
                "url": cfg['MAP_STREET_TILES'],
                "attribution": cfg['MAP_STREET_ATTRIBUTION'],
            },
            "satellite": satellite,
        }, "sampling_rule": {
            "fullCountBelowHa": FULL_COUNT_BELOW_HA,
            "targetPct": TARGET_INTENSITY,
            "plotSqm": SAMPLE_PLOT_SQM,
            "survivalThreshold": DENR_THRESHOLD,
        }, "sampling_plan": sampling_plan}

    # Help panel: the FAQ for the page being shown. Base.html shows the
    # "?" button only when the page has one. To add a page, write its
    # partial in templates/partials/faq/ and list its endpoint here.
    page_faqs = {
        # everyone
        'dashboard.index': 'partials/faq/_dashboard.html',
        'dashboard.gis_map': 'partials/faq/_gis_map.html',
        'dashboard.Reforestation_sites': 'partials/faq/_sites.html',
        'dashboard.recommendations': 'partials/faq/_recommendations.html',
        'dashboard.notifications_page': 'partials/faq/_notifications.html',
        'dashboard.my_account': 'partials/faq/_my_account.html',
        'dashboard.requests_page': 'partials/faq/_requests.html',
        # partner organizations: members page, invite link, list
        'organization.members_page': 'partials/faq/_organization.html',
        'organization.org_members_page': 'partials/faq/_organization.html',
        'organization.join_page': 'partials/faq/_organization.html',
        'organization.no_org': 'partials/faq/_organization.html',
        'organization.organizations_list': 'partials/faq/_organization.html',
        'registration.register': 'partials/faq/_organization.html',
        'registration.detail': 'partials/faq/_organization.html',
        'registration.edit': 'partials/faq/_organization.html',
        # field officers
        'dashboard.reports_page': 'partials/faq/_reports.html',
        'dashboard.my_reports_page': 'partials/faq/_my_reports.html',
        # one report: the partial adapts to which of these three it is
        'dashboard.my_report_detail': 'partials/faq/_report_detail.html',
        'dashboard.public_report_detail': 'partials/faq/_report_detail.html',
        'admin.review_report_detail': 'partials/faq/_report_detail.html',
        # site visits, for sites made from a request (staff)
        'visits.index': 'partials/faq/_site_visits.html',
        'visits.site_visits': 'partials/faq/_site_visits.html',
        'visits.new_visit': 'partials/faq/_site_visits.html',
        'visits.visit_detail': 'partials/faq/_site_visits.html',
        # CENRO and provincial administrators
        'admin.review_requests': 'partials/faq/_review_requests.html',
        'admin.review_request_detail': 'partials/faq/_request_detail.html',
        'admin.create_site_from_request': 'partials/faq/_create_site.html',
        'admin.review_reports': 'partials/faq/_review_reports.html',
        'admin.provincial_overview': 'partials/faq/_provincial_overview.html',
        'admin.publications': 'partials/faq/_publications.html',
        # system administrators
        'admin.user_management': 'partials/faq/_user_management.html',
        'admin.reference_dataset': 'partials/faq/_reference_dataset.html',
        'admin.audit_log': 'partials/faq/_audit_log.html',
    }

    @app.context_processor
    def _page_faq():
        return {"page_faq": page_faqs.get(request.endpoint)}

    # First-time tour (partials/_tour.html): True when the Dashboard should
    # start it by itself. Only the Dashboard asks the database, and never
    # while a temporary password is still waiting to be changed.
    @app.context_processor
    def _tour_due():
        due, new_only = False, False
        if (request.endpoint == 'dashboard.index'
                and session.get('user_id')
                and not session.get('must_change_password')):
            from app.models import User
            from app.utils.tour import tour_mode
            user = db.session.get(User, session['user_id'])
            mode = tour_mode(user)
            due = mode is not None
            new_only = mode == 'new'
        return {"tour_due": due, "tour_new_only": new_only}

    # The simulated-data banner, on the pages that list sites or
    # organizations, when what the user can see includes simulated rows.
    @app.context_processor
    def _simulated_banner():
        from app.utils.simulated import page_shows_simulated
        return {"shows_simulated": page_shows_simulated(request.endpoint)}

    # Organization membership for the sidebar and the pending banner.
    @app.context_processor
    def _org_context():
        from app.models import Organization, User
        from app.utils.organization import needs_organization
        empty = {"org_role": None, "org_status": None, "my_org": None,
                 "needs_org": False}
        if not session.get('user_id'):
            return empty
        user = db.session.get(User, session['user_id'])
        if user is None:
            return empty
        org = (db.session.get(Organization, user.organization_id)
               if user.organization_id else None)
        return {"org_role": user.org_role,
                "org_status": user.org_status,
                "my_org": org,
                "needs_org": needs_organization(user)}

    # Register Blueprints
    from app.routes.auth import auth_bp
    from app.routes.dashboard import dashboard_bp
    from app.routes.admin import admin_bp
    from app.routes.visits import visits_bp
    from app.routes.organization import org_bp
    from app.routes.registration import registration_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(org_bp)
    app.register_blueprint(registration_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(visits_bp)

    # Request documents (letters, IDs, land papers) and proofs of
    # registration are private: they are served only through
    # dashboard.request_document and registration.document, which check
    # who may see them. The public static path to them is closed.
    from flask import abort as _abort, request as _request

    @app.before_request
    def _hide_request_documents():
        import posixpath
        # normalised first, so "/static/uploads/x/../requests/..." and
        # backslashes cannot walk around the check
        path = posixpath.normpath(_request.path.replace(chr(92), '/')).lower()
        if path.startswith(('/static/uploads/requests/',
                            '/static/uploads/registrations/')):
            _abort(404)

    # "Use my location" reads the barangay outlines (2.4 MB of GeoJSON)
    # once. Start that now, off the main thread, so the first request
    # does not wait and startup is not slowed.
    import threading
    from app.services.locate import _features
    threading.Thread(target=_features, args=(app.static_folder,),
                     daemon=True).start()

    with app.app_context():
        from app import models

    # Idle timeout. Registered before the password-change hook so an
    # expired session is cleared first. /session/status only reads the
    # clock, so the page's warning timer does not keep a session alive.
    @app.before_request
    def _idle_timeout():
        if not session.get('user_id') or request.endpoint == 'static':
            return
        now = time.time()
        idle = app.config['SESSION_IDLE_MINUTES'] * 60
        last = session.get('last_seen')
        if last is not None and now - last > idle:
            from app.utils.audit import log_action
            log_action('session_timeout', 'users', session.get('user_id'),
                       f"Signed out after {app.config['SESSION_IDLE_MINUTES']} "
                       "minutes without activity", commit=True)
            session.clear()
            if request.path.startswith(('/api/', '/session/')):
                return jsonify({"signed_in": False}), 401
            back = request.full_path.rstrip('?') if request.method == 'GET' else None
            return redirect(url_for('auth.login', timeout=1, next=back))
        if request.endpoint != 'auth.session_status':
            session['last_seen'] = now

    # MAX_CONTENT_LENGTH: the form is refused before any route runs.
    # Send the user back with a message instead of a bare error page.
    @app.errorhandler(CSRFError)
    def _csrf_expired(_error):
        """A form or fetch() sent a stale or missing token.

        fetch() and upload calls send X-CSRFToken or X-Requested-With and
        read JSON. Ordinary form posts flash a message and go back to the
        page they came from.
        """
        message = "Your page expired. Please try again."
        if (request.headers.get('X-CSRFToken')
                or request.headers.get('X-Requested-With')):
            return jsonify(ok=False, error=message), 400
        flash(message, "warning")
        back = request.referrer
        if back and urlparse(back).netloc == request.host:
            return redirect(back)
        return redirect(url_for('dashboard.index'))

    @app.errorhandler(RequestEntityTooLarge)
    def _upload_too_large(_error):
        total_mb = app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)
        flash(f"The upload was too large. Each file can be up to "
              f"{app.config['MAX_UPLOAD_MB']} MB, and one form up to "
              f"{total_mb} MB in total.", "danger")
        return redirect(request.referrer or url_for('dashboard.index'))

    @app.before_request
    def _enforce_password_change():
        # A temporary password that is never changed is a permanent one.
        # Everything is blocked except the account page itself, logout,
        # and static files - otherwise the user cannot reach the form
        # that clears the flag.
        if not session.get('must_change_password'):
            return
        allowed = {'dashboard.my_account', 'auth.logout', 'static',
                   'auth.session_status', 'auth.session_keepalive'}
        if request.endpoint in allowed:
            return
        flash("Set your own password before continuing.", "warning")
        return redirect(url_for('dashboard.my_account'))

    @app.before_request
    def _require_organization():
        """Without an active membership, only the pages guests see and
        NO_ORG_ENDPOINTS work. Read from the database every time, so a
        removed member loses access at once."""
        if session.get('role') != 'normal_user' or not session.get('user_id'):
            return
        view = app.view_functions.get(request.endpoint)
        if view is None or not getattr(view, 'needs_login', False):
            return
        from app.models import User
        from app.utils.organization import (
            NO_ORG_ENDPOINTS, needs_organization,
        )
        if request.endpoint in NO_ORG_ENDPOINTS:
            return
        if not needs_organization(db.session.get(User, session['user_id'])):
            return
        message = "You need to be a member of an organization to do that."
        if request.path.startswith('/api/'):
            return jsonify(ok=False, error=message), 403
        if request.method not in ('GET', 'HEAD'):
            flash(message, "danger")
        return redirect(url_for('organization.no_org'))

    # CLI Command to create privileged users
    @app.cli.command("create-user")
    @click.argument("username")
    @click.argument("email")
    @click.argument("password")
    @click.option("--role", default="admin",
                  type=click.Choice(["admin", "field_officer", "superadmin"]),
                  help="Staff only. Others join or register an organization.")
    def create_user(username, email, password, role):
        """Creates a user account directly from terminal."""
        from app.models import User
        
        user = User.query.filter((User.username == username) | (User.email_address == email)).first()
        if user:
            click.echo(f"Error: User with username '{username}' or email '{email}' already exists.")
            return

        from app.utils.security import password_problem
        problem = password_problem(password)
        if problem:
            click.echo(f"Error: {problem}")
            return

        new_user = User(
            username=username.strip().lower(),
            email_address=email.strip().lower(),
            role=role
        )
        new_user.set_password(password)
        
        db.session.add(new_user)
        db.session.commit()
        click.echo(f"Successfully created {role}: {username}")

    return app