import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../core/format.dart';
import '../../core/session.dart';
import '../../core/strings.dart';
import '../../ui/kit.dart';
import '../../ui/phone_bits.dart';
import '../../ui/widgets.dart';

/// Everything about one payment: why it failed, the phone (copy, call, WhatsApp), the code and the reference.
/// Gives back the payment when "Check again" changed it.
class PaymentSheet extends StatefulWidget {
  const PaymentSheet({super.key, required this.payment, required this.currency});
  final Map<String, dynamic> payment;
  final String currency;

  @override
  State<PaymentSheet> createState() => _PaymentSheetState();
}

class _PaymentSheetState extends State<PaymentSheet> {
  late Map<String, dynamic> p = widget.payment;
  bool busy = false;

  Future<void> check() async {
    setState(() => busy = true);
    final r = await attempt(context, () => context.read<Session>().api.post('/api/m/payments/${p['id']}/check'));
    if (!mounted) return;
    setState(() => busy = false);
    if (r == null) return;
    if (r['status'] != p['status']) {
      Navigator.pop(context, r);
    } else {
      setState(() => p = r);
      toast(context, S.t('No change yet.'));
    }
  }

  @override
  Widget build(BuildContext context) {
    final s = context.read<Session>();
    final status = p['status'] as String;
    final color = stateColor(status);
    return SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 16),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Row(children: [
            Expanded(child: Text(money(p['amount'] as num, widget.currency), style: Theme.of(context).textTheme.headlineSmall?.copyWith(fontWeight: FontWeight.w800))),
            Pill(S.t(status), color: color),
          ]),
          Text('${p['package'] ?? ''}', style: TextStyle(color: Theme.of(context).colorScheme.outline)),
          if (p['reason'] != null) ...[
            const SizedBox(height: 12),
            Container(
              padding: const EdgeInsets.all(14),
              decoration: BoxDecoration(color: color.withValues(alpha: 0.1), borderRadius: BorderRadius.circular(14)),
              child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Icon(status == 'failed' ? Icons.error_outline_rounded : Icons.info_outline_rounded, color: color, size: 20),
                const SizedBox(width: 10),
                Expanded(child: Text('${p['reason']}', style: const TextStyle(fontWeight: FontWeight.w600))),
              ]),
            ),
          ],
          const SizedBox(height: 14),
          PhoneActions(p['phone'] as String, label: p['name'] as String? ?? S.t('Paid by')),
          if (p['gift_phone'] != null) ...[
            const SizedBox(height: 10),
            PhoneActions(p['gift_phone'] as String, label: S.t('Code sent to')),
          ],
          const SizedBox(height: 10),
          if (p['code'] != null) _row(S.t('Code'), '${p['code']}', copy: true),
          _row(S.t('Reference'), '${p['reference']}', copy: true),
          if (p['channel'] != null) _row(S.t('Network'), '${p['channel']}'),
          if (p['site'] != null) _row(S.t('Site'), '${p['site']}'),
          _row(S.t('Started'), when(p['created'] as String?)),
          if (p['paid'] != null) _row(S.t('Paid on'), when(p['paid'] as String?)),
          if (status == 'pending' && s.can('change')) ...[
            const SizedBox(height: 12),
            SnButton.icon(loading: busy, onPressed: busy ? null : check, icon: const Icon(Icons.refresh_rounded), label: Text(S.t('Check again'))),
          ],
        ]),
      ),
    );
  }

  Widget _row(String k, String v, {bool copy = false}) => Padding(
        padding: EdgeInsets.symmetric(vertical: copy ? 0 : 6),
        child: Row(children: [
          SizedBox(width: 100, child: Text(k, style: TextStyle(color: Theme.of(context).colorScheme.outline))),
          Expanded(child: Text(v, style: const TextStyle(fontWeight: FontWeight.w600))),
          if (copy) CopyButton(v),
        ]),
      );
}
