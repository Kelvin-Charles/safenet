import 'dart:convert';

import 'package:http/http.dart' as http;

import 'strings.dart';

/// SafeNet server. Build with --dart-define=SAFENET_URL=https://... to point the app elsewhere (e.g. a test server).
const String kServer = String.fromEnvironment('SAFENET_URL', defaultValue: 'https://radius.safezonetz.com');

class ApiError implements Exception {
  ApiError(this.message, [this.status = 0, this.data = const {}]);
  final String message;
  final int status;
  final Map<String, dynamic> data;

  /// Per-field problems from the server (e.g. {'email': '...'}).
  Map<String, String> get fields => ((data['fields'] as Map?) ?? {}).map((k, v) => MapEntry('$k', '$v'));
  bool get signedOut => status == 401;
  @override
  String toString() => message;
}

/// Talks to the SafeNet mobile API (/api/m/...). Every call sends the sign-in token and the site picked.
class Api {
  Api({this.token, this.siteId, this.onSignedOut});

  String? token;
  int? siteId;

  /// "On this SafeNet Wi-Fi" pass from /api/m/here: lets the phone buy there without an account.
  String? here;
  void Function()? onSignedOut;
  final http.Client _client = http.Client();

  Map<String, String> get _headers => {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        if (token != null) 'Authorization': 'Bearer $token',
        if (siteId != null) 'X-Site-Id': '$siteId',
        'X-UTC-Offset': '${DateTime.now().timeZoneOffset.inMinutes}',   // times the server formats, in the phone's local time
        'Accept-Language': S.lang,
        if (here != null) 'X-Here': here!,
      };

  Uri _uri(String path, [Map<String, dynamic>? query]) {
    final q = <String, String>{};
    query?.forEach((k, v) {
      if (v != null && '$v'.isNotEmpty) q[k] = '$v';
    });
    return Uri.parse('$kServer$path').replace(queryParameters: q.isEmpty ? null : q);
  }

  Future<Map<String, dynamic>> get(String path, [Map<String, dynamic>? query]) =>
      _send(() => _client.get(_uri(path, query), headers: _headers), path);

  Future<Map<String, dynamic>> post(String path, [Map<String, dynamic>? body]) =>
      _send(() => _client.post(_uri(path), headers: _headers, body: jsonEncode(body ?? {})), path);

  /// Asking a controller or paying out can take the server a while; everything else answers within 30 seconds.
  static final _slow = RegExp(r'/(equipment|withdraw|outage|billing|routers|details)\b');

  /// A file from the API (e.g. a PDF report), as bytes.
  Future<List<int>> getBytes(String path, [Map<String, dynamic>? query]) async {
    http.Response r;
    try {
      r = await _client.get(_uri(path, query), headers: {..._headers, 'Accept': '*/*'}).timeout(const Duration(seconds: 60));
    } catch (_) {
      throw ApiError(S.t('No connection to SafeNet. Check your internet and try again.'));
    }
    if (r.statusCode >= 200 && r.statusCode < 300) return r.bodyBytes;
    if (r.statusCode == 401 && token != null) onSignedOut?.call();
    String? message;
    try {
      message = (jsonDecode(utf8.decode(r.bodyBytes)) as Map)['error'] as String?;
    } catch (_) {}
    throw ApiError(message ?? S.t('Something went wrong ({code}). Try again.', {'code': r.statusCode}), r.statusCode);
  }

  Future<Map<String, dynamic>> delete(String path) => _send(() => _client.delete(_uri(path), headers: _headers), path);

  Future<Map<String, dynamic>> _send(Future<http.Response> Function() call, String path) async {
    http.Response r;
    try {
      r = await call().timeout(Duration(seconds: _slow.hasMatch(path) ? 100 : 30));
    } catch (_) {
      throw ApiError(S.t('No connection to SafeNet. Check your internet and try again.'));
    }
    Map<String, dynamic> data = {};
    try {
      final decoded = jsonDecode(utf8.decode(r.bodyBytes));
      if (decoded is Map<String, dynamic>) data = decoded;
    } catch (_) {}
    if (r.statusCode >= 200 && r.statusCode < 300) return data;
    if (r.statusCode == 401 && token != null) onSignedOut?.call();
    throw ApiError((data['error'] as String?) ?? S.t('Something went wrong ({code}). Try again.', {'code': r.statusCode}), r.statusCode, data);
  }
}
