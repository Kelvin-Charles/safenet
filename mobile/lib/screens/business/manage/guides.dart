import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/blocks.dart';
import '../../../ui/kit.dart';
import '../../../ui/page_bits.dart';
import '../../../ui/widgets.dart';

/// Setup guides, one per kind of equipment.
class GuidesScreen extends StatelessWidget {
  const GuidesScreen({super.key});

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(S.t('Setup guides'))),
        body: Loader<Map<String, dynamic>>(
          load: () => context.read<Session>().api.get('/api/m/guides'),
          builder: (context, d, reload) => ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 24), children: [
            for (final g in (d['items'] as List).cast<Map>())
              SnCard(
                margin: const EdgeInsets.only(bottom: 10),
                onTap: () => openPage(context, GuideScreen(slug: '${g['slug']}')),
                child: SnTile(
                  leading: SnBadge(_icon('${g['slug']}'), color: Colors.teal),
                  title: Text('${g['title']}'),
                  subtitle: Text('${g['about']}', maxLines: 3, overflow: TextOverflow.ellipsis),
                  trailing: const Icon(Icons.chevron_right_rounded),
                ),
              ),
          ]),
        ),
      );

  static IconData _icon(String slug) => switch (slug) {
        'getting-started' => Icons.flag_rounded,
        'mikrotik' || 'routers' || 'gateway' => Icons.router_rounded,
        _ => Icons.wifi_tethering_rounded,
      };
}

class GuideScreen extends StatelessWidget {
  const GuideScreen({super.key, required this.slug});
  final String slug;

  @override
  Widget build(BuildContext context) => _BlocksPage(path: '/api/m/guides/$slug', title: S.t('Setup guide'));
}

class PrivacyScreen extends StatelessWidget {
  const PrivacyScreen({super.key});

  @override
  Widget build(BuildContext context) => _BlocksPage(path: '/api/m/privacy', title: S.t('Privacy policy'));
}

class _BlocksPage extends StatelessWidget {
  const _BlocksPage({required this.path, required this.title});
  final String path, title;

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: SnAppBar(title: Text(title)),
        body: Loader<Map<String, dynamic>>(
          load: () => context.read<Session>().api.get(path),
          builder: (context, d, reload) => ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 32), children: [
            Text('${d['title']}', style: const TextStyle(fontSize: 26, fontWeight: FontWeight.w800, height: 1.2, letterSpacing: -0.5)),
            if (d['about'] != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text('${d['about']}', style: TextStyle(color: Sn.muted(context), height: 1.45))),
            const SizedBox(height: 18),
            BlocksView(d['blocks'] as List, onGuide: (slug) => openPage(context, GuideScreen(slug: slug))),
          ]),
        ),
      );
}
