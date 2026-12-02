"""
Remove planting records that the contract import added twice.

When a contract had no date, the import used the day of the import as the
planting date. Importing the file again on another day then looked like a
new planting, and the site's contracted seedlings were counted twice.

DRY RUN BY DEFAULT. Nothing is changed unless --apply is given.

    python -m scripts.tools.remove_duplicate_plantings            # report only
    python -m scripts.tools.remove_duplicate_plantings --apply    # delete, one transaction
    python -m scripts.tools.remove_duplicate_plantings --merge 13 81 [--apply]

A row is deleted only when another row of the same site is the same in
every field except the import-filled date. The oldest row (lowest ID) is
kept. A date counts as import-filled only when the site came from an
import and has no contract date.

Near-duplicates (same site, species and quantity, but another field
differs) are listed and left alone. So are simulated sites.

--merge KEEP REMOVE handles one near-duplicate, and only those two records:
KEEP gets the values it does not have itself, and REMOVE is deleted. Two
different values are never merged: it stops and says which field.

What --apply does, all in one transaction:
    - monitoring reports, and anything else that points at a deleted row,
      point at the kept row
    - one audit log row per deleted row, with all its values
    - the rows are deleted

It reads the table as it is in the database, so it runs before or after
the migration that makes the date optional. Take a backup first.
"""

# Lets the file run with VS Code's Run button as well as python -m.
if __package__ in (None, ""):
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(
        _os.path.abspath(__file__)))))
    import scripts  # noqa: F401

import argparse
import sys
from collections import defaultdict

import sqlalchemy as sa

from app.extensions import db
from app.models import AuditLog, Site
from app.services.dashboard_data import official_site_ids
from scripts.common import app_context

TABLE = 'reforestation_record'
KEY = 'record_id'
# the import-filled date, and the flag that says it is unknown
DATE_FIELDS = ('date_planted', 'date_planted_unknown')


def _table():
    return sa.Table(TABLE, sa.MetaData(), autoload_with=db.session.connection())


def references():
    """[(table, column)] in the database that point at a planting record."""
    meta = sa.MetaData()
    meta.reflect(bind=db.session.connection())
    return [(t, c) for t in meta.tables.values() for c in t.columns
            if any(fk.column.table.name == TABLE for fk in c.foreign_keys)]


def load():
    """(table, {site_id: [rows, oldest first]}) for the real sites."""
    table = _table()
    real = {s for (s,) in db.session.query(Site.site_id).filter(
        Site.is_simulated.is_(False))}
    by_site = defaultdict(list)
    for row in db.session.execute(
            table.select().order_by(table.c[KEY])).mappings():
        if row['site_id'] in real:
            by_site[row['site_id']].append(dict(row))
    return table, by_site


def _not_compared():
    """A function: site_id -> the fields that do not count there. Always the
    ID; the date too when the site was imported with no contract date."""
    undated = {s for (s,) in db.session.query(Site.site_id).filter(
        Site.date_contract_executed.is_(None),
        Site.source_request_id.is_(None))}
    return lambda site_id: {KEY} | (set(DATE_FIELDS) if site_id in undated
                                    else set())


def find(by_site):
    """(duplicates, near): duplicates are (row to delete, row to keep);
    near are (row, earlier row, the fields that differ)."""
    not_compared = _not_compared()
    duplicates, near = [], []
    for site_id, rows in sorted(by_site.items()):
        kept = []
        ignored = not_compared(site_id)
        for row in rows:
            diffs = [(k, sorted(f for f in row
                                if f not in ignored and row[f] != k[f]))
                     for k in kept]
            same = next((k for k, d in diffs if not d), None)
            if same is not None:
                duplicates.append((row, same))
                continue
            for k, d in diffs:
                if (row['tree_id'], row['target_quantity']) == (
                        k['tree_id'], k['target_quantity']):
                    near.append((row, k, d))
                    break
            kept.append(row)
    return duplicates, near


def find_merge(by_site, keep_id, remove_id):
    """
    ((row to delete, row to keep), {field: value the kept row gets}) for two
    records of one planting. ValueError, with the reason, when they cannot
    be merged.
    """
    rows = {r[KEY]: r for site_rows in by_site.values() for r in site_rows}
    for wanted in (keep_id, remove_id):
        if wanted not in rows:
            raise ValueError(f"there is no planting record {wanted} on a "
                             "real site")
    if keep_id == remove_id:
        raise ValueError("give two different records")
    keep, row = rows[keep_id], rows[remove_id]
    if keep['site_id'] != row['site_id']:
        raise ValueError(f"record {keep_id} is of site {keep['site_id']} and "
                         f"record {remove_id} of site {row['site_id']}")
    ignored, fill = _not_compared()(keep['site_id']), {}
    for field in keep:
        if field in ignored or keep[field] == row[field]:
            continue
        if keep[field] is None:
            fill[field] = row[field]
        elif row[field] is not None:
            raise ValueError(f"both records have a {field}, and they differ: "
                             f"{keep[field]} / {row[field]}")
    return (row, keep), fill


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def totals(by_site, without=(), fill=None):
    """{site_id: (contracted seedlings, survival)}, as the dashboards
    work them out, leaving out the given record IDs. fill is
    {record ID: {field: value}} for a record that gets values."""
    fill = fill or {}
    return {s: (sum(r['target_quantity'] or 0 for r in rows),
                _mean([r['survival_rate'] for r in rows]))
            for s, rows in ((s, [{**r, **fill.get(r[KEY], {})} for r in rows
                                 if r[KEY] not in without])
                            for s, rows in by_site.items())}


def _seedlings(title, old, new, width=52):
    print(f"   {title[:width].ljust(width)} {old:>10,} -> {new:>10,}")


def _show(row):
    return (f"record {row[KEY]}: dated {row['date_planted']}, "
            f"{row['target_quantity']:,} seedlings, survival "
            f"{row['survival_rate'] if row['survival_rate'] is not None else 'none'}")


def _report_moves(gone):
    """What points at the rows that go."""
    moving = []
    for table, column in references():
        key = list(table.primary_key.columns)[0]
        for rid, points in db.session.execute(
                sa.select(key, column).where(column.in_(gone or {-1}))):
            moving.append(f"{table.name} {rid} (was on record {points})")
    print("\nMOVE to the kept row: " + (', '.join(moving) or
          'nothing points at these rows'))


def report_merge(by_site, pair, fill):
    """What --merge would do."""
    row, keep = pair
    site = db.session.get(Site, keep['site_id'])
    print("\nMERGE one near-duplicate")
    print(f"\n   Site {site.site_id} {site.site_code or ''}  "
          f"{site.organization.organization_name}")
    print(f"      keep   {_show(keep)}")
    print(f"      DELETE {_show(row)}")
    for field, value in fill.items():
        print(f"      record {keep[KEY]} gets {field}: "
              f"{keep[field]} -> {value}")
    if not fill:
        print(f"      record {keep[KEY]} already has every value")
    _report_moves({row[KEY]})
    report_totals(by_site, {row[KEY]}, {keep[KEY]: fill})


def report(by_site, duplicates, near):
    sites = {s.site_id: s for s in Site.query.all()}
    print(f"\nDELETE: {len(duplicates)} record(s)")
    for site_id in sorted({d['site_id'] for d, _ in duplicates}):
        site = sites[site_id]
        mine = [(d, k) for d, k in duplicates if d['site_id'] == site_id]
        print(f"\n   Site {site_id} {site.site_code or ''}  "
              f"{site.organization.organization_name}")
        print(f"      keep   {_show(mine[0][1])}")
        for d, _ in mine:
            print(f"      DELETE {_show(d)}")

    gone = {d[KEY] for d, _ in duplicates}
    _report_moves(gone)

    print(f"\nNEAR-DUPLICATES, NOT TOUCHED: {len(near)}")
    for row, k, fields in near:
        site = sites[row['site_id']]
        print(f"   Site {site.site_id} {site.site_code or ''}  "
              f"{site.organization.organization_name}")
        print(f"      {_show(k)}\n      {_show(row)}")
        for f in fields:
            print(f"      differs in {f}: {k[f]} / {row[f]}")
        if all(k[f] is None or row[f] is None for f in fields):
            print(f"      to merge them: --merge {k[KEY]} {row[KEY]}")
    report_totals(by_site, gone)


def report_totals(by_site, gone, fill=None):
    """The figures now and after."""
    sites = {s.site_id: s for s in Site.query.all()}
    old, new = totals(by_site), totals(by_site, gone, fill)
    changed = [s for s in old if old[s] != new[s]]
    print("\nCONTRACTED SEEDLINGS, now -> after")
    print("\n Per site (only those that change)")
    for s in sorted(changed):
        _seedlings(f"Site {s} {sites[s].site_code or ''}", old[s][0], new[s][0])
    official = set(official_site_ids(Site.is_simulated.is_(False)))

    def grouped(title, name, only_changed):
        print(f"\n {title}")
        groups = defaultdict(list)
        for s in official & set(old):
            groups[name(sites[s])].append(s)
        for g in sorted(groups):
            a = sum(old[s][0] for s in groups[g])
            b = sum(new[s][0] for s in groups[g])
            if a != b or not only_changed:
                _seedlings(g, a, b)
    grouped("Per organization, official sites (only those that change)",
            lambda s: s.organization.organization_name, True)
    grouped("Per CENRO, official sites",
            lambda s: f"CENRO {s.cenro or 'not set'}", False)
    a = _mean([old[s][1] for s in official if s in old])
    b = _mean([new[s][1] for s in official if s in new])
    print("\n Survival, plain average of the official sites: "
          + (f"{a:.2f}% -> {b:.2f}%" if a is not None else 'none'))


def apply(table, duplicates, fill=None):
    """Fill in (for a merge), repoint, log and delete. All or nothing.
    Returns how many. fill is {field: value} for the one kept row."""
    try:
        refs = references()
        for row, keep in duplicates:
            if fill:
                db.session.execute(table.update().where(
                    table.c[KEY] == keep[KEY]).values(fill))
                changes = ', '.join(f"{f} {keep[f]} -> {v}"
                                    for f, v in fill.items())
                db.session.add(AuditLog(
                    username='remove_duplicate_plantings',
                    action='merge_planting', entity_type=TABLE,
                    entity_id=keep[KEY],
                    detail=f"Took from record {row[KEY]}: {changes}"))
            moved = []
            for ref, column in refs:
                n = db.session.execute(
                    ref.update().where(column == row[KEY])
                    .values({column.name: keep[KEY]})).rowcount
                if n:
                    moved.append(f"{ref.name}: {n}")
            values = ', '.join(f"{k}={v}" for k, v in row.items())
            # Written directly: log_action() needs a web request.
            db.session.add(AuditLog(
                username='remove_duplicate_plantings',
                action='delete_duplicate_planting', entity_type=TABLE,
                entity_id=row[KEY],
                detail=(f"Deleted a duplicate of record {keep[KEY]}. "
                        f"Repointed: {'; '.join(moved) or 'nothing'}. "
                        f"It was: {values}")))
            gone = db.session.execute(
                table.delete().where(table.c[KEY] == row[KEY])).rowcount
            if gone != 1:
                raise RuntimeError(f"Record {row[KEY]} was not deleted.")
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return len(duplicates)


def main():
    parser = argparse.ArgumentParser(
        description="Remove planting records the import added twice.")
    parser.add_argument('--apply', action='store_true',
                        help="delete them (default: report only)")
    parser.add_argument('--merge', nargs=2, type=int,
                        metavar=('KEEP', 'REMOVE'),
                        help="only these two records: KEEP gets the values "
                             "it lacks, REMOVE is deleted")
    args = parser.parse_args()
    with app_context():
        if not args.apply and db.engine.dialect.name == 'postgresql':
            # the database itself refuses any change in a dry run
            db.session.execute(sa.text('SET TRANSACTION READ ONLY'))
        url = db.engine.url
        print(f"Database: {url.database} on {url.host or 'this computer'}")
        table, by_site = load()
        fill = None
        if args.merge:
            try:
                pair, fill = find_merge(by_site, *args.merge)
            except ValueError as problem:
                print(f"\nSTOPPED: {problem}. Nothing was changed.")
                return 1
            duplicates = [pair]
            report_merge(by_site, pair, fill)
        else:
            duplicates, near = find(by_site)
            report(by_site, duplicates, near)
        if not args.apply:
            print("\nDRY RUN. Nothing was changed. "
                  "Back up, then run again with --apply.")
            return 0
        done = apply(table, duplicates, fill)
        if args.merge:
            print("\nDONE. Record {1} is merged into record {0}."
                  .format(*args.merge))
            return 0
        left, _ = find(load()[1])
        print(f"\nDONE. {done} record(s) deleted, {len(left)} left to delete.")
        return 1 if left else 0


if __name__ == '__main__':
    sys.exit(main())
