"""A project just made on Ruijie Cloud: a package left half-made doesn't block it for good, SafeNet tries again by itself,
and guests can't pay for a package whose codes Ruijie would refuse (MIDAD, 2026-12-20)."""
import json, os, sys, time
from decimal import Decimal
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40, CLICKPESA_CLIENT_ID='p', CLICKPESA_API_KEY='k', PAYMENT_NETWORKS='airtel')
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import clickpesa, ruijie
prompts = []
clickpesa.preview_ussd_push = lambda a, p, r, c=None: ['AIRTEL-MONEY']
clickpesa.initiate_ussd_push = lambda a, p, r, c=None: prompts.append(r) or {'id': 'TX', 'status': 'PROCESSING'}

# Ruijie Cloud, as far as packages go: a profile's name can be used once, and a new project refuses user groups
names, groups, synced, vouchers, mute = set(), [], [False], [], [False]


def fake_call(self, method, path, query=None, body=None, inner=None):
    if path == 'org/account/info': return {'account': 'a@x.tz'}
    if path == 'group/single/tree': return {'groups': [{'groupId': 77, 'name': 'Midad', 'type': 'BUILDING'}]}
    if path.startswith('intlSamProfile/create/'):
        if body['name'] in names or mute[0]: return {'code': 0, 'msg': 'OK.'}
        names.add(body['name']); return {'code': 0, 'authProfileId': f'pf{len(names)}'}
    if path.startswith('intl/usergroup/group/'):
        if not synced[0]: raise ruijie.RuijieError('Ruijie Cloud: Group has not been synchronized')
        groups.append({'id': len(groups) + 1, **body['list'][0]}); return {}
    if path.startswith('intl/usergroup/list/'): return {'data': list(groups)}
    if path.startswith('open/auth/voucher/customerCreate/'): vouchers.append(path.rsplit('/', 1)[1]); return {}
    raise AssertionError(path)


ruijie.Cloud.call = fake_call
import app as appmod
appmod.send_sms_async = lambda *a, **k: None
from app import app, db
import migrations
from models import Tenant, Package, Payment, Voucher, Site
from tenancy import tenant_sites
app.config.update(TESTING=True)
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='Midad', slug='midad', status='active'); db.session.add(t); db.session.flush(); TID = t.id
    site = tenant_sites(TID)[0]; SID = site.id
    site.ruijie_cloud_url, site.ruijie_appid, site.ruijie_secret_enc, site.ruijie_group_id = 'https://cloud-eu.ruijienetworks.com', 'open1', 'x', '77'
    db.session.add(Package(tenant_id=TID, name='Bronze', price=Decimal(500), validity_minutes=480, is_active=True, show_on_portal=True))
    db.session.add(Voucher(tenant_id=TID, site_id=SID, code='28857231', validity_minutes=480, status='unused', batch='b', price=Decimal(500)))
    db.session.commit()
    PID = Package.query.filter_by(tenant_id=TID).one().id
    appmod._ruijie_cloud = lambda s: ruijie.Cloud(s.ruijie_cloud_url, s.ruijie_appid, 'shh')
    tenant = lambda: db.session.get(Tenant, TID)
    buy = lambda: appmod._start_purchase(tenant(), SID, db.session.get(Package, PID), '0682000111', nas='guest-app')

    def later():        # the next try is due
        s = db.session.get(Site, SID); s.ruijie_packages = json.dumps({**json.loads(s.ruijie_packages or '{}'), 'tried_at': 0}); db.session.commit()

    # the new project refuses: the profile's name is now used, but there is no package
    appmod._ruijie_push_due()
    assert names == {'SafeNet 8 hours'} and not groups, (names, groups)
    assert Voucher.query.filter_by(code='28857231').one().ruijie_state == 'failed'
    # nothing is sold, and no PIN prompt goes out
    assert appmod._guest_packages(tenant(), SID) == []
    payment, error, status = buy()
    assert payment is None and status == 503 and "isn't ready" in error and not prompts and Payment.query.count() == 0
    # not tried again straight away (Ruijie allows 5,000 requests a day)
    synced[0] = True
    appmod._ruijie_push_due(); assert not groups
    # Ruijie gives no profile and no reason: the owner and the log see what it said
    mute[0] = True; later(); appmod._ruijie_push_due()
    said = json.loads(db.session.get(Site, SID).ruijie_packages)['create_error']
    assert 'made no package profile (OK.; fields: code, msg)' in said, said
    # then it is made, under another name, by itself; the printed code goes to Ruijie unchanged
    mute[0] = False; later(); appmod._ruijie_push_due()
    assert [g['timePeriod'] for g in groups] == [480] and groups[0]['name'].startswith('SafeNet 8 hours ')
    assert vouchers == ['28857231'] and Voucher.query.filter_by(code='28857231').one().ruijie_state == 'ok'
    # and it is sold
    assert [p['id'] for p in appmod._guest_packages(tenant(), SID)] == [PID]
    payment, error, _ = buy(); assert payment is not None and len(prompts) == 1, error
    # two workers at once: the second finds the package there and makes no twin
    ruijie.Cloud('https://cloud-eu.ruijienetworks.com', 'open1', 'shh').create_package('77', 'SafeNet 8 hours', 480)
    assert len(groups) == 1
print('ok')
