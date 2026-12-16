import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:printing/printing.dart';
import 'package:provider/provider.dart';
import 'package:share_plus/share_plus.dart';

import '../../core/session.dart';
import '../../core/strings.dart';
import '../../ui/kit.dart';
import '../../ui/widgets.dart';

/// The voucher cards as a PDF: to the phone's print window, or saved / sent with the share sheet.
Future<void> voucherPdf(BuildContext context, Map<String, dynamic> query, {required bool print}) async {
  final s = context.read<Session>();
  final bytes = await attempt(context, () => s.api.getBytes('/api/m/vouchers/print.pdf', query));
  if (bytes == null || !context.mounted) return;
  final pdf = Uint8List.fromList(bytes);
  final label = '${query['batch'] ?? ''}'.toLowerCase().replaceAll(RegExp(r'[^a-z0-9]+'), '-').replaceAll(RegExp(r'^-+|-+$'), '');
  final name = 'vouchers${label.isEmpty ? '' : '-$label'}.pdf';
  if (print) {
    await attempt(context, () => Printing.layoutPdf(name: name, onLayout: (_) async => pdf));
  } else {
    await SharePlus.instance.share(ShareParams(
      files: [XFile.fromData(pdf, mimeType: 'application/pdf', name: name)],
      fileNameOverrides: [name],
      subject: S.t('Vouchers'),
    ));
  }
}

/// Print and Download PDF, side by side. Shows that it is working while the PDF is made.
class VoucherPdfButtons extends StatefulWidget {
  const VoucherPdfButtons({super.key, required this.query});
  final Map<String, dynamic> query;

  @override
  State<VoucherPdfButtons> createState() => _VoucherPdfButtonsState();
}

class _VoucherPdfButtonsState extends State<VoucherPdfButtons> {
  bool busy = false;

  Future<void> run(bool print) async {
    setState(() => busy = true);
    try {
      await voucherPdf(context, widget.query, print: print);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Row(children: [
        Expanded(
          child: SnButton.icon(
            size: SnSize.medium,
            onPressed: busy ? null : () => run(true),
            icon: const Icon(Icons.print_rounded),
            label: Text(S.t('Print')),
          ),
        ),
        const SizedBox(width: 8),
        Expanded(
          child: SnButton.icon(
            variant: SnVariant.secondary,
            size: SnSize.medium,
            onPressed: busy ? null : () => run(false),
            icon: const Icon(Icons.picture_as_pdf_rounded),
            label: Text(S.t('Save PDF')),
          ),
        ),
      ]);
}

/// Print unused codes any time after they were made: all of them, or one batch.
class PrintVouchersSheet extends StatefulWidget {
  const PrintVouchersSheet({super.key});

  @override
  State<PrintVouchersSheet> createState() => _PrintVouchersSheetState();
}

class _PrintVouchersSheetState extends State<PrintVouchersSheet> {
  Map<String, dynamic>? d;
  String? error, batch;

  @override
  void initState() {
    super.initState();
    load();
  }

  Future<void> load() async {
    try {
      final r = await context.read<Session>().api.get('/api/m/vouchers/print');
      if (mounted) setState(() => d = r);
    } catch (e) {
      if (mounted) setState(() => error = '$e');
    }
  }

  @override
  Widget build(BuildContext context) {
    final title = Theme.of(context).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w700);
    final batches = d == null ? const [] : d!['batches'] as List;
    final total = d == null ? 0 : d!['total'] as int;
    final most = d == null ? 0 : d!['most'] as int;
    final chosen = batch == null ? total : batches.firstWhere((b) => b['name'] == batch)['count'] as int;
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 16),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text(S.t('Print unused vouchers'), style: title),
          const SizedBox(height: 4),
          Text(S.t('Codes customers bought online are not included.'), style: TextStyle(color: Theme.of(context).colorScheme.outline)),
          const SizedBox(height: 12),
          if (error != null)
            Text(error!)
          else if (d == null)
            const SizedBox(height: 120, child: Center(child: SnSpinner()))
          else if (total == 0)
            EmptyView(icon: Icons.print_disabled_outlined, text: S.t('There are no unused vouchers to print.'))
          else ...[
            ConstrainedBox(
              constraints: BoxConstraints(maxHeight: MediaQuery.of(context).size.height * 0.4),
              child: ListView(shrinkWrap: true, children: [
                _choice(S.t('All unused vouchers'), total, null),
                for (final b in batches) _choice(b['name'] as String, b['count'] as int, b['name'] as String),
              ]),
            ),
            if (chosen > most)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Text(S.t('Only the first {n} are printed at once. Print one batch at a time.', {'n': most})),
              ),
            const SizedBox(height: 12),
            VoucherPdfButtons(query: {'batch': ?batch}),
          ],
        ]),
      ),
    );
  }

  Widget _choice(String name, int count, String? value) => SnTile(
        title: Text(name, maxLines: 1, overflow: TextOverflow.ellipsis),
        trailing: Row(mainAxisSize: MainAxisSize.min, children: [
          Text('$count'),
          const SizedBox(width: 8),
          Icon(batch == value ? Icons.radio_button_checked_rounded : Icons.radio_button_off_rounded,
              color: batch == value ? Theme.of(context).colorScheme.primary : Theme.of(context).colorScheme.outline),
        ]),
        onTap: () => setState(() => batch = value),
      );
}
