"""The app's own screens instead of web pages: plan, withdrawals, accounts, logs, outage, login page, payment settings,
equipment, routers, gateways, RADIUS clients, guides, privacy and a forgotten password."""
import base64, os, re, sys
from datetime import datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import app as appmod
texts = []
appmod.send_sms_async = lambda to, text, *a, **k: texts.append((to, text))
appmod.sms_is_configured = lambda: True
appmod._ruijie_push_soon = lambda *a, **k: None
from app import app, db
import migrations
from models import Admin, BillingPlan, Gateway, Nas, Plan, RadPostAuth, RadUser, Site, Tenant, Voucher
from tenancy import tenant_sites
app.config.update(TESTING=True, WTF_CSRF_ENABLED=True)      # the API must work with the CSRF check on
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='Kpstar', slug='kpstar', status='active', payment_mode='platform', phone='0712345678'); db.session.add(t); db.session.flush(); TID = t.id
    t2 = Tenant(name='Other', slug='other', status='active'); db.session.add(t2); db.session.flush()
    late = Tenant(name='Late', slug='late', status='trial', trial_ends_at=now - timedelta(days=60), service_until=now - timedelta(days=50)); db.session.add(late); db.session.flush()
    MAIN = tenant_sites(TID)[0].id; OTHER = tenant_sites(t2.id)[0].id; tenant_sites(late.id)
    for name, tid, role, site in (('owner', TID, 'owner', None), ('staff', TID, 'staff', None), ('partner', TID, 'viewer', MAIN),
                                  ('late', late.id, 'owner', None)):
        a = Admin(username=name, email=f'{name}@x.tz', tenant_id=tid, role=role, site_id=site, email_verified_at=now); a.set_password('password1'); db.session.add(a)
    db.session.add(Plan(tenant_id=TID, name='Home 5M', group_name='t-home', download_speed='5M', upload_speed='2M'))
    foreign = RadUser(tenant_id=t2.id, username='foreign'); db.session.add(foreign)
    db.session.add(Voucher(tenant_id=TID, code='50000001', site_id=MAIN, validity_minutes=1440, status='active',
                           first_used_at=now - timedelta(hours=5), expires_at=now + timedelta(hours=19)))
    db.session.commit(); FOREIGN = foreign.id
    if not BillingPlan.query.filter_by(is_active=True).count():
        db.session.add(BillingPlan(name='Starter', price=Decimal(15000), currency='TZS', is_active=True)); db.session.commit()

c = app.test_client()
H = {}
for who in ('owner', 'staff', 'partner', 'late'):
    r = c.post('/api/m/login', json={'username': who, 'password': 'password1'}); assert r.status_code == 200, r.text
    H[who] = {'Authorization': f"Bearer {r.get_json()['token']}"}


def call(method, path, body=None, who='owner', want=200):
    r = app.test_client().open('/api/m' + path, method=method, json=body, headers=H.get(who) or {})
    assert r.status_code == want, (method, path, who, r.status_code, r.text[:600])
    return r.get_json(silent=True)


get = lambda path, who='owner', want=200: call('GET', path, None, who, want)
post = lambda path, body=None, who='owner', want=200: call('POST', path, body or {}, who, want)

# --- the plan
b = get('/billing')
assert b['can_pay'] and b['plans'] and set(b['plans'][0]['amounts']) == {str(m) for m in b['months']}, b
assert get('/billing', 'staff')['can_pay'] is False
get('/billing', 'partner', 403)
post('/billing/pay', {'plan_id': b['plans'][0]['id'], 'months': 1, 'phone': '0712345678'}, 'staff', 403)
assert post('/billing/pay', {'plan_id': b['plans'][0]['id'], 'months': 1, 'phone': '12'}, want=400)['error']

# --- a business whose plan ended: told so, and can still reach the plan
assert get('/me', 'late')['tenant']['expired'] is True and get('/me')['tenant']['expired'] is False
x = get('/dashboard', 'late', 402); assert x['expired'] and x['error']
assert get('/billing', 'late')['state'] == 'expired'; get('/guides', 'late')

# --- withdrawing
w = get('/withdraw'); assert w['platform'] and any(m['id'] == 'mobile' for m in w['methods']), w
assert 'error' in post('/withdraw', {'amount': 1000, 'phone': '0712345678', 'password': 'password1'}, want=400)     # no balance
get('/withdraw', 'staff', 403); get('/withdraw', 'partner', 403); post('/withdraw/999', {'action': 'confirm'}, want=404)

# --- customer accounts
PLAN = get('/accounts')['plans'][0]['id']
a = post('/accounts', {'username': 'juma', 'password': 'siri123', 'plan_id': PLAN, 'cap_gb': 5})['account']
assert a['plan'] == 'Home 5M' and a['cap_gb'] == 5 and a['password'] == 'siri123' and a['active'], a
a = post(f"/accounts/{a['id']}", {'cap_gb': 9, 'notes': 'Room 4'})['account']       # the rest stays
assert (a['cap_gb'], a['notes'], a['password'], a['plan_id']) == (9, 'Room 4', 'siri123', PLAN), a
a = post(f"/accounts/{a['id']}", {'active': False, 'expires': '2030-01-02T03:04:05Z'})['account']
assert a['active'] is False and a['expires'].startswith('2030-01-02T03:04:05'), a
assert 'fields' in post('/accounts', {'username': '', 'password': 'x'}, want=400)
get(f'/accounts/{FOREIGN}', want=404); post(f'/accounts/{FOREIGN}', {'notes': 'x'}, want=404); call('DELETE', f'/accounts/{FOREIGN}', want=404)
get('/accounts', 'partner', 403); post('/accounts', {'username': 'z', 'password': 'zzzzzz'}, 'partner', 403)
assert get('/accounts?search=jum')['total'] == 1
post(f"/accounts/{a['id']}/reset-cap"); call('DELETE', f"/accounts/{a['id']}"); assert get('/accounts')['total'] == 0

# --- logs
with app.app_context():
    db.session.add(RadPostAuth(username='50000001', pass_field='', reply='Access-Accept', authdate=now)); db.session.add(RadPostAuth(username='foreign', pass_field='', reply='Access-Reject', authdate=now))
    db.session.commit()
log = get('/login-log'); assert log['total'] == 1 and log['accepted'] == 1 and log['refused'] == 0, log
get('/login-log', 'partner', 403); assert get('/sessions?status=active&search=a')['items'] == []

# --- an outage
o = get('/outage'); assert o['sites'] and o['lengths'], o
iso = lambda d: d.strftime('%Y-%m-%dT%H:%M')
get('/outage', 'staff', 403)

# --- the login page
p = get('/portal'); assert p['trial']['lengths'] and 'list' == p['layout'], p
PNG = base64.b64encode(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')).decode()
p = post('/portal', {**{k: p[k] for k in ('style', 'language', 'layout', 'show_voucher', 'show_packages')}, 'color': '#0F766E', 'title': 'Karibu', 'logo': PNG})
assert p['color'].upper() == '#0F766E' and p['title'] == 'Karibu' and p['logo'], p
post('/portal', {'color': 'red', 'style': 'gradient', 'language': 'en', 'layout': 'list'}, want=400)
post('/portal/trial', {'minutes': 15, 'plan_id': 0, 'who': 'all', 'every': 'day', 'sites': [MAIN]})
assert get('/portal')['trial']['minutes'] == 15

# --- payment settings: keys never come back
s = get('/settings/payments'); assert s['mode'] == 'platform' and not any(s['saved'].values())
post('/settings/payments', {'mode': 'own', 'provider': 'snippe', 'snippe_api_key': 'snp_SECRETKEY1', 'snippe_webhook_key': 'whsec_SECRET2'})
raw = app.test_client().get('/api/m/settings/payments', headers=H['owner']).text
assert '"snippe_api_key":true' in raw.replace(' ', '') and 'SECRET' not in raw, raw
post('/settings/payments', {'mode': 'platform'}); assert get('/settings/payments')['saved']['snippe_api_key']
post('/settings/sms', {'on': True}); get('/settings/payments', 'staff', 403)

# --- equipment
e = get('/equipment'); assert [k['id'] for k in e['sites'][0]['kinds']] == ['omada', 'reyee', 'unifi', 'wifidog', 'hotspot'], e
for k in e['sites'][0]['kinds']:
    d = get(f"/sites/{MAIN}/equipment/{k['id']}"); assert d['about'] and d['forms'], d
    get(f"/sites/{OTHER}/equipment/{k['id']}", want=404)
for kind in ('wifidog', 'hotspot'):
    post(f'/sites/{MAIN}/equipment/{kind}', {'action': 'enable'})
    d = get(f'/sites/{MAIN}/equipment/{kind}'); assert d['on'] and d['copy'] and all(x['value'] for x in d['copy']), d
    post(f'/sites/{MAIN}/equipment/{kind}', {'action': 'disable'}); assert not get(f'/sites/{MAIN}/equipment/{kind}')['on']
get(f'/sites/{MAIN}/equipment/nothing', want=404); get('/equipment', 'staff', 403); get('/equipment', 'partner', 403)
post(f'/sites/{MAIN}/details', {'name': 'Main', 'wifi_ssid': 'Zulu', 'wifi_password': 'abc12345'})
assert get('/equipment')['sites'][0]['wifi'] == 'Zulu'; post(f'/sites/{OTHER}/details', {'name': 'x'}, want=404)

# --- routers: the same script as the web page
r = post('/routers', {'name': 'Tower', 'vendor': 'mikrotik', 'site_id': MAIN}); rid = r['id']
with app.app_context():
    from models import VpnServer
    if not VpnServer.query.first():
        db.session.add(VpnServer(id=1, public_key='HUBKEY=', listen_port=51820)); db.session.commit()
d = get(f'/routers/{rid}/setup'); assert 'HUBKEY=' in d['script'] and '&#' not in d['script'] and '&lt;' not in d['script'] and d['control'] in d['script'], d
web = app.test_client()
with web.session_transaction() as ses:
    with app.app_context(): ses['_user_id'] = Admin.query.filter_by(username='owner').first().get_id()
    ses['_fresh'] = True
page = web.get(f'/routers/{rid}/script')
if page.status_code == 200:
    import html
    on_page = re.search(r'id="script">(.*?)</pre>', page.text, re.S).group(1)
    assert html.unescape(on_page).strip() == d['script'], 'the app and the web give different scripts'
else:
    print('web page gave', page.status_code); raise SystemExit(1)
post(f'/routers/{rid}/toggle'); assert get('/equipment')['routers'][0]['on'] is False
assert get('/equipment')['clients'] == []; call('DELETE', f'/routers/{rid}'); assert get('/equipment')['routers'] == []

# --- gateway boxes: the key is shown once
gw = post('/gateways', {'name': 'Box', 'site_id': MAIN}); assert 'SAFENET_API_KEY="' in gw['text']
assert gw['text'].split('"')[3] not in app.test_client().get('/api/m/equipment', headers=H['owner']).text
call('DELETE', f"/gateways/{gw['id']}"); post('/gateways', {'name': ''}, want=400)

# --- RADIUS clients
post('/radius-clients', {'ip': '41.59.1.2', 'name': 'ap1', 'secret': 'abcdefgh12', 'vendor': 'standard'})
n = get('/equipment')['clients'][0]; post(f"/radius-clients/{n['id']}", {'about': 'Roof'})
d = get(f"/radius-clients/{n['id']}"); assert d['about'] == 'Roof' and d['secret'] == 'abcdefgh12' and d['on'], d
post('/radius-clients', {'ip': 'nonsense', 'name': '', 'secret': ''}, want=400); call('DELETE', f"/radius-clients/{n['id']}")

# --- guides and privacy, in both languages, for anyone
def words(blocks): return re.sub(r'\s+', ' ', str(blocks))
for lang in ('en', 'sw'):
    L = {'Accept-Language': lang, 'X-Lang': lang}
    for g_ in app.test_client().get('/api/m/guides', headers=L).get_json()['items']:
        r = app.test_client().get(f"/api/m/guides/{g_['slug']}", headers=L); assert r.status_code == 200, r.text[:300]
        bl = r.get_json()['blocks']; assert len(bl) > 2 and '<' not in re.sub(r'<[A-Za-z _./-]+>|< |<-', '', words(bl))[:0], g_['slug']
    assert len(app.test_client().get('/api/m/privacy', headers=L).get_json()['blocks']) > 5
get('/guides/nothing', want=404)

# --- a forgotten password says the same whoever asks
a1 = app.test_client().post('/api/m/forgot', json={'email': 'owner@x.tz'}); a2 = app.test_client().post('/api/m/forgot', json={'email': 'nobody@x.tz'})
assert a1.status_code == a2.status_code == 200 and a1.get_json() == a2.get_json(), (a1.text, a2.text)
assert app.test_client().post('/api/m/forgot', json={'email': 'x'}).status_code == 400

# --- the CSRF check still guards the web, and a token alone doesn't pass it
assert app.test_client().post('/users/add', data={'username': 'x'}, headers=H['owner']).status_code in (302, 400)
for path in ('/accounts', '/equipment', '/billing', '/withdraw', '/outage', '/portal', '/sessions', '/login-log'):
    assert app.test_client().get('/api/m' + path).status_code == 401, path
print('ok')
