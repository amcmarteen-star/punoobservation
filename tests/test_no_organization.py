"""
A partner account without an active membership: no organization, or still
waiting for approval.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  every page that needs a login is closed unless it is on the list
       (read from the app's own routes, so a new page is covered); pages
       guests can open stay open
    2  the page itself: join with a pasted link, register, the sidebar
    3  an open application replaces the two choices; a rejected one shows
       its note
    4  a pending member sees what they wait for and can take it back
    5  a removed member loses access on the next click; their requests and
       documents stay readable, but cannot be cancelled; the leader can
       still withdraw a request the CENRO holds
    6  after joining another organization, an old request still cannot be
       cancelled
    7  active members, leaders and staff are unaffected

RUN

    python tests/test_no_organization.py

Exit code 0 when every check passes, 1 otherwise.
"""

import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Location, Organization, OrganizationRegistration, Request,
    Site, User,
)
from app.utils.organization import NO_ORG_ENDPOINTS     # noqa: E402

RESULTS = []
HOME = '/my-organization'


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def person(app, name, org=None, org_role=None, status='active',
           role='normal_user', cenro=None):
    u = User(username=name, email_address=f'{name}@synthetic.test', role=role,
             cenro=cenro, is_active=True, email_verified=True,
             must_change_password=False, organization_id=org,
             org_role=org_role, org_status=status if org else None)
    u.set_password('synthetic-password-1')
    db.session.add(u)
    db.session.commit()
    c = app.test_client()
    base.login(c, u.user_id, name, role, cenro)
    return u.user_id, c


def sent_home(r):
    return r.status_code == 302 and r.headers.get('Location') == HOME


def text(c, url=HOME):
    return c.get(url).get_data(as_text=True)


def run(app, s):
    org = db.session.get(Site, s.site_a_id).organization_id
    row = db.session.get(Organization, org)
    row.join_token = 'syn-no-org-token'
    other = Organization(organization_name='Synthetic Second Org',
                         organization_type='POs')
    db.session.add(other)
    db.session.commit()
    other_id = other.organization_id

    lone, lc = person(app, 'syn_no_lone')
    _, leader = person(app, 'syn_no_leader', org, 'leader')
    member, mc = person(app, 'syn_no_member', org, 'member')
    waiting, wc = person(app, 'syn_no_waiting', org, 'member', 'pending')
    guest = app.test_client()

    # ---- 1
    gets, posts, open_gets = [], [], []
    for rule in app.url_map.iter_rules():
        view = app.view_functions[rule.endpoint]
        values = {a: ('x' if a in ('token', 'name', 'municipality', 'filename')
                      else 999999) for a in rule.arguments}
        with app.test_request_context():
            from flask import url_for
            url = url_for(rule.endpoint, **values)
        if getattr(view, 'needs_login', False):
            if rule.endpoint in NO_ORG_ENDPOINTS:
                continue
            (gets if 'GET' in rule.methods else posts).append(url)
        elif 'GET' in rule.methods and not rule.arguments:
            open_gets.append(url)

    def closed(c, url, post):
        r = c.post(url) if post else c.get(url)
        return (r.status_code == 403 if url.startswith('/api/')
                else sent_home(r))

    for who, c in (('no organization', lc), ('pending', wc)):
        bad = ([u for u in gets if not closed(c, u, False)]
               + [u for u in posts if not closed(c, u, True)])
        check(f'1 {who}: {len(gets) + len(posts)} login pages are closed',
              len(gets) > 5 and len(posts) > 5 and not bad, bad)
    known = {r.endpoint for r in app.url_map.iter_rules()}
    check('1 every name on the list is a real page',
          NO_ORG_ENDPOINTS <= known, NO_ORG_ENDPOINTS - known)
    for url in ('/gis-map', '/api/sites-geo', '/api/published-boundaries'):
        check(f'1 {url} is open, as for guests',
              guest.get(url).status_code == 200
              and lc.get(url).status_code == 200)
    check('1 no open page sends them in a circle', all(
        lc.get(u).headers.get('Location') != u for u in open_gets))
    for url in ('/account', '/notifications', '/api/notifications'):
        check(f'1 {url} still works', lc.get(url).status_code == 200)
    check('1 signing in ends on their page',
          lc.get('/', follow_redirects=True).request.path == HOME)

    # ---- 2
    page = text(lc)
    check('2 the two choices', 'Join with an invite link' in page
          and 'Register an organization' in page)
    nav = page.split('<nav class="sidebar-nav">')[1].split('</nav>')[0]
    links = re.findall(r'href="([^"]+)"', nav)
    check('2 the sidebar has only what they can open',
          HOME in links and '/gis-map' in links
          and not {'/dashboard', '/sites', '/requests'} & set(links), links)
    for pasted in ('http://localhost/join/syn-no-org-token',
                   ' https://x.test/join/syn-no-org-token?a=1 ',
                   'syn-no-org-token'):
        r = lc.post('/my-organization/invite', data={'invite_link': pasted})
        check(f'2 pasted "{pasted.strip()}" opens the invite',
              r.headers.get('Location') == '/join/syn-no-org-token')
    r = lc.post('/my-organization/invite', data={'invite_link': 'https://evil.test/'})
    check('2 anything else is refused and stays on this site', sent_home(r))

    # ---- 3
    reg = OrganizationRegistration(
        applicant_id=lone, organization_name='Synthetic Hope',
        organization_type='Association', municipality='Villasis',
        cenro='Urdaneta City', contact_name='x', contact_number='09171234567',
        proof_type='SEC', status='Pending')
    db.session.add(reg)
    db.session.commit()
    page = text(lc)
    check('3 an open application replaces the choices',
          'Pending CENRO verification' in page
          and 'Join with an invite link' not in page)
    reg.status, reg.review_note = 'Rejected', 'Proof has expired'
    db.session.commit()
    page = text(lc)
    check('3 a rejected one shows its note, and the choices are back',
          'Proof has expired' in page and 'Join with an invite link' in page)

    # ---- 4
    page = text(wc)
    check('4 pending: says who decides', 'Waiting for your leader' in page
          and 'Cancel my request to join' in page
          and 'Join with an invite link' not in page)
    r = wc.post('/org/leave')
    base.fresh()
    check('4 taking it back clears the membership and is audit-logged',
          sent_home(r) and db.session.get(User, waiting).organization_id is None
          and AuditLog.query.filter_by(action='cancel_join_request',
                                       entity_id=waiting).count() == 1)

    # ---- 5
    loc = Location.query.filter_by(barangay='Bacag').first()
    ids = []
    for _ in range(2):
        q = Request(user_id=member, location_id=loc.location_id,
                    organization_id=org, request_type='New Planting Site',
                    status='Submitted')
        db.session.add(q)
        db.session.flush()
        ids.append(q.request_id)
    db.session.commit()
    check('5 a member sees their dashboard', mc.get('/dashboard').status_code == 200)
    check('5 and a Cancel button',
          f'/requests/{ids[0]}/cancel' in text(mc, '/requests'))
    leader.post(f'/org/{org}/members/{member}/remove')
    check('5 removed: closed on the next click', sent_home(mc.get('/dashboard')))
    check('5 their requests are listed', f'/requests/{ids[0]}"' in text(mc))
    page = text(mc, f'/requests/{ids[0]}')
    check('5 and open, with a way back',
          f'Request #{ids[0]}' in page and f'href="{HOME}" class="rm-back"' in page)
    r = mc.post(f'/requests/{ids[0]}/cancel')
    base.fresh()
    check('5 but cannot be cancelled',
          sent_home(r) and db.session.get(Request, ids[0]) is not None)
    leader.post(f'/requests/{ids[0]}/org-withdraw')
    base.fresh()
    check('5 the leader can still withdraw it',
          db.session.get(Request, ids[0]).status == 'Cancelled')

    # ---- 6
    u = db.session.get(User, member)
    u.organization_id, u.org_role, u.org_status = other_id, 'member', 'active'
    db.session.commit()
    check('6 in a new organization: no Cancel button on the old request',
          f'/requests/{ids[1]}"' in text(mc, '/requests')
          and f'/requests/{ids[1]}/cancel' not in text(mc, '/requests'))
    mc.post(f'/requests/{ids[1]}/cancel')
    base.fresh()
    check('6 and a direct cancel is refused',
          db.session.get(Request, ids[1]) is not None)

    # ---- 7
    check('7 an active member is sent on to the dashboard',
          mc.get(HOME).headers.get('Location') == '/dashboard')
    for role, cenro, name in (('admin', 'Urdaneta City', 'syn_no_admin'),
                              ('field_officer', 'Urdaneta City', 'syn_no_fo'),
                              ('superadmin', None, 'syn_no_super')):
        _, c = person(app, name, role=role, cenro=cenro)
        check(f'7 {role}: dashboard and sites open as before',
              c.get('/dashboard').status_code == 200
              and c.get('/sites').status_code == 200)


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
