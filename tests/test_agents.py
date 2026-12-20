"""Agents: their own link and prices, profit on each subscription payment, what they can and cannot open, taking the
profit out (Snippe, by hand, lost answers), and SafeNet's own earnings without it."""
import html, os, re, sys
from datetime import datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40, PAYMENT_PROVIDER='snippe', SNIPPE_API_KEY='snp_platform', SNIPPE_WEBHOOK_KEY='whk',
                  SNIPPE_FEE_PERCENT='0', BILLING_GRACE_DAYS='3')
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import snippe, payments as paylib
pushed, sent, at_snippe, fail = [], [], {}, []
def create_payout(amount, ref, creds, name, narration=None, webhook_url=None, **target):
    if fail:
        e = fail.pop()
        if e == 'lost':                       # the money left, but the answer never came
            at_snippe['po-' + ref] = {'reference': 'po-' + ref, 'status': 'pending', 'fees': {'value': 1500}, 'metadata': {'order_reference': ref}}
            sent.append((amount, ref, target)); raise snippe.SnippeError('Snippe unreachable: timed out')
        raise snippe.SnippeError(e)
    sent.append((amount, ref, target))
    at_snippe['po-' + ref] = {'reference': 'po-' + ref, 'status': 'pending', 'fees': {'value': 1500}, 'metadata': {'order_reference': ref}}
    return at_snippe['po-' + ref]
snippe.create_payout = create_payout
snippe.get_payout = lambda sid, creds: at_snippe[sid]
snippe.list_payouts = lambda creds, since=None, pages=25: (list(at_snippe.values()), True)
snippe.payout_fee = lambda amount, creds: {'fee_amount': 1500}
snippe.verify_webhook = lambda raw, ts, sig, key: sig == 'good'
paylib.start = lambda account, amount, phone, ref, **k: pushed.append((amount, ref)) or {'provider_id': 'tx-' + ref, 'channel': None, 'provider_status': 'PENDING'}
paylib.check = lambda account, ref, pid=None: {'state': 'paid', 'amount': None}
import app as appmod
import agents
mails, texts = [], []
appmod.send_mail = lambda to, subject, body: mails.append((to, subject, body)) or True
appmod.send_sms_async = lambda phone, text, *a, **k: texts.append((phone, text))
from app import app, db
import migrations
from models import Admin, Agent, AgentPrice, AgentWithdrawal, BillingPlan, Payment, SubscriptionPayment, Tenant
app.config.update(TESTING=True)
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run(); migrations.run()
    BillingPlan.query.delete()
    db.session.add_all([BillingPlan(name='Starter', price=Decimal(15000), sort_order=1),
                        BillingPlan(name='Pro', price=Decimal(40000), price_yearly=Decimal(400000), sort_order=2)])
    boss = Admin(username='boss', email='boss@x.tz', role='owner', is_superadmin=True, email_verified_at=now); boss.set_password('password1')
    old = Tenant(name='Old Shop', slug='old', status='trial', trial_ends_at=now + timedelta(days=5)); db.session.add_all([boss, old]); db.session.flush()
    oo = Admin(username='oldowner', email='old@x.tz', tenant_id=old.id, role='owner', email_verified_at=now); oo.set_password('password1'); db.session.add(oo)
    db.session.commit()
    S, P = [p.id for p in BillingPlan.query.order_by(BillingPlan.sort_order)]; OLD = old.id

def login(u, pw='password1'):
    c = app.test_client(); r = c.get('/login')
    return c, c.post('/login', data={'username': u, 'password': pw, 'csrf_token': tok(r.text)}, follow_redirects=True)
def post(c, url, page=None, **d):
    d['csrf_token'] = tok(c.get(page or url).text)
    r = c.post(url, data=d, follow_redirects=True); r.t = html.unescape(r.text); return r
def open_account(mail, pw='password1'):
    token = re.search(r'/welcome/(\S+)', mail[2]).group(1)
    c = app.test_client(); r = c.get(f'/welcome/{token}'); assert r.status_code == 200 and 'Welcome to SafeNet' in r.text
    r = c.post(f'/welcome/{token}', data={'csrf_token': tok(r.text), 'password': pw, 'confirm': pw}, follow_redirects=True)
    assert 'Password saved' in r.text
    assert 'already chose your password' in app.test_client().get(f'/welcome/{token}', follow_redirects=True).text      # once only
def unpaid(c, plan, months=1, **d):
    r = c.post('/billing/pay', data={'csrf_token': tok(c.get('/billing').text), 'plan_id': plan, 'months': months, 'phone': '0754000111', **d})
    return r

# 1. applying; the admin approves; the agent chooses a password
pub = app.test_client()
assert 'Enter your name' in post(pub, '/agents/apply', name='', phone='1', email='x').t
assert 'already has a SafeNet account' in post(pub, '/agents/apply', name='X Y', phone='0712000001', email='old@x.tz', accept='1').t
assert 'We got your application' in post(pub, '/agents/apply', name='Juma\nAgent', phone='0712 000 001', email='juma@x.tz', place='Arusha', accept='1').t
assert 'already have an application' in post(pub, '/agents/apply', name='Juma', phone='0712000001', email='juma@x.tz', accept='1').t
assert any(m[0] == 'boss@x.tz' and 'Juma Agent' in m[1] for m in mails)
assert pub.get('/a/juma-agent').status_code == 302                    # not approved yet: no link
cb, _ = login('boss')
assert 'Juma Agent' in cb.get('/platform/agents').text
with app.app_context(): AID = Agent.query.one().id
post(cb, f'/platform/agents/{AID}', '/platform/agents', action='approve')
invite = next(m for m in reversed(mails) if m[0] == 'juma@x.tz')
assert 'username: juma-agent' in invite[2] and '/a/juma-agent' in invite[2]
open_account(invite)
ca, r = login('juma@x.tz')                                            # by email too
assert 'My customers' in r.text and 'Set your prices first' in r.text

assert 'value="https://' in r.text and 'data-copy="' in r.text and r.text.count('/a/juma-agent') >= 3 and 'Macro' not in r.text
page = cb.get(f'/platform/agents/{AID}').text; assert '/a/juma-agent"' in page and 'Macro' not in page

# 2. prices: never below SafeNet's, no extra zeros; the link shows them, the plain page doesn't
assert 'at least 15,000' in post(ca, '/agent/prices', **{f'price_{S}': '14000', f'price_{P}': ''}).t
assert 'too high' in post(ca, '/agent/prices', **{f'price_{S}': '2000000', f'price_{P}': ''}).t
assert 'whole amounts' in post(ca, '/agent/prices', **{f'price_{S}': 'abc', f'price_{P}': ''}).t
assert 'Prices saved' in post(ca, '/agent/prices', **{f'price_{S}': '20,000', f'price_{P}': '45000'}).t
with app.app_context():
    ag = db.session.get(Agent, AID); pr = agents.prices_for(BillingPlan.query.all(), ag)
    assert (pr[S].amount_for(1), pr[S].profit_for(1), pr[S].amount_for(3), pr[S].profit_for(3), pr[S].profit_for(12), pr[S].yearly) == (20000, 5000, 60000, 15000, 60000, None)
    assert (pr[P].amount_for(12), pr[P].profit_for(12), pr[P].yearly) == (460000, 60000, 460000)
    plan = db.session.get(BillingPlan, S); plan.price = Decimal(22000)     # SafeNet raises its price above the agent's
    assert agents.prices_for([plan], ag)[S].profit_for(1) == 0 and agents.prices_for([plan], ag)[S].monthly == 22000
    db.session.rollback()
page = app.test_client().get('/').text
assert '15,000' in page and '20,000' not in page and 'Your SafeNet agent' not in page
v = app.test_client(); page = v.get('/a/JUMA-AGENT').text
assert '20,000' in page and '>TZS 15,000' not in page and 'Juma Agent' in page and '0712000001' in page and 'signup?agent=juma-agent' in page
assert '20,000' in v.get('/').text                                    # and stays while they look around

# 3. signing up through the link, also with only the signup address (another browser)
u = app.test_client(); r = u.get('/signup?agent=juma-agent'); assert 'Juma Agent' in r.text
u.post('/signup?agent=juma-agent', data={'csrf_token': tok(r.text), 'business_name': 'Link Cafe', 'username': 'linkcafe', 'email': 'l@x.tz',
                                         'password': 'password1', 'confirm': 'password1', 'accept': 'y'})
with app.app_context():
    t = Tenant.query.filter_by(slug='link-cafe').one(); assert t.agent_id == AID; LINK = t.id
    Admin.query.filter_by(username='linkcafe').one().email_verified_at = now; db.session.commit()

# 4. the agent registers a customer: the owner chooses the password, the agent never sees it
assert 'already has a SafeNet account' in post(ca, '/agent/customers/new', business='Mama', phone='0754000222', email='old@x.tz', username='mama1').t
assert 'username is taken' in post(ca, '/agent/customers/new', business='Mama', phone='0754000222', email='m@x.tz', username='LinkCafe').t
r = post(ca, '/agent/customers/new', business='Mama Salma', phone='0754000222', email='m@x.tz', username='mamasalma')
assert 'is registered' in r.t and 'Has not opened the account yet' in r.t and 'welcome/' not in r.t
invite = next(m for m in reversed(mails) if m[0] == 'm@x.tz')
with app.app_context(): MAMA = Tenant.query.filter_by(name='Mama Salma').one().id
assert 'sent the link again' in post(ca, f'/agent/customers/{MAMA}/link', '/agent').t
assert ca.post(f'/agent/customers/{OLD}/link', data={'csrf_token': tok(ca.get('/agent').text)}).status_code == 404      # not theirs
open_account(invite)

# 5. an agent opens no business page and no platform page; public pages treat them as a visitor
for url in ('/billing', '/vouchers', '/payments', '/users', '/earnings', '/team', '/settings', '/platform/tenants', '/live', '/routers', '/reports/finance'):
    r = ca.get(url); assert r.status_code == 302 and '/login' in r.headers['Location'], (url, r.status_code, r.headers.get('Location'))
assert ca.get('/dashboard').headers['Location'].endswith('/agent') and ca.get('/docs', follow_redirects=True).status_code == 200
assert ca.get('/platform/agents').status_code == 404 and ca.get(f'/platform/agents/{AID}').status_code == 404
assert ca.get('/api/m/me').status_code == 401 and ca.get('/api/live').status_code in (302, 401)
r = app.test_client().post('/api/m/login', json={'username': 'juma-agent', 'password': 'password1'}); assert r.status_code == 403 and 'website' in r.json['error']
co, _ = login('oldowner'); assert co.get('/agent').status_code == 404 and co.get('/platform/agents').status_code == 404
assert co.get('/a/juma-agent').status_code == 302 and '15,000' in co.get('/billing').text

# 6. the customer sees and pays the agent's price; the difference is the agent's
cm, _ = login('mamasalma'); page = cm.get('/billing').text
assert '20,000' in page and 'TZS 15,000' not in page and 'Juma Agent' in page
unpaid(cm, S); assert pushed[-1][0] == 20000
with app.app_context():
    sp = SubscriptionPayment.query.one(); assert (sp.amount, sp.agent_amount, sp.agent_id, sp.status) == (20000, 5000, AID, 'pending')
    assert agents.balance(AID)[0] == 0                                # not until it is paid
    appmod._refresh_subscription(sp.reference, force=True); appmod._refresh_subscription(sp.reference, force=True)
    assert agents.balance(AID) == (5000, 5000, 0)
    p = appmod._platform_profit(); assert (p['subs'], p['agents'], p['available']) == (20000, 5000, 15000), p
    plan = db.session.get(Tenant, MAMA).billing_plan_id; assert plan == S
assert sum(m[0] == 'juma@x.tz' and 'You earned TZS 5,000' in m[1] for m in mails) == 1
assert '>5,000<' in ca.get('/agent').text and 'Mama Salma' in ca.get('/agent/earnings?period=today').text
assert 'Mama Salma' not in ca.get('/agent/earnings?period=last_month').text
# paid from the business's own SafeNet balance: the same profit
with app.app_context():
    db.session.add(Payment(tenant_id=MAMA, reference='SN1', package_name='Day', validity_minutes=1440, phone='255712000009', amount=Decimal(100000), currency='TZS',
                           provider='snippe', provider_account='platform', status='paid', fee_amount=Decimal(0), net_amount=Decimal(100000), paid_at=now)); db.session.commit()
unpaid(cm, S, months=3, use_balance='1')
with app.app_context():
    assert agents.balance(AID)[0] == 20000 and appmod._platform_profit()['available'] == 60000
# a business without an agent: SafeNet's price, no profit for anyone
unpaid(co, S); assert pushed[-1][0] == 15000
with app.app_context(): assert SubscriptionPayment.query.filter_by(tenant_id=OLD).one().agent_amount == 0
# a month added by hand earns nothing
post(cb, f'/platform/tenants/{MAMA}/status', '/platform/agents', action='add_month')
with app.app_context(): assert agents.balance(AID)[0] == 20000

# 7. taking profit out: password, limits, the fee on top, only to the registered phone
page = html.unescape(ca.get('/agent/earnings').text); assert 'From 5,000 to 18,500' in page and '0712000001' in page
w = lambda **d: post(ca, '/agent/withdraw', '/agent/earnings', **{'password': 'password1', **d}).t
assert 'password is not right' in w(amount=6000, password='nope')
assert 'from 5,000 to 18,500' in w(amount=19000) and 'from 5,000 to 18,500' in w(amount=4000)
assert 'Withdrawal of TZS 6,000 requested' in w(amount=6000, phone='0799999999')
with app.app_context():
    wd = AgentWithdrawal.query.one(); W1 = wd.id; assert (wd.amount, wd.fee_charged, wd.phone, wd.status) == (7500, 1500, '255712000001', 'requested')
    assert agents.balance(AID)[0] == 12500
act = lambda wid, **d: post(cb, f'/platform/agents/withdrawals/{wid}', '/platform/agents', **d).t
# refused by Snippe: nothing was sent, it can be tried again with a fresh reference or paid by hand
fail.append('400: insufficient balance'); assert 'insufficient balance' in act(W1, action='send')
with app.app_context(): wd = db.session.get(AgentWithdrawal, W1); assert (wd.status, wd.payout_ref) == ('requested', None)
# the answer is lost: the reference is kept, by hand is refused, and sending again finds the payout instead of paying twice
fail.append('lost'); assert 'never paid twice' in act(W1, action='send')
with app.app_context(): assert db.session.get(AgentWithdrawal, W1).payout_ref == sent[-1][1]
assert 'may already have sent' in act(W1, action='paid', reference='X1') and 'may already have sent' in act(W1, action='reject')
n = len(sent); assert 'on its way' in act(W1, action='send') and len(sent) == n == 1
assert sent[0][0] == 6000 and sent[0][2] == {'phone': '255712000001'} and appmod.SAFENET_REF.match(sent[0][1])
assert 'already handled' in act(W1, action='send') and 'already handled' in act(W1, action='reject') and len(sent) == 1
with app.app_context():
    pid = db.session.get(AgentWithdrawal, W1).payout_id; assert appmod._platform_profit()['available'] == 60000    # the agent pays the fee
at_snippe[pid]['status'] = 'completed'
hook = lambda sig: app.test_client().post('/webhooks/snippe', json={'type': 'payout.completed', 'data': {'reference': pid}}, headers={'X-Webhook-Signature': sig})
assert hook('bad').status_code == 401 and hook('good').status_code == 200 and hook('good').status_code == 200
with app.app_context(): assert db.session.get(AgentWithdrawal, W1).status == 'paid' and agents.balance(AID) == (12500, 20000, 7500)
assert sum('6,000' in t and p == '255712000001' for p, t in texts) == 1
# by hand: no payout fee; rejected: back in the balance
w(amount=5000)
with app.app_context(): W2 = AgentWithdrawal.query.order_by(AgentWithdrawal.id.desc()).first().id
assert 'Enter the reference' in act(W2, action='paid') and 'marked as paid' in act(W2, action='paid', reference='MP123')
with app.app_context(): assert agents.balance(AID)[0] == 7500
w(amount=5000)
with app.app_context(): W3 = AgentWithdrawal.query.order_by(AgentWithdrawal.id.desc()).first().id; assert agents.balance(AID)[0] == 1000
act(W3, action='reject', note='call us')
with app.app_context(): assert agents.balance(AID)[0] == 7500
assert 'call us' in ca.get('/agent/earnings').text
# a payout that failed at Snippe goes back in the queue with a fresh reference
w(amount=5000)
with app.app_context(): W4 = AgentWithdrawal.query.order_by(AgentWithdrawal.id.desc()).first().id
act(W4, action='send'); at_snippe['po-' + sent[-1][1]]['status'] = 'failed'
assert 'Snippe: payout failed' in cb.get('/platform/agents').text       # opening the page checks what is being sent
with app.app_context(): wd = db.session.get(AgentWithdrawal, W4); assert (wd.status, wd.payout_ref) == ('requested', None)
act(W4, action='reject')

# 8. platform: giving a business to an agent and back, a name with quotes, a second agent with other prices
assert "Old Shop is now" in post(cb, f'/platform/agents/{AID}', action='assign', tenant_id=OLD).t and '20,000' in co.get('/billing').text
assert 'no longer has an agent' in post(cb, f'/platform/agents/{AID}', action='release', tenant_id=OLD).t and '20,000' not in co.get('/billing').text
assert "is an agent now" in post(cb, '/platform/agents/add', '/platform/agents', name="Asha');alert(1)//", email='asha@x.tz', phone='0713000002').t
with app.app_context(): asha = Agent.query.filter_by(email='asha@x.tz').one(); ASHA, CODE = asha.id, asha.code
page = cb.get(f'/platform/agents/{ASHA}').text; assert "confirm('Suspend Asha" not in page and 'welcome/' in page
open_account(next(m for m in reversed(mails) if m[0] == 'asha@x.tz'))
cs, _ = login('asha@x.tz'); post(cs, '/agent/prices', **{f'price_{S}': '25000', f'price_{P}': ''})
assert '25,000' in app.test_client().get(f'/a/{CODE}').text and '25,000' not in app.test_client().get('/a/juma-agent').text
assert 'Mama Salma' not in cs.get('/agent').text
assert cs.post(f'/agent/customers/{MAMA}/link', data={'csrf_token': tok(cs.get('/agent').text)}).status_code == 404

# 9. suspended: signed out, link and prices off, profit kept; back on again
post(cb, f'/platform/agents/{AID}', action='suspend')
assert '/login' in ca.get('/agent').headers['Location'] and 'suspended' in login('juma-agent')[1].text
assert app.test_client().get('/a/juma-agent').status_code == 302 and '20,000' not in re.sub(r'(?s)Payment history.*', '', cm.get('/billing').text)
unpaid(cm, S)
with app.app_context():
    assert SubscriptionPayment.query.order_by(SubscriptionPayment.id.desc()).first().agent_amount == 0 and agents.balance(AID)[0] == 7500
post(cb, f'/platform/agents/{AID}', action='activate'); ca, r = login('juma-agent'); assert 'My customers' in r.text

# 10. every page in Kiswahili too, and the platform pages
ca.post('/language', data={'csrf_token': tok(ca.get('/agent').text), 'lang': 'sw', 'next': '/agent'})
for url, word in (('/agent', 'Wateja wangu'), ('/agent/prices', 'Bei zangu'), ('/agent/customers/new', 'Sajili mteja'), ('/agent/earnings', 'Faida yangu')):
    r = ca.get(url); assert r.status_code == 200 and word in r.text, url
for url in ('/platform/agents', f'/platform/agents/{AID}', '/platform/tenants', '/platform/earnings', '/platform/billing'):
    r = cb.get(url); assert r.status_code == 200 and 'Juma Agent' in r.text or url == '/platform/earnings' and 'profit in those' in r.text, url
print('AGENTS OK')
