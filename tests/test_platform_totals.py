"""The platform's Tenants page adds up what every business holds with SafeNet (and what any owes it)."""
import html, os, re, sys
from datetime import datetime
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
from app import app, db
import migrations
from models import Admin, Tenant, Payment, Withdrawal, SmsCharge
app.config.update(TESTING=True)
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    ids = []
    for name in ('Alpha', 'Beta', 'Gamma'):
        t = Tenant(name=name, slug=name.lower(), status='active', currency='TZS'); db.session.add(t); db.session.flush(); ids.append(t.id)
    A, B, C = ids
    boss = Admin(username='boss', email='b@x.tz', is_superadmin=True, role='owner', email_verified_at=now); boss.set_password('password1'); db.session.add(boss)
    pay = lambda tid, ref, net, account='platform': Payment(tenant_id=tid, reference=ref, package_name='Day', validity_minutes=1440, phone='255700000001',
                                                         amount=net, fee_amount=Decimal(0), net_amount=net, currency='TZS', provider='snippe',
                                                         provider_account=account, status='paid', paid_at=now)
    db.session.add_all([pay(A, 'P1', Decimal(30000)), pay(B, 'P2', Decimal(12500)), pay(B, 'P3', Decimal(9999), 'tenant'),
                        Withdrawal(tenant_id=B, amount=Decimal(2500), status='paid', phone='255700000002'),
                        SmsCharge(tenant_id=C, phone='255700000003', kind='voucher', amount=Decimal(700), method='balance')])     # Gamma owes SafeNet for SMS
    db.session.commit()
c = app.test_client(); r = c.get('/login'); c.post('/login', data={'username': 'boss', 'password': 'password1', 'csrf_token': tok(r.text)})
page = html.unescape(c.get('/platform/tenants').text)
money = page[page.index('id="money-TZS"'):]
money = re.sub(r'\s+', ' ', money[:money.index('Net balance') + 40])
assert 'TZS 40,000' in money and 'All tenants hold in the platform · 2 with money · TZS 700 owed to SafeNet' in money, money   # 30,000 + 10,000
assert 'TZS 52,499' in money and "All tenants' sales" in money, money          # every paid sale, own accounts too
assert 'TZS 39,300' in money and 'Net balance' in money, money
print('ok')
