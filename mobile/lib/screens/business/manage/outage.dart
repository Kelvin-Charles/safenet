import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';

import '../../../core/api.dart';
import '../../../core/format.dart';
import '../../../core/session.dart';
import '../../../core/strings.dart';
import '../../../ui/form_bits.dart';
import '../../../ui/kit.dart';
import '../../../ui/page_bits.dart';
import '../../../ui/theme.dart';
import '../../../ui/widgets.dart';

/// Make up for an outage: when it was, who lost time, then give it back (with an SMS).
class OutageScreen extends StatefulWidget {
  const OutageScreen({super.key});

  @override
  State<OutageScreen> createState() => _OutageScreenState();
}

class _OutageScreenState extends State<OutageScreen> {
  Map<String, dynamic>? d;
  Object? problem;
  int? site;
  late DateTime from, to;
  int give = 0;
  bool sms = true, busy = false;
  Set<int>? picked;                      // null until a search has listed the guests
  final text = TextEditingController(), note = TextEditingController();

  @override
  void initState() {
    super.initState();
    final now = DateTime.now();
    to = DateTime(now.year, now.month, now.day, now.hour, now.minute);
    from = to.subtract(const Duration(hours: 2));
    site = context.read<Session>().api.siteId;
    ask();
  }

  @override
  void dispose() {
    text.dispose();
    note.dispose();
    super.dispose();
  }

  static final _iso = DateFormat("yyyy-MM-dd'T'HH:mm");

  Map<String, dynamic> body({bool apply = false}) => {
        'site_id': site, 'starts_at': _iso.format(from), 'ends_at': _iso.format(to), 'give': give, 'text': text.text, 'note': note.text,
        if (picked != null) ...{'picking': true, 'vid': picked!.toList(), 'sms': sms},
        if (apply) 'apply': true,
      };

  void fill(Map<String, dynamic> r) => setState(() {
        d = r;
        site = r['site'] as int;
        give = (r['give'] as num).toInt();
        final s = r['sms'] as Map;
        sms = s['on'] == true;
        if (text.text.isEmpty) text.text = '${s['text']}';
      });

  /// Only the sites and wording at first; nothing is looked up until a time is chosen.
  Future<void> ask() async {
    setState(() => problem = null);
    try {
      final r = await context.read<Session>().api.get('/api/m/outage');
      if (!mounted) return;
      if (site != null) r['site'] = site;
      fill(r);
    } catch (e) {
      if (mounted) setState(() => problem = e);
    }
  }

  Future<void> look() async {
    setState(() => busy = true);
    final r = await attempt(context, () => context.read<Session>().api.post('/api/m/outage', body()));
    if (!mounted) return;
    setState(() => busy = false);
    if (r == null) return;
    if (r['problem'] != null) toast(context, '${r['problem']}', error: true);
    picked ??= {for (final x in r['items'] as List) x['id'] as int};
    fill(r);
  }

  void again() => setState(() => picked = null);        // another site or time: search again

  Future<void> apply() async {
    await look();                        // the cost for who is ticked now, and this message
    if (!mounted || d!['problem'] != null) return;
    final n = picked!.length, s = d!['sms'] as Map;
    final yes = await confirm(
        context,
        [S.t('Give the lost time back to {n} guests?', {'n': n}), if (sms && (s['cost'] as num) > 0) S.t('SMS cost {amount}.', {'amount': money(s['cost'] as num, '${d!['currency']}')})].join(' '),
        yes: S.t('Give it back'));
    if (!yes || !mounted) return;
    setState(() => busy = true);
    Map<String, dynamic>? r;
    try {
      r = await context.read<Session>().api.post('/api/m/outage', body(apply: true));
    } on ApiError catch (e) {
      if (mounted) toast(context, noAnswer(e) ? S.t('No answer from SafeNet. Open this page again to see if it was done.') : e.message, error: true);
    }
    if (!mounted) return;
    setState(() => busy = false);
    if (r == null) return;
    toast(context, '${r['message']}');
    Navigator.pop(context);
  }

  Future<void> pick(bool start) async {
    final was = start ? from : to, now = DateTime.now();
    final day = await showDatePicker(context: context, initialDate: was, firstDate: now.subtract(const Duration(days: 60)), lastDate: now);
    if (day == null || !mounted) return;
    final time = await showTimePicker(context: context, initialTime: TimeOfDay.fromDateTime(was));
    if (time == null || !mounted) return;
    final at = DateTime(day.year, day.month, day.day, time.hour, time.minute);
    setState(() {
      start ? from = at : to = at;
      picked = null;
    });
  }

  @override
  Widget build(BuildContext context) {
    final x = d;
    final items = picked == null || x == null ? const <Map>[] : (x['items'] as List).cast<Map>();
    final cur = '${x?['currency'] ?? ''}';
    final s = x?['sms'] as Map? ?? const {};
    return Scaffold(
      appBar: SnAppBar(title: Text(S.t('Make up for an outage'))),
      bottomNavigationBar: items.isEmpty
          ? null
          : SaveBar(busy: busy, onSave: picked!.isEmpty ? () => toast(context, S.t('Choose at least one guest.'), error: true) : apply,
              label: S.t('Give back to {n} guests', {'n': picked!.length})),
      body: x == null
          ? (problem != null ? ErrorView(message: '$problem', error: problem, onRetry: ask) : const SkeletonList())
          : ListView(padding: const EdgeInsets.fromLTRB(16, 8, 16, 24), children: [
              SnNotice(x['reyee'] == true
                  ? S.t('Guests whose codes were running get a free code for the time they lost.')
                  : S.t('Codes that were running get their lost time added back.'), icon: Icons.healing_rounded),
              const SizedBox(height: 14),
              FieldGroup(title: S.t('When was it?'), children: [
                if ((x['sites'] as List).length > 1)
                  PickField(label: S.t('Site'), items: x['sites'] as List, value: site, icon: Icons.place_outlined, onChanged: (v) {
                    site = v;
                    again();
                  }),
                Row(children: [
                  Expanded(child: _Moment(label: S.t('From'), at: from, onTap: () => pick(true))),
                  const SizedBox(width: 10),
                  Expanded(child: _Moment(label: S.t('To'), at: to, onTap: () => pick(false))),
                ]),
                Text(S.t('Lasted {time}', {'time': minutesLabel(to.difference(from).inMinutes.clamp(0, 1 << 20))}), style: TextStyle(color: Sn.muted(context), fontSize: 13)),
                SnButton.icon(variant: picked == null ? SnVariant.primary : SnVariant.secondary, loading: busy && items.isEmpty, onPressed: busy ? null : () {
                  picked = null;
                  look();
                }, icon: const Icon(Icons.person_search_rounded), label: Text(S.t('Find who was hit'))),
              ]),
              if (picked != null && items.isEmpty) SnCard(child: EmptyView(icon: Icons.sentiment_satisfied_rounded, text: S.t('Nobody had a running code at that time.'))),
              if (items.isNotEmpty) ...[
                FieldGroup(title: S.t('What they get'), children: [
                  SnSelect<int>(
                    label: S.t('Time for each guest'),
                    value: give,
                    items: {if (x['reyee'] != true) 0: S.t('What each one lost'), for (final m in x['lengths'] as List) (m['id'] as num).toInt(): '${m['name']}'},
                    onChanged: (v) {
                      give = v;
                      look();
                    },
                  ),
                  if (s['ready'] == true) ...[
                    SwitchRow(title: S.t('Tell them by SMS'), subtitle: S.t('{n} phones · {amount}', {'n': s['phones'], 'amount': money(s['cost'] as num, cur)}), value: sms, onChanged: (v) {
                      sms = v;
                      look();
                    }),
                    if (sms) SnField(controller: text, minLines: 3, maxLines: 6, decoration: InputDecoration(labelText: S.t('Message'), helperText: S.t('{time} and {link} are filled in for each guest.', {'time': '{time}', 'link': '{link}'}))),
                  ],
                  SnField(controller: note, decoration: InputDecoration(labelText: S.t('Note for yourself'), hintText: S.t('e.g. power cut'))),
                ]),
                SectionTitle(S.t('{n} guests', {'n': items.length}),
                    trailing: SnButton(
                      variant: SnVariant.ghost,
                      size: SnSize.small,
                      onPressed: () {
                        picked = picked!.length == items.length ? {} : {for (final i in items) i['id'] as int};
                        look();
                      },
                      child: Text(picked!.length == items.length ? S.t('Untick all') : S.t('Tick all')),
                    )),
                SnCard(
                  child: Column(children: [
                    for (final i in items)
                      SnTile(
                        leading: Icon(picked!.contains(i['id']) ? Icons.check_box_rounded : Icons.check_box_outline_blank_rounded, color: picked!.contains(i['id']) ? kAccent : null),
                        title: Text('${i['code']}'),
                        subtitle: Text([if (i['phone'] != null) localPhone('${i['phone']}'), S.t('lost {time}', {'time': i['lost']})].join(' · ')),
                        trailing: Pill('+ ${i['gets']}', color: kGood),
                        onTap: () => setState(() => picked!.contains(i['id']) ? picked!.remove(i['id']) : picked!.add(i['id'] as int)),
                      ),
                  ]),
                ),
              ],
              if ((x['history'] as List).isNotEmpty) ...[
                SectionTitle(S.t('Before')),
                SnCard(
                  child: Column(children: [
                    for (final o in x['history'] as List)
                      SnTile(
                        leading: const SnBadge(Icons.history_rounded, color: Colors.blueGrey),
                        title: Text('${when(o['from'] as String?)} – ${when(o['to'] as String?)}'),
                        subtitle: Text([if (o['site'] != null) o['site'], S.t('{n} guests', {'n': o['guests']})].join(' · ')),
                      ),
                  ]),
                ),
              ],
            ]),
    );
  }
}

class _Moment extends StatelessWidget {
  const _Moment({required this.label, required this.at, required this.onTap});
  final String label;
  final DateTime at;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => SnPressable(
        onTap: onTap,
        child: Container(
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(color: Sn.sunken(context), borderRadius: BorderRadius.circular(Sn.r2)),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(label, style: TextStyle(fontSize: 12, color: Sn.muted(context), fontWeight: FontWeight.w600)),
            const SizedBox(height: 4),
            Text(DateFormat('HH:mm').format(at), style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800)),
            Text(dayName(at.toIso8601String()), style: TextStyle(fontSize: 12.5, color: Sn.muted(context))),
          ]),
        ),
      );
}
