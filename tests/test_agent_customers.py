"""Agents look after their own customers like the platform looks after all businesses, with fewer powers: a list
with search and filters, a page per customer, a reminder to pay, more free days once. Never another agent's
customers, the customer's account, or its money."""
import html, os, re, sys
from datetime import datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import app as appmod
mails = []
appmod.send_mail = lambda to, subject, body: mails.append((to, subject, body)) or True
appmod.send_sms_async = lambda *a, **k: None
from app import app, db
import migrations
from models import Admin, Agent, Tenant, Payment, SubscriptionPayment, Notification, BillingPlan
app.config.update(TESTING=True)
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    plan = BillingPlan.query.first()
    boss = Admin(username='boss', email='boss@x.tz', role='owner', is_superadmin=True, email_verified_at=now); boss.set_password('password1'); db.session.add(boss)
    agents_ = []
    for i, name in enumerate(('Juma', 'Neema')):
        a = Agent(name=name, code=name.lower(), email=f'{name}@x.tz', phone=f'25571200000{i}', status='active'); db.session.add(a); db.session.flush()
        login = Admin(username=name.lower(), email=f'{name}@x.tz', role='agent', agent_id=a.id, email_verified_at=now); login.set_password('password1')
        db.session.add(login); agents_.append(a.id)
    J, N = agents_
    def shop(name, agent, **kw):
        t = Tenant(name=name, slug=name.lower().replace(' ', '-'), agent_id=agent, phone='0712 345 678', billing_plan_id=plan.id, **kw)
        db.session.add(t); db.session.flush()
        o = Admin(username=name.lower().replace(' ', ''), email=f'{t.slug}@x.tz', tenant_id=t.id, role='owner', email_verified_at=now)
        o.set_password('password1'); db.session.add(o)
        appmod.refresh_service_until(t)
        return t.id
    TRIAL = shop('Mama Salma Cafe', J, status='trial', trial_ends_at=now + timedelta(days=2))
    PAID = shop('Kilimani Lodge', J, status='active', paid_until=now + timedelta(days=20))
    OTHER = shop('Neema Shop', N, status='trial', trial_ends_at=now + timedelta(days=9))
    db.session.add(SubscriptionPayment(tenant_id=PAID, plan_name='Starter', months=1, amount=Decimal(20000), agent_id=J, agent_amount=Decimal(5000),
                                       reference='SBX1', status='paid', paid_at=now))
    db.session.add(Payment(tenant_id=PAID, reference='SNG1', package_name='Day', validity_minutes=1440, phone='255700000009', amount=Decimal(98765),
                           net_amount=Decimal(98765), fee_amount=0, currency='TZS', status='paid', paid_at=now, provider='snippe'))
    db.session.commit()

c = app.test_client(); r = c.get('/login'); c.post('/login', data={'username': 'juma', 'password': 'password1', 'csrf_token': tok(r.text)})
page = lambda url: html.unescape(c.get(url).text)
# the list: theirs only, with filters and search
p = page('/agent')
assert 'Mama Salma Cafe' in p and 'Kilimani Lodge' in p and 'Neema Shop' not in p
assert 'Mama Salma Cafe' in page('/agent?show=trial') and 'Kilimani Lodge' not in page('/agent?show=trial')
assert 'Kilimani Lodge' in page('/agent?show=paying') and 'Mama Salma' not in page('/agent?show=paying')
assert 'Kilimani Lodge' in page('/agent?q=kilim') and 'Mama Salma' not in page('/agent?q=kilim')
assert 'No customers match' in page('/agent?q=zzz')
assert 'last sale' in p and 'no sales yet' in p
# a customer's page: plan, profit, activity, never the business's money
p = page(f'/agent/customers/{PAID}')
assert 'Kilimani Lodge' in p and '5,000' in p and 'Guest sales this month' in p and '98,765' not in p, p[:300]
assert c.get(f'/agent/customers/{OTHER}').status_code == 404               # another agent's customer
for url in (f'/platform/tenants', '/dashboard', '/vouchers', '/earnings'):
    assert c.get(url).status_code in (302, 404), url
assert c.post(f'/impersonate/{PAID}', data={'csrf_token': tok(page('/agent'))}).status_code in (302, 404)
with app.app_context():
    assert Admin.query.filter_by(username='juma').one().tenant_id is None
# remind to pay: email and app alert, once a day
form = lambda tid: tok(page(f'/agent/customers/{tid}'))
r = html.unescape(c.post(f'/agent/customers/{TRIAL}/remind', data={'csrf_token': form(TRIAL)}, follow_redirects=True).text)
assert 'We reminded Mama Salma Cafe' in r
assert mails[-1][0] == 'mama-salma-cafe@x.tz' and '/billing' in mails[-1][2] and '0712000000' in mails[-1][2], mails[-1]
with app.app_context():
    assert Notification.query.filter_by(tenant_id=TRIAL, kind='billing').count() == 1
r = html.unescape(c.post(f'/agent/customers/{TRIAL}/remind', data={'csrf_token': form(TRIAL)}, follow_redirects=True).text)
assert 'reminded today already' in r and len([m for m in mails if m[0] == 'mama-salma-cafe@x.tz']) == 1
assert c.post(f'/agent/customers/{OTHER}/remind', data={'csrf_token': form(TRIAL)}).status_code == 404
# more free days: once, and never to a paying customer
assert 'Give 7 more free days' in page(f'/agent/customers/{TRIAL}') and 'Give 7 more free days' not in page(f'/agent/customers/{PAID}')
r = html.unescape(c.post(f'/agent/customers/{TRIAL}/extend', data={'csrf_token': form(TRIAL)}, follow_redirects=True).text)
assert '7 more free days' in r
with app.app_context():
    t = db.session.get(Tenant, TRIAL)
    assert 8.9 < (t.trial_ends_at - now).total_seconds() / 86400 < 9.1 and t.service_until >= t.trial_ends_at
    assert Notification.query.filter_by(kind='platform').count() >= 1          # the platform admin hears about it
r = html.unescape(c.post(f'/agent/customers/{TRIAL}/extend', data={'csrf_token': form(TRIAL)}, follow_redirects=True).text)
assert 'only before the first payment' in r
with app.app_context():
    assert 8.9 < (db.session.get(Tenant, TRIAL).trial_ends_at - now).total_seconds() / 86400 < 9.1
c.post(f'/agent/customers/{PAID}/extend', data={'csrf_token': form(PAID)})
with app.app_context():
    t = db.session.get(Tenant, PAID); assert t.trial_ends_at is None and t.agent_trial_extended_at is None
# a customer whose trial ran out can still be given the days (it was never paid)
with app.app_context():
    t = db.session.get(Tenant, OTHER); t.agent_id = J; t.trial_ends_at = now - timedelta(days=10); appmod.refresh_service_until(t); db.session.commit()
assert 'Expired' in page(f'/agent/customers/{OTHER}') or 'Payment due' in page(f'/agent/customers/{OTHER}')
c.post(f'/agent/customers/{OTHER}/extend', data={'csrf_token': form(OTHER)})
with app.app_context():
    t = db.session.get(Tenant, OTHER); assert appmod.billing_state(t)['state'] == 'trial' and t.trial_ends_at > now + timedelta(days=6)
print('ok')
