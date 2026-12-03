"""
Registering an organization, or taking over a recorded one.

Most organizations were recorded from DENR contract files and have no
leader. Their real leader does not register a second copy: they claim the
recorded one, and approval makes them its leader.

    applicant sends -> Pending   (at sign-up the CENRO sees it once the
                                  applicant's email is verified)
    Pending   --approve--> Approved   (applicant becomes leader)
    Pending   --return-->  Returned   (note required)
    Pending   --reject-->  Rejected   (note required, final)
    Returned  --resend-->  Pending
    Pending / Returned --applicant--> Withdrawn

This module says what may happen. The routes say who may do it, and the
caller commits.
"""

import difflib
import re

from app.extensions import db
from app.models import (
    Location, Organization, OrganizationRegistration, Site, User,
)
from app.services.notify import notify
from app.utils.jurisdiction import CENRO_MUNICIPALITIES, cenro_for_municipality
from app.utils.organization import ensure_join_token, has_active_leader
from app.utils.timeutil import manila_now

PENDING = 'Pending'
RETURNED = 'Returned'
APPROVED = 'Approved'
REJECTED = 'Rejected'
WITHDRAWN = 'Withdrawn'
OPEN = (PENDING, RETURNED)

# What each status means, beside its pill.
MEANING = {
    PENDING: 'Pending CENRO verification',
    RETURNED: 'Returned by the CENRO for changes',
    APPROVED: 'Approved by the CENRO',
    REJECTED: 'Rejected by the CENRO',
    WITHDRAWN: 'Withdrawn by the applicant',
}

REVIEW_ACTIONS = {'approve': APPROVED, 'return': RETURNED, 'reject': REJECTED}

ORG_TYPES = (
    "People's Organization", 'Association', 'Cooperative',
    'Non-Government Organization', 'Barangay or Local Government',
    'School', 'Other',
)

# The proof is free text now: proof_type is 'Other' and proof_other holds
# it. The other codes are on older applications.
PROOF_TYPES = {
    'SEC': 'SEC registration',
    'CDA': 'CDA registration',
    'DOLE': 'DOLE registration',
    'LGU': 'LGU accreditation',
    'Other': 'Other',
}

SIMILAR_TEXT = ("A similar organization exists. Ask its leader for an "
                "invite link.")

# The import's stand-in for a contract with no partner name.
PLACEHOLDER_ORG = 'Unspecified Partner'


def municipalities():
    return sorted(m for ms in CENRO_MUNICIPALITIES.values() for m in ms)


def proof_label(reg):
    if reg.proof_other:
        return reg.proof_other
    return PROOF_TYPES.get(reg.proof_type, reg.proof_type)


# ----------------------------------------------------------------------
# similar names
# ----------------------------------------------------------------------

_SHORT = {'assoc': 'association', 'assn': 'association',
          'associations': 'association', 'coop': 'cooperative',
          'org': 'organization', 'brgy': 'barangay', 'bgy': 'barangay'}
_DROPPED = {'inc', 'incorporated', 'the'}
# Words many organizations share. They do not make two names similar.
_COMMON = {
    'association', 'cooperative', 'organization', 'group', 'council',
    'barangay', 'government', 'local', 'blgu', 'mlgu', 'lgu', 'municipal',
    'farmers', 'farmer', 'workers', 'planters', 'growers', 'irrigators',
    'developers', 'forest', 'tree', 'upland', 'watershed', 'management',
    'development', 'conservation', 'multipurpose', 'purpose', 'multi',
    'peoples', 'people', 'community', 'of', 'ng', 'ti', 'and', 'for', 'de',
}


def _words(name):
    text = re.sub(r"[-'’.]", '', (name or '').lower())
    words = re.sub(r'[^\w]+', ' ', text).split()
    return [_SHORT.get(w, w) for w in words
            if _SHORT.get(w, w) not in _DROPPED]


def name_key(name):
    """Equal for "Puyao Workers Association, Inc." and "Puyao Workers
    Assoc.,Inc": punctuation, spacing and "Inc." do not count."""
    return ''.join(_words(name))


def recorded_organization(name):
    """The organization already recorded under another spelling of this
    name, or None. One with a leader comes first, then the oldest."""
    key = name_key(name)
    if not key:
        return None
    same = [o for o in Organization.query.order_by(
                Organization.organization_id).all()
            if name_key(o.organization_name) == key]
    return min(same, key=lambda o: not has_active_leader(o), default=None)


def match_reason(name, other):
    """Why two names look like one organization, or None."""
    if not name_key(name) or not name_key(other):
        return None
    if name_key(name) == name_key(other):
        return 'Same name'
    mine = [w for w in _words(name) if w not in _COMMON]
    theirs = [w for w in _words(other) if w not in _COMMON]
    if not mine or not theirs:
        return None
    if set(mine) <= set(theirs) or set(theirs) <= set(mine):
        shared = ' '.join(w for w in mine if w in theirs)
        return f'Similar name: both have "{shared.title()}"'
    if difflib.SequenceMatcher(
            None, ''.join(mine), ''.join(theirs)).ratio() >= 0.85:
        return 'Similar name: almost the same spelling'
    return None


def _real_organizations():
    """Simulated organizations have no real leader, so nobody claims one."""
    return (Organization.query
            .filter(Organization.is_simulated.is_(False),
                    Organization.organization_name != PLACEHOLDER_ORG)
            .order_by(Organization.organization_name).all())


def recorded_names():
    return sorted({o.organization_name for o in _real_organizations()})


def find_matches(name):
    """Recorded organizations with the same or a similar name, the same
    names first: [{org, reason, exact, has_leader, sites}].

    Imported names can appear twice ("X, Inc." and "X,Inc."). When one
    copy has a leader, has_leader is True for both."""
    orgs = _real_organizations()
    led = {name_key(o.organization_name) for o in orgs if has_active_leader(o)}
    out = []
    for org in orgs:
        reason = match_reason(name, org.organization_name)
        if reason:
            out.append({
                'org': org, 'reason': reason,
                'exact': reason == 'Same name',
                'has_leader': name_key(org.organization_name) in led,
                'sites': Site.query.filter_by(
                    organization_id=org.organization_id).count(),
            })
    out.sort(key=lambda m: not m['exact'])
    return out


def name_taken(matches):
    """The same name already has a leader."""
    return any(m['exact'] and m['has_leader'] for m in matches)


def resolve_claim(name, cenro, choice):
    """
    What the applicant chose about similar names.

    choice is an organization id, 'different', or empty. Returns
    (claimed organization or None, problem or None).
    """
    matches = find_matches(name)
    if name_taken(matches):
        return None, SIMILAR_TEXT

    if (choice or '').isdigit():
        match = next((m for m in matches
                      if m['org'].organization_id == int(choice)), None)
        if match is None:
            return None, "Choose your organization from the list again."
        if match['has_leader']:
            return None, SIMILAR_TEXT
        org = match['org']
        if org.cenro and org.cenro != cenro:
            return None, (f"{org.organization_name} is under CENRO "
                          f"{org.cenro}. Choose a municipality there.")
        return org, None

    if not matches:
        return None, None
    # The same name in the same office is the same organization.
    if any(m['exact'] and m['org'].cenro in (None, cenro) for m in matches):
        return None, ("This organization is already recorded. Choose it in "
                      "the list under the name.")
    if choice == 'different':
        return None, None
    return None, ("A similar organization is already recorded. Say if it is "
                  "yours, in the list under the name.")


# ----------------------------------------------------------------------
# who and when
# ----------------------------------------------------------------------

def open_registration(user):
    """The applicant's one open application, or None."""
    if user is None:
        return None
    return OrganizationRegistration.query.filter(
        OrganizationRegistration.applicant_id == user.user_id,
        OrganizationRegistration.status.in_(OPEN)).first()


def can_review(user, reg):
    """Only an administrator of the CENRO that covers it."""
    return bool(user and user.role == 'admin' and user.cenro
                and user.cenro == reg.cenro)


def can_see(user, reg):
    """The applicant and that CENRO. Nobody else."""
    return bool(user and (user.user_id == reg.applicant_id
                          or can_review(user, reg)))


def cenro_admin_ids(cenro):
    return {u for (u,) in db.session.query(User.user_id).filter(
        User.role == 'admin', User.cenro == cenro,
        User.is_active.is_(True))}


def claim_words(reg):
    org = (db.session.get(Organization, reg.claimed_organization_id)
           if reg.claimed_organization_id else None)
    return (f", claims existing organization: {org.organization_name}"
            if org else '')


def tell_cenro(reg, applicant):
    """Tell the covering CENRO about a new application."""
    notify(cenro_admin_ids(reg.cenro),
           f"{applicant.username} applied to register "
           f"{reg.organization_name} ({reg.municipality})"
           f"{claim_words(reg)}.", 'Membership',
           registration_id=reg.registration_id)


def mark_verified(user):
    """
    The user's email address is proven. An application sent with the
    sign-up reaches the CENRO now. The caller commits.
    """
    if user.email_verified:
        return
    user.email_verified = True
    reg = open_registration(user)
    if reg:
        tell_cenro(reg, user)


def _visible():
    """Open applications of people whose email is verified. An unverified
    sign-up may be a fake, so nobody has to review it."""
    return (OrganizationRegistration.query
            .join(User, User.user_id == OrganizationRegistration.applicant_id)
            .filter(OrganizationRegistration.status.in_(OPEN),
                    User.email_verified.is_(True)))


def pending_for(cenro):
    """The CENRO's list: waiting for it first, then waiting for the
    applicant, oldest first."""
    rows = _visible().filter(
        OrganizationRegistration.cenro == cenro,
    ).order_by(OrganizationRegistration.submitted_at).all()
    return sorted(rows, key=lambda r: r.status != PENDING)


def same_open_applications(reg):
    """Other people's open applications for what looks like the same
    organization."""
    return [r for r in _visible().filter(
                OrganizationRegistration.registration_id
                != reg.registration_id).all()
            if (reg.claimed_organization_id
                and r.claimed_organization_id == reg.claimed_organization_id)
            or match_reason(reg.organization_name, r.organization_name)]


# ----------------------------------------------------------------------
# approval
# ----------------------------------------------------------------------

def approval_problem(reg):
    """Why this application cannot be approved now, or None. Things may
    have changed since it was sent."""
    who = reg.applicant
    if who is None or not who.is_active or not who.email_verified:
        return "The applicant's account is not active."
    if who.organization_id:
        return "The applicant has joined an organization since applying."
    matches = find_matches(reg.organization_name)
    org = reg.claimed_organization
    if org is not None and (has_active_leader(org) or name_taken(
            find_matches(org.organization_name))):
        return (f"{org.organization_name} has a leader now. Return or "
                "reject this application.")
    if name_taken(matches):
        return ("An organization with this name has a leader now. Return "
                "or reject this application.")
    if org is None and any(m['exact'] and m['org'].cenro in (None, reg.cenro)
                           for m in matches):
        return ("An organization with this name is recorded now. Return "
                "this application so the applicant can claim it.")
    return None


def _only_in(org, cenro):
    """True when none of the organization's sites is outside this CENRO."""
    sites = (db.session.query(Site.cenro, Location.municipality)
             .outerjoin(Location, Site.location_id == Location.location_id)
             .filter(Site.organization_id == org.organization_id).all())
    return all((c or cenro_for_municipality(m)) == cenro for c, m in sites)


def apply_approval(reg):
    """Make the applicant the leader of the claimed organization, or of a
    new one. Returns the organization."""
    org = reg.claimed_organization
    if org is None:
        org = Organization(organization_name=reg.organization_name,
                           organization_type=reg.organization_type,
                           cenro=reg.cenro)
        db.session.add(org)
        db.session.flush()
    elif org.cenro is None and _only_in(org, reg.cenro):
        # No office was recorded. One with sites under another CENRO
        # stays with the provincial office.
        org.cenro = reg.cenro
    ensure_join_token(org)

    who = reg.applicant
    who.organization_id = org.organization_id
    who.org_role = 'leader'
    who.org_status = 'active'
    reg.organization_id = org.organization_id
    return org


def apply_decision(reg, status, reviewer, note):
    reg.status = status
    reg.review_note = note or None
    reg.reviewed_by = reviewer.user_id
    reg.reviewed_at = manila_now()
