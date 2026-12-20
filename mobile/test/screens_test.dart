import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';
import 'package:safenet_app/core/api.dart';
import 'package:safenet_app/core/session.dart';
import 'package:safenet_app/core/strings.dart';
import 'package:safenet_app/screens/business/home.dart';
import 'package:safenet_app/screens/business/manage/accounts.dart';
import 'package:safenet_app/screens/business/manage/equipment.dart';
import 'package:safenet_app/screens/business/manage/guides.dart';
import 'package:safenet_app/screens/business/manage/logs.dart';
import 'package:safenet_app/screens/business/manage/outage.dart';
import 'package:safenet_app/screens/business/manage/plan.dart';
import 'package:safenet_app/screens/business/manage/portal.dart';
import 'package:safenet_app/screens/business/manage/settings.dart';
import 'package:safenet_app/screens/business/manage/sites.dart';
import 'package:safenet_app/screens/business/manage/withdraw.dart';
import 'package:safenet_app/screens/business/more.dart';
import 'package:safenet_app/ui/kit.dart';
import 'package:safenet_app/ui/theme.dart';

/// What the server really answers (tests/dump_mobile_fixtures.py writes this file).
final answers = jsonDecode(File('test/fixtures/api.json').readAsStringSync()) as Map<String, dynamic>;

class RecordedApi extends Api {
  final posts = <(String, Map<String, dynamic>?)>[];
  final replies = <String, Object>{};           // a path's answer for this test: a map, or an ApiError to throw

  Map<String, dynamic> _answer(String method, String path) {
    final own = replies['$method $path'];
    if (own is ApiError) throw own;
    final a = own ?? answers['${S.lang} $method $path'];
    if (a == null) throw ApiError('not recorded: $method $path', 500);
    return jsonDecode(jsonEncode(a)) as Map<String, dynamic>;
  }

  @override
  Future<Map<String, dynamic>> get(String path, [Map<String, dynamic>? query]) async => _answer('GET', path);

  @override
  Future<Map<String, dynamic>> post(String path, [Map<String, dynamic>? body]) async {
    posts.add((path, body));
    return _answer('POST', path);
  }
}

class RecordedSession extends Session {
  @override
  final RecordedApi api = RecordedApi();
}

final site = (answers['en GET /api/m/me']['sites'] as List).first['id'] as int;

Future<RecordedSession> show(WidgetTester t, Widget screen, {double height = 3600, double width = 390, Brightness look = Brightness.light, double text = 1}) async {
  t.view.physicalSize = Size(width, height);
  t.view.devicePixelRatio = 1;
  t.platformDispatcher.textScaleFactorTestValue = text;
  addTearDown(() {
    t.view.reset();
    t.platformDispatcher.clearTextScaleFactorTestValue();
  });
  final s = RecordedSession()
    ..kind = Kind.business
    ..me = Map<String, dynamic>.from(answers['${S.lang} GET /api/m/me'] as Map);
  await t.pumpWidget(RepaintBoundary(
      key: const ValueKey('shot'),
      child: ChangeNotifierProvider<Session>.value(value: s, child: MaterialApp(debugShowCheckedModeBanner: false, theme: _theme(look), home: screen))));
  await t.pump(const Duration(milliseconds: 300));
  await t.pump(const Duration(milliseconds: 1200));
  return s;
}

ThemeData _theme(Brightness look) {
  final t = buildTheme(look);
  return t.copyWith(textTheme: t.textTheme.apply(fontFamily: 'Roboto'), primaryTextTheme: t.primaryTextTheme.apply(fontFamily: 'Roboto'));
}

/// With SHOTS=/some/folder the screens are also saved as pictures, to look at.
Future<void> shot(WidgetTester t, String name) async {
  final dir = Platform.environment['SHOTS'];
  if (dir == null) return;
  final b = t.renderObject<RenderRepaintBoundary>(find.byKey(const ValueKey('shot')));
  await t.runAsync(() async {
    final png = await (await b.toImage(pixelRatio: 1.5)).toByteData(format: ui.ImageByteFormat.png);
    await File('$dir/$name.png').writeAsBytes(png!.buffer.asUint8List());
  });
}

final screens = <String, Widget Function()>{
  'home': () => HomeScreen(onTab: (_) {}),
  'more': () => const MoreScreen(),
  'earnings': () => const EarningsScreen(),
  'plan': () => const PlanScreen(),
  'withdraw': () => const WithdrawScreen(),
  'withdraw-code': () => const WithdrawCodeScreen(withdrawal: {'id': 1, 'status': 'verifying', 'amount': 50000, 'received': 48500, 'fee': 1500, 'currency': 'TZS', 'to': '0712 345 678',
        'sent_to': '0712 ••• 678', 'can_resend': true, 'minutes': 10}),
  'accounts': () => const AccountsScreen(),
  'account': () => const AccountForm(id: 1),
  'account-new': () => const AccountForm(),
  'sessions': () => const SessionsScreen(),
  'login-log': () => const LoginLogScreen(),
  'outage': () => const OutageScreen(),
  'portal': () => const PortalScreen(),
  'trial': () => const FreeTrialScreen(),
  'settings': () => const SettingsScreen(),
  'payment-settings': () => const PaymentSettingsScreen(),
  'equipment': () => const EquipmentScreen(),
  for (final k in ['omada', 'reyee', 'unifi', 'wifidog', 'hotspot']) 'equipment-$k': () => KindScreen(site: site, kind: k, name: k),
  'router-setup': () => const RouterSetupScreen(id: 1, name: 'Ruta kuu'),
  'sites': () => const SitesScreen(),
  'guides': () => const GuidesScreen(),
  for (final g in answers['en GET /api/m/guides']['items'] as List) 'guide-${g['slug']}': () => GuideScreen(slug: '${g['slug']}'),
  'privacy': () => const PrivacyScreen(),
};

void main() {
  setUpAll(() async {
    // real letters, so widths are right (the test font is all wide squares)
    final fonts = '${Platform.environment['FLUTTER_ROOT']}/bin/cache/artifacts/material_fonts';
    for (final e in {'MaterialIcons': ['MaterialIcons-Regular.otf'], 'Roboto': ['Roboto-Regular.ttf', 'Roboto-Medium.ttf', 'Roboto-Bold.ttf', 'Roboto-Black.ttf'], 'monospace': ['Roboto-Regular.ttf']}.entries) {
      final l = FontLoader(e.key);
      for (final f in e.value) {
        l.addFont(File('$fonts/$f').readAsBytes().then((b) => ByteData.sublistView(b)));
      }
      await l.load();
    }
  });
  setUp(() => S.lang = 'en');

  for (final e in screens.entries) {
    testWidgets('${e.key}: draws in both languages, dark, narrow and with big letters', (t) async {
      for (final (lang, look, width, text) in [('en', Brightness.light, 390.0, 1.0), ('sw', Brightness.dark, 390.0, 1.0), ('sw', Brightness.light, 320.0, 1.3)]) {
        S.lang = lang;
        await show(t, e.value(), look: look, width: width, text: text);
        final e2 = t.takeException();
        expect(e2 == null ? null : (e2 is FlutterError ? e2.toStringDeep() : '$e2'), isNull, reason: '$lang $width');
        expect(find.textContaining('not recorded'), findsNothing);
        expect(find.byIcon(Icons.error_outline_rounded).evaluate().length <= 1, isTrue);
        await shot(t, '${e.key}-$lang-${width.toInt()}');
        await t.pumpWidget(const SizedBox());
      }
    });
  }

  Future<void> type(WidgetTester t, String label, String value) async {
    await t.enterText(find.descendant(of: find.byWidgetPredicate((w) => w is SnField && w.decoration.labelText == label), matching: find.byType(TextField)), value);
    await t.pump();
  }

  testWidgets('Withdraw: the amount, the password, a wrong code, then the right one', (t) async {
    final s = await show(t, const WithdrawScreen());
    const w = {'id': 7, 'status': 'verifying', 'amount': 20000, 'received': 20000, 'fee': 0, 'currency': 'TZS', 'to': '0712 345 678', 'sent_to': '0712 ••• 678', 'can_resend': true, 'minutes': 10};
    s.api.replies['POST /api/m/withdraw'] = {'confirm': true, ...w};
    await type(t, 'Amount (TZS)', '20000');
    await t.tap(find.widgetWithText(SnButton, 'Withdraw'));
    expect(s.api.posts, isEmpty);                                  // no password yet
    await type(t, 'Your SafeNet password', 'secret1');
    await t.tap(find.widgetWithText(SnButton, 'Withdraw'));
    await t.pump(const Duration(milliseconds: 100));
    await t.pump(const Duration(seconds: 1));
    expect(s.api.posts.single.$2!['amount'], '20000');
    expect(find.text('Confirm and send the money'), findsOneWidget);
    s.api.replies['POST /api/m/withdraw/7'] = ApiError('That code is not right.', 400);
    await t.enterText(find.byType(TextField).last, '111111');
    await t.pump(const Duration(milliseconds: 200));
    expect(find.text('That code is not right.'), findsOneWidget);
    s.api.replies['POST /api/m/withdraw/7'] = {'ok': true, 'message': 'Sent', 'withdrawal': {...w, 'status': 'paid'}};
    await t.enterText(find.byType(TextField).last, '222222');
    await t.pump(const Duration(milliseconds: 200));
    expect(s.api.posts.where((p) => p.$1.endsWith('/7')).map((p) => p.$2!['code']), ['111111', '222222']);     // each sent once
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('Plan: no answer does not invite a second payment', (t) async {
    final s = await show(t, const PlanScreen());
    s.api.replies['POST /api/m/billing/pay'] = ApiError('offline', 0);
    await t.tap(find.text('Pay from my balance'));
    await t.pump(const Duration(milliseconds: 300));
    expect(s.api.posts.single.$2!['use_balance'], true);
    expect(find.text('No answer from SafeNet. Check your payments below before trying again.'), findsOneWidget);
  });

  testWidgets('Outage: finds the guests, and gives back only after asking', (t) async {
    final s = await show(t, const OutageScreen());
    expect(s.api.posts, isEmpty);
    await t.tap(find.text('Find who was hit'));
    await t.pump(const Duration(milliseconds: 500));
    final n = (answers['en POST /api/m/outage']['items'] as List).length;
    expect(n, greaterThan(0));
    await t.pump(const Duration(milliseconds: 500)); // let the button finish changing colour
    await shot(t, 'outage-found');
    await t.tap(find.text('Give back to $n guests'));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts.any((p) => p.$2!['apply'] == true), isFalse);
    await t.tap(find.text('Give it back'));
    await t.pump(const Duration(milliseconds: 500));
    expect(s.api.posts.where((p) => p.$2!['apply'] == true).length, 1);
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('An ended plan leads to renewing', (t) async {
    final s = RecordedSession()..me = Map<String, dynamic>.from(answers['en GET /api/m/me'] as Map);
    s.api.replies['GET /api/m/dashboard'] = ApiError('Your SafeNet subscription has expired', 402);
    await t.pumpWidget(ChangeNotifierProvider<Session>.value(value: s, child: MaterialApp(home: HomeScreen(onTab: (_) {}))));
    await t.pump(const Duration(milliseconds: 300));
    expect(find.text('Your SafeNet plan has ended'), findsOneWidget);
    await t.tap(find.text('Renew').last);
    await t.pump(const Duration(milliseconds: 100));
    await t.pump(const Duration(seconds: 1));
    expect(find.text('Choose a plan'), findsOneWidget);
  });
}
