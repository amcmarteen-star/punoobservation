"""
My Organization: request cards, leader roles, confirms.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  the My Organization page has no inline Forward / Return / Reject:
       each request is a one-line summary with "Review request ->" to the
       request page; that page's Back returns to My Organization
    2  a leader makes a member leader (the member is told, it is in the
       audit log); a plain member cannot
    3  step down: refused for the only leader, allowed once another active
       leader exists (the leader becomes a member)
    4  confirms: "Make a new link?" says the current link stops working;
       "Remove" names how many pending requests will be withdrawn

RUN

    python tests/test_org_leaders.py
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Location, Notification, Request, Site, User,
)

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  [{detail}]' if detail and not ok else ''))


def person(username, org_id, org_role):
    u = User(username=username, email_address=f'{username}@synthetic.test',
             role='normal_user', is_active=True, must_change_password=False,
             email_verified=True, organization_id=org_id, org_role=org_role,
             org_status='active')
    u.set_password('synthetic-password')
    db.session.add(u)
    db.session.flush()
    return u.user_id


def client(app, uid, name):
    c = app.test_client()
    base.login(c, uid, name, 'normal_user', None)
    return c


def role_of(uid):
    base.fresh()
    return db.session.get(User, uid).org_role


def run(app, s):
    org_id = db.session.get(Site, s.site_a_id).organization_id
    lead = person('syn_ol_leader', org_id, 'leader')
    mem = person('syn_ol_member', org_id, 'member')
    mem2 = person('syn_ol_member2', org_id, 'member')
    loc = Location.query.filter_by(barangay='Bacag').first()
    for status in ('Pending Org Approval', 'Pending Org Approval'):
        db.session.add(Request(user_id=mem2, location_id=loc.location_id,
                               organization_id=org_id, request_type='New Planting Site',
                               status=status, planting_density_per_ha=1667,
                               proposed_area_ha=2.5))
    db.session.commit()
    rid = Request.query.filter_by(user_id=mem2).first().request_id
    lc, mc = client(app, lead, 'syn_ol_leader'), client(app, mem, 'syn_ol_member')

    # ---- 1
    page = lc.get('/org/members').get_data(as_text=True)
    check('1 no inline decision forms on My Organization',
          'value="forward"' not in page and 'value="reject"' not in page
          and 'value="return"' not in page)
    check('1 one-line summary: planting type, area, barangay',
          'Timber (2 m × 3 m)' in page and '2.5 ha' in page and 'Bacag' in page)
    check('1 "Review request" opens the request page',
          f'/requests/{rid}?from=org' in page and 'Review request' in page)
    detail = lc.get(f'/requests/{rid}?from=org').get_data(as_text=True)
    check('1 the request page has the decisions, Back goes to My Organization',
          'Forward to CENRO' in detail and 'What should the member change?' in detail
          and 'Reason for rejecting' in detail
          and 'href="/org/members" class="rm-back"' in detail)

    # ---- 2
    r = mc.post(f'/org/{org_id}/leaders/{mem2}/appoint')
    check('2 a member cannot make a leader', r.status_code == 403, r.status_code)
    lc.post(f'/org/{org_id}/leaders/{mem}/appoint')
    check('2 a leader makes a member leader', role_of(mem) == 'leader')
    check('2 the member is told',
          Notification.query.filter(Notification.user_id == mem,
                                    Notification.message.contains('made you a leader')).count() == 1)
    check('2 it is in the audit log',
          AuditLog.query.filter_by(action='appoint_leader', entity_id=mem).count() == 1)

    # ---- 3 (two leaders now: lead and mem)
    page = lc.get('/org/members').get_data(as_text=True)
    check('3 "Step down" is offered while another leader exists', 'Step down' in page)
    lc.post(f'/org/{org_id}/leaders/step-down')
    check('3 stepping down leaves a member', role_of(lead) == 'member')
    # now mem is the only leader
    mlc = client(app, mem, 'syn_ol_member')
    page = mlc.get('/org/members').get_data(as_text=True)
    check('3 the only leader is not offered "Step down"', 'Step down' not in page)
    mlc.post(f'/org/{org_id}/leaders/step-down')
    check('3 ...and the route refuses it', role_of(mem) == 'leader')
    check('3 stepping down is audit-logged',
          AuditLog.query.filter_by(action='step_down_leader', entity_id=lead).count() == 1)

    # ---- 4
    page = mlc.get('/org/members').get_data(as_text=True)
    check('4 new link: "The current link will stop working."',
          'The current link will stop working.' in page)
    check('4 Remove names the requests that will be withdrawn',
          'Their 2 pending requests will be withdrawn.' in page)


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
