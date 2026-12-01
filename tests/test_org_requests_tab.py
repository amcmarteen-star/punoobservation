"""
Organization requests tab and "Our organization's sites".

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  a member's "Organization requests" tab lists every request of the
       organization (any member, every status), with who sent it; read
       only: no Review or Withdraw buttons, no contact details
    2  a leader gets "Review" on a request waiting for the organization and
       "Withdraw" on one waiting for the CENRO
    3  a forwarded request stays visible to the organization after the
       CENRO decides
    4  someone outside an organization gets no tab (the address falls back
       to their own requests)
    5  Reforestation Sites: "Our organization's sites" for members only,
       and it leaves out another organization's site

RUN

    python tests/test_org_requests_tab.py
"""

import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import Location, Organization, Request, Site, User  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  [{detail}]' if detail and not ok else ''))


def person(username, org_id, org_role):
    u = User(username=username, email_address=f'{username}@synthetic.test',
             role='normal_user', is_active=True, must_change_password=False,
             email_verified=True, organization_id=org_id, org_role=org_role,
             org_status='active' if org_id else None)
    u.set_password('synthetic-password')
    db.session.add(u)
    db.session.flush()
    return u.user_id


def client(app, uid, name):
    c = app.test_client()
    base.login(c, uid, name, 'normal_user', None)
    return c


def run(app, s):
    org_id = db.session.get(Site, s.site_a_id).organization_id
    lead = person('syn_ot_leader', org_id, 'leader')
    m1 = person('syn_ot_member1', org_id, 'member')
    m2 = person('syn_ot_member2', org_id, 'member')
    loner = person('syn_ot_loner', None, None)
    loc = Location.query.filter_by(barangay='Bacag').first()

    def req(uid, status):
        r = Request(user_id=uid, location_id=loc.location_id, organization_id=org_id,
                    request_type='New Planting Site', status=status,
                    contact_name='Private Person', contact_number='09175550000',
                    contact_email='private@synthetic.test')
        db.session.add(r)
        db.session.flush()
        return r.request_id
    pending = req(m2, 'Pending Org Approval')
    waiting = req(m2, 'Submitted')
    forwarded = req(m2, 'Submitted')
    db.session.commit()

    mc, lc = client(app, m1, 'syn_ot_member1'), client(app, lead, 'syn_ot_leader')

    # ---- 1
    page = mc.get('/requests?tab=org&status=all').get_data(as_text=True)
    check('1 the tab is there', 'Organization requests' in page and 'aria-current="page">Organization requests' in page)
    check('1 every request of the organization, from another member',
          all(f'#{i}<' in page for i in (pending, waiting, forwarded)))
    check('1 who sent it', 'syn_ot_member2' in page)
    check('1 read-only: no Review or Withdraw', '>Review<' not in page and '>Withdraw<' not in page)
    check('1 no contact details in the list', '09175550000' not in page and 'private@synthetic.test' not in page)
    detail = mc.get(f'/requests/{pending}').get_data(as_text=True)
    check('1 the request page opens read-only, contacts hidden',
          '09175550000' not in detail and 'Forward to CENRO' not in detail)
    check('1 the date headers are there', 'date-head' in page)

    # ---- 2
    page = lc.get('/requests?tab=org&status=all').get_data(as_text=True)
    check('2 leader: Review on the pending request',
          f'/requests/{pending}?from=org-requests">Review<' in page)
    check('2 leader: Withdraw on the request waiting for the CENRO',
          f'/requests/{waiting}/org-withdraw' in page)
    detail = lc.get(f'/requests/{pending}').get_data(as_text=True)
    check('2 the leader sees the contacts on the request page', '09175550000' in detail)

    # ---- 3
    db.session.get(Request, forwarded).status = 'Approved'
    db.session.commit()
    page = mc.get('/requests?tab=org&status=all').get_data(as_text=True)
    check('3 approved, and still in the organization tab', f'#{forwarded}<' in page)
    check('3 the member can still open it', mc.get(f'/requests/{forwarded}').status_code == 200)
    page = mc.get('/requests?tab=org&status=Approved').get_data(as_text=True)
    check('3 the status filter works on the tab', f'#{forwarded}<' in page and f'#{pending}<' not in page)

    # ---- 4
    page = client(app, loner, 'syn_ot_loner').get('/requests?tab=org').get_data(as_text=True)
    check('4 no organization: no tab, own requests only',
          'Organization requests' not in page and f'#{pending}<' not in page)

    # ---- 5
    other_org = Organization(organization_name='Another Org', organization_type='Partner/Contractor')
    db.session.add(other_org)
    db.session.flush()
    theirs = Site(location_id=loc.location_id, organization_id=other_org.organization_id,
                  site_name='Another Org Site', site_code='AO-1', area_size_ha=1.0,
                  cenro='Urdaneta City', penro='Pangasinan')
    db.session.add(theirs)
    db.session.commit()
    page = mc.get('/sites').get_data(as_text=True)
    check('5 members get "Our organization\'s sites"', "Our organization&#39;s sites" in page
          or "Our organization's sites" in page)
    check("5 without the filter the other organization's site is listed",
          'Another Org Site' in page)
    page = mc.get('/sites?ours=1').get_data(as_text=True)
    check("5 the filter leaves out another organization's site", 'Another Org Site' not in page)
    page = client(app, loner, 'syn_ot_loner').get('/sites').get_data(as_text=True)
    check('5 someone outside an organization gets no filter',
          "Our organization" not in page)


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
