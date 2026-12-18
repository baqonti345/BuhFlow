"""Модуль договоров: шаблоны Word, сборка договора, выгрузка в Word/PDF, чтение присланного Word."""
import copy
import re
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

from . import kz

PH = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
W_T, W_DEL_T, W_TAB, W_BR = qn("w:t"), qn("w:delText"), qn("w:tab"), qn("w:br")
W_INS, W_DEL, W_P, W_TBL = qn("w:ins"), qn("w:del"), qn("w:p"), qn("w:tbl")
ID_PREFIX = "buhflow-contract:"

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]

# Поля шаблона: метка → описание (показывается в справочнике и в подсказке)
PARTY_KEYS = {"наименование": "name", "бин": "bin", "адрес": "address", "банк": "bank", "бик": "bik",
              "иик": "iik", "подписант": "signer", "основание": "basis", "телефон": "phone", "email": "email"}
KNOWN = {
    "договор.номер": "Номер договора", "договор.дата": "Дата договора (12 января 2027 г.)",
    "договор.город": "Город заключения", "договор.предмет": "Предмет договора",
    "договор.срок": "Срок действия (дата)", "договор.сумма": "Сумма договора",
    "договор.сумма_прописью": "Сумма прописью", "договор.ндс": "Сумма НДС",
    "услуги.таблица": "Таблица услуг (отдельным абзацем)", "услуги.список": "Услуги списком",
    **{f"поставщик.{k}": f"Поставщик: {k}" for k in PARTY_KEYS},
    **{f"покупатель.{k}": f"Покупатель: {k}" for k in PARTY_KEYS},
}


def date_long(iso: str) -> str:
    try:
        y, m, d = iso[:10].split("-")
        return f"{int(d)} {MONTHS[int(m) - 1]} {y} г."
    except Exception:
        return iso or ""


def money(x) -> str:
    return f"{float(x or 0):,.2f}".replace(",", " ").replace(".", ",")


# ---------- шаблон ----------

def _paragraphs_everywhere(doc):
    for p in doc.paragraphs:
        yield p
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                yield from cell.paragraphs
    for s in doc.sections:
        for part in (s.header, s.footer):
            yield from part.paragraphs


def scan_template(content: bytes) -> dict:
    """Метки {{...}} шаблона: известные и неизвестные."""
    try:
        doc = Document(BytesIO(content))
    except Exception:
        raise ValueError("Файл не похож на документ Word (.docx)")
    found = []
    for p in _paragraphs_everywhere(doc):
        for m in PH.finditer(p.text):
            key = m.group(1).strip().lower()
            if key not in found:
                found.append(key)
    unknown = [k for k in found if k not in KNOWN and not k.startswith("пункт.")]
    return {"placeholders": found, "unknown": unknown, "clauses": [k[6:] for k in found if k.startswith("пункт.")]}


def _party(prefix: str, p: dict) -> dict:
    return {f"{prefix}.{ru}": (p.get(en) or "") for ru, en in PARTY_KEYS.items()}


def build_values(contract: dict, company: dict, party: dict) -> dict:
    f = contract.get("fields") or {}
    items = contract.get("items") or []
    total = sum(float(i.get("amount") or 0) for i in items)
    vat = sum(float(i.get("vat_amount") or 0) for i in items)
    lines = [f"{n}. {i['name']} — {kz_qty(i.get('qty'))} {i.get('unit') or ''} × {money(i.get('price'))} = {money(i.get('amount'))} тенге"
             for n, i in enumerate(items, 1)]
    values = {
        "договор.номер": contract.get("number") or "", "договор.дата": date_long(contract.get("date") or ""),
        "договор.город": f.get("city") or company.get("city") or "", "договор.предмет": f.get("subject") or "",
        "договор.срок": date_long(f.get("valid_until") or ""), "договор.сумма": money(total),
        "договор.сумма_прописью": kz.amount_in_words(total), "договор.ндс": money(vat),
        "услуги.список": "\n".join(lines),
        **_party("поставщик", company), **_party("покупатель", party),
    }
    for k, v in (f.get("custom") or {}).items():
        values[k.lower()] = v
    return values


def kz_qty(x) -> str:
    x = float(x or 0)
    return str(int(x)) if x.is_integer() else f"{x:g}".replace(".", ",")


def _set_text(p_el, text: str) -> None:
    """Меняет текст абзаца, сохраняя оформление первого фрагмента."""
    runs = p_el.findall(qn("w:r"))
    for h in p_el.findall(qn("w:hyperlink")) + p_el.findall(W_INS) + p_el.findall(W_DEL):
        p_el.remove(h)
    if runs:
        first = runs[0]
        for r in runs[1:]:
            p_el.remove(r)
        for child in list(first):
            if child.tag != qn("w:rPr"):
                first.remove(child)
    else:
        from docx.oxml import OxmlElement
        first = OxmlElement("w:r")
        p_el.append(first)
    parts = text.split("\n")
    from docx.oxml import OxmlElement
    for i, part in enumerate(parts):
        if i:
            first.append(OxmlElement("w:br"))
        t = OxmlElement("w:t")
        t.set(qn("xml:space"), "preserve")
        t.text = part
        first.append(t)


def _el_text(el, accepted: bool = True) -> str:
    """Текст абзаца. accepted=True — с принятыми исправлениями, False — исходный текст до исправлений."""
    out = []
    for node in el.iter():
        if node.tag in (W_T, W_DEL_T):
            inside_ins = any(a.tag == W_INS for a in node.iterancestors())
            if node.tag == W_DEL_T:
                if not accepted:
                    out.append(node.text or "")
            elif accepted or not inside_ins:
                out.append(node.text or "")
        elif node.tag == W_TAB:
            out.append("\t")
        elif node.tag == W_BR:
            out.append("\n")
    return "".join(out)


def _replace_in_paragraph(p_el, values: dict) -> None:
    text = _el_text(p_el)
    if "{{" not in text:
        return
    new = PH.sub(lambda m: str(values.get(m.group(1).strip().lower(), m.group(0))), text)
    new = new.replace(" г..", " г.")  # «до {{договор.срок}}.» → не «г..»
    if new != text:
        _set_text(p_el, new)


def _services_table(doc, items: list[dict]):
    rows = [["№", "Наименование", "Кол-во", "Ед.", "Цена, тенге", "Сумма, тенге"]]
    for n, i in enumerate(items, 1):
        rows.append([str(n), i.get("name", ""), kz_qty(i.get("qty")), i.get("unit") or "",
                     money(i.get("price")), money(i.get("amount"))])
    total = sum(float(i.get("amount") or 0) for i in items)
    rows.append(["", "Итого", "", "", "", money(total)])
    table = doc.add_table(rows=len(rows), cols=6)
    try:
        table.style = "Table Grid"
    except Exception:
        pass
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            cell = table.cell(r, c)
            cell.text = val
            if r == 0 or r == len(rows) - 1:
                for run in cell.paragraphs[0].runs:
                    run.bold = True
    return table._tbl


def render(template_path: str, contract: dict, company: dict, party: dict, clause_texts: dict) -> tuple[bytes, dict]:
    """Заполняет шаблон. Возвращает .docx и сведения: какие абзацы — пункты из библиотеки."""
    doc = Document(template_path)
    values = build_values(contract, company, party)
    body = doc.element.body
    clause_at = {}
    for idx, el in enumerate(list(body.iterchildren())):
        if el.tag == W_P:
            text = _el_text(el).strip()
            m = PH.fullmatch(text)
            key = m.group(1).strip().lower() if m else ""
            if key == "услуги.таблица":
                tbl = _services_table(doc, contract.get("items") or [])
                el.addprevious(tbl)
                body.remove(el)
                continue
            if key.startswith("пункт."):
                code = key[6:]
                _set_text(el, clause_texts.get(code, f"[пункт «{code}» не найден в библиотеке]"))
                clause_at[idx] = code
                continue
            _replace_in_paragraph(el, values)
        elif el.tag == W_TBL:
            for p in el.iter(W_P):
                _replace_in_paragraph(p, values)
    for s in doc.sections:
        for part in (s.header, s.footer):
            for p in part.paragraphs:
                _replace_in_paragraph(p._p, values)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue(), {"clause_at": clause_at}


# ---------- блоки (абзацы и таблицы) ----------

def _table_rows(tbl_el, accepted: bool = True) -> list[list[str]]:
    rows = []
    for tr in tbl_el.iter(qn("w:tr")):
        row = []
        for tc in tr.findall(qn("w:tc")):
            row.append("\n".join(_el_text(p, accepted) for p in tc.findall(W_P)).strip())
        rows.append(row)
    return rows


def rows_text(rows: list[list[str]]) -> str:
    return "\n".join(" | ".join(c.replace("\n", " ") for c in r) for r in rows)


def text_rows(text: str) -> list[list[str]]:
    return [[c.strip() for c in line.split("|")] for line in text.split("\n") if line.strip()]


def _is_heading(p_el, text: str) -> bool:
    style = p_el.find(qn("w:pPr") + "/" + qn("w:pStyle"))
    name = (style.get(qn("w:val")) if style is not None else "") or ""
    if re.match(r"(?i)(heading|title|заголовок)", name):
        return True
    runs = [r for r in p_el.findall(qn("w:r")) if (r.findtext(qn("w:t")) or "").strip()]
    bold = runs and all(r.find(qn("w:rPr") + "/" + qn("w:b")) is not None for r in runs)
    return bool(bold and len(text) < 120)


def blocks_from_docx(content: bytes, clause_at: dict | None = None) -> list[dict]:
    """Абзацы и таблицы документа — то, что видят и правят в портале и что сравнивается."""
    doc = Document(BytesIO(content))
    clause_at = {int(k): v for k, v in (clause_at or {}).items()}
    out = []
    for idx, el in enumerate(doc.element.body.iterchildren()):
        if el.tag == W_P:
            text = _el_text(el).strip()
            if not text:
                continue
            out.append({"id": f"b{idx}", "src": idx, "kind": "h" if _is_heading(el, text) else "p",
                        "text": text, "clause": clause_at.get(idx)})
        elif el.tag == W_TBL:
            rows = _table_rows(el)
            out.append({"id": f"b{idx}", "src": idx, "kind": "table", "rows": rows, "text": rows_text(rows)})
    return out


def read_upload(content: bytes) -> dict:
    """Присланный Word: ID версии, абзацы (с принятыми исправлениями) и авторы исправлений."""
    try:
        doc = Document(BytesIO(content))
    except Exception:
        raise ValueError("Не удалось открыть файл. Нужен документ Word (.docx)")
    ident = doc.core_properties.identifier or ""
    contract_id = version = None
    m = re.match(re.escape(ID_PREFIX) + r"(\d+):v(\d+)", ident)
    if m:
        contract_id, version = int(m.group(1)), int(m.group(2))
    items, tracked = [], False
    for el in doc.element.body.iterchildren():
        authors = sorted({a.get(qn("w:author")) or "" for a in el.iter() if a.tag in (W_INS, W_DEL)} - {""})
        if any(a.tag in (W_INS, W_DEL) for a in el.iter()):
            tracked = True
        if el.tag == W_P:
            text = _el_text(el).strip()
            if text:
                items.append({"kind": "p", "text": text, "authors": authors})
        elif el.tag == W_TBL:
            rows = _table_rows(el)
            items.append({"kind": "table", "text": rows_text(rows), "rows": rows, "authors": authors})
    return {"contract_id": contract_id, "version": version, "items": items, "tracked": tracked}


# ---------- выгрузка ----------

def export_docx(base: bytes, blocks: list[dict], tracked_src: list[int], identifier: str) -> bytes:
    """Собирает Word из исходной сборки договора и текущих абзацев, сохраняя оформление шаблона."""
    from docx.oxml import OxmlElement
    doc = Document(BytesIO(base))
    body = doc.element.body
    children = list(body.iterchildren())
    present = {b["src"] for b in blocks if b.get("src") is not None}
    for src in tracked_src:
        if src not in present and src < len(children):
            body.remove(children[src])
    last = None
    for b in blocks:
        src = b.get("src")
        if src is not None and src < len(children):
            el = children[src]
            if el.tag == W_P and _el_text(el).strip() != b["text"]:
                _set_text(el, b["text"])
            elif el.tag == W_TBL and _table_rows(el) != b.get("rows"):
                _set_table(el, b.get("rows") or text_rows(b["text"]))
            last = el
            continue
        if b["kind"] == "table":
            tbl = _new_table(doc, b.get("rows") or text_rows(b["text"]))
            new = tbl
        else:
            new = OxmlElement("w:p")
            if last is not None and last.tag == W_P and last.find(qn("w:pPr")) is not None:
                new.append(copy.deepcopy(last.find(qn("w:pPr"))))
            _set_text(new, b["text"])
        if last is None:
            first = next(iter(body.iterchildren()), None)
            first.addprevious(new) if first is not None else body.append(new)
        else:
            last.addnext(new)
        last = new
    doc.core_properties.identifier = identifier
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _new_table(doc, rows):
    cols = max(len(r) for r in rows) if rows else 1
    t = doc.add_table(rows=len(rows), cols=cols)
    try:
        t.style = "Table Grid"
    except Exception:
        pass
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            t.cell(r, c).text = val
    el = t._tbl
    el.getparent().remove(el)
    return el


def _set_table(tbl_el, rows: list[list[str]]) -> None:
    trs = tbl_el.findall(qn("w:tr"))
    while len(trs) < len(rows) and trs:
        new = copy.deepcopy(trs[-1])
        trs[-1].addnext(new)
        trs.append(new)
    for tr in trs[len(rows):]:
        tbl_el.remove(tr)
    for tr, row in zip(trs, rows):
        for tc, val in zip(tr.findall(qn("w:tc")), row):
            ps = tc.findall(W_P)
            for p in ps[1:]:
                tc.remove(p)
            _set_text(ps[0], val)


def pdf(blocks: list[dict], title: str, footer: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib import colors
    from xml.sax.saxutils import escape

    from .invoice_pdf import _register
    _register()
    body = ParagraphStyle("b", fontName="DV", fontSize=10, leading=13.5, spaceAfter=4)
    head = ParagraphStyle("h", fontName="DVB", fontSize=11, leading=14, spaceBefore=6, spaceAfter=4)
    cell = ParagraphStyle("c", fontName="DV", fontSize=8.5, leading=10.5)
    story = []
    for b in blocks:
        if b["kind"] == "table":
            rows = b.get("rows") or text_rows(b["text"])
            cols = max(len(r) for r in rows) if rows else 1
            data = [[Paragraph(escape(c).replace("\n", "<br/>"), cell) for c in r + [""] * (cols - len(r))] for r in rows]
            t = Table(data, repeatRows=1)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story += [t, Spacer(1, 4)]
        else:
            story.append(Paragraph(escape(b["text"]).replace("\n", "<br/>"), head if b["kind"] == "h" else body))
    buf = BytesIO()

    def on_page(canvas, d):
        canvas.setFont("DV", 7.5)
        canvas.drawString(18 * mm, 10 * mm, footer)
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"стр. {d.page}")

    SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                      bottomMargin=18 * mm, title=title).build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()


def demo_template() -> bytes:
    """Образец шаблона договора оказания услуг (для первого запуска и тестов)."""
    doc = Document()
    doc.styles["Normal"].font.name = "Times New Roman"
    doc.styles["Normal"].font.size = Pt(11)

    def h(text):
        p = doc.add_paragraph()
        p.add_run(text).bold = True

    h("ДОГОВОР ОКАЗАНИЯ УСЛУГ № {{договор.номер}}")
    doc.add_paragraph("{{договор.город}}, {{договор.дата}}")
    doc.add_paragraph("{{поставщик.наименование}} (БИН {{поставщик.бин}}), именуемое в дальнейшем «Исполнитель», "
                      "в лице {{поставщик.подписант}}, действующего на основании {{поставщик.основание}}, с одной стороны, и "
                      "{{покупатель.наименование}} (БИН {{покупатель.бин}}), именуемое в дальнейшем «Заказчик», в лице "
                      "{{покупатель.подписант}}, действующего на основании {{покупатель.основание}}, с другой стороны, "
                      "заключили настоящий договор о нижеследующем.")
    h("1. Предмет договора")
    doc.add_paragraph("1.1. Исполнитель обязуется оказать Заказчику услуги: {{договор.предмет}}, а Заказчик обязуется принять и оплатить их.")
    doc.add_paragraph("1.2. Перечень и стоимость услуг:")
    doc.add_paragraph("{{услуги.таблица}}")
    h("2. Стоимость и порядок оплаты")
    doc.add_paragraph("2.1. Общая стоимость услуг составляет {{договор.сумма}} ({{договор.сумма_прописью}}), в том числе НДС {{договор.ндс}} тенге.")
    doc.add_paragraph("{{пункт.оплата}}")
    h("3. Ответственность сторон")
    doc.add_paragraph("{{пункт.ответственность}}")
    h("4. Срок действия и расторжение")
    doc.add_paragraph("4.1. Договор вступает в силу с даты подписания и действует до {{договор.срок}}.")
    doc.add_paragraph("{{пункт.расторжение}}")
    h("5. Разрешение споров")
    doc.add_paragraph("5.1. Споры разрешаются путём переговоров, а при недостижении согласия — в суде по месту нахождения Исполнителя в соответствии с законодательством Республики Казахстан.")
    h("6. Реквизиты и подписи сторон")
    t = doc.add_table(rows=2, cols=2)
    t.style = "Table Grid"
    t.cell(0, 0).text = "Исполнитель"
    t.cell(0, 1).text = "Заказчик"
    t.cell(1, 0).text = ("{{поставщик.наименование}}\nБИН {{поставщик.бин}}\n{{поставщик.адрес}}\n"
                         "ИИК {{поставщик.иик}}, БИК {{поставщик.бик}}\n{{поставщик.банк}}\n\n_____________ {{поставщик.подписант}}")
    t.cell(1, 1).text = ("{{покупатель.наименование}}\nБИН {{покупатель.бин}}\n{{покупатель.адрес}}\n"
                         "ИИК {{покупатель.иик}}, БИК {{покупатель.бик}}\n{{покупатель.банк}}\n\n_____________ {{покупатель.подписант}}")
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


DEMO_CLAUSES = [
    {"code": "оплата", "title": "Порядок оплаты", "category": "оплата", "variants": [
        {"name": "Постоплата 10 дней", "text": "2.2. Заказчик оплачивает услуги в течение 10 (десяти) банковских дней с даты подписания акта выполненных работ на основании счёта Исполнителя."},
        {"name": "Предоплата 100%", "text": "2.2. Заказчик производит 100% предоплату в течение 5 (пяти) банковских дней с даты выставления счёта Исполнителем."},
        {"name": "Аванс 50%", "text": "2.2. Заказчик оплачивает аванс в размере 50% стоимости услуг в течение 5 (пяти) банковских дней с даты выставления счёта, оставшиеся 50% — в течение 10 (десяти) банковских дней с даты подписания акта выполненных работ."}]},
    {"code": "ответственность", "title": "Ответственность сторон", "category": "ответственность", "variants": [
        {"name": "Стандарт 0,1%", "text": "3.1. За просрочку исполнения обязательств виновная сторона уплачивает пеню в размере 0,1% от суммы просроченного обязательства за каждый день просрочки, но не более 10% от стоимости услуг."},
        {"name": "Мягкий 0,05%", "text": "3.1. За просрочку исполнения обязательств виновная сторона уплачивает пеню в размере 0,05% от суммы просроченного обязательства за каждый день просрочки, но не более 5% от стоимости услуг."}]},
    {"code": "расторжение", "title": "Расторжение договора", "category": "расторжение", "variants": [
        {"name": "Уведомление за 30 дней", "text": "4.2. Каждая из сторон вправе расторгнуть договор в одностороннем порядке, письменно уведомив другую сторону не менее чем за 30 (тридцать) календарных дней, при условии оплаты фактически оказанных услуг."},
        {"name": "Только по соглашению", "text": "4.2. Договор может быть расторгнут по соглашению сторон либо в случаях, предусмотренных законодательством Республики Казахстан."}]},
]


def save_file(folder: Path, name: str, content: bytes) -> Path:
    from datetime import datetime
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.\-]+", "_", name)[-80:] or "file.docx"
    path = folder / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{safe}"
    path.write_bytes(content)
    return path
