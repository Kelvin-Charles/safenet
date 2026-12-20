import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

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

/// Customers with a username and password (monthly customers, homes, offices).
class AccountsScreen extends StatefulWidget {
  const AccountsScreen({super.key});

  @override
  State<AccountsScreen> createState() => _AccountsScreenState();
}

class _AccountsScreenState extends State<AccountsScreen> {
  String search = '';
  int key = 0;

  Future<void> open([int? id]) async {
    if (await openPage<bool>(context, AccountForm(id: id)) == true && mounted) setState(() => key++);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('Customer accounts'))),
        floatingActionButton: SnFab(onPressed: open, icon: const Icon(Icons.person_add_alt_1_rounded), label: Text(S.t('New account'))),
        body: Column(children: [
          Padding(padding: const EdgeInsets.fromLTRB(16, 4, 16, 8), child: SearchBox(hint: S.t('Username or note'), onChanged: (v) => setState(() => search = v))),
          Expanded(
            child: PagedList(
              path: '/api/m/accounts',
              query: {'search': search},
              reloadKey: key,
              bottom: 96,
              emptyIcon: Icons.badge_outlined,
              empty: search.isEmpty ? S.t('No accounts yet. Make one for a customer who logs in with a username and password.') : S.t('No accounts found.'),
              item: (context, u, _) => SnTile(
                leading: SnBadge(Icons.person_rounded, color: u['state'] == 'active' ? kGood : Colors.blueGrey),
                title: Text('${u['username']}'),
                subtitle: Text([u['plan'] ?? S.t('No speed plan'), if (u['expires'] != null) S.t('until {date}', {'date': dayName(u['expires'] as String?)}), if ('${u['notes'] ?? ''}'.isNotEmpty) u['notes']].join(' · '),
                    maxLines: 2, overflow: TextOverflow.ellipsis),
                trailing: Pill(stateLabel('${u['state']}'), color: stateColor('${u['state']}')),
                onTap: () => open(u['id'] as int),
              ),
            ),
          ),
        ]),
      );
}

class AccountForm extends StatefulWidget {
  const AccountForm({super.key, this.id});
  final int? id;

  @override
  State<AccountForm> createState() => _AccountFormState();
}

class _AccountFormState extends State<AccountForm> {
  Map<String, dynamic>? d;
  Object? problem;
  final username = TextEditingController(), password = TextEditingController(), notes = TextEditingController(), cap = TextEditingController(),
      up = TextEditingController(), down = TextEditingController();
  int? plan;
  String period = 'monthly';
  DateTime? expires;
  bool active = true, busy = false;
  Map<String, String> errors = const {};

  @override
  void initState() {
    super.initState();
    load();
  }

  @override
  void dispose() {
    for (final c in [username, password, notes, cap, up, down]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> load() async {
    final api = context.read<Session>().api;
    setState(() => problem = null);
    try {
      final r = widget.id == null ? await api.get('/api/m/accounts') : await api.get('/api/m/accounts/${widget.id}');
      if (!mounted) return;
      final a = r['account'] as Map?;
      setState(() {
        d = r;
        if (a == null) {
          password.text = _easy();
          plan = (r['plans'] as List).firstOrNull?['id'] as int?;
          return;
        }
        username.text = '${a['username']}';
        password.text = '${a['password']}';
        notes.text = '${a['notes'] ?? ''}';
        cap.text = '${a['cap_gb'] ?? ''}';
        up.text = '${a['upload'] ?? ''}';
        down.text = '${a['download'] ?? ''}';
        plan = a['plan_id'] as int?;
        period = '${a['cap_period']}';
        expires = parseIso(a['expires'] as String?);
        active = a['active'] == true;
      });
    } catch (e) {
      if (mounted) setState(() => problem = e);
    }
  }

  /// A password easy to read out: no letters that look alike.
  static String _easy() {
    final r = Random.secure();
    const abc = 'abcdefghjkmnpqrstuvwxyz23456789';
    return List.generate(8, (_) => abc[r.nextInt(abc.length)]).join();
  }

  Future<void> save() async {
    final api = context.read<Session>().api;
    setState(() {
      busy = true;
      errors = const {};
    });
    try {
      final r = await api.post('/api/m/accounts${widget.id == null ? '' : '/${widget.id}'}', {
        'username': username.text.trim(), 'password': password.text, 'plan_id': plan, 'notes': notes.text.trim(), 'cap_gb': int.tryParse(cap.text), 'cap_period': period,
        'upload': up.text.trim(), 'download': down.text.trim(), 'expires': expires?.toUtc().toIso8601String(), 'active': active,
      });
      if (!mounted) return;
      toast(context, '${r['message']}');
      Navigator.pop(context, true);
    } on ApiError catch (e) {
      if (!mounted) return;
      setState(() => errors = e.fields);
      toast(context, e.message, error: true);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> remove() async {
    if (!await confirm(context, S.t('Delete {name}? They can no longer log in.', {'name': username.text}), yes: S.t('Delete'), danger: true) || !mounted) return;
    if (await send(context, '/api/m/accounts/${widget.id}', null, true) && mounted) Navigator.pop(context, true);
  }

  Future<void> pickDay() async {
    final now = DateTime.now();
    final day = await showDatePicker(context: context, initialDate: expires ?? now.add(const Duration(days: 30)), firstDate: DateTime(now.year - 1), lastDate: DateTime(now.year + 10));
    if (day != null && mounted) setState(() => expires = DateTime(day.year, day.month, day.day, 23, 59));
  }

  @override
  Widget build(BuildContext context) {
    final x = d;
    return Scaffold(
      appBar: SnAppBar(title: Text(widget.id == null ? S.t('New account') : username.text)),
      bottomNavigationBar: x == null ? null : SaveBar(busy: busy, onSave: save, onDelete: widget.id == null ? null : remove),
      body: x == null
          ? (problem != null ? ErrorView(message: '$problem', error: problem, onRetry: load) : const SkeletonList())
          : ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 24), children: [
              if ((x['online'] as num? ?? 0) > 0) ...[
                SnNotice(S.t('Online now on {n} devices.', {'n': x['online']}), color: kGood, icon: Icons.wifi_rounded),
                const SizedBox(height: 14),
              ],
              FieldGroup(title: S.t('Login'), children: [
                SnField(controller: username, enabled: widget.id == null, autocorrect: false,
                    decoration: InputDecoration(labelText: S.t('Username'), errorText: errors['username'], prefixIcon: const Icon(Icons.person_outline_rounded))),
                SnField(
                  controller: password,
                  autocorrect: false,
                  decoration: InputDecoration(
                    labelText: S.t('Password'),
                    errorText: errors['password'],
                    prefixIcon: const Icon(Icons.key_rounded),
                    suffixIcon: Row(mainAxisSize: MainAxisSize.min, children: [
                      SnIconButton(icon: const Icon(Icons.casino_outlined), tooltip: S.t('Make another'), onPressed: () => setState(() => password.text = _easy())),
                      SnIconButton(icon: const Icon(Icons.copy_rounded), tooltip: S.t('Copy'), onPressed: () => copyText(context, '${username.text}\n${password.text}')),
                    ]),
                  ),
                ),
                SwitchRow(title: S.t('Can log in'), value: active, onChanged: (v) => setState(() => active = v)),
              ]),
              FieldGroup(title: S.t('What they get'), children: [
                PickField(label: S.t('Speed plan'), items: x['plans'] as List, value: plan, none: S.t('No speed plan'), icon: Icons.speed_rounded, onChanged: (v) => setState(() => plan = v)),
                SnTile(
                  contentPadding: EdgeInsets.zero,
                  leading: const SnBadge(Icons.event_rounded),
                  title: Text(S.t('Ends on')),
                  subtitle: Text(expires == null ? S.t('Never') : dayName(expires!.toIso8601String())),
                  trailing: expires == null
                      ? const Icon(Icons.chevron_right_rounded)
                      : SnIconButton(icon: const Icon(Icons.close_rounded), tooltip: S.t('Never'), onPressed: () => setState(() => expires = null)),
                  onTap: pickDay,
                ),
                if (expires != null)
                  Wrap(spacing: 8, children: [
                    for (final n in [30, 90, 365])
                      SnChip(label: Text(S.t('+{n} days', {'n': n})), onPressed: () => setState(() {
                            final now = DateTime.now();
                            final from = expires!.isAfter(now) ? expires! : now;
                            expires = DateTime(from.year, from.month, from.day + n, 23, 59);
                          })),
                  ]),
                SnField(controller: cap, keyboardType: TextInputType.number, inputFormatters: [FilteringTextInputFormatter.digitsOnly],
                    decoration: InputDecoration(labelText: S.t('Data limit (GB)'), helperText: S.t('Empty: no limit.'), errorText: errors['data_cap'], prefixIcon: const Icon(Icons.data_usage_rounded))),
                SnSegmented<String>(
                  segments: [for (final e in {'daily': S.t('a day'), 'weekly': S.t('a week'), 'monthly': S.t('a month')}.entries) ButtonSegment(value: e.key, label: Text(e.value))],
                  selected: {period},
                  onSelectionChanged: (v) => setState(() => period = v.first),
                ),
                if (widget.id != null && x['can_reset'] == true && cap.text.isNotEmpty)
                  ActButton(label: S.t('Start the data limit again'), icon: Icons.restart_alt_rounded, variant: SnVariant.secondary, size: SnSize.medium,
                      run: () => send(context, '/api/m/accounts/${widget.id}/reset-cap')),
              ]),
              FieldGroup(title: S.t('Own speed (instead of the plan)'), children: [
                Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Expanded(child: SnField(controller: down, autocorrect: false, decoration: InputDecoration(labelText: S.t('Download'), hintText: '5M', errorText: errors['download_speed']))),
                  const SizedBox(width: 10),
                  Expanded(child: SnField(controller: up, autocorrect: false, decoration: InputDecoration(labelText: S.t('Upload'), hintText: '2M', errorText: errors['upload_speed']))),
                ]),
                SnField(controller: notes, minLines: 2, maxLines: 4, decoration: InputDecoration(labelText: S.t('Note'), hintText: S.t('Name, house, phone…'))),
              ]),
            ]),
    );
  }
}
