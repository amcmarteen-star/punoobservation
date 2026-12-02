"""
Merge organizations that were recorded twice.

The DENR contract files spell one organization in several ways ("X
Association, Inc." and "X Association,Inc."), and each spelling became its
own organization. Two names are the same when they differ only in
punctuation, spacing, capital letters or "Inc." (name_key in
app/services/org_registration.py).

DRY RUN BY DEFAULT. Nothing is changed unless --apply is given.

    python -m scripts.tools.merge_organizations            # report only
    python -m scripts.tools.merge_organizations --apply    # merge, one transaction

Which copy is kept: the one with a leader, then with members, then with
more sites, then the lower ID. It takes the properly written name.

What --apply does, all in one transaction:
    - sites, requests, members and applications move to the kept copy
    - the kept copy gets the proper name
    - one audit log row per removed copy: its name, its ID, what moved
    - the other copy is deleted, only once nothing points at it

Older audit log rows and notifications are history: they hold the name as
text and stay as they are.

Left alone, with the reason printed: a group where two copies have a
leader, or whose copies are under different CENROs. Simulated
organizations are never touched. Take a database backup first.
"""

# Lets the file run with VS Code's Run button as well as python -m.
if __package__ in (None, ""):
    import os as _os, sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(
        _os.path.abspath(__file__)))))
    import scripts  # noqa: F401

import argparse
import re
import sys
from collections import defaultdict

from app.extensions import db
from app.models import AuditLog, Organization, Site, User
from app.services.org_registration import name_key
from app.utils.organization import has_active_leader
from scripts.common import app_context


def proper_name(name):
    """'X Association,Inc.' or 'X Association Inc' -> 'X Association, Inc.'"""
    name = ' '.join(name.split())
    name = re.sub(r'\s*,\s*', ', ', name)
    return re.sub(r',?\s+inc\.?$', ', Inc.', name, flags=re.I)


def references():
    """Every column that points at an organization, from the models, so a
    table added later is moved and checked too."""
    return [(table, column)
            for table in db.metadata.tables.values()
            for column in table.columns
            if any(fk.column.table.name == 'organization'
                   for fk in column.foreign_keys)]


def ids_pointing_at(org_id):
    """{'site.organization_id': [row ids]}, without the empty ones."""
    out = {}
    for table, column in references():
        key = list(table.primary_key.columns)[0]
        ids = [i for (i,) in db.session.execute(
            db.select(key).where(column == org_id).order_by(key))]
        if ids:
            out[f'{table.name}.{column.name}'] = ids
    return out


def _describe(org):
    return {
        'org': org,
        'leader': has_active_leader(org),
        'members': User.query.filter_by(
            organization_id=org.organization_id).count(),
        'sites': Site.query.filter_by(
            organization_id=org.organization_id).count(),
    }


def find_groups():
    """[{copies, name, problem}]; the copy to keep is first in copies."""
    by_key = defaultdict(list)
    for org in (Organization.query
                .filter(Organization.is_simulated.is_(False))
                .order_by(Organization.organization_id)):
        key = name_key(org.organization_name)
        if key:
            by_key[key].append(org)

    groups = []
    for orgs in by_key.values():
        if len(orgs) < 2:
            continue
        copies = sorted((_describe(o) for o in orgs), key=lambda c: (
            not c['leader'], not c['members'], -c['sites'],
            c['org'].organization_id))
        problem = None
        if sum(c['leader'] for c in copies) > 1:
            problem = 'more than one copy has a leader'
        elif len({o.cenro for o in orgs if o.cenro}) > 1:
            problem = 'the copies are under different CENROs'
        groups.append({
            'copies': copies, 'problem': problem,
            'name': proper_name(copies[0]['org'].organization_name)})
    return groups


def report(groups):
    moving = 0
    for number, g in enumerate(groups, start=1):
        print(f"\n{number}. {g['name']}")
        for c in g['copies']:
            org = c['org']
            if g['problem']:
                word = 'LEAVE '
            else:
                word = 'KEEP  ' if c is g['copies'][0] else 'REMOVE'
            print(f'   {word} {org.organization_id:>4}  '
                  f'"{org.organization_name}"  '
                  f"{c['sites']} site(s), {c['members']} member(s)"
                  f"{', has a leader' if c['leader'] else ''}")
        if g['problem']:
            print(f"   SKIPPED: {g['problem']}")
            continue
        for c in g['copies'][1:]:
            for where, ids in ids_pointing_at(c['org'].organization_id).items():
                print(f"   move   {where.split('.')[0]} ID "
                      f"{', '.join(map(str, ids))}")
                moving += len(ids)
        old = g['copies'][0]['org'].organization_name
        print(f"   name   {'stays as it is' if old == g['name'] else 'becomes the title above'}")
    merge = [g for g in groups if not g['problem']]
    print(f"\n{len(groups)} group(s) found, {len(merge)} to merge, "
          f"{len(groups) - len(merge)} skipped.")
    print(f"{moving} row(s) to move, "
          f"{sum(len(g['copies']) - 1 for g in merge)} "
          "organization(s) to remove.")


def merge_group(group):
    """Merge one group. The caller commits."""
    keep = group['copies'][0]['org']
    for copy in group['copies'][1:]:
        gone = copy['org']
        gone_id, gone_name = gone.organization_id, gone.organization_name
        moved = ids_pointing_at(gone_id)
        for table, column in references():
            db.session.execute(table.update().where(column == gone_id)
                               .values({column.name: keep.organization_id}))
        if keep.cenro is None:
            keep.cenro = gone.cenro
        db.session.flush()

        left = ids_pointing_at(gone_id)
        if left:
            raise RuntimeError(f"Organization {gone_id} is still used: {left}")
        # Written directly: log_action() needs a web request.
        db.session.add(AuditLog(
            username='merge_organizations', action='merge_organization',
            entity_type='organization', entity_id=keep.organization_id,
            detail=(f'Merged "{gone_name}" (ID {gone_id}) into '
                    f'"{group["name"]}" (ID {keep.organization_id}). Moved: '
                    + ('; '.join(f"{k} {', '.join(map(str, v))}"
                                 for k, v in moved.items()) or 'nothing'))))
        db.session.flush()
        db.session.expunge(gone)
        db.session.execute(db.delete(Organization).where(
            Organization.organization_id == gone_id))
    if keep.organization_name != group['name']:
        db.session.add(AuditLog(
            username='merge_organizations', action='rename_organization',
            entity_type='organization', entity_id=keep.organization_id,
            detail=f'"{keep.organization_name}" is now "{group["name"]}"'))
        keep.organization_name = group['name']


def apply(groups):
    """All groups or none. Returns how many were merged."""
    def totals():
        return [db.session.execute(
            db.select(db.func.count(column))).scalar()
            for _, column in references()]
    try:
        before = totals()
        merge = [g for g in groups if not g['problem']]
        for group in merge:
            merge_group(group)
        db.session.flush()
        if totals() != before:
            raise RuntimeError("The totals changed, so nothing was saved.")
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return len(merge)


def main():
    parser = argparse.ArgumentParser(
        description="Merge organizations that were recorded twice.")
    parser.add_argument('--apply', action='store_true',
                        help="save the changes (default: report only)")
    args = parser.parse_args()

    with app_context():
        if not args.apply and db.engine.dialect.name == 'postgresql':
            # the database itself refuses any change in a dry run
            db.session.execute(db.text('SET TRANSACTION READ ONLY'))
        url = db.engine.url
        print(f"Database: {url.database} on {url.host or 'this computer'}")
        groups = find_groups()
        report(groups)
        if not args.apply:
            print("\nDRY RUN. Nothing was changed. "
                  "Back up, then run again with --apply.")
            return 0
        done = apply(groups)
        left = [g for g in find_groups() if not g['problem']]
        print(f"\nDONE. {done} group(s) merged, {len(left)} left to merge.")
        return 1 if left else 0


if __name__ == '__main__':
    sys.exit(main())
