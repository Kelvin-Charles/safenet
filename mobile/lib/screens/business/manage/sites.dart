import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../../core/format.dart';
import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';
import 'equipment.dart';
import '../../../ui/page_bits.dart';
import 'mikrotik.dart';
import 'reyee.dart';
import '../../../ui/kit.dart';

/// Sites (money and who is online at each) and the health of every device.
class SitesScreen extends StatefulWidget {
  const SitesScreen({super.key});

  @override
  State<SitesScreen> createState() => _SitesScreenState();
}

class _SitesScreenState extends State<SitesScreen> {
  int key = 0;

  /// A site's name, place and the Wi-Fi guests join (the password goes in the QR code).
  Future<void> edit(Map? site) async {
    final done = await showSnSheet<bool>(context: context, isScrollControlled: true, builder: (_) => _SiteSheet(site: site));
    if (done != true || !mounted) return;
    final s = context.read<Session>();
    try {
      s.refresh(await s.api.get('/api/m/me'));
    } catch (_) {}
    if (mounted) setState(() => key++);
  }

  @override
  Widget build(BuildContext context) {
    final s = context.watch<Session>();
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Sites & devices')), actions: [
        if (s.can('packages'))
          SnIconButton(icon: const Icon(Icons.settings_input_antenna_rounded), tooltip: S.t('Set up equipment'), onPressed: () async {
            await openPage(context, const EquipmentScreen());
            if (mounted) setState(() => key++);
          }),
      ]),
      floatingActionButton: s.can('packages')
          ? SnFab(onPressed: () => edit(null), icon: const Icon(Icons.add_location_alt_outlined), label: Text(S.t('New site')))
          : null,
      body: Loader<Map<String, dynamic>>(
        reloadKey: key,
        load: () => s.api.get('/api/m/sites'),
        builder: (context, d, reload) {
          final devices = d['devices'] as List;
          final cur = d['currency'] as String;
          return RefreshIndicator(
            onRefresh: reload,
            child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 96), children: [
              for (final site in d['sites'] as List)
                Padding(
                  padding: const EdgeInsets.only(bottom: 10),
                  child: SnCard(
                    child: Padding(
                      padding: const EdgeInsets.all(14),
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Row(children: [
                          Container(
                            padding: const EdgeInsets.all(10),
                            decoration: BoxDecoration(color: Colors.indigo.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(12)),
                            child: const Icon(Icons.place_rounded, color: Colors.indigo),
                          ),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                              Text('${site['name']}', style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 16)),
                              if (site['kind'] != null) Text('${site['kind']}', style: Theme.of(context).textTheme.bodySmall),
                            ]),
                          ),
                          if (s.can('packages')) SnIconButton(icon: const Icon(Icons.edit_outlined), onPressed: () => edit(site as Map)),
                        ]),
                        const SizedBox(height: 12),
                        Row(children: [
                          _Fig(Icons.sensors_rounded, '${site['online']}', S.t('Online now'), kGood),
                          _Fig(Icons.today_rounded, compactMoney(site['today'] as num), S.t('Today'), kAccent),
                          _Fig(Icons.calendar_month_rounded, compactMoney(site['month'] as num), S.t('This month'), kGold),
                        ]),
                        const SizedBox(height: 4),
                        if (site['reyee'] == true && s.can('packages'))
                          Padding(
                            padding: const EdgeInsets.only(top: 8),
                            child: SnButton.icon(
                              variant: SnVariant.ghost,
                              size: SnSize.medium,
                              expand: true,
                              icon: const Icon(Icons.router_rounded, size: 18),
                              label: Text(S.t('Manage access points')),
                              onPressed: () => Navigator.push(
                                  context, MaterialPageRoute(builder: (_) => ReyeeScreen(siteId: site['id'] as int, siteName: '${site['name']}'))),
                            ),
                          ),
                        Align(
                          alignment: Alignment.centerRight,
                          child: SnButton(variant: SnVariant.ghost, size: SnSize.small,
                            onPressed: () => s.pickSite(site['id'] as int).then((_) {
                              if (context.mounted) Navigator.pop(context);
                            }),
                            child: Text(S.t('Show this site')),
                          ),
                        ),
                      ]),
                    ),
                  ),
                ),
              SectionTitle('${S.t('Devices')} (${devices.length})'),
              if (devices.isEmpty)
                SnCard(child: Column(children: [
                  EmptyView(icon: Icons.router_outlined, text: S.t('No devices connected yet.')),
                  if (s.can('packages'))
                    Padding(padding: const EdgeInsets.only(bottom: 20), child: SnButton(size: SnSize.medium, onPressed: () => openPage(context, const EquipmentScreen()), child: Text(S.t('Set up equipment')))),
                ]))
              else
                SnCard(
                  child: Column(children: [
                    for (final x in devices)
                      SnTile(
                        leading: Stack(children: [
                          const Icon(Icons.router_rounded, size: 30),
                          Positioned(
                            right: 0,
                            bottom: 0,
                            child: Container(
                              width: 11,
                              height: 11,
                              decoration: BoxDecoration(
                                color: x['state'] == 'online' ? kGood : x['state'] == 'degraded' ? kWarn : kBad,
                                border: Border.all(color: Theme.of(context).cardTheme.color ?? Colors.white, width: 2),
                              ),
                            ),
                          ),
                        ]),
                        onTap: x['mikrotik'] != null && s.can('packages')
                            ? () => Navigator.push(context, MaterialPageRoute(builder: (_) => MikrotikScreen(id: x['mikrotik'] as int, name: '${x['name']}')))
                            : null,
                        title: Text('${x['name']}', style: const TextStyle(fontWeight: FontWeight.w600)),
                        subtitle: Text([x['kind'], if (x['site'] != null) x['site'], x['last'] != null ? ago(x['last'] as String?) : S.t('never connected')].join(' · ')),
                        trailing: Pill(
                          x['state'] == 'online' ? S.t('Online') : x['state'] == 'degraded' ? S.t('Slow to report') : S.t('Offline'),
                          color: x['state'] == 'online' ? kGood : x['state'] == 'degraded' ? kWarn : kBad,
                        ),
                      ),
                  ]),
                ),
              const SizedBox(height: 8),
              Text(S.t('Totals today: {money}', {'money': money((d['sites'] as List).fold<num>(0, (a, x) => a + (x['today'] as num)), cur)}),
                  textAlign: TextAlign.center, style: Theme.of(context).textTheme.bodySmall),
            ]),
          );
        },
      ),
    );
  }
}

class _Fig extends StatelessWidget {
  const _Fig(this.icon, this.value, this.label, this.color);
  final IconData icon;
  final String value, label;
  final Color color;

  @override
  Widget build(BuildContext context) => Expanded(
        child: Container(
          margin: const EdgeInsets.only(right: 8),
          padding: const EdgeInsets.all(10),
          decoration: BoxDecoration(color: color.withValues(alpha: 0.08), borderRadius: BorderRadius.circular(12)),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(icon, size: 16, color: color),
            const SizedBox(height: 4),
            Text(value, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16)),
            Text(label, style: Theme.of(context).textTheme.labelSmall, maxLines: 1, overflow: TextOverflow.ellipsis),
          ]),
        ),
      );
}

class _SiteSheet extends StatefulWidget {
  const _SiteSheet({this.site});
  final Map? site;

  @override
  State<_SiteSheet> createState() => _SiteSheetState();
}

class _SiteSheetState extends State<_SiteSheet> {
  final name = TextEditingController(), location = TextEditingController(), wifi = TextEditingController(), password = TextEditingController();
  bool ready = false, busy = false;

  @override
  void initState() {
    super.initState();
    name.text = '${widget.site?['name'] ?? ''}';
    load();
  }

  @override
  void dispose() {
    for (final c in [name, location, wifi, password]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> load() async {
    if (widget.site == null) return setState(() => ready = true);
    final d = await attempt(context, () => context.read<Session>().api.get('/api/m/equipment'));
    if (!mounted) return;
    if (d == null) return Navigator.pop(context);
    final x = (d['sites'] as List).firstWhere((x) => x['id'] == widget.site!['id'], orElse: () => const {}) as Map;
    setState(() {
      location.text = '${x['location'] ?? ''}';
      wifi.text = '${x['wifi_name'] ?? ''}';
      password.text = '${x['wifi_password'] ?? ''}';
      ready = true;
    });
  }

  Future<void> save() async {
    setState(() => busy = true);
    final api = context.read<Session>().api;
    final ok = await attempt(context, () async {
      var id = widget.site?['id'];
      if (id == null) {
        final made = await api.post('/api/m/sites', {'name': name.text.trim()});
        id = made['id'];
        if (id == null) return made;
      }
      return api.post('/api/m/sites/$id/details', {'name': name.text.trim(), 'location': location.text.trim(), 'wifi_ssid': wifi.text.trim(), 'wifi_password': password.text});
    });
    if (!mounted) return;
    setState(() => busy = false);
    if (ok != null) Navigator.pop(context, true);
  }

  Future<void> remove() async {
    if (!await confirm(context, S.t('Delete {name}?', {'name': name.text}), yes: S.t('Delete'), danger: true) || !mounted) return;
    if (await send(context, '/api/m/sites/${widget.site!['id']}', null, true) && mounted) Navigator.pop(context, true);
  }

  @override
  Widget build(BuildContext context) => SingleChildScrollView(
        padding: EdgeInsets.fromLTRB(20, 0, 20, 20 + MediaQuery.of(context).viewInsets.bottom + MediaQuery.of(context).padding.bottom),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(widget.site == null ? S.t('New site') : S.t('Edit site'), style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
          const SizedBox(height: 14),
          if (!ready)
            const Padding(padding: EdgeInsets.all(40), child: Center(child: SnSpinner()))
          else ...[
            SnField(controller: name, autofocus: widget.site == null, textCapitalization: TextCapitalization.words, onChanged: (_) => setState(() {}), decoration: InputDecoration(labelText: S.t('Name'))),
            const SizedBox(height: 12),
            SnField(controller: location, textCapitalization: TextCapitalization.words, decoration: InputDecoration(labelText: S.t('Place'), hintText: S.t('e.g. Kariakoo, Dar es Salaam'))),
            const SizedBox(height: 12),
            SnField(controller: wifi, decoration: InputDecoration(labelText: S.t('Wi-Fi name guests join'), prefixIcon: const Icon(Icons.wifi_rounded))),
            const SizedBox(height: 12),
            SnField(controller: password, autocorrect: false, decoration: InputDecoration(labelText: S.t('Wi-Fi password'), helperText: S.t('Empty: an open Wi-Fi.'), prefixIcon: const Icon(Icons.lock_outline_rounded))),
            const SizedBox(height: 18),
            SnButton(loading: busy, onPressed: busy || name.text.trim().isEmpty ? null : save, child: Text(S.t('Save'))),
            if (widget.site != null) SnButton(variant: SnVariant.ghost, size: SnSize.medium, onPressed: busy ? null : remove, child: Text(S.t('Delete this site'), style: const TextStyle(color: kBad))),
          ],
        ]),
      );
}
