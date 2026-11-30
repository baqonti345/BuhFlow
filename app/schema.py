"""Виды документов, статусы и единый формат данных документа."""

# Вид документа определяет, что создаётся в 1С
KINDS = {
    "invoice_in": "Счёт на оплату от поставщика",
    "sf_in": "Счёт-фактура от поставщика",
    "sf_out": "Наш счёт-фактура (реализация)",
    "invoice_out": "Счёт на оплату клиенту",
    "avr_in": "Акт выполненных работ от поставщика",
    "avr_out": "Наш акт выполненных работ",
    "waybill_in": "Накладная от поставщика (товары)",
    "waybill_out": "Наша накладная (товары)",
    "unknown": "Не определён",
}

# Документы от поставщиков (контрагент — продавец) и наши (контрагент — покупатель)
INCOMING = ("invoice_in", "sf_in", "avr_in", "waybill_in")
OUTGOING = ("invoice_out", "sf_out", "avr_out", "waybill_out")
# Документы с датой оборота и номером ЭСФ / со сроком оплаты
WITH_TURNOVER = ("sf_in", "sf_out")
WITH_DUE = ("invoice_in", "invoice_out")

STATUSES = {
    "new": "Новый",
    "processing": "Распознаётся",
    "clarify": "Ждёт уточнения",
    "review": "На проверке",
    "approved": "Одобрен",
    "sent": "Создан в 1С",
    "posted": "Проведён в 1С",
    "error": "Ошибка",
    "rejected": "Отклонён",
}

# Обязательные поля по видам (пути в данных документа)
REQUIRED = {
    "invoice_in": ["number", "date", "seller.name", "seller.bin", "seller.iik", "seller.bik", "total"],
    "sf_in": ["number", "date", "seller.name", "seller.bin", "buyer.bin", "lines", "total"],
    "sf_out": ["number", "date", "buyer.name", "buyer.bin", "lines", "total"],
    "invoice_out": ["buyer.name", "buyer.bin", "lines", "total"],
    "avr_in": ["number", "date", "seller.name", "seller.bin", "lines", "total"],
    "avr_out": ["number", "date", "buyer.name", "buyer.bin", "lines", "total"],
    "waybill_in": ["number", "date", "seller.name", "seller.bin", "lines", "total"],
    "waybill_out": ["number", "date", "buyer.name", "buyer.bin", "lines", "total"],
}

FIELD_NAMES = {
    "number": "номер документа", "date": "дата документа", "total": "итоговая сумма",
    "lines": "позиции (товары/услуги)", "contract": "договор",
    "seller.name": "наименование поставщика", "seller.bin": "БИН/ИИН поставщика",
    "seller.iik": "ИИК (номер счёта) поставщика", "seller.bik": "БИК банка поставщика",
    "seller.kbe": "КБе поставщика", "buyer.name": "наименование покупателя",
    "buyer.bin": "БИН/ИИН покупателя", "knp": "КНП", "purpose": "назначение платежа",
}


def empty_party() -> dict:
    return {"name": "", "bin": "", "iik": "", "bik": "", "bank": "", "kbe": "", "address": ""}


def empty_data() -> dict:
    return {
        "doc_type": "",          # invoice / sf / request — что за бумага
        "number": "",
        "date": "",              # ГГГГ-ММ-ДД
        "turnover_date": "",     # дата совершения оборота (для счёт-фактуры)
        "due_date": "",
        "esf_number": "",        # регистрационный номер ЭСФ, если есть
        "seller": empty_party(),
        "buyer": empty_party(),
        "contract": "",
        "currency": "KZT",
        "vat_rate": None,        # 16 / 12 / 10 / 5 / 0 / None (без НДС)
        "prices_include_vat": True,
        "lines": [],             # [{name, qty, unit, price, amount, vat_amount}]
        "total": 0,              # итого к оплате (с НДС)
        "vat_amount": 0,
        "knp": "",
        "purpose": "",
        "notes": "",
    }


def empty_line() -> dict:
    return {"name": "", "qty": 1, "unit": "шт", "price": 0, "amount": 0, "vat_amount": 0}


def get_path(data: dict, path: str):
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if idx < len(cur) else None
        else:
            return None
    return cur


def _num(v):
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(" ", "").replace(" ", "").replace(",", ".")
    s = "".join(c for c in s if c.isdigit() or c in ".-")
    if s.count(".") > 1:  # 1.234.567,89 → 1234567.89
        head, _, tail = s.rpartition(".")
        s = head.replace(".", "") + "." + tail
    try:
        return float(s)
    except ValueError:
        return 0.0


def _date(v) -> str:
    """Приводит 05.03.2026 / 5/3/2026 / 2026-03-05 к 2026-03-05."""
    import re
    s = str(v or "").strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}"
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", s)
    if m:
        y = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        return f"{y}-{int(m[2]):02d}-{int(m[1]):02d}"
    return s


def normalize(raw: dict | None) -> dict:
    """Приводит ответ ИИ или ручной ввод к единому формату."""
    from . import kz

    data = empty_data()
    raw = raw or {}
    for k in data:
        if k in raw and raw[k] is not None and k not in ("seller", "buyer", "lines"):
            data[k] = raw[k]
    for side in ("seller", "buyer"):
        p = empty_party()
        for k in p:
            val = (raw.get(side) or {}).get(k)
            p[k] = str(val).strip() if val not in (None,) else ""
        p["bin"] = kz.digits(p["bin"])[:12]
        p["iik"] = kz.normalize_iik(p["iik"])
        p["bik"] = p["bik"].replace(" ", "").upper()
        data[side] = p
    lines = []
    for ln in raw.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        item = empty_line()
        item["name"] = str(ln.get("name") or "").strip()
        item["unit"] = str(ln.get("unit") or "шт").strip() or "шт"
        item["qty"] = _num(ln.get("qty")) or (1 if item["name"] else 0)
        item["price"] = _num(ln.get("price"))
        item["amount"] = _num(ln.get("amount")) or round(item["qty"] * item["price"], 2)
        if not item["price"] and item["qty"]:
            item["price"] = round(item["amount"] / item["qty"], 2)
        item["vat_amount"] = _num(ln.get("vat_amount"))
        if item["name"] or item["amount"]:
            lines.append(item)
    data["lines"] = lines
    data["total"] = _num(raw.get("total")) or round(sum(l["amount"] for l in lines), 2)
    data["vat_amount"] = _num(raw.get("vat_amount"))
    vr = raw.get("vat_rate")
    data["vat_rate"] = None if vr in (None, "", "без НДС") else _num(vr)
    for k in ("date", "turnover_date", "due_date"):
        data[k] = _date(data[k])
    for k in ("number", "contract", "knp", "purpose", "notes", "esf_number", "doc_type"):
        data[k] = str(data[k] or "").strip()
    data["currency"] = (str(data["currency"] or "KZT").strip().upper()
                        .replace("ТГ", "KZT").replace("ТЕНГЕ", "KZT").replace("₸", "KZT")) or "KZT"
    data["prices_include_vat"] = bool(raw.get("prices_include_vat", True))
    # Цены с НДС или без — проверяем арифметикой, ИИ здесь часто ошибается
    lines_sum = round(sum(l["amount"] for l in lines), 2)
    if lines and data["vat_amount"] and data["total"]:
        if abs(lines_sum - data["total"]) <= 0.05:
            data["prices_include_vat"] = True
        elif abs(lines_sum + data["vat_amount"] - data["total"]) <= 0.05:
            data["prices_include_vat"] = False
    # НДС по строкам, если ИИ его не указал
    rate = data["vat_rate"]
    if rate and data["vat_amount"] and not any(l["vat_amount"] for l in lines):
        for l in lines:
            l["vat_amount"] = round(l["amount"] * rate / (100 + rate) if data["prices_include_vat"]
                                    else l["amount"] * rate / 100, 2)
        diff = round(data["vat_amount"] - sum(l["vat_amount"] for l in lines), 2)
        if abs(diff) <= 0.05:  # копейки округления — на последнюю строку
            lines[-1]["vat_amount"] = round(lines[-1]["vat_amount"] + diff, 2)
    return data
