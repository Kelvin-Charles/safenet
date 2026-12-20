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
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';

/// Withdraw the balance: how much and where to, the password, then the code sent to the business phone.
class WithdrawScreen extends StatefulWidget {
  const WithdrawScreen({super.key});

  @override
  State<WithdrawScreen> createState() => _WithdrawScreenState();
}

class _WithdrawScreenState extends State<WithdrawScreen> {
  final amount = TextEditingController(), phone = TextEditingController(), till = TextEditingController(), account = TextEditingController(),
      holder = TextEditingController(), password = TextEditingController();
  String method = 'mobile', bank = '', network = '';
  bool filled = false, busy = false, hide = true;
  String? error;

  @override
  void dispose() {
    for (final c in [amount, phone, till, account, holder, password]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<Map<String, dynamic>> load() async {
    final d = await context.read<Session>().api.get('/api/m/withdraw');
    if (!filled) {
      filled = true;
      phone.text = '${d['phone'] ?? ''}';
      final ways = d['methods'] as List;
      if (ways.isNotEmpty && !ways.any((m) => m['id'] == method)) method = '${ways.first['id']}';
    }
    return d;
  }

  Future<void> code(Map w, Future<void> Function() reload) async {
    final done = await openPage<bool>(context, WithdrawCodeScreen(withdrawal: w));
    if (!mounted) return;
    done == true ? Navigator.pop(context, true) : await reload();
  }

  Future<void> ask(Map d, Future<void> Function() reload) async {
    final api = context.read<Session>().api;
    setState(() {
      busy = true;
      error = null;
    });
    Map<String, dynamic>? r;
    try {
      r = await api.post('/api/m/withdraw', {
        'amount': amount.text.trim(), 'method': method, 'phone': phone.text.trim(), 'password': password.text, 'account_name': holder.text.trim(),
        if (method == 'lipa') ...{'lipa_namba': till.text.trim(), 'lipa_network': network},
        if (method == 'bank') ...{'bank_name': bank, 'bank_account': account.text.trim()},
      });
    } on ApiError catch (e) {
      error = noAnswer(e) ? S.t('No answer from SafeNet. Check your withdrawals in Earnings before trying again.') : e.message;
    }
    if (!mounted) return;
    setState(() => busy = false);
    if (r == null) return;
    password.clear();
    if (r['confirm'] == true) return code(r, reload);
    toast(context, '${r['message']}');
    Navigator.pop(context, true);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('Withdraw'))),
        body: Loader<Map<String, dynamic>>(
          load: load,
          waiting: const SkeletonList(hero: true),
          builder: (context, d, reload) {
            final cur = '${d['currency']}';
            if (d['platform'] != true) {
              return EmptyView(icon: Icons.account_balance_rounded, text: S.t('Your sales go straight to your own account, so there is nothing to withdraw here.'));
            }
            final balance = d['balance'] as num;
            final ways = (d['methods'] as List).cast<Map>();
            final way = ways.where((m) => m['id'] == method).firstOrNull;
            final fee = way?['fee'] as num? ?? 0, least = way?['least'] as num? ?? 0;
            final a = int.tryParse(amount.text) ?? 0;
            final waiting = d['waiting'] as Map?;
            return ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 32), children: [
              Container(
                padding: const EdgeInsets.all(20),
                decoration: BoxDecoration(borderRadius: BorderRadius.circular(Sn.r4), gradient: const LinearGradient(colors: [Color(0xFF0B7A3B), kGood])),
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(S.t('You can withdraw'), style: const TextStyle(color: Colors.white70, fontWeight: FontWeight.w600)),
                  const SizedBox(height: 4),
                  Text(money(balance, cur), style: const TextStyle(color: Colors.white, fontSize: 32, fontWeight: FontWeight.w800, letterSpacing: -0.5)),
                ]),
              ),
              const SizedBox(height: 14),
              if (waiting != null) ...[
                SnNotice(S.t('{amount} to {to} is waiting for the code we sent by SMS.', {'amount': money(waiting['amount'] as num, cur), 'to': waiting['to']}),
                    color: kWarn, icon: Icons.sms_outlined, action: S.t('Enter the code'), onAction: () => code(waiting, reload)),
                const SizedBox(height: 14),
              ],
              FieldGroup(title: S.t('How much?'), children: [
                SnField(
                  controller: amount,
                  keyboardType: TextInputType.number,
                  inputFormatters: [FilteringTextInputFormatter.digitsOnly],
                  onChanged: (_) => setState(() {}),
                  style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800),
                  decoration: InputDecoration(
                    labelText: S.t('Amount ({cur})', {'cur': cur}),
                    helperText: S.t('At least {amount}', {'amount': money(least, cur)}),
                    suffixIcon: SnButton(variant: SnVariant.ghost, size: SnSize.small, onPressed: balance <= 0 ? null : () => setState(() => amount.text = '${balance.floor()}'), child: Text(S.t('All'))),
                  ),
                ),
              ]),
              FieldGroup(title: S.t('Send it to'), children: [
                if (ways.length > 1)
                  for (final m in ways)
                    SnTile(
                      contentPadding: const EdgeInsets.symmetric(vertical: 4),
                      leading: SnBadge(switch (m['id']) { 'bank' => Icons.account_balance_rounded, 'lipa' => Icons.store_rounded, _ => Icons.phone_iphone_rounded },
                          color: method == m['id'] ? kAccent : Colors.blueGrey),
                      title: Text('${m['name']}'),
                      subtitle: Text((m['fee'] as num) > 0 ? S.t('Fee {amount}', {'amount': money(m['fee'] as num, cur)}) : S.t('No fee')),
                      trailing: Icon(method == m['id'] ? Icons.check_circle_rounded : Icons.circle_outlined, color: method == m['id'] ? kAccent : null),
                      onTap: () => setState(() => method = '${m['id']}'),
                    ),
                if (method == 'lipa') ...[
                  SnField(controller: till, keyboardType: TextInputType.number, decoration: InputDecoration(labelText: S.t('Lipa Namba'))),
                  _pick(S.t('Network'), network, d['lipa_networks'] as List, (v) => setState(() => network = v)),
                ],
                if (method == 'bank') ...[
                  _pick(S.t('Bank'), bank, d['banks'] as List, (v) => setState(() => bank = v)),
                  SnField(controller: account, keyboardType: TextInputType.number, decoration: InputDecoration(labelText: S.t('Account number'))),
                ],
                SnField(
                  controller: phone,
                  keyboardType: TextInputType.phone,
                  decoration: InputDecoration(
                    labelText: method == 'mobile' ? S.t('Mobile money number') : S.t('Phone to tell when it is paid'),
                    hintText: '07XX XXX XXX',
                    prefixIcon: const Icon(Icons.phone_iphone_rounded),
                  ),
                ),
                SnField(controller: holder, textCapitalization: TextCapitalization.words,
                    decoration: InputDecoration(labelText: S.t('Account name'), helperText: S.t('The name registered on the number or account.'), prefixIcon: const Icon(Icons.badge_outlined))),
              ]),
              FieldGroup(children: [
                FactRow(S.t('From your balance'), money(a, cur)),
                if (fee > 0) FactRow(S.t('Fee'), '− ${money(fee, cur)}'),
                FactRow(S.t('You receive'), money(a > fee ? a - fee : 0, cur), strong: true, color: kGood),
                SnField(
                  controller: password,
                  obscureText: hide,
                  autofillHints: const [AutofillHints.password],
                  onChanged: (_) => setState(() {}),
                  decoration: InputDecoration(
                    labelText: S.t('Your SafeNet password'),
                    helperText: d['code_phone'] == null ? null : S.t('Then we send a code to {phone}.', {'phone': d['code_phone']}),
                    prefixIcon: const Icon(Icons.lock_outline_rounded),
                    suffixIcon: SnIconButton(icon: Icon(hide ? Icons.visibility_outlined : Icons.visibility_off_outlined), onPressed: () => setState(() => hide = !hide)),
                  ),
                ),
                if (error != null) Text(error!, style: const TextStyle(color: kBad)),
                SnButton.icon(
                  loading: busy,
                  onPressed: busy || a <= 0 || password.text.isEmpty ? null : () => ask(d, reload),
                  icon: const Icon(Icons.call_made_rounded),
                  label: Text(S.t('Withdraw')),
                ),
              ]),
            ]);
          },
        ),
      );

  Widget _pick(String label, String value, List items, ValueChanged<String> onChanged) => SnSelect<String>(
        label: label,
        value: value,
        items: {'': S.t('Choose…'), for (final x in items) '${x['id']}': '${x['name']}'},
        onChanged: onChanged,
      );
}

/// The six-digit code from the SMS: the payout goes out once it is right.
class WithdrawCodeScreen extends StatefulWidget {
  const WithdrawCodeScreen({super.key, required this.withdrawal});
  final Map withdrawal;

  @override
  State<WithdrawCodeScreen> createState() => _WithdrawCodeScreenState();
}

class _WithdrawCodeScreenState extends State<WithdrawCodeScreen> {
  late Map w = widget.withdrawal;
  final code = TextEditingController();
  String? busy, error;

  @override
  void dispose() {
    code.dispose();
    super.dispose();
  }

  Future<void> act(String action) async {
    final api = context.read<Session>().api;
    setState(() {
      busy = action;
      error = null;
    });
    Map<String, dynamic>? r;
    try {
      r = await api.post('/api/m/withdraw/${w['id']}', {'action': action, 'code': code.text.trim()});
    } on ApiError catch (e) {
      error = noAnswer(e) ? S.t('No answer from SafeNet. Check your withdrawals in Earnings before trying again.') : e.message;
    }
    if (!mounted) return;
    setState(() => busy = null);
    if (r == null) return;
    final now = r['withdrawal'] as Map;
    if ('${r['message'] ?? ''}'.isNotEmpty) toast(context, '${r['message']}', error: r['ok'] == false);
    if (now['status'] == 'verifying') {
      setState(() {
        w = now;
        code.clear();
      });
    } else {
      HapticFeedback.mediumImpact();
      Navigator.pop(context, action != 'cancel');
    }
  }

  @override
  Widget build(BuildContext context) {
    final cur = '${w['currency']}';
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Enter the code'))),
      body: ListView(padding: const EdgeInsets.fromLTRB(20, 12, 20, 32), children: [
        Center(child: SnBadge(Icons.sms_rounded, size: 76, color: kAccent)),
        const SizedBox(height: 18),
        Text(S.t('We sent a code to {phone}. It works for {n} minutes.', {'phone': w['sent_to'], 'n': w['minutes']}), textAlign: TextAlign.center, style: const TextStyle(height: 1.45)),
        const SizedBox(height: 18),
        SnCard(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
          child: Column(children: [
            FactRow(S.t('Send it to'), '${w['to']}'),
            FactRow(S.t('From your balance'), money(w['amount'] as num, cur)),
            FactRow(S.t('You receive'), money(w['received'] as num, cur), strong: true, color: kGood),
          ]),
        ),
        const SizedBox(height: 18),
        SnField(
          controller: code,
          autofocus: true,
          keyboardType: TextInputType.number,
          textAlign: TextAlign.center,
          maxLength: 6,
          autofillHints: const [AutofillHints.oneTimeCode],
          inputFormatters: [FilteringTextInputFormatter.digitsOnly],
          style: const TextStyle(fontSize: 30, fontWeight: FontWeight.w800, letterSpacing: 10),
          decoration: InputDecoration(hintText: '••••••', errorText: error),
          onChanged: (v) {
            setState(() => error = null);
            if (v.length == 6 && busy == null) act('confirm');
          },
        ),
        const SizedBox(height: 18),
        SnButton(loading: busy == 'confirm', onPressed: busy != null || code.text.length < 4 ? null : () => act('confirm'), child: Text(S.t('Confirm and send the money'))),
        const SizedBox(height: 8),
        if (w['can_resend'] == true)
          SnButton(variant: SnVariant.ghost, size: SnSize.medium, loading: busy == 'resend', onPressed: busy != null ? null : () => act('resend'), child: Text(S.t('Send a new code'))),
        SnButton(
          variant: SnVariant.ghost,
          size: SnSize.medium,
          onPressed: busy != null
              ? null
              : () async {
                  if (await confirm(context, S.t('Cancel this withdrawal?'), yes: S.t('Cancel withdrawal'), danger: true)) act('cancel');
                },
          child: Text(S.t('Cancel withdrawal'), style: const TextStyle(color: kBad)),
        ),
      ]),
    );
  }
}
