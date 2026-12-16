"""Voucher cards to cut out, as an A4 PDF (ReportLab): three across, eight down, like the web print page."""
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

W, H = A4
MARGIN, GAP = 8 * mm, 3 * mm
COLS, ROWS = 3, 8
CW = (W - 2 * MARGIN - (COLS - 1) * GAP) / COLS
CH = (H - 2 * MARGIN - (ROWS - 1) * GAP) / ROWS
INK, MUTED, LINE = colors.HexColor('#0f172a'), colors.HexColor('#475569'), colors.HexColor('#94a3b8')
BLUE, GREEN = colors.HexColor('#0d6efd'), colors.HexColor('#15803d')


def plain(text):
    """The PDF's built-in fonts have no emoji or other scripts: those characters are left out."""
    return ' '.join(str(text or '').replace('\u2019', "'").replace('\u2013', '-').replace('\u2014', '-')
                    .encode('latin-1', 'ignore').decode('latin-1').split())


def _fit(text, font, size, width):
    """The text, cut with dots when it is wider than the space."""
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + '...', font, size) > width:
        text = text[:-1]
    return text.rstrip() + '...'


def build(vouchers, hotspot, tr, title=''):
    """`hotspot`: app._hotspot_settings()'s dict. Returns the PDF's bytes."""
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4)
    name = plain(hotspot['name']) or 'Wi-Fi'
    c.setTitle(plain(f"{tr('Vouchers')} {title} - {name}"))
    c.setAuthor('SafeNet')
    for i, v in enumerate(vouchers):
        slot = i % (COLS * ROWS)
        if i and slot == 0:
            c.showPage()
        x = MARGIN + (slot % COLS) * (CW + GAP)
        top = H - MARGIN - (slot // COLS) * (CH + GAP)
        _card(c, x, top, v, name, hotspot, tr)
    c.save()
    return out.getvalue()


def _card(c, x, top, v, name, hotspot, tr):
    pad = 3 * mm
    left, width = x + pad, CW - 2 * pad
    c.setStrokeColor(LINE)
    c.setLineWidth(0.6)
    c.setDash(3, 2)
    c.roundRect(x, top - CH, CW, CH, 4)
    c.setDash()
    # the business, and the price on the right
    tag = tr('FREE TRIAL') if v.is_free else f"{hotspot['currency']} {v.price:,.0f}" if v.price is not None else ''
    tag_width = stringWidth(tag, 'Helvetica-Bold', 9)
    y = top - 13
    if tag:
        c.setFont('Helvetica-Bold', 9)
        c.setFillColor(GREEN if v.is_free else BLUE)
        c.drawRightString(left + width, y, tag)
    c.setFillColor(INK)
    c.setFont('Helvetica-Bold', 10)
    c.drawString(left, y, _fit(name, 'Helvetica-Bold', 10, width - (tag_width + 6 if tag else 0)))
    c.setFillColor(MUTED)
    c.setFont('Helvetica', 6)
    c.drawString(left, y - 11, plain(tr('Voucher code')).upper())
    size = 17
    while size > 9 and stringWidth(v.code, 'Courier-Bold', size) > width:
        size -= 1
    c.setFillColor(INK)
    c.setFont('Courier-Bold', size)
    c.drawString(left, y - 27, v.code)
    lines = [tr('Valid {time} from first login', time=v.validity_label) + (f' - {v.plan.name}' if v.plan else '')]
    if hotspot.get('ssid'):
        lines.append(f"Wi-Fi: {hotspot['ssid']}")
    lines.append(tr('Use the code as both username and password.'))
    if hotspot.get('support'):
        lines.append(f"{tr('Help:')} {hotspot['support']}")
    if v.is_free:
        lines.append(tr('Enjoyed it? Buy a package on the Wi-Fi login page.'))
    c.setFillColor(MUTED)
    c.setFont('Helvetica', 6.8)
    for n, line in enumerate(lines[:5]):
        c.drawString(left, y - 38 - n * 8.2, _fit(plain(line), 'Helvetica', 6.8, width))
