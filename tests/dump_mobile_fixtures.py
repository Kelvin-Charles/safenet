"""Writes mobile/test/fixtures/api.json: what the server really answers, for the app's screen tests (not a test itself).
Run it after changing the app's API: SESSION_COOKIE_SECURE=0 python3 -W ignore tests/dump_mobile_fixtures.py"""
import json, os, sys
from datetime import datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
config.Config.PUBLIC_URL = 'https://safenet.example'
import app as appmod
appmod.send_sms_async = lambda *a, **k: None
appmod.sms_is_configured = lambda: True
appmod._ruijie_push_soon = lambda *a, **k: None
appmod.paylib.is_ready = lambda account: True
from app import app, db
import migrations
from models import (Admin, BillingPlan, Package, Payment, Plan, RadAcct, RadPostAuth, Site, SubscriptionPayment, Tenant, Voucher, VpnServer, Withdrawal)
from tenancy import tenant_sites
app.config.update(TESTING=True)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    plan = BillingPlan.query.filter_by(is_active=True).order_by(BillingPlan.price).first()
    t = Tenant(name='Kisongo WiFi', slug='kisongo', status='active', payment_mode='platform', phone='0712345678', support_phone='0712345678',
               paid_until=now + timedelta(days=3, hours=2), service_until=now + timedelta(days=6), billing_plan_id=plan.id)
    db.session.add(t); db.session.flush(); TID = t.id
    MAIN = tenant_sites(TID)[0]; MAIN.name = 'Kisongo'; MAIN.location = 'Arusha'
    market = Site(tenant_id=TID, name='Soko Kuu'); db.session.add(market); db.session.flush()
    MAIN.ruijie_sn = None; MAIN.wifi_ssid = 'Kisongo WiFi'; MAIN.portal_token = MAIN.portal_token or 'tok12345'
    a = Admin(username='kelvin', email='o@x.tz', tenant_id=TID, role='owner', email_verified_at=now); a.set_password('password1'); db.session.add(a)
    db.session.add(Plan(tenant_id=TID, name='Home 5M', group_name='k-home', download_speed='5M', upload_speed='2M'))
    db.session.add(VpnServer(id=1, public_key='m3XK0yVtE7Qf0aGm1FfK2S5pE0m0b8hJp2c4YxQ2hWw=', listen_port=51820))
    for name, price, minutes in (('Saa 1', 500, 60), ('Siku 1', 1000, 1440), ('Wiki 1', 5000, 10080), ('Mwezi 1', 18000, 43200)):
        db.session.add(Package(tenant_id=TID, name=name, price=Decimal(price), validity_minutes=minutes, max_devices=1, is_active=True))
    for i in range(24):
        at = now - timedelta(hours=1 + i * 7)
        price = (500, 1000, 1000, 5000)[i % 4]
        v = Voucher(tenant_id=TID, code=f'1082{5881 + i * 37}', site_id=MAIN.id if i % 3 else market.id, validity_minutes=1440, status='active', batch='online-payments',
                    first_used_at=at, expires_at=at + timedelta(days=1))
        db.session.add(v); db.session.flush()
        db.session.add(Payment(tenant_id=TID, site_id=v.site_id, reference=f'R{i}', package_name=('Saa 1', 'Siku 1', 'Siku 1', 'Wiki 1')[i % 4], validity_minutes=1440,
                               phone=f'2557120004{i:02d}', amount=Decimal(price), net_amount=Decimal(price) * Decimal('0.97'), currency='TZS', provider='snippe',
                               provider_account='platform', status='paid', paid_at=at, created_at=at, voucher_id=v.id))
        db.session.add(RadAcct(acctsessionid=f's{i}', acctuniqueid=f'u{i}', username=v.code, nasipaddress='10.77.0.2', acctstarttime=at,
                               acctstoptime=None if i < 4 else at + timedelta(hours=2), acctupdatetime=at + timedelta(minutes=50), acctinputoctets=21 * 10**6 * (i + 1),
                               acctoutputoctets=310 * 10**6 * (i + 1), callingstationid=f'06-5A-00-00-00-{i:02X}', calledstationid='', framedipaddress=f'10.5.50.{i + 10}',
                               realm='', nasportid='', nasporttype='', connectinfo_start='', connectinfo_stop='', acctterminatecause='' if i < 4 else 'Session-Timeout',
                               servicetype='', framedprotocol=''))
        db.session.add(RadPostAuth(username=v.code, pass_field='', reply='Access-Accept' if i % 5 else 'Access-Reject', authdate=at))
    db.session.add(SubscriptionPayment(tenant_id=TID, reference='SUB1', billing_plan_id=plan.id, plan_name=plan.name, months=1, amount=plan.price, currency='TZS', status='paid',
                                       phone='255712345678', method='mobile', created_at=now - timedelta(days=27), period_start=now - timedelta(days=27), period_end=now + timedelta(days=3)))
    db.session.commit(); MAIN_ID = MAIN.id

c = app.test_client()
out = {}
H = {'Authorization': f"Bearer {c.post('/api/m/login', json={'username': 'kelvin', 'password': 'password1'}).get_json()['token']}", 'X-UTC-Offset': '180'}


def keep(path, method='GET', body=None, name=None):
    r = c.open(path, method=method, json=body, headers={**H, 'Accept-Language': LANG})
    assert r.status_code == 200, (path, r.status_code, r.text[:500])
    out[f'{LANG} {name or method + " " + path}'] = r.get_json()
    return r.get_json()


LANG = 'en'
for x in ({'username': 'juma.home', 'password': 'siri1234', 'cap_gb': 50, 'notes': 'Nyumba 14', 'expires': (now + timedelta(days=20)).isoformat() + 'Z'}, {'username': 'ofisi', 'password': 'ofisi999', 'active': False}):
    keep('/api/m/accounts', 'POST', {**x, 'plan_id': 1})
keep('/api/m/routers', 'POST', {'name': 'Ruta kuu', 'vendor': 'mikrotik', 'site_id': MAIN_ID})
keep('/api/m/gateways', 'POST', {'name': 'Duka', 'site_id': MAIN_ID})
keep('/api/m/radius-clients', 'POST', {'ip': '41.59.1.2', 'name': 'ofisi-ap', 'secret': 'abcdefgh12', 'vendor': 'standard'})
keep(f'/api/m/sites/{MAIN_ID}/equipment/hotspot', 'POST', {'action': 'enable'})
client = keep('/api/m/equipment')['clients'][0]['id']
for LANG in ('en', 'sw'):
    with app.app_context():
        Admin.query.first().language = LANG; db.session.commit()
    for p in ('me', 'dashboard', 'billing', 'withdraw', 'accounts', 'accounts/1', 'sessions', 'login-log', 'outage', 'portal', 'settings', 'settings/payments', 'equipment', 'sites',
              'routers/1/setup', f'radius-clients/{client}', 'guides', 'privacy', 'earnings', 'payments'):
        keep('/api/m/' + p, name='GET /api/m/' + p.replace(str(client), 'N') if 'clients' in p else None)
    for k in ('omada', 'reyee', 'unifi', 'wifidog', 'hotspot'):
        keep(f'/api/m/sites/{MAIN_ID}/equipment/{k}')
    for g in out[f'{LANG} GET /api/m/guides']['items']:
        keep('/api/m/guides/' + g['slug'])
    at = lambda h: (now + timedelta(hours=3 - h)).strftime('%Y-%m-%dT%H:%M')
    keep('/api/m/outage', 'POST', {'site_id': MAIN_ID, 'starts_at': at(6), 'ends_at': at(3)})
os.makedirs('mobile/test/fixtures', exist_ok=True)
json.dump(out, open('mobile/test/fixtures/api.json', 'w'), ensure_ascii=False, indent=0, sort_keys=True)
print(len(out), 'answers,', os.path.getsize('mobile/test/fixtures/api.json') // 1024, 'KB')
