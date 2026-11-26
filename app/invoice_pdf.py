"""PDF «Счёт на оплату» по типовой казахстанской форме."""
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import config, kz

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
_fonts = False


def _register():
    global _fonts
    if not _fonts:
        pdfmetrics.registerFont(TTFont("DV", str(config.FONTS_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DVB", str(config.FONTS_DIR / "DejaVuSans-Bold.ttf")))
        _fonts = True


def date_long(iso: str) -> str:
    try:
        y, m, d = iso.split("-")
        return f"{int(d)} {MONTHS[int(m) - 1]} {y} г."
    except Exception:
        return iso


def money(x) -> str:
    return f"{float(x or 0):,.2f}".replace(",", " ").replace(".", ",")


def qty(x) -> str:
    x = float(x or 0)
    return str(int(x)) if x.is_integer() else f"{x:g}".replace(".", ",")


def _esc(obj):
    """Экранирует текст для разметки reportlab (например «ТОО A&B»)."""
    from xml.sax.saxutils import escape
    if isinstance(obj, str):
        return escape(obj)
    if isinstance(obj, dict):
        return {k: _esc(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_esc(v) for v in obj]
    return obj


def build(data: dict, company: dict) -> bytes:
    _register()
    data, company = _esc(data), _esc(company)
    st = lambda size=9, bold=False, align=0: ParagraphStyle(  # noqa: E731
        "s", fontName="DVB" if bold else "DV", fontSize=size, leading=size * 1.25, alignment=align)
    P = lambda t, **k: Paragraph(str(t or ""), st(**k))  # noqa: E731

    s, b = data["seller"], data["buyer"]
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm,
                            title=f"Счёт на оплату № {data.get('number', '')}")
    el = []
    el.append(P("Внимание! Оплата данного счёта означает согласие с условиями поставки товара. "
                "Уведомление об оплате обязательно, в противном случае не гарантируется наличие товара на складе. "
                "Товар отпускается по факту прихода денег на р/с Поставщика.", size=7, align=TA_CENTER))
    el.append(Spacer(1, 4 * mm))
    el.append(P("Образец платёжного поручения", size=9, bold=True))
    bank = Table([
        [P("<b>Бенефициар:</b><br/>" + s.get("name", ""), size=8), P("<b>ИИК</b>", size=8, align=TA_CENTER),
         P("<b>Кбе</b>", size=8, align=TA_CENTER)],
        [P("БИН: " + s.get("bin", ""), size=8), P("<b>" + s.get("iik", "") + "</b>", size=9, align=TA_CENTER),
         P("<b>" + s.get("kbe", "") + "</b>", size=9, align=TA_CENTER)],
        [P("<b>Банк бенефициара:</b><br/>" + s.get("bank", ""), size=8), P("<b>БИК</b>", size=8, align=TA_CENTER),
         P("<b>Код назначения платежа</b>", size=8, align=TA_CENTER)],
        ["", P("<b>" + s.get("bik", "") + "</b>", size=9, align=TA_CENTER),
         P("<b>" + data.get("knp", "") + "</b>", size=9, align=TA_CENTER)],
    ], colWidths=[95 * mm, 55 * mm, 33 * mm])
    bank.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.6, colors.black),
                              ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("SPAN", (0, 2), (0, 3))]))
    el += [bank, Spacer(1, 5 * mm)]
    el.append(P(f"Счёт на оплату № {data.get('number', '')} от {date_long(data.get('date', ''))}", size=13, bold=True))
    el.append(Spacer(1, 1 * mm))
    el.append(Table([[""]], colWidths=[183 * mm], style=[("LINEABOVE", (0, 0), (-1, 0), 1.5, colors.black)]))

    def party(title, p):
        parts = [f"БИН / ИИН {p.get('bin', '')}", p.get("name", ""), p.get("address", "")]
        return [P(title, size=9), P("<b>" + ", ".join(x for x in parts if x) + "</b>", size=9)]

    info = [party("Поставщик:", s), party("Покупатель:", b)]
    if data.get("contract"):
        info.append([P("Договор:", size=9), P("<b>" + data["contract"] + "</b>", size=9)])
    el.append(Table(info, colWidths=[28 * mm, 155 * mm],
                    style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    el.append(Spacer(1, 3 * mm))

    rows = [[P("<b>№</b>", size=8, align=TA_CENTER), P("<b>Наименование</b>", size=8, align=TA_CENTER),
             P("<b>Кол-во</b>", size=8, align=TA_CENTER), P("<b>Ед.</b>", size=8, align=TA_CENTER),
             P("<b>Цена</b>", size=8, align=TA_CENTER), P("<b>Сумма</b>", size=8, align=TA_CENTER)]]
    for i, ln in enumerate(data.get("lines") or [], 1):
        rows.append([P(i, size=8, align=TA_CENTER), P(ln.get("name"), size=8), P(qty(ln.get("qty")), size=8, align=TA_RIGHT),
                     P(ln.get("unit"), size=8, align=TA_CENTER), P(money(ln.get("price")), size=8, align=TA_RIGHT),
                     P(money(ln.get("amount")), size=8, align=TA_RIGHT)])
    t = Table(rows, colWidths=[9 * mm, 92 * mm, 18 * mm, 14 * mm, 24 * mm, 26 * mm], repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee")),
                           ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    el.append(t)

    total = float(data.get("total") or 0)
    vat = float(data.get("vat_amount") or 0)
    rate = data.get("vat_rate")
    sums = [["", P("<b>Итого:</b>", size=9, align=TA_RIGHT), P("<b>" + money(total) + "</b>", size=9, align=TA_RIGHT)]]
    sums.append(["", P(f"<b>В том числе НДС {rate:g}%:</b>" if rate else "<b>Без НДС</b>", size=9, align=TA_RIGHT),
                 P("<b>" + (money(vat) if rate else "—") + "</b>", size=9, align=TA_RIGHT)])
    el.append(Table(sums, colWidths=[107 * mm, 50 * mm, 26 * mm]))
    el.append(Spacer(1, 3 * mm))
    cur = data.get("currency") or "KZT"
    el.append(P(f"Всего наименований {len(data.get('lines') or [])}, на сумму {money(total)} {cur}", size=9))
    el.append(P("Всего к оплате: <b>" + kz.amount_in_words(total, cur) + "</b>", size=9))
    if data.get("due_date"):
        el.append(P(f"Счёт действителен до {date_long(data['due_date'])}", size=8))
    el.append(Spacer(1, 2 * mm))
    el.append(Table([[""]], colWidths=[183 * mm], style=[("LINEABOVE", (0, 0), (-1, 0), 1.5, colors.black)]))
    el.append(Spacer(1, 8 * mm))
    signer = company.get("director") or ""
    el.append(Table([[P("Исполнитель", size=9, bold=True), P("_______________________", size=9),
                      P(f"/{signer}/" if signer else "", size=9)]],
                    colWidths=[30 * mm, 60 * mm, 90 * mm]))
    doc.build(el)
    return buf.getvalue()
