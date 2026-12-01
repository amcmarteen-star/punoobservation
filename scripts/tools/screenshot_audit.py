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

OUTPUT: audit_screens/  (gitignored)
    <role>_<page>_<WxH>.png        what fits on the screen
    <role>_<page>_<WxH>_full.png   the whole page
    <role>_modal_<id>_<WxH>.png    a dialog, opened by the script
    findings.json                  the measurements
"""

import json
import os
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
from app.models import Request, Site, User, VisitAssignment  # noqa: E402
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


def main():
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    app = create_app()
    site_id = seed(app)
    server = make_server('127.0.0.1', PORT, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base_url = f'http://127.0.0.1:{PORT}'
    os.makedirs(OUT, exist_ok=True)
    findings = []

    def shot(page, fname):
        """Two shots: what fits on screen, and the whole page (the window
        made as tall as the content, so the layout stays real)."""
        page.screenshot(path=os.path.join(OUT, fname + '.png'))
        full_h = page.evaluate("() => { const m = document.querySelector('.main-area');"
                               " return m ? m.scrollHeight + m.getBoundingClientRect().top"
                               " : document.documentElement.scrollHeight }")
        vp = page.viewport_size
        if full_h > vp['height'] + 4:
            page.set_viewport_size({'width': vp['width'], 'height': min(int(full_h), 8000)})
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(OUT, fname + '_full.png'))
            page.set_viewport_size(vp)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for role, (username, urls) in pages(site_id).items():
            for w, h in SIZES:
                ctx = browser.new_context(viewport={'width': w, 'height': h})
                page = ctx.new_page()
                if username:
                    page.goto(base_url + '/login')
                    page.fill('input[name=username]', username)
                    page.fill('input[name=password]', PASSWORD)
                    page.press('input[name=password]', 'Enter')
                    page.wait_for_load_state('networkidle')
                tag = f'{w}x{h}'
                for url in urls:
                    try:
                        resp = page.goto(base_url + url, wait_until='networkidle', timeout=20000)
                        page.wait_for_timeout(500)
                        data = page.evaluate(PROBE)
                        data.update(role=role, size=tag, url=url,
                                    status=resp.status if resp else None,
                                    final=page.url.replace(base_url, ''))
                        fname = f"{role}_{url.strip('/').replace('/', '_') or 'home'}_{tag}"
                        shot(page, fname)
                        data['file'] = fname + '.png'
                    except Exception as exc:          # keep going
                        data = dict(role=role, size=tag, url=url, error=str(exc)[:200])
                    findings.append(data)
                    print(role, tag, url, data.get('status'), 'hscroll', data.get('hscroll'))
                for url, opener, mid in MODALS.get(role, []):
                    try:
                        page.goto(base_url + url, wait_until='networkidle', timeout=20000)
                        page.evaluate(opener)
                        page.wait_for_timeout(500)
                        data = page.evaluate(MODAL_PROBE, mid)
                        fname = f'{role}_modal_{mid}_{tag}.png'
                        page.screenshot(path=os.path.join(OUT, fname))
                        data.update(role=role, size=tag, url=url, modal=mid, file=fname)
                    except Exception as exc:
                        data = dict(role=role, size=tag, url=url, modal=mid, error=str(exc)[:200])
                    findings.append(data)
                    print(role, tag, 'MODAL', mid, data)
                ctx.close()
        browser.close()
    server.shutdown()
    with open(os.path.join(OUT, 'findings.json'), 'w', encoding='utf8') as f:
        json.dump(findings, f, indent=1)
    print('Saved to', OUT)


if __name__ == '__main__':
    main()
