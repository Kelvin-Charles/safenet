import 'package:flutter/material.dart';

import '../core/api.dart';
import '../core/strings.dart';
import '../screens/business/manage/plan.dart';
import 'theme.dart';
import '../ui/kit.dart';
import 'page_bits.dart';

/// Loads data once (and on pull-to-refresh), with loading and error states.
class Loader<T> extends StatefulWidget {
  const Loader({super.key, required this.load, required this.builder, this.reloadKey, this.waiting});
  final Future<T> Function() load;
  final Widget Function(BuildContext context, T data, Future<void> Function() reload) builder;
  final Object? reloadKey;
  final Widget? waiting;        // instead of the grey shapes while it loads

  @override
  State<Loader<T>> createState() => _LoaderState<T>();
}

class _LoaderState<T> extends State<Loader<T>> {
  T? data;
  Object? error;

  @override
  void initState() {
    super.initState();
    reload();
  }

  @override
  void didUpdateWidget(covariant Loader<T> old) {
    super.didUpdateWidget(old);
    if (old.reloadKey != widget.reloadKey) {
      data = null;
      reload();
    }
  }

  Future<void> reload() async {
    try {
      final d = await widget.load();
      if (mounted) setState(() {
        data = d;
        error = null;
      });
    } catch (e) {
      if (mounted) setState(() => error = e);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (data != null) return widget.builder(context, data as T, reload);
    if (error != null) return ErrorView(message: '$error', error: error, onRetry: () {
      setState(() => error = null);
      reload();
    });
    return widget.waiting ?? const SkeletonList();
  }
}

/// Grey shapes where the page will be, softly pulsing: the page feels faster than behind a spinner.
class SkeletonList extends StatefulWidget {
  const SkeletonList({super.key, this.hero = false});
  final bool hero;

  @override
  State<SkeletonList> createState() => _SkeletonListState();
}

class _SkeletonListState extends State<SkeletonList> with SingleTickerProviderStateMixin {
  late final c = AnimationController(vsync: this, duration: const Duration(milliseconds: 900))..repeat(reverse: true);

  @override
  void dispose() {
    c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    Widget box(double h, {double? w, double r = 8}) =>
        Container(height: h, width: w, decoration: BoxDecoration(color: Sn.line(context), borderRadius: BorderRadius.circular(r)));
    return Semantics(
      label: S.t('Loading'),
      child: FadeTransition(
        opacity: Tween(begin: 0.45, end: 1.0).animate(CurvedAnimation(parent: c, curve: Curves.easeInOut)),
        child: ListView(physics: const NeverScrollableScrollPhysics(), shrinkWrap: true, padding: const EdgeInsets.fromLTRB(16, 8, 16, 16), children: [
          if (widget.hero) ...[box(190, r: 24), const SizedBox(height: 16)],
          for (var i = 0; i < 5; i++)
            Container(
              margin: const EdgeInsets.only(bottom: 12),
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(color: Sn.surface(context), borderRadius: BorderRadius.circular(Sn.r3)),
              child: Row(children: [
                box(42, w: 42, r: 13),
                const SizedBox(width: 14),
                Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [box(13, w: i.isEven ? 170 : 130), const SizedBox(height: 9), box(10, w: i.isEven ? 100 : 150)])),
              ]),
            ),
        ]),
      ),
    );
  }
}

class ErrorView extends StatelessWidget {
  const ErrorView({super.key, required this.message, required this.onRetry, this.error});
  final String message;
  final Object? error;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    final e = error;
    final expired = e is ApiError && e.status == 402;          // the SafeNet plan is over: renew it here
    final offline = e is ApiError && e.status == 0;
    final (icon, color) = expired ? (Icons.workspace_premium_rounded, kGold) : (offline ? Icons.wifi_off_rounded : Icons.error_outline_rounded, kBad);
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(32),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          Container(
            width: 84,
            height: 84,
            decoration: BoxDecoration(color: color.withValues(alpha: 0.12), shape: BoxShape.circle),
            child: Icon(icon, size: 40, color: color),
          ),
          const SizedBox(height: 16),
          if (expired) Padding(padding: const EdgeInsets.only(bottom: 6), child: Text(S.t('Your SafeNet plan has ended'), style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 18))),
          Text(message, textAlign: TextAlign.center, style: const TextStyle(height: 1.45)),
          const SizedBox(height: 20),
          if (expired) ...[
            SnButton.icon(
              onPressed: () async {
                await Navigator.push(context, MaterialPageRoute(builder: (_) => const PlanScreen()));
                onRetry();
              },
              icon: const Icon(Icons.workspace_premium_rounded),
              label: Text(S.t('Renew')),
            ),
            const SizedBox(height: 8),
          ],
          SnButton.icon(variant: expired ? SnVariant.ghost : SnVariant.secondary, size: SnSize.medium, onPressed: onRetry, icon: const Icon(Icons.refresh_rounded), label: Text(S.t('Try again'))),
        ]),
      ),
    );
  }
}

class EmptyView extends StatelessWidget {
  const EmptyView({super.key, required this.icon, required this.text});
  final IconData icon;
  final String text;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 36, horizontal: 28),
        child: Column(children: [
          Container(
            width: 72,
            height: 72,
            decoration: BoxDecoration(color: Sn.sunken(context), shape: BoxShape.circle),
            child: Icon(icon, size: 32, color: Sn.muted(context)),
          ),
          const SizedBox(height: 14),
          Center(child: Text(text, textAlign: TextAlign.center, style: TextStyle(color: Sn.muted(context), height: 1.4))),
        ]),
      );
}

class SectionTitle extends StatelessWidget {
  const SectionTitle(this.text, {super.key, this.trailing});
  final String text;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.fromLTRB(4, 20, 4, 10),
        child: Row(children: [
          Expanded(child: Text(text, style: Theme.of(context).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700))),
          if (trailing != null) trailing!,
        ]),
      );
}

/// A small number tile: icon, label, value.
class StatTile extends StatelessWidget {
  const StatTile({super.key, required this.icon, required this.label, required this.value, this.color, this.sub, this.subColor, this.onTap});
  final IconData icon;
  final String label;
  final String value;
  final String? sub;
  final Color? color, subColor;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final c = color ?? Theme.of(context).colorScheme.primary;
    return SnCard(
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisAlignment: MainAxisAlignment.start, children: [
            Row(children: [
              SnBadge(icon, color: c, size: 32),
              const SizedBox(width: 8),
              Expanded(child: Text(label, maxLines: 2, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 12.5, height: 1.2, fontWeight: FontWeight.w600, color: Sn.muted(context)))),
            ]),
            const SizedBox(height: 10),
            FittedBox(fit: BoxFit.scaleDown, child: Text(value, style: Theme.of(context).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w800, letterSpacing: -0.3))),
            if (sub != null) Text(sub!, style: Theme.of(context).textTheme.labelSmall?.copyWith(color: subColor ?? c)),
          ]),
        ),
      ),
    );
  }
}

class Pill extends StatelessWidget {
  const Pill(this.text, {super.key, this.color});
  final String text;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    final c = color ?? Theme.of(context).colorScheme.outline;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
      decoration: BoxDecoration(color: c.withValues(alpha: 0.13), borderRadius: BorderRadius.circular(20)),
      child: Text(text, style: TextStyle(color: c, fontSize: 11.5, fontWeight: FontWeight.w700)),
    );
  }
}

Color stateColor(String? state) => switch (state) {
      'active' => kGood,
      'unused' => kAccent,
      'expired' => Colors.grey,
      'disabled' => kBad,
      'paid' => kGood,
      'pending' => kWarn,
      'failed' || 'review' => kBad,
      _ => Colors.grey,
    };

String stateLabel(String? state) => switch (state) {
      'active' => S.t('Active'),
      'unused' => S.t('Unused'),
      'expired' => S.t('Expired'),
      'disabled' => S.t('Disabled'),
      _ => S.t(state ?? ''),
    };

void toast(BuildContext context, String text, {bool error = false}) => snToast(context, text, error: error);

Future<bool> confirm(BuildContext context, String question, {String? yes, bool danger = false}) async {
  final r = await showSnDialog<bool>(
    context: context,
    builder: (c) => SnDialog(
      content: Text(question),
      actions: [
        SnButton(variant: SnVariant.secondary, size: SnSize.medium, onPressed: () => Navigator.pop(c, false), child: Text(S.t('Cancel'))),
        SnButton(
          variant: danger ? SnVariant.danger : SnVariant.primary,
          size: SnSize.medium,
          onPressed: () => Navigator.pop(c, true),
          child: Text(yes ?? 'OK'),
        ),
      ],
    ),
  );
  return r == true;
}

/// Runs an API call, showing its error as a message. Returns null on failure.
Future<T?> attempt<T>(BuildContext context, Future<T> Function() call) async {
  try {
    return await call();
  } on ApiError catch (e) {
    if (context.mounted) toast(context, e.message, error: true);
  }
  return null;
}


/// "Powered by Safezone Tech" at the bottom of screens.
class PoweredBy extends StatelessWidget {
  const PoweredBy({super.key, this.light = false});
  final bool light;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 14),
        child: Row(mainAxisAlignment: MainAxisAlignment.center, children: [
          Icon(Icons.bolt_rounded, size: 14, color: light ? Colors.white54 : Theme.of(context).colorScheme.outline),
          const SizedBox(width: 4),
          Text.rich(
            TextSpan(children: [
              TextSpan(text: S.lang == 'sw' ? 'Inaendeshwa na ' : 'Powered by '),
              const TextSpan(text: 'Safezone Tech', style: TextStyle(fontWeight: FontWeight.w800)),
            ]),
            style: TextStyle(fontSize: 12, letterSpacing: 0.2, color: light ? Colors.white54 : Theme.of(context).colorScheme.outline),
          ),
        ]),
      );
}
