import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';

import '../core/format.dart';
import '../core/session.dart';
import '../core/strings.dart';
import 'kit.dart';
import 'theme.dart';

/// Waiting for someone to enter their mobile-money PIN, then how the payment ended. Asks `path` every 3 seconds for
/// 5 minutes; the payment is a map with status, pays, phone, currency and message.
class PinWait extends StatefulWidget {
  const PinWait({super.key, required this.path, required this.payment, required this.paid, required this.late});
  final String path;
  final Map payment;
  final (String, String) Function(Map payment) paid;
  final String late;

  static Future<void> show(BuildContext context, PinWait wait) =>
      showSnSheet<void>(context: context, isScrollControlled: true, isDismissible: false, builder: (_) => wait);

  @override
  State<PinWait> createState() => _PinWaitState();
}

class _PinWaitState extends State<PinWait> {
  late Map d = widget.payment;
  Timer? poll;
  bool asking = false;

  @override
  void initState() {
    super.initState();
    if (d['status'] != 'pending') return;
    final end = DateTime.now().add(const Duration(minutes: 5));
    poll = Timer.periodic(const Duration(seconds: 3), (t) async {
      if (DateTime.now().isAfter(end)) {
        t.cancel();
        if (mounted) setState(() {});
        return;
      }
      if (asking) return;
      asking = true;
      try {
        final r = await context.read<Session>().api.get(widget.path);
        if (!mounted) return;
        if (r['status'] != 'pending') {
          t.cancel();
          if (r['status'] == 'paid') HapticFeedback.mediumImpact();
        }
        setState(() => d = r);
      } catch (_) {
      } finally {
        asking = false;
      }
    });
  }

  @override
  void dispose() {
    poll?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final status = d['status'];
    final waiting = status == 'pending';
    final cur = '${d['currency'] ?? context.read<Session>().currency}';
    final (title, text) = switch (status) {
      'paid' => widget.paid(d),
      'pending' when poll?.isActive != true => (S.t('Still waiting'), widget.late),
      'pending' => (
          S.t('Enter your PIN on your phone'),
          S.t('A payment prompt for {amount} was sent to {phone}. Keep this screen open.', {'amount': money(d['pays'] as num?, cur), 'phone': localPhone(d['phone'] as String?)})
        ),
      'review' => (S.t('Payment needs checking'), S.t('SafeNet is checking this payment.')),
      _ => (S.t('Payment not completed'), '${d['message'] ?? S.t('Try again')}'),
    };
    final (icon, color) = switch (status) {
      'paid' => (Icons.check_circle_rounded, kGood),
      'pending' => (Icons.phonelink_ring_rounded, kAccent),
      'review' => (Icons.hourglass_top_rounded, kWarn),
      _ => (Icons.cancel_rounded, kBad),
    };
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(24, 8, 24, 24),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Center(
            child: Container(
              width: 96,
              height: 96,
              decoration: BoxDecoration(shape: BoxShape.circle, color: color.withValues(alpha: 0.12)),
              child: Icon(icon, size: 52, color: color),
            ),
          ),
          const SizedBox(height: 16),
          Text(title, textAlign: TextAlign.center, style: Theme.of(context).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w800)),
          const SizedBox(height: 8),
          Text(text, textAlign: TextAlign.center, style: const TextStyle(height: 1.4)),
          const SizedBox(height: 18),
          if (waiting && poll?.isActive == true) const SnProgressBar(),
          const SizedBox(height: 12),
          SnButton(variant: waiting ? SnVariant.ghost : SnVariant.primary, onPressed: () => Navigator.pop(context), child: Text(waiting ? S.t('Close') : S.t('Done'))),
        ]),
      ),
    );
  }
}
