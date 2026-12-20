import 'package:fl_chart/fl_chart.dart';
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../core/format.dart';
import '../../core/session.dart';
import '../../core/strings.dart';
import '../../ui/theme.dart';
import '../../ui/widgets.dart';
import 'alerts.dart';
import 'manage/accounts.dart';
import 'manage/equipment.dart';
import 'manage/mikrotik.dart';
import 'manage/plan.dart';
import 'manage/sms.dart';
import 'manage/withdraw.dart';
import 'more.dart';
import 'shell.dart';
import 'voucher_print.dart';
import 'vouchers.dart';
import '../../ui/kit.dart';
import '../../ui/page_bits.dart';
import '../../ui/phone_bits.dart';

class HomeScreen extends StatelessWidget {
  const HomeScreen({super.key, required this.onTab});
  final void Function(int) onTab;

  @override
  Widget build(BuildContext context) {
    final s = context.watch<Session>();
    return Scaffold(
      appBar: SnAppBar(
        title: Text((s.me?['tenant']?['name'] as String?) ?? 'SafeNet'),
        actions: const [SiteButton(), AlertsBell(), SizedBox(width: 8)],
      ),
      body: Loader<Map<String, dynamic>>(
        reloadKey: s.api.siteId,
        waiting: const SkeletonList(hero: true),
        load: () => s.api.get('/api/m/dashboard'),
        builder: (context, d, reload) => RefreshIndicator(
          onRefresh: reload,
          child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 24), children: [
            if (_planNotice(context, s) case final Widget notice) Padding(padding: const EdgeInsets.only(bottom: 12), child: notice),
            _Hero(d: d, currency: s.currency, onWithdraw: !s.can('withdraw') || s.me?['tenant']?['payment_mode'] != 'platform' ? null : () async {
              if (await openPage<bool>(context, const WithdrawScreen()) == true) reload();
            }),
            if (s.can('change')) ...[
              const SizedBox(height: 16),
              Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                _Quick(Icons.add_rounded, S.t('Make vouchers'), kAccent, () async {
                  if (await makeVouchers(context)) reload();
                }),
                _Quick(Icons.print_rounded, S.t('Print'), Colors.indigo, () => showSnSheet<void>(context: context, isScrollControlled: true, builder: (_) => const PrintVouchersSheet())),
                if (s.can('customers') && s.can('sms')) _Quick(Icons.sms_rounded, S.t('Send SMS'), Colors.teal, () => openPage(context, const SmsScreen()))
                else _Quick(Icons.badge_rounded, S.t('Accounts'), Colors.teal, () => openPage(context, const AccountsScreen())),
                if (s.can('packages')) _Quick(Icons.settings_input_antenna_rounded, S.t('Equipment'), Colors.blueGrey, () => openPage(context, const EquipmentScreen()))
                else _Quick(Icons.receipt_long_rounded, S.t('Payments'), kGood, () => openPage(context, const PaymentsScreen())),
              ]),
            ],
            const SizedBox(height: 16),
            SnCard(
              child: IntrinsicHeight(
                child: Column(children: [
                  Expanded(child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                    _Now(Icons.sensors_rounded, '${d['online']}', S.t('Online now'), kGood, () => onTab(1)),
                    VerticalDivider(width: 1, color: Sn.line(context)),
                    _Now(Icons.swap_vert_rounded, bytes((d['down_today'] as num) + (d['up_today'] as num)), S.t('Data today'), kAccent, null),
                  ])),
                  Divider(height: 1, color: Sn.line(context)),
                  Expanded(child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                    _Now(Icons.confirmation_number_outlined, '${d['codes']['unused']}', S.t('Unused codes'), Colors.indigo, () => onTab(2)),
                    VerticalDivider(width: 1, color: Sn.line(context)),
                    _Now(Icons.timelapse_rounded, '${d['codes']['active']}', S.t('Codes in use'), kWarn, () => onTab(2)),
                  ])),
                ]),
              ),
            ),
            if ((d['pending_payments'] as int? ?? 0) > 0)
              Padding(
                padding: const EdgeInsets.only(top: 12),
                child: SnCard(
                  color: kWarn.withValues(alpha: 0.12),
                  child: SnTile(
                    leading: const Icon(Icons.hourglass_top_rounded, color: kWarn),
                    title: Text(S.t('{n} payments still pending', {'n': d['pending_payments']})),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => Navigator.push(context, MaterialPageRoute(builder: (_) => const PaymentsScreen(status: 'pending'))),
                  ),
                ),
              ),
            if ((d['mikrotiks'] as List? ?? const []).isNotEmpty) ...[
              SectionTitle(S.t('MikroTik routers')),
              for (final r in d['mikrotiks'] as List) MikrotikCard(router: r as Map, onDone: reload),
            ],
            SectionTitle(S.t('Last 7 days'), trailing: Text(money(_sum(d['week']), s.currency), style: const TextStyle(fontWeight: FontWeight.w600))),
            SnCard(child: Padding(padding: const EdgeInsets.fromLTRB(8, 20, 16, 8), child: SizedBox(height: 180, child: _WeekChart(week: d['week'] as List)))),
            if ((d['sites'] as List).length > 1) ...[
              SectionTitle(S.t('Sites this month')),
              SnCard(
                child: Column(children: [
                  for (final site in d['sites'] as List)
                    SnTile(
                      dense: true,
                      leading: const Icon(Icons.place_outlined),
                      title: Text(site['name'] as String),
                      trailing: Text(money(site['month'] as num, s.currency), style: const TextStyle(fontWeight: FontWeight.w600)),
                      onTap: () => s.pickSite(site['id'] as int),
                    ),
                ]),
              ),
            ],
            SectionTitle(S.t('Recent sales'),
                trailing: SnButton(variant: SnVariant.ghost, size: SnSize.small,
                    onPressed: () => Navigator.push(context, MaterialPageRoute(builder: (_) => const PaymentsScreen())),
                    child: Text(S.t('Payments')))),
            SnCard(
              child: (d['recent'] as List).isEmpty
                  ? EmptyView(icon: Icons.receipt_long_outlined, text: S.t('No sales yet.'))
                  : Column(children: [
                      for (final p in d['recent'] as List)
                        SnTile(
                          leading: CircleAvatar(backgroundColor: kGood.withValues(alpha: 0.12), child: const Icon(Icons.south_west_rounded, color: kGood, size: 20)),
                          title: Text('${p['package']}', maxLines: 1, overflow: TextOverflow.ellipsis),
                          subtitle: Text('${localPhone(p['phone'] as String?)} · ${ago(p['at'] as String?)}${p['site'] != null ? ' · ${p['site']}' : ''}',
                              maxLines: 1, overflow: TextOverflow.ellipsis),
                          trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                            Text(money(p['amount'] as num, s.currency), style: const TextStyle(fontWeight: FontWeight.w700)),
                            if (p['phone'] != null) CopyButton(plainPhone(p['phone'] as String)),
                          ]),
                        ),
                    ]),
            ),
          ]),
        ),
      ),
    );
  }

  /// The SafeNet plan ends soon (or has): say so where the owner looks first.
  static Widget? _planNotice(BuildContext context, Session s) {
    final plan = s.me?['tenant']?['plan'] as Map?;
    final left = (plan?['days_left'] as num?)?.toInt();
    if (plan == null || left == null || left > 5 || !s.can('withdraw')) return null;
    final over = plan['state'] == 'grace' || plan['state'] == 'expired';
    return SnNotice(
      over ? S.t('Renew now so your guests stay online.') : S.t('It ends on {date}.', {'date': dayName(plan['ends'] as String?)}),
      title: over ? S.t('Your SafeNet plan has ended') : (left <= 1 ? S.t('Your SafeNet plan ends tomorrow') : S.t('Your SafeNet plan ends in {n} days', {'n': left})),
      color: over ? kBad : kWarn,
      icon: Icons.workspace_premium_rounded,
      action: S.t('Renew'),
      onAction: () => openPage(context, const PlanScreen()),
    );
  }

  static num _sum(dynamic week) => (week as List).fold<num>(0, (a, x) => a + (x['total'] as num));
}

class _Hero extends StatelessWidget {
  const _Hero({required this.d, required this.currency, this.onWithdraw});
  final Map<String, dynamic> d;
  final String currency;
  final VoidCallback? onWithdraw;

  @override
  Widget build(BuildContext context) {
    final week = (d['week'] as List).map((x) => (x['total'] as num).toDouble()).toList();
    final today = (d['today']['total'] as num).toDouble(), before = week.length > 1 ? week[week.length - 2] : 0.0;
    final soft = Colors.white.withValues(alpha: 0.72);
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(borderRadius: BorderRadius.circular(Sn.r4), gradient: Sn.gradient),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Stack(children: [
          if (week.any((x) => x > 0)) Positioned(left: 190, right: 0, top: 16, height: 46, child: CustomPaint(painter: _Spark(week))),
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 18, 20, 22),
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Text('${d['greeting']}', style: TextStyle(color: soft, fontWeight: FontWeight.w600)),
              const SizedBox(height: 12),
              Text(S.t('Sales today'), style: TextStyle(color: soft, fontSize: 13)),
              FittedBox(
                fit: BoxFit.scaleDown,
                alignment: Alignment.centerLeft,
                child: Text(money(today, currency), style: const TextStyle(color: Colors.white, fontSize: 36, fontWeight: FontWeight.w800, letterSpacing: -1, height: 1.2)),
              ),
              const SizedBox(height: 4),
              Text('${d['today']['sales'] == 1 ? S.t('1 sale') : '${d['today']['sales']} ${S.t('sales')}'} · ${S.t('Yesterday')} ${compactMoney(before)}', style: TextStyle(color: soft, fontSize: 13)),
              const SizedBox(height: 10),
            ]),
          ),
        ]),
        Container(
          color: Colors.black.withValues(alpha: 0.18),
          padding: const EdgeInsets.fromLTRB(20, 12, 12, 12),
          child: Row(children: [
            Expanded(child: _HeroFigure(label: S.t('This month'), value: money(d['month']['total'] as num, currency))),
            if (d['balance'] != null) Expanded(child: _HeroFigure(label: S.t('Balance'), value: money(d['balance'] as num, currency))),
            if (onWithdraw != null && d['balance'] != null) SnButton(variant: SnVariant.light, size: SnSize.small, onPressed: onWithdraw, child: Text(S.t('Withdraw'))),
          ]),
        ),
      ]),
    );
  }
}

class _HeroFigure extends StatelessWidget {
  const _HeroFigure({required this.label, required this.value});
  final String label, value;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(right: 8),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(label, style: TextStyle(color: Colors.white.withValues(alpha: 0.72), fontSize: 12)),
          const SizedBox(height: 2),
          FittedBox(fit: BoxFit.scaleDown, child: Text(value, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 15))),
        ]),
      );
}

/// The week's sales as a soft line beside today's number.
class _Spark extends CustomPainter {
  const _Spark(this.v);
  final List<double> v;

  @override
  void paint(Canvas canvas, Size size) {
    final top = v.reduce((a, b) => a > b ? a : b);
    if (top <= 0 || v.length < 2) return;
    Offset at(int i) => Offset(size.width * i / (v.length - 1), size.height - 6 - v[i] / top * (size.height - 14));
    final line = Path()..moveTo(at(0).dx, at(0).dy);
    for (var i = 1; i < v.length; i++) {
      final a = at(i - 1), b = at(i), mid = (a.dx + b.dx) / 2;
      line.cubicTo(mid, a.dy, mid, b.dy, b.dx, b.dy);
    }
    canvas.drawPath(line, Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 2
      ..color = Colors.white.withValues(alpha: 0.28));
  }

  @override
  bool shouldRepaint(covariant _Spark old) => old.v != v;
}

/// One thing the owner does every day.
class _Quick extends StatelessWidget {
  const _Quick(this.icon, this.label, this.color, this.onTap);
  final IconData icon;
  final String label;
  final Color color;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => Expanded(
        child: Semantics(
          button: true,
          child: SnPressable(
            onTap: onTap,
            haptic: true,
            child: Column(children: [
              SnBadge(icon, color: color, size: 54),
              const SizedBox(height: 7),
              Text(label, textAlign: TextAlign.center, maxLines: 2, overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700, height: 1.15, color: Sn.ink(context))),
            ]),
          ),
        ),
      );
}

/// One of the four numbers of right now.
class _Now extends StatelessWidget {
  const _Now(this.icon, this.value, this.label, this.color, this.onTap);
  final IconData icon;
  final String value, label;
  final Color color;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Expanded(
        child: SnPressable(
          onTap: onTap,
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Row(children: [
              SnBadge(icon, color: color, size: 38),
              const SizedBox(width: 10),
              Expanded(
                child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.start, children: [
                  FittedBox(fit: BoxFit.scaleDown, child: Text(value, style: TextStyle(fontSize: 19, fontWeight: FontWeight.w800, height: 1.15, color: Sn.ink(context)))),
                  Text(label, maxLines: 2, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: 12, height: 1.2, color: Sn.muted(context))),
                ]),
              ),
            ]),
          ),
        ),
      );
}

class _WeekChart extends StatelessWidget {
  const _WeekChart({required this.week});
  final List week;

  @override
  Widget build(BuildContext context) {
    final c = Theme.of(context).colorScheme;
    final values = [for (final d in week) (d['total'] as num).toDouble()];
    final top = values.fold<double>(0, (a, b) => b > a ? b : a);
    return BarChart(BarChartData(
      maxY: top <= 0 ? 1 : top * 1.2,
      gridData: FlGridData(
          show: true,
          drawVerticalLine: false,
          getDrawingHorizontalLine: (_) => FlLine(color: c.outlineVariant.withValues(alpha: 0.4), strokeWidth: 1)),
      borderData: FlBorderData(show: false),
      titlesData: FlTitlesData(
        topTitles: const AxisTitles(),
        rightTitles: const AxisTitles(),
        leftTitles: AxisTitles(
            sideTitles: SideTitles(
                showTitles: true,
                reservedSize: 40,
                getTitlesWidget: (v, m) => v == m.max ? const SizedBox.shrink() : Text(compactMoney(v), style: TextStyle(fontSize: 10, color: c.outline)))),
        bottomTitles: AxisTitles(
            sideTitles: SideTitles(
                showTitles: true,
                getTitlesWidget: (v, m) => Padding(
                    padding: const EdgeInsets.only(top: 6),
                    child: Text('${week[v.toInt()]['label']}', style: TextStyle(fontSize: 11, color: c.outline))))),
      ),
      barTouchData: BarTouchData(
        touchTooltipData: BarTouchTooltipData(
          getTooltipItem: (g, _, rod, _) =>
              BarTooltipItem('${week[g.x]['date']}\n${compactMoney(rod.toY)}', const TextStyle(color: Colors.white, fontWeight: FontWeight.w600)),
        ),
      ),
      barGroups: [
        for (var i = 0; i < values.length; i++)
          BarChartGroupData(x: i, barRods: [
            BarChartRodData(
              toY: values[i],
              width: 18,
              color: i == values.length - 1 ? kAccent : c.primary.withValues(alpha: 0.75),
              borderRadius: const BorderRadius.vertical(top: Radius.circular(6)),
            ),
          ]),
      ],
    ));
  }
}
