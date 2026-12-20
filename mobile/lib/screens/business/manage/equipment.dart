import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:share_plus/share_plus.dart';

import '../../../core/api.dart';
import '../../../core/format.dart';
import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/form_bits.dart';
import '../../../ui/kit.dart';
import '../../../ui/page_bits.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';
import 'guides.dart';
import 'mikrotik.dart';
import 'reyee.dart';

IconData _kindIcon(String id) => switch (id) {
      'omada' => Icons.wifi_tethering_rounded,
      'reyee' => Icons.cell_tower_rounded,
      'unifi' => Icons.album_rounded,
      'wifidog' => Icons.settings_input_antenna_rounded,
      _ => Icons.sensors_rounded,
    };

/// Connected, or only switched on with nothing heard yet.
Widget _onPill(Map k) => k.containsKey('seen') && k['seen'] == null ? Pill(S.t('No device yet'), color: kWarn) : Pill(S.t('Connected'), color: kGood);

/// The Wi-Fi equipment of each site, and the business's routers, gateway boxes and RADIUS clients.
class EquipmentScreen extends StatefulWidget {
  const EquipmentScreen({super.key, this.site});
  final int? site;

  @override
  State<EquipmentScreen> createState() => _EquipmentScreenState();
}

class _EquipmentScreenState extends State<EquipmentScreen> {
  late int? site = widget.site ?? context.read<Session>().api.siteId;
  int key = 0;

  Future<void> go(Widget page) async {
    await openPage(context, page);
    if (mounted) setState(() => key++);
  }

  Future<void> addRouter(Map d, String vendor) async {
    final r = await _askName(context, S.t(vendor == 'mikrotik' ? 'New MikroTik router' : 'New router'), S.t('e.g. Main router'), d['sites'] as List, site);
    if (r == null || !mounted) return;
    final made = await attempt(context, () => context.read<Session>().api.post('/api/m/routers', {'name': r.$1, 'site_id': r.$2, 'vendor': vendor}));
    if (made != null && mounted) await go(RouterSetupScreen(id: made['id'] as int, name: r.$1));
  }

  Future<void> addGateway(Map d) async {
    final r = await _askName(context, S.t('New gateway box'), S.t('e.g. Shop gateway'), d['sites'] as List, site);
    if (r == null || !mounted) return;
    final made = await attempt(context, () => context.read<Session>().api.post('/api/m/gateways', {'name': r.$1, 'site_id': r.$2}));
    if (made == null || !mounted) return;
    await showSnSheet<void>(
      context: context,
      isScrollControlled: true,
      isDismissible: false,
      builder: (c) => SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 20),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Text('${made['name']}', style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
            const SizedBox(height: 10),
            SnNotice(S.t('Copy the key now. It is shown only this once.'), color: kWarn, icon: Icons.key_rounded),
            const SizedBox(height: 14),
            Text(S.t('Put these lines in {file} on the box:', {'file': made['file']}), style: const TextStyle(height: 1.4)),
            const SizedBox(height: 8),
            CodeBox('${made['text']}'),
            const SizedBox(height: 14),
            Text(S.t('Then restart it:')),
            const SizedBox(height: 8),
            CodeBox('${made['restart']}'),
            const SizedBox(height: 18),
            SnButton(onPressed: () => Navigator.pop(c), child: Text(S.t('I have copied it'))),
          ]),
        ),
      ),
    );
    if (mounted) setState(() => key++);
  }

  Future<void> add(Map d) async {
    final what = await showSnSheet<String>(
      context: context,
      isScrollControlled: true,
      builder: (c) => SafeArea(
        child: ListView(shrinkWrap: true, padding: const EdgeInsets.fromLTRB(16, 0, 16, 12), children: [
          Padding(padding: const EdgeInsets.fromLTRB(4, 0, 4, 12), child: Text(S.t('What do you want to add?'), style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800))),
          for (final o in [
            ('mikrotik', Icons.router_rounded, S.t('MikroTik router'), S.t('Login page, vouchers, stats and control')),
            ('other', Icons.device_hub_rounded, S.t('Another router with WireGuard'), S.t('Joins SafeNet through a private tunnel')),
            ('gateway', Icons.dns_rounded, S.t('SafeNet gateway box'), S.t('A small computer between your internet and the Wi-Fi')),
            ('client', Icons.lan_rounded, S.t('RADIUS client'), S.t('Equipment with its own fixed internet address')),
          ])
            SnCard(
              margin: const EdgeInsets.only(bottom: 10),
              onTap: () => Navigator.pop(c, o.$1),
              child: SnTile(leading: SnBadge(o.$2), title: Text(o.$3), subtitle: Text(o.$4), trailing: const Icon(Icons.chevron_right_rounded)),
            ),
        ]),
      ),
    );
    if (what == null || !mounted) return;
    switch (what) {
      case 'gateway':
        await addGateway(d);
      case 'client':
        await go(RadiusClientScreen(vendors: d['vendors'] as List));
      default:
        await addRouter(d, what);
    }
  }

  Future<void> routerMenu(Map r) async {
    final s = context.read<Session>();
    final what = await _menu(context, '${r['name']}', [
      if (r['mikrotik'] == true) ('manage', Icons.insights_rounded, S.t('Stats and control'), null),
      ('setup', Icons.terminal_rounded, S.t('Set-up script'), null),
      ('toggle', Icons.power_settings_new_rounded, r['on'] == true ? S.t('Switch off') : S.t('Switch on'), null),
      ('delete', Icons.delete_outline_rounded, S.t('Delete'), kBad),
    ]);
    if (what == null || !mounted) return;
    switch (what) {
      case 'manage':
        return go(MikrotikScreen(id: r['id'] as int, name: '${r['name']}'));
      case 'setup':
        return go(RouterSetupScreen(id: r['id'] as int, name: '${r['name']}'));
      case 'toggle':
        if (r['on'] == true && !await confirm(context, S.t('Switch {name} off? Its guests can no longer log in.', {'name': r['name']}), yes: S.t('Switch off'), danger: true)) return;
        if (mounted) await send(context, '/api/m/routers/${r['id']}/toggle');
      case 'delete':
        if (!await confirm(context, S.t('Delete {name}? Its guests can no longer log in.', {'name': r['name']}), yes: S.t('Delete'), danger: true)) return;
        if (mounted) await send(context, '/api/m/routers/${r['id']}', null, true);
    }
    if (mounted && s.kind != Kind.none) setState(() => key++);
  }

  Future<void> gatewayMenu(Map g) async {
    final what = await _menu(context, '${g['name']}', [
      if (g['on'] == true) ('revoke', Icons.key_off_rounded, S.t('Stop its key'), null),
      ('delete', Icons.delete_outline_rounded, S.t('Delete'), kBad),
    ]);
    if (what == null || !mounted) return;
    if (!await confirm(context, S.t('Guests behind {name} can no longer log in.', {'name': g['name']}), yes: what == 'delete' ? S.t('Delete') : S.t('Stop its key'), danger: true) || !mounted) return;
    what == 'delete' ? await send(context, '/api/m/gateways/${g['id']}', null, true) : await send(context, '/api/m/gateways/${g['id']}/revoke');
    if (mounted) setState(() => key++);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('Equipment')), actions: [
          SnIconButton(icon: const Icon(Icons.menu_book_rounded), tooltip: S.t('Setup guides'), onPressed: () => openPage(context, const GuidesScreen())),
        ]),
        body: Loader<Map<String, dynamic>>(
          reloadKey: key,
          load: () => context.read<Session>().api.get('/api/m/equipment'),
          builder: (context, d, reload) {
            final sites = (d['sites'] as List).cast<Map>();
            final at = sites.where((x) => x['id'] == site).firstOrNull ?? sites.first;
            final kinds = (at['kinds'] as List).cast<Map>().toList()..sort((a, b) => (b['on'] == true ? 1 : 0) - (a['on'] == true ? 1 : 0));
            final routers = (d['routers'] as List).cast<Map>(), gateways = (d['gateways'] as List).cast<Map>(), clients = (d['clients'] as List).cast<Map>();
            return RefreshIndicator(
              onRefresh: reload,
              child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 32), children: [
                if (sites.length > 1)
                  SizedBox(
                    height: 44,
                    child: ListView(scrollDirection: Axis.horizontal, children: [
                      for (final x in sites)
                        Padding(padding: const EdgeInsets.only(right: 8), child: SnChip(label: Text('${x['name']}'), selected: x['id'] == at['id'], onSelected: (_) => setState(() => site = x['id'] as int))),
                    ]),
                  ),
                SectionTitle(S.t('Wi-Fi at {site}', {'site': at['name']})),
                SnCard(
                  child: Column(children: [
                    for (final k in kinds)
                      SnTile(
                        leading: SnBadge(_kindIcon('${k['id']}'), color: k['error'] != null ? kBad : k['on'] == true ? kGood : Colors.blueGrey),
                        title: Text('${k['name']}'),
                        subtitle: Text('${k['status'] ?? k['models']}', maxLines: 1, overflow: TextOverflow.ellipsis),
                        trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                          if (k['error'] != null) Pill(S.t('Problem'), color: kBad) else if (k['on'] == true) _onPill(k) else if (k['waiting'] == true) Pill(S.t('Waiting'), color: kWarn) else Text(S.t('Set up'), style: TextStyle(color: Sn.brand(context), fontWeight: FontWeight.w700, fontSize: 13)),
                          const Icon(Icons.chevron_right_rounded),
                        ]),
                        onTap: () => go(KindScreen(site: at['id'] as int, kind: '${k['id']}', name: '${k['name']}')),
                      ),
                  ]),
                ),
                SectionTitle(S.t('Routers and gateways'),
                    trailing: SnButton.icon(variant: SnVariant.ghost, size: SnSize.small, onPressed: () => add(d), icon: const Icon(Icons.add_rounded), label: Text(S.t('Add')))),
                SnCard(
                  child: routers.isEmpty && gateways.isEmpty && clients.isEmpty
                      ? EmptyView(icon: Icons.router_outlined, text: S.t('Add your MikroTik or another router here.'))
                      : Column(children: [
                          for (final r in routers)
                            _device(r, r['mikrotik'] == true ? 'MikroTik' : S.t('Router'), Icons.router_rounded, () => routerMenu(r)),
                          for (final g in gateways) _device(g, S.t('Gateway box'), Icons.dns_rounded, () => gatewayMenu(g)),
                          for (final n in clients)
                            SnTile(
                              leading: SnBadge(Icons.lan_rounded, color: n['on'] == true ? kAccent : Colors.blueGrey),
                              title: Text('${n['name']}'),
                              subtitle: Text([S.t('RADIUS client'), n['ip'], if (n['site'] != null) n['site']].join(' · ')),
                              trailing: const Icon(Icons.chevron_right_rounded),
                              onTap: () => go(RadiusClientScreen(id: n['id'] as int, vendors: d['vendors'] as List)),
                            ),
                        ]),
                ),
              ]),
            );
          },
        ),
      );

  Widget _device(Map x, String kind, IconData icon, VoidCallback onTap) {
    final (label, color) = switch (x['state']) {
      'online' => (S.t('Online'), kGood),
      'degraded' => (S.t('Slow to report'), kWarn),
      'off' => (S.t('Off'), Colors.grey),
      _ => (S.t('Offline'), kBad),
    };
    return SnTile(
      leading: SnBadge(icon, color: color),
      title: Text('${x['name']}'),
      subtitle: Text([kind, if (x['site'] != null) x['site'], x['last'] != null ? ago(x['last'] as String?) : S.t('never connected')].join(' · ')),
      trailing: Pill(label, color: color),
      onTap: onTap,
    );
  }
}

Future<String?> _menu(BuildContext context, String title, List<(String, IconData, String, Color?)> items) => showSnSheet<String>(
      context: context,
      builder: (c) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Padding(padding: const EdgeInsets.fromLTRB(4, 0, 4, 12), child: Text(title, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800))),
            SnCard(
              child: Column(children: [
                for (final i in items)
                  SnTile(leading: SnBadge(i.$2, color: i.$4 ?? kAccent), title: Text(i.$3, style: TextStyle(color: i.$4)), onTap: () => Navigator.pop(c, i.$1)),
              ]),
            ),
          ]),
        ),
      ),
    );

/// A name and the site it belongs to.
Future<(String, int?)?> _askName(BuildContext context, String title, String hint, List sites, int? site) {
  final c = TextEditingController();
  int? at = sites.any((x) => x['id'] == site) ? site : (sites.isEmpty ? null : sites.first['id'] as int);
  return showSnSheet<(String, int?)>(
    context: context,
    isScrollControlled: true,
    builder: (b) => StatefulBuilder(
      builder: (b, set) => Padding(
        padding: EdgeInsets.fromLTRB(20, 0, 20, 20 + MediaQuery.of(b).viewInsets.bottom),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(title, style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
          const SizedBox(height: 14),
          SnField(controller: c, autofocus: true, textCapitalization: TextCapitalization.words, onChanged: (_) => set(() {}), decoration: InputDecoration(labelText: S.t('Name'), hintText: hint)),
          if (sites.length > 1) ...[const SizedBox(height: 12), PickField(label: S.t('Site'), items: sites, value: at, icon: Icons.place_outlined, onChanged: (v) => set(() => at = v))],
          const SizedBox(height: 18),
          SnButton(onPressed: c.text.trim().isEmpty ? null : () => Navigator.pop(b, (c.text.trim(), at)), child: Text(S.t('Next'))),
        ]),
      ),
    ),
  );
}

/// One kind of equipment at a site: what to type on it, and the forms the server asks for.
class KindScreen extends StatefulWidget {
  const KindScreen({super.key, required this.site, required this.kind, required this.name});
  final int site;
  final String kind, name;

  @override
  State<KindScreen> createState() => _KindScreenState();
}

class _KindScreenState extends State<KindScreen> {
  int key = 0;
  String get path => '/api/m/sites/${widget.site}/equipment/${widget.kind}';

  Future<void> file(Map f) async {
    final bytes = await attempt(context, () => context.read<Session>().api.getBytes('${f['path']}'));
    if (bytes == null) return;
    await SharePlus.instance.share(ShareParams(
      files: [XFile.fromData(Uint8List.fromList(bytes), mimeType: '${f['mime']}', name: '${f['name']}')],
      fileNameOverrides: ['${f['name']}'],
    ));
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(widget.name)),
        body: Loader<Map<String, dynamic>>(
          reloadKey: key,
          load: () => context.read<Session>().api.get(path),
          builder: (context, d, reload) {
            List<Map> all(String k) => (d[k] as List? ?? const []).cast<Map>();
            final steps = (d['steps'] as List? ?? const []).cast<String>();
            return RefreshIndicator(
              onRefresh: reload,
              child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 32), children: [
                SnCard(
                  padding: const EdgeInsets.all(16),
                  child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    SnBadge(_kindIcon(widget.kind), color: d['on'] == true ? kGood : Colors.blueGrey, size: 48),
                    const SizedBox(width: 14),
                    Expanded(
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Row(children: [
                          Flexible(child: Text('${(d['site'] as Map)['name']}', style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16))),
                          const SizedBox(width: 8),
                          if (d['on'] == true) _onPill(d) else Pill(d['waiting'] == true ? S.t('Waiting') : S.t('Not set up'), color: d['waiting'] == true ? kWarn : null),
                        ]),
                        const SizedBox(height: 6),
                        Text('${d['about']}', style: TextStyle(color: Sn.muted(context), height: 1.45, fontSize: 13.5)),
                        if (d['on'] == true && d.containsKey('seen')) Padding(padding: const EdgeInsets.only(top: 6), child: Text(d['seen'] == null ? S.t('No device has connected yet.') : S.t('Last heard {time}', {'time': ago(d['seen'] as String?)}), style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 13))),
                      ]),
                    ),
                  ]),
                ),
                if (d['error'] != null) Padding(padding: const EdgeInsets.only(top: 12), child: SnNotice('${d['error']}', title: S.t('Problem'), color: kBad, icon: Icons.error_outline_rounded)),
                if (d['manage'] == true)
                  Padding(
                    padding: const EdgeInsets.only(top: 12),
                    child: SnButton.icon(onPressed: () => openPage(context, ReyeeScreen(siteId: widget.site, siteName: '${(d['site'] as Map)['name']}')), icon: const Icon(Icons.tune_rounded), label: Text(S.t('Manage access points'))),
                  ),
                if (steps.isNotEmpty) ...[
                  SectionTitle(S.t('What to do')),
                  SnCard(padding: const EdgeInsets.all(16), child: StepList([for (final x in steps) Text(x, style: const TextStyle(height: 1.45))])),
                ],
                for (final c in all('copy')) Padding(padding: const EdgeInsets.only(top: 10), child: CopyRow(label: '${c['label']}', value: '${c['value']}')),
                for (final c in all('code')) Padding(padding: const EdgeInsets.only(top: 12), child: CodeBox('${c['text']}', title: '${c['title']}')),
                if (d['file'] != null)
                  Padding(padding: const EdgeInsets.only(top: 12), child: ActButton(label: '${(d['file'] as Map)['label']}', icon: Icons.download_rounded, variant: SnVariant.secondary, run: () => file(d['file'] as Map))),
                for (final l in all('lists')) ...[
                  SectionTitle('${l['title']}'),
                  SnCard(
                    child: (l['items'] as List).isEmpty
                        ? EmptyView(icon: Icons.devices_other_rounded, text: '${l['empty']}')
                        : Column(children: [
                            for (final i in (l['items'] as List).cast<Map>())
                              SnTile(
                                title: Text('${i['title']}'),
                                subtitle: '${i['sub'] ?? ''}'.isEmpty ? null : Text('${i['sub']}'),
                                trailing: i['tag'] == null ? null : Pill('${i['tag']}', color: _tone(i['color'] as String?)),
                              ),
                          ]),
                  ),
                ],
                for (final f in all('forms')) ActionForm(key: ValueKey('${f['action']}-$key'), form: f, path: path, done: () => setState(() => key++)),
                const SizedBox(height: 18),
                SnButton.icon(variant: SnVariant.ghost, size: SnSize.medium, onPressed: () => openPage(context, GuideScreen(slug: '${d['guide']}')), icon: const Icon(Icons.menu_book_rounded), label: Text(S.t('Read the full guide'))),
              ]),
            );
          },
        ),
      );

  static Color? _tone(String? c) => switch (c) { 'success' || 'green' => kGood, 'warning' || 'amber' => kWarn, 'danger' || 'red' => kBad, 'info' || 'primary' => kAccent, _ => null };
}

/// A form the server described: its fields, its button, and what to ask before sending it.
class ActionForm extends StatefulWidget {
  const ActionForm({super.key, required this.form, required this.path, required this.done});
  final Map form;
  final String path;
  final VoidCallback done;

  @override
  State<ActionForm> createState() => _ActionFormState();
}

class _ActionFormState extends State<ActionForm> {
  late final fields = (widget.form['fields'] as List).cast<Map>();
  late final text = {for (final f in fields) if (f['type'] != 'switch' && f['type'] != 'select') '${f['name']}': TextEditingController(text: '${f['value'] ?? ''}')};
  late final other = <String, Object?>{
    for (final f in fields)
      if (f['type'] == 'switch') '${f['name']}': f['value'] == true
      else if (f['type'] == 'select') '${f['name']}': (f['options'] as List).any((o) => '${o['id']}' == '${f['value']}') ? '${f['value']}' : '${(f['options'] as List).firstOrNull?['id'] ?? ''}',
  };
  final missing = <String>{};
  bool hide = true;

  @override
  void dispose() {
    for (final c in text.values) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> go() async {
    final f = widget.form;
    setState(() => missing
      ..clear()
      ..addAll([for (final x in fields) if (x['optional'] != true && text['${x['name']}']?.text.trim().isEmpty == true) '${x['name']}']));
    if (missing.isNotEmpty) return;
    if (f['ask'] != null && !await confirm(context, '${f['ask']}', yes: '${f['button']}', danger: f['style'] == 'danger')) return;
    if (!mounted) return;
    FocusScope.of(context).unfocus();
    final api = context.read<Session>().api;
    try {
      final r = await api.post(widget.path, {'action': f['action'], ...other, for (final e in text.entries) e.key: e.value.text.trim()});
      if (!mounted) return;
      if ('${r['message'] ?? ''}'.isNotEmpty) toast(context, '${r['message']}', error: r['ok'] == false);
      widget.done();
    } on ApiError catch (e) {
      if (mounted) toast(context, e.message, error: true);          // what was typed stays
    }
  }

  Widget field(Map f) {
    final name = '${f['name']}', label = '${f['label']}';
    return switch (f['type']) {
      'switch' => SwitchRow(title: label, value: other[name] == true, onChanged: (v) => setState(() => other[name] = v)),
      'select' => SnSelect<String>(label: label, value: '${other[name]}', items: {for (final o in f['options'] as List) '${o['id']}': '${o['name']}'}, onChanged: (v) => setState(() => other[name] = v)),
      _ => SnField(
          controller: text[name],
          autocorrect: false,
          obscureText: f['type'] == 'password' && hide,
          keyboardType: f['type'] == 'url' ? TextInputType.url : f['type'] == 'lines' ? TextInputType.multiline : null,
          minLines: f['type'] == 'lines' ? 2 : null,
          maxLines: f['type'] == 'lines' ? 6 : 1,
          decoration: InputDecoration(
            labelText: label,
            hintText: f['hint'] as String?,
            helperText: f['help'] as String?,
            errorText: missing.contains(name) ? S.t('Fill this in.') : null,
            suffixIcon: f['type'] == 'password' ? SnIconButton(icon: Icon(hide ? Icons.visibility_outlined : Icons.visibility_off_outlined), onPressed: () => setState(() => hide = !hide)) : null,
          ),
        ),
    };
  }

  @override
  Widget build(BuildContext context) {
    final f = widget.form;
    final variant = switch (f['style']) { 'danger' => SnVariant.ghost, 'secondary' => SnVariant.secondary, _ => SnVariant.primary };
    final button = f['style'] == 'danger'
        ? SnButton(variant: variant, size: SnSize.medium, expand: true, onPressed: go, child: Text('${f['button']}', style: const TextStyle(color: kBad)))
        : ActButton(label: '${f['button']}', variant: variant, expand: true, run: go);
    if (fields.isEmpty && f['title'] == null) return Padding(padding: const EdgeInsets.only(top: 14), child: button);
    return Padding(
      padding: const EdgeInsets.only(top: 18),
      child: SnCard(
        padding: const EdgeInsets.all(16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          if (f['title'] != null) Text('${f['title']}', style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16)),
          if (f['about'] != null) Padding(padding: const EdgeInsets.only(top: 4), child: Text('${f['about']}', style: TextStyle(color: Sn.muted(context), height: 1.45, fontSize: 13.5))),
          for (final x in fields) Padding(padding: const EdgeInsets.only(top: 14), child: field(x)),
          const SizedBox(height: 16),
          button,
        ]),
      ),
    );
  }
}

/// What to paste into a router so it joins SafeNet.
class RouterSetupScreen extends StatelessWidget {
  const RouterSetupScreen({super.key, required this.id, required this.name, this.controlOnly = false});
  final int id;
  final String name;
  final bool controlOnly;          // just the lines for stats and control

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(name)),
        body: Loader<Map<String, dynamic>>(
          load: () => context.read<Session>().api.get('/api/m/routers/$id/setup'),
          builder: (context, d, reload) => RefreshIndicator(
            onRefresh: reload,
            child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 32), children: [
              if (d['problem'] != null)
                SnNotice('${d['problem']}', color: kWarn)
              else ...[
                SnNotice(d['online'] == true ? S.t('This router is connected to SafeNet.') : S.t("This router isn't connected yet. Follow the steps, then pull down to check again."),
                    color: d['online'] == true ? kGood : kWarn, icon: d['online'] == true ? Icons.check_circle_outline_rounded : Icons.hourglass_top_rounded),
                const SizedBox(height: 16),
                if (d['mikrotik'] == true) ...[
                  SnCard(
                    padding: const EdgeInsets.all(16),
                    child: StepList([
                      Text(S.t('Copy the script below and send it to the computer you use for Winbox.')),
                      Text(S.t('In Winbox, open New Terminal, right-click and choose Paste.')),
                      Text(S.t('Wait a minute, then pull down here to check.')),
                    ]),
                  ),
                  const SizedBox(height: 16),
                  if (controlOnly)
                    CodeBox('${d['control']}', title: S.t('Lines for stats and control'))
                  else ...[
                    CodeBox('${d['script']}', title: S.t('Set-up script'), maxHeight: 420),
                    const SizedBox(height: 10),
                    SnButton.icon(variant: SnVariant.secondary, onPressed: () => SharePlus.instance.share(ShareParams(text: '${d['script']}', subject: name)), icon: const Icon(Icons.share_rounded), label: Text(S.t('Send the script'))),
                  ],
                  const SizedBox(height: 10),
                  SnNotice(S.t('The script holds keys for this router only. Send it just to the person who sets it up.'), color: kWarn, icon: Icons.lock_outline_rounded),
                ] else ...[
                  Text(S.t("Enter these in the router's WireGuard and RADIUS settings:"), style: const TextStyle(height: 1.4)),
                  for (final c in (d['copy'] as List? ?? const [])) Padding(padding: const EdgeInsets.only(top: 10), child: CopyRow(label: '${c['label']}', value: '${c['value']}')),
                ],
              ],
            ]),
          ),
        ),
      );
}

/// Equipment with its own fixed address that asks SafeNet who may log in.
class RadiusClientScreen extends StatefulWidget {
  const RadiusClientScreen({super.key, this.id, required this.vendors});
  final int? id;
  final List vendors;

  @override
  State<RadiusClientScreen> createState() => _RadiusClientScreenState();
}

class _RadiusClientScreenState extends State<RadiusClientScreen> {
  final c = {for (final k in ['name', 'ip', 'secret', 'about']) k: TextEditingController()};
  String vendor = 'standard';
  bool on = true, busy = false, ready = false;
  String? server;
  Object? problem;
  Map<String, String> errors = const {};

  @override
  void initState() {
    super.initState();
    load();
  }

  @override
  void dispose() {
    for (final x in c.values) {
      x.dispose();
    }
    super.dispose();
  }

  Future<void> load() async {
    if (widget.id == null) return setState(() => ready = true);
    setState(() => problem = null);
    try {
      final r = await context.read<Session>().api.get('/api/m/radius-clients/${widget.id}');
      if (!mounted) return;
      setState(() {
        for (final e in c.entries) {
          e.value.text = '${r[e.key] ?? ''}';
        }
        vendor = '${r['vendor']}';
        on = r['on'] == true;
        server = r['server'] as String?;
        ready = true;
      });
    } catch (e) {
      if (mounted) setState(() => problem = e);
    }
  }

  Future<void> save() async {
    setState(() {
      busy = true;
      errors = const {};
    });
    try {
      final r = await context.read<Session>().api.post('/api/m/radius-clients${widget.id == null ? '' : '/${widget.id}'}', {for (final e in c.entries) e.key: e.value.text.trim(), 'vendor': vendor, 'on': on});
      if (!mounted) return;
      toast(context, '${r['message']}');
      Navigator.pop(context);
    } on ApiError catch (e) {
      if (!mounted) return;
      setState(() => errors = e.fields);
      toast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> remove() async {
    if (!await confirm(context, S.t('Delete {name}? Its guests can no longer log in.', {'name': c['name']!.text}), yes: S.t('Delete'), danger: true) || !mounted) return;
    if (await send(context, '/api/m/radius-clients/${widget.id}', null, true) && mounted) Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('RADIUS client'))),
        bottomNavigationBar: ready ? SaveBar(busy: busy, onSave: save, onDelete: widget.id == null ? null : remove) : null,
        body: !ready
            ? (problem != null ? ErrorView(message: '$problem', error: problem, onRetry: load) : const SkeletonList())
            : ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 24), children: [
                FieldGroup(children: [
                  SnField(controller: c['name'], autocorrect: false, decoration: InputDecoration(labelText: S.t('Name'), errorText: errors['shortname'])),
                  SnField(controller: c['ip'], autocorrect: false, decoration: InputDecoration(labelText: S.t('Its internet address (IP)'), hintText: '41.59.1.2', errorText: errors['nasname'])),
                  SnField(controller: c['secret'], autocorrect: false, decoration: InputDecoration(labelText: S.t('RADIUS secret'), helperText: S.t('The same secret on the equipment.'), errorText: errors['secret'])),
                  SnSelect<String>(label: S.t('Brand'), value: vendor, items: {for (final v in widget.vendors) '${v['id']}': '${v['name']}'}, onChanged: (v) => setState(() => vendor = v)),
                  SnField(controller: c['about'], decoration: InputDecoration(labelText: S.t('Note'))),
                  SwitchRow(title: S.t('Switched on'), value: on, onChanged: (v) => setState(() => on = v)),
                ]),
                if (server != null && server!.isNotEmpty) ...[CopyRow(label: S.t('RADIUS server'), value: server!), const SizedBox(height: 10), CopyRow(label: S.t('Ports'), value: '1812 / 1813')],
              ]),
      );
}
