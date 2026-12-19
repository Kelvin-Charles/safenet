"""MikroTik RouterOS API (the binary one, TCP 8728) over SafeNet's VPN: read a router's state and change it.

Standard library only. The VPN encrypts the connection. Routers are far away (300 ms a round trip is normal), so
commands are sent together and their answers read as they come.
"""
import re
import socket
import time

PORT = 8728


class RouterError(Exception):
    """kind: 'unreachable' (no answer), 'refused' (API off), 'login' (SafeNet's user is missing or changed), 'said' (the router's words)."""
    def __init__(self, message, kind='said'):
        super().__init__(message)
        self.kind = kind


def _length(n):
    if n < 0x80:
        return bytes([n])
    if n < 0x4000:
        return (n | 0x8000).to_bytes(2, 'big')
    if n < 0x200000:
        return (n | 0xC00000).to_bytes(3, 'big')
    if n < 0x10000000:
        return (n | 0xE0000000).to_bytes(4, 'big')
    return b'\xf0' + n.to_bytes(4, 'big')


def sentence(words):
    out = b''
    for w in words:
        raw = w.encode('utf-8')
        out += _length(len(raw)) + raw
    return out + b'\0'


class Api:
    def __init__(self, host, user, password, port=PORT, timeout=8, total=20):
        self.deadline = time.monotonic() + total
        self.timeout = timeout
        self.buf = b''
        try:
            self.sock = socket.create_connection((host, port), timeout=timeout)
        except ConnectionRefusedError:
            raise RouterError('connection refused', 'refused') from None
        except OSError as e:
            raise RouterError(str(e) or 'no answer', 'unreachable') from None
        try:
            self.run('/login', name=user, password=password)
        except RouterError as e:
            self.close()
            raise e if e.kind != 'said' else RouterError(str(e), 'login') from None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _bytes(self, n):
        while len(self.buf) < n:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise RouterError('too slow', 'unreachable')
            try:
                self.sock.settimeout(min(self.timeout, left))
                chunk = self.sock.recv(65536)
            except OSError as e:
                raise RouterError(str(e) or 'no answer', 'unreachable') from None
            if not chunk:
                raise RouterError('connection closed', 'unreachable')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _word(self):
        first = self._bytes(1)[0]
        for mask, marker, more in ((0x80, 0, 0), (0xC0, 0x80, 1), (0xE0, 0xC0, 2), (0xF0, 0xE0, 3)):
            if first & mask == marker:
                n = int.from_bytes(bytes([first & ~mask & 0xFF]) + (self._bytes(more) if more else b''), 'big')
                break
        else:
            n = int.from_bytes(self._bytes(4), 'big')
        return self._bytes(n).decode('utf-8', 'replace') if n else ''

    def _sentence(self):
        words = []
        while True:
            w = self._word()
            if w:
                words.append(w)
            elif words:
                return words

    def batch(self, commands):
        """Send several commands (lists of words) at once. Returns, for each, its rows (dicts) or a RouterError."""
        if not commands:
            return []
        try:
            self.sock.settimeout(self.timeout)
            self.sock.sendall(b''.join(sentence(list(c) + [f'.tag={i}']) for i, c in enumerate(commands)))
        except OSError as e:
            raise RouterError(str(e) or 'no answer', 'unreachable') from None
        rows, errors, waiting = [[] for _ in commands], {}, set(range(len(commands)))
        while waiting:
            words = self._sentence()
            values = {}
            for w in words[1:]:
                key, _, value = (w[1:] if w.startswith('=') else w).partition('=')
                values[key] = value
            tag = values.pop('.tag', None)
            if words[0] == '!fatal':
                raise RouterError(' '.join(words[1:]) or 'connection closed', 'unreachable')
            if tag is None or not tag.isdigit() or int(tag) >= len(commands):
                continue
            i = int(tag)
            if words[0] == '!re':
                rows[i].append(values)
            elif words[0] == '!trap':
                errors.setdefault(i, RouterError(values.get('message') or 'refused'))
            elif words[0] == '!done':
                if values:
                    rows[i].append(values)          # =ret= of an add or a count
                waiting.discard(i)
        return [errors.get(i, rows[i]) for i in range(len(commands))]

    def run(self, command, *queries, **values):
        """One command; raises RouterError when the router refuses it. `_id` is RouterOS's .id; a_b becomes a-b."""
        words = [command]
        for k, v in values.items():
            words.append(f"={'.id' if k == '_id' else k.replace('_', '-')}={v}")
        out = self.batch([words + list(queries)])[0]
        if isinstance(out, RouterError):
            raise out
        return out


def seconds(text):
    """RouterOS's '1w2d3h4m5s' as seconds (None if it isn't one)."""
    found = re.findall(r'(\d+)(w|d|h|m|s)(?![a-z])', text or '')
    if not found:
        return None
    return sum(int(n) * {'w': 604800, 'd': 86400, 'h': 3600, 'm': 60, 's': 1}[u] for n, u in found)


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _true(value):
    return value in ('true', 'yes')


def read(api):
    """Everything SafeNet shows about a router. A part this router doesn't have (no Wi-Fi, no hotspot) comes back empty."""
    parts = api.batch([
        ['/system/resource/print'], ['/system/identity/print'], ['/system/health/print'], ['/system/routerboard/print'],
        ['/interface/print', '=.proplist=name,type,running,disabled,dynamic,rx-byte,tx-byte,comment'],
        ['/ip/hotspot/active/print', '=.proplist=user,address,mac-address,uptime,bytes-in,bytes-out,server'],
        ['/ip/hotspot/host/print', '=count-only='],
        ['/ip/hotspot/ip-binding/print', '?type=blocked'],
        ['/ip/route/print', '?dst-address=0.0.0.0/0', '?active=true'],
        ['/interface/wireless/print'], ['/interface/wifi/print'],
    ])
    if isinstance(parts[0], RouterError):
        raise parts[0]
    resource, identity, health, board, interfaces, active, hosts, blocked, routes, wireless, wifi = \
        [[] if isinstance(p, RouterError) else p for p in parts]
    r, b = (resource or [{}])[0], (board or [{}])[0]
    temp = None
    for h in health:                        # RouterOS 7: a row a sensor; before: one row with them all
        for key in ('cpu-temperature', 'temperature', 'board-temperature1'):
            value = h.get('value') if h.get('name') == key else h.get(key)
            temp = _int(value) if temp is None and value else temp
    names = {i.get('name') for i in interfaces}
    wan = None
    for route in routes:                    # "192.168.1.1%ether1", or the interface itself (pppoe-out1, lte1)
        for text in (route.get('immediate-gw', ''), route.get('gateway', ''), route.get('gateway-status', '')):
            for candidate in (text.rpartition('%')[2], text.rpartition(' ')[2]):
                if wan is None and candidate in names:
                    wan = candidate
    down = up = None
    if wan:
        speed = api.batch([['/interface/monitor-traffic', f'=interface={wan}', '=once=']])[0]
        if not isinstance(speed, RouterError) and speed:
            down, up = _int(speed[0].get('rx-bits-per-second')), _int(speed[0].get('tx-bits-per-second'))
    nets = []
    for w in wireless:
        if not _true(w.get('dynamic')) and w.get('mode', 'ap-bridge') in ('ap-bridge', 'bridge', 'wds-slave'):      # not a link to another router
            nets.append({'kind': 'wireless', 'iface': w.get('name', ''), 'name': w.get('ssid', ''), 'on': not _true(w.get('disabled')), 'band': w.get('band', '')})
    for w in wifi:
        if not _true(w.get('dynamic')) and w.get('configuration.mode', 'ap') == 'ap':
            nets.append({'kind': 'wifi', 'iface': w.get('name', ''), 'name': w.get('configuration.ssid', ''), 'on': not _true(w.get('disabled')),
                         'band': w.get('channel.band', '')})
    total_mem, free_mem = _int(r.get('total-memory')), _int(r.get('free-memory'))
    total_disk, free_disk = _int(r.get('total-hdd-space')), _int(r.get('free-hdd-space'))
    used = lambda total, free: round(100 * (total - free) / total) if total and free is not None else None
    return {
        'identity': (identity or [{}])[0].get('name', ''), 'model': r.get('board-name', ''), 'version': r.get('version', ''),
        'serial': b.get('serial-number', ''), 'uptime': seconds(r.get('uptime')), 'cpu': _int(r.get('cpu-load')),
        'memory': used(total_mem, free_mem), 'disk': used(total_disk, free_disk), 'temp': temp,
        'wan': wan, 'down_bps': down, 'up_bps': up,
        'guests': [{'user': a.get('user', ''), 'ip': a.get('address', ''), 'mac': a.get('mac-address', ''), 'seconds': seconds(a.get('uptime')),
                    'up': _int(a.get('bytes-in')) or 0, 'down': _int(a.get('bytes-out')) or 0} for a in active],
        'phones': _int(hosts[0].get('ret')) if hosts else None,
        'blocked': [{'mac': x.get('mac-address', ''), 'name': re.sub(r'^SafeNet:? ?', '', x.get('comment', ''))} for x in blocked if x.get('mac-address')],
        'ports': [{'name': i.get('name', ''), 'type': i.get('type', ''), 'up': _true(i.get('running')), 'off': _true(i.get('disabled')),
                   'down_bytes': _int(i.get('rx-byte')) or 0, 'up_bytes': _int(i.get('tx-byte')) or 0, 'note': i.get('comment', '')}
                  for i in interfaces if not _true(i.get('dynamic')) and i.get('type') != 'loopback'][:40],
        'wifi': nets,
    }


def reboot(api):
    try:
        api.run('/system/reboot')
    except RouterError as e:
        if e.kind != 'unreachable':          # it hangs up as it goes down: that is the restart
            raise


def kick(api, mac):
    """Log a phone out of the hotspot, and forget its cookie (or it would log itself in again). True if it was in."""
    sessions, cookies = api.batch([['/ip/hotspot/active/print', '=.proplist=.id', f'?mac-address={mac}'],
                                   ['/ip/hotspot/cookie/print', '=.proplist=.id', f'?mac-address={mac}']])
    if isinstance(sessions, RouterError):
        raise sessions
    for c in cookies if isinstance(cookies, list) else []:
        api.batch([['/ip/hotspot/cookie/remove', f"=.id={c['.id']}"]])
    for s in sessions:
        api.run('/ip/hotspot/active/remove', _id=s['.id'])
    return bool(sessions)


def block(api, mac, note=''):
    if not api.run('/ip/hotspot/ip-binding/print', f'?mac-address={mac}', '?type=blocked'):
        api.run('/ip/hotspot/ip-binding/add', mac_address=mac, type='blocked', comment=f'SafeNet: {note}' if note else 'SafeNet')
    kick(api, mac)


def unblock(api, mac):
    for x in api.run('/ip/hotspot/ip-binding/print', f'?mac-address={mac}', '?type=blocked'):
        api.run('/ip/hotspot/ip-binding/remove', _id=x['.id'])


def set_wifi(api, net, name, on):
    """Name and on/off of one of read()'s Wi-Fi networks."""
    path, key = ('/interface/wifi', 'configuration.ssid') if net['kind'] == 'wifi' else ('/interface/wireless', 'ssid')
    rows = api.run(f'{path}/print', f"?name={net['iface']}")
    if not rows:
        raise RouterError('no such Wi-Fi')
    words = [f'{path}/set', f"=.id={rows[0]['.id']}", f"=disabled={'no' if on else 'yes'}"]
    if name != net['name']:
        words.append(f'={key}={name}')
    out = api.batch([words])[0]
    if isinstance(out, RouterError):
        raise out
