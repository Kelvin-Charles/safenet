import 'package:flutter/material.dart';

import '../../../core/format.dart';
import '../../../core/strings.dart';
import '../../../ui/kit.dart';
import '../../../ui/page_bits.dart';
import '../../../ui/phone_bits.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';

/// Every time someone was on the Wi-Fi: who, how long, how much data.
class SessionsScreen extends StatefulWidget {
  const SessionsScreen({super.key});

  @override
  State<SessionsScreen> createState() => _SessionsScreenState();
}

class _SessionsScreenState extends State<SessionsScreen> {
  String search = '', status = '';

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('Connections'))),
        body: Column(children: [
          _Filters(
            hint: S.t('Code, phone address or IP'),
            onSearch: (v) => setState(() => search = v),
            value: status,
            choices: {'': S.t('All'), 'active': S.t('Online now'), 'closed': S.t('Ended')},
            onChoice: (v) => setState(() => status = v),
          ),
          Expanded(
            child: PagedList(
              path: '/api/m/sessions',
              query: {'search': search, 'status': status},
              empty: S.t('No connections found.'),
              emptyIcon: Icons.wifi_find_rounded,
              head: (_, d) => _Count(S.t('{n} connections', {'n': d['total']})),
              item: (context, r, _) => SnTile(
                leading: SnBadge(r['online'] == true ? Icons.wifi_rounded : Icons.wifi_off_rounded, color: r['online'] == true ? kGood : Colors.blueGrey),
                title: Text('${r['user']}'),
                subtitle: Text([when(r['start'] as String?), minutesLabel(((r['seconds'] as num) / 60).round()), if (r['where'] != null) r['where']].join(' · ')),
                trailing: Text(bytes((r['down'] as num) + (r['up'] as num)), style: const TextStyle(fontWeight: FontWeight.w700)),
                onTap: () => showSnSheet<void>(context: context, isScrollControlled: true, builder: (_) => _SessionSheet(r)),
              ),
            ),
          ),
        ]),
      );
}

class _SessionSheet extends StatelessWidget {
  const _SessionSheet(this.r);
  final Map r;

  @override
  Widget build(BuildContext context) => SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 20),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Row(children: [
              Expanded(child: Text('${r['user']}', style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800))),
              CopyButton('${r['user']}'),
              Pill(r['online'] == true ? S.t('Online now') : S.t('Ended'), color: r['online'] == true ? kGood : null),
            ]),
            const SizedBox(height: 10),
            FactRow(S.t('Connected'), when(r['start'] as String?)),
            if (r['stop'] != null) FactRow(S.t('Left'), when(r['stop'] as String?)),
            FactRow(S.t('Time online'), minutesLabel(((r['seconds'] as num) / 60).round())),
            FactRow(S.t('Downloaded'), bytes(r['down'] as num)),
            FactRow(S.t('Uploaded'), bytes(r['up'] as num)),
            if (r['mac'] != null) FactRow(S.t('Phone address (MAC)'), '${r['mac']}'),
            if (r['ip'] != null) FactRow('IP', '${r['ip']}'),
            if (r['where'] != null) FactRow(S.t('Where'), '${r['where']}'),
            if (r['ended'] != null) FactRow(S.t('Why it ended'), '${r['ended']}'),
          ]),
        ),
      );
}

/// Who tried to log in, and whether they got through.
class LoginLogScreen extends StatefulWidget {
  const LoginLogScreen({super.key});

  @override
  State<LoginLogScreen> createState() => _LoginLogScreenState();
}

class _LoginLogScreenState extends State<LoginLogScreen> {
  String search = '', status = '';

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('Login log'))),
        body: Column(children: [
          _Filters(
            hint: S.t('Code or username'),
            onSearch: (v) => setState(() => search = v),
            value: status,
            choices: {'': S.t('All'), 'ok': S.t('Let in'), 'refused': S.t('Refused')},
            onChoice: (v) => setState(() => status = v),
          ),
          Expanded(
            child: PagedList(
              path: '/api/m/login-log',
              query: {'search': search, 'status': status},
              empty: S.t('No logins found.'),
              emptyIcon: Icons.lock_open_rounded,
              head: (_, d) => _Count('${S.t('Let in')}: ${d['accepted']} · ${S.t('Refused')}: ${d['refused']}'),
              item: (context, r, _) => SnTile(
                leading: SnBadge(r['ok'] == true ? Icons.check_rounded : Icons.close_rounded, color: r['ok'] == true ? kGood : kBad),
                title: Text('${r['user']}'),
                subtitle: Text(when(r['at'] as String?)),
                trailing: Pill(r['ok'] == true ? S.t('Let in') : S.t('Refused'), color: r['ok'] == true ? kGood : kBad),
              ),
            ),
          ),
        ]),
      );
}

class _Count extends StatelessWidget {
  const _Count(this.text);
  final String text;

  @override
  Widget build(BuildContext context) =>
      Padding(padding: const EdgeInsets.fromLTRB(4, 4, 4, 10), child: Text(text, style: TextStyle(color: Sn.muted(context), fontWeight: FontWeight.w600, fontSize: 13)));
}

class _Filters extends StatelessWidget {
  const _Filters({required this.hint, required this.onSearch, required this.value, required this.choices, required this.onChoice});
  final String hint, value;
  final ValueChanged<String> onSearch, onChoice;
  final Map<String, String> choices;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(16, 4, 16, 8),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          SearchBox(hint: hint, onChanged: onSearch),
          const SizedBox(height: 10),
          Wrap(spacing: 8, children: [for (final e in choices.entries) SnChip(label: Text(e.value), selected: value == e.key, onSelected: (_) => onChoice(e.key))]),
        ]),
      );
}
