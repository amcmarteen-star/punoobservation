"""
Request detail page: suitable species, and private documents.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  "Suitable species for this site" lists the species that fit the
       barangay for the request's planting type (Timber here), in the
       form's rule; no planting type lists all purposes; the caption
       "Based on the current reference data." is shown
    2  a request document opens for the requester (200) and is refused
       to an unrelated user (403); the old public static path is closed
       (404), also when written with "..";
       a non-image, non-PDF file is a download, never shown inline

RUN

    python tests/test_request_documents.py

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
    Location, Request, RequestAttachment, Site, SpeciesCategory, TreeSpecie, User,
)

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def species(name, *categories):
    sp = TreeSpecie(specie_name=name, is_reference=True,
                    min_elevation_m=0, max_elevation_m=800,
                    min_temp_c=20, max_temp_c=34,
                    min_rainfall_mm=1000, max_rainfall_mm=4000,
                    preferred_soil='sandy loam', salinity_requirement=0)
    db.session.add(sp)
    db.session.flush()
    for c in categories:
        db.session.add(SpeciesCategory(species_id=sp.tree_id, category=c))


def run(app, s):
    bacag = Location.query.filter_by(barangay='Bacag').first()
    bacag.avg_temp_c, bacag.annual_rainfall_mm = 27, 2400
    bacag.soil_texture, bacag.coastal_exposure = 'sandy loam', 0
    species('Mahogany Test', 'Timber')
    species('Kakawate Test', 'Fuel wood')
    db.session.commit()

    site_id = make_temporary_site(s, 'Documents Test Site')
    req = db.session.get(Request, db.session.get(Site, site_id).source_request_id)
    req.planting_density_per_ha = 1667            # Timber, 2 m x 3 m
    rid = req.request_id

    # files written where uploads go, removed afterwards
    folder = os.path.join(app.static_folder, 'uploads', 'requests')
    os.makedirs(folder, exist_ok=True)
    pdf_rel = f'uploads/requests/test_doc_{rid}.pdf'
    other_rel = f'uploads/requests/test_doc_{rid}.docx'
    for rel, body in ((pdf_rel, b'%PDF-1.4\n%test\n'), (other_rel, b'PK\x03\x04test')):
        with open(os.path.join(app.static_folder, rel), 'wb') as f:
            f.write(body)
    pdf = RequestAttachment(request_id=rid, file_url=pdf_rel,
                            original_name='letter.pdf', mime_type='application/pdf')
    other = RequestAttachment(request_id=rid, file_url=other_rel,
                              original_name='plan.docx',
                              mime_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
    stranger = User(username='syn_doc_stranger', email_address='stranger2@synthetic.test',
                    role='normal_user', is_active=True, must_change_password=False)
    stranger.set_password('synthetic-password')
    db.session.add_all([pdf, other, stranger])
    db.session.commit()

    owner = app.test_client()
    base.login(owner, s.citizen.user_id, s.citizen.username, 'normal_user', None)
    outsider = app.test_client()
    base.login(outsider, stranger.user_id, stranger.username, 'normal_user', None)

    try:
        # ---- 1 species
        page = owner.get(f'/requests/{rid}').get_data(as_text=True)
        check('1 the block is titled "Suitable species for this site"',
              'Suitable species for this site' in page)
        check('1 the Timber species that fits is listed', 'Mahogany Test' in page)
        check('1 a species of another purpose is not', 'Kakawate Test' not in page)
        check('1 caption "Based on the current reference data."',
              'Based on the current reference data.' in page)
        check('1 "not stored" is gone', 'not stored' not in page)
        db.session.get(Request, rid).planting_density_per_ha = None
        db.session.commit()
        page = owner.get(f'/requests/{rid}').get_data(as_text=True)
        check('1 no planting type: all purposes',
              'Mahogany Test' in page and 'Kakawate Test' in page
              and 'top 5 of all purposes' in page)

        # ---- 2 documents
        url = f'/requests/documents/{pdf.attachment_id}'
        r = owner.get(url)
        check('2 the requester opens the PDF', r.status_code == 200
              and r.data.startswith(b'%PDF') and 'inline' in r.headers.get('Content-Disposition', ''),
              (r.status_code, r.headers.get('Content-Disposition')))
        r.close()
        r = outsider.get(url)
        check('2 an unrelated user is refused (403)', r.status_code == 403, r.status_code)
        check('2 a guest is not served it',
              app.test_client().get(url).status_code in (302, 401, 403))
        r = outsider.get('/static/' + pdf_rel)
        check('2 the old public static path is closed (404)', r.status_code == 404, r.status_code)
        r = outsider.get('/static/uploads/x/../requests/' + os.path.basename(pdf_rel))
        check('2 ...also when written with ".."', r.status_code == 404, r.status_code)
        r = owner.get(f'/requests/documents/{other.attachment_id}')
        check('2 a Word file is a download, not shown inline',
              r.status_code == 200 and 'attachment' in r.headers.get('Content-Disposition', ''),
              r.headers.get('Content-Disposition'))
        r.close()
        page = owner.get(f'/requests/{rid}').get_data(as_text=True)
        check('2 the page links documents through the checked route',
              f'/requests/documents/{pdf.attachment_id}' in page and '/static/uploads/requests/' not in page)
    finally:
        import gc
        gc.collect()
        for rel in (pdf_rel, other_rel):
            try:
                os.remove(os.path.join(app.static_folder, rel))
            except OSError:
                pass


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
