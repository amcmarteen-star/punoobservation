"""Organization membership: join links, approval, leaders, leaving.

Every route checks the actor and the target on the server. An ID in the
URL is never trusted on its own. A leader's own organization comes from
their account, not from the URL.

The rules are in app/utils/organization.py.
"""

import re

from flask import (
    Blueprint, render_template, request, redirect, url_for, session, flash,
    abort,
)

from app.extensions import db
from app.models import (
    Notification, Organization, OrganizationRegistration, Request, User,
)
from app.services.notify import active_leader_ids, notify
from app.services.org_registration import (
    match_reason, open_registration, pending_for,
)
from app.services.request_stage import (
    AT_ORGANIZATION, ORG_PENDING, SUBMITTED, WITHDRAWN, apply_org_action,
    notify_cenro, request_notice,
    org_action_problem,
)
from app.utils.timeutil import manila_now
from app.routes.auth import _render_register
from app.utils.audit import log_action
from app.utils.decorators import login_required
from app.utils.organization import (
    can_act_on, can_appoint_leaders, can_approve, can_view,
    clear_membership, ensure_join_token, find_org_by_token,
    has_active_leader, needs_organization, is_active_leader_of, is_last_active_leader, is_provincial,
    new_join_token,
)

org_bp = Blueprint('organization', __name__)

OPEN_APPLICATION = ("You have an open application to register an "
                    "organization. Withdraw it first, then open this link "
                    "again.")
INVALID_LINK = "This link no longer works. Ask your leader for the new one."


def _notify_leaders(org, message):
    """One Membership notice for each active leader of the organization."""
    for leader in User.query.filter(
            User.organization_id == org.organization_id,
            User.org_role == 'leader',
            User.org_status == 'active').all():
        db.session.add(Notification(
            user_id=leader.user_id,
            notification_type='Membership',
            message=message,
            is_read=False,
        ))


def _notify_member(user_id, message):
    """One Membership notice for one person."""
    db.session.add(Notification(
        user_id=user_id,
        notification_type='Membership',
        message=message,
        is_read=False,
    ))


def _current_user():
    user = db.session.get(User, session['user_id'])
    if user is None:
        abort(403)
    return user


def _load(org_id, user_id):
    """The organization and the target user, both must exist."""
    org = db.session.get(Organization, org_id)
    if org is None:
        abort(404)
    target = db.session.get(User, user_id)
    if target is None:
        abort(404)
    return org, target


def _members_url(org):
    return url_for('organization.org_members_page', org_id=org.organization_id)


# ----------------------------------------------------------------------
# Joining
# ----------------------------------------------------------------------

@org_bp.route('/my-organization')
@login_required
def no_org():
    """Where a partner account without an active membership lands: join,
    register, or see what it is waiting for."""
    user = _current_user()
    if not needs_organization(user):
        return redirect(url_for('dashboard.index'))
    org = (db.session.get(Organization, user.organization_id)
           if user.organization_id else None)
    application = open_registration(user)
    last = (OrganizationRegistration.query
            .filter_by(applicant_id=user.user_id)
            .order_by(OrganizationRegistration.registration_id.desc())
            .first())
    return render_template(
        'Orgnone.html', active_page='my_org',
        has_leader=has_active_leader(org) if org else False,
        application=application,
        # an approved one is over: they have since left that organization
        last_application=(last if last and last.status != 'Approved'
                          else None),
        old_requests=(Request.query.filter_by(user_id=user.user_id)
                      .order_by(Request.date_submitted.desc()).all()),
    )


@org_bp.route('/my-organization/invite', methods=['POST'])
@login_required
def open_invite():
    """A pasted invite link, or only its last part."""
    text = (request.form.get('invite_link') or '').strip()
    match = re.search(r'(?:/join/|^)([A-Za-z0-9_-]+)/?(?:[?#].*)?$', text)
    if not match:
        flash(INVALID_LINK, "danger")
        return redirect(url_for('organization.no_org'))
    return redirect(url_for('organization.join_page', token=match.group(1)))


@org_bp.route('/join/<token>')
def join_page(token):
    """The invite link. Anonymous people get the sign-up page with the
    organization named; signed-in people get a confirm page."""
    org = find_org_by_token(token)
    if org is None:
        return render_template('Orgjoin.html', org=None,
                               invalid=INVALID_LINK, blocked=None)

    if 'user_id' not in session:
        return _render_register(org=org)

    user = _current_user()
    blocked = None
    application = None
    if user.organization_id:
        blocked = "Leave your current organization in My Account first, then open this link again."
    else:
        application = open_registration(user)
        if application:
            blocked = OPEN_APPLICATION
    return render_template('Orgjoin.html', org=org, invalid=None,
                           blocked=blocked, application=application)


@org_bp.route('/join/<token>/request', methods=['POST'])
@login_required
def join_request(token):
    org = find_org_by_token(token)
    if org is None:
        flash(INVALID_LINK, "danger")
        return redirect(url_for('dashboard.index'))

    user = _current_user()
    if user.organization_id:
        flash("Leave your current organization in My Account first, then "
              "open the invite link again.", "danger")
        return redirect(url_for('dashboard.index'))

    reg = open_registration(user)
    if reg:
        flash(OPEN_APPLICATION, "danger")
        return redirect(url_for('registration.detail',
                                registration_id=reg.registration_id))

    user.organization_id = org.organization_id
    user.org_role = 'member'
    user.org_status = 'pending'
    _notify_leaders(org,
                    f"{user.username} asked to join {org.organization_name}. "
                    "Review the request under My Organization.")
    log_action('join_request', 'users', user.user_id,
               f"Asked to join {org.organization_name}")
    db.session.commit()
    flash(f"Request sent to {org.organization_name}. Your leader will "
          "review it.", "success")
    return redirect(url_for('dashboard.index'))


@org_bp.route('/org/leave', methods=['POST'])
@login_required
def leave_org():
    user = _current_user()
    if not user.organization_id:
        return redirect(url_for('dashboard.my_account'))

    if is_last_active_leader(user):
        flash("You are the last leader. Ask your CENRO to appoint another leader, then leave.", "danger")
        return redirect(url_for('dashboard.my_account'))

    org = db.session.get(Organization, user.organization_id)
    name = org.organization_name if org else "the organization"
    if user.org_status == 'pending':
        # they were never a member: take back the request to join
        clear_membership(user)
        log_action('cancel_join_request', 'users', user.user_id,
                   f"Cancelled the request to join {name}")
        db.session.commit()
        flash(f"Your request to join {name} was cancelled.", "success")
        return redirect(url_for('organization.no_org'))

    withdrawn = withdraw_org_requests(user, org, removed=False)
    clear_membership(user)
    log_action('leave_org', 'users', user.user_id, f"Left {name}")
    db.session.commit()
    flash(f"You have left {name}."
          + (f" {len(withdrawn)} pending request(s) were withdrawn."
             if withdrawn else ""), "success")
    return redirect(url_for('organization.no_org'))


def org_requests_to_withdraw(user):
    """The member's requests still with their organization (not yet
    forwarded to the CENRO): what leaving would withdraw."""
    if not user.organization_id:
        return []
    return Request.query.filter(
        Request.user_id == user.user_id,
        Request.organization_id == user.organization_id,
        Request.status.in_(AT_ORGANIZATION),
    ).order_by(Request.request_id).all()


def withdraw_org_requests(user, org, removed=False, actor_id=None):
    """
    Withdraw (status Cancelled) the member's requests still with the
    organization, audit-log each, and tell the requester and the leaders.
    Forwarded requests are untouched. Used when a member leaves
    (removed=False) or is removed by a leader (removed=True; actor_id is
    the person removing them, who is not told). The caller commits.
    """
    reqs = org_requests_to_withdraw(user)
    leaders = active_leader_ids(user.organization_id)
    org_name = org.organization_name if org else "the organization"
    if removed:
        why_member = f"you were removed from {org_name}"
        why_leaders = f"{user.username} was removed from {org_name}"
    else:
        why_member = f"you left {org_name}"
        why_leaders = f"{user.username} left {org_name}"
    for req in reqs:
        where = (f"{req.location.barangay}, {req.location.municipality}"
                 if req.location else "an unknown location")
        old = req.status
        req.status = WITHDRAWN
        log_action('withdraw_request', 'request', req.request_id,
                   f"{old} -> {WITHDRAWN}: {why_leaders}")
        told = notify([user.user_id],
                      f"Your request for {where} was withdrawn because "
                      f"{why_member}.", 'Request Update',
                      actor_id=actor_id, request_id=req.request_id)
        notify(leaders,
               f"{why_leaders}, so their request for {where} was withdrawn.",
               'Request Update', actor_id=actor_id or user.user_id,
               exclude=told | {user.user_id}, request_id=req.request_id)
    return reqs


# ----------------------------------------------------------------------
# Members page
# ----------------------------------------------------------------------

@org_bp.route('/org/members')
@login_required
def members_page():
    """A leader's own organization. Taken from the account, not the URL."""
    user = _current_user()
    org = (db.session.get(Organization, user.organization_id)
           if user.organization_id else None)
    if org is None or not is_active_leader_of(user, org):
        abort(403)
    return _members_view(org, user)


@org_bp.route('/org/<int:org_id>/members')
@login_required
def org_members_page(org_id):
    """Any organization the viewer may see: leaders, CENRO admins, the
    provincial office."""
    user = _current_user()
    org = db.session.get(Organization, org_id)
    if org is None:
        abort(404)
    if not can_view(user, org):
        abort(403)
    return _members_view(org, user)


def _members_view(org, user):
    waiting = (User.query
               .filter(User.organization_id == org.organization_id,
                       User.org_status == 'pending',
                       User.email_verified.is_(True))
               .order_by(User.username).all())
    members = (User.query
               .filter(User.organization_id == org.organization_id,
                       User.org_status == 'active')
               .order_by(User.org_role.desc(), User.username).all())

    # The link exists once a leader has been appointed. See appoint_leader.
    invite_url = (url_for('organization.join_page', token=org.join_token,
                          _external=True) if org.join_token else None)
    return render_template(
        'Orgmembers.html',
        active_page='my_org',
        org=org,
        me=user,
        waiting=waiting,
        members=members,
        invite_url=invite_url,
        can_approve=can_approve(user, org),
        can_appoint=can_appoint_leaders(user, org),
        # a leader makes another member leader, and may step down while
        # another active leader remains
        can_promote=is_active_leader_of(user, org),
        can_step_down=(is_active_leader_of(user, org)
                       and not is_last_active_leader(user)),
        org_requests=(Request.query
                      .filter(Request.organization_id == org.organization_id,
                              Request.status.in_(AT_ORGANIZATION))
                      .order_by(Request.date_submitted).all()),
        withdraw_counts=_withdraw_counts(org),
    )


def _withdraw_counts(org):
    """{user_id: requests still with the organization}: what removing
    that member would withdraw. Shown in the Remove confirmation."""
    rows = (db.session.query(Request.user_id, db.func.count(Request.request_id))
            .filter(Request.organization_id == org.organization_id,
                    Request.status.in_(AT_ORGANIZATION))
            .group_by(Request.user_id).all())
    return dict(rows)


# ----------------------------------------------------------------------
# Approving, rejecting, removing members
# ----------------------------------------------------------------------

@org_bp.route('/org/<int:org_id>/members/<int:user_id>/approve',
              methods=['POST'])
@login_required
def approve_member(org_id, user_id):
    actor = _current_user()
    org, target = _load(org_id, user_id)
    if not can_approve(actor, org) or not can_act_on(actor, org, target):
        abort(403)

    if target.org_status != 'pending' or not target.email_verified:
        flash("That person is no longer waiting for approval. The list below is up to date.", "warning")
        return redirect(_members_url(org))

    target.org_status = 'active'
    _notify_member(target.user_id,
                   f"You are now a member of {org.organization_name}.")
    log_action('approve_member', 'users', target.user_id,
               f"Approved {target.username} into {org.organization_name}")
    db.session.commit()
    flash(f"{target.username} is now a member.", "success")
    return redirect(_members_url(org))


@org_bp.route('/org/<int:org_id>/members/<int:user_id>/reject',
              methods=['POST'])
@login_required
def reject_member(org_id, user_id):
    actor = _current_user()
    org, target = _load(org_id, user_id)
    if not can_approve(actor, org) or not can_act_on(actor, org, target):
        abort(403)

    if target.org_status != 'pending':
        flash("That member is not waiting for approval.", "warning")
        return redirect(_members_url(org))

    name = target.username
    clear_membership(target)
    _notify_member(target.user_id,
                   f"Your request to join {org.organization_name} was not approved.")
    log_action('reject_member', 'users', target.user_id,
               f"Rejected {name} from {org.organization_name}")
    db.session.commit()
    flash(f"{name} was not approved.", "success")
    return redirect(_members_url(org))


@org_bp.route('/org/<int:org_id>/members/<int:user_id>/remove',
              methods=['POST'])
@login_required
def remove_member(org_id, user_id):
    actor = _current_user()
    org, target = _load(org_id, user_id)

    # Removing a leader needs a leader-level admin. Removing a member needs
    # approval rights. can_act_on also refuses leaders for other actors.
    if target.org_role == 'leader':
        allowed = can_appoint_leaders(actor, org)
    else:
        allowed = can_approve(actor, org)
    if not allowed or not can_act_on(actor, org, target):
        abort(403)

    if target.org_status not in ('active', 'pending'):
        flash("That person is no longer a member. The list below is up to date.", "warning")
        return redirect(_members_url(org))

    name = target.username
    withdrawn = withdraw_org_requests(target, org, removed=True,
                                      actor_id=actor.user_id)
    clear_membership(target)
    _notify_member(target.user_id,
                   f"You were removed from {org.organization_name}.")
    log_action('remove_member', 'users', target.user_id,
               f"Removed {name} from {org.organization_name}")
    db.session.commit()
    flash(f"{name} was removed from {org.organization_name}."
          + (f" {len(withdrawn)} pending request(s) were withdrawn."
             if withdrawn else ""), "success")
    return redirect(_members_url(org))


# ----------------------------------------------------------------------
# Leaders
# ----------------------------------------------------------------------

@org_bp.route('/org/<int:org_id>/leaders/<int:user_id>/appoint',
              methods=['POST'])
@login_required
def appoint_leader(org_id, user_id):
    """Make an active member a leader. The CENRO or the province may, and
    so may any active leader of the organization. The member is told."""
    actor = _current_user()
    org, target = _load(org_id, user_id)
    if (not (can_appoint_leaders(actor, org) or is_active_leader_of(actor, org))
            or target.organization_id != org.organization_id
            or target.user_id == actor.user_id):
        abort(403)

    if target.org_status != 'active':
        flash("Approve them as a member first, then make them leader.", "warning")
        return redirect(_members_url(org))
    if target.org_role == 'leader':
        flash(f"{target.username} is already a leader.", "warning")
        return redirect(_members_url(org))

    ensure_join_token(org)
    target.org_role = 'leader'
    _notify_member(target.user_id,
                   f"{actor.username} made you a leader of "
                   f"{org.organization_name}. You can now approve members "
                   "and review site requests.")
    log_action('appoint_leader', 'users', target.user_id,
               f"Made {target.username} leader of {org.organization_name}"
               f" (by {actor.username})")
    db.session.commit()
    flash(f"{target.username} is now a leader.", "success")
    return redirect(_members_url(org))


@org_bp.route('/org/<int:org_id>/leaders/step-down', methods=['POST'])
@login_required
def step_down(org_id):
    """A leader becomes a plain member again. Only while another active
    leader remains, so the organization is never left without one. The
    other leaders are told."""
    actor = _current_user()
    org = db.session.get(Organization, org_id)
    if org is None:
        abort(404)
    if not is_active_leader_of(actor, org):
        abort(403)
    if is_last_active_leader(actor):
        flash("You are the only leader. Make another member leader first, "
              "then step down.", "warning")
        return redirect(_members_url(org))
    actor.org_role = 'member'
    _notify_leaders(org, f"{actor.username} stepped down as a leader of "
                         f"{org.organization_name}.")
    log_action('step_down_leader', 'users', actor.user_id,
               f"{actor.username} stepped down as leader of "
               f"{org.organization_name}")
    db.session.commit()
    flash("You stepped down. You are now a member.", "success")
    return redirect(_members_url(org))


@org_bp.route('/org/<int:org_id>/leaders/<int:user_id>/remove',
              methods=['POST'])
@login_required
def remove_leader(org_id, user_id):
    actor = _current_user()
    org, target = _load(org_id, user_id)
    if (not can_appoint_leaders(actor, org)
            or target.organization_id != org.organization_id
            or target.user_id == actor.user_id):
        abort(403)

    if target.org_role != 'leader':
        flash(f"{target.username} is not a leader.", "warning")
        return redirect(_members_url(org))

    target.org_role = 'member'
    log_action('remove_leader', 'users', target.user_id,
               f"Removed {target.username} as leader of "
               f"{org.organization_name}")
    db.session.commit()
    flash(f"{target.username} is no longer a leader.", "success")
    return redirect(_members_url(org))


# ----------------------------------------------------------------------
# Join link
# ----------------------------------------------------------------------

@org_bp.route('/org/<int:org_id>/token/regenerate', methods=['POST'])
@login_required
def regenerate_token(org_id):
    actor = _current_user()
    org = db.session.get(Organization, org_id)
    if org is None:
        abort(404)
    if not can_approve(actor, org):
        abort(403)

    org.join_token = new_join_token()
    log_action('regenerate_join_link', 'organization', org.organization_id,
               f"New join link for {org.organization_name}. The old link "
               "no longer works.")
    db.session.commit()
    flash("A new invite link was made. The old link no longer works.",
          "success")
    return redirect(_members_url(org))


# ----------------------------------------------------------------------
# CENRO and provincial list
# ----------------------------------------------------------------------

@org_bp.route('/requests/<int:request_id>/org-action', methods=['POST'])
@login_required
def org_request_action(request_id):
    """
    A leader forwards, returns or rejects a member's request.

    The organization comes from the request itself, never from the URL or
    the form. Any leader of that organization may act. So may the CENRO
    when the organization has no active leader (can_approve decides).
    """
    actor = _current_user()
    req = db.session.get(Request, request_id)
    if req is None:
        abort(404)
    org = (db.session.get(Organization, req.organization_id)
           if req.organization_id else None)
    if org is None or not can_approve(actor, org):
        abort(403)

    action = (request.form.get('action') or '').strip()
    note = (request.form.get('note') or '').strip()
    # From the request page the leader goes back to it; from the members
    # page, back there. Only these two places, never a free URL.
    came_from = request.form.get('from')
    back_url = (url_for('dashboard.request_detail', request_id=req.request_id,
                        **({'from': came_from} if came_from in
                           ('org', 'dashboard', 'notifications', 'org-requests') else {}))
                if request.form.get('next') == 'request' else _members_url(org))
    problem = org_action_problem(req, action, note)
    if problem:
        flash(problem, "danger")
        return redirect(back_url)

    old = req.status
    new = apply_org_action(req, action, note, actor.user_id, manila_now())
    where = (f"{req.location.barangay}, {req.location.municipality}"
             if req.location else "an unknown location")

    if action == 'forward':
        requester = req.requester.username if req.requester else "a member"
        notify_cenro(req, request_notice(req, requester)
                     + f". Forwarded by {org.organization_name}.")
        told = f"Your organization forwarded your request for {where} to the CENRO."
        flash_text = "Forwarded to the CENRO."
    elif action == 'return':
        told = (f"Your organization asked for changes to your request for "
                f"{where}. Note: {note}")
        flash_text = "Returned to the member for changes."
    else:
        told = (f"Your organization rejected your request for {where}. "
                f"Reason: {note}")
        flash_text = "Request rejected."

    db.session.add(Notification(
        user_id=req.user_id,
        notification_type='Request Update',
        request_id=req.request_id,
        message=told,
        is_read=False,
    ))
    log_action(f'org_{action}', 'request', req.request_id,
               f"{old} -> {new} by {actor.username}: "
               f"{req.request_type} for {where}"
               + (f". Note: {note}" if note else ""))
    db.session.commit()

    flash(flash_text, "success")
    return redirect(back_url)


# Shown when a leader tries to take back a request the CENRO already holds.
CENRO_REVIEWING = "CENRO is already reviewing this. Contact them to withdraw."


@org_bp.route('/requests/<int:request_id>/org-withdraw', methods=['POST'])
@login_required
def org_withdraw_request(request_id):
    """
    A leader takes back a request the organization forwarded. Only while
    it waits for the CENRO (Submitted, shown as "Pending CENRO"); once the
    CENRO has started (Under Review) or decided, it is theirs. The CENRO
    and the requester are told, and the audit log keeps the line.
    """
    actor = _current_user()
    req = db.session.get(Request, request_id)
    if req is None:
        abort(404)
    org = (db.session.get(Organization, req.organization_id)
           if req.organization_id else None)
    if org is None or not is_active_leader_of(actor, org):
        abort(403)
    back = redirect(url_for('dashboard.request_detail', request_id=req.request_id))
    if req.status != SUBMITTED:
        flash(CENRO_REVIEWING, "warning")
        return back
    if req.created_site is not None:
        flash(CENRO_REVIEWING, "warning")
        return back

    where = (f"{req.location.barangay}, {req.location.municipality}"
             if req.location else "an unknown location")
    old = req.status
    req.status = WITHDRAWN
    notify_cenro(req, f"{org.organization_name} withdrew its request for "
                      f"{where} (request #{req.request_id}). No review is needed.")
    if req.user_id != actor.user_id:
        db.session.add(Notification(
            user_id=req.user_id, notification_type='Request Update',
            request_id=req.request_id, is_read=False,
            message=(f"Your organization withdrew your request for {where} "
                     "from the CENRO."),
        ))
    log_action('org_withdraw', 'request', req.request_id,
               f"{old} -> {WITHDRAWN} by {actor.username}: "
               f"{req.request_type} for {where}")
    db.session.commit()
    flash("Request withdrawn. The CENRO was told.", "success")
    return back


@org_bp.route('/org/organizations')
@login_required
def organizations_list():
    """Organizations in the admin's CENRO. The provincial office sees all."""
    user = _current_user()
    if user.role not in ('admin', 'superadmin'):
        abort(403)

    if is_provincial(user):
        orgs = Organization.query.order_by(Organization.organization_name).all()
    elif user.cenro:
        orgs = (Organization.query
                .filter(Organization.cenro == user.cenro)
                .order_by(Organization.organization_name).all())
    else:
        abort(403)

    rows = []
    for org in orgs:
        base = (User.organization_id == org.organization_id)
        rows.append({
            'org': org,
            'members': User.query.filter(
                base, User.org_status == 'active').count(),
            'leaders': User.query.filter(
                base, User.org_role == 'leader',
                User.org_status == 'active').count(),
            'waiting': User.query.filter(
                base, User.org_status == 'pending',
                User.email_verified.is_(True)).count(),
        })
    return render_template('Orglist.html', active_page='orgs', rows=rows,
                           provincial=is_provincial(user),
                           # only the CENRO verifies applications
                           applications=(None if is_provincial(user)
                                         else pending_for(user.cenro)),
                           match_reason=match_reason)
