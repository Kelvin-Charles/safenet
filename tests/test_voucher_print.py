"""Printing unused vouchers any time after they were made: all, a batch or chosen ones, as a page or a PDF; never a code a
customer already has, another business's, or one that may still change on Ruijie Cloud."""
import html, os, re, sys
from datetime import datetime, timedelta
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import app as A
from app import app, db
import migrations, voucher_pdf
from models import Admin, Outage, OutageCredit, Payment, Site, Tenant, Voucher
app.config.update(TESTING=True)
A._ruijie_push_soon = lambda *a, **k: None
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
now = datetime.utcnow()
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='MAYENGA \U0001f6dc', slug='may', status='active', support_phone='0712 000 111'); other = Tenant(name='Other', slug='oth', status='active')
    db.session.add_all([t, other]); db.session.flush(); T = t.id
    s1, s2 = Site(tenant_id=T, name='Hostel'), Site(tenant_id=T, name='Shop'); db.session.add_all([s1, s2]); db.session.flush()
    for name, role, site in (('owner', 'owner', None), ('partner', 'viewer', s2.id)):
        a = Admin(username=name, email=name + '@x.tz', tenant_id=T, role=role, site_id=site, email_verified_at=now); a.set_password('password1'); db.session.add(a)
    def make(code, batch, status='unused', tenant=T, site=s1.id, **kw):
        v = Voucher(tenant_id=tenant, code=code, batch=batch, status=status, validity_minutes=1440, price=Decimal(1000), site_id=site, **kw)
        db.session.add(v); db.session.flush(); return v
    a1, a2 = make('10000001', 'Duka la A/B'), make('10000002', 'Duka la A/B')
    make('10000003', 'Duka la A/B', 'active', first_used_at=now, expires_at=now + timedelta(days=1)); make('10000004', 'Duka la A/B', 'disabled')
    make('20000001', 'shop', site=s2.id, is_free=True); wait = make('20000002', 'shop', site=s2.id, ruijie_state='pending')
    make('20000003', 'shop', site=s2.id, ruijie_state='ok')
    make('30000001', 'online-payments'); sold = make('30000002', 'Duka la A/B'); make('30000003', A.GUEST_TRIAL_BATCH)
    db.session.add(Payment(tenant_id=T, reference='P1', phone='255712000001', package_name='Day', amount=Decimal(1000), validity_minutes=60, status='paid', voucher_id=sold.id))
    gift = make('30000004', 'Outage 1')
    out = Outage(tenant_id=T, starts_at=now, ends_at=now) if hasattr(Outage, 'starts_at') else Outage(tenant_id=T)
    db.session.add(out); db.session.flush(); db.session.add(OutageCredit(outage_id=out.id, voucher_id=a1.id, minutes=60, gift_voucher_id=gift.id))
    foreign = make('90000001', 'Duka la A/B', tenant=other.id, site=None)
    db.session.commit(); A1, A2, SOLD, FOREIGN, WAIT = a1.id, a2.id, sold.id, foreign.id, wait.id

def login(name):
    c = app.test_client(); r = c.get('/login'); c.post('/login', data={'username': name, 'password': 'password1', 'csrf_token': tok(r.text)}); return c
codes = lambda c, qs='': set(re.findall(r'<div class="code">(\d+)<', c.get('/vouchers/print' + qs).text))
c = login('owner')
assert codes(c) == {'10000001', '10000002', '20000001', '20000003'}                  # all, made whenever; none a customer has
assert codes(c, '?batch=Duka la A/B') == {'10000001', '10000002'}
assert codes(c, f'?ids={A2},{SOLD},{FOREIGN},{WAIT},junk') == {'10000002'}
assert codes(c, '?search=2000') == {'20000001', '20000003'}
page = html.unescape(c.get('/vouchers/print').text)
assert '1 codes are still being made' in page and 'Duka la A/B (2)' in page and 'Outage' not in page and 'print.pdf' in page, page
assert 'no unused vouchers to print' in c.get('/vouchers/print?batch=nothing').text
# the links that lead there
lst = c.get('/vouchers').text
assert 'href="/vouchers/print"' in lst and 'value="print"' in lst
assert f'/vouchers/print?ids={A1}' in c.get(f'/vouchers/{A1}').text and '/vouchers/print?ids' not in c.get(f'/vouchers/{SOLD}').text
r = c.post('/vouchers/bulk', data={'csrf_token': tok(lst), 'action': 'print', 'scope': 'ticked', 'ids': [A1, A2]})
assert r.status_code == 302 and html.unescape(r.headers['Location']).replace('%2C', ',').endswith(f'/vouchers/print?ids={A1},{A2}'), r.headers['Location']
r = c.post('/vouchers/bulk', data={'csrf_token': tok(lst), 'action': 'print', 'scope': 'all', 'batch': 'shop'})
assert r.headers['Location'].endswith('/vouchers/print?batch=shop')
# the PDF
built = []
real = voucher_pdf.build
voucher_pdf.build = lambda items, *a, **k: built.append([v.code for v in items]) or real(items, *a, **k)
r = c.get('/vouchers/print.pdf?batch=Duka la A/B')
assert r.mimetype == 'application/pdf' and r.data[:5] == b'%PDF-' and built[-1] == ['10000001', '10000002']
assert r.headers['Content-Disposition'] == 'attachment; filename=vouchers-duka-la-a-b.pdf', r.headers['Content-Disposition']
assert c.get('/vouchers/print.pdf?view=1').headers['Content-Disposition'].startswith('inline')
r = c.get('/vouchers/print.pdf?batch=nothing'); assert r.status_code == 302
c.get('/vouchers/print.pdf?batch=\u201c\U0001f6dc\u201d')                                  # an odd name in the address breaks nothing
# a partner (view only) doesn't print codes
assert login('partner').get('/vouchers/print').headers['Location'].endswith('/dashboard')
# the app
J = lambda r: r.get_json()
tk = J(app.test_client().post('/api/m/login', json={'username': 'owner', 'password': 'password1'}))['token']; H = {'Authorization': f'Bearer {tk}'}
m = app.test_client(); d = J(m.get('/api/m/vouchers/print', headers=H))
assert {b['name']: b['count'] for b in d['batches']} == {'Duka la A/B': 2, 'shop': 2}, d
r = m.get('/api/m/vouchers/print.pdf?batch=shop', headers=H); assert r.status_code == 200 and r.data[:5] == b'%PDF-' and built[-1] == ['20000001', '20000003']
assert m.get('/api/m/vouchers/print.pdf?batch=nothing', headers=H).status_code == 404
assert m.get('/api/m/vouchers/print.pdf').status_code == 401
pt = J(app.test_client().post('/api/m/login', json={'username': 'partner', 'password': 'password1'}))['token']
assert all(m.get(u, headers={'Authorization': f'Bearer {pt}'}).status_code == 403 for u in ('/api/m/vouchers/print', '/api/m/vouchers/print.pdf'))
# too many at once: the first ones, and it says so
A.PRINT_MOST = 2
assert codes(c) == {'10000001', '10000002'} and 'Only the first 2 are shown' in c.get('/vouchers/print').text
if len(sys.argv) > 2 and sys.argv[2] == 'sample':          # python tests/test_voucher_print.py x sample: a PDF to look at
    A.PRINT_MOST = 2000
    with app.app_context():
        for i in range(30): make(str(40000000 + i), 'sample', is_free=i == 3)
        db.session.commit()
    open(sys.argv[1], 'wb').write(c.get('/vouchers/print.pdf').data); open(sys.argv[1] + '.html', 'w').write(c.get('/vouchers/print').text)
print('VOUCHER PRINT OK')
