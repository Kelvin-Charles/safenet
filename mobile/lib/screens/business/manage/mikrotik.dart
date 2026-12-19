import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../../core/format.dart';
import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/form_bits.dart';
import '../../../ui/kit.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';
import '../web_page.dart';

/// 12300000 -> "12.3 Mbps"
String bitrate(num? bps) => bps == null ? '–' : bps >= 1e6 ? '${(bps / 1e6).toStringAsFixed(1)} Mbps' : '${(bps / 1e3).round()} kbps';

/// 273900 -> "3d 4h"
String uptime(num? seconds) {
  if (seconds == null) return '–';
  final s = seconds.toInt(), d = s ~/ 86400, h = s % 86400 ~/ 3600, m = s % 3600 ~/ 60;
  return d > 0 ? '${d}d ${h}h' : h > 0 ? '${h}h ${m}m' : '${m}m';
}

/// A MikroTik on the home screen: what it last said (read every minute by SafeNet).
class MikrotikCard extends StatelessWidget {
  const MikrotikCard({super.key, required this.router, this.onDone});
  final Map router;
  final VoidCallback? onDone;

  @override
  Widget build(BuildContext context) {
    final admin = context.read<Session>().can('packages');
    final st = router['stats'] as Map?, online = router['state'] == 'online';
    return SnCard(
      margin: const EdgeInsets.only(bottom: 10),
      child: SnTile(
        leading: Icon(Icons.router_rounded, size: 30, color: online ? kGood : kBad),
        title: Text('${router['name']}', style: const TextStyle(fontWeight: FontWeight.w700)),
        subtitle: Text(st != null
            ? [
                S.t('{n} guests', {'n': st['guests']}),
                '↓ ${bitrate(st['down_bps'] as num?)}  ↑ ${bitrate(st['up_bps'] as num?)}',
                if (st['cpu'] != null) 'CPU ${st['cpu']}%',
                S.t('on for {time}', {'time': uptime(st['uptime'] as num?)}),
              ].join(' · ')
            : !online
                ? (router['last'] != null ? S.t('last seen {time}', {'time': when(router['last'] as String?)}) : S.t('Offline'))
                : router['setup'] == true
                    ? S.t('Connected. Tap to turn on stats and control.')
                    : S.t('Connected, but it has not answered for a few minutes.')),
        trailing: admin ? const Icon(Icons.chevron_right_rounded) : null,
        onTap: admin
            ? () => Navigator.push(context, MaterialPageRoute(builder: (_) => MikrotikScreen(id: router['id'] as int, name: '${router['name']}')))
                .then((_) => onDone?.call())
            : null,
      ),
    );
  }
}

/// A MikroTik's stats, read now, and its controls.
class MikrotikScreen extends StatefulWidget {
  const MikrotikScreen({super.key, required this.id, required this.name});
  final int id;
  final String name;

  @override
  State<MikrotikScreen> createState() => _MikrotikScreenState();
}

class _MikrotikScreenState extends State<MikrotikScreen> {
  final mac = TextEditingController(), note = TextEditingController();
  bool busy = false;

  @override
  void dispose() {
    mac.dispose();
    note.dispose();
    super.dispose();
  }

  Future<bool> act(Map<String, dynamic> body, Future<void> Function()? reload, {String? ask, String? yes}) async {
    if (busy) return false;
    if (ask != null && !await confirm(context, ask, yes: yes, danger: true)) return false;
    if (!mounted) return false;
    setState(() => busy = true);
    final r = await attempt(context, () => context.read<Session>().api.post('/api/m/routers/${widget.id}', body));
    if (r != null && mounted) toast(context, '${r['message']}');
    if (r != null && reload != null && mounted) await reload();
    if (mounted) setState(() => busy = false);
    return r != null;
  }

  @override
  Widget build(BuildContext context) {
    final s = context.watch<Session>();
    final small = Theme.of(context).textTheme.bodySmall;
    return Scaffold(
      appBar: SnAppBar(title: Text(widget.name)),
      body: Loader<Map<String, dynamic>>(
        load: () => s.api.get('/api/m/routers/${widget.id}'),
        builder: (context, d, reload) {
          final x = d['data'] as Map?, router = d['router'] as Map;
          if (x == null) {
            return RefreshIndicator(
              onRefresh: reload,
              child: ListView(padding: const EdgeInsets.all(16), children: [
                SnCard(
                  child: Padding(
                    padding: const EdgeInsets.all(16),
                    child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                      const Icon(Icons.router_rounded, size: 44, color: kWarn),
                      const SizedBox(height: 10),
                      Text('${d['error']}', textAlign: TextAlign.center),
                      const SizedBox(height: 14),
                      if (router['setup'] == true)
                        SnButton(
                          onPressed: () async {
                            await openWeb(context, S.t('Turn on stats and control'), '/routers/${widget.id}/manage');
                            if (mounted) await reload();
                          },
                          child: Text(S.t('Turn on stats and control')),
                        ),
                      const SizedBox(height: 8),
                      SnButton(variant: SnVariant.ghost, onPressed: reload, child: Text(S.t('Try again'))),
                    ]),
                  ),
                ),
              ]),
            );
          }
          final guests = (x['guests'] as List).cast<Map>(), wifi = (x['wifi'] as List).cast<Map>();
          final blocked = (x['blocked'] as List).cast<Map>(), ports = (x['ports'] as List).cast<Map>();
          percent(Object? v) => v == null ? '–' : '$v%';
          hot(Object? v) => v is num && v >= 90 ? kBad : v is num && v >= 70 ? kWarn : kGood;
          return RefreshIndicator(
            onRefresh: reload,
            child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 32), children: [
              if (busy) const Padding(padding: EdgeInsets.only(bottom: 8), child: SnProgressBar()),
              Text([x['model'], 'RouterOS ${x['version']}'].where((v) => '$v'.isNotEmpty).join(' · '), style: small),
              const SizedBox(height: 10),
              GridView.count(
                crossAxisCount: 2,
                shrinkWrap: true,
                physics: const NeverScrollableScrollPhysics(),
                mainAxisSpacing: 12,
                crossAxisSpacing: 12,
                childAspectRatio: 1.05,
                children: [
                  StatTile(icon: Icons.people_rounded, label: S.t('Guests'), value: '${guests.length}', color: kGood),
                  StatTile(icon: Icons.timelapse_rounded, label: S.t('Running for'), value: uptime(x['uptime'] as num?), color: Colors.indigo),
                  StatTile(icon: Icons.south_rounded, label: S.t('Download'), value: bitrate(x['down_bps'] as num?), color: kAccent),
                  StatTile(icon: Icons.north_rounded, label: S.t('Upload'), value: bitrate(x['up_bps'] as num?), color: Colors.teal),
                  StatTile(icon: Icons.memory_rounded, label: S.t('Processor'), value: percent(x['cpu']), color: hot(x['cpu'])),
                  StatTile(icon: Icons.storage_rounded, label: S.t('Memory'), value: percent(x['memory']), color: hot(x['memory'])),
                ],
              ),
              const SizedBox(height: 12),
              SnButton.icon(
                variant: SnVariant.danger,
                size: SnSize.medium,
                icon: const Icon(Icons.restart_alt_rounded, size: 18),
                label: Text(S.t('Restart router')),
                onPressed: busy
                    ? null
                    : () => act({'action': 'reboot'}, null,
                        ask: S.t('Restart {name}? Guests drop off for about 2 minutes.', {'name': widget.name}), yes: S.t('Restart')),
              ),
              SectionTitle('${S.t('Logged in now')} (${guests.length})'),
              if (guests.isEmpty) SnCard(child: EmptyView(icon: Icons.people_outline_rounded, text: S.t('Nobody is logged in right now.'))),
              for (final g in guests)
                SnCard(
                  margin: const EdgeInsets.only(bottom: 8),
                  child: SnTile(
                    title: Wrap(spacing: 8, runSpacing: 4, children: [
                      Text('${g['user']}', style: const TextStyle(fontWeight: FontWeight.w700, fontFamily: 'monospace')),
                      if (g['state'] == 'expired' || g['state'] == 'disabled') Pill(stateLabel(g['state'] as String?), color: kBad),
                    ]),
                    subtitle: Text([
                      '${g['mac']}'.toUpperCase(),
                      uptime(g['seconds'] as num?),
                      bytes((g['down'] as num) + (g['up'] as num)),
                    ].join(' · ')),
                    trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                      SnIconButton(
                        icon: const Icon(Icons.logout_rounded, size: 20),
                        tooltip: S.t('Log out'),
                        onPressed: busy ? null : () => act({'action': 'kick', 'mac': g['mac']}, reload, ask: S.t('Log this phone out?'), yes: S.t('Log out')),
                      ),
                      SnIconButton(
                        icon: const Icon(Icons.block_rounded, size: 20, color: kBad),
                        tooltip: S.t('Block'),
                        onPressed: busy
                            ? null
                            : () => act({'action': 'block', 'mac': g['mac']}, reload,
                                ask: S.t('Block this phone? It cannot join this Wi-Fi until you unblock it.'), yes: S.t('Block')),
                      ),
                    ]),
                  ),
                ),
              if (wifi.isNotEmpty) SectionTitle(S.t('Wi-Fi')),
              for (final w in wifi)
                SnCard(
                  margin: const EdgeInsets.only(bottom: 10),
                  child: SnTile(
                    leading: Icon(w['on'] == true ? Icons.wifi_rounded : Icons.wifi_off_rounded, color: w['on'] == true ? kAccent : Colors.grey),
                    title: Text('${w['name']}', style: const TextStyle(fontWeight: FontWeight.w700)),
                    subtitle: Text([w['on'] == true ? S.t('On') : S.t('Off'), w['iface']].join(' · ')),
                    trailing: const Icon(Icons.edit_outlined, size: 20),
                    onTap: busy
                        ? null
                        : () async {
                            final change = await showSnSheet<Map<String, dynamic>>(context: context, isScrollControlled: true, builder: (_) => _WifiSheet(net: w));
                            if (change == null || !mounted) return;
                            await act(change, reload, ask: change['enable'] == true ? null : S.t('Turn this Wi-Fi off? Everyone on it loses the internet.'), yes: S.t('Turn off'));
                          },
                  ),
                ),
              SectionTitle(S.t('Blocked phones')),
              if (blocked.isNotEmpty)
                SnCard(
                  margin: const EdgeInsets.only(bottom: 10),
                  child: Column(children: [
                    for (final b in blocked)
                      SnTile(
                        title: Text('${b['mac']}'.toUpperCase(), style: const TextStyle(fontFamily: 'monospace')),
                        subtitle: '${b['name'] ?? ''}'.isEmpty ? null : Text('${b['name']}'),
                        trailing: SnButton(
                          variant: SnVariant.ghost,
                          size: SnSize.small,
                          onPressed: busy ? null : () => act({'action': 'unblock', 'mac': b['mac']}, reload),
                          child: Text(S.t('Unblock')),
                        ),
                      ),
                  ]),
                ),
              FieldGroup(children: [
                SnField(controller: mac, autocorrect: false, decoration: InputDecoration(labelText: S.t('Phone MAC address'), hintText: '8e:4a:3b:ef:71:6c')),
                SnField(controller: note, decoration: InputDecoration(labelText: S.t('Note (optional)'))),
                SnButton(
                  variant: SnVariant.danger,
                  size: SnSize.medium,
                  onPressed: busy
                      ? null
                      : () async {
                          if (await act({'action': 'block', 'mac': mac.text.trim(), 'name': note.text.trim()}, reload)) {
                            mac.clear();
                            note.clear();
                          }
                        },
                  child: Text(S.t('Block')),
                ),
              ]),
              SectionTitle(S.t('Ports and connections')),
              SnCard(
                child: Column(children: [
                  for (final p in ports)
                    SnTile(
                      dense: true,
                      leading: Icon(Icons.settings_ethernet_rounded, size: 20, color: p['up'] == true ? kGood : Colors.grey),
                      title: Text(p['name'] == x['wan'] ? '${p['name']} · ${S.t('Internet')}' : '${p['name']}'),
                      subtitle: Text('↓ ${bytes(p['down_bytes'] as num)} · ↑ ${bytes(p['up_bytes'] as num)}'),
                      trailing: Text(p['off'] == true ? S.t('Off') : p['up'] == true ? S.t('Connected') : S.t('Nothing connected'), style: small),
                    ),
                ]),
              ),
            ]),
          );
        },
      ),
    );
  }
}

class _WifiSheet extends StatefulWidget {
  const _WifiSheet({required this.net});
  final Map net;

  @override
  State<_WifiSheet> createState() => _WifiSheetState();
}

class _WifiSheetState extends State<_WifiSheet> {
  late final name = TextEditingController(text: '${widget.net['name']}');
  late bool on = widget.net['on'] == true;

  @override
  void dispose() {
    name.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Padding(
        padding: EdgeInsets.only(bottom: MediaQuery.of(context).viewInsets.bottom),
        child: SafeArea(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 20),
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              SnField(controller: name, maxLength: 32, decoration: InputDecoration(labelText: S.t('Wi-Fi name'), prefixIcon: const Icon(Icons.wifi_rounded))),
              const SizedBox(height: 12),
              SnSelect<bool>(
                label: S.t('Wi-Fi'),
                value: on,
                items: {true: S.t('On'), false: S.t('Off')},
                onChanged: (v) => setState(() => on = v),
              ),
              const SizedBox(height: 16),
              SnButton(
                onPressed: () => Navigator.pop(context, <String, dynamic>{'action': 'wifi', 'iface': widget.net['iface'], 'name': name.text.trim(), 'enable': on}),
                child: Text(S.t('Save Wi-Fi')),
              ),
            ]),
          ),
        ),
      );
}
