import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../core/format.dart';
import '../core/strings.dart';
import 'kit.dart';
import 'widgets.dart';

/// Copies any text and says so.
void copyText(BuildContext context, String text) {
  Clipboard.setData(ClipboardData(text: text));
  toast(context, S.t('Copied'));
}

/// A phone number the way people type it, with no spaces: 0712345678.
String plainPhone(String p) => localPhone(p).replaceAll(' ', '');

/// A small copy button.
class CopyButton extends StatelessWidget {
  const CopyButton(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) =>
      SnIconButton(icon: const Icon(Icons.copy_rounded, size: 18), tooltip: S.t('Copy'), onPressed: () => copyText(context, text));
}

/// A phone number with Copy, Call and WhatsApp.
class PhoneActions extends StatelessWidget {
  const PhoneActions(this.phone, {super.key, this.label});
  final String phone;
  final String? label;

  @override
  Widget build(BuildContext context) => Row(children: [
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            if (label != null) Text(label!, style: TextStyle(color: Theme.of(context).colorScheme.outline, fontSize: 12)),
            Text(localPhone(phone), style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 17)),
          ]),
        ),
        CopyButton(plainPhone(phone)),
        SnIconButton(
          icon: const Icon(Icons.call_outlined, size: 20),
          tooltip: S.t('Call'),
          onPressed: () => launchUrl(Uri.parse('tel:+$phone')),
        ),
        SnIconButton(
          icon: const Icon(Icons.chat_outlined, size: 20),
          tooltip: 'WhatsApp',
          onPressed: () => launchUrl(Uri.parse('https://wa.me/$phone'), mode: LaunchMode.externalApplication),
        ),
      ]);
}
