"""SafeNet stays in step with Snippe: a payment whose request timed out isn't failed (Snippe may have sent the PIN
prompt and taken the money); it's found later by our reference and settled, unfinished payments are checked every
minute, and Snippe's webhook finds a payment by our reference too."""
import json, os, sys
from datetime import datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40, PAYMENT_PROVIDER='snippe', SNIPPE_API_KEY='snp_platform',
                  SNIPPE_WEBHOOK_KEY='whsec', PUBLIC_URL='https://radius.example.tz')
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import snippe
remote = {}           # our reference -> Snippe's record


def create_payment(amount, phone, ref, creds, webhook_url=None, customer=None):
    remote[ref] = {'reference': 'snp-' + ref, 'status': 'pending', 'metadata': {'order_reference': ref}, 'amount': {'value': int(amount)}}
    raise snippe.SnippeError('Snippe unreachable: The read operation timed out')       # it went through, the answer didn't


snippe.create_payment = create_payment
snippe.get_payment = lambda sid, creds: next((r for r in remote.values() if r['reference'] == sid), None)
snippe.find_payment = lambda ref, creds, pages=5: remote.get(ref)
import app as appmod
appmod.send_sms_async = lambda *a, **k: None
from app import app, db, _start_purchase
import migrations
from models import Tenant, Package, Payment
from tenancy import tenant_sites
app.config.update(TESTING=True)
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='USMART', slug='usmart', status='active'); db.session.add(t); db.session.flush(); TID = t.id
    db.session.add(Package(tenant_id=TID, name='EMERGENCY', price=Decimal(500), validity_minutes=360)); db.session.commit()
    pkg = Package.query.filter_by(tenant_id=TID).one(); site = tenant_sites(TID)[0]

    # the request times out: the guest waits for the PIN, the payment stays pending (not failed)
    p, error, status = _start_purchase(t, site.id, pkg, '0712765209', None)
    assert error is None and status == 200 and p.status == 'pending' and p.provider_id is None, (error, p.status)
    REF = p.reference
    remote[REF]['status'] = 'completed'
    # the guest's page asks: found at Snippe by our reference, paid, voucher made
    p = appmod._refresh_payment(REF, force=True)
    assert p.status == 'paid' and p.provider_id == 'snp-' + REF and p.voucher and p.message is None

    # an older payment marked failed only because Snippe didn't answer in time: the sync finds it was paid
    old = Payment(tenant_id=TID, reference='SN1D614AFEE042', package_id=pkg.id, package_name='EMERGENCY', validity_minutes=360,
                  phone='255712765209', amount=Decimal(500), customer_fee=Decimal(13), currency='TZS', provider='snippe',
                  provider_account='platform', status='failed', message='Snippe unreachable: The read operation timed out',
                  site_id=site.id, created_at=datetime.utcnow() - timedelta(hours=3), net_amount=Decimal(485), fee_amount=Decimal(15))
    db.session.add(old); db.session.commit()
    remote['SN1D614AFEE042'] = {'reference': 'SN179325', 'status': 'completed', 'metadata': {'order_reference': 'SN1D614AFEE042'},
                                'amount': {'value': 513}}
    # a guest who left before entering the PIN: Snippe says it expired
    p2, _, _ = _start_purchase(t, site.id, pkg, '0712765210', None)
    remote[p2.reference]['status'] = 'expired'
    # a request that never reached Snippe at all, half an hour ago
    lost = Payment(tenant_id=TID, reference='SNNEVERARRIVED', package_name='EMERGENCY', validity_minutes=360, phone='255712765211',
                   amount=Decimal(500), currency='TZS', provider='snippe', provider_account='platform', status='pending',
                   created_at=datetime.utcnow() - timedelta(minutes=45))
    db.session.add(lost); db.session.commit()
    appmod._payments_sync_due()
    o = Payment.query.filter_by(reference='SN1D614AFEE042').one()
    assert o.status == 'paid' and o.voucher is not None and o.provider_id == 'SN179325', (o.status, o.message)
    e = Payment.query.filter_by(reference=p2.reference).one()
    assert e.status == 'failed' and 'expired' in e.message
    n = Payment.query.filter_by(reference='SNNEVERARRIVED').one()
    assert n.status == 'failed' and 'did not reach' in n.message
    # only what needs it: a recent pending payment that was just checked isn't asked again
    p3, _, _ = _start_purchase(t, site.id, pkg, '0712765212', None)
    Payment.query.filter_by(reference=p3.reference).update({'checked_at': datetime.utcnow()}); db.session.commit()
    calls = []
    snippe.find_payment = lambda ref, creds, pages=5: calls.append(ref) or remote.get(ref)
    appmod._payments_sync_due()
    assert p3.reference not in calls

# Snippe's webhook for a payment we never got Snippe's id for: found by our reference, but only when it's signed
c = app.test_client()
with app.app_context():
    p4, _, _ = _start_purchase(db.session.get(Tenant, TID), tenant_sites(TID)[0].id, Package.query.first(), '0712765213', None)
    REF4 = p4.reference
remote[REF4]['status'] = 'completed'
body = json.dumps({'type': 'payment.completed', 'data': {'reference': 'snp-' + REF4, 'metadata': {'order_reference': REF4}}})
assert c.post('/webhooks/snippe', data=body, headers={'Content-Type': 'application/json'}).status_code == 401
with app.app_context():
    assert Payment.query.filter_by(reference=REF4).one().provider_id is None          # a forged one changes nothing
appmod.snippe.verify_webhook = lambda *a, **k: True
assert c.post('/webhooks/snippe', data=body, headers={'Content-Type': 'application/json'}).status_code == 200
with app.app_context():
    p4 = Payment.query.filter_by(reference=REF4).one()
    assert p4.status == 'paid' and p4.provider_id == 'snp-' + REF4

# --- Snippe too busy (429), payments it cancels and completes later, and how often we ask
with app.app_context():
    def made(ref, minutes, **kw):
        kw = {'status': 'pending', 'provider_id': 'snp-' + ref, **kw}
        db.session.add(Payment(tenant_id=TID, reference=ref, package_name='EMERGENCY', validity_minutes=360, phone='255712765299', amount=Decimal(500),
                               currency='TZS', provider='snippe', provider_account='platform', created_at=datetime.utcnow() - timedelta(minutes=minutes), **kw))
        db.session.commit()
    get = lambda ref: Payment.query.filter_by(reference=ref).populate_existing().one()
    rec = lambda ref, status: remote.__setitem__(ref, {'reference': 'snp-' + ref, 'status': status, 'metadata': {'order_reference': ref}, 'amount': {'value': 500}})
    Payment.query.filter_by(status='pending').delete(); db.session.commit()

    real_get = snippe.get_payment
    def busy(sid, creds):
        raise snippe.SnippeError('429: Too many requests')
    snippe.get_payment = busy
    made('BUSY1', 120)
    assert appmod._refresh_payment('BUSY1', force=True).status == 'pending'         # no answer is not a refusal
    snippe.get_payment = real_get
    rec('BUSY1', 'completed')
    assert appmod._refresh_payment('BUSY1', force=True).status == 'paid'

    # given up on days ago while Snippe had it as cancelled; Snippe has completed it since
    wrong = 'The payment request did not reach the mobile-money network.'
    made('LATE1', 5 * 1440, status='failed', provider_status='CANCELLED', message=wrong); rec('LATE1', 'completed')
    made('STILL1', 5 * 1440, status='failed', provider_status='CANCELLED', message=wrong); rec('STILL1', 'cancelled')
    made('GONE1', 5 * 1440, status='failed', provider_status='CANCELLED', message=wrong)        # Snippe doesn't know it
    made('OLD1', 30 * 1440, status='failed', provider_status='CANCELLED', message=wrong); rec('OLD1', 'completed')
    appmod._payments_sync_due()
    assert get('LATE1').status == 'paid' and get('LATE1').voucher
    assert get('STILL1').status == 'pending' and 'expired before' in appmod._payment_reason_en(get('STILL1'))
    assert get('GONE1').status == 'failed' and get('OLD1').status == 'failed'
    asked = []
    snippe.get_payment = lambda sid, creds: asked.append(sid) or real_get(sid, creds)
    appmod._payments_sync_due()
    assert asked == [] and get('GONE1').status == 'failed', asked          # days old: every 4 hours; a final answer stays

    # each is claimed, so the other workers leave it alone; and only a few in one round
    appmod.PAYMENT_CHECKS_A_ROUND = 5
    for i in range(9):
        made(f'MANY{i}', 3); rec(f'MANY{i}', 'pending')
    now = datetime.utcnow()
    first = list(appmod._due_references(Payment, now)); second = list(appmod._due_references(Payment, now))
    assert len(first) == appmod.PAYMENT_CHECKS_A_ROUND and not set(first) & set(second) and len(set(first + second)) == 9, (first, second)
    gap = lambda **k: appmod._check_gap(timedelta(**k)).total_seconds()
    assert gap(minutes=2) < 60 < gap(minutes=30) < gap(hours=5) < gap(days=3)

    made('HOOK1', 3000, status='failed', provider_status='FAILED', message='Payment failed'); rec('HOOK1', 'completed')
    made('HOOK2', 3000, status='failed', provider_status='FAILED', message='Payment failed'); rec('HOOK2', 'failed')

# Snippe says a payment SafeNet has as failed was completed: checked with Snippe, and only then paid
for ref in ('HOOK1', 'HOOK2'):
    body = json.dumps({'type': 'payment.completed', 'data': {'reference': 'snp-' + ref, 'metadata': {'order_reference': ref}}})
    assert c.post('/webhooks/snippe', data=body, headers={'Content-Type': 'application/json'}).status_code == 200
with app.app_context():
    assert Payment.query.filter_by(reference='HOOK1').one().status == 'paid'
    assert Payment.query.filter_by(reference='HOOK2').one().status == 'failed'

    assert appmod.Notification.query.filter(appmod.Notification.body.like('%HOOK2%')).count() == 0       # old: no alert now

    # plain words for what providers answer
    why = lambda status='failed', message=None, ps=None: appmod._payment_reason_en(
        Payment(status=status, message=message, provider_status=ps, provider_id='x'))
    assert 'too busy' in why(message='429: Too many requests') and 'not supported' in why(message='422: unsupported mobile carrier')
    assert 'gave no reason' in why(message='Payment failed') and why(message="Insufficient balance on customer's account.").startswith('Insufficient')
    assert why('paid') == '' and 'PIN' in why('pending')

# asking Snippe for the PIN prompt: busy for a moment is tried again, a refusal isn't
import importlib
fresh = importlib.util.module_from_spec(importlib.util.find_spec('snippe')); fresh.__spec__.loader.exec_module(fresh)
waits, sleep = [], fresh.time.sleep
fresh.time.sleep = waits.append
try:
    answers = [fresh.SnippeError('429: Too many requests'), {'reference': 'ok'}]
    def request_(*a, **k):
        x = answers.pop(0)
        if isinstance(x, Exception):
            raise x
        return x
    fresh._request = request_
    import types
    creds = types.SimpleNamespace(api_key='k', webhook_key='w')
    assert fresh.create_payment(500, '255712765299', 'R1', creds)['reference'] == 'ok' and len(waits) == 1
    answers[:] = [fresh.SnippeError('422: unsupported mobile carrier'), {'reference': 'no'}]
    try:
        fresh.create_payment(500, '255712765299', 'R2', creds); raise AssertionError('must fail')
    except fresh.SnippeError:
        assert len(waits) == 1
finally:
    fresh.time.sleep = sleep
print('PAYMENT SYNC OK')
