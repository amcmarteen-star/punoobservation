"""
Where a notification leads.

One rule for the notifications page, the bell dropdown and its API, so a
notice always opens the same page wherever it is shown.

Request notices open the request's own page. Visit and site notices
open the visit pages for staff, and the related request for everyone else. The CENRO gets the CENRO's
detail page instead. Membership notices open the members page for a
leader, and My Account for everyone else.
"""

from flask import session, url_for

STAFF_ROLES = ('admin', 'superadmin')
# who may open site-visit pages (app/routes/visits.py)
VISIT_ROLES = ('field_officer', 'admin', 'superadmin')


def _source_request_id(n):
    """The request behind a visit or site notice, if any."""
    from app.extensions import db
    from app.models import Site, SiteVisit
    site = None
    if n.visit_id:
        visit = db.session.get(SiteVisit, n.visit_id)
        site = visit.site if visit else None
    elif n.site_id:
        site = db.session.get(Site, n.site_id)
    return site.source_request_id if site else None


def notification_url(n):
    staff = session.get('role') in STAFF_ROLES

    if n.report_id:
        if staff:
            return url_for('admin.review_report_detail', report_id=n.report_id)
        return url_for('dashboard.my_report_detail', report_id=n.report_id)
    if n.visit_id or n.site_id:
        if session.get('role') in VISIT_ROLES:
            if n.visit_id:
                return url_for('visits.visit_detail', visit_id=n.visit_id)
            return url_for('visits.site_visits', site_id=n.site_id)
        # A requester or leader never lands on a site-visit page (staff
        # only): the request it belongs to, else My Requests.
        req_id = n.request_id or _source_request_id(n)
        if req_id:
            return url_for('dashboard.request_detail', request_id=req_id)
        return url_for('dashboard.requests_page')
    if n.registration_id:
        return url_for('registration.detail',
                       registration_id=n.registration_id)
    if n.request_id:
        if staff:
            return url_for('admin.review_request_detail',
                           request_id=n.request_id)
        return url_for('dashboard.request_detail', request_id=n.request_id)
    if n.notification_type == 'Membership':
        recipient = n.user
        if recipient is not None and recipient.org_role == 'leader':
            return url_for('organization.members_page')
        return url_for('dashboard.my_account')
    if n.notification_type == 'New Request':
        if staff:
            return url_for('admin.review_requests')
        return url_for('dashboard.requests_page')
    if n.notification_type == 'Request Update':
        if staff:
            return url_for('admin.review_requests')
        return url_for('dashboard.requests_page')
    return None


# ----------------------------------------------------------------------
# an icon per notice
# ----------------------------------------------------------------------
# One table for the bell dropdown (via /api/notifications) and the
# notifications page, so a notice looks the same in both. The checkmark is
# kept for approvals only; any other request news gets the request icon.

import re

_APPROVED = re.compile(r"\b(is now approved|was approved|approved)\b", re.I)
_NOT_APPROVED = re.compile(r"\bnot approved\b", re.I)

NOTIF_ICONS = {
    # key: (css class, svg inner)
    'approved': ('type-approved', '<path d="M20 6 9 17l-5-5"/>'),
    'request': ('type-request',
                '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
                '<path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M12 18v-6"/><path d="M9 15h6"/>'),
    'update': ('type-update',
               '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>'
               '<path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>'),
    'report': ('type-report',
               '<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/>'
               '<path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>'),
    'visit': ('type-visit',
              '<path d="M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0"/>'
              '<circle cx="12" cy="10" r="3"/>'),
    'membership': ('type-membership',
                   '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>'
                   '<path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>'),
    'general': ('',
                '<path d="M10.268 21a2 2 0 0 0 3.464 0"/>'
                '<path d="M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326"/>'),
}


def notification_icon_key(n):
    """Which icon a notice gets. Approvals (of any type) get the check."""
    msg = n.message or ''
    if _APPROVED.search(msg) and not _NOT_APPROVED.search(msg):
        return 'approved'
    return {
        'New Request': 'request',
        'Request Update': 'update',
        'Report': 'report',
        'Site Visit': 'visit',
        'Membership': 'membership',
    }.get(n.notification_type, 'general')


def notification_icon(n):
    """(css class, svg inner markup) for a notice."""
    return NOTIF_ICONS[notification_icon_key(n)]
