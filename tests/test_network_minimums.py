"""Yas (Mixx) refuses payments under TZS 1,000 with every provider; the platform admin can change each network's minimum."""
import html, os, re, sys
from datetime import datetime
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40, CLICKPESA_CLIENT_ID='p', CLICKPESA_API_KEY='k', PAYMENT_NETWORKS='mixx,airtel',
                  SNIPPE_NETWORKS='mpesa,mixx,airtel,halopesa', SESSION_COOKIE_SECURE='0')
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import clickpesa
state = {'pushes': 0}
clickpesa.preview_ussd_push = lambda a, p, r, c=None: ['TIGO-PESA', 'AIRTEL-MONEY']
def push(a, p, r, c=None):
    state['pushes'] += 1; return {'id': 'TX%d' % state['pushes'], 'status': 'PROCESSING'}
clickpesa.initiate_ussd_push = push
from app import app, db, _hash_key, _apply_platform_settings
import migrations, payments
from models import Admin, Tenant, Package, Gateway, PlatformSetting
app.config.update(TESTING=True)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='A', slug='a', status='active'); db.session.add(t); db.session.flush()
    db.session.add_all([Package(tenant_id=t.id, name='1h', price=Decimal(500), validity_minutes=60),
                        Gateway(tenant_id=t.id, name='gw', key_prefix='sgw_a', key_hash=_hash_key('sgw_a'))])
    boss = Admin(username='boss', email='boss@x.tz', role='owner', is_superadmin=True, email_verified_at=now); boss.set_password('password1')
    owner = Admin(username='owner1', email='o@x.tz', tenant_id=t.id, role='owner', email_verified_at=now); owner.set_password('password1')
    db.session.add_all([boss, owner]); db.session.commit()
    cheap = Package.query.one().id
    db.session.add(PlatformSetting(key='payment_provider', value='clickpesa')); db.session.commit()

# built in: Yas 1,000 even when the .env lists no minimum, with either provider
mins = lambda provider: {n['id']: n['min_amount'] for n in payments.networks(payments.platform_account(provider, creds=object()))}
assert mins('snippe') == {'mpesa': 0, 'mixx': 1000, 'airtel': 0, 'halopesa': 0}, mins('snippe')
assert mins('clickpesa') == {'mixx': 1000, 'airtel': 0}

api = app.test_client(); H = {'X-SafeNet-Key': 'sgw_a'}
nets = lambda: {n['id']: n['min_amount'] for n in api.get('/api/portal/packages', headers=H).get_json()['networks']}
assert nets() == {'mixx': 1000, 'airtel': 0}
buy = lambda phone, net: api.post('/api/portal/purchase', headers=H, json={'package_id': cheap, 'phone': phone, 'network': net})
r = buy('0712345678', 'mixx'); assert r.status_code == 400 and 'start from TZS 1,000' in r.get_json()['error'] and state['pushes'] == 0
r = app.test_client().get('/portal?t=a&preview=1&view=buy'); assert 'data-min="1000"' in r.text

# only the platform admin can change it
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
def login(user):
    c = app.test_client(); r = c.get('/login')
    c.post('/login', data={'username': user, 'password': 'password1', 'csrf_token': tok(r.text)}); return c
o = login('owner1')
assert o.post('/platform/network-minimums', data={'csrf_token': tok(o.get('/settings').text), 'min_mixx': '0'}).status_code in (302, 403, 404)
with app.app_context(): assert PlatformSetting.query.filter(PlatformSetting.key.like('netmin:%')).count() == 0

b = login('boss')
page = b.get('/platform/billing').text
assert 'Minimum payment per network' in page and 'name="min_mixx"' in page and 'Built-in: TZS 1,000' in page
save = lambda **v: html.unescape(b.post('/platform/network-minimums', data={'csrf_token': tok(b.get('/platform/billing').text), **v},
                                        follow_redirects=True).text)
r = save(min_mixx='abc'); assert 'Mixx by Yas: enter a whole amount' in r
r = save(min_mixx='5000000'); assert 'Mixx by Yas: enter a whole amount' in r
with app.app_context(): assert PlatformSetting.query.filter(PlatformSetting.key.like('netmin:%')).count() == 0
r = save(min_mixx='1,500', min_airtel='200', min_mpesa='', min_halopesa=''); assert 'Minimum payments saved' in r
assert 'value="1500"' in r and 'value="200"' in r
assert nets() == {'mixx': 1500, 'airtel': 200}
r = buy('0712345678', 'mixx'); assert 'start from TZS 1,500' in r.get_json()['error']
r = save(min_mixx='0', min_airtel='', min_mpesa='', min_halopesa='')            # 0 = no minimum, empty = built-in again
assert nets() == {'mixx': 0, 'airtel': 0}
r = buy('0712345678', 'mixx'); assert r.status_code == 200 and state['pushes'] == 1, r.get_json()
r = save(min_mixx='', min_airtel='', min_mpesa='', min_halopesa='')
assert nets() == {'mixx': 1000, 'airtel': 0}
with app.app_context():
    assert PlatformSetting.query.filter(PlatformSetting.key.like('netmin:%')).count() == 0
    _apply_platform_settings(force=True)
# the app's shop list carries the minimum too
r = api.get('/api/portal/packages', headers=H).get_json(); assert r['networks'][0]['min_amount'] == 1000
print('NETWORK MINIMUMS OK')
