"""
Merging organizations recorded twice, and an import that no longer makes
second copies.

Runs against a throwaway SQLite database (the synthetic seed of
test_publish_boundary.py).

WHAT IS UNDER TEST

    1  proper names
    2  the groups: which copy is kept; two leaders, two CENROs and
       simulated organizations are left alone; looking changes nothing
    3  the merge: sites, requests, members and applications move, the
       name is written properly, the copy is gone, the audit log says so,
       older history does not stop it; a second run finds nothing
    4  a failure saves nothing
    5  the contract import: other spellings of a recorded name reuse it,
       also within one new file; importing again adds nothing

RUN

    python tests/test_merge_organizations.py

Exit code 0 when every check passes, 1 otherwise.
"""

import io
import os
import shutil
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
import pandas as pd                                      # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Location, Notification, Organization,
    OrganizationRegistration, Request, Site, User,
)
from scripts.tools import merge_organizations as tool   # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def org(name, cenro='Urdaneta City', simulated=False):
    o = Organization(organization_name=name, organization_type='POs',
                     cenro=cenro, is_simulated=simulated)
    db.session.add(o)
    db.session.flush()
    return o.organization_id


def site(org_id, name):
    loc = Location.query.filter_by(barangay='Bacag').first()
    s = Site(location_id=loc.location_id, organization_id=org_id,
             site_name=name, area_size_ha=1.0)
    db.session.add(s)
    db.session.flush()
    return s.site_id


def person(name, org_id, role='member', status='active'):
    u = User(username=name, email_address=f'{name}@synthetic.test',
             role='normal_user', organization_id=org_id, org_role=role,
             org_status=status, email_verified=True)
    u.set_password('synthetic-password-1')
    db.session.add(u)
    db.session.flush()
    return u.user_id


def snapshot():
    base.fresh()
    return (sorted((o.organization_id, o.organization_name)
                   for o in Organization.query.all()),
            sorted((s.site_id, s.organization_id) for s in Site.query.all()),
            AuditLog.query.count())


def workbook(rows):
    """A contract sheet as the importer reads it: headers on row 3."""
    cols = ['MUNICIPALITY', 'BARANGAY', 'SITE CODE', 'YEAR CONTRACTED',
            'NAME OF PARTNER/CONTRACTOR (GROUP OR INDIVIDUAL)']
    out = io.BytesIO()
    pd.DataFrame(rows, columns=cols).to_excel(
        out, sheet_name='2026', index=False, startrow=2)
    out.seek(0)
    return out


def run(app, s):
    # ---- 1
    for raw in ('Puno Workers Association,Inc.', 'Puno Workers Association Inc',
                'Puno  Workers Association , Inc.',
                'Puno Workers Association, Inc.'):
        check(f'1 "{raw}"',
              tool.proper_name(raw) == 'Puno Workers Association, Inc.',
              tool.proper_name(raw))
    check('1 other names are left alone',
          tool.proper_name('Vinca Cooperative') == 'Vinca Cooperative')

    # ---- 2
    more = org('Sinag Planters Association,Inc.')
    less = org('Sinag Planters Association, Inc.')
    led = org('Bukal Growers, Inc.')
    big = org('Bukal Growers Inc.')
    two_a, two_b = org('Dalawa Group'), org('Dalawa  Group.')
    far_a, far_b = org('Malayo Group'), org('Malayo Group.', cenro='Dagupan')
    org('Kunwari Group', simulated=True), org('Kunwari Group.', simulated=True)
    s1, s2, s3 = site(more, 'a'), site(more, 'b'), site(less, 'c')
    site(led, 'd'), site(big, 'e'), site(big, 'f')
    person('syn_mg_lead', led, 'leader')
    waiting = person('syn_mg_wait', big, status='pending')
    person('syn_mg_x', two_a, 'leader'), person('syn_mg_y', two_b, 'leader')
    loc = Location.query.filter_by(barangay='Bacag').first()
    req = Request(user_id=waiting, location_id=loc.location_id,
                  organization_id=big, request_type='New Planting Site',
                  status='Submitted')
    reg = OrganizationRegistration(
        applicant_id=waiting, organization_name='Sinag Planters',
        organization_type='Association', municipality='Villasis',
        cenro='Urdaneta City', contact_name='x', contact_number='09171234567',
        proof_type='SEC', status='Returned', claimed_organization_id=less)
    db.session.add_all([req, reg,
        AuditLog(action='appoint_leader', entity_type='organization',
                 entity_id=less, detail='old history'),
        Notification(user_id=waiting, notification_type='Membership',
                     message='Sinag Planters Association, Inc. news')])
    db.session.commit()
    req_id, reg_id = req.request_id, reg.registration_id

    before = snapshot()
    groups = tool.find_groups()
    tool.report(groups)
    check('2 looking changes nothing', snapshot() == before)
    groups = tool.find_groups()
    kept = {g['name']: g['copies'][0]['org'].organization_id for g in groups}
    check('2 four real groups, no simulated one',
          len(groups) == 4 and not any('Kunwari' in n for n in kept), kept)
    check('2 more sites is kept', kept['Sinag Planters Association, Inc.'] == more)
    check('2 a leader counts before sites', kept['Bukal Growers, Inc.'] == led)
    skipped = {g['name']: g['problem'] for g in groups if g['problem']}
    check('2 two leaders and two CENROs are skipped', len(skipped) == 2, skipped)

    # ---- 4 (before the real merge)
    real, calls = tool.merge_group, []

    def fails_second(group):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError('stop')
        real(group)
    with mock.patch.object(tool, 'merge_group', fails_second):
        try:
            tool.apply(tool.find_groups())
            stopped = False
        except RuntimeError:
            stopped = True
    check('4 a failure in the second group saves nothing of the first',
          stopped and snapshot() == before)

    # ---- 3
    check('3 two groups merged', tool.apply(tool.find_groups()) == 2)
    base.fresh()
    check('3 the sites are together',
          {x.site_id for x in Site.query.filter_by(organization_id=more)}
          == {s1, s2, s3})
    check('3 the request, the member and the application moved',
          db.session.get(Request, req_id).organization_id == led
          and db.session.get(User, waiting).organization_id == led
          and db.session.get(User, waiting).org_status == 'pending'
          and db.session.get(OrganizationRegistration, reg_id)
          .claimed_organization_id == more)
    check('3 the kept copy has the proper name',
          db.session.get(Organization, more).organization_name
          == 'Sinag Planters Association, Inc.')
    check('3 the copies are gone', not db.session.get(Organization, less)
          and not db.session.get(Organization, big))
    check('3 the skipped groups are untouched', all(
        db.session.get(Organization, i) for i in (two_a, two_b, far_a, far_b)))
    rows = AuditLog.query.filter_by(action='merge_organization').all()
    check('3 the audit log has the old name, the old ID and the moved site',
          len(rows) == 2 and any(
              '"Sinag Planters Association, Inc."' in r.detail
              and f'(ID {less})' in r.detail
              and f'site.organization_id {s3}' in r.detail
              and r.entity_id == more for r in rows),
          [r.detail for r in rows])
    check('3 older history stays as it was',
          AuditLog.query.filter_by(detail='old history').one().entity_id == less
          and Notification.query.filter_by(user_id=waiting).count() == 1)
    after = snapshot()
    check('3 a second run merges nothing',
          tool.apply(tool.find_groups()) == 0 and snapshot() == after)

    # ---- 5
    admin = app.test_client()
    base.login(admin, s.superadmin_id, s.superadmin_name, 'superadmin', None)
    data = [['Villasis', 'Bacag', 'MG-1', 2026, 'SINAG PLANTERS ASSOCIATION,INC.'],
            ['Villasis', 'Bacag', 'MG-2', 2026, 'Sinag Planters Assoc. Inc'],
            ['Villasis', 'Bacag', 'MG-3', 2026, 'Bagong Lakas Association,Inc.'],
            ['Villasis', 'Bacag', 'MG-4', 2026, 'Bagong Lakas Association, Inc.']]

    def send():
        admin.post('/admin/reference-dataset/import',
                   data={'excel_file': (workbook(data), 'contracts.xlsx')},
                   content_type='multipart/form-data')
        base.fresh()
        return Organization.query.count()
    count = Organization.query.count()
    first = send()
    owner = {c: Site.query.filter_by(site_code=c).one().organization_id
             for c in ('MG-1', 'MG-2', 'MG-3', 'MG-4')}
    check('5 other spellings reuse the recorded organization',
          owner['MG-1'] == owner['MG-2'] == more, owner)
    check('5 two spellings in one new file make one organization',
          first == count + 1 and owner['MG-3'] == owner['MG-4'])
    check('5 importing the file again adds none', send() == first)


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
