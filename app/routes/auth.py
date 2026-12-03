import math
import time
from collections import defaultdict
from datetime import timedelta

import hashlib

from flask import (
    Blueprint, render_template, request, redirect, url_for, session, flash,
    current_app, jsonify,
)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.exc import IntegrityError
from app.extensions import db
from app.models import User, Organization, Location, Site
from app.services.mailer import email_link, external_url, send_template
from app.routes.registration import (
    add_application, form_problems, proof_files, read_form, remove_files,
)
from app.services.org_registration import (
    ORG_TYPES, mark_verified, municipalities,
)
from app.utils.audit import log_action, log_login
from app.utils.security import password_problem
from app.utils.timeutil import manila_now
from app.utils.organization import find_org_by_token, token_from_link

auth_bp = Blueprint('auth', __name__)

def _register_choices():
    """Places for the sign-up location picker."""
    return [
        {"id": l.location_id, "province": l.province,
         "municipality": l.municipality, "barangay": l.barangay}
        for l in Location.query.order_by(
            Location.province, Location.municipality, Location.barangay
        )
    ]


def _render_register(error=None, org=None, errors=None):
    """The sign-up form. org is set when the person came through an invite
    link: the page then names the organization and carries the link's token.
    Without it, the account is for registering an organization, and the
    form asks for the application too. errors are its {field: problem}.
    """
    join = ({"name": org.organization_name, "token": org.join_token}
            if org else None)
    return render_template(
        'Register.html', error=error, form=request.form,
        locations=_register_choices(), join=join, errors=errors or {},
        org_types=ORG_TYPES,
        org_places=[{"municipality": m} for m in municipalities()],
    )


INVALID_JOIN_LINK = ("This link no longer works. Ask your leader for the "
                     "new one.")


# The only reason to sign up without an invite link.
REGISTER_ORG = 'organization'


@auth_bp.route('/register/invite', methods=['POST'])
def open_invite():
    """The invite link pasted on the join-or-register page."""
    token = token_from_link(request.form.get('invite_link'))
    if token is None:
        return render_template('Registerstart.html', error=INVALID_JOIN_LINK)
    return redirect(url_for('organization.join_page', token=token))


@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    """
    Two ways in, no open sign-up: an invite link (a pending member), or
    registering an organization. The second sends the application with the
    account: the CENRO sees it once the email is verified, and there is no
    organization until it approves.
    """
    if session.get('user_id'):
        return redirect(url_for('dashboard.index'))
    purpose = request.values.get('purpose')
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        email_address = request.form.get('email_address', '').strip().lower()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirmPassword', '').strip()
        location_id = request.form.get('location_id', '')
        join_token = (request.form.get('join_token') or '').strip()

        # An invite link is checked first. A stale one stops the sign-up
        # with a message; the person can start again without the link.
        org = None
        if join_token:
            org = find_org_by_token(join_token)
            if org is None:
                return render_template('Registerstart.html',
                                       error=INVALID_JOIN_LINK)
        elif purpose != REGISTER_ORG:
            return redirect(url_for('auth.register'))

        if not username or not password or not email_address:
            return _render_register("Please fill in all required fields!", org)

        if confirm_password != password:
            return _render_register("Passwords do not match!", org)

        problem = password_problem(password)
        if problem:
            return _render_register(problem, org)

        # Province, municipality and barangay are required for everyone.
        location = (db.session.get(Location, int(location_id))
                    if location_id.isdigit() else None)
        if location is None:
            return _render_register(
                "Please choose your province, municipality and barangay.",
                org,
            )

        existing_user = User.query.filter(
            (User.username == username) | (User.email_address == email_address)
        ).first()

        if existing_user:
            return _render_register("Username or Email already exists!", org)

        # The application. Everything is checked before anything is saved.
        values, files = None, []
        if org is None:
            form = read_form()
            form['contact_email'] = email_address
            values, errors = form_problems(form)
            files, problem = proof_files(required=True)
            if problem:
                errors['proof'] = problem
            if errors:
                return _render_register(
                    "Please fix the marked fields. Enter your password and "
                    "choose your files again.", errors=errors)

        new_user = User(
            username=username,
            email_address=email_address,
            role="normal_user",
            # the barangay they picked; the recommendation page starts here
            location_id=location.location_id,
            # the login refuses until the emailed link is opened
            email_verified=False,
        )
        if org is not None:
            # Joined through an invite link: waits for a leader to approve.
            new_user.organization_id = org.organization_id
            new_user.org_role = 'member'
            new_user.org_status = 'pending'
        new_user.set_password(password)

        paths = []
        try:
            db.session.add(new_user)
            db.session.flush()
            if values:
                new_user.full_name = values['contact_name']
                new_user.contact_number = values['contact_number']
                reg = add_application(new_user, values, files, paths)
                next_step = (" Your application then goes to CENRO "
                             f"{reg.cenro}.")
            else:
                next_step = ""
            db.session.commit()
        except IntegrityError:
            # the form was sent twice, or someone took the name just now
            db.session.rollback()
            remove_files(paths)
            return _render_register("Username or Email already exists!", org)
        except Exception:
            db.session.rollback()
            remove_files(paths)
            raise

        _send_verification(new_user)
        flash("Almost done. We sent a link to your email address. Open it to "
              "verify your account, then sign in." + next_step
              + " Check your spam folder too.", "success")
        return redirect(url_for('auth.login'))

    if purpose == REGISTER_ORG:
        return _render_register()
    return render_template('Registerstart.html', error=None)


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        password = request.form.get('password', '')

        user = User.query.filter_by(username=username).first()
        cfg = current_app.config
        now = manila_now()

        # Locked after too many wrong passwords. Checked before the
        # password, so guessing cannot continue while the lock lasts.
        if user and user.locked_until and user.locked_until > now:
            log_login(username, False, user_id=user.user_id,
                      detail='Blocked: login locked after wrong passwords')
            return render_template(
                'Log_in.html', error=_locked_message(user.locked_until, now))

        # Longer than any allowed password: refused without hashing it,
        # because hashing a huge string is slow.
        password_ok = (
            user is not None
            and len(password) <= cfg['PASSWORD_MAX_LENGTH']
            and user.check_password(password)
        )

        if user and not password_ok:
            user.failed_login_count = (user.failed_login_count or 0) + 1
            if user.failed_login_count >= cfg['LOGIN_MAX_ATTEMPTS']:
                user.locked_until = now + timedelta(
                    minutes=cfg['LOGIN_LOCK_MINUTES'])
                user.failed_login_count = 0
                db.session.commit()
                log_login(username, False, user_id=user.user_id,
                          detail=f"Locked for {cfg['LOGIN_LOCK_MINUTES']} "
                                 "minutes after "
                                 f"{cfg['LOGIN_MAX_ATTEMPTS']} wrong passwords")
                return render_template(
                    'Log_in.html',
                    error=_locked_message(user.locked_until, now))
            db.session.commit()

        # A deactivated account keeps every record it is attached to but
        # can no longer sign in. Checked after the password so a wrong
        # password on a deactivated account does not reveal that the
        # account exists.
        if password_ok and not user.is_active:
            log_login(username, False)
            return render_template(
                'Log_in.html',
                error="That account has been deactivated. "
                      "Contact a system administrator."
            )

        # After the password too, so only the account's holder learns this.
        if password_ok and not user.email_verified:
            log_login(username, False, user_id=user.user_id,
                      detail='Blocked: email address not verified')
            return render_template(
                'Log_in.html',
                error="Verify your email address before signing in. Open the "
                      "link we sent you.",
                show_resend=True)

        if password_ok:
            user.failed_login_count = 0
            user.locked_until = None
            db.session.commit()

            # Expires on the idle clock (PERMANENT_SESSION_LIFETIME);
            # last_seen drives the idle timeout in app/__init__.py.
            session.permanent = True
            session['last_seen'] = time.time()
            session['user_id'] = user.user_id
            session['username'] = user.username
            session['role'] = user.role
            session['cenro'] = user.cenro
            # read once at login; the before_request hook checks the
            # session rather than hitting the database on every request
            session['must_change_password'] = user.must_change_password
            log_login(user.username, True, user.role, user.user_id)             
            return redirect(_safe_next() or url_for('dashboard.index'))
        else:
            log_login(username, False)
            return render_template('Log_in.html', error="Incorrect Username or Password")

    if request.args.get('timeout') == '1':
        flash(f"You were signed out after "
              f"{current_app.config['SESSION_IDLE_MINUTES']} minutes without "
              "activity. Sign in again to continue.", "warning")
    return render_template("Log_in.html")


def _safe_next():
    """
    The page to return to after signing in, from ?next=. Only a path on
    this site is accepted, so the link cannot send someone elsewhere.
    """
    target = request.args.get('next') or ''
    if target.startswith('/') and not target.startswith('//') and '\\' not in target:
        return target
    return None


def _locked_message(locked_until, now):
    minutes = max(1, math.ceil((locked_until - now).total_seconds() / 60))
    return (f"Too many wrong passwords. Try again in {minutes} "
            f"minute{'s' if minutes != 1 else ''}, or ask an administrator "
            "to reset your password.")


# ----------------------------------------------------------------------
# forgot password
# ----------------------------------------------------------------------
#
# The reset link carries a signed token, not a database row: the user id
# and a fingerprint of the current password hash, signed with SECRET_KEY
# and timed. That makes the link
#   - impossible to forge without SECRET_KEY,
#   - expire after PASSWORD_RESET_MINUTES (itsdangerous checks the time),
#   - single-use: saving a new password changes the hash, so the
#     fingerprint no longer matches and the same link is refused.
#
# The form never says whether an email address has an account. It shows
# the same message either way, so it cannot be used to find out who uses
# the system.

RESET_SALT = 'password-reset'
VERIFY_SALT = 'email-verify'

# user_id -> time of the last reset email. In memory, so it resets with
# the server and is per worker; it only has to stop a flood, not count.
_last_reset_email = {}
_last_verify_email = {}


def _reset_serializer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'],
                                  salt=RESET_SALT)


def _password_fingerprint(user):
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


def make_reset_token(user):
    return _reset_serializer().dumps(
        {'u': user.user_id, 'p': _password_fingerprint(user)})


def user_from_reset_token(token):
    """The User a reset token is for, or (None, reason) when it is not
    usable: expired, altered, already used, or the account is off."""
    max_age = current_app.config['PASSWORD_RESET_MINUTES'] * 60
    try:
        data = _reset_serializer().loads(token, max_age=max_age)
    except SignatureExpired:
        return None, "This reset link has expired."
    except BadSignature:
        return None, "This reset link is not valid."
    user = db.session.get(User, data.get('u')) if isinstance(data, dict) else None
    if user is None or not user.is_active:
        return None, "This reset link is not valid."
    if data.get('p') != _password_fingerprint(user):
        return None, "This reset link was already used."
    return user, None


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = (request.form.get('email_address') or '').strip().lower()
        user = User.query.filter_by(email_address=email).first() if email else None

        if user is not None and user.is_active:
            now = time.time()
            cooldown = current_app.config['PASSWORD_RESET_COOLDOWN_SECONDS']
            if now - _last_reset_email.get(user.user_id, 0) >= cooldown:
                _last_reset_email[user.user_id] = now
                try:
                    reset_url = external_url('auth.reset_password',
                                             token=make_reset_token(user))
                except RuntimeError:
                    current_app.logger.error(
                        "Password reset email not sent: APP_BASE_URL is not set.")
                    reset_url = None
                if reset_url:
                    send_template(
                        'password_reset', to=user.email_address,
                        subject="Reset your PuNoObservation password",
                        name=user.username, username=user.username,
                        reset_url=reset_url,
                        minutes=current_app.config['PASSWORD_RESET_MINUTES'],
                    )
                    log_action('password_reset_requested', 'users',
                               user.user_id, "Reset link emailed",
                               commit=True)

        # The same answer whether or not the address has an account.
        flash("If that email address belongs to an account, a link to reset "
              "the password is on its way. Check your inbox and spam folder.",
              "success")
        return redirect(url_for('auth.login'))

    return render_template('Forgotpassword.html')


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    user, problem = user_from_reset_token(token)
    if user is None:
        return render_template('Resetpassword.html', invalid=problem)

    if request.method == 'POST':
        password = request.form.get('new_password', '')
        confirm = request.form.get('confirm_password', '')
        error = password_problem(password)
        if not error and password != confirm:
            error = "The two passwords do not match."
        if error:
            return render_template('Resetpassword.html', token=token,
                                   username=user.username, error=error)

        user.set_password(password)
        user.must_change_password = False
        user.password_changed_at = manila_now()
        # a reset also lifts a lock from too many wrong passwords
        user.failed_login_count = 0
        user.locked_until = None
        # the link arrived at that address, which is what verifying proves
        mark_verified(user)
        log_action('password_reset', 'users', user.user_id,
                   "Password changed with an emailed reset link")
        db.session.commit()

        send_template(
            'password_changed', to=user.email_address,
            subject="Your PuNoObservation password was changed",
            name=user.username, username=user.username,
            login_url=email_link('auth.login'),
        )

        session.clear()
        flash("Your password was changed. Sign in with the new one.", "success")
        return redirect(url_for('auth.login'))

    return render_template('Resetpassword.html', token=token,
                           username=user.username)


# ----------------------------------------------------------------------
# verifying the email address of a new sign-up
# ----------------------------------------------------------------------
#
# Same signed, timed token as a password reset, with its own salt so one
# can never be used as the other. It carries the address too, so a link
# stops working if the account's address changes.

def _verify_serializer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'],
                                  salt=VERIFY_SALT)


def make_verify_token(user):
    return _verify_serializer().dumps(
        {'u': user.user_id, 'e': user.email_address})


def _send_verification(user):
    """Email the link. Never fatal, like every email: a sign-up whose email
    fails can ask for another, or an administrator can reset the account."""
    _last_verify_email[user.user_id] = time.time()
    send_template(
        'verify_email', to=user.email_address,
        subject="Verify your PuNoObservation email address",
        name=user.username, username=user.username,
        verify_url=email_link('auth.verify_email',
                              token=make_verify_token(user)),
        hours=current_app.config['EMAIL_VERIFY_HOURS'],
    )


@auth_bp.route('/verify-email/<token>')
def verify_email(token):
    max_age = current_app.config['EMAIL_VERIFY_HOURS'] * 3600
    problem = None
    user = None
    try:
        data = _verify_serializer().loads(token, max_age=max_age)
        user = db.session.get(User, data.get('u')) if isinstance(data, dict) else None
        if (user is None or not user.is_active
                or user.email_address != data.get('e')):
            problem = "This verification link is not valid."
    except SignatureExpired:
        problem = "This verification link has expired."
    except BadSignature:
        problem = "This verification link is not valid."

    if problem:
        return render_template('Resendverification.html', invalid=problem)

    if not user.email_verified:
        mark_verified(user)
        log_action('verify_email', 'users', user.user_id,
                   "Email address verified")
        db.session.commit()
    flash("Your email address is verified. You can sign in now.", "success")
    return redirect(url_for('auth.login'))


@auth_bp.route('/resend-verification', methods=['GET', 'POST'])
def resend_verification():
    if request.method == 'POST':
        email = (request.form.get('email_address') or '').strip().lower()
        user = User.query.filter_by(email_address=email).first() if email else None
        if user is not None and user.is_active and not user.email_verified:
            cooldown = current_app.config['PASSWORD_RESET_COOLDOWN_SECONDS']
            if time.time() - _last_verify_email.get(user.user_id, 0) >= cooldown:
                _send_verification(user)
        # The same answer whether or not the address has an account.
        flash("If that address has an account waiting to be verified, a new "
              "link is on its way. Check your inbox and spam folder.", "success")
        return redirect(url_for('auth.login'))
    return render_template('Resendverification.html')


@auth_bp.route('/session/status')
def session_status():
    """
    Seconds left before the idle sign-out. Does not count as activity
    (app/__init__.py skips it), so the page can ask without resetting
    the clock. 401 once signed out.
    """
    if not session.get('user_id'):
        return jsonify({"signed_in": False}), 401
    idle = current_app.config['SESSION_IDLE_MINUTES'] * 60
    left = idle - (time.time() - session.get('last_seen', time.time()))
    return jsonify({"signed_in": True, "remaining": max(0, int(left))})


@auth_bp.route('/session/keepalive', methods=['POST'])
def session_keepalive():
    """"Stay signed in". The request itself resets the idle clock."""
    if not session.get('user_id'):
        return jsonify({"signed_in": False}), 401
    return jsonify({
        "signed_in": True,
        "remaining": current_app.config['SESSION_IDLE_MINUTES'] * 60,
    })


@auth_bp.route('/logout', methods=['POST'])
def logout():
    log_action('logout', 'users', session.get('user_id'), commit=True)
    session.clear()
    return redirect(url_for('auth.login'))