"""Модуль договоров: импорт клиентов, сборка договора, правки, версии, сравнение, проверка рисков."""
import csv
import difflib
import io
import re
from pathlib import Path

from . import config, ct_docx, ct_store as st, db, kz

CT_DIR = config.DATA_DIR / "contracts"

# ---------- импорт клиентов из Битрикс24 (Excel / CSV) ----------

PARTY_FIELDS = {
    "bin": "БИН / ИИН", "name": "Наименование", "address": "Юридический адрес", "bank": "Банк",
    "bik": "БИК", "iik": "ИИК", "contact": "Контактное лицо", "phone": "Телефон", "email": "E-mail",
    "signer": "Подписант (ФИО, должность)", "basis": "Основание полномочий",
}
# Как поля обычно называются в выгрузке компаний Битрикс24 (и просто в таблицах)
GUESS = {
    "bin": ["бин", "иин", "бин/иин", "бин / иин", "реквизиты: бин", "uf_bin"],
    "name": ["название компании", "название", "наименование", "компания", "полное наименование", "title"],
    "address": ["юридический адрес", "адрес", "реквизиты: юридический адрес", "адрес регистрации"],
    "bank": ["банк", "наименование банка", "банковские реквизиты: банк"],
    "bik": ["бик", "bic", "банковские реквизиты: бик"],
    "iik": ["иик", "iban", "расчетный счет", "расчётный счёт", "р/с", "номер счета", "банковские реквизиты: иик"],
    "contact": ["контакт", "контактное лицо", "контакты", "ответственное лицо"],
    "phone": ["телефон", "рабочий телефон", "мобильный телефон", "phone"],
    "email": ["e-mail", "email", "рабочий e-mail", "почта", "электронная почта"],
    "signer": ["руководитель", "директор", "подписант", "фио руководителя"],
    "basis": ["основание", "действует на основании"],
}
_IMPORTS: dict[str, dict] = {}


def read_table(name: str, content: bytes) -> list[list[str]]:
    ext = Path(name).suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        rows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
    elif ext in (".csv", ".txt"):
        text = None
        for enc in ("utf-8-sig", "cp1251"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise db.UserError("Не удалось прочитать CSV: неизвестная кодировка")
        dialect = csv.Sniffer().sniff(text[:4000], delimiters=";,\t") if text.strip() else csv.excel
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), dialect)]
    else:
        raise db.UserError("Загрузите выгрузку в формате Excel (.xlsx) или CSV")
    rows = [r for r in rows if any(c for c in r)]
    if len(rows) < 2:
        raise db.UserError("В файле нет строк с клиентами")
    return rows


def guess_mapping(header: list[str]) -> dict:
    saved = db.get_setting("ct_import_mapping") or {}
    low = [h.strip().lower() for h in header]
    out = {}
    for field in PARTY_FIELDS:
        if saved.get(field) in header:
            out[field] = saved[field]
            continue
        for g in GUESS[field]:
            if g in low:
                out[field] = header[low.index(g)]
                break
    return out


def _check_party(p: dict) -> list[str]:
    errs = []
    if not p.get("bin"):
        errs.append("нет БИН/ИИН")
    elif len(p["bin"]) != 12:
        errs.append("БИН/ИИН должен состоять из 12 цифр")
    elif not kz.check_bin(p["bin"]):
        errs.append("БИН/ИИН не проходит проверку контрольного разряда")
    if not p.get("name"):
        errs.append("нет наименования")
    if p.get("iik") and not kz.check_iik(p["iik"]):
        errs.append("ИИК неверный (20 символов, начинается с KZ)")
    if p.get("bik") and not kz.check_bik(p["bik"]):
        errs.append("БИК неверный")
    return errs


def clean_party(raw: dict) -> dict:
    p = {k: str(raw.get(k) or "").strip() for k in PARTY_FIELDS}
    p["bin"] = kz.digits(p["bin"])
    p["iik"] = kz.normalize_iik(p["iik"])
    p["bik"] = p["bik"].upper()
    return p


def import_preview(name: str, content: bytes, mapping: dict | None = None, token: str = "") -> dict:
    import secrets
    if token and token in _IMPORTS:
        rows = _IMPORTS[token]["rows"]
        name = _IMPORTS[token]["name"]
    else:
        rows = read_table(name, content)
        token = secrets.token_urlsafe(12)
        _IMPORTS.clear()  # держим в памяти только последнюю загрузку
        _IMPORTS[token] = {"rows": rows, "name": name}
    header = rows[0]
    mapping = {k: v for k, v in (mapping or guess_mapping(header)).items() if v in header}
    existing = {p["bin"] for p in st.select("ct_parties")}
    result = {"token": token, "file_name": name, "columns": header, "mapping": mapping,
              "fields": PARTY_FIELDS, "new": [], "updated": [], "errors": []}
    seen = set()
    for n, row in enumerate(rows[1:], start=2):
        raw = {f: row[header.index(col)] if header.index(col) < len(row) else "" for f, col in mapping.items()}
        p = clean_party(raw)
        errs = _check_party(p)
        if p["bin"] in seen and not errs:
            errs.append("БИН/ИИН повторяется в файле")
        if errs:
            result["errors"].append({"row": n, "name": p["name"], "bin": p["bin"], "errors": errs})
            continue
        seen.add(p["bin"])
        (result["updated"] if p["bin"] in existing else result["new"]).append(p)
    return result


def import_commit(token: str, mapping: dict, who: str) -> dict:
    if token not in _IMPORTS:
        raise db.UserError("Загрузка устарела — выберите файл заново")
    prev = import_preview("", b"", mapping, token)
    now = db.now()
    for p in prev["new"]:
        st.insert("ct_parties", **p, source="bitrix24", created_at=now, updated_at=now)
    for p in prev["updated"]:
        cur = st.get("ct_parties", p["bin"], "bin")
        # пустые ячейки выгрузки не затирают уже заполненные реквизиты
        st.update("ct_parties", cur["id"], **{k: v for k, v in p.items() if v})
    db.set_setting("ct_import_mapping", mapping)
    st.insert("ct_imports", ts=now, who=who, file_name=prev["file_name"], added=len(prev["new"]),
              updated=len(prev["updated"]), errors=len(prev["errors"]))
    st.log(None, "Импорт клиентов", f"{prev['file_name']}: новых {len(prev['new'])}, обновлено "
           f"{len(prev['updated'])}, с ошибками {len(prev['errors'])}", who)
    _IMPORTS.pop(token, None)
    return {"added": len(prev["new"]), "updated": len(prev["updated"]), "errors": len(prev["errors"])}


def save_party(data: dict, party_id: int | None = None) -> int:
    p = clean_party(data)
    errs = _check_party(p)
    if errs:
        raise db.UserError("Клиент: " + "; ".join(errs))
    other = st.get("ct_parties", p["bin"], "bin")
    if other and other["id"] != party_id:
        raise db.UserError(f"Клиент с БИН {p['bin']} уже есть: {other['name']}")
    if party_id:
        st.update("ct_parties", party_id, **p)
        return party_id
    return st.insert("ct_parties", **p, source="manual", created_at=db.now(), updated_at=db.now())


# ---------- шаблоны и стартовые данные ----------

def save_template(name: str, file_name: str, content: bytes, company_id, service_ids, template_id=None) -> dict:
    try:
        scan = ct_docx.scan_template(content)
    except ValueError as e:
        raise db.UserError(str(e))
    path = ct_docx.save_file(CT_DIR / "templates", file_name or "template.docx", content)
    if template_id:
        old = st.get("ct_templates", template_id)
        st.update("ct_templates", template_id, active=0)
        version = old["version"] + 1
        name = name or old["name"]
    else:
        version = 1
    tid = st.insert("ct_templates", name=name or Path(file_name).stem, company_id=company_id or None,
                    service_ids=service_ids or [], version=version, file_path=str(path), file_name=file_name,
                    placeholders=scan["placeholders"], active=1, created_at=db.now())
    clauses = {c["code"] for c in st.select("ct_clauses")}
    scan["missing_clauses"] = [c for c in scan["clauses"] if c not in clauses]
    return {"id": tid, "version": version, **scan}


def ensure_demo() -> None:
    """Образец шаблона и библиотеки пунктов, если справочники пустые."""
    if not st.select("ct_clauses"):
        for c in ct_docx.DEMO_CLAUSES:
            st.insert("ct_clauses", **c)
    if not st.select("ct_templates"):
        content = ct_docx.demo_template()
        save_template("Договор оказания услуг (образец)", "Договор_услуг_образец.docx", content, None, [])


# ---------- сборка договора ----------

def calc_items(items: list[dict]) -> list[dict]:
    out = []
    for i in items or []:
        if not str(i.get("name") or "").strip():
            continue
        qty = float(str(i.get("qty") or 1).replace(",", "."))
        price = float(str(i.get("price") or 0).replace(",", ".").replace(" ", ""))
        amount = round(qty * price, 2)
        rate = i.get("vat_rate")
        rate = None if rate in ("", None) else int(rate)
        vat = round(amount * rate / (100 + rate), 2) if rate else 0
        out.append({"service_id": i.get("service_id"), "name": i["name"].strip(), "qty": qty,
                    "unit": i.get("unit") or "усл.", "price": price, "amount": amount, "vat_rate": rate,
                    "vat_amount": vat})
    return out


def _clause_texts(choice: dict) -> dict:
    out = {}
    for c in st.select("ct_clauses"):
        variants = c["variants"] or []
        if not variants:
            continue
        idx = int(choice.get(c["code"], 0) or 0)
        out[c["code"]] = variants[min(idx, len(variants) - 1)]["text"]
    return out


def missing_required(c: dict) -> list[str]:
    miss = []
    party = st.get("ct_parties", c["party_id"]) or {}
    company = st.get("ct_companies", c["company_id"]) or {}
    for label, ok in [("клиент", party), ("компания-поставщик", company), ("шаблон", c.get("template_id")),
                      ("дата договора", c.get("date")), ("услуги", c.get("items")),
                      ("предмет договора", (c.get("fields") or {}).get("subject")),
                      ("подписант клиента", party.get("signer")), ("подписант поставщика", company.get("signer")),
                      ("реквизиты клиента (ИИК, БИК, банк)", party.get("iik") and party.get("bik") and party.get("bank"))]:
        if not ok:
            miss.append(label)
    return miss


def build(contract_id: int, who: str) -> dict:
    """Собирает текст договора из шаблона (черновик можно пересобирать сколько угодно)."""
    c = st.get("ct_contracts", contract_id)
    if c["status"] != "draft":
        raise db.UserError("Пересобрать можно только черновик")
    tpl = st.get("ct_templates", c["template_id"])
    if not tpl:
        raise db.UserError("Выберите шаблон")
    company = st.get("ct_companies", c["company_id"]) or {}
    party = st.get("ct_parties", c["party_id"]) or {}
    if not c["number"] and company:
        c["number"] = st.next_number(company["id"], c["date"] or db.now()[:10])
    content, meta = ct_docx.render(tpl["file_path"], c, company, party, _clause_texts(c["clauses"] or {}))
    path = ct_docx.save_file(CT_DIR / str(contract_id), "base.docx", content)
    blocks = ct_docx.blocks_from_docx(content, meta["clause_at"])
    for b in blocks:  # метки, которые не заполнились
        b["unfilled"] = sorted(set(m.group(1) for m in ct_docx.PH.finditer(b["text"])))
    meta = {**(c["meta"] or {}), "tracked_src": [b["src"] for b in blocks], "values": _field_values(c, company, party)}
    st.update("ct_contracts", contract_id, number=c["number"], blocks=blocks, base_path=str(path), version=1,
              template_version=tpl["version"], meta=meta)
    with db.connect() as con:
        con.execute("DELETE FROM ct_versions WHERE contract_id=?", (contract_id,))
    st.insert("ct_versions", contract_id=contract_id, n=1, blocks=blocks, ts=db.now(), who=who, note="Собран из шаблона")
    st.log(contract_id, "Договор собран из шаблона", f"{tpl['name']} (версия шаблона {tpl['version']})", who)
    return st.get("ct_contracts", contract_id)


def _field_values(c, company, party) -> dict:
    """Значения полей договора — чтобы показывать, какие данные затрагивает правка."""
    vals = {"Номер договора": c.get("number"), "Сумма договора": ct_docx.money(sum(i["amount"] for i in c.get("items") or []))}
    for label, p in (("поставщика", company), ("клиента", party)):
        for key, name in (("bin", "БИН"), ("iik", "ИИК"), ("bik", "БИК"), ("bank", "Банк"), ("address", "Адрес"),
                          ("name", "Наименование"), ("signer", "Подписант")):
            if p.get(key):
                vals[f"{name} {label}"] = p[key]
    if c.get("date"):
        vals["Дата договора"] = ct_docx.date_long(c["date"])
    if (c.get("fields") or {}).get("valid_until"):
        vals["Срок действия"] = ct_docx.date_long(c["fields"]["valid_until"])
    for i in c.get("items") or []:
        vals[f"Цена «{i['name'][:30]}»"] = ct_docx.money(i["price"])
    return {k: str(v) for k, v in vals.items() if v and len(str(v)) >= 3}


# ---------- подписи пунктов, риски, сравнение ----------

RISKS = {
    "ответственность": r"ответственн|неустойк|пен[ияюе]|штраф|убытк|возмещ",
    "оплата": r"оплат|предоплат|аванс|стоимост|цен[аыуе]|сумм[аы]|тенге|счёт|счет",
    "сроки": r"срок|дн[ейя]|календарн|рабоч[иех]+ дн|до \d|не позднее",
    "расторжение": r"расторж|односторонн|прекращ|отказ от",
    "подсудность": r"суд|арбитраж|спор|подсудн|медиац",
}


def risks(*texts: str) -> list[str]:
    t = " ".join(texts).lower()
    return [name for name, rx in RISKS.items() if re.search(rx, t)]


def touched_fields(old: str, new: str, values: dict) -> list[str]:
    return [name for name, v in values.items() if v in old and v not in new]


def labels(blocks: list[dict]) -> dict:
    """Подпись каждого абзаца для юриста: «п. 5.2», «раздел 3», «таблица»."""
    out, section, n_in = {}, "", 0
    for b in blocks:
        m = re.match(r"\s*(\d+(?:\.\d+)+)\.?\s", b["text"])
        if b["kind"] == "table":
            out[b["id"]] = f"таблица{' в разделе ' + section if section else ''}"
        elif m:
            out[b["id"]] = f"п. {m.group(1)}"
        elif b["kind"] == "h":
            hm = re.match(r"\s*(\d+)\.?\s", b["text"])
            section = hm.group(1) if hm else section
            out[b["id"]] = f"раздел {section}" if hm else f"заголовок «{b['text'][:40]}»"
            n_in = 0
        else:
            n_in += 1
            out[b["id"]] = f"раздел {section}, абзац {n_in}" if section else f"преамбула, абзац {n_in}"
    return out


def word_diff(old: str, new: str) -> list[dict]:
    a, b = re.findall(r"\s+|[^\s]+", old or ""), re.findall(r"\s+|[^\s]+", new or "")
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out.append({"t": "eq", "s": "".join(a[i1:i2])})
        else:
            if i2 > i1:
                out.append({"t": "del", "s": "".join(a[i1:i2])})
            if j2 > j1:
                out.append({"t": "ins", "s": "".join(b[j1:j2])})
    return out


# ---------- версии и правки ----------

def version_blocks(contract_id: int, n: int) -> list[dict]:
    v = st.select("ct_versions", "contract_id=? AND n=?", (contract_id, n))
    if not v:
        raise db.UserError(f"Версии {n} нет")
    return v[0]["blocks"]


def add_change(c: dict, kind: str, source: str, author: str, *, block_id=None, after_block=None,
               old_text="", new_text="", base_version=None) -> int:
    base_version = base_version or c["version"]
    conflict = 0
    if base_version != c["version"]:
        cur = {b["id"]: b for b in c["blocks"]}
        if kind in ("edit", "delete"):
            conflict = int(block_id not in cur or cur[block_id]["text"] != old_text)
        elif kind == "insert" and after_block and after_block not in cur:
            conflict = 1
    values = (c["meta"] or {}).get("values") or {}
    return st.insert("ct_changes", contract_id=c["id"], kind=kind, block_id=block_id, after_block=after_block,
                     old_text=old_text, new_text=new_text, source=source, author=author, status="pending",
                     base_version=base_version, conflict=conflict, risks=risks(old_text, new_text),
                     fields=touched_fields(old_text, new_text, values) if kind != "insert" else [],
                     ts=db.now())


def _apply(blocks: list[dict], ch: dict, text: str | None = None, change_id: int | None = None) -> list[dict]:
    blocks = [dict(b) for b in blocks]
    ids = [b["id"] for b in blocks]
    text = ch["new_text"] if text is None else text
    if ch["kind"] == "edit":
        if ch["block_id"] not in ids:
            raise db.UserError("Абзац, к которому относится правка, уже удалён")
        b = blocks[ids.index(ch["block_id"])]
        b["text"] = text.strip()
        if b["kind"] == "table":
            b["rows"] = ct_docx.text_rows(text)
        b.pop("unfilled", None)
    elif ch["kind"] == "delete":
        if ch["block_id"] in ids:
            blocks.pop(ids.index(ch["block_id"]))
    elif ch["kind"] == "insert":
        nb = {"id": f"n{change_id or ch['id']}", "src": None, "kind": "p", "text": text.strip()}
        if "|" in text and "\n" in text.strip():
            nb.update(kind="table", rows=ct_docx.text_rows(text))
        after = _resolve_after(ch.get("after_block"), ids)
        pos = ids.index(after) + 1 if after else (0 if not ch.get("after_block") else len(blocks))
        blocks.insert(pos, nb)
    return blocks


def _resolve_after(after: str | None, ids: list[str]) -> str | None:
    """Куда вставить абзац: если «предыдущая» вставка отклонена, идём к её якорю."""
    seen = set()
    while after and after not in ids and after not in seen:
        seen.add(after)
        prev = st.get("ct_changes", int(after[1:])) if re.fullmatch(r"n\d+", after) else None
        after = prev["after_block"] if prev else None
    return after if after in ids else None


def _new_version(c: dict, blocks: list[dict], who: str, note: str) -> int:
    n = c["version"] + 1
    st.insert("ct_versions", contract_id=c["id"], n=n, blocks=blocks, ts=db.now(), who=who, note=note)
    st.update("ct_contracts", c["id"], blocks=blocks, version=n)
    c.update(blocks=blocks, version=n)
    return n


def decide(contract_id: int, change_id: int, action: str, who: str, text: str = "", comment: str = "") -> dict:
    c = st.get("ct_contracts", contract_id)
    if c["status"] != "review":
        raise db.UserError("Решения по правкам принимаются, когда договор на проверке у юриста")
    ch = st.get("ct_changes", change_id)
    if not ch or ch["contract_id"] != contract_id or ch["status"] != "pending":
        raise db.UserError("Правка уже обработана")
    if action == "reject":
        st.update("ct_changes", change_id, status="rejected", decision=comment, decided_by=who, decided_at=db.now())
        st.log(contract_id, "Правка отклонена", f"#{change_id}. {comment}", who)
    elif action in ("accept", "counter"):
        if action == "counter" and not text.strip() and ch["kind"] != "delete":
            raise db.UserError("Впишите свою формулировку")
        new_text = text if action == "counter" else None
        kind_ch = dict(ch)
        if action == "counter" and ch["kind"] == "delete":
            kind_ch["kind"] = "edit"  # юрист оставляет абзац в своей редакции вместо удаления
        blocks = _apply(c["blocks"], kind_ch, new_text, change_id)
        n = _new_version(c, blocks, who, f"{'Принята правка' if action == 'accept' else 'Формулировка юриста по правке'} #{change_id}")
        st.update("ct_changes", change_id, status="accepted" if action == "accept" else "countered",
                  decision=comment or (text if action == "counter" else ""), decided_by=who,
                  decided_at=db.now(), applied_version=n)
        st.log(contract_id, "Правка принята" if action == "accept" else "Юрист предложил свою формулировку",
               f"#{change_id} → версия {n}. {comment}", who)
    else:
        raise db.UserError("Неизвестное действие")
    if comment:
        st.insert("ct_comments", contract_id=contract_id, block_id=ch["block_id"] or ch["after_block"],
                  change_id=change_id, author=who, role="lawyer", text=comment, internal=0, ts=db.now())
    return st.get("ct_contracts", contract_id)


def lawyer_edit(contract_id: int, block_id: str, text: str, who: str, note: str = "") -> dict:
    """Юрист правит абзац сам (или подставляет вариант из библиотеки) — это сразу новая версия."""
    c = st.get("ct_contracts", contract_id)
    if c["status"] not in ("review", "draft"):
        raise db.UserError("Править текст можно в черновике или на проверке у юриста")
    cur = {b["id"]: b for b in c["blocks"]}
    if block_id not in cur:
        raise db.UserError("Абзац не найден")
    old = cur[block_id]["text"]
    if old.strip() == text.strip():
        return c
    cid = add_change(c, "edit", "lawyer", who, block_id=block_id, old_text=old, new_text=text)
    blocks = _apply(c["blocks"], st.get("ct_changes", cid))
    n = _new_version(c, blocks, who, note or "Правка юриста")
    st.update("ct_changes", cid, status="accepted", decided_by=who, decided_at=db.now(), applied_version=n)
    st.log(contract_id, note or "Правка юриста", f"{labels(blocks).get(block_id, block_id)} → версия {n}", who)
    return st.get("ct_contracts", contract_id)


def pending(contract_id: int) -> list[dict]:
    return st.select("ct_changes", "contract_id=? AND status='pending'", (contract_id,))


# ---------- правки клиента в портале ----------

def portal_change(c: dict, link: dict, kind: str, block_id: str | None, text: str) -> int:
    if c["status"] != "client":
        raise db.UserError("Сейчас договор нельзя править: он не у вас на согласовании")
    author = link["client_name"] or "Клиент"
    cur = {b["id"]: b for b in c["blocks"]}
    if kind in ("edit", "delete") and block_id not in cur:
        raise db.UserError("Абзац не найден — обновите страницу")
    if kind == "edit" and cur[block_id]["text"].strip() == text.strip():
        raise db.UserError("Текст не изменился")
    if kind == "insert" and not text.strip():
        raise db.UserError("Впишите текст нового абзаца")
    # новая корректировка того же абзаца заменяет прежнюю, ещё не рассмотренную
    if kind in ("edit", "delete"):
        for old in st.select("ct_changes", "contract_id=? AND block_id=? AND status='pending' AND source='portal'",
                             (c["id"], block_id)):
            st.update("ct_changes", old["id"], status="superseded", decided_at=db.now())
    old_text = cur[block_id]["text"] if block_id in cur else ""
    return add_change(c, kind, "portal", author, block_id=block_id if kind != "insert" else None,
                      after_block=block_id if kind == "insert" else None,
                      old_text=old_text if kind != "insert" else "", new_text=text if kind != "delete" else "")


# ---------- сравнение присланного Word ----------

def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def compare_upload(contract_id: int, content: bytes, who: str, version: int | None = None,
                   author: str = "") -> dict:
    c = st.get("ct_contracts", contract_id)
    if c["status"] in ("signed", "cancelled", "signing", "agreed", "draft"):
        raise db.UserError(f"Договор в статусе «{st.STATUSES[c['status']]}» — загрузка правок не нужна")
    try:
        up = ct_docx.read_upload(content)
    except ValueError as e:
        raise db.UserError(str(e))
    if up["contract_id"] and up["contract_id"] != contract_id:
        raise db.UserError(f"Это файл другого договора (#{up['contract_id']})")
    base_n = up["version"] or version or c.get("word_version") or c["version"]
    base = version_blocks(contract_id, base_n)
    path = ct_docx.save_file(CT_DIR / str(contract_id) / "word_in", "client.docx", content)
    a = [b["text"] for b in base]
    b = [i["text"] for i in up["items"]]
    created = []
    author = author or "Клиент (Word)"

    def add(kind, **kw):
        authors = kw.pop("authors", [])
        cid = add_change(c, kind, "word", ", ".join(authors) or author, base_version=base_n, **kw)
        created.append(cid)
        return f"n{cid}"

    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        olds, news = list(range(i1, i2)), list(range(j1, j2))
        pairs, used = [], set()
        for i in olds:  # сопоставляем похожие абзацы как «изменён», остальное — вставки/удаления
            best = max((j for j in news if j not in used and (not pairs or j > pairs[-1][1])),
                       key=lambda j: _ratio(a[i], b[j]), default=None)
            if best is not None and _ratio(a[i], b[best]) >= 0.45:
                pairs.append((i, best))
                used.add(best)
        pair_of = dict(pairs)
        prev_block = base[i1 - 1]["id"] if i1 > 0 else None
        free = [j for j in news if j not in used]
        for i in olds:
            blk = base[i]
            if i in pair_of:
                j = pair_of[i]
                while free and free[0] < j:  # новые абзацы, стоящие перед изменённым
                    k = free.pop(0)
                    prev_block = add("insert", after_block=prev_block, new_text=b[k], authors=up["items"][k]["authors"])
                add("edit", block_id=blk["id"], old_text=blk["text"], new_text=b[j], authors=up["items"][j]["authors"])
            else:
                add("delete", block_id=blk["id"], old_text=blk["text"], authors=[])
            prev_block = blk["id"]
        for k in free:
            prev_block = add("insert", after_block=prev_block, new_text=b[k], authors=up["items"][k]["authors"])
    meta = c["meta"] or {}
    meta.setdefault("uploads", []).append({"ts": db.now(), "who": who, "path": str(path), "base_version": base_n,
                                           "tracked": up["tracked"], "changes": created})
    st.update("ct_contracts", contract_id, meta=meta, status="review")
    st.log(contract_id, "Загружен Word от клиента",
           f"Сравнение с версией {base_n}: найдено правок {len(created)}"
           f"{' (по режиму рецензирования Word)' if up['tracked'] else ''}", who)
    return {"base_version": base_n, "changes": len(created), "tracked": up["tracked"],
            "identified": bool(up["version"])}


def compare_versions(contract_id: int, n1: int, n2: int) -> list[dict]:
    a, b = version_blocks(contract_id, n1), version_blocks(contract_id, n2)
    ia, ib = {x["id"]: x for x in a}, {x["id"]: x for x in b}
    lab = labels(b) | {k: v for k, v in labels(a).items() if k not in ib}
    out = []
    order = [x["id"] for x in b] + [x["id"] for x in a if x["id"] not in ib]
    for bid in order:
        x, y = ia.get(bid), ib.get(bid)
        if x and y and x["text"] == y["text"]:
            continue
        out.append({"block_id": bid, "label": lab.get(bid, ""), "kind": "edit" if x and y else ("insert" if y else "delete"),
                    "diff": word_diff(x["text"] if x else "", y["text"] if y else "")})
    return out


# ---------- статусы ----------

def set_status(contract_id: int, status: str, who: str, note: str = "") -> dict:
    st.update("ct_contracts", contract_id, status=status)
    st.log(contract_id, f"Статус: {st.STATUSES[status]}", note, who)
    return st.get("ct_contracts", contract_id)


def export_word(contract_id: int) -> tuple[bytes, str]:
    c = st.get("ct_contracts", contract_id)
    if not c["base_path"] or not Path(c["base_path"]).exists():
        raise db.UserError("Договор ещё не собран")
    content = ct_docx.export_docx(Path(c["base_path"]).read_bytes(), c["blocks"], (c["meta"] or {}).get("tracked_src", []),
                                  f"{ct_docx.ID_PREFIX}{contract_id}:v{c['version']}")
    return content, f"Договор_{c['number'] or contract_id}_v{c['version']}.docx"


def export_pdf(contract_id: int) -> tuple[bytes, str]:
    c = st.get("ct_contracts", contract_id)
    title = f"Договор № {c['number']}"
    return (ct_docx.pdf(c["blocks"], title, f"{title} от {ct_docx.date_long(c['date'])} · версия {c['version']}"),
            f"Договор_{c['number'] or contract_id}_v{c['version']}.pdf")
