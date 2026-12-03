"""Registering an organization: apply, resend, withdraw, CENRO review.

The rules are in app/services/org_registration.py. Every route checks the
person and the application on the server.
"""

import os
import re

from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect, render_template,
    request, session, url_for,
)
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    Organization, OrganizationRegistration, OrganizationRegistrationDocument,
    User,
)
from app.services.monitoring import (
    PROOF_EXT, REGISTRATION_SUBDIR, is_proof_document, save_request_file,
)
from app.services.notify import notify
from app.services.org_registration import (
    OPEN, ORG_TYPES, PENDING, RETURNED, REVIEW_ACTIONS,
    SIMILAR_TEXT, WITHDRAWN, apply_approval, apply_decision,
    approval_problem, can_review, can_see, cenro_admin_ids, claim_words,
    find_matches, match_reason, municipalities, name_taken,
    open_registration, proof_label, recorded_names, resolve_claim,
    same_open_applications, tell_cenro,
)
from app.utils.audit import log_action
from app.utils.decorators import login_required
from app.utils.documents import send_private_document
from app.utils.jurisdiction import cenro_for_municipality
from app.utils.profile import FULL_NAME_MAX, normalize_ph_mobile
from app.utils.security import upload_problem
from app.utils.timeutil import manila_now

registration_bp = Blueprint('registration', __name__)

FIELDS = ('organization_name', 'organization_type', 'municipality',
          'contact_name', 'contact_number', 'contact_email', 'proof_other',
          'claim')


def _me():
    user = db.session.get(User, session['user_id'])
    if user is None:
        abort(403)
    return user


def _load(registration_id, lock=False):
    """The application. lock=True holds its row until the commit, so two
    decisions cannot both be saved."""
    query = OrganizationRegistration.query.filter_by(
        registration_id=registration_id)
    if lock:
        query = query.populate_existing().with_for_update()
    reg = query.first()
    if reg is None:
        abort(404)
    return reg


def _detail_url(reg):
    return url_for('registration.detail', registration_id=reg.registration_id)


# ----------------------------------------------------------------------
# the form. auth.register uses the functions without an underscore: signing
# up to register an organization sends the application too.
# ----------------------------------------------------------------------

def read_form():
    return {k: (request.form.get(k) or '').strip() for k in FIELDS}


def _form_page(form, reg=None, errors=None):
    name = form['organization_name']
    return render_template(
        'Orgregister.html', active_page='my_org', form=form, reg=reg,
        errors=errors or {},
        org_types=ORG_TYPES,
        municipalities=municipalities(), recorded_names=recorded_names(),
        check=_check(name) if name else None)


def _check(name):
    """What the form shows under the name."""
    matches = find_matches(name)
    if name_taken(matches):
        return {'taken': True, 'message': SIMILAR_TEXT, 'matches': []}
    return {'taken': False, 'message': '', 'matches': [{
        'id': m['org'].organization_id,
        'name': m['org'].organization_name,
        'reason': m['reason'],
        'has_leader': m['has_leader'],
        'sites': m['sites'],
    } for m in matches]}


def form_problems(form):
    """(values to save, {field: problem}). The CENRO comes from the
    municipality."""
    errors = {}
    name = re.sub(r'\s+', ' ', form['organization_name'])
    if len(name) < 3 or len(name) > 150 or not re.search(r'[^\W\d_]', name):
        errors['organization_name'] = ("Enter the organization's name, 3 to "
                                       "150 characters.")
    if form['organization_type'] not in ORG_TYPES:
        errors['organization_type'] = "Choose the type of organization."

    cenro = None
    if form['municipality'] in municipalities():
        cenro = cenro_for_municipality(form['municipality'])
    else:
        errors['municipality'] = "Choose the municipality."

    if not form['contact_name'] or len(form['contact_name']) > FULL_NAME_MAX:
        errors['contact_name'] = "Enter your full name."
    number = normalize_ph_mobile(form['contact_number'])
    if not number:
        errors['contact_number'] = "Enter a mobile number like 0917 123 4567."
    email = form['contact_email']
    if email and (len(email) > 120
                  or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email)):
        errors['contact_email'] = "Enter a valid email, or leave it empty."

    if not 0 < len(form['proof_other']) <= 100:
        errors['proof_other'] = ("Enter your proof of registration, in 100 "
                                 "characters or fewer.")

    claimed = None
    if 'organization_name' not in errors and cenro:
        claimed, problem = resolve_claim(name, cenro, form['claim'])
        if problem:
            errors['organization_name'] = problem
    return {
        'organization_name': name,
        'organization_type': form['organization_type'],
        'municipality': form['municipality'],
        'cenro': cenro,
        'contact_name': form['contact_name'],
        'contact_number': number,
        'contact_email': email or None,
        'proof_type': 'Other',
        'proof_other': form['proof_other'],
        'claimed_organization_id': (claimed.organization_id if claimed
                                    else None),
    }, errors


def proof_files(required):
    """(chosen files, problem)"""
    files = [f for f in request.files.getlist('proof') if f and f.filename]
    if not files:
        return files, ("Attach your proof of registration." if required
                       else None)
    problem = upload_problem(
        files, max_files=current_app.config['MAX_REQUEST_FILES'])
    if problem is None and not all(is_proof_document(f) for f in files):
        problem = ("The proof must be PDF, Word (.doc, .docx) or photo "
                   "(.jpg, .png, .heic) files.")
    return files, problem


def _save_files(reg, files, paths):
    """Save the uploads. Full paths are added to `paths`, to remove if
    the database refuses."""
    first = len(reg.documents) + 1
    for index, f in enumerate(files, start=first):
        rel, digest, mime = save_request_file(
            f, current_app.static_folder, reg.registration_id, index,
            subdir=REGISTRATION_SUBDIR, prefix='reg', allowed=PROOF_EXT)
        paths.append(os.path.join(current_app.static_folder, rel))
        reg.documents.append(OrganizationRegistrationDocument(
            file_url=rel, original_name=f.filename[:255], file_hash=digest,
            mime_type=mime))


def remove_files(paths):
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass


def add_application(user, values, files, paths):
    """
    A new application, with its files. The caller commits, and removes
    `paths` if that fails. The CENRO is told now, or once the applicant's
    email is verified (mark_verified).
    """
    reg = OrganizationRegistration(applicant_id=user.user_id,
                                   status=PENDING, **values)
    db.session.add(reg)
    db.session.flush()
    _save_files(reg, files, paths)
    if user.email_verified:
        tell_cenro(reg, user)
    log_action('register_org', 'organization_registration',
               reg.registration_id,
               f"{user.username} applied to register "
               f"{reg.organization_name} (CENRO {reg.cenro})"
               f"{claim_words(reg)}")
    return reg


@registration_bp.route('/org/register', methods=['GET', 'POST'])
@login_required
def register():
    user = _me()
    if user.role != 'normal_user':
        abort(403)
    if user.organization_id:
        flash("You are already in an organization, or waiting to join one. "
              "Leave it in My Account first.", "danger")
        return redirect(url_for('dashboard.my_account'))
    reg = open_registration(user)
    if reg:
        return redirect(_detail_url(reg))

    if request.method == 'GET':
        form = dict.fromkeys(FIELDS, '')
        form.update(contact_name=user.full_name or '',
                    contact_number=user.contact_number or '',
                    contact_email=user.email_address)
        return _form_page(form)

    form = read_form()
    values, errors = form_problems(form)
    files, problem = proof_files(required=True)
    if problem:
        errors['proof'] = problem
    elif errors and files:
        # a browser never sends chosen files back to the form
        errors['proof'] = "Choose your files again."
    if errors:
        flash("Please fix the fields marked below.", "danger")
        return _form_page(form, errors=errors)

    paths = []
    try:
        reg = add_application(user, values, files, paths)
        db.session.commit()
    except IntegrityError:
        # the form was sent twice: the first one stands
        db.session.rollback()
        remove_files(paths)
        return redirect(url_for('registration.register'))
    except Exception:
        db.session.rollback()
        remove_files(paths)
        raise

    flash(f"Application sent to CENRO {reg.cenro}. You will be notified of "
          "their decision.", "success")
    return redirect(_detail_url(reg))


@registration_bp.route('/org/register/check')
def check_name():
    """Recorded organizations with a similar name, while typing. Open to
    guests: the sign-up form asks too."""
    return jsonify(_check((request.args.get('name') or '')[:150]))


@registration_bp.route('/org/registrations/<int:registration_id>/edit',
                       methods=['GET', 'POST'])
@login_required
def edit(registration_id):
    """A returned application: change it and send it again."""
    user = _me()
    reg = _load(registration_id, lock=request.method == 'POST')
    if reg.applicant_id != user.user_id:
        abort(403)
    if reg.status != RETURNED:
        flash("This application can no longer be changed.", "warning")
        return redirect(_detail_url(reg))

    if request.method == 'GET':
        form = {k: getattr(reg, k, None) or '' for k in FIELDS}
        form['proof_other'] = proof_label(reg)      # older ones have a code
        form['claim'] = str(reg.claimed_organization_id or 'different')
        return _form_page(form, reg)

    form = read_form()
    values, errors = form_problems(form)
    files, problem = proof_files(required=not reg.documents)
    if problem:
        errors['proof'] = problem
    elif errors and files:
        # a browser never sends chosen files back to the form
        errors['proof'] = "Choose your files again."
    if errors:
        flash("Please fix the fields marked below.", "danger")
        return _form_page(form, reg, errors)

    paths = []
    try:
        for key, value in values.items():
            setattr(reg, key, value)
        reg.status = PENDING
        reg.resubmitted_at = manila_now()
        _save_files(reg, files, paths)
        notify(cenro_admin_ids(reg.cenro),
               f"{user.username} changed and sent again the application for "
               f"{reg.organization_name}{claim_words(reg)}.", 'Membership',
               registration_id=reg.registration_id)
        log_action('resubmit_org_registration', 'organization_registration',
                   reg.registration_id,
                   f"Sent again: {reg.organization_name} (CENRO {reg.cenro})"
                   f"{claim_words(reg)}, {len(files)} new file(s)")
        db.session.commit()
    except Exception:
        db.session.rollback()
        remove_files(paths)
        raise
    flash(f"Sent again to CENRO {reg.cenro}.", "success")
    return redirect(_detail_url(reg))


# ----------------------------------------------------------------------
# one application
# ----------------------------------------------------------------------

@registration_bp.route('/org/registrations/<int:registration_id>')
@login_required
def detail(registration_id):
    user = _me()
    reg = _load(registration_id)
    if not can_see(user, reg):
        abort(403)
    reviewer = can_review(user, reg)
    deciding = reviewer and reg.status == PENDING
    claimed = reg.claimed_organization
    return render_template(
        'Orgregistration.html',
        active_page='orgs' if reviewer else 'my_org',
        reg=reg,
        is_reviewer=reviewer,
        is_applicant=user.user_id == reg.applicant_id,
        claim_reason=((match_reason(reg.organization_name,
                                    claimed.organization_name)
                       or 'Chosen by the applicant') if claimed else None),
        # the CENRO's own checks, only while there is something to decide
        similar=([m for m in find_matches(reg.organization_name)
                  if m['org'] is not claimed] if deciding else []),
        rivals=same_open_applications(reg) if deciding else [],
        problem=approval_problem(reg) if deciding else None,
    )


@registration_bp.route('/org/registrations/<int:registration_id>/withdraw',
                       methods=['POST'])
@login_required
def withdraw(registration_id):
    user = _me()
    reg = _load(registration_id, lock=True)
    if reg.applicant_id != user.user_id:
        abort(403)
    if reg.status not in OPEN:
        flash("This application was already decided.", "warning")
        return redirect(_detail_url(reg))
    reg.status = WITHDRAWN
    notify(cenro_admin_ids(reg.cenro),
           f"{user.username} withdrew the application for "
           f"{reg.organization_name}.", 'Membership',
           registration_id=reg.registration_id)
    log_action('withdraw_org_registration', 'organization_registration',
               reg.registration_id, f"Withdrew {reg.organization_name}")
    db.session.commit()
    flash("Application withdrawn.", "success")
    return redirect(_detail_url(reg))


@registration_bp.route('/org/registrations/<int:registration_id>/review',
                       methods=['POST'])
@login_required
def review(registration_id):
    """The CENRO approves, returns or rejects."""
    user = _me()
    reg = _load(registration_id, lock=True)
    if not can_review(user, reg):
        abort(403)
    back = redirect(_detail_url(reg))
    action = request.form.get('action')
    note = (request.form.get('note') or '').strip()
    if action not in REVIEW_ACTIONS:
        abort(400)
    if reg.status != PENDING:
        flash("This application is not waiting for a decision.", "warning")
        return back
    if action in ('return', 'reject') and not note:
        flash("Write a note. The applicant sees it.", "danger")
        return back

    name = reg.organization_name
    if action == 'approve':
        if reg.claimed_organization_id:
            # two people may claim one organization: decide one at a time
            Organization.query.filter_by(
                organization_id=reg.claimed_organization_id
            ).with_for_update().first()
        problem = approval_problem(reg)
        if problem:
            flash(problem, "danger")
            return back
        kind = 'existing' if reg.claimed_organization else 'new'
        org = apply_approval(reg)
        name = org.organization_name
        message = (f"CENRO {reg.cenro} approved your application. You are "
                   f"now the leader of {name}. Its invite link is under My "
                   "Organization.")
        outcome = (f"Approved: {reg.applicant.username} is now leader of "
                   f"{kind} organization {name}")
    elif action == 'return':
        message = (f"CENRO {reg.cenro} returned your application for {name}. "
                   f"Change it and send it again. Note: {note}")
        outcome = f"Returned {name}: {note}"
    else:
        message = (f"CENRO {reg.cenro} rejected your application for "
                   f"{name}. Note: {note}")
        outcome = f"Rejected {name}: {note}"

    apply_decision(reg, REVIEW_ACTIONS[action], user, note)
    notify([reg.applicant_id], message, 'Membership', actor_id=user.user_id,
           registration_id=reg.registration_id)
    log_action(f'{action}_org_registration', 'organization_registration',
               reg.registration_id, outcome)
    db.session.commit()
    flash(outcome, "success")
    return redirect(url_for('organization.organizations_list'))


@registration_bp.route('/org/registrations/documents/<int:document_id>')
@login_required
def document(document_id):
    """A proof of registration: the applicant and the covering CENRO only.
    The public static path to the files is closed (app/__init__.py)."""
    doc = db.session.get(OrganizationRegistrationDocument, document_id)
    if doc is None:
        abort(404)
    if not can_see(_me(), doc.registration):
        abort(403)
    return send_private_document(doc)
