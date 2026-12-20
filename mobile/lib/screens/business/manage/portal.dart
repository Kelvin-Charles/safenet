import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:provider/provider.dart';
import 'package:share_plus/share_plus.dart';

import '../../../core/api.dart';
import '../../../core/format.dart';
import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/form_bits.dart';
import '../../../ui/kit.dart';
import '../../../ui/page_bits.dart';
import '../../../ui/phone_bits.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';

Color _hex(String s) => Color(0xFF000000 | (int.tryParse(s.replaceFirst('#', ''), radix: 16) ?? 0x051D60));

/// The page guests see when they join the Wi-Fi: designed here, with a live picture of it.
class PortalScreen extends StatefulWidget {
  const PortalScreen({super.key});

  @override
  State<PortalScreen> createState() => _PortalScreenState();
}

class _PortalScreenState extends State<PortalScreen> {
  Map<String, dynamic>? d;
  Object? problem;
  final title = TextEditingController(), message = TextEditingController(), ownColor = TextEditingController();
  late String color, style, language, layout;
  bool voucher = true, packages = true, removeLogo = false, busy = false;
  Uint8List? logo;

  @override
  void initState() {
    super.initState();
    load();
  }

  @override
  void dispose() {
    title.dispose();
    message.dispose();
    ownColor.dispose();
    super.dispose();
  }

  Future<void> load() async {
    setState(() => problem = null);
    try {
      final r = await context.read<Session>().api.get('/api/m/portal');
      if (mounted) fill(r);
    } catch (e) {
      if (mounted) setState(() => problem = e);
    }
  }

  void fill(Map<String, dynamic> r) => setState(() {
        d = r;
        color = '${r['color']}'.toUpperCase();
        ownColor.text = color;
        style = '${r['style']}';
        language = '${r['language']}';
        layout = '${r['layout']}';
        title.text = '${r['title'] ?? ''}';
        message.text = '${r['message'] ?? ''}';
        voucher = r['show_voucher'] == true;
        packages = r['show_packages'] == true;
        logo = null;
        removeLogo = false;
      });

  Future<void> chooseLogo() async {
    final XFile? f;
    try {
      f = await ImagePicker().pickImage(source: ImageSource.gallery, maxWidth: 600, maxHeight: 600);
    } catch (_) {
      if (mounted) toast(context, S.t("The photo couldn't be opened."), error: true);
      return;
    }
    if (f == null) return;
    final b = await f.readAsBytes();
    if (!mounted) return;
    if (b.length > 300 * 1024) return toast(context, S.t('That picture is too big. Choose one up to 300 KB.'), error: true);
    setState(() {
      logo = b;
      removeLogo = false;
    });
  }

  Future<void> save() async {
    setState(() => busy = true);
    final r = await attempt(context, () => context.read<Session>().api.post('/api/m/portal', {
          'color': color, 'style': style, 'title': title.text.trim(), 'message': message.text.trim(), 'language': language, 'layout': layout,
          'show_voucher': voucher, 'show_packages': packages, 'remove_logo': removeLogo, if (logo != null) 'logo': base64Encode(logo!),
        }));
    if (!mounted) return;
    setState(() => busy = false);
    if (r == null) return;
    fill(r);
    toast(context, S.t('Saved. Guests see it now.'));
  }

  @override
  Widget build(BuildContext context) {
    final x = d;
    if (x == null) {
      return Scaffold(appBar: SnAppBar(title: Text(S.t('Login page'))), body: problem != null ? ErrorView(message: '$problem', error: problem, onRetry: load) : const SkeletonList(hero: true));
    }
    final colors = (x['colors'] as List).cast<String>();
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Login page'))),
      bottomNavigationBar: SaveBar(busy: busy, onSave: save),
      body: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 24), children: [
        Container(
          padding: const EdgeInsets.symmetric(vertical: 20),
          decoration: BoxDecoration(color: Sn.sunken(context), borderRadius: BorderRadius.circular(Sn.r4)),
          child: Center(
            child: PortalPreview(
              color: _hex(color), style: style, layout: layout, sw: language == 'sw', wifi: '${x['wifi']}', title: title.text, message: message.text,
              voucher: voucher, packages: packages ? (x['packages'] as List).cast<Map>() : const [], currency: '${x['currency']}',
              trial: ((x['trial'] as Map)['minutes'] as num).toInt(),
              logo: logo != null ? MemoryImage(logo!) : (x['logo'] != null && !removeLogo ? NetworkImage('${x['logo']}') : null),
            ),
          ),
        ),
        const SizedBox(height: 18),
        FieldGroup(title: S.t('Look'), children: [
          Row(children: [
            Container(
              width: 58,
              height: 58,
              clipBehavior: Clip.antiAlias,
              decoration: BoxDecoration(color: Sn.sunken(context), borderRadius: BorderRadius.circular(Sn.r2)),
              child: logo != null
                  ? Image.memory(logo!, fit: BoxFit.contain)
                  : x['logo'] != null && !removeLogo
                      ? Image.network('${x['logo']}', fit: BoxFit.contain, errorBuilder: (_, _, _) => const Icon(Icons.image_outlined))
                      : Icon(Icons.image_outlined, color: Sn.muted(context)),
            ),
            const SizedBox(width: 14),
            Expanded(child: SnButton(variant: SnVariant.secondary, size: SnSize.medium, onPressed: chooseLogo, child: Text(S.t('Choose a logo')))),
            if (logo != null || (x['logo'] != null && !removeLogo))
              SnIconButton(icon: const Icon(Icons.delete_outline_rounded), color: kBad, tooltip: S.t('Remove the logo'), onPressed: () => setState(() {
                    logo = null;
                    removeLogo = x['logo'] != null;
                  })),
          ]),
          Text(S.t('Colour'), style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: Sn.muted(context))),
          Wrap(spacing: 10, runSpacing: 10, children: [
            for (final c in {...colors, color})
              Semantics(
                label: c,
                button: true,
                selected: c == color,
                child: SnPressable(
                  onTap: () => setState(() {
                    color = c;
                    ownColor.text = c;
                  }),
                  child: Container(
                    width: 42,
                    height: 42,
                    decoration: BoxDecoration(
                      color: _hex(c),
                      shape: BoxShape.circle,
                      border: Border.all(color: c == color ? kAccent : Sn.line(context), width: c == color ? 3 : 1),
                    ),
                    child: c == color ? const Icon(Icons.check_rounded, color: Colors.white, size: 20) : null,
                  ),
                ),
              ),
          ]),
          SnField(
            controller: ownColor,
            autocorrect: false,
            decoration: InputDecoration(labelText: S.t('Or your own colour'), hintText: '#051D60', prefixIcon: Icon(Icons.circle, color: _hex(color))),
            onChanged: (v) {
              if (RegExp(r'^#[0-9a-fA-F]{6}$').hasMatch(v.trim())) setState(() => color = v.trim().toUpperCase());
            },
          ),
          SnSegmented<String>(
            segments: [
              ButtonSegment(value: 'gradient', label: Text(S.t('Gradient'))),
              ButtonSegment(value: 'solid', label: Text(S.t('One colour'))),
              ButtonSegment(value: 'light', label: Text(S.t('Light'))),
            ],
            selected: {style},
            onSelectionChanged: (v) => setState(() => style = v.first),
          ),
        ]),
        FieldGroup(title: S.t('Words'), children: [
          SnField(controller: title, maxLength: 80, onChanged: (_) => setState(() {}), decoration: InputDecoration(labelText: S.t('Welcome title'), hintText: S.t('Welcome to {name}', {'name': x['wifi']}))),
          SnField(controller: message, maxLength: 300, minLines: 2, maxLines: 4, onChanged: (_) => setState(() {}), decoration: InputDecoration(labelText: S.t('Welcome message'))),
          SnSegmented<String>(
            segments: const [ButtonSegment(value: 'sw', label: Text('Kiswahili')), ButtonSegment(value: 'en', label: Text('English'))],
            selected: {language},
            onSelectionChanged: (v) => setState(() => language = v.first),
          ),
        ]),
        FieldGroup(title: S.t('How guests get online'), children: [
          SwitchRow(title: S.t('With a voucher code'), value: voucher, onChanged: (v) => setState(() => voucher = v)),
          SwitchRow(title: S.t('Buying a package with mobile money'), subtitle: x['payments'] == true ? null : S.t('Payments are not set up yet.'), value: packages, onChanged: (v) => setState(() => packages = v)),
          if (packages)
            SnSegmented<String>(
              segments: [
                ButtonSegment(value: 'list', label: Text(S.t('List')), icon: const Icon(Icons.view_agenda_outlined)),
                ButtonSegment(value: 'grid', label: Text(S.t('Tiles')), icon: const Icon(Icons.grid_view_rounded)),
              ],
              selected: {layout},
              onSelectionChanged: (v) => setState(() => layout = v.first),
            ),
        ]),
        SnCard(
          child: Column(children: [
            SnTile(
              leading: const SnBadge(Icons.card_giftcard_rounded, color: Colors.pink),
              title: Text(S.t('Free trial for guests')),
              subtitle: Text(((x['trial'] as Map)['minutes'] as num) > 0 ? minutesLabel(((x['trial'] as Map)['minutes'] as num).toInt()) : S.t('Off')),
              trailing: const Icon(Icons.chevron_right_rounded),
              onTap: () async {
                await openPage(context, const FreeTrialScreen());
                final r = mounted ? await context.read<Session>().api.get('/api/m/portal').then<Map<String, dynamic>?>((r) => r).catchError((_) => null) : null;
                if (r != null && mounted) setState(() => d = {...x, 'trial': r['trial']});         // keeps what isn't saved yet
              },
            ),
            if (x['app'] != null)
              SnTile(
                leading: const SnBadge(Icons.link_rounded),
                title: Text(S.t('Your guest app link')),
                subtitle: Text('${x['app']}'.replaceFirst('https://', '')),
                trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                  CopyButton('${x['app']}'),
                  SnIconButton(icon: const Icon(Icons.share_rounded, size: 18), tooltip: S.t('Share'), onPressed: () => SharePlus.instance.share(ShareParams(text: '${x['app']}'))),
                ]),
              ),
          ]),
        ),
      ]),
    );
  }
}

/// A small phone showing the login page as guests will see it.
class PortalPreview extends StatelessWidget {
  const PortalPreview({super.key, required this.color, required this.style, required this.layout, required this.sw, required this.wifi, required this.title, required this.message,
      required this.voucher, required this.packages, required this.currency, required this.trial, this.logo});
  final Color color;
  final String style, layout, wifi, title, message, currency;
  final bool sw, voucher;
  final List<Map> packages;
  final int trial;
  final ImageProvider? logo;

  @override
  Widget build(BuildContext context) {
    final light = style == 'light';
    final on = light ? const Color(0xFF0F172A) : (color.computeLuminance() > 0.45 ? const Color(0xFF0F172A) : Colors.white);
    final hello = title.trim().isNotEmpty ? title.trim() : (sw ? 'Karibu $wifi' : 'Welcome to $wifi');
    Widget button(String text, {bool filled = true}) => Container(
          alignment: Alignment.center,
          padding: const EdgeInsets.symmetric(vertical: 7),
          decoration: BoxDecoration(color: filled ? color : null, border: filled ? null : Border.all(color: color), borderRadius: BorderRadius.circular(8)),
          child: Text(text, style: TextStyle(color: filled ? (color.computeLuminance() > 0.45 ? Colors.black : Colors.white) : color, fontSize: 10, fontWeight: FontWeight.w700)),
        );
    Widget price(Map p) => Container(
          padding: const EdgeInsets.all(8),
          decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(8), border: Border.all(color: const Color(0xFFE3E8F1))),
          child: layout == 'grid'
              ? Column(children: [
                  Text('${p['name']}', maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 9.5, color: Color(0xFF64748B))),
                  Text(money(p['price'] as num, currency), style: TextStyle(fontSize: 11, fontWeight: FontWeight.w800, color: light ? color : const Color(0xFF0F172A))),
                ])
              : Row(children: [
                  Expanded(child: Text('${p['name']}', maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 10, fontWeight: FontWeight.w700, color: Color(0xFF0F172A)))),
                  Text(money(p['price'] as num, currency), style: const TextStyle(fontSize: 10, fontWeight: FontWeight.w800, color: Color(0xFF0F172A))),
                ]),
        );
    final shown = packages.take(4).toList();
    return ExcludeSemantics(
      child: Container(
        width: 224,
        padding: const EdgeInsets.all(7),
        decoration: BoxDecoration(color: const Color(0xFF0B1220), borderRadius: BorderRadius.circular(30), boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.2), blurRadius: 24, offset: const Offset(0, 10))]),
        child: ClipRRect(
          borderRadius: BorderRadius.circular(23),
          child: Container(
            color: const Color(0xFFF5F7FB),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              AnimatedContainer(
                duration: Sn.fast,
                padding: const EdgeInsets.fromLTRB(16, 22, 16, 18),
                decoration: BoxDecoration(
                  color: light ? Colors.white : color,
                  gradient: style == 'gradient' ? LinearGradient(colors: [color, Color.lerp(color, Colors.white, 0.25)!], begin: Alignment.topLeft, end: Alignment.bottomRight) : null,
                ),
                child: Column(children: [
                  if (logo != null)
                    SizedBox(height: 38, child: Image(image: logo!, fit: BoxFit.contain, errorBuilder: (_, _, _) => Icon(Icons.wifi_rounded, color: on)))
                  else
                    Icon(Icons.wifi_rounded, color: light ? color : on, size: 30),
                  const SizedBox(height: 8),
                  Text(hello, textAlign: TextAlign.center, style: TextStyle(color: on, fontWeight: FontWeight.w800, fontSize: 14, height: 1.2)),
                  if (message.trim().isNotEmpty)
                    Padding(padding: const EdgeInsets.only(top: 4), child: Text(message.trim(), maxLines: 3, overflow: TextOverflow.ellipsis, textAlign: TextAlign.center, style: TextStyle(color: on.withValues(alpha: 0.8), fontSize: 10))),
                ]),
              ),
              Padding(
                padding: const EdgeInsets.all(12),
                child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                  if (trial > 0) ...[button(sw ? 'Jaribu bure ${minutesLabel(trial)}' : 'Try free: ${minutesLabel(trial)}', filled: false), const SizedBox(height: 8)],
                  if (shown.isNotEmpty && layout == 'grid')
                    Wrap(spacing: 6, runSpacing: 6, children: [for (final p in shown) SizedBox(width: 90, child: price(p))])
                  else
                    for (final p in shown) Padding(padding: const EdgeInsets.only(bottom: 6), child: price(p)),
                  if (voucher) ...[
                    const SizedBox(height: 8),
                    Container(
                      padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 10),
                      decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(8), border: Border.all(color: const Color(0xFFD5DCE8))),
                      child: Text(sw ? 'Namba ya vocha' : 'Voucher code', style: const TextStyle(fontSize: 10, color: Color(0xFF94A3B8))),
                    ),
                    const SizedBox(height: 6),
                    button(sw ? 'Unganisha' : 'Connect'),
                  ],
                  const SizedBox(height: 6),
                ]),
              ),
            ]),
          ),
        ),
      ),
    );
  }
}

/// A free first taste of the Wi-Fi: how long, for whom, how often and where.
class FreeTrialScreen extends StatefulWidget {
  const FreeTrialScreen({super.key});

  @override
  State<FreeTrialScreen> createState() => _FreeTrialScreenState();
}

class _FreeTrialScreenState extends State<FreeTrialScreen> {
  Map<String, dynamic>? d;
  Object? problem;
  int minutes = 0, last = 30;
  int? plan;
  String who = 'new', every = 'once';
  Set<int> sites = {};
  bool busy = false;

  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    setState(() => problem = null);
    try {
      final r = await context.read<Session>().api.get('/api/m/portal');
      if (!mounted) return;
      final t = r['trial'] as Map;
      setState(() {
        d = r;
        minutes = (t['minutes'] as num).toInt();
        if (minutes > 0) last = minutes;
        plan = t['plan_id'] as int?;
        who = '${t['who']}';
        every = '${t['every']}';
        sites = {for (final x in t['sites'] as List) x as int};
      });
    } catch (e) {
      if (mounted) setState(() => problem = e);
    }
  }

  Future<void> save() async {
    setState(() => busy = true);
    final ok = await send(context, '/api/m/portal/trial', {'minutes': minutes, 'plan_id': plan ?? 0, 'who': who, 'every': every, 'sites': sites.toList()});
    if (!mounted) return;
    setState(() => busy = false);
    if (ok) Navigator.pop(context);
  }

  @override
  Widget build(BuildContext context) {
    final x = d;
    final t = x?['trial'] as Map? ?? const {};
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Free trial for guests'))),
      bottomNavigationBar: x == null ? null : SaveBar(busy: busy, onSave: save),
      body: x == null
          ? (problem != null ? ErrorView(message: '$problem', error: problem, onRetry: load) : const SkeletonList())
          : ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 24), children: [
              if ((t['used'] as num? ?? 0) > 0) ...[
                Row(children: [
                  Expanded(child: StatTile(icon: Icons.card_giftcard_rounded, label: S.t('Tried it free'), value: '${t['used']}', color: Colors.pink)),
                  const SizedBox(width: 12),
                  Expanded(child: StatTile(icon: Icons.shopping_bag_outlined, label: S.t('Then bought'), value: '${t['bought']}', color: kGood)),
                ]),
                const SizedBox(height: 16),
              ],
              FieldGroup(children: [
                SwitchRow(title: S.t('Free trial button'), subtitle: S.t('Guests try the Wi-Fi before they buy.'), value: minutes > 0, onChanged: (v) => setState(() => minutes = v ? last : 0)),
                if (minutes > 0)
                  Wrap(spacing: 8, runSpacing: 8, children: [
                    for (final m in t['lengths'] as List)
                      SnChip(label: Text('${m['name']}'), selected: minutes == m['id'], onSelected: (_) => setState(() => last = minutes = (m['id'] as num).toInt())),
                  ]),
              ]),
              if (minutes > 0) ...[
                FieldGroup(title: S.t('Who can use it'), children: [
                  SnSegmented<String>(
                    segments: [ButtonSegment(value: 'new', label: Text(S.t('New guests'))), ButtonSegment(value: 'all', label: Text(S.t('Everyone')))],
                    selected: {who},
                    onSelectionChanged: (v) => setState(() => who = v.first),
                  ),
                  SnSegmented<String>(
                    segments: [ButtonSegment(value: 'once', label: Text(S.t('Once'))), ButtonSegment(value: 'day', label: Text(S.t('Once a day')))],
                    selected: {every},
                    onSelectionChanged: (v) => setState(() => every = v.first),
                  ),
                  PickField(label: S.t('Speed plan'), items: x['plans'] as List, value: plan, none: S.t('No speed plan'), icon: Icons.speed_rounded, onChanged: (v) => setState(() => plan = v)),
                ]),
                if ((x['sites'] as List).length > 1)
                  FieldGroup(title: S.t('Where'), children: [
                    for (final s in x['sites'] as List)
                      SwitchRow(title: '${s['name']}', value: sites.contains(s['id']), onChanged: (v) => setState(() => v ? sites.add(s['id'] as int) : sites.remove(s['id']))),
                  ]),
              ],
            ]),
    );
  }
}

/// Where guests' money goes (SafeNet Pay or the business's own account), and SMS to guests.
class PaymentSettingsScreen extends StatefulWidget {
  const PaymentSettingsScreen({super.key});

  @override
  State<PaymentSettingsScreen> createState() => _PaymentSettingsScreenState();
}

class _PaymentSettingsScreenState extends State<PaymentSettingsScreen> {
  Map<String, dynamic>? d;
  Object? problem;
  String mode = 'platform', provider = 'snippe';
  final keys = {for (final k in ['snippe_api_key', 'snippe_webhook_key', 'client_id', 'api_key', 'checksum_key']) k: TextEditingController()};
  bool busy = false;
  Map<String, String> errors = const {};

  @override
  void initState() {
    super.initState();
    load();
  }

  @override
  void dispose() {
    for (final c in keys.values) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> load() async {
    setState(() => problem = null);
    try {
      final r = await context.read<Session>().api.get('/api/m/settings/payments');
      if (!mounted) return;
      setState(() {
        d = r;
        mode = '${r['mode']}';
        provider = '${r['provider']}';
        for (final c in keys.values) {
          c.clear();
        }
        keys['client_id']!.text = '${r['client_id'] ?? ''}';
      });
    } catch (e) {
      if (mounted) setState(() => problem = e);
    }
  }

  Future<void> save() async {
    final was = d!['mode'];
    if (was != mode &&
        !await confirm(context, mode == 'own' ? S.t('New sales will go straight to your own account, not to your SafeNet balance.') : S.t('New sales will be collected by SafeNet, and you withdraw them.'), yes: S.t('Change'))) {
      return;
    }
    if (!mounted) return;
    setState(() {
      busy = true;
      errors = const {};
    });
    try {
      final r = await context.read<Session>().api.post('/api/m/settings/payments', {
        'mode': mode, 'provider': provider, for (final e in keys.entries) if (e.key == 'client_id' || e.value.text.isNotEmpty) e.key: e.value.text.trim(),
      });
      if (!mounted) return;
      toast(context, '${r['message']}', error: r['ok'] == false);
      await load();
    } on ApiError catch (e) {
      if (!mounted) return;
      setState(() => errors = e.fields);
      toast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Widget key(String name, String label, {bool secret = true}) {
    final saved = (d!['saved'] as Map)[name] == true;
    return SnField(
      controller: keys[name],
      obscureText: secret,
      autocorrect: false,
      decoration: InputDecoration(labelText: label, hintText: saved ? S.t('Saved: leave empty to keep') : null, errorText: errors[name], prefixIcon: Icon(saved ? Icons.check_circle_rounded : Icons.key_rounded, color: saved ? kGood : null)),
    );
  }

  @override
  Widget build(BuildContext context) {
    final x = d;
    final sms = x?['sms'] as Map? ?? const {};
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Payments & SMS to guests'))),
      bottomNavigationBar: x == null ? null : SaveBar(busy: busy, onSave: save),
      body: x == null
          ? (problem != null ? ErrorView(message: '$problem', error: problem, onRetry: load) : const SkeletonList())
          : ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 24), children: [
              for (final o in [
                ('platform', Icons.savings_rounded, S.t('SafeNet collects for me'), S.t('Nothing to set up. SafeNet keeps {p}% and you withdraw the rest any time.', {'p': x['fee_percent']})),
                ('own', Icons.account_balance_rounded, S.t('Straight to my own account'), S.t('You need your own Snippe or ClickPesa account.')),
              ])
                SnCard(
                  margin: const EdgeInsets.only(bottom: 10),
                  borderColor: mode == o.$1 ? kAccent : null,
                  onTap: () => setState(() => mode = o.$1),
                  child: SnTile(
                    leading: SnBadge(o.$2, color: mode == o.$1 ? kAccent : Colors.blueGrey),
                    title: Text(o.$3),
                    subtitle: Text(o.$4),
                    trailing: Icon(mode == o.$1 ? Icons.check_circle_rounded : Icons.circle_outlined, color: mode == o.$1 ? kAccent : null),
                  ),
                ),
              const SizedBox(height: 8),
              if (mode == 'own') ...[
                FieldGroup(title: S.t('My payment account'), children: [
                  SnSegmented<String>(
                    segments: const [ButtonSegment(value: 'snippe', label: Text('Snippe')), ButtonSegment(value: 'clickpesa', label: Text('ClickPesa'))],
                    selected: {provider},
                    onSelectionChanged: (v) => setState(() => provider = v.first),
                  ),
                  if (provider == 'snippe') ...[key('snippe_api_key', S.t('Snippe API key')), key('snippe_webhook_key', S.t('Snippe webhook signing key'))] else ...[
                    key('client_id', S.t('ClickPesa Client ID'), secret: false),
                    key('api_key', S.t('ClickPesa API key')),
                    key('checksum_key', S.t('Checksum key (only if you turned it on)')),
                  ],
                  CopyRow(label: S.t('Webhook address to enter there'), value: '${(x['webhooks'] as Map)[provider]}'),
                  if (x['mode'] == 'own')
                    ActButton(label: S.t('Test the saved keys'), icon: Icons.bolt_rounded, variant: SnVariant.secondary, size: SnSize.medium, run: () => send(context, '/api/m/settings/payments/test')),
                ]),
              ],
              FieldGroup(title: S.t('SMS to guests'), children: [
                SwitchRow(
                  title: S.t('Send the code by SMS after they pay'),
                  subtitle: sms['ready'] == true ? S.t('{price} each. This month: {n} SMS, {cost}.', {'price': money(sms['price'] as num, '${x['currency']}'), 'n': sms['month'], 'cost': money(sms['month_cost'] as num, '${x['currency']}')}) : S.t('SMS is not available right now.'),
                  value: sms['on'] == true,
                  onChanged: (v) async {
                    if (await send(context, '/api/m/settings/sms', {'on': v}) && mounted) setState(() => d = {...x, 'sms': {...sms, 'on': v}});
                  },
                ),
              ]),
            ]),
    );
  }
}
