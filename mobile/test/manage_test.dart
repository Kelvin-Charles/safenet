import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:safenet_app/core/api.dart';
import 'package:safenet_app/core/session.dart';
import 'package:safenet_app/core/strings.dart';
import 'package:safenet_app/screens/business/live.dart';
import 'package:safenet_app/screens/business/manage/mikrotik.dart';
import 'package:safenet_app/screens/business/manage/profile.dart';
import 'package:safenet_app/screens/business/manage/reyee.dart';
import 'package:safenet_app/screens/business/manage/wallet.dart';
import 'package:safenet_app/screens/business/more.dart';
import 'package:safenet_app/screens/business/vouchers.dart';
import 'package:safenet_app/ui/kit.dart';
import 'package:safenet_app/ui/period_bar.dart';

class FakeApi extends Api {
  final posts = <(String, Map<String, dynamic>?)>[];
  final gets = <(String, Map<String, dynamic>?)>[];
  int total = 15;

  @override
  Future<List<int>> getBytes(String path, [Map<String, dynamic>? query]) async {
    gets.add((path, query));
    throw ApiError('stop here', 500);
  }

  @override
  Future<Map<String, dynamic>> get(String path, [Map<String, dynamic>? query]) async {
    gets.add((path, query));
    if (path.startsWith('/api/m/routers/')) {
      final off = path.endsWith('/2');
      return {
        'router': {'id': 1, 'name': 'we_connect', 'setup': off}, 'error': off ? 'Not turned on yet.' : null,
        'data': off ? null : {
          'model': 'hAP ax lite', 'version': '7.16', 'uptime': 273900, 'cpu': 12, 'memory': 95, 'wan': 'ether1', 'down_bps': 12300000, 'up_bps': 800000, 'phones': 9,
          'guests': [{'user': '10825881', 'mac': '06:5A:00:00:00:07', 'ip': '10.5.50.7', 'seconds': 3723, 'down': 5000000, 'up': 1000, 'voucher': true, 'state': 'expired'}],
          'wifi': [{'kind': 'wifi', 'iface': 'wifi1', 'name': 'Kisongo WiFi', 'on': true, 'band': ''}],
          'blocked': [{'mac': '06:5A:00:00:00:08', 'name': 'Jirani'}],
          'ports': [{'name': 'ether1', 'type': 'ether', 'up': true, 'off': false, 'down_bytes': 1000000, 'up_bytes': 2000, 'note': ''}],
        },
      };
    }
    if (path == '/api/m/vouchers/print') {
      return {'total': total, 'most': 2000, 'batches': [{'name': 'Duka', 'count': 12}, {'name': 'Hostel', 'count': 3}]};
    }
    if (path == '/api/m/vouchers') {
      return {'page': 1, 'pages': 1, 'total': 1, 'stats': {'unused': 15}, 'items': [
        {'id': 7, 'code': '10000001', 'state': 'unused', 'minutes': 1440, 'price': 1000.0, 'free': false, 'devices': 1, 'batch': 'Duka', 'sites': []}]};
    }
    if (path == '/api/m/payments') {
      return {'currency': 'TZS', 'total': 45, 'pages': 2, 'page': 1, 'period': '16/12/2026',
        'totals': {'paid': {'count': 44, 'amount': 44000.0}, 'failed': {'count': 1, 'amount': 500.0}},
        'items': [{'id': 1, 'reference': 'SN1', 'phone': '255684000111', 'package': 'Day', 'amount': 1000.0, 'status': 'paid', 'created': '2026-12-16T08:00:00Z'},
          {'id': 2, 'reference': 'SN2', 'phone': '255712765209', 'package': 'Week', 'amount': 500.0, 'status': 'failed', 'reason': 'Insufficient balance on customer\'s account.', 'created': '2026-12-16T09:00:00Z'},
          {'id': 3, 'reference': 'SN3', 'phone': '255712765210', 'package': 'Month', 'amount': 700.0, 'status': 'pending', 'reason': 'Waiting for the customer to enter the PIN.', 'created': '2026-12-16T09:00:00Z'}]};
    }
    if (path == '/api/m/earnings') {
      return {'currency': 'TZS', 'platform': true, 'balance': 10000.0, 'withdrawable': 7000.0, 'deposits_left': 3000.0, 'fee_percent': 3.0, 'period': '16/12/2026',
        'within': {'gross': 5000.0, 'count': 5, 'cash': 700.0, 'earned': 4850.0, 'withdrawn': 0.0, 'sms_count': 2, 'sms': 60.0, 'fees': 150.0},
        'withdrawals': []};
    }
    if (path.contains('/wallet/deposit/')) return {'reference': 'DP1', 'status': 'paid', 'pays': 5129, 'phone': '255684000111', 'balance': 15000};
    if (path == '/api/m/live') {
      return {
        'stats': {'online': 1, 'down_today': 1, 'up_today': 1, 'online_revenue_today': 0, 'cash_revenue_today': 0},
        'online': [{'user': '10825881', 'kind': 'voucher', 'plan': 'Day', 'mac': '06:5A:00:00:00:07', 'router': 'Reyee · Volcano Site', 'reyee_site': 18, 'down': 1, 'up': 1, 'seconds': 5}],
        'events': [], 'reyee': [{'id': 18, 'name': 'Volcano Site'}],
      };
    }
    if (path == '/api/m/profile') {
      return {'profile': {'username': 'owner', 'email': 'owner@volcano.tz', 'role': 'owner', 'business': 'Volcano', 'language': 'en'}};
    }
    if (path == '/api/m/wallet') {
      return {'platform': true, 'ready': true, 'currency': 'TZS', 'balance': 10000.0, 'unspent': 3000.0, 'least': 1000, 'most': 1000000, 'sms_price': 30.0,
        'phone': '0684 000 111', 'fee_percent': 2.5,
        'deposits': [{'reference': 'DP1', 'amount': 5000.0, 'fee': 129.0, 'pays': 5129.0, 'phone': '255684000111', 'status': 'failed', 'message': 'No PIN entered', 'created': '2026-11-23T08:00:00Z'}]};
    }
    return {
      'site': {'id': 18, 'name': 'Volcano Site'}, 'error': null, 'trial_minutes': null,
      'aps': [{'name': 'AP one with quite a long name', 'model': 'RAP6262', 'sn': 'G1AP1', 'ip': '192.168.1.2', 'online': true, 'last_online': null},
        {'name': 'AP two', 'model': 'RAP6262', 'sn': 'G1AP2', 'ip': '', 'online': false, 'last_online': '2026-11-23T08:00:00Z'}],
      'wifi': [{'id': '500', 'name': 'Volcano WiFi', 'secure': false, 'enable': true, 'hidden': false}],
      'portals': [{'name': 'Login', 'wifi': ['Volcano WiFi'], 'auth': ['Voucher', 'One-Click (free)'], 'one_click': true}],
      'blocked': [{'mac': '06:5a:00:00:00:08', 'name': 'Note'}],
      'guests': [{'mac': '06:5a:00:00:00:07', 'ip': '', 'code': '', 'state': '', 'free': true, 'since': null, 'signal': -60},
        {'mac': '06:5a:00:00:00:09', 'ip': '', 'code': '10825881', 'state': 'expired', 'free': false, 'since': '2026-11-23T08:00:00Z', 'signal': null}],
    };
  }

  @override
  Future<Map<String, dynamic>> post(String path, [Map<String, dynamic>? body]) async {
    posts.add((path, body));
    if (path == '/api/m/profile/password') return {'ok': true, 'message': 'Password changed.', 'token': 'new-token'};
    if (path.startsWith('/api/m/payments/')) return {'id': 3, 'reference': 'SN3', 'phone': '255712765210', 'package': 'Month', 'amount': 700.0, 'status': 'pending', 'created': '2026-12-16T09:00:00Z'};
    return {'ok': true, 'message': 'Done', 'reference': 'DP1', 'status': 'pending', 'pays': 5129, 'phone': '255684000111'};
  }
}

class FakeSession extends Session {
  @override
  final FakeApi api = FakeApi();
}

Future<FakeSession> show(WidgetTester t, Widget screen) async {
  t.view.physicalSize = const Size(360, 3200);       // a narrow phone; tall, so everything is built
  t.view.devicePixelRatio = 1;
  addTearDown(t.view.reset);
  final s = FakeSession()
    ..kind = Kind.business
    ..me = {
      'user': {'username': 'owner', 'role': 'owner'},
      'tenant': {'name': 'Volcano', 'currency': 'TZS', 'payment_mode': 'platform'},
      'sites': [{'id': 18, 'name': 'Volcano Site', 'reyee': true}],
      'can': {'money': true, 'customers': true, 'packages': true, 'change': true, 'withdraw': true, 'sms': true, 'expenses': true},
    };
  await t.pumpWidget(ChangeNotifierProvider<Session>.value(value: s, child: MaterialApp(home: screen)));
  await t.pump(const Duration(milliseconds: 500));
  return s;
}

void main() {
  setUp(() => S.lang = 'en');

  testWidgets('Reyee: shows everything and restarts after asking', (t) async {
    final s = await show(t, const ReyeeScreen(siteId: 18, siteName: 'Volcano Site'));
    for (final x in ['Volcano WiFi', 'Free (One-Click)', 'Disconnect free logins', 'Unblock', '10825881']) {
      expect(find.text(x), findsWidgets, reason: x);
    }
    await t.tap(find.text('Restart'));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts, isEmpty);
    await t.tap(find.text('Restart').last);
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts.single.$2, {'action': 'reboot', 'sn': 'G1AP1'});
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('Reyee: saving the Wi-Fi', (t) async {
    final s = await show(t, const ReyeeScreen(siteId: 18, siteName: 'Volcano Site'));
    await t.tap(find.text('Volcano WiFi').first);
    await t.pump();
    await t.pump(const Duration(seconds: 1));
    await t.tap(find.text('Save Wi-Fi'));
    await t.pump(const Duration(seconds: 1));
    expect(s.api.posts.single.$2, {'action': 'wifi', 'ssid_id': '500', 'name': 'Volcano WiFi', 'security': 'open', 'password': '', 'enable': true, 'hidden': false});
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('Wallet: the fee, then a deposit until it is paid', (t) async {
    final s = await show(t, const WalletScreen(amount: 5000));
    await t.pump(const Duration(milliseconds: 500));
    expect(find.textContaining('TZS 5,129'), findsOneWidget);
    await t.tap(find.widgetWithText(GestureDetector, 'Deposit').last);
    await t.pump(const Duration(seconds: 1));
    expect(s.api.posts.single.$2, {'amount': '5000', 'phone': '0684 000 111'});
    expect(find.text('Enter your PIN on your phone'), findsOneWidget);
    await t.pump(const Duration(seconds: 4));
    await t.pump();
    expect(find.text('Your balance is now TZS 15,000.'), findsOneWidget);
  });

  testWidgets('Live and More lead there', (t) async {
    final s = await show(t, const LiveScreen());
    expect(find.text('Manage access points'), findsOneWidget);
    await t.tap(find.byTooltip('Disconnect'));
    await t.pump(const Duration(milliseconds: 500));
    await t.tap(find.text('Log out'));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts.single.$2, {'action': 'kick', 'mac': '06:5A:00:00:00:07'});
    await t.pump(const Duration(seconds: 6));
    await t.pumpWidget(const SizedBox());
    await show(t, const MoreScreen());
    expect(find.text('Wallet'), findsOneWidget);
    expect(find.text('Reyee access points'), findsOneWidget);
  });

  testWidgets('My profile: username, password with a new token, email link', (t) async {
    final s = await show(t, const ProfileScreen());
    for (final x in ['owner', 'Owner · Volcano', 'Change password', 'Change email']) {
      expect(find.text(x), findsWidgets, reason: x);
    }
    await t.enterText(find.byType(TextField).first, 'mama');
    await t.tap(find.text('Save'));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts.last.$1, '/api/m/profile');
    expect(s.api.posts.last.$2, {'username': 'mama'});
    await t.tap(find.text('Change password'));
    await t.pump(const Duration(milliseconds: 500));
    final fields = find.descendant(of: find.byType(SnDialog), matching: find.byType(TextField));
    await t.enterText(fields.at(0), 'old-pass-1');
    await t.enterText(fields.at(1), 'new-pass-1');
    await t.enterText(fields.at(2), 'new-pass-1');
    await t.tap(find.text('Change'));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts.last.$1, '/api/m/profile/password');
    expect(s.api.posts.last.$2, {'current': 'old-pass-1', 'new': 'new-pass-1'});
    expect(s.api.token, 'new-token');
    await t.pump(const Duration(seconds: 6));
    await t.tap(find.text('Change email'));
    await t.pump(const Duration(milliseconds: 500));
    final mail = find.descendant(of: find.byType(SnDialog), matching: find.byType(TextField));
    await t.enterText(mail.at(0), 'new@volcano.tz');
    await t.enterText(mail.at(1), 'new-pass-1');
    await t.tap(find.text('Send the link'));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts.last.$1, '/api/m/profile/email');
    expect(s.api.posts.last.$2, {'email': 'new@volcano.tz', 'password': 'new-pass-1'});
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('Payments: a period, its totals, and more of them', (t) async {
    final s = await show(t, const PaymentsScreen());
    expect(s.api.gets.last.$2, {'status': '', 'per': '30'});
    expect(find.text('paid: TZS 44,000 (44)'), findsOneWidget);
    await t.tap(find.text('Yesterday'));
    await t.pump(const Duration(milliseconds: 500));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.gets.last.$2, {'status': '', 'per': '30', 'period': 'yesterday'});
    await t.tap(find.text('Show more'));
    await t.pump(const Duration(milliseconds: 500));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.gets.last.$2, {'status': '', 'per': '100', 'period': 'yesterday'});
  });

  testWidgets('Earnings: a period changes the money, not the balance', (t) async {
    final s = await show(t, const EarningsScreen());
    expect(find.text('TZS 10,000'), findsOneWidget);
    await t.tap(find.text('Today'));
    await t.pump(const Duration(milliseconds: 500));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.gets.last, isA<(String, Map<String, dynamic>?)>().having((g) => g.$2, 'query', {'period': 'today'}));
    expect(find.text('TZS 4,850'), findsOneWidget);
    expect(find.text('Nothing in this period.'), findsOneWidget);
  });

  test('Period: chosen dates go to the server', () {
    expect(Period('custom', DateTime(2026, 12, 1), DateTime(2026, 12, 16)).query, {'period': 'custom', 'from': '2026-12-01', 'to': '2026-12-16'});
    expect(const Period().query, isEmpty);
  });

  testWidgets('Vouchers: print the unused ones later, all or a batch, or a single one', (t) async {
    final s = await show(t, const VouchersScreen());
    Future<void> wait() async {
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 400));
      }
    }

    await wait();
    await t.tap(find.byIcon(Icons.print_rounded));
    await wait();
    expect(find.text('All unused vouchers'), findsOneWidget);
    await t.tap(find.text('Print'));
    await wait();
    expect(s.api.gets.last.$1, '/api/m/vouchers/print.pdf');
    expect(s.api.gets.last.$2, isEmpty);
    await t.tap(find.text('Hostel'));
    await wait();
    await t.tap(find.text('Save PDF'));
    await wait();
    expect(s.api.gets.last.$2, {'batch': 'Hostel'});
    Navigator.of(t.element(find.text('Save PDF'))).pop();
    await wait();
    await t.tap(find.text('10000001'));
    await wait();
    await t.tap(find.text('Print'));
    await wait();
    expect(s.api.gets.last.$2, {'ids': '7'});
  });

  testWidgets('Payments: why one failed, copying the phone, and checking again', (t) async {
    final copied = <String>[];
    t.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (c) async {
      if (c.method == 'Clipboard.setData') copied.add((c.arguments as Map)['text'] as String);
      return null;
    });
    final s = await show(t, const PaymentsScreen());
    Future<void> wait() async {
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 400));
      }
    }

    expect(find.text("Insufficient balance on customer's account."), findsOneWidget);
    await t.tap(find.byTooltip('Copy').at(1));
    await wait();
    expect(copied, ['0712765209']);
    await t.tap(find.text('Week'));
    await wait();
    expect(find.text("Insufficient balance on customer's account."), findsNWidgets(2));
    expect(find.byTooltip('Call'), findsOneWidget);
    expect(find.text('Check again'), findsNothing);
    Navigator.of(t.element(find.byTooltip('Call'))).pop();
    await wait();
    await t.tap(find.text('Month'));
    await wait();
    await t.tap(find.text('Check again'));
    await wait();
    expect(s.api.posts.single.$1, '/api/m/payments/3/check');
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('MikroTik: stats, log out, Wi-Fi off after asking, restart', (t) async {
    final s = await show(t, const MikrotikScreen(id: 1, name: 'we_connect'));
    Future<void> wait() async {
      for (var i = 0; i < 4; i++) {
        await t.pump(const Duration(milliseconds: 400));
      }
    }

    await wait();
    for (final x in ['12.3 Mbps', '800 kbps', '3d 4h', '12%', '95%', '10825881', 'Kisongo WiFi', 'ether1 · Internet']) {
      expect(find.text(x), findsOneWidget, reason: x);
    }
    await t.tap(find.byTooltip('Log out'));
    await wait();
    expect(s.api.posts, isEmpty);
    await t.tap(find.text('Log out').last);
    await wait();
    expect(s.api.posts.single, isA<(String, Map<String, dynamic>?)>().having((p) => p.$1, 'path', '/api/m/routers/1').having((p) => p.$2, 'body', {'action': 'kick', 'mac': '06:5A:00:00:00:07'}));
    await t.tap(find.text('Kisongo WiFi'));
    await wait();
    await t.tap(find.text('Save Wi-Fi'));
    await wait();
    expect(s.api.posts.last.$2, {'action': 'wifi', 'iface': 'wifi1', 'name': 'Kisongo WiFi', 'enable': true});
    await t.tap(find.text('Restart router'));
    await wait();
    await t.tap(find.text('Restart'));
    await wait();
    expect(s.api.posts.last.$2, {'action': 'reboot'});
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('MikroTik: not set up yet, and the home card', (t) async {
    await show(t, const MikrotikScreen(id: 2, name: 'we_connect'));
    expect(find.text('Not turned on yet.'), findsOneWidget);
    expect(find.text('Turn on stats and control'), findsOneWidget);
    await t.pumpWidget(const SizedBox());
    await show(t, const Scaffold(body: MikrotikCard(router: {'id': 1, 'name': 'Duka', 'state': 'online', 'stats': {'guests': 2, 'down_bps': 12300000, 'up_bps': null, 'cpu': 12, 'uptime': 720}})));
    expect(find.text('2 guests · ↓ 12.3 Mbps  ↑ – · CPU 12% · on for 12m'), findsOneWidget);
  });
}
