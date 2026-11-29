"""
Photo preview cards: one shared component on every photo upload.

Runs the real Flask routes against a throwaway SQLite database.

WHAT IS UNDER TEST

    1  the shared partial renders: preview modal, exifr and
       photo-preview.js are loaded, exifr from static (no CDN)
    2  the New Request page renders the component on its upload field
    3  every photo upload field (request, monitoring report, site visit)
       opts in with data-photo-preview; GPS badges on the monitoring and
       site-visit fields; the corner fields carry the 4-corner minimum
    4  the component code exists once (photo-preview.js) and upload.js
       hands its files over instead of drawing its own list for these
       fields
    5  the browser code keeps the agreed wording and behaviour: duplicate
       warning, GPS badges, placeholder, corner counter, object URLs
       revoked

The duplicate check itself is JavaScript (PNOPhotoPreview.findDuplicates)
and there is no JavaScript runtime in this test setup, so it is checked
by its source, not executed.

RUN

    python tests/test_photo_preview.py
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import Organization, User                # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding='utf-8') as f:
        return f.read()


def file_input(html, name):
    """The opening <input ...> tag of the file field called name."""
    m = re.search(r'<input\b(?=[^>]*type="file")(?=[^>]*name="' + name + r'")[^>]*>',
                  html, re.S)
    return m.group(0) if m else ''


def run(app):
    s = base.seed()
    org_id = db.session.query(Organization.organization_id).first()[0]
    member = User(username='syn_pp_member', email_address='syn_pp@example.test',
                  role='normal_user', organization_id=org_id, org_role='member',
                  org_status='active', email_verified=True)
    member.set_password('Synthetic-pass-1')
    db.session.add(member)
    db.session.commit()

    mem = app.test_client()
    base.login(mem, member.user_id, 'syn_pp_member', 'normal_user', None)
    page = mem.get('/requests').get_data(as_text=True)

    # 1 + 2 the rendered page
    check('1 preview modal is on the page', 'id="pp-modal"' in page
          and 'data-pp-modal-img' in page and 'data-pp-modal-close' in page)
    check('1 photo-preview.js and its CSS are loaded',
          'js/photo-preview.js' in page and 'css/photo-preview.css' in page)
    check('1 exifr is served locally, not from a CDN',
          'vendor/exifr/lite.umd.js' in page
          and not re.search(r'<script[^>]+src="https?://[^"]*exifr', page))
    check('1 exifr file and licence are present',
          os.path.getsize(os.path.join(ROOT, 'app', 'static', 'vendor', 'exifr',
                                       'lite.umd.js')) > 10000
          and os.path.exists(os.path.join(ROOT, 'app', 'static', 'vendor',
                                          'exifr', 'LICENSE')))
    att = file_input(page, 'attachments')
    check('2 New Request upload field uses the component',
          'data-photo-preview' in att and 'data-upload-zone' in att, att)
    check('1 photo-preview.js loads after upload.js',
          0 < page.find('js/upload.js') < page.find('js/photo-preview.js'))

    # 3 every photo field opts in
    reports = read('app', 'templates', 'Reports.html')
    visit = read('app', 'templates', 'Sitevisitform.html')
    fields = {
        'report plot_photos': file_input(reports, 'plot_photos'),
        'report boundary_photos': file_input(reports, 'boundary_photos'),
        'visit site_photos': file_input(visit, 'site_photos'),
        'visit boundary_photos': file_input(visit, 'boundary_photos'),
    }
    for name, tag in fields.items():
        check(f'3 {name}: photo preview with GPS badge',
              'data-photo-preview' in tag and 'data-photo-gps' in tag, tag)
    for name in ('report boundary_photos', 'visit boundary_photos'):
        check(f'3 {name}: 4-corner minimum counter',
              'data-photo-min="4"' in fields[name]
              and 'data-photo-unit="corners"' in fields[name])

    # every image-taking upload field in the app uses the component, apart
    # from the reference species photo (not a field-evidence upload) and
    # the compact "Send again" field in a returned request's table row (a
    # plain input, no drop zone)
    missing = []
    for folder, _dirs, files in os.walk(os.path.join(ROOT, 'app', 'templates')):
        for f in files:
            if not f.endswith('.html'):
                continue
            html = read(os.path.relpath(os.path.join(folder, f), ROOT))
            for tag in re.findall(r'<input\b[^>]*type="file"[^>]*>', html, re.S):
                if 'image' in tag and 'data-photo-preview' not in tag \
                        and 'name="photo"' not in tag                         and 'data-upload-zone' in tag:
                    missing.append(f)
    check('3 no other photo upload field is left without the component',
          not missing, missing)

    # 4 one implementation, wired to upload.js
    pp = read('app', 'static', 'js', 'photo-preview.js')
    up = read('app', 'static', 'js', 'upload.js')
    copies = []
    for folder, _dirs, files in os.walk(os.path.join(ROOT, 'app')):
        for f in files:
            if f.endswith(('.html', '.js')) and 'vendor' not in folder:
                path = os.path.join(folder, f)
                with open(path, encoding='utf-8', errors='ignore') as fh:
                    if 'function findDuplicates' in fh.read():
                        copies.append(os.path.relpath(path, ROOT))
    check('4 the component code exists once',
          copies == [os.path.join('app', 'static', 'js', 'photo-preview.js')], copies)
    check('4 upload.js hands files over and accepts removals',
          '"upload:files"' in up and '"upload:remove"' in up
          and 'data-photo-preview' in up and '"upload:sending"' in up)
    check('4 photo-preview listens to upload.js',
          '"upload:files"' in pp and '"upload:remove"' in pp
          and '"upload:sending"' in pp)

    # 5 agreed wording and behaviour
    check('5 duplicate warning: same name + size, names the first field',
          'f.name + "|" + f.size' in pp
          and 'This photo is already added in ' in pp
          and 'out[fi + ":" + j] = first[k]' in pp)
    check('5 duplicate is a warning only (no preventDefault, no removal)',
          'preventDefault' not in pp)
    check('5 GPS badges: GPS tick, No GPS, GPS checked after upload',
          'GPS ✓' in pp and '>No GPS<' in pp
          and 'GPS checked after upload' in pp and 'exifr.gps(' in pp)
    check('5 placeholder for HEIC and unreadable files',
          'Preview not available, the file will still upload' in pp
          and 'heic' in pp and '"error"' in pp)
    check('5 corner counter "N of 4 corners (minimum)", green when met',
          '" of " + min + " " + unit + " (minimum)"' in pp
          and 'classList.toggle("is-met", n >= field.min)' in pp)
    check('5 object URLs revoked on remove and on send',
          'URL.revokeObjectURL' in pp and 'revoke(f)' in pp
          and 'addEventListener("upload:sending", revokeAll)' in pp)
    css = read('app', 'static', 'css', 'photo-preview.css')
    check('5 grid: ~120px cards, object-fit cover, 2 columns on mobile',
          'minmax(120px, 1fr)' in css and 'object-fit: cover' in css
          and 'repeat(2, minmax(0, 1fr))' in css)


def main():
    app = base.create_app()
    app.config['TESTING'] = True
    app.config['WTF_CSRF_ENABLED'] = False
    try:
        with app.app_context():
            db.create_all()
            run(app)
    finally:
        base.shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
