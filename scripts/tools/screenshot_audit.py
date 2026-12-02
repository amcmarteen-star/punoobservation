"""
Responsive screenshot audit. DEV ONLY.

Starts the app on a throwaway SQLite database (the same synthetic seed
the tests use), logs in as each role, and screenshots the main pages at six
screen sizes (SIZES below), and opens the New Request and Sites dialogs. Your real Postgres is never touched.

It also measures each page for common layout breaks and writes
findings.json next to the screenshots.

NEEDS (not in requirements.txt):
    pip install playwright
    python -m playwright install chromium

RUN FROM THE PROJECT ROOT:
    python -m scripts.tools.screenshot_audit
    python -m scripts.tools.screenshot_audit --org --sizes 360,1366 --dark

    --org     only the organization pages: join or register, the form, the
              application, My Organization, Pending organizations, review
    --sizes   only these widths
    --dark    each page in the dark theme too (files end in _dark)

OUTPUT: audit_screens/  (gitignored); audit_screens/org/ with --org
    <role>_<page>_<WxH>.png        what fits on the screen
    <role>_<page>_<WxH>_full.png   the whole page
    <role>_modal_<id>_<WxH>.png    a dialog, opened by the script
    findings.json                  the measurements
"""

import argparse
import json
import os
import re
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tests'))

# Importing this points DATABASE_URL at a temporary SQLite file.
import test_publish_boundary as base                     # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from datetime import datetime                            # noqa: E402
from app.models import (                                 # noqa: E402
    Organization, OrganizationRegistration, OrganizationRegistrationDocument,
    Request, Site, User, VisitAssignment,
)
from app.routes.visits import VISIT_TYPES                # noqa: E402
from app.utils.tour import TOUR_VERSION                  # noqa: E402

OUT = os.path.join(ROOT, 'audit_screens')
PORT = 5077
# (width, height). 1536x730 is a 1920 screen at Windows 125% scaling;
# 1280x650 and 1366x650 are laptops with the browser's toolbars taken off.
SIZES = [(360, 640), (768, 1024), (1280, 650), (1366, 650), (1536, 730), (1920, 1080)]
PASSWORD = 'synthetic-password'

# Measures layout problems on the page as the user sees it.
PROBE = r"""
() => {
  const vw = document.documentElement.clientWidth, vh = innerHeight;
  // App pages scroll inside .main-area, not the body.
  const sc = document.querySelector('.main-area') || document.documentElement;
  const out = {
    hscroll: Math.max(document.documentElement.scrollWidth - vw,
                      sc.scrollWidth - sc.clientWidth),
    overflowing: [], clipped: [], maps: [], sidebar_cut: []
  };
  const name = el => el.tagName.toLowerCase()
    + (el.id ? '#' + el.id : '')
    + (typeof el.className === 'string' && el.className.trim()
        ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
  const skip = el => el.closest('.leaflet-container, .driver-popover, .driver-overlay, svg');
  for (const el of document.querySelectorAll('.main-area *, body > *:not(.app-shell) *')) {
    if (skip(el)) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    // only elements the page itself pushes past the edge (not ones
    // inside a sideways-scrolling table box)
    if (r.right > vw + 2 && cs.position !== 'fixed') {
      let a = el.parentElement, inScroller = false;
      while (a && a !== sc) { const o = getComputedStyle(a).overflowX;
        if (o === 'auto' || o === 'scroll' || o === 'hidden') { inScroller = true; break; } a = a.parentElement; }
      const p = el.parentElement && el.parentElement.getBoundingClientRect();
      if (!inScroller && (!p || p.right <= vw + 2))
        out.overflowing.push([name(el), Math.round(r.width), Math.round(r.right - vw)]);
    }
    if ((cs.textOverflow === 'ellipsis' || cs.webkitLineClamp !== 'none')
        && (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2)
        && el.innerText && el.children.length < 3)
      out.clipped.push([name(el), el.innerText.slice(0, 30)]);
  }
  for (const el of document.querySelectorAll('.sidebar .nav-link-text, .sidebar .role-pill-username, .sidebar .role-pill-role')) {
    if (el.offsetParent && (el.scrollHeight > el.clientHeight + 2 || el.scrollWidth > el.clientWidth + 2))
      out.sidebar_cut.push(el.innerText.slice(0, 30));
  }
  for (const m of document.querySelectorAll('#map, #cd-map, #dash-map')) {
    const r = m.getBoundingClientRect();
    out.maps.push([m.id, Math.round(r.height), Math.round(Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0)))]);
  }
  out.overflowing = out.overflowing.slice(0, 8);
  out.clipped = out.clipped.slice(0, 8);
  return out;
}
"""

# Opens a modal and checks that its head and foot are on screen and only
# the body scrolls.
MODAL_PROBE = r"""
(id) => {
  const ov = document.getElementById(id);
  if (!ov) return {missing: true};
  const m = ov.querySelector('.um-modal'), vh = innerHeight;
  const box = e => e ? e.getBoundingClientRect() : null;
  const head = box(m.querySelector('.um-modal-head')), foot = box(m.querySelector('.um-modal-foot'));
  const body = m.querySelector('.um-modal-body');
  return {
    open: ov.classList.contains('open'),
    head_visible: !!head && head.top >= 0 && head.bottom <= vh,
    foot_visible: !!foot && foot.top >= 0 && foot.bottom <= vh,
    body_scrolls: !!body && body.scrollHeight > body.clientHeight + 2,
    dialog_scrolls: m.scrollHeight > m.clientHeight + 2,
    dialog_h: Math.round(box(m).height), vh: vh
  };
}
"""

# role -> (url, script that opens the modal, overlay id)
MODALS = {
    'user': [('/requests', 'reqOpen("req-add-modal")', 'req-add-modal')],
    'leader': [('/requests', 'reqOpen("req-add-modal")', 'req-add-modal')],
    'admin': [('/sites', "document.getElementById('site-export-modal').classList.add('open')",
               'site-export-modal'),
              ('/sites', "document.getElementById('site-map-modal').classList.add('open')",
               'site-map-modal')],
}


def seed(app):
    with app.app_context():
        db.create_all()
        base.seed()
        site = Site.query.first()
        leader = User.query.filter_by(username='syn_citizen').first()
        leader.org_role, leader.org_status = 'leader', 'active'
        User.query.update({User.email_verified: True})
        u = User(username='syn_user', email_address='u@synthetic.test',
                 role='normal_user', is_active=True,
                 must_change_password=False, email_verified=True)
        u.set_password(PASSWORD)
        db.session.add(u)
        db.session.flush()
        # Skip the welcome tour so it does not cover the pages.
        User.query.update({User.tour_version: TOUR_VERSION,
                           User.tour_completed_at: datetime.now()})
        # Make the first site a request site with an open assignment, so
        # the field officer's visit form opens.
        officer = User.query.filter_by(username='syn_officer').first()
        admin = User.query.filter_by(username='syn_cenro_urdaneta').first()
        req = Request(user_id=u.user_id, location_id=site.location_id,
                      request_type='New Planting Site', status='Approved',
                      contact_name='Maria Santos', contact_email='m@synthetic.test')
        db.session.add(req)
        db.session.flush()
        site.source_request_id = req.request_id
        db.session.add(VisitAssignment(site_id=site.site_id, officer_id=officer.user_id,
                                       assigned_by=admin.user_id,
                                       visit_type=VISIT_TYPES[0], status='Open'))
        db.session.commit()
        return site.site_id


def pages(site_id):
    common = ['/dashboard', '/gis-map', '/notifications', '/account', '/reports']
    return {
        'admin': ('syn_cenro_urdaneta', common + [
            '/sites', '/admin/requests', '/admin/reports', '/admin/publications',
            '/admin/user-management', '/admin/audit-log',
            '/admin/provincial-overview', '/admin/reference-dataset',
            '/site-visits', f'/sites/{site_id}/visits', '/recommendations']),
        'leader': ('syn_citizen', common + [
            '/org/members', '/requests', '/my-reports', '/recommendations']),
        'superadmin': ('syn_superadmin', [
            '/admin/user-management', '/admin/audit-log',
            '/admin/reference-dataset', '/admin/publications']),
        'officer':('syn_officer', common + [
            '/site-visits', f'/sites/{site_id}/visits/new', '/my-reports']),
        'user': ('syn_user', common + ['/requests', '/org/organizations']),
        'public': (None, ['/', '/login', '/register']),
    }


def seed_org(app):
    """People and applications for the organization pages. Returns the
    pages to open, like pages()."""
    with app.app_context():
        org_id = Site.query.first().organization_id
        recorded = Organization(
            organization_name='Samahang Magsasaka ng Upper Bacag Watershed '
                              'Development Association,Inc.',
            organization_type='Partner/Contractor', cenro='Urdaneta City')
        db.session.add(recorded)
        db.session.flush()

        def person(name, **extra):
            u = User(username=name, email_address=f'{name}@synthetic.test',
                     role='normal_user', email_verified=True,
                     must_change_password=False, full_name='Maria Santos',
                     contact_number='09171234567', **extra)
            u.set_password(PASSWORD)
            db.session.add(u)
            db.session.flush()
            return u.user_id

        def application(name, status, note=None, claim=None):
            reg = OrganizationRegistration(
                applicant_id=person(name), status=status, review_note=note,
                organization_name='Samahang Magsasaka ng Upper Bacag Watershed'
                if claim else f'Synthetic Growers {status}',
                organization_type='Association', municipality='Villasis',
                cenro='Urdaneta City', contact_name='Maria Santos',
                contact_number='09171234567',
                contact_email=f'{name}@synthetic.test', proof_type='Other',
                proof_other='Barangay certificate of recognition',
                claimed_organization_id=claim)
            # the file itself is not needed for the page
            reg.documents.append(OrganizationRegistrationDocument(
                file_url='uploads/registrations/none.pdf',
                original_name='certificate-of-registration-2026-signed.pdf',
                mime_type='application/pdf'))
            db.session.add(reg)
            db.session.flush()
            return f'/org/registrations/{reg.registration_id}'

        person('syn_org_none')
        person('syn_org_waiting', organization_id=org_id, org_role='member',
               org_status='pending')
        pending = application('syn_org_pending', 'Pending',
                              claim=recorded.organization_id)
        # looks like the first one, so its review page shows the warnings
        rival = application('syn_org_rival', 'Pending',
                            claim=recorded.organization_id)
        returned = application('syn_org_returned', 'Returned',
                               'The certificate is expired. Send the new one.')
        rejected = application('syn_org_rejected', 'Rejected',
                               'The proof is for another organization.')
        withdrawn = application('syn_org_withdrawn', 'Withdrawn')
        # approval is blocked: the applicant joined an organization
        blocked = application('syn_org_blocked', 'Pending')
        User.query.filter_by(username='syn_org_blocked').update(
            {'organization_id': org_id, 'org_role': 'member',
             'org_status': 'active'})
        User.query.update({User.tour_version: TOUR_VERSION,
                           User.tour_completed_at: datetime.now()})
        db.session.commit()
    home = '/my-organization'
    return {
        'public': (None, ['/register', '/register?purpose=organization']),
        'none': ('syn_org_none', [home, '/org/register', ERRORS]),
        'waiting': ('syn_org_waiting', [home]),
        'pending': ('syn_org_pending', [home, pending]),
        'returned': ('syn_org_returned', [home, returned, returned + '/edit']),
        'rejected': ('syn_org_rejected', [home, rejected]),
        'withdrawn': ('syn_org_withdrawn', [home, withdrawn]),
        'cenro': ('syn_cenro_urdaneta', ['/org/organizations', rival, blocked]),
    }


# The form after it was sent with mistakes: not a page of its own.
ERRORS = '/org/register#errors'


def fill_with_errors(page):
    """Send the organization form with mistakes, and one chosen file."""
    page.fill('#organization_name', 'Samahang Magsasaka ng Upper Bacag')
    page.select_option('#municipality', 'Villasis')
    page.fill('#contact_number', '123')
    page.select_option('#proof_type', 'Other')
    page.set_input_files('#proof', {'name': 'proof.pdf',
                                    'mimeType': 'application/pdf',
                                    'buffer': b'%PDF-1.4'})
    page.evaluate("document.querySelector('#proof').form.noValidate = true")
    page.click('button:has-text("Submit application")')
    page.wait_for_load_state('networkidle')


def main():
    parser = argparse.ArgumentParser(description="Screenshot the main pages.")
    parser.add_argument('--org', action='store_true',
                        help="only the organization pages")
    parser.add_argument('--sizes', help="only these widths, e.g. 360,1366")
    parser.add_argument('--dark', action='store_true',
                        help="the dark theme too")
    args = parser.parse_args()
    widths = {int(w) for w in args.sizes.split(',')} if args.sizes else None
    sizes = [x for x in SIZES if widths is None or x[0] in widths]
    themes = ['light', 'dark'] if args.dark else ['light']
    out = os.path.join(OUT, 'org') if args.org else OUT

    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    app = create_app()
    site_id = seed(app)
    todo = seed_org(app) if args.org else pages(site_id)
    server = make_server('127.0.0.1', PORT, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base_url = f'http://127.0.0.1:{PORT}'
    os.makedirs(out, exist_ok=True)
    findings = []

    def shot(page, fname):
        """Two shots: what fits on screen, and the whole page (the window
        made as tall as the content, so the layout stays real)."""
        page.screenshot(path=os.path.join(out, fname + '.png'))
        full_h = page.evaluate("() => { const m = document.querySelector('.main-area');"
                               " return m ? m.scrollHeight + m.getBoundingClientRect().top"
                               " : document.documentElement.scrollHeight }")
        vp = page.viewport_size
        if full_h > vp['height'] + 4:
            page.set_viewport_size({'width': vp['width'], 'height': min(int(full_h), 8000)})
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(out, fname + '_full.png'))
            page.set_viewport_size(vp)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for role, (username, urls) in todo.items():
            for (w, h), theme in [(x, t) for x in sizes for t in themes]:
                ctx = browser.new_context(viewport={'width': w, 'height': h})
                if theme == 'dark':
                    ctx.add_init_script("localStorage.setItem('pno-theme', 'dark')")
                page = ctx.new_page()
                if username:
                    page.goto(base_url + '/login')
                    page.fill('input[name=username]', username)
                    page.fill('input[name=password]', PASSWORD)
                    page.press('input[name=password]', 'Enter')
                    page.wait_for_load_state('networkidle')
                tag = f'{w}x{h}' + ('_dark' if theme == 'dark' else '')
                for url in urls:
                    try:
                        resp = page.goto(base_url + url, wait_until='load', timeout=30000)
                        try:
                            page.wait_for_load_state('networkidle', timeout=8000)
                        except Exception:
                            pass        # a slow web font; the page is there
                        if url == ERRORS:
                            page.reload()
                            fill_with_errors(page)
                        page.wait_for_timeout(500)
                        # the way in is animated; wait for the end state
                        page.evaluate("document.getAnimations().forEach(a => { try { a.finish() } catch (e) {} })")
                        data = page.evaluate(PROBE)
                        data.update(role=role, size=tag, url=url,
                                    status=resp.status if resp else None,
                                    final=page.url.replace(base_url, ''))
                        fname = f"{role}_{re.sub(r'[^A-Za-z0-9-]+', '_', url).strip('_') or 'home'}_{tag}"
                        shot(page, fname)
                        data['file'] = fname + '.png'
                    except Exception as exc:          # keep going
                        data = dict(role=role, size=tag, url=url, error=str(exc)[:200])
                    findings.append(data)
                    print(role, tag, url, data.get('status'), 'hscroll', data.get('hscroll'))
                for url, opener, mid in ([] if args.org else MODALS.get(role, [])):
                    try:
                        page.goto(base_url + url, wait_until='networkidle', timeout=20000)
                        page.evaluate(opener)
                        page.wait_for_timeout(500)
                        data = page.evaluate(MODAL_PROBE, mid)
                        fname = f'{role}_modal_{mid}_{tag}.png'
                        page.screenshot(path=os.path.join(out, fname))
                        data.update(role=role, size=tag, url=url, modal=mid, file=fname)
                    except Exception as exc:
                        data = dict(role=role, size=tag, url=url, modal=mid, error=str(exc)[:200])
                    findings.append(data)
                    print(role, tag, 'MODAL', mid, data)
                ctx.close()
        browser.close()
    server.shutdown()
    with open(os.path.join(out, 'findings.json'), 'w', encoding='utf8') as f:
        json.dump(findings, f, indent=1)
    print('Saved to', out)


if __name__ == '__main__':
    main()
