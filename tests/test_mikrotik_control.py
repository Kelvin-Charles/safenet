"""MikroTik stats and control: SafeNet talks to the router's own API (a fake router here, speaking the same protocol on
a real socket), keeps what it says for the dashboards, and restarts it, logs phones out, blocks them, changes its Wi-Fi."""
import html, json, os, re, socket, sys, threading
from datetime import datetime, timedelta
os.environ.update(DB_PASSWORD='x', SECRET_KEY='k' * 40)
sys.path.insert(0, os.getcwd())
import config; config.Config.SQLALCHEMY_DATABASE_URI = 'sqlite://'
import routeros

# every length the protocol can write is read back the same
class Feed(routeros.Api):
    def __init__(self, raw): self.buf, self.deadline, self.timeout = raw, 1e18, 1
for n in (0, 1, 127, 128, 16383, 16384, 70000, 2097151, 2097152):
    f = Feed(routeros.sentence(['/x', 'a' * n] if n else ['/x']))
    assert f._sentence() == (['/x', 'a' * n] if n else ['/x']), n
assert routeros.seconds('1w2d3h4m5s') == 788645 and routeros.seconds('12m') == 720 and routeros.seconds('') is None and routeros.seconds('150ms') is None


class FakeRouter:
    """RouterOS 7's side of the API: login, print with ?name=value queries, add, set, remove, reboot, tags."""
    def __init__(self, password):
        self.password, self.log, self.rebooted = password, [], False
        self.active = [{'.id': '*1', 'user': '10825881', 'address': '10.5.50.7', 'mac-address': '06:5A:00:00:00:07', 'uptime': '1h2m3s', 'bytes-in': '1000', 'bytes-out': '5000000'},
                       {'.id': '*2', 'user': '99999999', 'address': '10.5.50.8', 'mac-address': '06:5A:00:00:00:08', 'uptime': '5m', 'bytes-in': '1', 'bytes-out': '2'}]
        self.cookies = [{'.id': '*9', 'mac-address': '06:5A:00:00:00:07'}]
        self.bindings = [{'.id': '*5', 'mac-address': '06:5A:00:00:00:01', 'type': 'bypassed'}]
        self.wifi = [{'.id': '*a', 'name': 'wifi1', 'configuration.ssid': 'Kisongo WiFi', 'disabled': 'false', 'configuration.mode': 'ap'},
                     {'.id': '*b', 'name': 'wifi2', 'configuration.ssid': 'Uplink', 'disabled': 'false', 'configuration.mode': 'station'}]
        self.tables = {
            '/system/resource': [{'uptime': '3d4h5m', 'version': '7.16 (stable)', 'cpu-load': '12', 'free-memory': '25', 'total-memory': '100', 'free-hdd-space': '90',
                                  'total-hdd-space': '100', 'board-name': 'hAP ax lite'}],
            '/system/identity': [{'name': 'MikroTik'}], '/system/health': [{'name': 'voltage', 'value': '24'}, {'name': 'cpu-temperature', 'value': '47'}],
            '/system/routerboard': [{'serial-number': 'HG1234'}],
            '/interface': [{'name': 'ether1', 'type': 'ether', 'running': 'true', 'disabled': 'false', 'rx-byte': '1000000', 'tx-byte': '2000', 'comment': 'Starlink é'},
                           {'name': 'ether2', 'type': 'ether', 'running': 'false', 'disabled': 'false', 'rx-byte': '0', 'tx-byte': '0'}],
            '/ip/hotspot/active': self.active, '/ip/hotspot/host': [{}] * 9, '/ip/hotspot/ip-binding': self.bindings, '/ip/hotspot/cookie': self.cookies,
            '/ip/route': [{'dst-address': '0.0.0.0/0', 'active': 'true', 'gateway': '192.168.1.1', 'immediate-gw': '192.168.1.1%ether1'}], '/interface/wifi': self.wifi}
        self.srv = socket.create_server(('127.0.0.1', 0)); self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            conn, _ = self.srv.accept()
            threading.Thread(target=self.talk, args=(conn,), daemon=True).start()

    def talk(self, conn):
        reader = routeros.Api.__new__(routeros.Api); reader.sock, reader.buf, reader.deadline, reader.timeout = conn, b'', 1e18, 5
        inside = False
        try:
            while True:
                words = reader._sentence()
                cmd, tag = words[0], next((w for w in words if w.startswith('.tag=')), None)
                vals = dict(w[1:].split('=', 1) for w in words[1:] if w.startswith('='))
                asks = dict(w[1:].split('=', 1) for w in words[1:] if w.startswith('?'))
                say = lambda *ws: conn.sendall(routeros.sentence([ws[0], *([tag] if tag else []), *ws[1:]]))
                if not inside:
                    inside = cmd == '/login' and vals == {'name': 'safenet', 'password': self.password}
                    if not inside:
                        say('!trap', '=message=invalid user name or password (6)')
                    say('!done'); continue
                path, _, verb = cmd.rpartition('/')
                if verb != 'print': self.log.append((cmd, {k: v for k, v in vals.items()}))
                table = self.tables.get(path)
                if cmd == '/system/reboot':
                    self.rebooted = True; conn.close(); return
                if cmd == '/interface/monitor-traffic':
                    say('!re', '=name=' + vals['interface'], '=rx-bits-per-second=12300000', '=tx-bits-per-second=800000'); say('!done')
                elif table is None:
                    say('!trap', '=message=no such command prefix'); say('!done')
                elif verb == 'print' and 'count-only' in vals:
                    say('!done', f'=ret={len(table)}')
                elif verb == 'print':
                    for row in [r for r in table if all(r.get(k) == v for k, v in asks.items())]:
                        say('!re', *[f'={k}={v}' for k, v in row.items()])
                    say('!done')
                elif verb == 'add':
                    table.append({'.id': f'*f{len(table)}', **vals}); say('!done', '=ret=*f')
                elif verb == 'remove':
                    table[:] = [r for r in table if r['.id'] != vals['.id']]; say('!done')
                elif verb == 'set':
                    next(r for r in table if r['.id'] == vals['.id']).update({k: v if k != 'disabled' else {'yes': 'true', 'no': 'false'}[v] for k, v in vals.items() if k != '.id'}); say('!done')
        except (routeros.RouterError, OSError):
            pass


import app as A
from app import app, db
import migrations
from models import Admin, Router, Site, Tenant, Voucher, VpnServer
from tenancy import tenant_sites
app.config.update(TESTING=True)
now = datetime.utcnow()
tok = lambda h: re.search(r'name="csrf_token"[^>]*value="([^"]+)"', h).group(1)
with app.app_context():
    db.create_all(); migrations.run()
    t = Tenant(name='Kisongo', slug='kisongo', status='active'); o = Tenant(name='Other', slug='other', status='active')
    db.session.add_all([t, o]); db.session.flush(); MAIN = tenant_sites(t.id)[0].id
    far = Site(tenant_id=t.id, name='Hostel'); db.session.add(far); db.session.flush()
    for name, tid, role, site in (('owner', t.id, 'owner', None), ('partner', t.id, 'viewer', MAIN), ('stranger', o.id, 'owner', None)):
        a = Admin(username=name, email=f'{name}@x.tz', tenant_id=tid, role=role, site_id=site, email_verified_at=now); a.set_password('password1'); db.session.add(a)
    R = Router(tenant_id=t.id, name='we_connect', site_id=MAIN, vendor='mikrotik', tunnel_ip='127.0.0.1', public_key='p1', private_key_enc=A.secretbox.encrypt('k'), last_handshake_at=now)
    R2 = Router(tenant_id=t.id, name='hostel', site_id=far.id, vendor='mikrotik', tunnel_ip='10.200.1.2', public_key='p2', private_key_enc=A.secretbox.encrypt('k'))
    db.session.add_all([R, R2, VpnServer(id=1, public_key='hub', listen_port=51820), Voucher(tenant_id=t.id, code='10825881', validity_minutes=60, status='active', expires_at=now - timedelta(minutes=1))])
    db.session.commit(); RID, RID2 = R.id, R2.id

def login(u):
    c = app.test_client(); r = c.get('/login'); c.post('/login', data={'username': u, 'password': 'password1', 'csrf_token': tok(r.text)}); return c
c = login('owner')
page = lambda url: html.unescape(c.get(url).text)

# not set up yet: the API is off; the page gives the lines to paste, with the router's own password
shut = socket.socket(); shut.bind(('127.0.0.1', 0)); routeros.PORT = shut.getsockname()[1]
real = routeros.Api.__init__
routeros.Api.__init__ = lambda self, h, u, p, port=None, timeout=2, total=5: real(self, h, u, p, routeros.PORT, timeout, total)
p = page(f'/routers/{RID}/manage')
assert 'not turned on for this router yet' in p and '/user add name=safenet group=safenet' in p and 'address=10.200.0.1/32' in p, p
with app.app_context():
    PW = A.secretbox.decrypt(db.session.get(Router, RID).api_password_enc)
    assert A._mikrotik_card(db.session.get(Router, RID))['setup']
assert PW in p and PW in page(f'/routers/{RID}/script') and len(PW) == 32
assert 'Turn on stats' in page('/dashboard')
# a wrong password (the router was reset): the same advice, and no crash
fake = FakeRouter('something else'); routeros.PORT = fake.port
assert 'not turned on' in page(f'/routers/{RID}/manage')

# set up: stats now, guests, ports, Wi-Fi (not the link to another router)
fake = FakeRouter(PW); routeros.PORT = fake.port
p = page(f'/routers/{RID}/manage')
for x in ('hAP ax lite', '12.3 Mbps', '800 kbps', '12%', '75%', '3d 4h', '47 °C', '10825881', 'Expired', '99999999', 'Kisongo WiFi', 'Starlink é', 'HG1234', '9 phones', 'internet on ether1'):
    assert x in p, x
assert 'Uplink' not in p and '06:5A:00:00:00:01' not in p            # a station link; a bypassed (not blocked) phone
with app.app_context():
    assert A._mikrotik_sync() == 1                                    # the minute's read; the other router isn't connected
    kept = json.loads(db.session.get(Router, RID).stats)
    assert kept['guests'] == 2 and kept['cpu'] == 12 and '06:5A' not in json.dumps(kept), kept
d = page('/dashboard')
assert 'hAP ax lite' in d and '12.3 Mbps' in d and f'/routers/{RID}/manage' in d

def do(**kw):
    return html.unescape(c.post(f'/routers/{RID}/manage', data={'csrf_token': tok(c.get(f'/routers/{RID}/manage').text), **kw}, follow_redirects=True).text)
assert c.post(f'/routers/{RID}/manage', data={'action': 'reboot'}).status_code in (302, 400) and not fake.rebooted      # no CSRF token
assert 'is logged out' in do(action='kick', mac='06:5a:00:00:00:07') and len(fake.active) == 1 and fake.cookies == []
assert 'was not logged in' in do(action='kick', mac='06:5a:00:00:00:07')
assert 'is blocked on this router' in do(action='block', mac='06-5A-00-00-00-08', name='Jirani; x"')
assert fake.active == [] and fake.bindings[-1]['mac-address'] == '06:5A:00:00:00:08' and fake.bindings[-1]['comment'] == 'SafeNet: Jirani x', fake.bindings
do(action='block', mac='06-5A-00-00-00-08'); assert len(fake.bindings) == 2                                              # once is enough
assert 'can join again' in do(action='unblock', mac='06:5a:00:00:00:08') and [b['type'] for b in fake.bindings] == ['bypassed']
assert 'MAC address' in do(action='kick', mac='nonsense')
assert 'Wi-Fi saved' in do(action='wifi', iface='wifi1', name='Kisongo 5G', enable='1') and fake.wifi[0]['configuration.ssid'] == 'Kisongo 5G'
assert 'is off' in do(action='wifi', iface='wifi1', name='Kisongo 5G') and fake.wifi[0]['disabled'] == 'true'
assert '1 to 32' in do(action='wifi', iface='wifi1', name='x' * 33)
assert c.post(f'/routers/{RID}/manage', data={'csrf_token': tok(c.get(f'/routers/{RID}/manage').text), 'action': 'wifi', 'iface': 'wifi2', 'name': 'Z'}).status_code == 404
assert fake.wifi[1]['configuration.ssid'] == 'Uplink'
assert 'Restarting the router' in do(action='reboot') and fake.rebooted

# only the business's own admins
for who, code in (('stranger', 404), ('partner', None)):
    x = login(who); r = x.get(f'/routers/{RID}/manage')
    assert r.status_code == code if code else r.status_code in (302, 403), (who, r.status_code)
assert PW not in login('partner').get('/dashboard').text

# the app
J = lambda r: r.get_json()
token = lambda u: {'Authorization': 'Bearer ' + J(app.test_client().post('/api/m/login', json={'username': u, 'password': 'password1'}))['token']}
m, H = app.test_client(), token('owner')
fake.active.append({'.id': '*3', 'user': '10825881', 'address': '10.5.50.7', 'mac-address': '06:5A:00:00:00:07', 'uptime': '1m', 'bytes-in': '1', 'bytes-out': '2'})
dash = J(m.get('/api/m/dashboard', headers=H))['mikrotiks']
assert [x['name'] for x in dash] == ['hostel', 'we_connect'] and dash[1]['stats']['down_bps'] == 12300000 and dash[0]['state'] == 'offline', dash
one = J(m.get(f'/api/m/routers/{RID}', headers=H))
assert one['data']['guests'][0]['state'] == 'expired' and one['error'] is None and PW not in json.dumps(one), one
assert 'logged out' in J(m.post(f'/api/m/routers/{RID}', headers=H, json={'action': 'kick', 'mac': '06:5a:00:00:00:07'}))['message'] and not fake.active
assert m.post(f'/api/m/routers/{RID}', headers=H, json={'action': 'kick', 'mac': ''}).status_code == 400
off = J(m.get(f'/api/m/routers/{RID2}', headers=H)); assert off['data'] is None and 'not connected' in off['error']
assert m.get(f'/api/m/routers/{RID}', headers=token('partner')).status_code == 403 and m.get(f'/api/m/routers/{RID}', headers=token('stranger')).status_code == 404
assert len(J(m.get('/api/m/dashboard', headers=token('partner')))['mikrotiks']) == 1            # only their site's router

# old stats aren't shown as now
with app.app_context():
    r = db.session.get(Router, RID); r.stats_at = datetime.utcnow() - timedelta(minutes=10); r.stats_error = 'unreachable'; db.session.commit()
    card = A._mikrotik_card(r); assert card['stats'] is None and not card['setup']
assert 'has not answered' in page('/dashboard')
fake.srv.close(); routeros.PORT = 1
with app.app_context():
    db.session.get(Router, RID).last_handshake_at = datetime.utcnow() - timedelta(hours=1); db.session.commit()
p = page(f'/routers/{RID}/manage'); assert 'not connected to SafeNet' in p and PW not in p          # only offline: no setup lines
print('MIKROTIK CONTROL OK')
