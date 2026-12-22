import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:provider/provider.dart';
import 'package:share_plus/share_plus.dart';

import '../../core/format.dart';
import '../../core/session.dart';
import '../../core/strings.dart';
import '../../ui/theme.dart';
import '../../ui/widgets.dart';
import 'alerts.dart';
import 'manage/expenses.dart';
import 'manage/finance_report.dart';
import 'manage/offers.dart';
import 'manage/packages.dart';
import 'manage/plans.dart';
import 'manage/reyee.dart';
import 'manage/settings.dart';
import 'manage/sites.dart';
import 'manage/sms.dart';
import 'manage/team.dart';
import 'manage/wallet.dart';
import 'payment_sheet.dart';
import 'voucher_print.dart';
import 'manage/accounts.dart';
import 'manage/equipment.dart';
import 'manage/guides.dart';
import 'manage/logs.dart';
import 'manage/outage.dart';
import 'manage/plan.dart';
import 'manage/portal.dart';
import 'manage/profile.dart';
import 'manage/withdraw.dart';
import '../../ui/page_bits.dart';
import '../account_actions.dart';
import '../../ui/kit.dart';
import '../../ui/period_bar.dart';
import '../../ui/phone_bits.dart';

class MoreScreen extends StatefulWidget {
  const MoreScreen({super.key});

  @override
  State<MoreScreen> createState() => _MoreScreenState();
}

class _MoreScreenState extends State<MoreScreen> {
  String find = '';

  @override
  Widget build(BuildContext context) {
    final s = context.watch<Session>();
    final me = s.me ?? {};
    final user = me['user'] as Map? ?? {};
    final tenant = me['tenant'] as Map? ?? {};
    void push(Widget w) => Navigator.push(context, MaterialPageRoute(builder: (_) => w));
    final admin = s.can('customers');
    final change = s.can('change');
    final reyee = s.sites.where((x) => x['reyee'] == true).toList();
    final groups = <(String, List<_Tile>)>[
      (S.t('Sell'), [
        if (admin) _Tile(Icons.inventory_2_rounded, S.t('Packages'), kAccent, () => push(const PackagesScreen())),
        if (admin) _Tile(Icons.local_offer_rounded, S.t('Offers'), Colors.pink, () => push(const OffersScreen())),
        if (admin && s.can('sms')) _Tile(Icons.sms_rounded, S.t('SMS to customers'), Colors.teal, () => push(const SmsScreen())),
        if (admin) _Tile(Icons.healing_rounded, S.t('Outage make-up'), kWarn, () => push(const OutageScreen())),
        if (change) _Tile(Icons.print_rounded, S.t('Print vouchers'), Colors.blueGrey, () => showSnSheet<void>(context: context, isScrollControlled: true, builder: (_) => const PrintVouchersSheet())),
      ]),
      (S.t('Money'), [
        _Tile(Icons.receipt_long_rounded, S.t('Payments'), kGood, () => push(const PaymentsScreen())),
        if (s.can('money')) _Tile(Icons.account_balance_wallet_rounded, S.t('Earnings'), kGold, () => push(const EarningsScreen())),
        if (admin && tenant['payment_mode'] == 'platform') _Tile(Icons.savings_rounded, S.t('Wallet'), kGood, () => push(const WalletScreen())),
        if (s.can('withdraw')) _Tile(Icons.call_made_rounded, S.t('Withdraw'), Colors.green.shade800, () => push(const WithdrawScreen())),
        if (s.can('expenses')) _Tile(Icons.receipt_long_outlined, S.t('Expenses'), kBad, () => push(const ExpensesScreen())),
        if (s.can('expenses')) _Tile(Icons.picture_as_pdf_rounded, S.t('Financial report'), Colors.deepPurple, () => push(const FinanceReportScreen())),
      ]),
      (S.t('Network'), [
        _Tile(Icons.hub_rounded, S.t('Sites & devices'), Colors.indigo, () => push(const SitesScreen())),
        if (admin) _Tile(Icons.settings_input_antenna_rounded, S.t('Equipment'), Colors.blueGrey, () => push(const EquipmentScreen())),
        if (admin && reyee.isNotEmpty)
          _Tile(Icons.router_rounded, S.t('Reyee access points'), kAccent, () async {
            var site = reyee.length == 1 ? reyee.first : reyee.where((x) => x['id'] == s.api.siteId).firstOrNull;
            site ??= await showSnSheet<Map<String, dynamic>>(
              context: context,
              isScrollControlled: true,
              builder: (c) => SafeArea(
                child: ListView(shrinkWrap: true, children: [
                  for (final x in reyee) SnTile(leading: const Icon(Icons.place_outlined), title: Text('${x['name']}'), onTap: () => Navigator.pop(c, x)),
                ]),
              ),
            );
            if (site != null && context.mounted) push(ReyeeScreen(siteId: site['id'] as int, siteName: '${site['name']}'));
          }),
        if (admin) _Tile(Icons.speed_rounded, S.t('Speed plans'), Colors.orange, () => push(const PlansScreen())),
        if (change) _Tile(Icons.badge_rounded, S.t('Customer accounts'), Colors.cyan.shade700, () => push(const AccountsScreen())),
        if (admin) _Tile(Icons.palette_rounded, S.t('Login page'), Colors.deepPurple, () => push(const PortalScreen())),
        _Tile(Icons.swap_calls_rounded, S.t('Connections'), Colors.indigo, () => push(const SessionsScreen())),
        if (s.me?['fixed_site'] == null) _Tile(Icons.history_toggle_off_rounded, S.t('Login log'), Colors.brown, () => push(const LoginLogScreen())),
      ]),
      (S.t('Business'), [
        if (admin) _Tile(Icons.groups_rounded, S.t('Team'), Colors.brown, () => push(const TeamScreen())),
        if (admin) _Tile(Icons.tune_rounded, S.t('Settings'), Colors.blueGrey, () => push(const SettingsScreen())),
        if (s.can('withdraw')) _Tile(Icons.workspace_premium_rounded, S.t('SafeNet plan'), Sn.brand(context), () => push(const PlanScreen())),
        _Tile(Icons.notifications_rounded, S.t('Notifications'), kAccent, () => push(const AlertSettingsScreen())),
        _Tile(Icons.menu_book_rounded, S.t('Setup guides'), Colors.teal.shade700, () => push(const GuidesScreen())),
      ]),
    ];
    final plan = tenant['plan'] as Map?;
    bool hit(_Tile x) => x.label.toLowerCase().contains(find);
    return Scaffold(
      appBar: SnAppBar(
        title: Text(S.t('More')),
        actions: [
          SnIconButton(
            icon: const Icon(Icons.logout_rounded),
            tooltip: S.t('Sign out'),
            onPressed: () async {
              if (await confirm(context, S.t('Sign out?'), yes: S.t('Sign out'), danger: true)) s.signOut();
            },
          ),
        ],
      ),
      body: ListView(
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 32),
          children: [
            // business card
            Container(
              padding: const EdgeInsets.all(16),
              decoration: BoxDecoration(
                borderRadius: BorderRadius.circular(22),
                gradient: const LinearGradient(colors: [kNavy, Color(0xFF0A3AA8)], begin: Alignment.topLeft, end: Alignment.bottomRight),
              ),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Row(children: [
                  CircleAvatar(
                    radius: 24,
                    backgroundColor: Colors.white,
                    child: Text(((tenant['name'] as String?) ?? 'S').characters.first.toUpperCase(),
                        style: const TextStyle(color: kNavy, fontWeight: FontWeight.w900, fontSize: 20)),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text('${tenant['name'] ?? ''}', style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w800, fontSize: 17)),
                      Text('${user['username'] ?? ''} · ${user['role'] ?? ''}', style: const TextStyle(color: Colors.white70)),
                    ]),
                  ),
                  if (tenant['status'] == 'trial') const Pill('TRIAL', color: kGold),
                ]),
                if (tenant['guest_app'] != null) ...[
                  const SizedBox(height: 14),
                  Container(
                    padding: const EdgeInsets.fromLTRB(12, 4, 4, 4),
                    decoration: BoxDecoration(color: Colors.white.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(12)),
                    child: Row(children: [
                      const Icon(Icons.link_rounded, color: Colors.white70, size: 18),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text('${tenant['guest_app']}'.replaceFirst('https://', ''),
                            maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Colors.white, fontSize: 13)),
                      ),
                      SnIconButton(
                        icon: const Icon(Icons.copy_rounded, color: Colors.white, size: 18),
                        onPressed: () {
                          Clipboard.setData(ClipboardData(text: '${tenant['guest_app']}'));
                          toast(context, S.t('Copied'));
                        },
                      ),
                      SnIconButton(
                        icon: const Icon(Icons.share_rounded, color: Colors.white, size: 18),
                        onPressed: () => SharePlus.instance.share(ShareParams(text: '${tenant['guest_app']}')),
                      ),
                    ]),
                  ),
                  Padding(
                    padding: const EdgeInsets.only(top: 6, left: 2),
                    child: Text(S.t('Your guest app link'), style: const TextStyle(color: Colors.white60, fontSize: 11)),
                  ),
                ],
              ]),
            ),
            if (s.can('withdraw') && plan != null && plan['ends'] != null) ...[
              const SizedBox(height: 12),
              SnCard(
                onTap: () => push(const PlanScreen()),
                child: SnTile(
                  leading: SnBadge(Icons.workspace_premium_rounded, color: (plan['days_left'] as num? ?? 0) > 5 ? kGold : kBad),
                  title: Text(plan['state'] == 'trial' ? S.t('Free trial') : S.t('SafeNet plan')),
                  subtitle: Text(plan['state'] == 'expired' || plan['state'] == 'grace' ? S.t('Time to renew') : S.t('{n} days left', {'n': plan['days_left']})),
                  trailing: const Icon(Icons.chevron_right_rounded),
                ),
              ),
            ],
            const SizedBox(height: 14),
            SearchBox(hint: S.t('Find something'), wait: Duration.zero, onChanged: (v) => setState(() => find = v.toLowerCase())),
            if (find.isNotEmpty && !groups.any((g) => g.$2.any(hit))) EmptyView(icon: Icons.search_off_rounded, text: S.t('Nothing called that here.')),
            for (final g in groups)
              if (g.$2.any(hit)) ...[
                SectionTitle(g.$1),
                PairGrid(gap: 10, children: [for (final x in g.$2) if (hit(x)) x]),
              ],
            if (find.isEmpty) ...[
            SectionTitle(S.t('Language')),
            SnCard(
              child: Padding(
                padding: const EdgeInsets.all(8),
                child: SnSegmented<String>(
                  segments: const [
                    ButtonSegment(value: 'sw', label: Text('Kiswahili'), icon: Text('🇹🇿')),
                    ButtonSegment(value: 'en', label: Text('English'), icon: Text('🇬🇧')),
                  ],
                  selected: {S.lang},
                  showSelectedIcon: false,
                  onSelectionChanged: (v) => s.setLanguage(v.first),
                ),
              ),
            ),
            SectionTitle(S.t('Appearance')),
            SnCard(
              child: Padding(
                padding: const EdgeInsets.all(8),
                child: SnSegmented<ThemeMode>(
                  segments: [
                    ButtonSegment(value: ThemeMode.light, label: Text(S.t('Light')), icon: const Icon(Icons.light_mode_rounded)),
                    ButtonSegment(value: ThemeMode.dark, label: Text(S.t('Dark')), icon: const Icon(Icons.dark_mode_rounded)),
                  ],
                  selected: {s.themeMode},
                  showSelectedIcon: false,
                  onSelectionChanged: (v) => s.setThemeMode(v.first),
                ),
              ),
            ),
            SectionTitle(S.t('Account')),
            SnCard(
              onTap: () => push(const ProfileScreen()),
              child: SnTile(
                leading: const SnBadge(Icons.manage_accounts_rounded, color: kAccent),
                title: Text(S.t('My profile')),
                subtitle: Text(S.t('Username, password and email')),
                trailing: const Icon(Icons.chevron_right_rounded),
              ),
            ),
            const SizedBox(height: 10),
            const AccountActions(),
            const PoweredBy(),
            ],
          ]),
    );
  }
}

class _Tile extends StatelessWidget {
  const _Tile(this.icon, this.label, this.color, this.onTap);
  final IconData icon;
  final String label;
  final Color color;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => SnCard(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
          child: Row(children: [
            SnBadge(icon, color: color, size: 38),
            const SizedBox(width: 10),
            Expanded(child: Text(label, maxLines: 2, overflow: TextOverflow.ellipsis, style: TextStyle(fontWeight: FontWeight.w700, fontSize: 13.5, height: 1.2, color: Sn.ink(context)))),
          ]),
        ),
      );
}

// ---------------------------------------------------------------- payments
class PaymentsScreen extends StatefulWidget {
  const PaymentsScreen({super.key, this.status = ''});
  final String status;

  @override
  State<PaymentsScreen> createState() => _PaymentsScreenState();
}

class _PaymentsScreenState extends State<PaymentsScreen> {
  late String status = widget.status;
  Period period = const Period();
  int shown = 30;          // how many are listed; "Show more" adds to it

  @override
  Widget build(BuildContext context) {
    final s = context.watch<Session>();
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Payments'))),
      body: Column(children: [
        SizedBox(
          height: 48,
          child: ListView(scrollDirection: Axis.horizontal, padding: const EdgeInsets.symmetric(horizontal: 12), children: [
            for (final f in ['', 'paid', 'pending', 'failed'])
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 4),
                child: SnChip(label: Text(f.isEmpty ? S.t('All') : S.t(f)), selected: status == f, onSelected: (_) => setState(() {
                  status = f;
                  shown = 30;
                })),
              ),
          ]),
        ),
        PeriodBar(value: period, onChanged: (p) => setState(() {
              period = p;
              shown = 30;
            })),
        Expanded(
          child: Loader<Map<String, dynamic>>(
            reloadKey: '$status/${period.key}/$shown',
            load: () => s.api.get('/api/m/payments', {'status': status, 'per': '$shown', ...period.query}),
            builder: (context, d, reload) => RefreshIndicator(
              onRefresh: reload,
              child: (d['items'] as List).isEmpty
                  ? ListView(children: [EmptyView(icon: Icons.receipt_long_outlined, text: S.t(period.id == 'all' ? 'None yet.' : 'Nothing in this period.'))])
                  : ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 24), children: [
                      if (d['totals'] is Map)
                        Padding(
                          padding: const EdgeInsets.fromLTRB(4, 4, 4, 10),
                          child: Wrap(spacing: 14, runSpacing: 4, children: [
                            Text('${d['period']}', style: const TextStyle(fontWeight: FontWeight.w700)),
                            for (final t in (d['totals'] as Map).entries)
                              Text('${S.t(t.key as String)}: ${money(t.value['amount'] as num, d['currency'] as String)} (${t.value['count']})',
                                  style: TextStyle(color: stateColor(t.key as String), fontWeight: FontWeight.w600)),
                          ]),
                        ),
                      for (final p in d['items'] as List)
                        Padding(
                          padding: const EdgeInsets.only(bottom: 8),
                          child: SnCard(
                            child: SnTile(
                              onTap: () async {
                                final changed = await showSnSheet<Map<String, dynamic>>(context: context, isScrollControlled: true,
                                    builder: (_) => PaymentSheet(payment: Map<String, dynamic>.from(p as Map), currency: d['currency'] as String));
                                if (changed != null) reload();
                              },
                              title: Text('${p['package']}', style: const TextStyle(fontWeight: FontWeight.w600)),
                              subtitle: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                                Row(children: [
                                  Flexible(child: Text(localPhone(p['phone'] as String?), maxLines: 1, overflow: TextOverflow.ellipsis,
                                      style: const TextStyle(fontWeight: FontWeight.w700))),
                                  CopyButton(plainPhone(p['phone'] as String)),
                                ]),
                                Text([
                                  if (p['name'] != null) p['name'],
                                  when(p['created'] as String?),
                                  if (p['code'] != null) '#${p['code']}',
                                  if (p['site'] != null) p['site'],
                                ].join(' · ')),
                                if (p['reason'] != null && p['status'] != 'pending')
                                  Padding(
                                    padding: const EdgeInsets.only(top: 2),
                                    child: Text('${p['reason']}', maxLines: 2, overflow: TextOverflow.ellipsis,
                                        style: TextStyle(color: stateColor(p['status'] as String))),
                                  ),
                              ]),
                              trailing: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.end, children: [
                                Text(money(p['amount'] as num, d['currency'] as String), style: const TextStyle(fontWeight: FontWeight.w700)),
                                const SizedBox(height: 4),
                                Pill(S.t(p['status'] as String), color: stateColor(p['status'] as String)),
                              ]),
                            ),
                          ),
                        ),
                      if ((d['total'] as num) > (d['items'] as List).length && shown < 300)
                        Padding(
                          padding: const EdgeInsets.only(top: 4),
                          child: SnButton(variant: SnVariant.light, size: SnSize.medium,
                              onPressed: () => setState(() => shown = shown < 100 ? 100 : 300), child: Text(S.t('Show more'))),
                        ),
                    ]),
            ),
          ),
        ),
      ]),
    );
  }
}

// ---------------------------------------------------------------- earnings
class EarningsScreen extends StatefulWidget {
  const EarningsScreen({super.key});

  @override
  State<EarningsScreen> createState() => _EarningsScreenState();
}

class _EarningsScreenState extends State<EarningsScreen> {
  Period period = const Period();

  @override
  Widget build(BuildContext context) {
    final s = context.watch<Session>();
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Earnings & withdrawals'))),
      body: Loader<Map<String, dynamic>>(
        reloadKey: period.key,
        load: () => s.api.get('/api/m/earnings', period.query),
        builder: (context, d, reload) {
          final cur = d['currency'] as String;
          final w = d['within'] as Map;          // the chosen period; the balance above is always today's
          return RefreshIndicator(
            onRefresh: reload,
            child: ListView(padding: const EdgeInsets.fromLTRB(16, 4, 16, 24), children: [
              if (d['platform'] == true)
                Container(
                  padding: const EdgeInsets.all(20),
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(24),
                    gradient: const LinearGradient(colors: [Color(0xFF0B7A3B), kGood]),
                  ),
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text(S.t('SafeNet Pay balance'), style: const TextStyle(color: Colors.white70)),
                    const SizedBox(height: 6),
                    Text(money(d['balance'] as num, cur), style: const TextStyle(color: Colors.white, fontSize: 30, fontWeight: FontWeight.w800)),
                    if ((d['deposits_left'] as num? ?? 0) > 0)
                      Text(S.t('{sales} you can withdraw · {deposits} deposited for SMS and your plan',
                          {'sales': money(d['withdrawable'] as num, cur), 'deposits': money(d['deposits_left'] as num, cur)}),
                          style: const TextStyle(color: Colors.white70)),
                    if (s.can('packages') || s.can('withdraw')) const SizedBox(height: 14),
                    Wrap(spacing: 10, runSpacing: 10, children: [
                      if (s.can('withdraw'))
                        SnButton.icon(
                          variant: SnVariant.light,
                          size: SnSize.medium,
                          onPressed: () async {
                            if (await openPage<bool>(context, const WithdrawScreen()) == true) reload();
                          },
                          icon: const Icon(Icons.call_made_rounded),
                          label: Text(S.t('Withdraw')),
                        ),
                      if (s.can('packages'))
                        SnButton.icon(
                          variant: SnVariant.light,
                          size: SnSize.medium,
                          onPressed: () async {
                            await openPage(context, const WalletScreen());
                            reload();
                          },
                          icon: const Icon(Icons.add_rounded),
                          label: Text(S.t('Deposit')),
                        ),
                    ]),
                  ]),
                ),
              const SizedBox(height: 12),
              PeriodBar(value: period, padding: EdgeInsets.zero, onChanged: (p) => setState(() => period = p)),
              Padding(
                padding: const EdgeInsets.fromLTRB(4, 4, 4, 8),
                child: Text('${d['period']}', style: const TextStyle(fontWeight: FontWeight.w700)),
              ),
              PairGrid(children: [
                  StatTile(icon: Icons.phone_android_rounded, label: S.t('Mobile sales'), value: money(w['gross'] as num, cur), sub: '${w['count']}', color: kAccent),
                  StatTile(icon: Icons.payments_outlined, label: S.t('Cash vouchers'), value: money(w['cash'] as num, cur), color: Colors.teal),
                  StatTile(icon: Icons.trending_up_rounded, label: S.t('Earned'), value: money(w['earned'] as num, cur), color: kGood),
                  StatTile(icon: Icons.call_made_rounded, label: S.t('Withdrawn'), value: money(w['withdrawn'] as num, cur), color: kAccent),
                  StatTile(icon: Icons.sms_outlined, label: S.t('SMS sent'), value: '${w['sms_count']}', sub: money(w['sms'] as num, cur), color: Colors.teal),
                  StatTile(icon: Icons.percent_rounded, label: S.t('Fees'), value: money(w['fees'] as num, cur), sub: '${d['fee_percent']}%', color: kWarn),
                ],
              ),
              SectionTitle(S.t('Withdrawals')),
              SnCard(
                child: (d['withdrawals'] as List).isEmpty
                    ? EmptyView(icon: Icons.account_balance_outlined, text: S.t(period.id == 'all' ? 'None yet.' : 'Nothing in this period.'))
                    : Column(children: [
                        for (final w in d['withdrawals'] as List)
                          SnTile(
                            title: Text(money(w['amount'] as num, cur), style: const TextStyle(fontWeight: FontWeight.w700)),
                            subtitle: Text([when(w['created'] as String?), if (w['phone'] != null) localPhone(w['phone'] as String)].join(' · ')),
                            trailing: Pill('${w['status']}', color: w['status'] == 'paid' ? kGood : (w['status'] == 'failed' ? kBad : kWarn)),
                          ),
                      ]),
              ),
            ]),
          );
        },
      ),
    );
  }
}

