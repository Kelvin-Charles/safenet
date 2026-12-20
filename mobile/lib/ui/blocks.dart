import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import 'kit.dart';
import 'page_bits.dart';
import 'theme.dart';

/// A guide or a policy drawn with the app's own pieces. The server sends blocks:
/// {t: h|p|steps|ul|ol|code|note|table|flow|cards}; words are spans {x, b, i, c, url, guide}.
class BlocksView extends StatelessWidget {
  const BlocksView(this.blocks, {super.key, required this.onGuide});
  final List blocks;
  final void Function(String slug) onGuide;

  @override
  Widget build(BuildContext context) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        for (var i = 0; i < blocks.length; i++)
          Padding(padding: EdgeInsets.only(top: i == 0 ? 0 : (blocks[i]['t'] == 'h' ? 26 : 12)), child: _block(context, blocks[i] as Map)),
      ]);

  Widget _block(BuildContext context, Map b) => switch (b['t']) {
        'h' => Words(b['s'] as List, onGuide: onGuide,
            style: TextStyle(fontSize: (b['n'] as num) <= 2 ? 19 : 16, fontWeight: FontWeight.w800, height: 1.3, letterSpacing: -0.2)),
        'steps' => SnCard(
            padding: const EdgeInsets.all(16),
            child: StepList([
              for (final x in b['items'] as List)
                Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                  if (x['title'] != null) Text('${x['title']}', style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 15)),
                  if (x['title'] != null && (x['b'] as List).isNotEmpty) const SizedBox(height: 4),
                  BlocksView(x['b'] as List, onGuide: onGuide),
                ]),
            ]),
          ),
        'ul' || 'ol' => Column(children: [
            for (final (i, x) in (b['items'] as List).indexed)
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  SizedBox(
                    width: 22,
                    child: b['t'] == 'ol'
                        ? Text('${i + 1}.', style: TextStyle(fontWeight: FontWeight.w700, color: Sn.brand(context), height: 1.5))
                        : Padding(padding: const EdgeInsets.only(top: 8, left: 4),
                            child: Align(alignment: Alignment.topLeft, child: Container(width: 6, height: 6, decoration: const BoxDecoration(color: kAccent, shape: BoxShape.circle)))),
                  ),
                  Expanded(child: BlocksView(x['b'] as List, onGuide: onGuide)),
                ]),
              ),
          ]),
        'code' => CodeBox('${b['x']}', maxHeight: 340),
        'note' => Container(
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(
              color: (b['kind'] == 'warn' ? kWarn : kAccent).withValues(alpha: 0.1),
              borderRadius: BorderRadius.circular(Sn.r2),
            ),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Icon(b['kind'] == 'warn' ? Icons.warning_amber_rounded : Icons.lightbulb_outline_rounded, color: b['kind'] == 'warn' ? kWarn : kAccent, size: 22),
              const SizedBox(width: 12),
              Expanded(child: BlocksView(b['b'] as List, onGuide: onGuide)),
            ]),
          ),
        'table' => _table(context, b),
        'flow' => SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(children: [
              for (final x in b['items'] as List)
                if (x['arrow'] != null)
                  Padding(padding: const EdgeInsets.symmetric(horizontal: 6), child: Text('${x['arrow']}', style: TextStyle(color: Sn.muted(context), fontSize: 18)))
                else
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                    decoration: BoxDecoration(
                      gradient: x['on'] == true ? Sn.gradient : null,
                      color: x['on'] == true ? null : Sn.surface(context),
                      borderRadius: BorderRadius.circular(Sn.r2),
                      border: Border.all(color: Sn.line(context)),
                    ),
                    child: Column(children: [
                      Text('${x['x']}', style: TextStyle(fontWeight: FontWeight.w700, color: x['on'] == true ? Colors.white : Sn.ink(context))),
                      if (x['sub'] != null) Text('${x['sub']}', style: TextStyle(fontSize: 11.5, color: x['on'] == true ? Colors.white70 : Sn.muted(context))),
                    ]),
                  ),
            ]),
          ),
        'cards' => Column(children: [
            for (final x in b['items'] as List)
              SnCard(
                margin: const EdgeInsets.only(bottom: 10),
                onTap: x['guide'] == null ? null : () => onGuide('${x['guide']}'),
                child: SnTile(
                  title: Text('${x['title'] ?? ''}'),
                  subtitle: Text([x['tag'], x['x']].where((y) => y != null).join(' · ')),
                  trailing: const Icon(Icons.chevron_right_rounded),
                ),
              ),
          ]),
        _ => Words(b['s'] as List? ?? const [], onGuide: onGuide),
      };

  /// A phone is too narrow for columns: each row becomes a small card, its first cell as the title.
  Widget _table(BuildContext context, Map b) {
    final head = (b['head'] as List?)?.cast<String>();
    return SnCard(
      child: Column(children: [
        for (final (i, row) in (b['rows'] as List).indexed) ...[
          if (i > 0) Divider(height: 1, color: Sn.line(context)),
          Padding(
            padding: const EdgeInsets.all(14),
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              for (final (k, cell) in (row as List).indexed)
                if ((cell as List).isNotEmpty)
                  Padding(
                    padding: EdgeInsets.only(top: k == 0 ? 0 : 4),
                    child: k == 0
                        ? Words(cell, onGuide: onGuide, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 14))
                        : Words([if (head != null && k < head.length && head[k].isNotEmpty) {'x': '${head[k]}: ', 'm': 1}, ...cell], onGuide: onGuide),
                  ),
            ]),
          ),
        ],
      ]),
    );
  }
}

/// Words with bold, code and links. Links to guides stay in the app.
class Words extends StatefulWidget {
  const Words(this.spans, {super.key, required this.onGuide, this.style});
  final List spans;
  final void Function(String slug) onGuide;
  final TextStyle? style;

  @override
  State<Words> createState() => _WordsState();
}

class _WordsState extends State<Words> {
  final taps = <TapGestureRecognizer>[];

  void _drop() {
    for (final t in taps) {
      t.dispose();
    }
    taps.clear();
  }

  @override
  void dispose() {
    _drop();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    _drop();
    return Text.rich(TextSpan(style: TextStyle(height: 1.5, fontSize: 14.5, color: Sn.ink(context)).merge(widget.style), children: [
      for (final s in widget.spans.cast<Map>()) _span(context, s),
    ]));
  }

  TextSpan _span(BuildContext context, Map s) {
    TapGestureRecognizer? tap;
    if (s['guide'] != null || s['url'] != null) {
      tap = TapGestureRecognizer()
        ..onTap = () => s['guide'] != null ? widget.onGuide('${s['guide']}') : launchUrl(Uri.parse('${s['url']}'), mode: LaunchMode.externalApplication);
      taps.add(tap);
    }
    return TextSpan(
      text: '${s['x']}',
      recognizer: tap,
      style: TextStyle(
        fontWeight: s['b'] == 1 ? FontWeight.w800 : null,
        fontStyle: s['i'] == 1 ? FontStyle.italic : null,
        fontFamily: s['c'] == 1 ? 'monospace' : null,
        backgroundColor: s['c'] == 1 ? Sn.sunken(context) : null,
        color: tap != null ? (Sn.dark(context) ? const Color(0xFF8FB0FF) : kAccent) : (s['m'] == 1 ? Sn.muted(context) : null),
      ),
    );
  }
}
