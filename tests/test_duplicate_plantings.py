"""
Planting records the contract import added twice, and an import that no
longer does.

Runs against a throwaway SQLite database (the synthetic seed of
test_publish_boundary.py).

WHAT IS UNDER TEST

    1  the script deletes only rows that are the same in every field but
       the import-filled date, keeps the oldest, and leaves alone:
       near-duplicates, sites with a contract date, sites made from a
       request, simulated sites
    2  looking changes nothing; reports move to the kept row; one audit
       row per deletion; a failure saves nothing; a second run finds none
    3  import: no contract date -> no planting date and the flag
    4  import again on another day: nothing is added, also after an
       approved report changed the survival, and beside rows imported
       before this fix
    5  a date that arrives later fills the same record
    6  a different quantity is a different planting

RUN

    python tests/test_duplicate_plantings.py

Exit code 0 when every check passes, 1 otherwise.
"""

import io
import os
import shutil
import sys
from datetime import date
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
import pandas as pd                                      # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Location, MonitoringReport, Organization,
    ReforestationRecord as Rec, Request, Site, TreeSpecie,
)
from scripts.tools import remove_duplicate_plantings as tool  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def ids():
    base.fresh()
    return sorted(i for (i,) in db.session.query(Rec.record_id))


def run_script(s):
    loc = Location.query.filter_by(barangay='Bacag').first()
    tree = TreeSpecie.query.first().tree_id
    org = Organization.query.first().organization_id

    def site(name, **extra):
        x = Site(location_id=loc.location_id, organization_id=org,
                 site_name=name, area_size_ha=1.0, cenro='Urdaneta City',
                 **extra)
        db.session.add(x)
        db.session.flush()
        return x.site_id

    def rec(site_id, day, qty=100, **extra):
        r = Rec(site_id=site_id, tree_id=tree, date_planted=day,
                target_quantity=qty, actual_quantity_planted=qty, **extra)
        db.session.add(r)
        db.session.flush()
        return r.record_id

    d1, d2, d3 = date(2026, 8, 18), date(2026, 9, 3), date(2026, 9, 8)
    plain = site('DP plain')
    keep = rec(plain, d1, survival_rate=86.0)
    gone1 = rec(plain, d2, survival_rate=86.0)
    gone2 = rec(plain, d3, survival_rate=86.0)
    near = rec(plain, d3, survival_rate=86.0, date_validated=date(2025, 11, 21))
    bigger = rec(plain, d3, qty=300)
    dated = site('DP dated', date_contract_executed=date(2021, 3, 1))
    rec(dated, d1), rec(dated, d2)
    req = Request(user_id=s.citizen_id, location_id=loc.location_id,
                  request_type='New Planting Site', status='Approved')
    db.session.add(req)
    db.session.flush()
    asked = site('DP asked', source_request_id=req.request_id)
    rec(asked, d1), rec(asked, d2)
    sim = site('DP simulated', is_simulated=True)
    rec(sim, d1), rec(sim, d2)
    rep = MonitoringReport(record_id=gone1, site_id=plain, user_id=s.officer_id,
                           monitoring_date=d3, survival_rate=86.0)
    db.session.add(rep)
    db.session.commit()
    rep_id, before = rep.report_id, ids()

    table, rows = tool.load()
    dupes, nears = tool.find(rows)
    tool.report(rows, dupes, nears)
    check('1 only the identical rows, the oldest kept',
          [(d['record_id'], k['record_id']) for d, k in dupes]
          == [(gone1, keep), (gone2, keep)], dupes)
    check('1 the near-duplicate is listed with the field that differs',
          any(n['record_id'] == near and f == ['date_validated']
              for n, _, f in nears), nears)
    db.session.rollback()
    check('2 looking changes nothing', ids() == before)

    real, calls = AuditLog.__init__, []

    def fail_second(self, **k):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError('stop')
        real(self, **k)
    with mock.patch.object(AuditLog, '__init__', fail_second):
        try:
            tool.apply(table, dupes)
        except RuntimeError:
            pass
    check('2 a failure on the second row saves nothing of the first',
          len(calls) == 2 and ids() == before
          and db.session.get(MonitoringReport, rep_id).record_id == gone1)

    table, rows = tool.load()
    check('2 applied', tool.apply(table, tool.find(rows)[0]) == 2)
    check('2 only those two are gone',
          ids() == [i for i in before if i not in (gone1, gone2)]
          and near in ids() and bigger in ids())
    check('2 the report points at the kept row',
          db.session.get(MonitoringReport, rep_id).record_id == keep)
    logs = AuditLog.query.filter_by(action='delete_duplicate_planting').all()
    check('2 one audit row per deletion, with the values',
          sorted(x.entity_id for x in logs) == [gone1, gone2]
          and all('target_quantity=100' in x.detail for x in logs)
          and any('monitoring_report: 1' in x.detail for x in logs))
    check('2 a second run finds none', tool.find(tool.load()[1])[0] == [])
    db.session.rollback()


def run_import(app, s):
    admin = app.test_client()
    base.login(admin, s.superadmin_id, s.superadmin_name, 'superadmin', None)
    D = 'DATE OF EXECUTION OF CONTRACT (MM/DD/YR) 15 DAYS UPON ISSUANCE OF NTP)'
    cols = ['MUNICIPALITY', 'BARANGAY', 'SITE CODE',
            'NAME OF PARTNER/CONTRACTOR (GROUP OR INDIVIDUAL)',
            'NO. OF SEEDLINGS TO BE PLANTED', 'NO. OF SEEDLINGS PLANTED',
            'SURVIVAL RATE ON THE 3RD YEAR', D]

    def send(code, qty=500, day=None, today=date(2026, 8, 18), survival=0.9):
        out = io.BytesIO()
        pd.DataFrame([['Villasis', 'Bacag', code, 'Synthetic Import Org', qty,
                       qty, survival, day]], columns=cols).to_excel(
            out, sheet_name='2026', index=False, startrow=2)
        out.seek(0)
        from app.routes import admin as mod
        with mock.patch.object(mod, 'dt', wraps=mod.dt) as clock:
            clock.utcnow.return_value = mod.dt(today.year, today.month, today.day)
            admin.post('/admin/reference-dataset/import',
                       data={'excel_file': (out, 'c.xlsx')},
                       content_type='multipart/form-data')
        base.fresh()
        site = Site.query.filter_by(site_code=code).one()
        return Rec.query.filter_by(site_id=site.site_id).order_by(Rec.record_id).all()

    rows = send('DP-1')
    check('3 no contract date: no planting date, and the flag',
          len(rows) == 1 and rows[0].date_planted is None
          and rows[0].date_planted_unknown is True)
    rows = send('DP-2', day='03/15/2021')
    check('3 with a date: the date, no flag',
          len(rows) == 1 and rows[0].date_planted is not None
          and rows[0].date_planted_unknown is False, rows)

    check('4 again on another day: nothing added',
          len(send('DP-1', today=date(2026, 9, 3))) == 1)
    check('4 a dated contract again: nothing added',
          len(send('DP-2', day='03/15/2021', today=date(2026, 9, 3))) == 1)
    check('4 a dated contract repeated without its date: nothing added',
          len(send('DP-2')) == 1)
    row = send('DP-1')[0]
    row.survival_rate, row.date_validated = 60.0, date(2026, 1, 1)
    db.session.commit()
    rows = send('DP-1')
    check('4 after an approved report: nothing added, its survival kept',
          len(rows) == 1 and rows[0].survival_rate == 60.0,
          [(r.record_id, r.survival_rate) for r in rows])
    # as the import stored it before this fix
    row = rows[0]
    row.date_planted, row.date_planted_unknown = date(2026, 8, 18), False
    db.session.commit()
    check('4 beside a row imported before the fix: nothing added',
          len(send('DP-1', today=date(2026, 12, 1))) == 1)

    rows = send('DP-1', day='03/15/2021')
    check('5 a date that arrives later fills the same record',
          len(rows) == 1 and rows[0].date_planted.year == 2021
          and rows[0].date_planted_unknown is False,
          [(r.date_planted, r.date_planted_unknown) for r in rows])
    send('DP-3')
    rows = send('DP-3', day='03/15/2021')
    check('5 the same for a record that had the flag',
          len(rows) == 1 and rows[0].date_planted is not None
          and rows[0].date_planted_unknown is False)

    send('DP-4')
    check('6 a different quantity is a different planting',
          len(send('DP-4', qty=700)) == 2)


def main():
    app = create_app()
    app.config['TESTING'] = True
    app.config['MAIL_SERVER'] = ''
    app.config['WTF_CSRF_ENABLED'] = False
    try:
        with app.app_context():
            db.create_all()
            s = base.seed()
            run_script(s)
            run_import(app, s)
    finally:
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
