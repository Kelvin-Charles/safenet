"""A payout whose answer is lost is never paid twice: it stays 'sending', is found at the provider by our reference, and
only goes back to the queue when the provider clearly never got it."""
import html, os, re, sys
from datetime import datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40, CLICKPESA_PAYOUTS='1', CLICKPESA_CLIENT_ID='i', CLICKPESA_API_KEY='k', PAYMENT_PROVIDER='snippe',
                  SNIPPE_API_KEY='snp_x', PLATFORM_PHONE='0755111222')
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import snippe, clickpesa
money, there, how, list_ok = [], {}, {'next': 'ok', 'cp': 'ok'}, [True]
def create(amount, ref, creds, name, narration='', webhook_url=None, **target):
    with app.app_context():                    # whatever happens now, the attempt is already saved
        row = db.session.execute(text('SELECT status FROM ' + ('platform_withdrawals' if ref.startswith('PW') else 'withdrawals') + ' WHERE payout_ref = :r'), {'r': ref}).first()
        assert row and row[0] == 'sending', row
    if how['next'] == 'refused': raise snippe.SnippeError('400: Insufficient balance')
    if how['next'] == 'never': raise snippe.SnippeError('Snippe unreachable: no route')
    assert ref not in there
    money.append((int(amount), ref)); there[ref] = {'reference': 'po-' + ref, 'status': 'completed', 'fees': {'value': 1500}, 'metadata': {'order_reference': ref}}
    if how['next'] == 'lost': raise snippe.SnippeError('Snippe unreachable: The read operation timed out')
    if how['next'] == '502': raise snippe.SnippeError('502: Bad gateway')
    return {**there[ref], 'status': 'pending'}
snippe.create_payout = create
snippe.get_payout = lambda pid, creds: there[pid[3:]]
snippe.payout_fee = lambda amount, creds: {'fee_amount': 1500}
snippe.balance = lambda creds: {}
snippe.list_payouts = lambda creds, since=None, pages=25: (list(there.values()), list_ok[0])
def cp_create(amount, ref, phone=None, lipa_namba=None, provider_code=None, creds=None):
    money.append((int(amount), ref)); there[ref] = {'id': 'CP' + ref, 'status': 'SUCCESS', 'fee': 100}
    raise clickpesa.ClickPesaError('ClickPesa unreachable: timed out')
clickpesa.create_payout = cp_create
clickpesa.query_payout = lambda ref, creds=None: there.get(ref)
clickpesa.preview_payout = lambda amount, ref, **k: {'fee': 100, 'receiver': {}, 'balance': 1}
import app as appmod
sms, mails = [], []
appmod.sms_is_configured = lambda: True
appmod.send_sms_async = lambda to, t, *a, **k: sms.append((to, t))
appmod.send_mail = lambda to, s, b, *a, **k: mails.append(s) or True
from app import app, db, tenant_balance
from sqlalchemy import text
import migrations
from models import Admin, Payment, PlatformWithdrawal, Tenant, Withdrawal
app.config.update(TESTING=True)
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='Zulu', slug='zulu', status='active', phone='0684000001'); db.session.add(t); db.session.flush(); TID = t.id
    db.session.add(Payment(tenant_id=TID, reference='SNP1', package_name='Day', validity_minutes=1440, phone='255684000111', amount=Decimal(100000),
                           net_amount=Decimal(90000), fee_amount=10000, status='paid', paid_at=now, provider_account='platform'))
    for u, tid, sa in (('owner', TID, False), ('boss', 1, True)):
        a = Admin(username=u, email=f'{u}@x.tz', tenant_id=tid, role='owner', is_superadmin=sa, email_verified_at=now); a.set_password('password1'); db.session.add(a)
    db.session.commit()
def login(u):
    c = app.test_client(); c.post('/login', data={'username': u, 'password': 'password1', 'csrf_token': tok(c.get('/login').text)}); return c
co, cs = login('owner'), login('boss'); CSRF = tok(cs.get('/platform/billing').text)
def new(**k):
    with app.app_context():
        w = Withdrawal(**{**dict(tenant_id=TID, amount=Decimal(6500), fee_charged=Decimal(1500), phone='255684000001', method='mobile', status='requested'), **k})
        db.session.add(w); db.session.commit(); return w.id
def get(wid):
    with app.app_context():
        w = db.session.get(Withdrawal, wid); return w.status, w.payout_ref, w.payout_error or ''
def older(wid, minutes, model=Withdrawal, col='payout_started_at'):
    with app.app_context(): setattr(db.session.get(model, wid), col, datetime.utcnow() - timedelta(minutes=minutes)); db.session.commit()
send = lambda wid, via='snippe': html.unescape(cs.post(f'/platform/payouts/{wid}/send', data={'csrf_token': CSRF, 'via': via}, follow_redirects=True).text)
hand = lambda wid, action: html.unescape(cs.post(f'/platform/payouts/{wid}', data={'csrf_token': CSRF, 'action': action, 'reference': 'X'}, follow_redirects=True).text)

# the money left but the answer was lost (a timeout, or a 502): no second send, other provider, hand payment or rejection
for kind in ('lost', '502'):
    how['next'] = kind; W = new(); n = len(money)
    assert 'may have left' in send(W) and len(money) == n + 1 and get(W)[0] == 'sending'
    page = cs.get('/platform/payouts').text
    assert f'/platform/payouts/{W}/send' not in page and "Don't pay it another way" in html.unescape(page)
    how['next'] = 'ok'
    for tryit in (lambda: send(W), lambda: send(W, 'clickpesa'), lambda: hand(W, 'paid'), lambda: hand(W, 'reject')):
        assert 'already processed' in tryit() and len(money) == n + 1
    with app.app_context(): appmod._settle_unclear_payouts()
    assert get(W)[0] == 'sending'                                    # the request may still be running: not looked up yet
    older(W, 3); n_sms = len(sms)
    with app.app_context(): appmod._settle_unclear_payouts(); appmod._settle_unclear_payouts()
    assert get(W)[0] == 'paid' and len(money) == n + 1 and len(sms) == n_sms + 1

# it never reached Snippe: waits 15 minutes and for Snippe's whole list, then goes back to the queue and is sent once
how['next'] = 'never'; W = new(); n = len(money); send(W); ref = get(W)[1]
older(W, 10)
with app.app_context(): appmod._settle_unclear_payouts()
assert get(W)[0] == 'sending'
older(W, 20); list_ok[0] = False
with app.app_context(): appmod._settle_unclear_payouts()
assert get(W)[0] == 'sending'
list_ok[0] = True
with app.app_context(): appmod._settle_unclear_payouts()
s = get(W); assert s[0] == 'requested' and s[1] is None and 'nothing was sent' in s[2] and any('send again' in m for m in mails)
how['next'] = 'ok'; send(W); assert len(money) == n + 1 and get(W)[1] != ref
cs.get('/platform/payouts'); assert get(W)[0] == 'paid'

# a clear refusal goes straight back to the queue
how['next'] = 'refused'; W = new(); n = len(money)
assert 'Insufficient balance' in send(W) and get(W)[:2] == ('requested', None) and len(money) == n
assert 'marked rejected' in hand(W, 'reject')

# the same through ClickPesa
W = new(fee_charged=None); n = len(money); send(W, 'clickpesa'); assert get(W)[0] == 'sending' and len(money) == n + 1
older(W, 3)
with app.app_context(): appmod._settle_unclear_payouts()
assert get(W)[0] == 'paid' and len(money) == n + 1

# the business confirming with its code: told it's on its way, the balance stays taken
how['next'] = 'lost'; W = new(status='verifying', otp_expires_at=now + timedelta(minutes=9))
with app.app_context():
    w = db.session.get(Withdrawal, W); w.otp_hash = appmod._withdrawal_code_hash(w, '123456'); db.session.commit(); before = tenant_balance(TID)[0]
n, p = len(money), co.get(f'/earnings/withdraw/{W}/confirm')
r = co.post(f'/earnings/withdraw/{W}/confirm', data={'csrf_token': tok(p.text), 'code': '123456'}, follow_redirects=True)
assert 'on its way' in r.text and len(money) == n + 1 and get(W)[0] == 'sending'
with app.app_context(): assert tenant_balance(TID)[0] == before - 6500

# SafeNet's own earnings: the same
with app.app_context():
    pw = PlatformWithdrawal(amount=Decimal(1000), method='mobile', phone='255712999888', status='verifying', otp_expires_at=now + timedelta(minutes=9))
    db.session.add(pw); db.session.flush(); pw.otp_hash = appmod._platform_code_hash(pw, '123456'); db.session.commit(); P = pw.id; had = appmod._platform_profit()['available']
r = cs.post(f'/platform/earnings/{P}/confirm', data={'csrf_token': CSRF, 'code': '123456'}, follow_redirects=True)
assert 'may have left' in r.text
with app.app_context(): assert db.session.get(PlatformWithdrawal, P).status == 'sending' and appmod._platform_profit()['available'] == had - 1000
older(P, 3, PlatformWithdrawal, 'processed_at'); cs.get('/platform/earnings')
with app.app_context(): pw = db.session.get(PlatformWithdrawal, P); assert pw.status == 'paid' and pw.payout_id and pw.payout_error is None
print('LOST ANSWERS OK')
