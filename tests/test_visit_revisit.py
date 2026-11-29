"""
Site visits: "Request revisit" replaces "Reject" (app/routes/visits.py).

Reuses the synthetic seed and throwaway SQLite database of
test_publish_boundary.py, and the site helpers of test_site_visit.py.

WHAT IS UNDER TEST

    1  the review form offers Approve / Request revisit, nothing
       pre-selected; a pre-planting visit with no boundary shows
       "No boundary: approving will not publish a site boundary"
    2  a revisit needs a reason
    3  a revisit keeps the visit (status "Revisit requested", the reason
       kept), reopens the assignment, notifies the officer with the
       reason, and the site page shows "Revisit needed"
    4  the officer records the visit again; the old visit stays listed
    5  reassign: a revisit sent to another officer of the CENRO moves the
       open assignment to them; both officers are notified
    6  the FAQ uses the new wording

RUN

    python tests/test_visit_revisit.py
"""

import os
import shutil
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from test_temporary_site import as_officer               # noqa: E402
from test_site_visit import (                            # noqa: E402
    assign, latest_visit, make_temporary_site, visit_form,
)
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    Notification, SiteVisit, User, VisitAssignment,
)
from app.routes import visits as visits_routes           # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def notes_for(user_id):
    base.fresh()
    return [n.message for n in Notification.query.filter_by(user_id=user_id)
            .order_by(Notification.notification_id).all()]


def run(app, s):
    officer = app.test_client()
    as_officer(officer, s)
    cenro = app.test_client()
    base.as_cenro(cenro, s)
    today = datetime.now(ZoneInfo('Asia/Manila')).date()

    # a second field officer of the same CENRO, for reassigning
    other = User(username='syn_officer_two', email_address='syn_officer2@example.test',
                 role='field_officer', cenro='Urdaneta City', is_active=True,
                 email_verified=True)
    other.set_password('Synthetic-pass-1')
    db.session.add(other)
    db.session.commit()
    other_id = other.user_id
    other_client = app.test_client()
    base.login(other_client, other_id, 'syn_officer_two', 'field_officer',
               'Urdaneta City')

    site_id = make_temporary_site(s, 'Revisit Test Site - Bacag')
    new_url = '/sites/%d/visits/new' % site_id
    assign(cenro, s, site_id)
    # a pre-planting check with no corner photos: no boundary
    officer.post(new_url, data=visit_form(today),
                 content_type='multipart/form-data')
    v = latest_visit(site_id)
    check('setup: the visit is pending, with no boundary',
          v is not None and v.status == 'Pending' and not v.boundary_geojson)
    visit_id = v.visit_id

    # 1 the review form
    page = cenro.get('/visits/%d' % visit_id).get_data(as_text=True)
    check('1 form offers Request revisit, not Reject',
          'value="Revisit requested"' in page and 'Request revisit' in page
          and 'value="Rejected"' not in page and '> Reject <' not in page)
    check('1 nothing is pre-selected',
          'name="status" value="Approved" required checked' not in page
          and 'checked' not in page.split('name="status"', 1)[1].split('</div>', 1)[0])
    check('1 no-boundary warning above Approve',
          'No boundary:</strong> approving will not publish a site boundary' in page
          and page.find('approving will not publish') < page.find('value="Approved"'))
    check('1 reassign list offers the CENRO\'s officers, current one selected',
          'name="officer_id"' in page and 'syn_officer_two' in page
          and '(did this visit)' in page)

    # 2 a reason is required
    cenro.post('/visits/%d/review' % visit_id, data={'status': 'Revisit requested'})
    check('2 a revisit without a reason is refused',
          latest_visit(site_id).status == 'Pending')

    # 3 revisit, same officer
    cenro.post('/visits/%d/review' % visit_id, data={
        'status': 'Revisit requested', 'review_note': 'Corners not walked.',
        'officer_id': str(s.officer_id)})
    base.fresh()
    v = db.session.get(SiteVisit, visit_id)
    check('3 the visit is kept, status "Revisit requested", reason kept',
          v is not None and v.status == 'Revisit requested'
          and v.review_note == 'Corners not walked.')
    a = VisitAssignment.query.filter_by(site_id=site_id).first()
    check('3 the assignment is open again, same officer',
          a.status == 'Open' and a.visit_id is None and a.officer_id == s.officer_id)
    msgs = notes_for(s.officer_id)
    check('3 the officer is notified with the reason',
          any('Revisit needed' in m and 'Corners not walked.' in m for m in msgs),
          msgs[-2:])
    page = officer.get('/sites/%d/visits' % site_id).get_data(as_text=True)
    check('3 the site page shows "Revisit needed" and the reason',
          'Revisit needed.' in page and 'Corners not walked.' in page)
    check('3 the old visit is listed as Revisit requested',
          'st-revisit">Revisit requested' in page)
    detail = officer.get('/visits/%d' % visit_id).get_data(as_text=True)
    check('3 the visit page shows the decision and reason',
          'Revisit requested' in detail and 'Reason: Corners not walked.' in detail)
    listing = cenro.get('/site-visits').get_data(as_text=True)
    check('3 Site Visits list says "Revisit needed"', 'Revisit needed' in listing)

    # 4 recorded again; the old one stays
    officer.post(new_url, data=visit_form(today),
                 content_type='multipart/form-data')
    base.fresh()
    visits = SiteVisit.query.filter_by(site_id=site_id).order_by(SiteVisit.visit_id).all()
    check('4 a new visit is recorded; the old one stays',
          len(visits) == 2 and visits[0].status == 'Revisit requested'
          and visits[1].status == 'Pending')
    page = officer.get('/sites/%d/visits' % site_id).get_data(as_text=True)
    check('4 "Revisit needed" clears once the visit is recorded again',
          'Revisit needed.' not in page)

    # 5 reassign
    second = visits[1].visit_id
    cenro.post('/visits/%d/review' % second, data={
        'status': 'Revisit requested', 'review_note': 'Send Two.',
        'officer_id': str(other_id)})
    base.fresh()
    a = VisitAssignment.query.filter_by(site_id=site_id).first()
    check('5 the open assignment moves to the other officer',
          a.status == 'Open' and a.officer_id == other_id)
    check('5 the first officer is told it was reassigned',
          any('reassigned to syn_officer_two' in m for m in notes_for(s.officer_id)))
    check('5 the new officer is told, with the reason',
          any('assigned a revisit' in m and 'Send Two.' in m
              for m in notes_for(other_id)))
    check('5 the new officer can record it; the first one cannot',
          other_client.get(new_url).status_code == 200
          and officer.get(new_url).status_code == 302)
    cenro.post('/visits/%d/review' % second, data={
        'status': 'Revisit requested', 'review_note': 'x', 'officer_id': '999999'})
    check('5 a revisit cannot be sent to an unknown officer',
          db.session.get(SiteVisit, second).status == 'Revisit requested')

    # 6 FAQ
    with open(os.path.join(ROOT, 'app', 'templates', 'partials', 'faq',
                           '_site_visits.html'), encoding='utf-8') as f:
        faq = f.read()
    check('6 FAQ explains Request revisit, no "rejects it"',
          'What does "Request revisit" do?' in faq
          and 'approves or rejects it' not in faq
          and 'no site boundary is published' in faq)


def main():
    app = create_app()
    app.config['TESTING'] = True
    app.config['MAIL_SERVER'] = ''
    app.config['WTF_CSRF_ENABLED'] = False
    photo_dir = os.path.join(base.TMPDIR, 'static')
    real_save = visits_routes.save_photo
    visits_routes.save_photo = (
        lambda f, _static, key, index: real_save(f, photo_dir, key, index))
    try:
        with app.app_context():
            db.create_all()
            run(app, base.seed())
    finally:
        visits_routes.save_photo = real_save
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
