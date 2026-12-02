"""
Simulated sites: left out of every total, and labelled where they show.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py). Each place is measured with
the test sites counted as real, then again after they are marked.

WHAT IS UNDER TEST

    1  CENRO and Provincial Overview: no report, request or boundary of a
       simulated site; the page says how many were left out
    2  Excel export: no simulated site, nor its reports and requests; an
       office with only simulated sites gets an empty file, not an error;
       the export dialog offers no year that only they have
    3  map shading, by barangay and by site, for every metric
    4  the Sites and Organizations lists label them, and only them
    5  towns: never "(Simulated)" in a CENRO with a real site, for anyone;
       labelled in a CENRO with none
    6  the map: every place that names a site can say "(Simulated)"; real
       and simulated sites never share a marker; a town's totals count the
       real ones, unless the whole town is simulated
    7  the banner: only where something simulated shows, and it does not
       call a CENRO with real sites a district without records
    8  "what to plant next": a simulated site is not a site

RUN

    python tests/test_simulated_left_out.py

Exit code 0 when every check passes, 1 otherwise.
"""

import io
import json
import os
import re
import shutil
import sys
from datetime import date
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from openpyxl import load_workbook                       # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    Location, MonitoringReport, Organization, ReforestationRecord, Request,
    Site, SyntheticSiteArea, TreeSpecie, User,
)
from app.routes import dashboard as dash                 # noqa: E402
from app.utils.simulated import NOTE_DISTRICTS, NOTE_RECORDS  # noqa: E402

RESULTS = []
METRICS = ('sites', 'seedlings', 'target', 'area')


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def text(client, url):
    return client.get(url).get_data(as_text=True)


def place(code, municipality, barangay, lat, lon):
    loc = Location(psgc_code=code, region='Region I', province='Pangasinan',
                   municipality=municipality, barangay=barangay,
                   latitude=lat, longitude=lon, elevation_m=20.0)
    db.session.add(loc)
    db.session.flush()
    return loc.location_id


def site(org_id, name, loc, seedlings, survival=None, cenro='Urdaneta City',
         **extra):
    x = Site(location_id=loc, organization_id=org_id, site_name=name,
             area_size_ha=2.0, cenro=cenro, site_status='Active', **extra)
    db.session.add(x)
    db.session.flush()
    rec = ReforestationRecord(
        site_id=x.site_id, tree_id=TreeSpecie.query.first().tree_id,
        date_planted=date(2021, 1, 1), target_quantity=seedlings,
        actual_quantity_planted=seedlings, survival_rate=survival)
    db.session.add(rec)
    db.session.flush()
    return x.site_id, rec.record_id


# ----------------------------------------------------------------------
# what a page or an API says
# ----------------------------------------------------------------------

def overview(client):
    html = text(client, '/admin/provincial-overview')
    cards = re.findall(r'<span class="po-label">(.*?)</span>\s*'
                       r'<span class="po-value">(.*?)</span>\s*<span class="po-note">',
                       html, re.S)
    out = {' '.join(k.split()): ' '.join(re.sub(r'<[^>]+>', ' ', v).split())
           for k, v in cards}
    note = re.search(r'Simulated sites are left out of this page:(.*?)</p>',
                     html, re.S)
    out['note'] = ' '.join(note.group(1).split()) if note else None
    out['html'] = html
    return out


def export(client, query='options=1&include=sites&include=reports&include=requests'):
    r = client.get('/admin/export/sites.xlsx?' + query)
    book = load_workbook(io.BytesIO(r.data))
    out = {'sites': set(), 'reports': set(), 'requests': set(), 'summary': {}}
    for ws in book:
        rows = list(ws.iter_rows(values_only=True))
        if ws.title == 'Summary':
            out['summary'] = {x[0]: x[1] for x in rows if x[0]}
            out['area'] = next((x for x in rows if x[0] == 'Total Result'), None)
            continue
        head = rows[2]
        if ws.title == 'Monitoring Reports':
            out['reports'] = {x[0] for x in rows[3:] if isinstance(x[0], int)}
        elif ws.title == 'Requests':
            out['requests'] = {x[0] for x in rows[3:] if isinstance(x[0], int)}
        else:
            col = head.index('SITE CODE')
            out['sites'] |= {x[col] for x in rows[3:]}
    return out


def shading(client):
    """{metric: {(town, barangay): value}} and the site IDs drawn."""
    heat = {m: {(b['municipality'], b['barangay']): b['value'] for b in
                client.get('/api/heatmap?metric=' + m).get_json()['barangays']}
            for m in METRICS}
    drawn = {m: {f['properties']['site_id'] for f in
                 client.get('/api/site-areas?metric=' + m).get_json()['features']}
             for m in METRICS}
    return heat, drawn


def map_towns(client):
    return json.loads(re.search(r'id="map-files">(.*?)</script>',
                                text(client, '/gis-map'), re.S).group(1))['simulated']


def banner(client, url):
    m = re.search(r'sim-banner.*?<span class="um-alert-text">(.*?)</span>',
                  text(client, url), re.S)
    return m.group(1).replace('&#34;', '"').strip() if m else None


def run(app, s):
    # ------------------------------------------------------------------
    # a real office (Urdaneta, from the seed), and test sites inside it
    # ------------------------------------------------------------------
    bacag = Location.query.filter_by(barangay='Bacag').first().location_id
    nalsian = place('SL-1', 'Villasis', 'Nalsian', 15.91, 120.60)
    city = place('SL-2', 'Urdaneta City', 'San Vicente', 15.97, 120.57)
    bani = place('SL-3', 'Bani', 'Poblacion', 16.18, 119.86)

    test_org = Organization(organization_name='Lorem Left Out Group',
                            organization_type='POs', cenro='Urdaneta City')
    real_org = Organization(organization_name='Synthetic Real Growers',
                            organization_type='POs', cenro='Urdaneta City')
    db.session.add_all([test_org, real_org])
    db.session.flush()
    org, real = test_org.organization_id, real_org.organization_id

    real_site, _ = site(real, 'SL real', bacag, 1000, 80.0,
                        site_code='SL-REAL', year_contracted=2021)
    square = json.dumps({'type': 'Polygon', 'coordinates': [[
        [120.600, 15.910], [120.602, 15.910], [120.602, 15.912],
        [120.600, 15.912], [120.600, 15.910]]]})
    t_import, rec = site(org, 'SL test import', nalsian, 5000, 100.0,
                         site_code='SL-TEST', year_contracted=2026,
                         boundary_published=True, boundary_geojson=square,
                         boundary_area_ha=1.9)

    def request(**extra):
        q = Request(user_id=s.citizen_id, location_id=nalsian,
                    request_type='New Planting Site', status='Approved',
                    **extra)
        db.session.add(q)
        db.session.flush()
        return q.request_id

    made_from = request(latitude=15.911, longitude=120.601)
    t_asked, _ = site(org, 'SL test asked', nalsian, 99999,
                      source_request_id=made_from)
    adopts = request(adopted_site_id=t_import)
    plain = request()
    t_city, _ = site(org, 'SL test city', city, 60, 70.0, site_code='SL-CITY',
                     year_contracted=2026)
    db.session.add(SyntheticSiteArea(site_id=t_city, geometry_geojson=square,
                                     area_ha=2.0, seed=1))
    # in the same barangay as real sites
    t_beside, _ = site(org, 'SL test beside', bacag, 7, site_code='SL-BESIDE',
                       year_contracted=2021)
    # an office with nothing else
    t_far, _ = site(org, 'SL test far', bani, 30, 20.0, cenro='Alaminos',
                    site_code='SL-FAR', year_contracted=2025)
    tests = {t_import, t_asked, t_city, t_beside, t_far}

    test_report = MonitoringReport(
        record_id=rec, site_id=t_import, user_id=s.officer_id,
        monitoring_date=date(2026, 9, 3), survival_rate=100.0,
        approval_status='Approved', plots_recorded=1, total_counted=5,
        mean_per_plot=5, stdev_per_plot=0, sampling_intensity=1,
        estimated_survivors=5)
    far_admin = User(username='syn_sl_far', email_address='syn_sl_far@synthetic.test',
                     role='admin', cenro='Alaminos', email_verified=True,
                     password_hash='x', must_change_password=False)
    db.session.add_all([test_report, far_admin])
    db.session.commit()
    test_report_id, far_id = test_report.report_id, far_admin.user_id

    def as_(uid, name, role, cenro):
        c = app.test_client()
        base.login(c, uid, name, role, cenro)
        return c
    admin = as_(s.cenro_admin_id, s.cenro_admin_name, 'admin', 'Urdaneta City')
    province = as_(s.penro_id, s.penro_name, 'admin', None)
    far = as_(far_id, 'syn_sl_far', 'admin', 'Alaminos')
    officer = as_(s.officer_id, s.officer_name, 'field_officer', 'Urdaneta City')
    guest = app.test_client()

    def unplanted(client):
        """Barangays the dashboard suggests, with every one equally suitable."""
        with mock.patch.object(dash, 'recommend_for_location', lambda *a, **k: {
                'found': True,
                'recommendations': [{'specie_name': 'Narra', 'similarity': 0.9}]}):
            j = client.get('/api/dashboard-analytics').get_json()
        return {b['barangay'] for b in j['unplanted_top']}

    # ------------------------------------------------------------------
    # before: everything counts
    # ------------------------------------------------------------------
    b_over, b_prov = overview(admin), overview(province)
    b_export, (b_heat, b_drawn) = export(admin), shading(admin)
    check('0 before: the Overview counts them',
          b_over['Approved reports'] == '2' and b_over['Published boundaries'] == '1'
          and b_over['note'] is None, {k: v for k, v in b_over.items() if k != 'html'})
    check('0 before: the export has them',
          {'SL-TEST', 'SL-CITY', 'SL-BESIDE'} <= b_export['sites']
          and test_report_id in b_export['reports']
          and {made_from, adopts, plain} <= b_export['requests'])
    check('0 before: the map shades them',
          b_heat['target'][('Villasis', 'Nalsian')] == 104999
          and {t_import, t_city} <= b_drawn['target'], b_drawn)
    check('0 before: no town or row is labelled, and no banner',
          map_towns(province) == [] and banner(admin, '/sites') is None
          and '>Simulated</span>' not in text(admin, '/sites'))
    check('0 before: their barangay has a site', 'Nalsian' not in unplanted(admin))

    Site.query.filter(Site.site_id.in_(tests)).update(
        {Site.is_simulated: True}, synchronize_session=False)
    Organization.query.filter_by(organization_id=org).update({'is_simulated': True})
    db.session.commit()

    # ---- 1
    over, prov = overview(admin), overview(province)
    check('1 CENRO: the report on a simulated site is gone',
          over['Approved reports'] == '1' and over['Mean survival'] == '79.0%',
          (over['Approved reports'], over['Mean survival']))
    check('1 and the boundary, and the requests for a simulated site',
          over['Published boundaries'] == '0'
          and int(over['Approved requests']) == int(b_over['Approved requests']) - 2,
          over['Approved requests'])
    check('1 the page names no simulated site', 'SL-TEST' not in over['html'])
    check('1 it says what was left out',
          over['note'] == '1 approved report and 2 approved requests.', over['note'])
    check('1 Provincial Overview: the same',
          int(prov['Approved reports']) == int(b_prov['Approved reports']) - 1
          and int(prov['Approved requests']) == int(b_prov['Approved requests']) - 2
          and prov['note'] == over['note'])
    db.session.get(MonitoringReport, s.rp4_id).approval_status = 'Pending'
    db.session.commit()
    empty = overview(admin)
    check('1 with no real report left there is no survival figure',
          empty['Approved reports'] == '0' and empty['Mean survival'] == '&mdash;'
          and 'No approved monitoring reports yet' in empty['html'],
          empty['Mean survival'])
    db.session.get(MonitoringReport, s.rp4_id).approval_status = 'Approved'
    db.session.commit()

    # ---- 2
    x = export(admin)
    check('2 export: exactly the simulated sites are gone',
          b_export['sites'] - x['sites'] == {'SL-TEST', 'SL-CITY', 'SL-BESIDE', None}
          and x['sites'] <= b_export['sites'] and 'SL-REAL' in x['sites'],
          b_export['sites'] - x['sites'])
    check('2 the Summary counts the rest',
          x['summary']['Sites'] == b_export['summary']['Sites'] - 4
          and x['area'][-1] == b_export['area'][-1] - 8, (x['summary'], x['area']))
    check('2 their reports and requests are gone too',
          test_report_id not in x['reports'] and s.rp4_id in x['reports']
          and not {made_from, adopts} & x['requests'] and plain in x['requests'])
    check('2 the province exports none either',
          not {'SL-TEST', 'SL-CITY', 'SL-BESIDE', 'SL-FAR'} & export(province)['sites'])
    e = export(far)
    check('2 an office with only simulated sites gets an empty file',
          e['sites'] == set() and e['summary']['Sites'] == 0, e)
    page = text(admin, '/sites')
    years = set(re.findall(r'name="year" value="(\w+)"', page))
    check('2 the dialog has no year that only they have',
          '2021' in years and '2026' not in years, years)
    check('2 and says they are left out', 'Simulated sites are left out.' in page)

    # ---- 3
    heat, drawn = shading(admin)
    check('3 barangay shading: a barangay with only simulated sites has none',
          all(('Villasis', 'Nalsian') not in heat[m]
              and ('Urdaneta City', 'San Vicente') not in heat[m] for m in METRICS))
    key = ('Villasis', 'Bacag')
    check('3 one with both counts the real ones',
          [b_heat[m][key] - heat[m][key] for m in METRICS] == [1, 7, 7, 2.0],
          [b_heat[m][key] - heat[m][key] for m in METRICS])
    check('3 site areas: none is drawn',
          all(not tests & drawn[m] for m in METRICS) and tests & b_drawn['sites'])
    for who, c in (('guest', guest), ('province', province), ('their own office', far)):
        h, d = shading(c)
        check(f'3 {who}: no simulated site in any shading',
              not any(k[1] in ('Nalsian', 'San Vicente', 'Poblacion')
                      for m in METRICS for k in h[m])
              and all(not tests & d[m] for m in METRICS))

    # ---- 4
    def labelled(html):
        rows = re.findall(r'<tr\b[^>]*data-search="([^"]*)"[^>]*>(.*?)</tr>', html, re.S)
        return ({a for a, b in rows if '>Simulated</span>' in b},
                {a for a, b in rows if '>Simulated</span>' not in b})
    for who, c in (('CENRO admin', admin), ('field officer', officer)):
        yes, no = labelled(text(c, '/sites'))
        check(f'4 Sites, {who}: every simulated site is labelled, no other is',
              len(yes) == 4 and all('sl test' in x for x in yes)
              and no and not any('sl test' in x for x in no), (yes, no))
        # on one line with the name, "..." would hide it on a wide screen
        check(f'4 Sites, {who}: the label has its own line under the name',
              len(re.findall(r'<div class="text-secondary small fw-normal">\s*'
                             r'<span class="um-role">Simulated</span>',
                             text(c, '/sites'))) == 4)
    check('4 searching "simulated" finds them', all('simulated' in x for x in yes)
          and not any('simulated' in x for x in no))
    yes, no = labelled(text(admin, '/org/organizations'))
    check('4 Organizations: the same',
          len(yes) == 1 and 'lorem left out group' in next(iter(yes))
          and any('synthetic real growers' in x for x in no), (yes, no))

    # ---- 5
    for who, c in (('CENRO admin', admin), ('field officer', officer)):
        check(f'5 {who}: no town is labelled, the CENRO has real sites',
              map_towns(c) == [], map_towns(c))
    for who, c in (('guest', guest), ('province', province), ('their own office', far)):
        check(f'5 {who}: only the town of the office with no real site is',
              map_towns(c) == ['Bani'], map_towns(c))
    page = text(province, '/dashboard')
    munis = {m['municipality']: m for m in json.loads(re.search(
        r'"munis": (\[.*?\]),\s*"', page).group(1))} if '"munis": [' in page else {}
    check('5 dashboard map: the same towns',
          munis.get('Bani', {}).get('simulated') is True
          and 'Urdaneta City' not in munis
          and munis.get('Villasis', {}).get('simulated') is False, munis)
    again, _ = site(real, 'SL real far', bani, 10, cenro='Alaminos')
    db.session.commit()
    check('5 one real site in the office takes the label away',
          map_towns(province) == [] and map_towns(far) == [])
    ReforestationRecord.query.filter_by(site_id=again).delete()
    Site.query.filter_by(site_id=again).delete()
    db.session.commit()

    # ---- 6
    geo = admin.get('/api/sites-geo').get_json()['barangays']
    check('6 a marker is all simulated or all real',
          all({x['simulated'] for x in g['sites']} == {g['simulated']} for g in geo))
    there = [g for g in geo if g['barangay'] == 'Bacag' and not g['exact']]
    sim = [g for g in there if g['simulated']]
    check('6 in one barangay they get two markers, side by side',
          len(there) == 2 and len(sim) == 1 and sim[0]['beside'] is True
          and sim[0]['total_target'] == 7
          and all(not g['beside'] for g in there if not g['simulated']), there)
    check('6 alone in a barangay it stays at the centre',
          all(g['beside'] is False for g in far.get('/api/sites-geo')
              .get_json()['barangays']))
    said = {
        'published boundaries': admin.get('/api/published-boundaries').get_json()['boundaries'],
        'proposed boundaries': admin.get('/api/proposed-boundaries').get_json()['boundaries'],
        'approximate areas': admin.get('/api/approximate-areas').get_json()['boundaries'],
        'a town': admin.get('/api/municipality/Villasis').get_json()['sites'],
    }
    for name, rows in said.items():
        check(f'6 {name}: each site says whether it is simulated',
              any(r['simulated'] for r in rows)
              and all(r['simulated'] is (r['site_id'] in tests) for r in rows), rows)
    check('6 and so does its monitoring history',
          admin.get(f'/api/site-history/{t_import}').get_json()['simulated'] is True
          and admin.get(f'/api/site-history/{real_site}').get_json()['simulated'] is False)
    town = admin.get('/api/municipality/Villasis').get_json()
    mine = [x for x in town['sites'] if not x['simulated']]
    check('6 a town lists them, and counts only the real ones',
          len(town['sites']) == len(mine) + 3 and town['site_count'] == len(mine)
          and town['tree_total'] == sum(x['target_trees'] for x in mine), town['site_count'])
    town = admin.get('/api/municipality/Urdaneta City').get_json()
    check('6 a town with only simulated sites counts none',
          (town['site_count'], town['tree_total'], len(town['sites'])) == (0, 0, 1))
    town = province.get('/api/municipality/Bani').get_json()
    check('6 a town that is simulated as a whole counts its own',
          (town['site_count'], town['tree_total']) == (1, 30))
    page = text(admin, '/gis-map')
    # siteNameHtml() and siteNameText() write the label. A name written any
    # other way would miss it; the shading tooltip has real sites only.
    raw = re.findall(r'(?:escBoundary|escJs)\([^()]*site_name\)|\$\{[a-z]+\.site_name\}',
                     page)
    check('6 the map writes every site name through the labelled helper',
          raw == ['escBoundary(s.site_name)'], raw)
    check('6 and no town says "(includes simulated)"',
          '(includes simulated)' not in page)

    # ---- 7
    for url in ('/gis-map', '/sites', '/org/organizations'):
        check(f'7 CENRO with real sites, {url}: records, not districts',
              banner(admin, url) == NOTE_RECORDS, banner(admin, url))
    for url in ('/dashboard', '/admin/provincial-overview', '/admin/requests'):
        check(f'7 CENRO with real sites, {url}: no banner',
              banner(admin, url) is None, banner(admin, url))
    for url in ('/dashboard', '/gis-map', '/sites'):
        check(f'7 province, {url}: districts without real records',
              banner(province, url) == NOTE_DISTRICTS, banner(province, url))
        check(f'7 an office with none, {url}: the same',
              banner(far, url) == NOTE_DISTRICTS, banner(far, url))
    check('7 the Overview shows nothing simulated, so it never has one',
          banner(province, '/admin/provincial-overview') is None
          and banner(far, '/admin/provincial-overview') is None)

    # ---- 8
    check('8 a barangay with only a simulated site still needs one',
          {'Nalsian', 'San Vicente'} <= unplanted(admin)
          and 'Bacag' not in unplanted(admin), unplanted(admin))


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
