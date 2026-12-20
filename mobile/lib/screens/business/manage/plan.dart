import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../../core/api.dart';
import '../../../core/format.dart';
import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/form_bits.dart';
import '../../../ui/kit.dart';
import '../../../ui/page_bits.dart';
import '../../../ui/pin_wait.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';

/// The SafeNet plan: how long it lasts, choosing a plan and months, and paying from the balance or by mobile money.
class PlanScreen extends StatefulWidget {
  const PlanScreen({super.key});

  @override
  State<PlanScreen> createState() => _PlanScreenState();
}

class _PlanScreenState extends State<PlanScreen> {
  final phone = TextEditingController();
  int? plan;
  int months = 1;
  bool useBalance = true, filled = false, busy = false;
  String? error;

  @override
  void dispose() {
    phone.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> load() async {
    final d = await context.read<Session>().api.get('/api/m/billing');
    if (!filled) {
      filled = true;
      final plans = d['plans'] as List;
      final mine = (d['plan'] as Map?)?['id'];
      plan = (plans.any((p) => p['id'] == mine) ? mine : plans.firstOrNull?['id']) as int?;
      phone.text = '${d['phone'] ?? ''}';
      final m = (d['months'] as List).cast<num>();
      months = m.isEmpty ? 1 : m.first.toInt();
    }
    return d;
  }

  Future<void> wait(Map payment, Future<void> Function() reload) async {
    if (payment['status'] == 'pending') {
      await PinWait.show(context, PinWait(
        path: '/api/m/billing/payments/${payment['reference']}',
        payment: payment,
        paid: (p) => (S.t('Payment received'), S.t('Your SafeNet plan runs until {date}.', {'date': dayName(p['ends'] as String?)})),
        late: S.t("If you've paid, your plan will update by itself."),
      ));
    }
    if (!mounted) return;
    final s = context.read<Session>();
    try {
      s.refresh(await s.api.get('/api/m/me'));                // the rest of the app opens again
    } catch (_) {}
    await reload();
  }

  Future<void> pay(Future<void> Function() reload) async {
    final api = context.read<Session>().api;
    setState(() {
      busy = true;
      error = null;
    });
    Map<String, dynamic>? r;
    try {
      r = await api.post('/api/m/billing/pay', {'plan_id': plan, 'months': months, 'phone': phone.text.trim(), 'use_balance': useBalance});
    } on ApiError catch (e) {
      error = noAnswer(e) ? S.t('No answer from SafeNet. Check your payments below before trying again.') : e.message;
    }
    if (!mounted) return;
    setState(() => busy = false);
    if (r == null) return reload();
    if (r['status'] == 'paid') toast(context, '${r['message'] ?? S.t('Payment received')}');
    await wait(r, reload);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('SafeNet plan'))),
        body: Loader<Map<String, dynamic>>(
          load: load,
          waiting: const SkeletonList(hero: true),
          builder: (context, d, reload) {
            final cur = '${d['currency']}';
            final plans = (d['plans'] as List).cast<Map>();
            final agent = d['agent'] as Map?;
            final chosen = plans.where((p) => p['id'] == plan).firstOrNull;
            final price = chosen == null ? 0 : (chosen['amounts'] as Map)['$months'] as num;
            final sms = (d['sms_due'] as Map)['amount'] as num;
            final total = price + sms;
            final balance = d['balance'] as num;
            var fromBalance = useBalance ? (balance < total ? balance : total) : 0;
            // a small rest can't be sent as a prompt, so the server takes less from the balance
            final least = d['least_push'] as num;
            if (total - fromBalance > 0 && total - fromBalance < least) fromBalance = (total - least).clamp(0, total);
            final rest = total - fromBalance;
            final rate = d['fee_percent'] as num;
            final pays = rest <= 0 ? 0 : (double.parse((rest * 100 / (100 - rate)).toStringAsFixed(6))).ceil();
            return RefreshIndicator(
              onRefresh: reload,
              child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 32), children: [
                _Status(d: d),
                if (agent != null) ...[
                  const SizedBox(height: 12),
                  SnCard(
                    child: SnTile(
                      leading: const SnBadge(Icons.support_agent_rounded, color: Colors.teal),
                      title: Text('${agent['name']}'),
                      subtitle: Text(S.t('Your SafeNet agent')),
                      trailing: agent['phone'] == null ? null : SnIconButton(icon: const Icon(Icons.call_outlined), tooltip: S.t('Call'), onPressed: () => launchUrl(Uri.parse('tel:${agent['phone']}'))),
                    ),
                  ),
                ],
                if (d['can_pay'] != true) ...[
                  const SizedBox(height: 12),
                  SnNotice(S.t('Only the owner can pay for the SafeNet plan.')),
                ] else if (plans.isNotEmpty) ...[
                  SectionTitle(S.t('Choose a plan')),
                  for (final p in plans) _PlanCard(p: p, selected: p['id'] == plan, onTap: () => setState(() => plan = p['id'] as int)),
                  SectionTitle(S.t('For how long?')),
                  Wrap(spacing: 8, runSpacing: 8, children: [
                    for (final m in (d['months'] as List).cast<num>())
                      SnChip(label: Text(_months(m)), selected: months == m, onSelected: (_) => setState(() => months = m.toInt())),
                  ]),
                  const SizedBox(height: 20),
                  if (d['ready'] != true && balance < total)
                    SnNotice(S.t('Online payment is not available right now. Please contact SafeNet.'), color: kWarn)
                  else
                    FieldGroup(title: S.t('Pay'), children: [
                      FactRow('${chosen?['name'] ?? ''}, ${_months(months)}', money(price, cur)),
                      if (sms > 0) FactRow(S.t('{n} SMS sent', {'n': (d['sms_due'] as Map)['count']}), money(sms, cur)),
                      if (balance > 0)
                        SwitchRow(title: S.t('Use my balance'), subtitle: S.t('You have {amount}', {'amount': money(balance, cur)}), value: useBalance,
                            onChanged: (v) => setState(() => useBalance = v)),
                      if (fromBalance > 0) FactRow(S.t('From your balance'), '− ${money(fromBalance, cur)}', color: kGood),
                      if (rest > 0) ...[
                        if (pays > rest) FactRow(S.t('Mobile-money fee'), money(pays - rest, cur)),
                        SnField(
                          controller: phone,
                          keyboardType: TextInputType.phone,
                          decoration: InputDecoration(labelText: S.t('Number that pays'), hintText: '07XX XXX XXX', prefixIcon: const Icon(Icons.phone_iphone_rounded)),
                        ),
                      ],
                      Divider(height: 1, color: Sn.line(context)),
                      FactRow(S.t('You pay'), money(rest > 0 ? pays : 0, cur), strong: true),
                      if (error != null) Text(error!, style: const TextStyle(color: kBad)),
                      SnButton.icon(
                        onPressed: busy || chosen == null ? null : () => pay(reload),
                        loading: busy,
                        icon: const Icon(Icons.lock_outline_rounded),
                        label: Text(rest > 0 ? S.t('Pay {amount}', {'amount': money(pays, cur)}) : S.t('Pay from my balance')),
                      ),
                    ]),
                ],
                SectionTitle(S.t('Payments')),
                SnCard(
                  child: (d['history'] as List).isEmpty
                      ? EmptyView(icon: Icons.receipt_long_outlined, text: S.t('None yet.'))
                      : Column(children: [
                          for (final p in (d['history'] as List).cast<Map>())
                            SnTile(
                              title: Text('${p['plan'] ?? ''} · ${_months(p['months'] as num)}'),
                              subtitle: Text([
                                when(p['created'] as String?),
                                if (p['by_safenet'] == true) S.t('Added by SafeNet'),
                                if (p['ends'] != null && p['status'] == 'paid') S.t('until {date}', {'date': dayName(p['ends'] as String?)}),
                                if (p['status'] == 'failed' && p['message'] != null) '${p['message']}',
                              ].join(' · ')),
                              trailing: Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
                                Text(money(p['amount'] as num, cur), style: const TextStyle(fontWeight: FontWeight.w700)),
                                const SizedBox(height: 4),
                                Pill(S.t('${p['status']}'), color: stateColor('${p['status']}')),
                              ]),
                              onTap: p['status'] == 'pending' ? () => wait(p, reload) : null,
                            ),
                        ]),
                ),
              ]),
            );
          },
        ),
      );
}

String _months(num n) => n == 1 ? S.t('1 month') : S.t('{n} months', {'n': n});

class _Status extends StatelessWidget {
  const _Status({required this.d});
  final Map d;

  @override
  Widget build(BuildContext context) {
    final state = '${d['state']}';
    final left = (d['days_left'] as num?)?.toInt();
    final bad = state == 'expired' || state == 'suspended', soon = state == 'grace' || (left != null && left <= 5 && !bad);
    final (label, icon) = switch (state) {
      'trial' => (S.t('Free trial'), Icons.hourglass_bottom_rounded),
      'active' => (S.t('Active'), Icons.verified_rounded),
      'grace' => (S.t('Time to renew'), Icons.warning_amber_rounded),
      'expired' => (S.t('Expired'), Icons.error_outline_rounded),
      'suspended' => (S.t('Suspended'), Icons.block_rounded),
      _ => (S.t('Free of charge'), Icons.favorite_rounded),
    };
    final text = switch (state) {
      'expired' => S.t('Your Wi-Fi is paused. Renew and it comes back at once.'),
      'grace' => S.t('Your plan ended on {date}. Wi-Fi keeps working until {until}.', {'date': dayName(d['ends'] as String?), 'until': dayName(d['service_until'] as String?)}),
      _ when d['ends'] != null => S.t('Until {date}', {'date': dayName(d['ends'] as String?)}),
      _ => S.t('Nothing to pay.'),
    };
    return Container(
      padding: const EdgeInsets.all(20),
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(Sn.r4),
        gradient: bad
            ? const LinearGradient(colors: [Color(0xFF8E1B1B), kBad])
            : soon
                ? const LinearGradient(colors: [Color(0xFF8A5A00), Color(0xFFC98A0C)])
                : Sn.gradient,
      ),
      child: Row(children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [Icon(icon, size: 16, color: Colors.white70), const SizedBox(width: 6), Text(label, style: const TextStyle(color: Colors.white70, fontWeight: FontWeight.w600))]),
            const SizedBox(height: 8),
            Text('${(d['plan'] as Map?)?['name'] ?? 'SafeNet'}', style: const TextStyle(color: Colors.white, fontSize: 26, fontWeight: FontWeight.w800, letterSpacing: -0.5)),
            const SizedBox(height: 4),
            Text(text, style: const TextStyle(color: Colors.white, height: 1.35)),
          ]),
        ),
        if (left != null && !bad) ...[
          const SizedBox(width: 12),
          SizedBox(
            width: 78,
            height: 78,
            child: Stack(alignment: Alignment.center, children: [
              Positioned.fill(child: SnRing(value: (left / 30).clamp(0, 1), color: Colors.white, track: Colors.white24, strokeWidth: 7)),
              Column(mainAxisSize: MainAxisSize.min, children: [
                Text('$left', style: const TextStyle(color: Colors.white, fontSize: 22, fontWeight: FontWeight.w800, height: 1)),
                Text(S.t('days'), style: const TextStyle(color: Colors.white70, fontSize: 11)),
              ]),
            ]),
          ),
        ],
      ]),
    );
  }
}

class _PlanCard extends StatelessWidget {
  const _PlanCard({required this.p, required this.selected, required this.onTap});
  final Map p;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    String many(String label, Object? n) => n == null ? '$label: ∞' : '$label: $n';
    return SnCard(
      margin: const EdgeInsets.only(bottom: 10),
      borderColor: selected ? kAccent : null,
      onTap: onTap,
      padding: const EdgeInsets.all(16),
      child: Row(children: [
        Icon(selected ? Icons.check_circle_rounded : Icons.circle_outlined, color: selected ? kAccent : Sn.muted(context)),
        const SizedBox(width: 14),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('${p['name']}', style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 16)),
            if (p['about'] != null && '${p['about']}'.isNotEmpty) Text('${p['about']}', style: TextStyle(color: Sn.muted(context), fontSize: 12.5)),
            const SizedBox(height: 4),
            Text([many(S.t('Sites'), p['sites']), many(S.t('Routers'), p['routers']), many(S.t('Customers'), p['customers'])].join(' · '),
                style: TextStyle(color: Sn.muted(context), fontSize: 12.5)),
          ]),
        ),
        const SizedBox(width: 10),
        Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
          Text(money(p['monthly'] as num, '${p['currency']}'), style: const TextStyle(fontWeight: FontWeight.w800)),
          Text(S.t('a month'), style: TextStyle(color: Sn.muted(context), fontSize: 12)),
        ]),
      ]),
    );
  }
}
