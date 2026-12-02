"""
Marking test organizations, and their sites, as simulated.

Runs against a throwaway SQLite database (the synthetic seed of
test_publish_boundary.py).

WHAT IS UNDER TEST

    1  a dry run says what would change, and changes nothing
    2  refused, and nothing changed: an organization in use (an account),
       one that somebody applied to lead, an unknown ID; one bad ID stops
       the good one too
    3  applied: only the named organizations and all of their sites
       (archived and from a request as well); one audit row each; a
       failure half way saves nothing; a second run marks nothing
    4  the CENRO dashboard leaves them out of its figures. The maps label
       the sites, and a town only when its CENRO has no real site left
    5  nobody can claim a marked organization any more

RUN

    python tests/test_mark_simulated.py

Exit code 0 when every check passes, 1 otherwise.
"""

import contextlib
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
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Location, Organization, OrganizationRegistration,
    ReforestationRecord, Request, Site, TreeSpecie, User,
)
from app.services.org_registration import find_matches  # noqa: E402
from scripts.tools import mark_simulated as tool        # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def org(name):
    o = Organization(organization_name=name, organization_type='POs',
                     cenro='Urdaneta City')
    db.session.add(o)
    db.session.flush()
    return o.organization_id


def site(org_id, name, loc, seedlings, survival=None, **extra):
    s = Site(location_id=loc, organization_id=org_id, site_name=name,
             area_size_ha=2.0, **{'cenro': 'Urdaneta City', **extra})
    db.session.add(s)
    db.session.flush()
    db.session.add(ReforestationRecord(
        site_id=s.site_id, tree_id=TreeSpecie.query.first().tree_id,
        date_planted=date(2021, 1, 1), target_quantity=seedlings,
        actual_quantity_planted=seedlings, survival_rate=survival))
    db.session.flush()
    return s.site_id


def account(name, org_id=None):
    u = User(username=name, email_address=f'{name}@synthetic.test',
             role='normal_user', email_verified=True, organization_id=org_id,
             org_role='member' if org_id else None,
             org_status='active' if org_id else None)
    u.set_password('synthetic-password-1')
    db.session.add(u)
    db.session.flush()
    return u.user_id


def command(*args):
    """Run the script as from the command line: (exit code, its output)."""
    base.fresh()
    text = io.StringIO()
    with mock.patch.object(sys, 'argv', ['script', *map(str, args)]), \
            contextlib.redirect_stdout(text):
        code = tool.main()
    base.fresh()
    return code, text.getvalue()


def marked():
    """(organization IDs, site IDs) that are simulated."""
    base.fresh()
    return ({i for (i,) in db.session.query(Organization.organization_id)
             .filter(Organization.is_simulated.is_(True))},
            {i for (i,) in db.session.query(Site.site_id)
             .filter(Site.is_simulated.is_(True))})


def seedlings_tile(client):
    html = client.get('/dashboard').get_data(as_text=True)
    return re.search(r'Seedlings \(contracted\)</span>\s*'
                     r'<span class="dash-tile-value">([^<]+)<', html).group(1)


def map_towns(client):
    html = client.get('/gis-map').get_data(as_text=True)
    files = json.loads(re.search(r'id="map-files">(.*?)</script>', html,
                                 re.S).group(1))
    return files['simulated']


def run(app, s):
    bacag = Location.query.filter_by(barangay='Bacag').first().location_id
    town = Location(psgc_code='SYN-MS-1', region='Region I',
                    province='Pangasinan', municipality='Urdaneta City',
                    barangay='San Vicente', latitude=15.97, longitude=120.57,
                    elevation_m=20.0)
    # a town of CENRO Alaminos, which has no other site
    far = Location(psgc_code='SYN-MS-2', region='Region I',
                   province='Pangasinan', municipality='Bani',
                   barangay='Poblacion', latitude=16.18, longitude=119.86,
                   elevation_m=10.0)
    db.session.add_all([town, far])
    db.session.flush()
    town, far = town.location_id, far.location_id

    real = org('Synthetic Real Growers')
    real_site = site(real, 'MS real', bacag, 1000, survival=80.0)
    one, two = org('Lorem Test One'), org('Lorem Test Two')
    req = Request(user_id=s.citizen_id, location_id=bacag,
                  request_type='New Planting Site', status='Approved')
    db.session.add(req)
    db.session.flush()
    mine = {site(one, 'MS import', bacag, 50, survival=100.0),
            site(one, 'MS asked', bacag, 99999,
                 source_request_id=req.request_id),
            site(one, 'MS archived', bacag, 7, site_status='Not Suitable'),
            site(two, 'MS city', town, 60, survival=70.0)}
    distant = org('Lorem Distant Group')
    far_site = site(distant, 'MS far', far, 30, cenro='Alaminos')
    used, wanted = org('Lorem Used Group'), org('Lorem Wanted Group')
    site(used, 'MS used', bacag, 5)
    account('syn_ms_member', used)
    db.session.add(OrganizationRegistration(
        applicant_id=account('syn_ms_applicant'), status='Pending',
        organization_name='Lorem Wanted Group', organization_type='Association',
        municipality='Villasis', cenro='Urdaneta City', contact_name='x',
        contact_number='09171234567', proof_type='SEC',
        claimed_organization_id=wanted))
    db.session.commit()
    before = marked()

    admin = app.test_client()
    base.login(admin, s.cenro_admin_id, s.cenro_admin_name, 'admin',
               'Urdaneta City')
    tile = int(seedlings_tile(admin).replace(',', ''))
    province = app.test_client()
    base.login(province, s.penro_id, s.penro_name, 'admin', None)
    check('4 before: no town has a label', map_towns(province) == [])
    check('5 before: the organization can be claimed',
          any(m['org'].organization_id == one for m in find_matches('Lorem Test One')))

    # ---- 1
    code, text = command(one, two)
    check('1 a dry run names the organizations and their sites',
          code == 0 and 'DRY RUN' in text and 'Lorem Test One' in text
          and all(f'site {i} ' in text for i in mine)
          and 'MS real' not in text, text)
    check('1 it says what the figures become',
          f'{tile:,} -> {tile - 50 - 99999 - 60:>10,}' in text, text)
    check('1 and what the maps show: the sites, not the towns',
          'each of these sites says "(Simulated)"' in text
          and 'Urdaneta City: no label, CENRO Urdaneta City has real sites' in text
          and 'Villasis: no label, CENRO Urdaneta City has real sites' in text,
          text)
    code, text = command(distant)
    check('1 a town is labelled when its CENRO has no real site left',
          code == 0 and 'Bani: "(Simulated)", CENRO Alaminos has no real site '
          'left' in text, text)
    check('1 nothing is marked', marked() == before)

    # ---- 2
    for why, ids, words in (
            ('an account belongs to it', [used], 'so it is in use'),
            ('somebody applied to lead it', [wanted], 'has applied to lead'),
            ('an unknown ID', [999999], 'no organization 999999'),
            ('a good ID beside a bad one', [one, used], 'so it is in use')):
        code, text = command(*ids, '--apply')
        check(f'2 refused: {why}', code == 1 and 'STOPPED' in text
              and words in text and marked() == before, text)

    # ---- 3
    real_init, calls = AuditLog.__init__, []

    def fail_second(self, **k):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError('stop')
        real_init(self, **k)
    with mock.patch.object(AuditLog, '__init__', fail_second):
        try:
            tool.apply(tool.find([one, two]))
        except RuntimeError:
            pass
    check('3 a failure on the second saves nothing of the first',
          len(calls) == 2 and marked() == before)

    code, text = command(one, two, '--apply')
    orgs, sites = marked()
    check('3 the two organizations and all their sites are marked',
          code == 0 and 'DONE. 2 organization(s) and 4 site(s)' in text
          and orgs - before[0] == {one, two} and sites - before[1] == mine,
          (text, orgs, sites))
    check('3 the real one is not', real_site not in sites and real not in orgs)
    logs = AuditLog.query.filter_by(action='mark_simulated').all()
    check('3 one audit row each, with the sites',
          sorted(x.entity_id for x in logs) == sorted([one, two])
          and all(str(i) in ' '.join(x.detail for x in logs) for i in mine))
    code, text = command(one, two, '--apply')
    check('3 a second run marks nothing and logs nothing',
          code == 0 and ' 0 site(s)' in text and marked() == (orgs, sites)
          and AuditLog.query.filter_by(action='mark_simulated').count() == 2)

    # ---- 4
    check('4 the dashboard leaves their seedlings out',
          int(seedlings_tile(admin).replace(',', '')) == tile - 50 - 99999 - 60)
    check('4 no town is labelled: the CENRO has other real sites',
          map_towns(admin) == [] and map_towns(province) == [],
          map_towns(province))
    geo = admin.get('/api/sites-geo').get_json()
    flags = {x['site_id']: x['simulated'] for g in geo['barangays']
             for x in g['sites']}
    check('4 the map knows which sites are simulated',
          flags[real_site] is False
          and all(flags[i] for i in mine if i in flags), flags)
    command(distant, '--apply')
    check('4 a town whose CENRO has none left is labelled',
          map_towns(province) == ['Bani'] and far_site in marked()[1],
          map_towns(province))

    # ---- 5
    check('5 nobody can claim it any more',
          not any(m['org'].organization_id == one
                  for m in find_matches('Lorem Test One')))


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
