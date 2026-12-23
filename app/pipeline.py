"""Обработка документа: файл → текст/картинки → ИИ → нормализация → вид → проверки → статус."""
from datetime import date, timedelta

from . import config, crosscheck, db, extract, fields, kz, learn, llm, registry, validate
from .schema import INCOMING, OUTGOING, normalize


IDENTITY = ("name", "bin", "address")


def fix_sides(data: dict) -> dict:
    """ИИ иногда путает стороны: ставит нашу компанию продавцом, а реквизиты банка — поставщика.

    Банковские реквизиты в документе всегда принадлежат продавцу (бенефициару). Если у «продавца»
    наш БИН, но чужой ИИК, а «покупатель» — не мы, — меняем местами название, БИН и адрес."""
    company = db.get_setting("company")
    our_bin, our_iik = kz.digits(company.get("bin")), kz.normalize_iik(company.get("iik") or "")
    s, b = data["seller"], data["buyer"]
    if not our_bin or s.get("bin") != our_bin or b.get("bin") in ("", our_bin):
        return data
    seller_iik = kz.normalize_iik(s.get("iik") or "")
    if seller_iik and our_iik and seller_iik != our_iik:
        for k in IDENTITY:
            s[k], b[k] = b.get(k, ""), s.get(k, "")
        data.setdefault("_notes", []).append("Стороны документа поменяны местами: ИИК принадлежит поставщику")
    return data


def detect_kind(data: dict) -> str:
    our = kz.digits(db.get_setting("company").get("bin"))
    t = data.get("doc_type")
    seller_is_us = bool(our) and data["seller"].get("bin") == our
    if t == "request":
        return "invoice_out"
    if t == "invoice":
        return "invoice_out" if seller_is_us else "invoice_in"
    if t in ("sf", "avr", "waybill"):
        return f"{t}_out" if seller_is_us else f"{t}_in"
    return "unknown"


def fill_our_side(kind: str, data: dict) -> dict:
    """Подставляет реквизиты нашей компании и правила по умолчанию."""
    company = db.get_setting("company")
    rules = db.get_setting("rules")
    ours = {k: company.get(k, "") for k in ("name", "bin", "iik", "bik", "bank", "kbe", "address")}
    side = "seller" if kind in OUTGOING else "buyer"
    for k, v in ours.items():
        if v and not data[side].get(k):
            data[side][k] = kz.digits(v) if k == "bin" else v
    if kind == "invoice_out":
        if not data.get("date"):
            data["date"] = date.today().isoformat()
        if not data.get("due_date"):
            data["due_date"] = (date.today() + timedelta(days=int(rules.get("invoice_due_days") or 5))).isoformat()
        if not data.get("knp"):
            data["knp"] = rules.get("knp_default") or ""
        if data.get("vat_rate") is None and company.get("vat_payer"):
            data["vat_rate"] = float(rules.get("default_vat") or 16)
        recalc(data)
    if kind == "invoice_in" and not data.get("knp"):
        data["knp"] = rules.get("knp_default") or ""
    return data


def recalc(data: dict) -> dict:
    """Пересчёт сумм по строкам (для документов, которые формируем мы)."""
    for ln in data["lines"]:
        ln["amount"] = round(float(ln.get("qty") or 0) * float(ln.get("price") or 0), 2)
    total = round(sum(l["amount"] for l in data["lines"]), 2)
    rate = data.get("vat_rate")
    if rate:
        if data.get("prices_include_vat", True):
            data["vat_amount"] = round(total * rate / (100 + rate), 2)
        else:
            data["vat_amount"] = round(total * rate / 100, 2)
            total = round(total + data["vat_amount"], 2)
    else:
        data["vat_amount"] = 0
    data["total"] = total
    return data


def fill_from_catalog(kind: str, data: dict) -> list[str]:
    """Дополняет пустые реквизиты контрагента из справочника 1С (по БИН). Заполненное не трогает."""
    side = "seller" if kind in INCOMING else "buyer" if kind in OUTGOING else None
    p = data.get(side) if side else None
    if not p or not p.get("bin"):
        return []
    known = db.catalog_party(kz.digits(p["bin"]))
    if not known:
        return []
    notes = []
    labels = {"name": "наименование", "iik": "ИИК", "bik": "БИК", "bank": "банк"}
    # счёт подставляем, только если он у контрагента в 1С один — иначе выбирает человек
    single = len(known.get("accounts", [])) == 1
    for k, label in labels.items():
        if p.get(k) or not known.get(k) or (k in ("iik", "bik", "bank") and not single):
            continue
        if k in ("bik", "bank") and str(p.get("iik") or "").replace(" ", "").upper() != known["iik"]:
            continue  # банк подставляем только к тому же счёту, что в 1С
        p[k] = known[k]
        notes.append(f"{label}: {known[k]}")
    return notes


def evaluate(doc_id: int, kind: str, data: dict, meta: dict | None = None, checked: dict | None = None) -> list[dict]:
    """Проверки и цвет светофора. meta и checked приходят из распознавания; при правке берутся сохранённые."""
    issues = validate.check(doc_id, kind, data)
    old = (db.get_document(doc_id) or {}).get("checks") or {}
    meta = old.get("meta") or {} if meta is None else meta
    # machine — ответ программы до правок: по нему learn.py видит, что исправил человек
    machine = old.get("machine") if checked is None else {"kind": kind, "data": data}
    checked = old.get("fields") or {} if checked is None else checked
    lt = crosscheck.light(kind, data, issues, checked, meta)
    db.update_document(doc_id, kind=kind, data=data, issues=issues, light=lt["color"],
                       checks={"reasons": lt["reasons"], "fields": checked, "meta": meta, "machine": machine})
    return issues


def ask_registry(kind: str, data: dict) -> dict:
    """Запрос в госреестр по контрагенту. Ответ сохраняется, проверки берут его из базы."""
    return registry.lookup(crosscheck.registry_party(kind, data)) if kind in INCOMING + OUTGOING else {"state": "off"}


def process(doc: dict) -> None:
    """Распознаёт документ и ставит в очередь на проверку (или уточнение)."""
    doc_id = doc["id"]
    try:
        text = doc.get("text") or ""
        src = {"text": text, "images": [], "digital": True, "conf": 100, "notes": [], "doc_type": "", "title_line": ""}
        if doc.get("file_path"):
            src = extract.read(doc["file_path"], doc.get("ocr") or None)
            text = src["text"]
            db.update_document(doc_id, text=text)
        if not text.strip() and not src["images"] and not doc.get("extra_text"):
            raise llm.AIError("В документе нет текста и изображений")
        # чему научили правки бухгалтера в документах этого контрагента
        hint = learn.hint([b["value"] for b in fields.bins(text)], db.get_setting("company").get("bin"))
        raw_data, raw = llm.recognize(text, src["images"], doc.get("extra_text") or "", src["doc_type"], hint)
        data = fix_sides(normalize(raw_data))
        # сверка с алгоритмом — только когда есть сам документ, а не письмо с просьбой
        checked = {}
        if doc.get("file_path") and data["doc_type"] not in ("request", "other"):
            checked, fixed = crosscheck.verify(detect_kind(data), data, text, src["images"], src["title_line"])
            for note in fixed:
                db.log(doc_id, "Исправлено сверкой", note)
        before = data["seller"]["bin"]
        data = fix_sides(data)          # БИН мог исправиться при сверке
        if data["seller"]["bin"] != before and "seller.bin" in checked:
            checked["seller.bin"], checked["buyer.bin"] = checked["buyer.bin"], checked["seller.bin"]
        for note in data.pop("_notes", []):
            db.log(doc_id, "Исправлено", note)
        # данные, которые человек уже поправил, не затираем
        prev = doc.get("data") or {}
        if prev.get("_edited"):
            data = merge(data, prev)
        kind = doc["kind"] if doc.get("kind") not in (None, "", "unknown") and prev.get("_kind_locked") else detect_kind(data)
        if kind in INCOMING + OUTGOING:
            data = fill_our_side(kind, data)
            for note in fill_from_catalog(kind, data):
                db.log(doc_id, "Дополнено из 1С", note)
        db.update_document(doc_id, ai_raw=raw[:20000], error="")
        reg = ask_registry(kind, data)
        if reg["state"] != "off":
            db.log(doc_id, "Госреестр", " · ".join(x for x in (reg.get("source"), reg.get("name"), reg.get("status"),
                                                               reg.get("error")) if x) or reg["state"])
        meta = {k: src[k] for k in ("digital", "conf", "notes")}
        if src["doc_type"] and data["doc_type"] and src["doc_type"] != data["doc_type"]:
            meta["notes"] = meta["notes"] + [f"Вид документа: алгоритм и {config.AI_NAME} разошлись, проверьте"]
        issues = evaluate(doc_id, kind, data, meta, checked)
        missing = validate.missing_fields(kind, data)
        db.log(doc_id, f"Распознан: {config.AI_NAME}", f"Вид: {kind}; замечаний: {len(issues)}")
        after_recognition(doc_id, kind, data, issues, missing)
    except llm.AIUnavailable as e:
        if doc.get("batch_id"):      # документ не виноват: вернётся в очередь, когда ИИ ответит
            db.update_document(doc_id, status="new")
            raise
        _failed(doc_id, e)
    except Exception as e:  # ошибка одного документа не должна останавливать очередь
        _failed(doc_id, e)


def _failed(doc_id: int, e: Exception) -> None:
    db.update_document(doc_id, status="error", error=str(e)[:1000], light="red")
    db.log(doc_id, "Ошибка распознавания", str(e))


def after_recognition(doc_id, kind, data, issues, missing) -> None:
    doc = db.get_document(doc_id)
    mail_cfg = db.get_setting("mail")
    already = sum(1 for e in db.events(doc_id) if e["action"] == "Отправлено уточнение")
    if (doc["source"] == "email" and missing and kind != "unknown" and mail_cfg.get("auto_clarify")
            and already < 2):  # не больше двух уточнений, дальше решает человек
        from . import mail
        try:
            mail.send_clarification(doc_id, missing)
            db.update_document(doc_id, status="clarify")
            return
        except Exception as e:
            db.log(doc_id, "Не удалось отправить уточнение", str(e))
    # счета клиентам формируем мы сами — их всегда смотрит человек
    if db.get_setting("rules").get("auto_green") and doc["light"] == "green" and kind != "invoice_out":
        db.update_document(doc_id, status="approved", approved_by="светофор")
        db.log(doc_id, "Одобрен светофором", "Зелёный: все главные поля подтверждены")
        return
    db.update_document(doc_id, status="review")


def merge(new: dict, old: dict) -> dict:
    """Новые данные дополняют старые: заполненные человеком поля остаются."""
    out = dict(old)
    for k, v in new.items():
        if k in ("seller", "buyer"):
            out[k] = {**v, **{kk: vv for kk, vv in (old.get(k) or {}).items() if vv}}
        elif k == "lines":
            out[k] = old.get("lines") or v
        elif old.get(k) in (None, "", 0, 0.0, []):
            out[k] = v
    return out
