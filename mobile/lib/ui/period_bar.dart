import 'package:flutter/material.dart';
import 'package:intl/intl.dart';

import '../core/strings.dart';
import 'kit.dart';

/// A period to filter by: one of the server's names, or two dates ('custom').
class Period {
  const Period([this.id = 'all', this.from, this.to]);
  final String id;
  final DateTime? from, to;

  static String _day(DateTime d) => DateFormat('yyyy-MM-dd').format(d);

  Map<String, dynamic> get query => {
        if (id != 'all') 'period': id,
        if (id == 'custom' && from != null) 'from': _day(from!),
        if (id == 'custom' && to != null) 'to': _day(to!),
      };

  /// Changes whenever the choice does (for Loader.reloadKey).
  String get key => query.values.join('/');
}

/// Chips to choose a period; "Choose dates" opens the calendar.
class PeriodBar extends StatelessWidget {
  const PeriodBar({super.key, required this.value, required this.onChanged, this.padding = const EdgeInsets.symmetric(horizontal: 12)});
  final Period value;
  final ValueChanged<Period> onChanged;
  final EdgeInsets padding;

  static const names = {
    'all': 'All time',
    'today': 'Today',
    'yesterday': 'Yesterday',
    '7d': 'Last 7 days',
    '30d': 'Last 30 days',
    'this_month': 'This month',
    'last_month': 'Last month',
    'this_year': 'This year',
  };

  Future<void> _choose(BuildContext context) async {
    final now = DateTime.now();
    final r = await showDateRangePicker(
      context: context,
      firstDate: DateTime(2015),
      lastDate: DateTime(now.year, now.month, now.day),
      initialDateRange: value.id == 'custom' ? DateTimeRange(start: value.from!, end: value.to!) : null,
    );
    if (r != null) onChanged(Period('custom', r.start, r.end));
  }

  @override
  Widget build(BuildContext context) {
    final custom = value.id == 'custom';
    final f = DateFormat('d/M/yy');
    return SizedBox(
      height: 48,
      child: ListView(scrollDirection: Axis.horizontal, padding: padding, children: [
        for (final p in names.entries)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 4),
            child: SnChip(label: Text(S.t(p.value)), selected: value.id == p.key, onSelected: (_) => onChanged(Period(p.key))),
          ),
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4),
          child: SnChip(
            label: Text(custom ? '${f.format(value.from!)} – ${f.format(value.to!)}' : S.t('Choose dates')),
            selected: custom,
            onSelected: (_) => _choose(context),
          ),
        ),
      ]),
    );
  }
}
