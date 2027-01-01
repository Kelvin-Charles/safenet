"""An agent with 6,000 of profit can't take out 5,000 (the 1,500 payout fee comes on top): they add 500 by mobile money,
it counts in their balance once paid, and then 5,000 can be withdrawn. Only their own deposits, never a business's."""
import html, os, re, sys
from datetime import datetime
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40, PAYMENT_PROVIDER='snippe', SNIPPE_API_KEY='snp_platform', SNIPPE_WEBHOOK_KEY='whk',
                  SNIPPE_FEE_PERCENT='2.5', SESSION_COOKIE_SECURE='0')
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import snippe, payments as paylib
pushed, state = [], {'answer': 'pending'}
snippe.payout_fee = lambda amount, creds: {'fee_amount': 1500}
paylib.start = lambda account, amount, phone, ref, **k: pushed.append((amount, phone, ref, k.get('payer'))) or \
    {'provider_id': 'tx-' + ref, 'channel': None, 'provider_status': 'PENDING'}
paylib.check = lambda account, ref, pid=None: {'state': state['answer'], 'amount': None}
import app as appmod
import agents
appmod.send_mail = lambda *a, **k: True
appmod.send_sms_async = lambda *a, **k: None
from app import app, db
import migrations
from models import Admin, Agent, AgentWithdrawal, BillingPlan, SubscriptionPayment, Tenant, WalletDeposit
app.config.update(TESTING=True)
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run(); migrations.run()
    ag = Agent(name='Juma', code='juma', email='j@x.tz', phone='255684000001', status='active', approved_at=now)
    other = Agent(name='Asha', code='asha', email='a@x.tz', phone='255684000002', status='active', approved_at=now)
    t = Tenant(name='Mama Shop', slug='mama', status='active'); db.session.add_all([ag, other, t]); db.session.flush()
    t.agent_id = ag.id
    for a, user in ((ag, 'juma'), (other, 'asha')):
        u = Admin(username=user, email=a.email, role='agent', agent_id=a.id, email_verified_at=now); u.set_password('password1'); db.session.add(u)
    plan = BillingPlan.query.first()
    db.session.add(SubscriptionPayment(tenant_id=t.id, billing_plan_id=plan.id, plan_name=plan.name, months=1, amount=Decimal(21000), agent_id=ag.id,
                                       agent_amount=Decimal(6000), currency='TZS', phone='255684000009', method='snippe',
                                       reference='SB1', status='paid', paid_at=now))
    db.session.commit()
    AID, OTHER, TID = ag.id, other.id, t.id
    assert agents.balance(AID)[0] == 6000


def login(u):
    c = app.test_client(); r = c.get('/login'); c.post('/login', data={'username': u, 'password': 'password1', 'csrf_token': tok(r.text)}); return c
def post(c, url, **d):
    d['csrf_token'] = tok(c.get('/agent/earnings').text)
    r = c.post(url, data=d, follow_redirects=True); r.t = html.unescape(r.text); return r


c = login('juma')
page = html.unescape(c.get('/agent/earnings').text)
assert 'You can withdraw once your balance is at least 6,500' in page and 'Add TZS 500 below to withdraw now.' in page
assert 'name="amount"' in page and 'value="500"' in page and 'Add money' in page          # the missing 500 already filled in
# too little, a bad number, Yas under 1,000: refused before any PIN prompt
assert 'Enter an amount from 500' in post(c, '/agent/deposit', amount='400', phone='0684000001').t
assert 'valid mobile money number' in post(c, '/agent/deposit', amount='500', phone='12').t
assert 'start from TZS 1,000' in post(c, '/agent/deposit', amount='500', phone='0712000001').t
assert pushed == []

r = post(c, '/agent/deposit', amount='500', phone='0684000001')
assert 'Check your phone' in r.t and 'TZS 513' in r.t                    # Snippe's 2.5% on top: 500 + 13
amount, phone, ref, payer = pushed[-1]
assert (amount, phone, payer) == (Decimal(513), '255684000001', ('Juma', 'SafeNet deposit'))
with app.app_context():
    d = WalletDeposit.query.filter_by(reference=ref).one()
    assert (d.agent_id, d.tenant_id, d.amount, d.status) == (AID, None, 500, 'pending')
    assert agents.balance(AID)[0] == 6000                                 # not until it's paid
# another agent can't see it
assert login('asha').get(f'/agent/deposits/{ref}').status_code == 404
assert login('asha').get(f'/agent/deposits/{ref}/status').status_code == 404
# the business owner's wallet never counts it
with app.app_context(): assert appmod.tenant_balance(TID)[0] == 0

j = c.get(f'/agent/deposits/{ref}/status').get_json(); assert j['status'] == 'pending'
state['answer'] = 'paid'
with app.app_context(): db.session.query(WalletDeposit).update({'checked_at': None}); db.session.commit()
j = c.get(f'/agent/deposits/{ref}/status').get_json(); assert j['status'] == 'paid' and j['balance'] == 'TZS 6,500', j
with app.app_context():
    assert agents.balance(AID)[0] == 6500 and agents.balance(OTHER)[0] == 0
    assert appmod.tenant_balance(TID)[0] == 0
page = html.unescape(c.get('/agent/earnings').text)
assert 'From 5,000 to 5,000' in page and 'Money you added' in page and 'Received' in page
r = post(c, '/agent/withdraw', amount='5000', password='password1')
assert 'Withdrawal of TZS 5,000 requested' in r.t
with app.app_context():
    w = AgentWithdrawal.query.one(); assert (w.amount, w.fee_charged) == (6500, 1500)
    assert agents.balance(AID)[0] == 0
# checking it again doesn't add it twice
c.get(f'/agent/deposits/{ref}/status')
with app.app_context(): assert agents.balance(AID)[0] == 0
# a business owner can't use the agent deposit page
with app.app_context():
    o = Admin(username='owner1', email='o@x.tz', tenant_id=TID, role='owner', email_verified_at=now); o.set_password('password1')
    db.session.add(o); db.session.commit()
assert login('owner1').get(f'/agent/deposits/{ref}').status_code in (302, 403, 404)
print('AGENT DEPOSIT OK')
