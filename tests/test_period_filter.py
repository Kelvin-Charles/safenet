"""Payments, Earnings and Platform: Earnings for a period: days are the viewer's local days, money counts on the day it
was paid, and the balance to withdraw stays today's."""
import html, os, re, sys
from datetime import date, datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import app as A
from app import app, db
import migrations
from models import Admin, PlatformWithdrawal, SmsCharge, Tenant, Payment, Voucher, Withdrawal
app.config.update(TESTING=True)
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
EAT = {'Cookie': 'sn_tz=Africa/Dar_es_Salaam'}
def pay(ref, amount, created, paid=None, status='paid'):
    return Payment(tenant_id=T, reference=ref, phone='255712000001', package_name='Day', amount=Decimal(amount), validity_minutes=60, currency='TZS',
                   provider='snippe', provider_account='platform', status=status, fee_amount=Decimal(amount) * 3 / 100,
                   net_amount=Decimal(amount) * 97 / 100, created_at=created, paid_at=paid)
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='Shop', slug='shop', status='active'); db.session.add(t); db.session.flush(); T = t.id
    other = Tenant(name='Other', slug='other', status='active'); db.session.add(other); db.session.flush()
    a = Admin(username='boss', email='o@x.tz', tenant_id=T, role='owner', is_superadmin=True, email_verified_at=now); a.set_password('password1')
    d = datetime
    db.session.add_all([a,
        pay('PA', 1000, d(2026, 3, 10, 20, 59), d(2026, 3, 10, 20, 59)),          # 23:59 on the 10th in Dar es Salaam
        pay('PB', 2000, d(2026, 3, 10, 21, 0), d(2026, 3, 10, 21, 0)),            # 00:00 on the 11th
        pay('PC', 4000, d(2026, 3, 9, 8, 0), d(2026, 3, 11, 9, 0)),               # started the 9th, settled late, on the 11th
        pay('PD', 8000, d(2026, 3, 11, 9, 0), status='failed'),
        pay('PE', 16000, d(2026, 3, 11, 21, 0), d(2026, 3, 11, 21, 0)),           # the 12th
        pay('PF', 500, now, now),
        Withdrawal(tenant_id=T, amount=Decimal(3000), phone='255712000002', status='paid', created_at=d(2026, 3, 11, 10, 0)),
        SmsCharge(tenant_id=T, phone='255712000001', kind='voucher', parts=2, amount=Decimal(60), method='balance', created_at=d(2026, 3, 11, 10, 0)),
        Voucher(tenant_id=T, code='11112222', validity_minutes=60, price=Decimal(700), batch='b1', first_used_at=d(2026, 3, 11, 10, 0)),
        PlatformWithdrawal(amount=Decimal(100), method='mobile', phone='255712999888', status='paid', payout_fee=Decimal(10), created_at=d(2026, 3, 11, 10, 0))])
    foreign = pay('PX', 999, d(2026, 3, 11, 9, 0), d(2026, 3, 11, 9, 0)); foreign.tenant_id = other.id; db.session.add(foreign)
    db.session.commit()

def period(qs):
    with app.test_request_context('/?' + qs, headers=EAT):
        return A._day_period()
p = period('period=custom&from=2026-03-11&to=2026-03-11')
assert (p['since'], p['until']) == (datetime(2026, 3, 10, 21), datetime(2026, 3, 11, 21)) and p['title'] == '11/03/2026', p
assert period('period=custom&from=2026-03-12&to=2026-03-10')['args'] == {'period': 'custom', 'from': '2026-03-10', 'to': '2026-03-12'}   # the wrong way round
p = period('period=custom&from=2026-03-11'); assert p['since'] and p['until'] is None
for junk in ('', 'period=nope', 'period=custom', 'period=custom&from=x&to=2026-13-45', 'period=custom&from=0001-01-01'):
    p = period(junk); assert not p['on'] and p['since'] is None and p['until'] is None and p['args'] == {}, (junk, p)
real = A.datetime
class Clock(datetime):
    at = datetime(2026, 1, 1, 22, 0)          # 01:00 on 2 January in Dar es Salaam
    @classmethod
    def utcnow(cls): return cls.at
A.datetime = Clock
span = lambda k: (period('period=' + k)['first'], period('period=' + k)['last'])
D = date
assert span('today') == (D(2026, 1, 2),) * 2 and span('yesterday') == (D(2026, 1, 1),) * 2
assert span('7d') == (D(2025, 12, 27), D(2026, 1, 2)) and span('30d') == (D(2025, 12, 4), D(2026, 1, 2))
assert span('this_month') == (D(2026, 1, 1), D(2026, 1, 2)) and span('last_month') == (D(2025, 12, 1), D(2025, 12, 31))
assert span('this_year') == (D(2026, 1, 1), D(2026, 1, 2))
A.datetime = real

c = app.test_client(); r = c.get('/login'); c.post('/login', data={'username': 'boss', 'password': 'password1', 'csrf_token': tok(r.text)})
c.set_cookie('sn_tz', 'Africa/Dar_es_Salaam')
refs = lambda page: set(re.findall(r'font-monospace">(P[A-FX])<', page))
day = 'period=custom&from=2026-03-11&to=2026-03-11'
assert refs(c.get('/payments').text) == set('PA PB PC PD PE PF'.split())
page = html.unescape(c.get('/payments?' + day).text)
assert refs(page) == {'PB', 'PC', 'PD'} and 'TZS 6,000' in page and 'TZS 8,000' in page and 'paid 2026-03-11 12:00' in page, refs(page)
assert refs(c.get('/payments?status=paid&' + day).text) == {'PB', 'PC'}
assert refs(c.get('/payments?period=today').text) == {'PF'}
assert 'No payments found' in c.get('/payments?period=custom&from=2020-01-01&to=2020-01-02').text
A.Config.ITEMS_PER_PAGE, per = 1, A.Config.ITEMS_PER_PAGE          # the next page keeps the period
nxt = html.unescape(c.get('/payments?' + day).text)
link = re.search(r'href="(/payments\?page=2[^"]*)"', nxt).group(1)
assert 'from=2026-03-11' in link and refs(c.get(link).text) < {'PB', 'PC', 'PD'}, link
A.Config.ITEMS_PER_PAGE = per

with app.test_request_context('/?' + day, headers=EAT):
    w = A._earnings_in(T, A._day_period())
    assert (w['gross'], w['count'], w['fees'], w['earned'], w['withdrawn'], w['sms'], w['sms_count'], w['cash']) == (6000, 2, 180, 5820, 3000, 60, 2, 700), w
    q = A._platform_profit(A._day_period())
    assert (q['fees'], q['sms'], q['taken']) == (Decimal('209.97'), 60, 110), q
    whole, every = A._earnings_in(T, None), A.tenant_balance(T)
    assert whole['earned'] == every[1] and whole['withdrawn'] == every[2]          # no period: the same as the balance's own sums
tiles = lambda page: re.findall(r'stat-value[^>]*>([\d,.-]+)<', page)
whole, page = html.unescape(c.get('/earnings').text), html.unescape(c.get('/earnings?' + day).text)
assert tiles(page)[:3] == ['6,000', '700', '3,000'] and tiles(page)[3] == tiles(whole)[3], (tiles(page), tiles(whole))     # the balance is today's
assert 'Your money: 11/03/2026' in page and 'Your money' not in whole
assert 'No withdrawals in this period' in c.get('/earnings?period=today').text
plat, dayp = html.unescape(c.get('/platform/earnings').text), html.unescape(c.get('/platform/earnings?' + day).text)
assert tiles(plat)[0] == tiles(dayp)[0] and tiles(dayp)[2] == '110' and '11/03/2026' in dayp
assert 'None in this period' in c.get('/platform/earnings?period=today').text
print('PERIOD FILTER OK')
