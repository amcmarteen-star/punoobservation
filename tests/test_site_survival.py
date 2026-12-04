"""
The per-site survival table, the story sentence, and the page order.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  leader: the table is lowest first, flags sites under 85%, names
       the source, and its plain average is the figure shown (not a
       seedling-weighted one); sites under review are left out
    2  story sentences say contracted seedlings, with the contracted
       number, and never "planted"
    3  order: what needs action, story, tiles, then charts
    4  CENRO: the same table, its own real sites only
    5  leader: "Still under review" lists open requests and their sites only
    6  the species card uses the request form's range filter
    7  leader: the headline and titles say what the figures mean

RUN

    python tests/test_site_survival.py

Exit code 0 when every check passes, 1 otherwise.
"""

import os
import re
import shutil
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    Location, MonitoringReport, Organization, ReforestationRecord, Request,
    Site, TreeSpecie, User,
)
from app.services.dashboard_data import leader_findings  # noqa: E402
from app.services.site_survival import pct              # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def person(app, name, org):
    u = User(username=name, email_address=f'{name}@synthetic.test',
             role='normal_user', organization_id=org, org_role='member',
             org_status='active', email_verified=True)
    u.set_password('synthetic-password-1')
    db.session.add(u)
    db.session.commit()
    c = app.test_client()
    base.login(c, u.user_id, name, 'normal_user', None)
    return u, c


def table(html):
    """[(name, seedlings, survival, flagged, source, year)] in page order."""
    out = []
    for row in re.findall(r'<tr data-site="\d+">(.*?)</tr>', html, re.S):
        cell = dict(re.findall(r'<td data-label="([^"]+)">(.*?)</td>', row, re.S))
        clean = {k: ' '.join(re.sub(r'<[^>]+>', ' ', v).split())
                 for k, v in cell.items()}
        out.append((clean['Site'], clean['Contracted seedlings'],
                    clean['Survival'].replace(' Below 85%', ''),
                    'Below 85%' in clean['Survival'], clean['Source'],
                    clean['Year contracted']))
    return out


def in_order(html, *marks):
    at = [html.find(m) for m in marks]
    return -1 not in at and at == sorted(at), at


def run_findings():
    """7: the sentences for sparse data, without a database."""
    def say(rates, seedlings=100, years=(), no_year=0):
        rows = [{'name': f'S{i}', 'survival': v, 'seedlings': seedlings,
                 'survival_text': None if v is None else f'{pct(v)}%',
                 'below': v is not None and v < 85} for i, v in enumerate(rates)]
        known = [v for v in rates if v is not None]
        fig = {'monitored': len(known),
               'survival': sum(known) / len(known) if known else None}
        return leader_findings(fig, rows, list(years), no_year, 2)

    f = say([84.7] + [None] * 10, years=[{'year': 2022, 'target': 70400},
                                         {'year': 2024, 'target': 0}])
    check('7 few sites measured: the headline says so',
          f['headline'] == 'Survival is 84.7%, but only 1 of 11 sites has a figure',
          f['headline'])
    check('7 one measured site, one year with seedlings',
          f['survival_title'] == 'The only measured site is below 85%'
          and f['years_title'] == 'All contracted seedlings are from 2022'
          and (f['below'], f['meets'], f['missing']) == (1, 0, 10), f)
    check('7 no figure, and no site',
          say([None, None])['headline'] == 'No survival figure yet for your 2 sites'
          and say([])['headline'] == 'Your organization has no official sites yet')
    f = say([90.0, 86.0])
    check('7 all meet the target',
          f['headline'] == 'Survival is 88%, 3 points above the 85% target'
          and f['detail'] == 'Every site with a figure meets 85%.', f)


def run(app, s):
    loc = Location.query.filter_by(barangay='Bacag').first()
    tree = TreeSpecie.query.first().tree_id
    org = Organization(organization_name='Synthetic Survival Org',
                       organization_type='POs', cenro='Urdaneta City')
    db.session.add(org)
    db.session.flush()

    def site(name, records, year=2021, **extra):
        x = Site(location_id=loc.location_id, organization_id=org.organization_id,
                 site_name=name, area_size_ha=2.0, year_contracted=year,
                 cenro='Urdaneta City', site_status='Active', **extra)
        db.session.add(x)
        db.session.flush()
        made = []
        for target, actual, survival in records:
            r = ReforestationRecord(
                site_id=x.site_id, tree_id=tree, date_planted=date(2021, 6, 1),
                target_quantity=target, actual_quantity_planted=actual,
                survival_rate=survival)
            db.session.add(r)
            db.session.flush()
            made.append(r.record_id)
        return x, made

    def report(x, record, status):
        db.session.add(MonitoringReport(
            record_id=record, site_id=x.site_id, user_id=s.officer_id,
            monitoring_date=date(2024, 1, 1), survival_rate=60.0,
            approval_status=status))

    site('SV High', [(9000, 8000, 90.0)])
    low, r_low = site('SV Low', [(500, 400, 60.0)], year=2022)
    report(low, r_low[0], 'Approved')
    waits, r_waits = site('SV Waits', [(500, 400, 86.0)])
    report(waits, r_waits[0], 'Pending')
    both, r_both = site('SV Both', [(100, 90, 84.0), (100, 90, 85.2)])
    report(both, r_both[0], 'Approved')
    site('SV None', [(300, 200, None)], year=None)
    req = Request(user_id=s.citizen_id, location_id=loc.location_id,
                  request_type='New Planting Site', status='Under Review')
    db.session.add(req)
    db.session.flush()
    site('SV Review', [(50, 50, 1.0)], source_request_id=req.request_id)
    site('SV Simulated', [(50, 50, 2.0)], is_simulated=True)
    # in another organization, so only the CENRO's table could show it
    Site.query.filter_by(site_name='SV Simulated').one().organization_id = (
        Organization.query.filter_by(
            organization_name='Synthetic Peoples Organization')
        .one().organization_id)
    db.session.commit()

    user, c = person(app, 'syn_sv_leader', org.organization_id)
    member = c.get('/dashboard').get_data(as_text=True)
    user.org_role = 'leader'
    db.session.commit()
    html = c.get('/dashboard').get_data(as_text=True)

    # ---- 1
    rows = table(html)
    want = [('SV Low', '500', '60%', True, 'Field-monitored', '2022'),
            ('SV Both', '200', '84.6%', True,
             'Field-monitored and DENR-reported', '2021'),
            ('SV Waits', '500', '86%', False, 'DENR-reported', '2021'),
            ('SV High', '9,000', '90%', False, 'DENR-reported', '2021'),
            ('SV None', '300', 'No reports yet', False, '—', '—')]
    check('1 rows, order, flags, sources and years', rows == want, rows)
    mean = (60 + 84.6 + 86 + 90) / 4                     # 80.15
    weighted = (60 * 500 + 84.6 * 200 + 86 * 500 + 90 * 9000) / 10200  # 88.2
    check('1 the figure is the plain average of the table',
          pct(mean) == '80' and pct(weighted) != '80'
          and '80% survival.' in html)
    check('1 one line says so',
          'plain average of 4 sites with a survival rate' in html
          and '1 site without one is not counted' in html)
    check('1 a rounded figure never hides the target',
          [pct(v) for v in (84.6, 84.96, 85.0, 84.4)]
          == ['84.6', '84.9', '85', '84'])

    check('7 the headline is the figure, and the lowest site is named',
          'id="dash-headline">Survival is 80%, 5 points below the 85% target<' in html
          and '2 sites are below 85%, the lowest is SV Low (60%).' in html)
    check('7 the section title counts measured sites only',
          '<h3>2 of 4 measured sites are below 85%</h3>' in html)
    run_findings()

    # ---- 2
    for who, page in (('leader', html), ('member', member)):
        story = re.search(r'<p class="dash-story">(.*?)</p>', page, re.S).group(1)
        check(f'2 {who}: the story says contracted, with the contracted number',
              'have 10,500 contracted seedlings' in story
              and 'planted' not in story, story)

        tile = re.search(r'Seedlings \(contracted\)</span>\s*'
                         r'<span class="dash-tile-value">([^<]+)<', page)
        told = re.search(r'have ([\d,]+) contracted', story)
        check(f'2 {who}: the story and the tile show one number',
              tile and told and tile.group(1) == told.group(1),
              (tile and tile.group(1), told and told.group(1)))

    # ---- 5
    user.location_id = loc.location_id
    db.session.add(Request(
        user_id=user.user_id, location_id=loc.location_id,
        organization_id=org.organization_id, request_type='Seedling Supply',
        status='Returned'))
    db.session.add(Request(
        user_id=user.user_id, location_id=loc.location_id,
        organization_id=org.organization_id, request_type='Technical Assistance',
        status='Approved'))
    db.session.commit()
    page = c.get('/dashboard').get_data(as_text=True)
    part = page.split('id="dash-under-review"')[1].split('Invite link')[0]
    check('5 under review: the open request and the site of an open request',
          'Seedling Supply' in part and 'SV Review' in part
          and 'Returned' in part and 'Under Review' in part)
    check('5 under review: nothing decided, no official site',
          'Technical Assistance' not in part and 'SV Low' not in part)
    check('5 the map stays, without the summary line',
          'id="dash-map"' in page and 'dash-map-summary' not in page)

    # ---- 6
    from unittest import mock
    from app.routes import dashboard as dash
    card = lambda p: p.split('Species that suit your barangay')[1].split('id="dash-sites"')[0]
    names = [f'Fit {n}' for n in range(5)]
    score = lambda n, fit: {'specie_name': n, 'scientific_name': n + ' sci',
                            'habitat': 'inland', 'within_all_ranges': fit}
    ranked = [score('Misfit', False)] + [score(n, True) for n in names]
    with mock.patch.object(dash, 'recommend_for_location', lambda *a, **k: {
            'found': True, 'recommendations': ranked[:5], 'all_scores': ranked}):
        text = card(c.get('/dashboard').get_data(as_text=True))
    check('6 species: only those inside every range, best first',
          'Misfit' not in text
          and all(n in text for n in names[:3]) and names[3] not in text, text)
    check('6 species: no habitat word', 'inland' not in text)
    with mock.patch.object(dash, 'recommend_for_location', lambda *a, **k: {
            'found': True, 'recommendations': ranked[:1], 'all_scores': ranked[:1]}):
        text = card(c.get('/dashboard').get_data(as_text=True))
    check('6 species: says so when none fit',
          'No species in our list fit this barangay' in text.replace('&#39;', "'"), text)

    # ---- 3
    ok, at = in_order(html, 'id="dash-queue"', 'class="dash-story"',
                      'class="dash-tiles"', 'id="dash-survival"',
                      'id="site-survival"', 'id="dash-years"', 'id="dash-sites"')
    check('3 leader: action, story, tiles, charts', ok, at)
    check('3 leader: one story and one set of tiles',
          html.count('class="dash-story"') == html.count('class="dash-tiles"') == 1)
    ok, at = in_order(member, 'class="dash-story"', 'class="dash-tiles"',
                      'id="dash-sites"')
    check('3 member: story, tiles, map', ok, at)
    o = app.test_client()
    base.login(o, s.officer_id, s.officer_name, 'field_officer', 'Urdaneta City')
    ok, at = in_order(o.get('/dashboard').get_data(as_text=True),
                      'class="dash-story"', 'class="dash-tiles"', 'id="dash-todo"')
    check('3 field officer: story, tiles, lists', ok, at)

    # ---- 4
    a = app.test_client()
    base.login(a, s.cenro_admin_id, s.cenro_admin_name, 'admin', 'Urdaneta City')
    page = a.get('/dashboard').get_data(as_text=True)
    ok, at = in_order(page, 'class="cd-actions"', 'class="cd-story"',
                      'class="dash-tiles"', 'id="cd-gauge-title"', 'id="cd-sites"',
                      'id="cd-bar-title"')
    check('4 CENRO: waiting, story, tiles, gauge, then its sites', ok, at)
    rows = table(page)
    names = [r[0] for r in rows]
    check('4 CENRO: lowest first, real official sites only',
          names[0] == 'SV Low' and 'SV Review' not in names
          and 'SV Simulated' not in names, names)
    values = [float(r[2][:-1]) for r in rows if r[2].endswith('%')]
    shown = re.search(r'cd-gauge-label">([\d.]+)%', page)
    check('4 CENRO: the gauge is the plain average of its table',
          shown and abs(sum(values) / len(values) - float(shown.group(1))) < 1,
          (values, shown and shown.group(1)))
    story = re.search(r'<p class="cd-story">(.*?)</p>', page, re.S).group(1)
    check('2 CENRO: the story does not say planted', 'planted' not in story)
    base.login(a, s.cenro_admin_id, s.cenro_admin_name, 'admin', 'Dagupan')
    check('4 another CENRO does not see them', 'SV Low' not in
          [r[0] for r in table(a.get('/dashboard').get_data(as_text=True))])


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
