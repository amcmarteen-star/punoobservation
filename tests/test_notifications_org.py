"""
Request and site-visit notifications to the requester and leaders.

Reuses the synthetic seed and throwaway SQLite database of
test_publish_boundary.py, and the site helpers of test_site_visit.py.

WHAT IS UNDER TEST

    1  notify(): recipients as a set, the actor and excluded people
       dropped, no duplicates
    2  leaders hear the milestones after forwarding: CENRO approved /
       rejected, visit approved (site approved / not suitable), revisit
    3  the requester on a revisit: "Your site needs another field visit.
       This may delay the decision." without the CENRO's reason
    4  a leader's own request tells the other active leaders, not
       themself; a leader who is the requester is told once, never as
       a leader too
    5  a member who leaves: requests still with the organization
       (Pending Org Approval, Returned) are withdrawn as Cancelled and
       audit-logged; a forwarded one is untouched; requester and leaders
       are told; My Account's leave confirmation names the count
    6  a member removed by a leader: the same withdrawal; the member and
       the other leaders are told, not the leader who removed them; the
       Remove confirmation names the count
    7  Cancelled everywhere: never pending (member's Pending filter,
       CENRO Needs action), its own filter on both request pages, in the
       CENRO's Finished group, in the export choices, the CENRO cannot
       set a status on it, and the timeline ends "Withdrawn"

RUN

    python tests/test_notifications_org.py
"""

import io
import os
import shutil
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from test_temporary_site import as_officer               # noqa: E402
from test_site_visit import (                            # noqa: E402
    assign, latest_visit, make_temporary_site, visit_form,
)
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Location, Notification, Organization, Request, Site, User,
)
from app.routes import dashboard as dashboard_routes     # noqa: E402
from app.routes import visits as visits_routes           # noqa: E402
from app.services.notify import active_leader_ids, notify  # noqa: E402

RESULTS = []
REVISIT_TEXT = "Your site needs another field visit. This may delay the decision."


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def user(name, org_id, role):
    u = User(username=name, email_address=f'{name}@example.test',
             role='normal_user', organization_id=org_id, org_role=role,
             org_status='active', email_verified=True)
    u.set_password('Synthetic-pass-1')
    db.session.add(u)
    db.session.flush()
    return u.user_id


def inbox(uid):
    base.fresh()
    return [n.message for n in Notification.query.filter_by(user_id=uid)
            .order_by(Notification.notification_id)]


def mark(*uids):
    """Notification counts now, to compare against later."""
    return {u: len(inbox(u)) for u in uids}


def new_since(before, uid):
    return inbox(uid)[before[uid]:]


def request_row(uid, org_id, status):
    loc = Location.query.filter_by(barangay='Bacag').first()
    r = Request(user_id=uid, organization_id=org_id, location_id=loc.location_id,
                request_type='Seedling Supply', status=status,
                contact_name='Synthetic', contact_email='syn@example.test')
    db.session.add(r)
    db.session.commit()
    return r.request_id


def run(app, s):
    org_id = db.session.query(Organization.organization_id).filter_by(
        organization_name='Synthetic Peoples Organization').scalar()
    lead1 = user('syn_lead_one', org_id, 'leader')
    lead2 = user('syn_lead_two', org_id, 'leader')
    member = user('syn_member', org_id, 'member')
    db.session.commit()

    cenro = app.test_client()
    base.as_cenro(cenro, s)
    officer = app.test_client()
    as_officer(officer, s)
    c_lead1 = app.test_client()
    base.login(c_lead1, lead1, 'syn_lead_one', 'normal_user', None)
    c_member = app.test_client()
    base.login(c_member, member, 'syn_member', 'normal_user', None)
    today = datetime.now(ZoneInfo('Asia/Manila')).date()

    # --- 1. the helper ---------------------------------------------------------
    before = mark(lead1, lead2, member)
    told = notify([lead1, lead1, lead2, member, None], 'helper test',
                  'Request Update', actor_id=lead2, exclude={member})
    db.session.commit()
    check('1 helper: set, actor and excluded dropped', told == {lead1}, told)
    check('1 helper: one notification, no duplicate',
          new_since(before, lead1) == ['helper test']
          and new_since(before, lead2) == [] and new_since(before, member) == [])
    check('1 active_leader_ids: the two leaders only',
          active_leader_ids(org_id) == {lead1, lead2})

    # --- 4. a leader's own request ---------------------------------------------
    before = mark(lead1, lead2)
    c_lead1.post('/requests', data={
        'request_type': 'Seedling Supply', 'municipality': 'Villasis',
        'barangay': 'Bacag', 'contact_name': 'Lead One',
        'contact_number': '09171234567', 'contact_email': 'l1@synthetic.test',
        'attachments': [(io.BytesIO(b'%PDF-1.4 synthetic'), 'plan.pdf')]},
        content_type='multipart/form-data')
    base.fresh()
    own = Request.query.filter_by(user_id=lead1).order_by(
        Request.request_id.desc()).first()
    check('4 a leader\'s request goes to the CENRO',
          own is not None and own.status == 'Submitted')
    check('4 the other leader is told',
          any('Sent by a leader straight to the CENRO' in m for m in new_since(before, lead2)))
    check('4 the leader who sent it gets no self-notice',
          not any('Sent by a leader' in m for m in new_since(before, lead1)))

    # --- 2. CENRO decisions reach the leaders ---------------------------------
    before = mark(lead1, lead2)
    cenro.post('/admin/requests/%d/review' % own.request_id,
               data={'status': 'Approved'})
    l1 = new_since(before, lead1)
    check('2 approved: requester (a leader) told once, as the requester',
          len(l1) == 1 and 'is now Approved' in l1[0], l1)
    check('2 approved: the other leader is told',
          any("request for Bacag, Villasis was approved by the CENRO" in m
              for m in new_since(before, lead2)), new_since(before, lead2))

    rej = request_row(member, org_id, 'Under Review')
    before = mark(lead1, lead2, member)
    cenro.post('/admin/requests/%d/review' % rej,
               data={'status': 'Rejected', 'review_note': 'Protected area.'})
    check('2 rejected: the member is told',
          any('is now Rejected' in m for m in new_since(before, member)))
    check('2 rejected: both leaders are told',
          all(any('was rejected by the CENRO' in m for m in new_since(before, u))
              for u in (lead1, lead2)))
    review = request_row(member, org_id, 'Submitted')
    before = mark(lead1, lead2)
    cenro.post('/admin/requests/%d/review' % review,
               data={'status': 'Under Review'})
    check('2 Under Review is not a leader milestone',
          new_since(before, lead1) == [] and new_since(before, lead2) == [])

    # --- 2/3. site visits: revisit, then approved ------------------------------
    site_id = make_temporary_site(s, 'Notify Test Site - Bacag')
    site = db.session.get(Site, site_id)
    req = site.source_request
    req.user_id = member
    req.organization_id = org_id
    db.session.commit()
    assign(cenro, s, site_id)
    new_url = '/sites/%d/visits/new' % site_id
    officer.post(new_url, data=visit_form(today), content_type='multipart/form-data')
    visit_id = latest_visit(site_id).visit_id

    before = mark(lead1, lead2, member)
    cenro.post('/visits/%d/review' % visit_id, data={
        'status': 'Revisit requested', 'review_note': 'Secret CENRO reason.'})
    m = new_since(before, member)
    check('3 requester told of the revisit, exact wording', m == [REVISIT_TEXT], m)
    check('3 the CENRO reason is not sent to the requester',
          not any('Secret CENRO reason' in x for x in m))
    check('2 revisit: both leaders told, without the reason',
          all(any('needs another field visit' in x
                  and 'Secret' not in x for x in new_since(before, u))
              for u in (lead1, lead2)))

    officer.post(new_url, data=visit_form(today), content_type='multipart/form-data')
    second = latest_visit(site_id).visit_id
    before = mark(lead1, lead2, member)
    cenro.post('/visits/%d/review' % second, data={'status': 'Approved'})
    check('2 visit approved: requester told the request is Approved',
          any('Approved, after a field visit' in x for x in new_since(before, member)))
    check('2 visit approved: leaders told the site was approved',
          all(any('Site approved after a field visit' in x
                  for x in new_since(before, u)) for u in (lead1, lead2)))

    # not suitable
    bad_id = make_temporary_site(s, 'Notify Bad Site - Bacag')
    bad = db.session.get(Site, bad_id)
    bad.source_request.user_id = member
    bad.source_request.organization_id = org_id
    db.session.commit()
    assign(cenro, s, bad_id)
    officer.post('/sites/%d/visits/new' % bad_id,
                 data=visit_form(today, finding='Not suitable',
                                 unsuitable_reason='Rocky slope.'),
                 content_type='multipart/form-data')
    v = latest_visit(bad_id)
    before = mark(lead1, lead2, member)
    cenro.post('/visits/%d/review' % v.visit_id, data={
        'status': 'Approved', 'suggestion_note': 'Try the lower field.'})
    check('2 not suitable: requester told with the suggestion',
          any('not suitable' in x and 'lower field' in x
              for x in new_since(before, member)), new_since(before, member))
    check('2 not suitable: leaders told',
          all(any('not suitable for planting' in x for x in new_since(before, u))
              for u in (lead1, lead2)))

    # --- 5. leaving withdraws only the requests still with the org -----------
    pending = request_row(member, org_id, 'Pending Org Approval')
    returned = request_row(member, org_id, 'Returned')
    forwarded = request_row(member, org_id, 'Submitted')
    page = c_member.get('/account').get_data(as_text=True)
    check('5 leave confirmation names the count',
          'Your 2 pending requests will be withdrawn.' in page)
    before = mark(lead1, lead2, member)
    c_member.post('/org/leave')
    base.fresh()
    st = {r: db.session.get(Request, r).status for r in (pending, returned, forwarded)}
    check('5 Pending Org Approval and Returned are withdrawn (Cancelled)',
          st[pending] == 'Cancelled' and st[returned] == 'Cancelled', st)
    check('5 the forwarded request is unchanged', st[forwarded] == 'Submitted', st)
    logs = {a.entity_id for a in AuditLog.query.filter_by(action='withdraw_request')}
    check('5 each withdrawal is audit-logged',
          {pending, returned} <= logs and forwarded not in logs, logs)
    check('5 the member is told (once per request)',
          sum('was withdrawn because you left' in x
              for x in new_since(before, member)) == 2)
    check('5 both leaders are told',
          all(sum('so their request for' in x for x in new_since(before, u)) == 2
              for u in (lead1, lead2)))
    check('5 the member is no longer in the organization',
          db.session.get(User, member).organization_id is None)

    # --- 6. removed by a leader: the same withdrawal ----------------------
    member2 = user('syn_member_two', org_id, 'member')
    db.session.commit()
    p2 = request_row(member2, org_id, 'Pending Org Approval')
    f2 = request_row(member2, org_id, 'Submitted')
    page = c_lead1.get('/org/members').get_data(as_text=True)
    check('6 Remove confirmation names the count',
          'Their 1 pending request will be withdrawn.' in page)
    before = mark(lead1, lead2, member2)
    c_lead1.post('/org/%d/members/%d/remove' % (org_id, member2))
    base.fresh()
    check('6 removal withdraws the in-org request only',
          db.session.get(Request, p2).status == 'Cancelled'
          and db.session.get(Request, f2).status == 'Submitted')
    check('6 removal is audit-logged',
          AuditLog.query.filter_by(action='withdraw_request', entity_id=p2).count() == 1)
    check('6 the member is told why',
          any('withdrawn because you were removed' in x
              for x in new_since(before, member2)), new_since(before, member2))
    check('6 the other leader is told',
          any('syn_member_two was removed' in x for x in new_since(before, lead2)))
    check('6 the leader who removed them gets no self-notice',
          not any('was removed' in x for x in new_since(before, lead1)))

    # --- 7. Cancelled is handled everywhere -----------------------------
    mine = app.test_client()
    base.login(mine, member, 'syn_member', 'normal_user', None)
    check('7 someone who left can still read the withdrawn requests',
          f'/requests/{pending}"' in mine.get('/my-organization').get_data(as_text=True)
          and mine.get(f'/requests/{pending}').status_code == 200)
    base.join_seed_org(member)
    pend = mine.get('/requests?status=Pending').get_data(as_text=True)
    canc = mine.get('/requests?status=Cancelled').get_data(as_text=True)
    check('7 member: Cancelled is not under Pending',
          'status-pill status-cancelled' not in pend)
    check('7 member: a Cancelled filter shows them',
          'status-pill status-cancelled' in canc and 'status=Cancelled' in canc)
    adm = cenro.get('/admin/requests?status=Cancelled').get_data(as_text=True)
    check('7 CENRO: a "Cancelled (withdrawn)" filter',
          'Cancelled (withdrawn)' in adm)
    from app.routes.admin import EXPORT_REQUEST_STATUSES, FINISHED, NEEDS_ACTION
    check('7 CENRO: Cancelled is Finished, never Needs action',
          'Cancelled' in FINISHED and 'Cancelled' not in NEEDS_ACTION)
    from app.routes.dashboard import PENDING_REQUEST_STATUSES
    check('7 never counted as pending', 'Cancelled' not in PENDING_REQUEST_STATUSES)
    check('7 export can choose Cancelled', 'Cancelled' in EXPORT_REQUEST_STATUSES)
    cenro.post('/admin/requests/%d/review' % pending, data={'status': 'Approved'})
    check('7 the CENRO cannot set a status on a Cancelled request',
          db.session.get(Request, pending).status == 'Cancelled')
    from app.services.request_timeline import build_timeline
    t = build_timeline(db.session.get(Request, pending))
    labels = [x['label'] for x in t['steps']]
    check('7 timeline ends at "Withdrawn", nothing waiting',
          any(l.startswith('Withdrawn') for l in labels)
          and t['waiting_days'] is None, labels)


def main():
    app = create_app()
    app.config['TESTING'] = True
    app.config['MAIL_SERVER'] = ''
    app.config['WTF_CSRF_ENABLED'] = False
    photo_dir = os.path.join(base.TMPDIR, 'static')
    real_save = visits_routes.save_photo
    visits_routes.save_photo = (
        lambda f, _static, key, index: real_save(f, photo_dir, key, index))
    real_doc = dashboard_routes.save_request_file
    dashboard_routes.save_request_file = (
        lambda f, _static, key, index: real_doc(f, photo_dir, key, index))
    try:
        with app.app_context():
            db.create_all()
            run(app, base.seed())
    finally:
        visits_routes.save_photo = real_save
        dashboard_routes.save_request_file = real_doc
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
