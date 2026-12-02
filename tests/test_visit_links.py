"""
Visit notices and visit pages, seen by requesters and leaders.

Runs the real Flask routes against a throwaway SQLite database.

WHAT IS UNDER TEST

    A  a notice about a visit or a site opens the visit pages for staff,
       and the related request for a requester or leader (never a visit
       page): revisit, site approved, not suitable, and an old notice that
       carries only a visit or site link
    B  a requester or leader who opens a site-visit page is told
       "Site visit details are for CENRO staff..." and sent to the related
       request, or to My Requests when there is none they may see

RUN

    python tests/test_visit_links.py

Exit code 0 when every check passes, 1 otherwise.
"""

import os
import shutil
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from test_site_visit import make_temporary_site          # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import Notification, Site, SiteVisit, User  # noqa: E402
from app.routes.visits import STAFF_ONLY_MESSAGE         # noqa: E402
from app.services.notification_links import notification_url  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def url_as(app, role, n):
    """The notice's link as a user of this role sees it."""
    with app.test_request_context():
        from flask import session
        session['role'] = role
        return notification_url(n)


def run(app, s):
    site_id = make_temporary_site(s, 'Link Test Site')
    site = db.session.get(Site, site_id)
    req_id = site.source_request_id
    visit = SiteVisit(site_id=site_id, user_id=s.officer.user_id,
                      visit_date=date.today(), visit_type='Pre-planting check',
                      finding='Suitable')
    db.session.add(visit)
    db.session.commit()
    req_page = f'/requests/{req_id}'

    # ---- A: notices ----------------------------------------------------------
    # the three requester notices as visits.py writes them (request link only)
    for kind in ('revisit', 'site approved', 'not suitable'):
        n = Notification(user_id=s.citizen.user_id, notification_type='Request Update',
                         message=kind, request_id=req_id)
        check(f'A {kind}: requester opens the request',
              url_as(app, 'normal_user', n) == req_page, url_as(app, 'normal_user', n))

    old_visit = Notification(user_id=s.citizen.user_id, notification_type='Site Visit',
                             message='old', visit_id=visit.visit_id)
    old_site = Notification(user_id=s.citizen.user_id, notification_type='Site Visit',
                            message='old', site_id=site_id)
    check('A old visit-linked notice: requester gets the request',
          url_as(app, 'normal_user', old_visit) == req_page, url_as(app, 'normal_user', old_visit))
    check('A old site-linked notice: requester gets the request',
          url_as(app, 'normal_user', old_site) == req_page, url_as(app, 'normal_user', old_site))
    both = Notification(user_id=s.citizen.user_id, notification_type='Site Visit',
                        message='x', visit_id=visit.visit_id, request_id=req_id)
    check('A visit + request notice: requester gets the request',
          url_as(app, 'normal_user', both) == req_page)
    check('A officer still opens the visit',
          url_as(app, 'field_officer', old_visit) == f'/visits/{visit.visit_id}')
    check('A CENRO still opens the site visits',
          url_as(app, 'admin', old_site) == f'/sites/{site_id}/visits')
    plain = Site(location_id=site.location_id, site_name='No Request', cenro='Urdaneta City',
                 organization_id=site.organization_id, area_size_ha=1.0)
    db.session.add(plain)
    db.session.commit()
    orphan = Notification(user_id=s.citizen.user_id, notification_type='Site Visit',
                          message='x', site_id=plain.site_id)
    check('A no request behind it: My Requests',
          url_as(app, 'normal_user', orphan) == '/requests')

    # ---- B: pages ------------------------------------------------------------
    client = app.test_client()
    citizen = s.citizen
    base.join_seed_org(citizen.user_id)
    base.login(client, citizen.user_id, citizen.username, 'normal_user', None)

    def visit_page(path):
        r = client.get(path)
        with client.session_transaction() as sess:
            flashes = [m for _, m in sess.get('_flashes', [])]
            sess.pop('_flashes', None)
        return r.status_code, r.headers.get('Location', ''), flashes

    code, where, flashes = visit_page('/site-visits')
    check('B /site-visits: redirect to My Requests',
          code == 302 and where.endswith('/requests'), f'{code} {where}')
    check('B /site-visits: CENRO wording', STAFF_ONLY_MESSAGE in flashes, flashes)
    check('B the message names CENRO staff, not DENR',
          STAFF_ONLY_MESSAGE.startswith('Site visit details are for CENRO staff.')
          and 'DENR' not in STAFF_ONLY_MESSAGE)

    code, where, flashes = visit_page(f'/sites/{site_id}/visits')
    check('B site visits page: requester goes to the request',
          code == 302 and where.endswith(req_page), f'{code} {where}')
    check('B site visits page: CENRO wording', STAFF_ONLY_MESSAGE in flashes, flashes)

    code, where, _ = visit_page(f'/visits/{visit.visit_id}')
    check('B visit detail: requester goes to the request',
          code == 302 and where.endswith(req_page), f'{code} {where}')

    code, where, _ = visit_page(f'/sites/{site_id}/visits/new')
    check('B record-visit form: requester goes to the request',
          code == 302 and where.endswith(req_page), f'{code} {where}')

    # someone who may not see that request: My Requests
    stranger = User(username='syn_stranger', email_address='stranger@synthetic.test',
                    role='normal_user', is_active=True, must_change_password=False)
    stranger.set_password('synthetic-password')
    db.session.add(stranger)
    db.session.commit()
    base.join_seed_org(stranger.user_id)
    base.login(client, stranger.user_id, stranger.username, 'normal_user', None)
    code, where, _ = visit_page(f'/sites/{site_id}/visits')
    check('B stranger: My Requests, not the request',
          code == 302 and where.endswith('/requests'), f'{code} {where}')

    # staff are unaffected
    base.login(client, s.cenro_admin.user_id, s.cenro_admin.username, 'admin', 'Urdaneta City')
    check('B CENRO still opens the site visits page',
          client.get(f'/sites/{site_id}/visits').status_code == 200)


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
