import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/session.dart';
import '../core/strings.dart';
import 'kit.dart';
import 'phone_bits.dart';
import 'theme.dart';
import 'widgets.dart';

/// Pieces the app's pages share: opening a page, notices, rows to copy, lists that load as you scroll.

Future<T?> openPage<T>(BuildContext context, Widget page) => Navigator.push<T>(context, MaterialPageRoute(builder: (_) => page));

/// An icon on a soft tile of its colour.
class SnBadge extends StatelessWidget {
  const SnBadge(this.icon, {super.key, this.color = kAccent, this.size = 40});
  final IconData icon;
  final Color color;
  final double size;

  @override
  Widget build(BuildContext context) {
    // dark colours get lighter on the dark theme, so the icon stays readable
    final c = Sn.dark(context) && color.computeLuminance() < 0.18 ? Color.lerp(color, Colors.white, 0.45)! : color;
    return Container(
      width: size,
      height: size,
      decoration: BoxDecoration(color: c.withValues(alpha: 0.12), borderRadius: BorderRadius.circular(size * 0.3)),
      child: Icon(icon, color: c, size: size * 0.52),
    );
  }
}

/// A coloured message: good news, a warning or a problem, with one thing to do about it.
class SnNotice extends StatelessWidget {
  const SnNotice(this.text, {super.key, this.title, this.color = kAccent, this.icon = Icons.info_outline_rounded, this.action, this.onAction});
  final String text;
  final String? title, action;
  final Color color;
  final IconData icon;
  final VoidCallback? onAction;

  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: color.withValues(alpha: Sn.dark(context) ? 0.16 : 0.09),
          borderRadius: BorderRadius.circular(Sn.r2),
          border: Border.all(color: color.withValues(alpha: 0.28)),
        ),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Icon(icon, color: color, size: 22),
          const SizedBox(width: 12),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              if (title != null) Text(title!, style: TextStyle(fontWeight: FontWeight.w800, color: Sn.ink(context))),
              Text(text, style: TextStyle(color: Sn.ink(context), height: 1.4, fontSize: 13.5)),
              if (action != null)
                Padding(
                  padding: const EdgeInsets.only(top: 10),
                  child: SnButton(size: SnSize.small, onPressed: onAction, child: Text(action!)),
                ),
            ]),
          ),
        ]),
      );
}

/// Something to type or paste elsewhere (an address, a key): the label, the value, and Copy.
class CopyRow extends StatelessWidget {
  const CopyRow({super.key, required this.label, required this.value});
  final String label, value;

  @override
  Widget build(BuildContext context) => SnPressable(
        onTap: () => copyText(context, value),
        scale: 0.985,
        child: Container(
          padding: const EdgeInsets.fromLTRB(14, 10, 6, 10),
          decoration: BoxDecoration(color: Sn.sunken(context), borderRadius: BorderRadius.circular(Sn.r2)),
          child: Row(children: [
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(label, style: TextStyle(fontSize: 12, color: Sn.muted(context), fontWeight: FontWeight.w600)),
                const SizedBox(height: 2),
                Text(value, style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: Sn.ink(context), height: 1.35)),
              ]),
            ),
            CopyButton(value),
          ]),
        ),
      );
}

/// Commands to paste into a device.
class CodeBox extends StatelessWidget {
  const CodeBox(this.text, {super.key, this.title, this.maxHeight = 260});
  final String text;
  final String? title;
  final double maxHeight;

  @override
  Widget build(BuildContext context) => Container(
        clipBehavior: Clip.antiAlias,
        decoration: BoxDecoration(color: const Color(0xFF0B1430), borderRadius: BorderRadius.circular(Sn.r2)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 4, 6, 0),
            child: Row(children: [
              Expanded(child: Text(title ?? '', maxLines: 1, overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: Colors.white70, fontSize: 12.5, fontWeight: FontWeight.w700))),
              SnButton.icon(
                variant: SnVariant.light,
                size: SnSize.small,
                onPressed: () => copyText(context, text),
                icon: const Icon(Icons.copy_rounded),
                label: Text(S.t('Copy')),
              ),
            ]),
          ),
          const SizedBox(height: 4),
          ConstrainedBox(
            constraints: BoxConstraints(maxHeight: maxHeight),
            child: SingleChildScrollView(
              padding: const EdgeInsets.fromLTRB(14, 4, 14, 14),
              child: SelectableText(text, style: const TextStyle(fontFamily: 'monospace', fontSize: 12, height: 1.5, color: Color(0xFFD6E2FF))),
            ),
          ),
        ]),
      );
}

/// Numbered steps.
class StepList extends StatelessWidget {
  const StepList(this.steps, {super.key});
  final List<Widget> steps;

  @override
  Widget build(BuildContext context) => Column(children: [
        for (var i = 0; i < steps.length; i++)
          Padding(
            padding: EdgeInsets.only(bottom: i == steps.length - 1 ? 0 : 14),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Container(
                width: 26,
                height: 26,
                alignment: Alignment.center,
                decoration: const BoxDecoration(gradient: Sn.gradient, shape: BoxShape.circle),
                child: Text('${i + 1}', style: const TextStyle(color: Colors.white, fontSize: 12.5, fontWeight: FontWeight.w800)),
              ),
              const SizedBox(width: 12),
              Expanded(child: Padding(padding: const EdgeInsets.only(top: 3), child: steps[i])),
            ]),
          ),
      ]);
}

/// Two a row, each row as tall as its words need; one a row where the phone is too narrow for the letters.
class PairGrid extends StatelessWidget {
  const PairGrid({super.key, required this.children, this.gap = 12});
  final List<Widget> children;
  final double gap;

  @override
  Widget build(BuildContext context) => MediaQuery.sizeOf(context).width / MediaQuery.textScalerOf(context).scale(1) < 340
      ? Column(children: [for (final (i, c) in children.indexed) Padding(padding: EdgeInsets.only(top: i == 0 ? 0 : gap), child: c)])
      : Column(children: [
        for (var i = 0; i < children.length; i += 2)
          Padding(
            padding: EdgeInsets.only(top: i == 0 ? 0 : gap),
            child: IntrinsicHeight(
              child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                Expanded(child: children[i]),
                SizedBox(width: gap),
                Expanded(child: i + 1 < children.length ? children[i + 1] : const SizedBox.shrink()),
              ]),
            ),
          ),
      ]);
}

/// A label on the left, a value on the right.
class FactRow extends StatelessWidget {
  const FactRow(this.label, this.value, {super.key, this.strong = false, this.color});
  final String label, value;
  final bool strong;
  final Color? color;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 5),
        child: Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, crossAxisAlignment: CrossAxisAlignment.start, children: [
          Flexible(child: Text(label, style: TextStyle(color: Sn.muted(context), fontSize: 14))),
          const SizedBox(width: 12),
          Flexible(
            child: Text(value, textAlign: TextAlign.right,
                style: TextStyle(fontWeight: strong ? FontWeight.w800 : FontWeight.w600, fontSize: strong ? 17 : 14, color: color ?? Sn.ink(context))),
          ),
        ]),
      );
}

/// A search box that waits for a pause in typing.
class SearchBox extends StatefulWidget {
  const SearchBox({super.key, required this.hint, required this.onChanged, this.wait = const Duration(milliseconds: 350)});
  final String hint;
  final ValueChanged<String> onChanged;
  final Duration wait;

  @override
  State<SearchBox> createState() => _SearchBoxState();
}

class _SearchBoxState extends State<SearchBox> {
  final c = TextEditingController();
  Timer? t;

  @override
  void dispose() {
    t?.cancel();
    c.dispose();
    super.dispose();
  }

  void typed(String v) {
    t?.cancel();
    setState(() {});
    t = Timer(widget.wait, () => widget.onChanged(v.trim()));
  }

  @override
  Widget build(BuildContext context) => SnField(
        controller: c,
        onChanged: typed,
        autocorrect: false,
        textInputAction: TextInputAction.search,
        decoration: InputDecoration(
          hintText: widget.hint,
          prefixIcon: const Icon(Icons.search_rounded),
          suffixIcon: c.text.isEmpty
              ? null
              : SnIconButton(
                  icon: const Icon(Icons.close_rounded, size: 18),
                  onPressed: () {
                    c.clear();
                    typed('');
                  }),
        ),
      );
}

/// A list from the server that loads the next page near its end. `head` is drawn above it with the first page's data.
class PagedList extends StatefulWidget {
  const PagedList({super.key, required this.path, this.query = const {}, required this.item, required this.empty, this.head, this.reloadKey = 0,
      this.emptyIcon = Icons.inbox_outlined, this.bottom = 24});
  final String path;
  final Map<String, dynamic> query;
  final Widget Function(BuildContext context, Map<String, dynamic> row, Future<void> Function() reload) item;
  final Widget Function(BuildContext context, Map<String, dynamic> first)? head;
  final String empty;
  final IconData emptyIcon;
  final int reloadKey;
  final double bottom;

  @override
  State<PagedList> createState() => _PagedListState();
}

class _PagedListState extends State<PagedList> {
  final scroll = ScrollController();
  Map<String, dynamic>? first;
  var rows = <Map<String, dynamic>>[];
  int page = 1, pages = 1, asked = 0;
  bool loading = false;
  Object? error;

  @override
  void initState() {
    super.initState();
    scroll.addListener(() {
      if (scroll.position.extentAfter < 500) more();
    });
    reload();
  }

  @override
  void didUpdateWidget(covariant PagedList old) {
    super.didUpdateWidget(old);
    if ('${old.path}${old.query}${old.reloadKey}' != '${widget.path}${widget.query}${widget.reloadKey}') reload();
  }

  @override
  void dispose() {
    scroll.dispose();
    super.dispose();
  }

  Future<void> reload() => _get(1);

  void more() {
    if (!loading && first != null && page < pages) _get(page + 1);
  }

  Future<void> _get(int n) async {
    final mine = ++asked;                 // only the newest question's answer counts (typing fast, changing the filter)
    loading = true;
    try {
      final d = await context.read<Session>().api.get(widget.path, {...widget.query, 'page': '$n'});
      if (!mounted || mine != asked) return;
      setState(() {
        final got = (d['items'] as List).map((x) => Map<String, dynamic>.from(x as Map)).toList();
        if (n == 1) first = d;
        rows = n == 1 ? got : [...rows, ...got];
        page = n;
        pages = (d['pages'] as num? ?? 1).toInt();
        error = null;
      });
    } catch (e) {
      if (mounted && mine == asked) setState(() => error = e);
    } finally {
      if (mine == asked) loading = false;
    }
  }

  @override
  Widget build(BuildContext context) {
    if (first == null) {
      return error != null ? ErrorView(message: '$error', error: error, onRetry: reload) : const SkeletonList();
    }
    final head = widget.head?.call(context, first!);
    return RefreshIndicator(
      onRefresh: reload,
      child: ListView(
        controller: scroll,
        physics: const AlwaysScrollableScrollPhysics(),
        padding: EdgeInsets.fromLTRB(16, 4, 16, widget.bottom),
        children: [
          ?head,
          if (rows.isEmpty) EmptyView(icon: widget.emptyIcon, text: widget.empty),
          if (rows.isNotEmpty)
            SnCard(
              child: Column(children: [
                for (var i = 0; i < rows.length; i++) ...[
                  if (i > 0) Divider(height: 1, indent: 16, endIndent: 16, color: Sn.line(context)),
                  widget.item(context, rows[i], reload),
                ],
              ]),
            ),
          if (error != null)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: SnButton(variant: SnVariant.secondary, size: SnSize.medium, onPressed: () => _get(page + 1), child: Text(S.t('Try again'))),
            )
          else if (page < pages)
            const Padding(padding: EdgeInsets.all(20), child: Center(child: SnSpinner())),
        ],
      ),
    );
  }
}

/// Runs a call that can take a while (a controller far away), with a button that shows it. Says what the server said.
class ActButton extends StatefulWidget {
  const ActButton({super.key, required this.label, required this.run, this.variant = SnVariant.primary, this.size = SnSize.large, this.icon, this.expand = false});
  final String label;
  final Future<void> Function() run;
  final SnVariant variant;
  final SnSize size;
  final IconData? icon;
  final bool expand;

  @override
  State<ActButton> createState() => _ActButtonState();
}

class _ActButtonState extends State<ActButton> {
  bool busy = false;

  @override
  Widget build(BuildContext context) => SnButton.icon(
        variant: widget.variant,
        size: widget.size,
        expand: widget.expand,
        loading: busy,
        onPressed: () async {
          setState(() => busy = true);
          try {
            await widget.run();
          } finally {
            if (mounted) setState(() => busy = false);
          }
        },
        icon: widget.icon == null ? null : Icon(widget.icon),
        label: Text(widget.label, textAlign: TextAlign.center),
      );
}

/// Sends a change and shows the server's words (its warning in amber, its refusal as an error). True when it went through.
Future<bool> send(BuildContext context, String path, [Map<String, dynamic>? body, bool delete = false]) async {
  final api = context.read<Session>().api;
  final r = await attempt(context, () => delete ? api.delete(path) : api.post(path, body));
  if (r == null) return false;
  final said = '${r['message'] ?? ''}';
  if (context.mounted) toast(context, said.isEmpty ? S.t('Saved') : said, error: r['ok'] == false);
  return r['ok'] != false;
}

/// The server's answer when the phone never heard back.
bool noAnswer(Object e) => e is ApiError && e.status == 0;
