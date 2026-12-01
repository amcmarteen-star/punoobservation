"""
Panel items A-C: the request detail page, the timeline order, and the
barangay border check on site visit and monitoring photos.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py). Photos go to a temporary
folder.

WHAT IS UNDER TEST

    A  the request detail page shows everything submitted (type, place,
       map preview + area, planting type + estimated seedlings, land
       ownership, current land use, description, suggested species "not
       stored", contact name/number/email, documents), the same for the
       requester, the organization's leader and the CENRO
    B  "Where it is now" lists the final step first and Submitted last,
       marks the current step, and says "Waiting since today" on day 0
    C  the border check: a photo inside the barangay passes; one 200 m
       outside is refused; one 15 m outside (within the 30 m tolerance)
       passes; a photo with no GPS is refused; a submission that
       skips the form's check is refused by the server with the form's
       message, and nothing is saved

RUN

    python tests/test_request_panel.py

Exit code 0 when every check passes, 1 otherwise.
"""

import io
import math
import os
import re
import shutil
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from test_temporary_site import (                       # noqa: E402
    CENTRE_LAT, CENTRE_LON, gps_photo, as_officer,
)
from test_site_visit import assign, make_temporary_site, visit_form  # noqa: E402
from PIL import Image                                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    Request, RequestAttachment, SiteVisit, SiteVisitPhoto, User,
)
from app.routes import visits as visits_routes           # noqa: E402
from app.services.monitoring import (                    # noqa: E402
    BORDER_TOLERANCE_M, metres_outside,
)
from app.services.request_timeline import build_timeline  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def plain_photo(name):
    """A JPEG with no EXIF at all: no GPS."""
    buf = io.BytesIO()
    Image.new('RGB', (40, 30), (120, 120, 120)).save(buf, 'JPEG')
    buf.seek(0)
    return (buf, name)


def point_outside(geom, metres):
    """A point about `metres` outside the outline, east of the centre."""
    m_lon = 111320.0 * math.cos(math.radians(CENTRE_LAT))
    lo, hi = 0.0, 0.2                        # degrees east of the centre
    for _ in range(60):                     # first point just past the edge
        mid = (lo + hi) / 2
        if metres_outside(CENTRE_LON + mid, CENTRE_LAT, geom) > 0:
            hi = mid
        else:
            lo = mid
    lng = CENTRE_LON + hi + metres / m_lon
    return CENTRE_LAT, lng


# ----------------------------------------------------------------------
# A + B
# ----------------------------------------------------------------------

def run_request_page(app, s):
    site_id = make_temporary_site(s, 'Panel Test Site')
    from app.models import Site
    req = db.session.get(Request, db.session.get(Site, site_id).source_request_id)
    req.planting_density_per_ha = 1667            # Timber, 2 m x 3 m
    req.estimated_seedlings = 31673
    req.land_ownership = 'Public land'
    req.land_cover = 'Grassland'
    req.description = 'Hillside above the creek, needs fencing.'
    req.contact_number = '09171234567'
    req.proposed_area_ha = 19.0
    db.session.add(RequestAttachment(request_id=req.request_id,
                                     file_url='uploads/requests/x.pdf',
                                     original_name='endorsement.pdf',
                                     mime_type='application/pdf'))
    leader = User(username='syn_panel_leader', email_address='pl@synthetic.test',
                  role='normal_user', is_active=True, must_change_password=False,
                  organization_id=req.organization_id or s.citizen.organization_id,
                  org_role='leader', org_status='active')
    leader.set_password('synthetic-password')
    db.session.add(leader)
    req.organization_id = leader.organization_id
    db.session.commit()

    expected = ['New Planting Site', 'Bacag, Villasis', '19.0 ha', 'drawn on the map',
                'Timber (2 m × 3 m)', '1,667 seedlings per ha', '31,673',
                'Public land', 'Grassland', 'Hillside above the creek',
                'Suitable species for this site', 'Juan dela Cruz', '09171234567',
                'juan.contact@synthetic.test', 'endorsement.pdf', 'id="rs-map"']

    viewers = {
        'requester': (s.citizen.user_id, s.citizen.username, 'normal_user', None),
        'leader': (leader.user_id, leader.username, 'normal_user', None),
        'CENRO': (s.cenro_admin.user_id, s.cenro_admin.username, 'admin', 'Urdaneta City'),
    }
    for who, (uid, name, role, cenro) in viewers.items():
        c = app.test_client()
        base.login(c, uid, name, role, cenro)
        r = c.get(f'/requests/{req.request_id}')
        page = r.get_data(as_text=True)
        missing = [e for e in expected if e not in page]
        check(f'A {who}: /requests/{req.request_id} shows every submitted field',
              r.status_code == 200 and not missing, f'{r.status_code} missing {missing}')
    c = app.test_client()
    base.as_cenro(c, s)
    page = c.get(f'/admin/requests/{req.request_id}').get_data(as_text=True)
    missing = [e for e in expected if e not in page]
    check('A CENRO review page shows the same block', not missing, missing)

    # ---- B: newest first
    steps = build_timeline(req)['steps']
    labels = [st['label'] for st in steps]
    page_r = app.test_client()
    base.login(page_r, s.citizen.user_id, s.citizen.username, 'normal_user', None)
    page = page_r.get(f'/requests/{req.request_id}').get_data(as_text=True)
    block = page[page.index('class="req-steps"'):]
    pos = [block.find(f'<strong>{l}</strong>') for l in labels]
    check('B the final step is listed first and Submitted last',
          all(p >= 0 for p in pos) and pos == sorted(pos, reverse=True), list(zip(labels, pos)))
    check('B the current step is highlighted',
          'is-here' in block and 'aria-current="step"' in block and '>Now<' in block)
    check('B day 0 reads "Waiting since today"',
          'Waiting since today' in block and 'Waiting 0 days' not in block)


# ----------------------------------------------------------------------
# C
# ----------------------------------------------------------------------

def run_border(app, s):
    from app.routes.dashboard import _load_barangay_geometry
    with app.test_request_context():
        geom = _load_barangay_geometry('Villasis', 'Bacag')
    check('C Bacag has an outline to test against', geom is not None)
    if geom is None:
        return
    check('C inside: 0 m outside', metres_outside(CENTRE_LON, CENTRE_LAT, geom) == 0)
    near = point_outside(geom, 15)
    far = point_outside(geom, 200)
    d_near = metres_outside(near[1], near[0], geom)
    d_far = metres_outside(far[1], far[0], geom)
    check('C 15 m point is within the 30 m tolerance', 0 < d_near <= BORDER_TOLERANCE_M, d_near)
    check('C 200 m point is beyond the tolerance', d_far > BORDER_TOLERANCE_M, d_far)

    today = date.today()
    cenro = app.test_client()
    base.as_cenro(cenro, s)
    officer = app.test_client()
    as_officer(officer, s)

    def submit(site_id, site_photos):
        assign(cenro, s, site_id)
        data = visit_form(today)
        data['site_photos'] = site_photos
        before = SiteVisit.query.filter_by(site_id=site_id).count()
        r = officer.post(f'/sites/{site_id}/visits/new', data=data,
                         content_type='multipart/form-data')
        base.fresh()
        after = SiteVisit.query.filter_by(site_id=site_id).count()
        return r, after - before

    sid = make_temporary_site(s, 'Border Test Site')

    r, made = submit(sid, [gps_photo(CENTRE_LAT, CENTRE_LON, 'in.jpg', today)])
    check('C inside: the visit is saved', made == 1, r.status_code)

    r, made = submit(sid, [gps_photo(near[0], near[1], 'near.jpg', today)])
    check('C 15 m outside (within tolerance): the visit is saved', made == 1, r.status_code)

    # no GPS now blocks too (item 5 of the second panel), same message as
    # the form
    r, made = submit(sid, [gps_photo(CENTRE_LAT, CENTRE_LON, 'ok.jpg', today),
                           plain_photo('nogps.jpg')])
    check('C no GPS: the server refuses it, nothing saved', made == 0, r.status_code)
    check('C no GPS: the same message as the form, naming the photo',
          'Photo 2 has no location. Retake it with a GPS camera app.'
          in r.get_data(as_text=True))

    # a submission that skips the form's check (posted straight to the server)
    r, made = submit(sid, [gps_photo(CENTRE_LAT, CENTRE_LON, 'ok.jpg', today),
                           gps_photo(far[0], far[1], 'far.jpg', today)])
    page = r.get_data(as_text=True)
    check('C bypassed submit: the server refuses it, nothing saved', made == 0, r.status_code)
    check('C bypassed submit: the form\'s message, naming the photo',
          'Photo 2 is outside Bacag.' in page)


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
            s = base.seed()
            run_request_page(app, s)
            run_border(app, s)
    finally:
        visits_routes.save_photo = real_save
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
