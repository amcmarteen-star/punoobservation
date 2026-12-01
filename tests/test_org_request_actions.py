"""
Leaders act on the request page; leaders withdraw forwarded requests;
the province returns a boundary to the CENRO.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  a leader sees Forward / Return / Reject on a Pending Org Approval
       request and can forward from there (back on the same page); a
       member only reads, and cannot post the action; the leader
       dashboard's "Review" opens the request page
    2  a leader withdraws a forwarded request while it is Pending CENRO:
       Cancelled, the CENRO is told, the audit log has it, the timeline
       says "Withdrawn by the organization"; once Under Review the leader
       is told "CENRO is already reviewing this. Contact them to withdraw."
       and nothing changes; a member cannot withdraw
    4  a returned boundary shows "Returned by province" with the reason on
       the CENRO's site page and in the Site Visits list

RUN

    python tests/test_org_request_actions.py

Exit code 0 when every check passes, 1 otherwise.
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from test_site_visit import make_temporary_site          # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Notification, Request, Site, SiteVisit, User,
)
from app.routes.organization import CENRO_REVIEWING     # noqa: E402
from app.services.request_timeline import build_timeline  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def person(username, org_id, org_role):
    u = User(username=username, email_address=f'{username}@synthetic.test',
             role='normal_user', is_active=True, must_change_password=False,
             email_verified=True, organization_id=org_id, org_role=org_role,
             org_status='active')
    u.set_password('synthetic-password')
    db.session.add(u)
    db.session.flush()
    return u


def client_for(app, u):
    c = app.test_client()
    base.login(c, u.user_id, u.username, u.role, None)
    return c


def new_request(requester_id, org_id, status):
    from app.models import Location
    loc = Location.query.filter_by(barangay='Bacag').first()
    r = Request(user_id=requester_id, location_id=loc.location_id,
                organization_id=org_id,
                request_type='New Planting Site', status=status,
                contact_name='Ana Reyes', contact_email='ana@synthetic.test',
                contact_number='09170000000')
    db.session.add(r)
    db.session.commit()
    return r.request_id


def run(app, s):
    org_id = db.session.get(Site, s.site_a_id).organization_id
    leader = person('syn_org_leader', org_id, 'leader')
    member = person('syn_org_member', org_id, 'member')
    db.session.commit()
    lc, mc = client_for(app, leader), client_for(app, member)
    member_id = member.user_id

    # ---- 1 -------------------------------------------------------------
    rid = new_request(member_id, org_id, 'Pending Org Approval')
    page = lc.get(f'/requests/{rid}').get_data(as_text=True)
    check('1 leader sees Forward / Return / Reject',
          all(t in page for t in ('Forward to CENRO', 'Return for changes', '>Reject<')))
    other = person('syn_org_member2', org_id, 'member')
    db.session.commit()
    page_m = client_for(app, other).get(f'/requests/{rid}').get_data(as_text=True)
    check('1 another member only reads: no buttons', 'Forward to CENRO' not in page_m)
    r = client_for(app, other).post(f'/requests/{rid}/org-action',
                                    data={'action': 'forward', 'next': 'request'})
    check('1 a member cannot post the action', r.status_code == 403, r.status_code)
    dash = lc.get('/dashboard').get_data(as_text=True)
    check('1 the dashboard "Review" opens the request page', f'href="/requests/{rid}?from=dashboard"' in dash)
    r = lc.post(f'/requests/{rid}/org-action', data={'action': 'forward', 'next': 'request'})
    base.fresh()
    check('1 forward from the request page: Pending CENRO, back on the page',
          db.session.get(Request, rid).status == 'Submitted'
          and r.headers.get('Location', '').endswith(f'/requests/{rid}'),
          r.headers.get('Location'))

    # ---- 2 -------------------------------------------------------------
    page = lc.get(f'/requests/{rid}').get_data(as_text=True)
    check('2 the leader is offered Withdraw while Pending CENRO', 'Withdraw request' in page)
    r = mc.post(f'/requests/{rid}/org-withdraw')
    check('2 a member cannot withdraw', r.status_code == 403, r.status_code)
    before = Notification.query.filter_by(user_id=s.cenro_admin_id, request_id=rid).count()
    lc.post(f'/requests/{rid}/org-withdraw')
    base.fresh()
    req = db.session.get(Request, rid)
    check('2 withdrawn: Cancelled', req.status == 'Cancelled', req.status)
    check('2 the CENRO is told',
          Notification.query.filter_by(user_id=s.cenro_admin_id, request_id=rid).count()
          == before + 1)
    check('2 the audit log has it',
          AuditLog.query.filter_by(action='org_withdraw', entity_id=rid).count() == 1)
    labels = [st['label'] for st in build_timeline(req)['steps']]
    check('2 the timeline says "Withdrawn by the organization"',
          'Withdrawn by the organization' in labels, labels)

    rid2 = new_request(member_id, org_id, 'Under Review')
    page = lc.get(f'/requests/{rid2}').get_data(as_text=True)
    check('2 Under Review: the page says the CENRO is reviewing', CENRO_REVIEWING in page)
    lc.post(f'/requests/{rid2}/org-withdraw')
    with lc.session_transaction() as sess:
        flashes = [m for _, m in sess.get('_flashes', [])]
    base.fresh()
    check('2 Under Review: withdraw refused, nothing changes',
          db.session.get(Request, rid2).status == 'Under Review'
          and CENRO_REVIEWING in flashes, flashes)

    # ---- 4 -------------------------------------------------------------
    from datetime import date
    sid = make_temporary_site(s, 'Returned Boundary Site')
    v = SiteVisit(site_id=sid, user_id=s.officer_id, visit_date=date.today(),
                  visit_type='Pre-planting check', finding='Suitable',
                  status='Approved', publication_status='Pending Publication',
                  boundary_geojson='{"type": "Polygon", "coordinates": [[[120.58, 15.92], [120.59, 15.92], [120.59, 15.93], [120.58, 15.92]]]}',
                  captured_area_ha=1.0)
    site = db.session.get(Site, sid)
    db.session.get(Request, site.source_request_id).status = 'Approved'
    db.session.add(v)
    db.session.commit()
    penro = app.test_client()
    base.as_penro(penro, s)
    penro.post(f'/admin/publications/visits/{v.visit_id}/publish',
               data={'action': 'return', 'publication_note': 'Corner 3 is in the river.'})
    cenro = app.test_client()
    base.as_cenro(cenro, s)
    page = cenro.get(f'/sites/{sid}/visits').get_data(as_text=True)
    check('4 the site page says "Returned by province" with the reason',
          'Returned by province' in page and 'Corner 3 is in the river.' in page)
    listing = cenro.get('/site-visits').get_data(as_text=True)
    check('4 the Site Visits list shows the stage', 'Returned by province' in listing)
    check('4 the CENRO is told',
          Notification.query.filter_by(user_id=s.cenro_admin_id, visit_id=v.visit_id).count() >= 1)


def main():
    app = create_app()
    app.config['TESTING'] = True
    app.config['MAIL_SERVER'] = ''
    app.config['WTF_CSRF_ENABLED'] = False
    try:
        with app.app_context():
            db.create_all()
            run(app, base.seed())
    finally:
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
