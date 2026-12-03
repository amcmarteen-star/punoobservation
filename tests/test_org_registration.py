"""
Registering an organization, and claiming a recorded one.

Runs the real Flask routes against a throwaway SQLite database (the
synthetic seed of test_publish_boundary.py).

WHAT IS UNDER TEST

    1  register: the application is Pending, the CENRO comes from the
       municipality, no organization exists yet, the CENRO is told; bad
       forms save nothing; a member or staff account cannot apply; one
       open application per person; no joining while one is open
    2  similar names: the same name with a leader is refused; a recorded
       name must be claimed; a similar name needs an answer; simulated
       organizations are never offered
    3  who may review: not another CENRO, the province, a superadmin, a
       field officer, nor the applicant
    4  approve a new one: organization, first leader, invite link
    5  approve a claim: the applicant leads THAT organization; the review
       page names it and the reason; a second claim cannot be approved
    6  return (note needed), edit, send again
    7  reject (note needed), apply again; withdraw
    8  documents: the applicant and the covering CENRO only; the static
       path is closed
    9  every step is in the audit log
   10  signing up sends the application too: checked as a whole, hidden
       from the CENRO until the email is verified, Word files downloaded

RUN

    python tests/test_org_registration.py

Exit code 0 when every check passes, 1 otherwise.
"""

import io
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_publish_boundary as base                    # noqa: E402
from app import create_app                               # noqa: E402
from app.extensions import db                            # noqa: E402
from app.models import (                                 # noqa: E402
    AuditLog, Location, Notification, Organization, OrganizationRegistration as Reg,
    OrganizationRegistrationDocument as Doc, User,
)
from app.routes.auth import make_verify_token             # noqa: E402
from app.services.org_registration import match_reason  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(bool(ok))
    print(('PASS  ' if ok else 'FAIL  ') + name
          + (f'  [{detail}]' if detail and not ok else ''))


def person(name, role='normal_user', cenro=None, org=None, org_role=None):
    u = User(username=name, email_address=f'{name}@synthetic.test', role=role,
             cenro=cenro, is_active=True, email_verified=True,
             must_change_password=False, organization_id=org,
             org_role=org_role, org_status='active' if org else None)
    u.set_password('synthetic-password-1')
    db.session.add(u)
    db.session.commit()
    return u.user_id


def organization(name, cenro='Urdaneta City', simulated=False):
    o = Organization(organization_name=name, organization_type='POs',
                     cenro=cenro, is_simulated=simulated)
    db.session.add(o)
    db.session.commit()
    return o.organization_id


def client(app, uid):
    u = db.session.get(User, uid)
    c = app.test_client()
    base.login(c, u.user_id, u.username, u.role, u.cenro)
    return c


def form(name, files=(('proof.pdf', b'%PDF-1.4\n%test\n'),), **changes):
    data = {'organization_name': name, 'organization_type': 'Association',
            'municipality': 'Villasis', 'contact_name': 'Syn Contact',
            'contact_number': '0917 123 4567', 'contact_email': '',
            'proof_other': 'SEC registration', 'claim': ''}
    data.update(changes)
    data['proof'] = [(io.BytesIO(body), fname) for fname, body in files]
    return data


def send(c, data, url='/org/register'):
    return c.post(url, data=data, content_type='multipart/form-data')


def latest(uid):
    base.fresh()
    return (Reg.query.filter_by(applicant_id=uid)
            .order_by(Reg.registration_id.desc()).first())


def user(uid):
    base.fresh()
    return db.session.get(User, uid)


def decide(c, rid, action, note=''):
    return c.post(f'/org/registrations/{rid}/review',
                  data={'action': action, 'note': note})


def told(uid, text):
    base.fresh()
    return [n for n in Notification.query.filter_by(user_id=uid).all()
            if text in n.message]


def run(app):
    cenro = person('syn_rg_cenro', 'admin', 'Urdaneta City')
    other = person('syn_rg_other', 'admin', 'Dagupan')
    penro = person('syn_rg_penro', 'admin')
    root = person('syn_rg_root', 'superadmin')
    officer = person('syn_rg_officer', 'field_officer', 'Urdaneta City')
    led = organization('Synthetic Led Planters Association, Inc.')
    twin = organization('Synthetic Led Planters Association,Inc.')
    idle = organization('Kalikasan Workers Association,Inc.')
    far = organization('Baybayin Cooperative', cenro='Dagupan')
    organization('Larawan Growers (Synthetic)', simulated=True)
    leader = person('syn_rg_leader', org=led, org_role='leader')
    a, b, c_, d = (person(f'syn_rg_{x}') for x in 'abcd')
    ca, cb, cc, cd = (client(app, x) for x in (a, b, c_, d))
    admin = client(app, cenro)

    # ---- 1
    check('1 the form opens', ca.get('/org/register').status_code == 200)
    bad = [form('New Hope Group', municipality='Manila'),
           form('New Hope Group', contact_number='123'),
           form('New Hope Group', proof_other=''),
           form('New Hope Group', files=()),
           form('New Hope Group', files=(('x.exe', b'MZ'),)),
           form('New Hope Group', files=(('x.pdf', b'MZ not a pdf'),)),
           form('   ')]
    for data in bad:
        send(ca, data)
    check('1 bad forms save nothing', Reg.query.count() == 0)
    page = send(ca, form('New Hope Group', contact_number='123',
                         municipality='Manila')).get_data(as_text=True)
    check('1 each problem is shown at its own field',
          'id="contact_number-error"' in page and 'id="municipality-error"' in page
          and page.count('aria-invalid="true"') == 3      # and the proof, sent again
          and 'id="contact_name-error"' not in page
          and 'Choose your files again' in page)

    before = Organization.query.count()
    send(ca, form('New Hope Group', proof_other='Barangay certificate',
                  cenro='Dagupan'))
    ra = latest(a)
    rid = ra.registration_id
    check('1 saved as Pending, CENRO from the municipality',
          ra.status == 'Pending' and ra.cenro == 'Urdaneta City')
    check('1 the proof keeps its text', ra.proof_other == 'Barangay certificate')
    check('1 no organization and no membership yet',
          Organization.query.count() == before
          and user(a).organization_id is None)
    note = told(cenro, 'applied to register New Hope Group')
    check('1 the covering CENRO is told, with a link; others are not',
          len(note) == 1 and note[0].registration_id == rid
          and not told(other, 'New Hope') and not told(penro, 'New Hope'))
    page = ca.get(f'/org/registrations/{rid}').get_data(as_text=True)
    check('1 the applicant sees the status and the proof',
          'Pending CENRO verification' in page
          and 'Barangay certificate' in page)
    send(ca, form('Second Try Group'))
    check('1 one open application per person',
          Reg.query.filter_by(applicant_id=a).count() == 1)
    send(client(app, leader), form('Leader Try Group'))
    check('1 someone in an organization cannot apply', latest(leader) is None)
    check('1 staff cannot apply',
          send(admin, form('Staff Try Group')).status_code == 403)
    org = db.session.get(Organization, led)
    org.join_token = 'syn-rg-token'
    db.session.commit()
    ca.post('/join/syn-rg-token/request')
    check('1 no joining while an application is open',
          user(a).organization_id is None
          and 'open application' in ca.get('/join/syn-rg-token').get_data(as_text=True))
    page = ca.get('/requests', follow_redirects=True).get_data(as_text=True)
    check('1 the applicant still cannot request sites',
          'Your application' in page and 'New Hope Group' in page)

    # ---- 2
    check('2 punctuation and "Inc." do not make a new name',
          match_reason('Kalikasan Workers Assoc.', 'Kalikasan Workers Association,Inc.') == 'Same name')
    check('2 common words alone are not a match',
          match_reason('Barangay Council of Uno', 'Barangay Council of Dos') is None)
    r = send(cb, form('synthetic led planters association'))
    check('2 same name with a leader is refused, with the message',
          latest(b) is None and
          'Ask its leader for an invite link' in r.get_data(as_text=True))
    send(cb, form('Synthetic Led', claim=str(twin)))
    check('2 the leaderless twin of a led organization cannot be claimed',
          latest(b) is None)
    send(cb, form('Kalikasan Workers Association', claim='different'))
    check('2 a recorded name must be claimed, not copied', latest(b) is None)
    r = send(cb, form('Kalikasan Women'))
    check('2 a similar name needs an answer',
          latest(b) is None and
          'Is one of these your organization?' in r.get_data(as_text=True)
          and 'Say if it is yours' in r.get_data(as_text=True))
    send(cb, form('Baybayin Cooperative', claim=str(far)))
    check('2 a claim must be in the organization\'s own CENRO', latest(b) is None)
    js = cb.get('/org/register/check?name=Larawan+Growers').get_json()
    check('2 simulated organizations are never offered',
          js['matches'] == [] and not js['taken'])
    js = cb.get('/org/register/check?name=Kalikasan').get_json()
    check('2 the live check names the match and the reason',
          [m['id'] for m in js['matches']] == [idle]
          and 'Kalikasan' in js['matches'][0]['reason'])
    send(cb, form('Kalikasan Women', claim='different'))
    rb = latest(b)
    check('2 "different" is accepted for a similar name',
          rb is not None and rb.claimed_organization_id is None)
    page = admin.get(f'/org/registrations/{rb.registration_id}').get_data(as_text=True)
    check('2 the CENRO sees the warning',
          'The applicant says this one is different' in page
          and 'Kalikasan Workers Association,Inc.' in page)

    # ---- 3
    for name, uid in (('another CENRO', other), ('the province', penro),
                      ('a superadmin', root), ('a field officer', officer),
                      ('a stranger', d), ('the applicant', a)):
        r = decide(client(app, uid), rid, 'approve')
        check(f'3 {name} cannot approve',
              r.status_code in (302, 403) and latest(a).status == 'Pending')
    page = client(app, other).get('/org/organizations').get_data(as_text=True)
    check('3 another CENRO does not see it in its list', 'New Hope Group' not in page)
    page = admin.get('/org/organizations').get_data(as_text=True)
    check('3 the covering CENRO does',
          'Pending organizations' in page and 'New Hope Group' in page)

    # ---- 8 (while it is open)
    doc = Doc.query.filter_by(registration_id=rid).first()
    url, path = f'/org/registrations/documents/{doc.document_id}', doc.file_url
    r = ca.get(url)
    check('8 the applicant opens the proof', r.status_code == 200)
    r.close()
    r = admin.get(url)
    check('8 the covering CENRO opens the proof', r.status_code == 200)
    r.close()
    check('8 nobody else does', all(
        client(app, u).get(url).status_code == 403
        for u in (other, penro, root, officer, b)))
    check('8 the static path is closed',
          ca.get('/static/' + path).status_code == 404)

    # ---- 4
    decide(admin, rid, 'approve')
    ra, ua = latest(a), user(a)
    made = db.session.get(Organization, ra.organization_id)
    check('4 approved: a new organization in the CENRO, with a link',
          ra.status == 'Approved' and made.organization_name == 'New Hope Group'
          and made.cenro == 'Urdaneta City' and bool(made.join_token))
    check('4 the applicant is its active leader',
          (ua.organization_id, ua.org_role, ua.org_status)
          == (made.organization_id, 'leader', 'active'))
    check('4 the applicant is told', len(told(a, 'You are now the leader')) == 1)
    check('4 My Organization shows the invite link',
          '/join/' in ca.get('/org/members').get_data(as_text=True))
    decide(admin, rid, 'reject', 'too late')
    check('4 a decided application stays decided', latest(a).status == 'Approved')

    # ---- 5
    count = Organization.query.count()
    send(cc, form('Kalikasan Workers Association', claim=str(idle)))
    send(cd, form('Kalikasan Workers Assoc', claim=str(idle)))
    rc, rd = latest(c_).registration_id, latest(d).registration_id
    claim = 'Claims existing organization: Kalikasan Workers Association,Inc.'
    page = admin.get(f'/org/registrations/{rc}').get_data(as_text=True)
    check('5 the review page names the claim and the reason',
          claim in page and 'Same name' in page)
    check('5 and warns about the other claim', 'syn_rg_d' in page)
    check('5 the list says it too',
          claim in admin.get('/org/organizations').get_data(as_text=True))
    decide(admin, rc, 'approve')
    uc = user(c_)
    check('5 the applicant leads THAT organization; none was made',
          (uc.organization_id, uc.org_role, uc.org_status)
          == (idle, 'leader', 'active')
          and Organization.query.count() == count)
    decide(admin, rd, 'approve')
    check('5 the second claim cannot be approved',
          latest(d).status == 'Pending' and user(d).organization_id is None)

    # ---- 6
    decide(admin, rd, 'return')
    check('6 return needs a note', latest(d).status == 'Pending')
    ca2 = cd.get(f'/org/registrations/{rd}/edit')
    check('6 a pending application cannot be edited', ca2.status_code == 302)
    decide(admin, rd, 'return', 'Wrong organization')
    check('6 returned, and the applicant sees the note',
          latest(d).status == 'Returned' and told(d, 'Wrong organization')
          and 'Wrong organization' in cd.get(f'/org/registrations/{rd}/edit').get_data(as_text=True))
    check('6 nobody else can edit it',
          cb.get(f'/org/registrations/{rd}/edit').status_code == 403)
    decide(admin, rd, 'approve')
    check('6 a returned application cannot be approved',
          latest(d).status == 'Returned')
    send(cd, form('Bagong Punla Society',
                  files=(('more.png', b'\x89PNG'),)),
         f'/org/registrations/{rd}/edit')
    again = latest(d)
    check('6 sent again: changed, Pending, old file kept',
          again.registration_id == rd and again.status == 'Pending'
          and again.organization_name == 'Bagong Punla Society'
          and again.claimed_organization_id is None
          and again.resubmitted_at is not None and len(again.documents) == 2)
    check('6 the CENRO is told again', told(cenro, 'sent again'))

    # ---- 7
    decide(admin, rd, 'reject')
    check('7 reject needs a note', latest(d).status == 'Pending')
    decide(admin, rd, 'reject', 'No valid proof')
    check('7 rejected, with the reason, and no membership',
          latest(d).status == 'Rejected' and told(d, 'No valid proof')
          and user(d).organization_id is None)
    send(cd, form('Bagong Punla Society'))
    new = latest(d)
    check('7 may apply again as a new application',
          new.registration_id != rd and new.status == 'Pending')
    cb.post(f'/org/registrations/{new.registration_id}/withdraw')
    check('7 only the applicant can withdraw', latest(d).status == 'Pending')
    cd.post(f'/org/registrations/{new.registration_id}/withdraw')
    check('7 withdrawn', latest(d).status == 'Withdrawn')
    cd.post('/join/syn-rg-token/request')
    check('7 then joining works', user(d).organization_id == led)

    # ---- 10
    guest = app.test_client()
    place = Location.query.first().location_id

    def signup(name, org, **changes):
        data = form(org, **changes)
        data.update(username=name, email_address=f'{name}@synthetic.test',
                    password='Synthetic-pass-1',
                    confirmPassword='Synthetic-pass-1',
                    location_id=str(place), purpose='organization')
        return send(guest, data, '/register').get_data(as_text=True)

    word = (('papers.docx', b'PK\x03\x04test'),)
    page = signup('syn_new', 'Tanim Pag-asa Society', contact_number='123',
                  files=())
    db.session.rollback()
    check('10 a bad application makes no account, and marks its fields',
          User.query.filter_by(username='syn_new').first() is None
          and 'id="contact_number-error"' in page and 'id="proof-error"' in page
          and 'value="Tanim Pag-asa Society"' in page)
    big = (('big.pdf', b'%PDF' + b'0' * (10 * 1024 * 1024)),)
    for what, files in (('over 10 MB', big), ('a sixth file', word * 6)):
        signup('syn_new', 'Tanim Pag-asa Society', files=files)
        check(f'10 {what} is refused',
              User.query.filter_by(username='syn_new').first() is None)
    signup('syn_new', 'Synthetic Led Planters Association')
    check('10 a name with a leader is refused',
          User.query.filter_by(username='syn_new').first() is None)
    check('10 a guest gets the live name check',
          guest.get('/org/register/check?name=Synthetic+Led+Planters'
                    '+Association').get_json()['taken'] is True)

    signup('syn_new', 'Tanim Pag-asa Society', files=word)
    base.fresh()
    new = User.query.filter_by(username='syn_new').first()
    uid, reg = new.user_id, latest(new.user_id)
    new = user(uid)
    check('10 the account and its Pending application are saved together',
          reg.status == 'Pending' and reg.cenro == 'Urdaneta City'
          and new.full_name == reg.contact_name == 'Syn Contact'
          and new.contact_number == '09171234567'
          and reg.contact_email == 'syn_new@synthetic.test'
          and new.organization_id is None and not new.email_verified)
    in_list = lambda: 'Tanim Pag-asa Society' in admin.get(      # noqa: E731
        '/org/organizations').get_data(as_text=True)
    check('10 the CENRO does not see it before the email is verified',
          not in_list() and not told(cenro, 'Tanim Pag-asa'))
    with app.test_request_context():
        token = make_verify_token(user(uid))
    guest.get(f'/verify-email/{token}')
    guest.get(f'/verify-email/{token}')
    check('10 verified: in the list, and the CENRO is told once',
          in_list() and len(told(cenro, 'Tanim Pag-asa')) == 1)
    rid = latest(uid).registration_id
    page = admin.get(f'/org/registrations/{rid}').get_data(as_text=True)
    check('10 the review page shows one name for applicant and contact',
          'Syn Contact (syn_new)' in page and 'Contact name' not in page)
    doc = Doc.query.filter_by(registration_id=rid).first()
    r = admin.get(f'/org/registrations/documents/{doc.document_id}')
    check('10 a Word file is downloaded, not shown',
          r.status_code == 200 and 'wordprocessingml' in r.mimetype
          and r.headers['Content-Disposition'].startswith('attachment'))
    r.close()
    decide(admin, rid, 'approve')
    check('10 approved: the applicant leads it', user(uid).org_role == 'leader')

    # ---- 9
    actions = {x.action for x in AuditLog.query.filter_by(
        entity_type='organization_registration')}
    wanted = {'register_org', 'approve_org_registration',
              'return_org_registration', 'resubmit_org_registration',
              'reject_org_registration', 'withdraw_org_registration'}
    check('9 every step is in the audit log', wanted <= actions,
          str(wanted - actions))


def main():
    app = create_app()
    app.config['TESTING'] = True
    app.config['MAIL_SERVER'] = ''
    app.config['WTF_CSRF_ENABLED'] = False
    paths = []
    try:
        with app.app_context():
            db.create_all()
            base.seed()
            try:
                run(app)
            finally:
                db.session.rollback()
                paths = [os.path.join(app.static_folder, x.file_url)
                         for x in Doc.query.all()]
    finally:
        # only the files this test uploaded
        for path in paths:
            if os.path.isfile(path):
                os.remove(path)
        shutil.rmtree(base.TMPDIR, ignore_errors=True)
    failed = RESULTS.count(False)
    print(f'\n{len(RESULTS) - failed} passed, {failed} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
