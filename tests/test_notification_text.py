"""
Notification wording, links, order and icons.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  a request notice reads "Request #<n> from <user>: <barangay>,
       <municipality>" and links to that request's detail page
    2  an organization name ending in "." gives one period, not "Inc.."
       ("..." stays)
    3  the bell dropdown lists unread first, then recent read ones, 8 at
       most; the notifications page keeps the whole history
    4  the checkmark icon is for approvals only; other notices get their
       type's icon

RUN

    python tests/test_notification_text.py
"""

import os
import shutil
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    Location, Notification, Organization, Request, Site, User,
)
from app.services.notification_links import (           # noqa: E402
    notification_icon_key, notification_url,
)
from app.utils.timeutil import manila_now               # noqa: E402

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
    return u


def run(app, s):
    org_id = db.session.get(Site, s.site_a_id).organization_id
    org = db.session.get(Organization, org_id)
    org.organization_name = 'Green Hope Inc.'
    leader = person('syn_nt_leader', org_id, 'leader')
    member = person('syn_nt_member', org_id, 'member')
    loc = Location.query.filter_by(barangay='Bacag').first()
    req = Request(user_id=member.user_id, location_id=loc.location_id,
                  organization_id=org_id, request_type='New Planting Site',
                  status='Pending Org Approval', contact_name='Ana Reyes')
    db.session.add(req)
    db.session.commit()
    rid = req.request_id
    leader_id, cenro_id = leader.user_id, s.cenro_admin_id

    lc = app.test_client()
    base.login(lc, leader_id, 'syn_nt_leader', 'normal_user', None)
    lc.post(f'/requests/{rid}/org-action', data={'action': 'forward'})
    base.fresh()

    # ---- 1 + 2
    n = (Notification.query.filter_by(user_id=cenro_id, request_id=rid)
         .order_by(Notification.notification_id.desc()).first())
    msg = n.message if n else ''
    check('1 "Request #<n> from <user>: <barangay>, <municipality>"',
          msg.startswith(f'Request #{rid} from syn_nt_member: Bacag, Villasis'), msg)
    with app.test_request_context():
        from flask import session
        session['role'] = 'admin'
        check('1 it links to the request (CENRO detail page)',
              n is not None and notification_url(n) == f'/admin/requests/{rid}',
              notification_url(n) if n else None)
        session['role'] = 'normal_user'
        check('1 ...and to the request page for a member',
              n is not None and notification_url(n) == f'/requests/{rid}')
    check('2 no double period after "Inc."', 'Inc..' not in msg and msg.endswith('Inc.'), msg)
    check('2 a real "..." is kept',
          Notification(message='Wait... ok').message == 'Wait... ok')
    check('1 no "Review it under My Organization" left',
          Notification.query.filter(Notification.message.contains('under My Organization'))
          .filter(Notification.request_id.isnot(None)).count() == 0)

    # ---- 3 dropdown order
    uid = s.officer_id
    Notification.query.filter_by(user_id=uid).delete()
    now = manila_now()
    for i in range(6):        # 6 read, newer
        db.session.add(Notification(user_id=uid, notification_type='Report',
                                    message=f'read {i}', is_read=True,
                                    created_at=now - timedelta(minutes=i)))
    for i in range(3):        # 3 unread, older
        db.session.add(Notification(user_id=uid, notification_type='Report',
                                    message=f'unread {i}', is_read=False,
                                    created_at=now - timedelta(days=2, minutes=i)))
    db.session.commit()
    oc = app.test_client()
    base.login(oc, uid, s.officer_name, 'field_officer', 'Urdaneta City')
    items = oc.get('/api/notifications').get_json()['notifications']
    states = [x['is_read'] for x in items]
    check('3 unread first, then read', states[:3] == [False] * 3 and all(states[3:]), states)
    check('3 at most 8', len(items) == 8, len(items))
    check('3 each carries its day header and time',
          all(x.get('day') and x.get('time') for x in items))
    page = oc.get('/notifications?tab=all').get_data(as_text=True)
    check('3 the page keeps the whole history', all(f'read {i}' in page for i in range(6))
          and all(f'unread {i}' in page for i in range(3)))

    # ---- 4 icons
    def key(message, kind='Request Update'):
        return notification_icon_key(Notification(message=message, notification_type=kind))
    check('4 an approval gets the check', key('Your reforestation request is now Approved.') == 'approved')
    check('4 a rejection does not', key('Your organization rejected your request.') == 'update')
    check('4 a new request gets the request icon', key(f'Request #{rid} from x: y, z.', 'New Request') == 'request')
    check('4 a site visit gets its own icon', key('A revisit was requested.', 'Site Visit') == 'visit')
    check('4 "not approved" is no approval', key('The visit was not approved.') == 'update')
    check('4 the API sends the icon',
          all(x.get('icon_svg') for x in items))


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
