"""My profile: everyone manages their own login. Username, language, password (needs the current one, signs out the
other browsers and the app), email (needs the password, changes only from the link sent to the new address). An agent
also edits name and town, never the phone the profit goes to. A platform admin acting as an owner can't change it."""
import html, os, re, sys
from datetime import datetime, timedelta
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import app as appmod
mails = []
appmod.send_mail = lambda to, subject, body: mails.append((to, subject, body)) or True
appmod.send_sms_async = lambda *a, **k: None
from app import app, db
import migrations
from models import Admin, Agent, Tenant
app.config.update(TESTING=True)
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='Kilimani Lodge', slug='kilimani', status='active', paid_until=now + timedelta(days=20)); db.session.add(t); db.session.flush()
    TID = t.id
    for name, role in (('owner', 'owner'), ('partner', 'viewer'), ('other', 'staff')):
        a = Admin(username=name, email=f'{name}@x.tz', tenant_id=TID, role=role, email_verified_at=now); a.set_password('password1'); db.session.add(a)
    boss = Admin(username='boss', email='boss@x.tz', role='owner', is_superadmin=True, email_verified_at=now); boss.set_password('password1'); db.session.add(boss)
    ag = Agent(name='Juma', code='juma', email='juma@x.tz', phone='255712000001', status='active'); db.session.add(ag); db.session.flush()
    j = Admin(username='juma', email='juma@x.tz', role='agent', agent_id=ag.id, email_verified_at=now); j.set_password('password1'); db.session.add(j)
    appmod.refresh_service_until(t)
    db.session.commit()


def signed_in(username, password='password1'):
    c = app.test_client(); r = c.get('/login')
    r = c.post('/login', data={'username': username, 'password': password, 'csrf_token': tok(r.text)})
    assert r.status_code == 302, (username, r.status_code)
    return c


def post(c, **data):
    data['csrf_token'] = tok(c.get('/profile').text)
    return c.post('/profile', data=data)


owner = signed_in('owner'); laptop = signed_in('owner')
p = html.unescape(owner.get('/profile').text)
assert 'My profile' in p and 'owner@x.tz' in p and 'Owner' in p and 'Kilimani Lodge' in p and 'href="/profile"' in p
# username: taken, bad, then saved; language too
r = post(owner, action='details', username='other', language='en'); assert r.status_code == 400 and 'That username is taken' in r.text
r = post(owner, action='details', username='a b', language='en'); assert r.status_code == 400 and 'letters, numbers' in html.unescape(r.text)
r = post(owner, action='details', username='mama.salma', language='sw'); assert r.status_code == 302
with app.app_context():
    me = Admin.query.filter_by(email='owner@x.tz').one(); assert me.username == 'mama.salma' and me.language == 'sw'; OID = me.id
owner.post('/language', data={'csrf_token': tok(owner.get('/profile').text), 'lang': 'en'})
# the app: get a token with the old password
r = app.test_client().post('/api/m/login', json={'username': 'mama.salma', 'password': 'password1'}); assert r.status_code == 200
old_token = r.json['token']
H = lambda t: {'Authorization': f'Bearer {t}'}
assert app.test_client().get('/api/m/profile', headers=H(old_token)).json['profile']['username'] == 'mama.salma'
# password: wrong current, too short, mismatch, then changed
r = post(owner, action='password', current='nope', new='newpass123', confirm='newpass123'); assert 'current password is not right' in r.text
r = post(owner, action='password', current='password1', new='short', confirm='short'); assert 'at least 8' in r.text
r = post(owner, action='password', current='password1', new='newpass123', confirm='other1234'); assert 'do not match' in r.text
mails.clear()
r = post(owner, action='password', current='password1', new='newpass123', confirm='newpass123'); assert r.status_code == 302
assert any('password was changed' in s for _, s, _ in mails)
assert owner.get('/dashboard').status_code == 200                        # this browser stays in
r = laptop.get('/dashboard'); assert r.status_code == 302 and '/login' in r.headers['Location']      # the other one is out
assert laptop.get('/dashboard').status_code == 302
assert app.test_client().get('/api/m/profile', headers=H(old_token)).status_code == 401              # and the app
signed_in('mama.salma', 'newpass123')
# the app changes the password and gets a new token
r = app.test_client().post('/api/m/login', json={'username': 'mama.salma', 'password': 'newpass123'}); t1 = r.json['token']
c = app.test_client()
assert c.post('/api/m/profile/password', json={'current': 'bad', 'new': 'x' * 9}, headers=H(t1)).status_code == 400
r = c.post('/api/m/profile/password', json={'current': 'newpass123', 'new': 'third-pass-1'}, headers=H(t1)); assert r.status_code == 200, r.text
assert c.get('/api/m/profile', headers=H(t1)).status_code == 401 and c.get('/api/m/profile', headers=H(r.json['token'])).status_code == 200
t2 = r.json['token']
r = c.post('/api/m/profile', json={'username': 'partner'}, headers=H(t2)); assert r.status_code == 400
r = c.post('/api/m/profile', json={'username': 'mama', 'language': 'sw'}, headers=H(t2)); assert r.status_code == 200 and r.json['profile']['username'] == 'mama'
# email: needs the password, not taken, then the link (old address told), only once
assert c.post('/api/m/profile/email', json={'email': 'partner@x.tz', 'password': 'third-pass-1'}, headers=H(t2)).status_code == 400
assert c.post('/api/m/profile/email', json={'email': 'new@x.tz', 'password': 'bad'}, headers=H(t2)).status_code == 400
mails.clear()
r = c.post('/api/m/profile/email', json={'email': 'New@X.tz', 'password': 'third-pass-1'}, headers=H(t2)); assert r.status_code == 200, r.text
assert [to for to, _, _ in mails] == ['new@x.tz', 'owner@x.tz']
link = re.search(r'(/profile/email/\S+)', mails[0][2]).group(1)
with app.app_context(): assert db.session.get(Admin, OID).email == 'owner@x.tz'           # not yet
r = app.test_client().get(link); assert r.status_code == 302
with app.app_context(): assert db.session.get(Admin, OID).email == 'new@x.tz'
r = app.test_client().get(link); assert r.status_code == 302                              # used: nothing happens
assert app.test_client().get('/profile/email/garbage').status_code == 404
signed_in('new@x.tz', 'third-pass-1')
# a partner (view only) manages their own login too
partner = signed_in('partner')
assert 'Partner (view only)' in html.unescape(partner.get('/profile').text)
assert post(partner, action='password', current='password1', new='partner-new1', confirm='partner-new1').status_code == 302
# an agent: name and town, never the profit phone; their notices follow the new email
agent = signed_in('juma')
p = html.unescape(agent.get('/profile').text); assert 'Profit phone' in p and '0712000001' in p.replace(' ', '') and 'name="phone"' not in p
r = post(agent, action='details', username='juma', name='Juma Ally', place='Arusha', language='en'); assert r.status_code == 302
r = post(agent, action='details', username='juma', name='J', place='', language='en'); assert r.status_code == 400
mails.clear(); post(agent, action='email', email='jally@x.tz', password='password1')
app.test_client().get(re.search(r'(/profile/email/\S+)', mails[0][2]).group(1))
with app.app_context():
    a = Agent.query.filter_by(code='juma').one(); assert (a.name, a.place, a.email, a.phone) == ('Juma Ally', 'Arusha', 'jally@x.tz', '255712000001')
# a platform admin acting as the owner can look, not change the owner's login
boss = signed_in('boss')
assert 'Platform admin' in html.unescape(boss.get('/profile').text)
with boss.session_transaction() as s: s['impersonator_id'] = 999; s['_user_id'] = str(OID)
r = post(boss, action='details', username='hijack', language='en'); assert r.status_code == 302
with app.app_context(): assert db.session.get(Admin, OID).username == 'mama'
# a business whose SafeNet plan ended can still change its password
with app.app_context():
    t = db.session.get(Tenant, TID); t.paid_until = now - timedelta(days=3); appmod.refresh_service_until(t); db.session.commit()
other = signed_in('other')
assert other.get('/vouchers').status_code == 302 and other.get('/profile').status_code == 200
print('PROFILE OK')
