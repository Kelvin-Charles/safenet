import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/form_bits.dart';
import '../../../ui/kit.dart';
import '../../../ui/page_bits.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';

/// My profile: the signed-in person's own login. Username, password (signs out the other phones and computers; this
/// phone gets a new token) and email (changes when the link sent to the new address is opened).
class ProfileScreen extends StatefulWidget {
  const ProfileScreen({super.key});

  @override
  State<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends State<ProfileScreen> {
  Map<String, dynamic>? p;
  final username = TextEditingController();
  bool busy = false;

  @override
  void initState() {
    super.initState();
    context.read<Session>().api.get('/api/m/profile').then(_fill).catchError((e) {
      if (mounted) toast(context, '$e', error: true);
    });
  }

  void _fill(Map<String, dynamic> r) {
    final got = r['profile'];
    if (!mounted || got is! Map) return;
    setState(() {
      p = Map<String, dynamic>.from(got);
      username.text = p!['username'] as String? ?? '';
    });
  }

  Future<void> save() async {
    setState(() => busy = true);
    final s = context.read<Session>();
    final r = await attempt(context, () => s.api.post('/api/m/profile', {'username': username.text.trim()}));
    if (!mounted) return;
    setState(() => busy = false);
    if (r == null) return;
    _fill(r);
    await s.refreshMe();
    if (mounted) toast(context, '${r['message'] ?? S.t('Saved')}');
  }

  Future<void> changePassword() async {
    final current = TextEditingController(), fresh = TextEditingController(), again = TextEditingController();
    final ok = await showSnDialog<bool>(
      context: context,
      builder: (b) => SnDialog(
        icon: const Icon(Icons.key_rounded),
        title: Text(S.t('Change password')),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          SnField(controller: current, obscureText: true, autofocus: true, autofillHints: const [AutofillHints.password],
              decoration: InputDecoration(labelText: S.t('Current password'))),
          const SizedBox(height: 10),
          SnField(controller: fresh, obscureText: true, autofillHints: const [AutofillHints.newPassword],
              decoration: InputDecoration(labelText: S.t('New password'), helperText: S.t('At least 8 characters.'))),
          const SizedBox(height: 10),
          SnField(controller: again, obscureText: true, decoration: InputDecoration(labelText: S.t('Confirm password'))),
          const SizedBox(height: 10),
          Text(S.t('Other phones and computers signed in to your account are signed out.'), style: TextStyle(color: Sn.muted(b), fontSize: 13, height: 1.4)),
        ]),
        actions: [
          SnButton(variant: SnVariant.secondary, size: SnSize.medium, onPressed: () => Navigator.pop(b), child: Text(S.t('Cancel'))),
          SnButton(size: SnSize.medium, onPressed: () => Navigator.pop(b, true), child: Text(S.t('Change'))),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    if (fresh.text != again.text) {
      toast(context, S.t('Passwords do not match.'), error: true);
      return;
    }
    final s = context.read<Session>();
    final r = await attempt(context, () => s.api.post('/api/m/profile/password', {'current': current.text, 'new': fresh.text}));
    if (r == null || !mounted) return;
    await s.replaceToken(r['token'] as String);       // the old token stopped working with the old password
    if (mounted) toast(context, '${r['message']}');
  }

  Future<void> changeEmail() async {
    final email = TextEditingController(), password = TextEditingController();
    final ok = await showSnDialog<bool>(
      context: context,
      builder: (b) => SnDialog(
        icon: const Icon(Icons.alternate_email_rounded),
        title: Text(S.t('Change email')),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          SnField(controller: email, autofocus: true, keyboardType: TextInputType.emailAddress, autofillHints: const [AutofillHints.email],
              decoration: InputDecoration(labelText: S.t('New email'), prefixIcon: const Icon(Icons.mail_outline_rounded))),
          const SizedBox(height: 10),
          SnField(controller: password, obscureText: true, decoration: InputDecoration(labelText: S.t('Your password'))),
          const SizedBox(height: 10),
          Text(S.t('We send a link to the new email. It changes when you open the link.'), style: TextStyle(color: Sn.muted(b), fontSize: 13, height: 1.4)),
        ]),
        actions: [
          SnButton(variant: SnVariant.secondary, size: SnSize.medium, onPressed: () => Navigator.pop(b), child: Text(S.t('Cancel'))),
          SnButton(size: SnSize.medium, onPressed: () => Navigator.pop(b, true), child: Text(S.t('Send the link'))),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    final r = await attempt(context, () => context.read<Session>().api.post('/api/m/profile/email', {'email': email.text.trim(), 'password': password.text}));
    if (r != null && mounted) toast(context, '${r['message']}');
  }

  String _role(String? role) => switch (role) {
        'owner' => S.t('Owner'),
        'admin' => S.t('Admin'),
        'staff' => S.t('Staff'),
        'viewer' => S.t('Partner (view only)'),
        _ => role ?? '',
      };

  @override
  Widget build(BuildContext context) {
    final x = p;
    final name = (x?['username'] as String? ?? '?');
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('My profile'))),
      bottomNavigationBar: x == null ? null : SaveBar(busy: busy, onSave: save),
      body: x == null
          ? const Center(child: SnSpinner())
          : ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 24), children: [
              SnCard(
                padding: const EdgeInsets.all(16),
                child: Row(children: [
                  CircleAvatar(
                    radius: 28,
                    backgroundColor: kAccent.withValues(alpha: .15),
                    child: Text(name.isEmpty ? '?' : name[0].toUpperCase(), style: const TextStyle(fontSize: 24, fontWeight: FontWeight.w800, color: kAccent)),
                  ),
                  const SizedBox(width: 14),
                  Expanded(
                    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Text(name, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
                      const SizedBox(height: 2),
                      Text('${x['email']}', style: TextStyle(color: Sn.muted(context))),
                      const SizedBox(height: 4),
                      Text([_role(x['role'] as String?), if (x['business'] != null) '${x['business']}'].join(' · '),
                          style: TextStyle(color: Sn.muted(context), fontSize: 12)),
                    ]),
                  ),
                ]),
              ),
              const SizedBox(height: 16),
              FieldGroup(title: S.t('Your details'), children: [
                SnField(controller: username, autofillHints: const [AutofillHints.username],
                    decoration: InputDecoration(labelText: S.t('Username'), helperText: S.t('You log in with it, or with your email.'), prefixIcon: const Icon(Icons.person_outline_rounded))),
              ]),
              FieldGroup(title: S.t('Security'), children: [
                SnTile(
                  contentPadding: EdgeInsets.zero,
                  leading: SnBadge(Icons.key_rounded, color: kGold),
                  title: Text(S.t('Change password')),
                  trailing: const Icon(Icons.chevron_right_rounded),
                  onTap: changePassword,
                ),
                SnTile(
                  contentPadding: EdgeInsets.zero,
                  leading: SnBadge(Icons.alternate_email_rounded, color: kAccent),
                  title: Text(S.t('Change email')),
                  subtitle: Text('${x['email']}'),
                  trailing: const Icon(Icons.chevron_right_rounded),
                  onTap: changeEmail,
                ),
              ]),
            ]),
    );
  }
}
