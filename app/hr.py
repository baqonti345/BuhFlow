"""Кадровые документы: сотрудники, шаблоны Word и выпуск документов по шаблону.

Как это работает:
1. Кадровик загружает шаблон .docx, в котором вместо данных стоят поля в фигурных скобках:
   {ФИО}, {ИИН}, {Должность}, {Оклад}, {Дата_приёма} и любые свои, например {Испытательный_срок}.
2. Выбирает одного или нескольких сотрудников и шаблон — BuhFlow подставляет данные каждого
   и отдаёт готовый .docx (или архив .zip, если сотрудников несколько).
3. Готовый чужой документ можно превратить в шаблон или поправить заменами «было → стало».

Поля ищутся в тексте, таблицах и колонтитулах. Если Word разбил поле на куски (так бывает после
правок), замена всё равно срабатывает. Оформление сохраняется по первой букве поля.
"""
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from docx import Document

from . import config, db, kz

KINDS = {
    "contract": "Трудовой договор",
    "hire": "Приказ о приёме на работу",
    "fire": "Приказ об увольнении",
    "vacation": "Приказ об отпуске",
    "transfer": "Приказ о переводе",
    "other": "Другой кадровый документ",
}

# Что надо сделать после выпуска документа (ЕСУТД — единая система учёта трудовых договоров, enbek.kz).
# Сроки по gov.kz: заключение — не позднее 5 рабочих дней со дня подписания, прекращение — 3 рабочих дней.
ESUTD = {"contract": ("Внести трудовой договор в ЕСУТД", 5), "fire": ("Внести прекращение договора в ЕСУТД", 3)}

SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    id          INTEGER PRIMARY KEY,
    fio         TEXT NOT NULL,
    fio_rp      TEXT DEFAULT '',     -- кого? (родительный): «принять Иванова Ивана Ивановича»
    fio_dp      TEXT DEFAULT '',     -- кому? (дательный): «предоставить Иванову Ивану Ивановичу»
    iin         TEXT DEFAULT '',
    position    TEXT DEFAULT '',
    department  TEXT DEFAULT '',
    salary      REAL DEFAULT 0,
    hire_date   TEXT DEFAULT '',
    fire_date   TEXT DEFAULT '',
    phone       TEXT DEFAULT '',
    address     TEXT DEFAULT '',
    extra       TEXT DEFAULT '{}',   -- свои поля сотрудника (JSON): {"Испытательный_срок": "3 месяца"}
    active      INTEGER DEFAULT 1,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hr_templates (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'other',
    file_name  TEXT DEFAULT '',
    file_path  TEXT NOT NULL,
    fields     TEXT DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hr_docs (
    id          INTEGER PRIMARY KEY,
    number      TEXT DEFAULT '',
    kind        TEXT DEFAULT 'other',
    template_id INTEGER,
    employee_id INTEGER,
    fio         TEXT DEFAULT '',
    file_path   TEXT NOT NULL,
    created_by  TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    esutd_due   TEXT DEFAULT '',     -- до какого дня внести в ЕСУТД ('' — не нужно)
    esutd_done  TEXT DEFAULT ''      -- когда отметили, что внесли
);
"""

FIELD_RE = re.compile(r"\{\{?\s*([^{}\n]{1,60}?)\s*\}?\}")


def init() -> None:
    with db.connect() as con:
        con.executescript(SCHEMA)


def hr_dir() -> Path:
    p = config.DATA_DIR / "hr"
    p.mkdir(parents=True, exist_ok=True)
    return p


def key(name: str) -> str:
    """«Дата приёма», «дата_приема», «ДАТА-ПРИЁМА» — одно и то же поле."""
    return re.sub(r"[\s_\-]+", "_", name.strip().lower().replace("ё", "е"))


# ---------- работа с Word ----------

def _paragraphs(doc):
    """Все абзацы документа: текст, таблицы (в т.ч. вложенные), колонтитулы."""
    def from_cells(tables):
        for t in tables:
            for row in t.rows:
                for cell in row.cells:
                    yield from cell.paragraphs
                    yield from from_cells(cell.tables)

    yield from doc.paragraphs
    yield from from_cells(doc.tables)
    for s in doc.sections:
        for part in (s.header, s.footer, s.first_page_header, s.first_page_footer):
            if part is not None and not part.is_linked_to_previous:
                yield from part.paragraphs
                yield from from_cells(part.tables)


def _replace_span(runs, start: int, end: int, new: str) -> None:
    """Заменяет символы [start, end) склеенного текста абзаца, не трогая оформление остальных кусков."""
    pos = 0
    first = True
    for r in runs:
        t = r.text
        a, b = pos, pos + len(t)
        pos = b
        if b <= start or a >= end:
            continue
        lo, hi = max(start, a) - a, min(end, b) - a
        if first:
            r.text = t[:lo] + new + t[hi:]
            first = False
        else:
            r.text = t[:lo] + t[hi:]


def _apply(paragraph, finder) -> int:
    """finder(text) -> список (start, end, новое значение). Возвращает число замен."""
    runs = list(paragraph.runs)
    if not runs:
        return 0
    text = "".join(r.text for r in runs)
    spans = finder(text)
    for s, e, new in sorted(spans, key=lambda x: -x[0]):
        _replace_span(runs, s, e, new)
    return len(spans)


def template_fields(path_or_bytes) -> list[str]:
    """Список полей {…} в шаблоне в порядке появления."""
    doc = Document(io.BytesIO(path_or_bytes) if isinstance(path_or_bytes, bytes) else str(path_or_bytes))
    seen, out = set(), []
    for p in _paragraphs(doc):
        for m in FIELD_RE.finditer("".join(r.text for r in p.runs)):
            k = key(m.group(1))
            if k not in seen:
                seen.add(k)
                out.append(m.group(1).strip())
    return out


def fill(path, values: dict) -> tuple[bytes, list[str]]:
    """Подставляет значения в шаблон. Возвращает (docx, незаполненные поля)."""
    vals = {key(k): v for k, v in values.items() if v not in (None, "")}
    doc = Document(str(path))
    missing: list[str] = []

    def finder(text):
        out = []
        for m in FIELD_RE.finditer(text):
            k = key(m.group(1))
            if k in vals:
                out.append((m.start(), m.end(), str(vals[k])))
            elif m.group(1).strip() not in missing:
                missing.append(m.group(1).strip())
        return out

    for p in _paragraphs(doc):
        _apply(p, finder)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), missing


def _replace_in_doc(doc, pairs: list[tuple[str, str]]) -> dict:
    counts = {a: 0 for a, _ in pairs}

    def finder(text):
        spans, busy = [], []
        for a, b in sorted(pairs, key=lambda x: -len(x[0])):  # длинные первыми: «Иванов Иван» раньше «Иванов»
            for m in re.finditer(re.escape(a), text):
                if any(m.start() < e and s < m.end() for s, e in busy):
                    continue
                busy.append((m.start(), m.end()))
                spans.append((m.start(), m.end(), b))
                counts[a] += 1
        return spans

    for p in _paragraphs(doc):
        _apply(p, finder)
    return counts


def replace_text(data: bytes, pairs: list[tuple[str, str]]) -> tuple[bytes, dict]:
    """Правка готового документа: «было → стало». Возвращает (docx, сколько раз заменено каждое)."""
    pairs = [(a, b) for a, b in pairs if a]
    if not pairs:
        raise db.UserError("Укажите, что на что заменить")
    doc = Document(io.BytesIO(data))
    counts = _replace_in_doc(doc, pairs)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), counts


def parse_pairs(text: str) -> list[tuple[str, str]]:
    """Строки вида «Иванов Иван → Петров Пётр» (подходят →, ->, =>, «на», «;»)."""
    pairs = []
    for line in re.split(r"[\n;]+", text or ""):
        m = re.match(r"\s*[«\"']?(.+?)[»\"']?\s*(?:→|->|=>|\s+на\s+)\s*[«\"']?(.*?)[»\"']?\s*$", line)
        if m:
            pairs.append((m.group(1), m.group(2)))
    return pairs


# ---------- правка документа по запросу (ИИ) ----------

AI_TEXT_LIMIT = 15000
ARROW_RE = re.compile(r"→|->|=>")


def _open_docx(data: bytes):
    try:
        return Document(io.BytesIO(data))
    except Exception:
        raise db.UserError("Не получилось открыть файл как документ Word. Нужен .docx "
                           "(старый .doc или PDF откройте в Word и сохраните как .docx)")


def document_text(data: bytes) -> str:
    """Текст документа по абзацам (с таблицами и колонтитулами), пустые строки убраны."""
    doc = _open_docx(data)
    lines = []
    for p in _paragraphs(doc):
        t = "".join(r.text for r in p.runs).strip()
        if t:
            lines.append(t)
    return "\n".join(lines)


def _insert_after(doc, after: str, text: str) -> bool:
    """Вставляет новый абзац после первого абзаца, в котором есть фрагмент after. Оформление — как у него."""
    import copy
    for p in _paragraphs(doc):
        if after and after in "".join(r.text for r in p.runs):
            new = copy.deepcopy(p._p)
            for child in list(new):
                if child.tag.endswith("}r") or child.tag.endswith("}hyperlink"):
                    new.remove(child)
            p._p.addnext(new)
            from docx.text.paragraph import Paragraph
            para = Paragraph(new, p._parent)
            run = para.add_run(text)
            if p.runs and p.runs[0]._r.rPr is not None:
                run._r.insert(0, copy.deepcopy(p.runs[0]._r.rPr))
            return True
    return False


def apply_plan(data: bytes, changes: list[tuple[str, str]], inserts: list[tuple[str, str]]) -> tuple[bytes, list, list]:
    """Применяет правки. Возвращает (docx, что сделано, что не нашлось)."""
    doc = _open_docx(data)
    done, missing = [], []
    changes = [(a, b) for a, b in changes if a and a != b]
    if changes:
        counts = _replace_in_doc(doc, changes)
        for a, b in changes:
            if counts.get(a):
                done.append({"find": a, "replace": b, "count": counts[a]})
            else:
                missing.append(a)
    for after, text in inserts:
        if not text:
            continue
        if _insert_after(doc, after, text):
            done.append({"after": after, "insert": text, "count": 1})
        else:
            missing.append(after)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue(), done, missing


def _plan_items(plan: dict) -> tuple[list, list]:
    changes, inserts = [], []
    for c in plan.get("changes") or []:
        if isinstance(c, dict) and str(c.get("find") or "").strip():
            changes.append((str(c["find"]), str(c.get("replace") or "")))
    for c in plan.get("insert") or []:
        if isinstance(c, dict) and str(c.get("text") or "").strip():
            inserts.append((str(c.get("after") or ""), str(c["text"])))
    return changes, inserts


def ai_edit(file_name: str, data: bytes, request: str, who: str = "") -> dict:
    """Правка документа по запросу свободным текстом.

    Строки со стрелкой («Иванов → Петров») меняются сразу, без ИИ. Остальное ИИ превращает в точечные
    правки «найти → заменить» и «вставить абзац после …», а BuhFlow вносит их в сам файл, сохраняя оформление.
    """
    from . import llm
    if not (file_name or "").lower().endswith(".docx"):
        raise db.UserError("Нужен файл Word .docx (старый .doc или PDF откройте в Word и сохраните как .docx)")
    request = (request or "").strip()
    if not request:
        raise db.UserError("Напишите справа, что поменять в документе")
    text = document_text(data)
    if not text:
        raise db.UserError("В документе не нашлось текста")

    lines = [l for l in request.splitlines() if l.strip()]
    arrow = [l for l in lines if ARROW_RE.search(l)]
    free = "\n".join(l for l in lines if not ARROW_RE.search(l)).strip()
    changes = parse_pairs("\n".join(arrow))
    inserts: list = []
    note = ""
    if free:
        try:
            plan = llm.hr_edit_plan(text[:AI_TEXT_LIMIT], free)
        except llm.AIError as e:
            if not changes:
                raise db.UserError(f"{e}. Пока ИИ недоступен, можно писать замены по строкам со стрелкой: "
                                   "«Иванов Иван Иванович → Петров Пётр Петрович»")
            plan, note = {}, f"ИИ недоступен ({e}), сделал только замены со стрелкой."
        c2, inserts = _plan_items(plan)
        changes += c2
        note = note or str(plan.get("note") or "").strip()
        if len(text) > AI_TEXT_LIMIT:
            note = (note + " " if note else "") + "Документ длинный: ИИ прочитал только начало, проверьте конец документа."
    if not changes and not inserts:
        raise db.UserError(note or "Не понял, что поменять. Напишите конкретнее, например: "
                                   "«поменяй сотрудника на Петрова Петра Петровича, оклад 450 000»")
    out, done, missing = apply_plan(data, changes, inserts)
    ts = datetime.now().strftime("%Y%m%d%H%M%S%f")
    path = hr_dir() / f"edit_{ts}.docx"
    path.write_bytes(out)
    name = Path(file_name).stem + " (изменён).docx"
    db.log(None, "ИИ-правка документа", f"{file_name}: правок {len(done)}, не нашлось {len(missing)}", who)
    return {"file": path.name, "name": name, "done": done, "missing": missing, "note": note,
            "text": document_text(out)}


# ---------- сотрудники ----------

EMP_FIELDS = ("fio", "fio_rp", "fio_dp", "iin", "position", "department", "salary", "hire_date", "fire_date",
              "phone", "address")


def _emp(row) -> dict:
    d = dict(row)
    d["extra"] = json.loads(d.get("extra") or "{}")
    return d


def save_employee(data: dict, emp_id: int | None = None) -> int:
    fio = " ".join((data.get("fio") or "").split())
    if not fio:
        raise db.UserError("Укажите ФИО сотрудника")
    iin = kz.digits(data.get("iin") or "")
    if iin and len(iin) != 12:
        raise db.UserError("ИИН — 12 цифр")
    row = {k: data.get(k, "") or "" for k in EMP_FIELDS}
    raw = re.sub(r"[^\d,.]", "", str(data.get("salary") or "")).replace(",", ".")
    try:
        salary = float(raw or 0)
    except ValueError:
        raise db.UserError("Оклад — число, например 350000")
    row.update(fio=fio, iin=iin, salary=salary,
               extra=json.dumps(data.get("extra") or {}, ensure_ascii=False), updated_at=db.now(),
               active=0 if data.get("active") is False else 1)
    with db.connect() as con:
        if emp_id:
            con.execute(f"UPDATE employees SET {','.join(f'{k}=?' for k in row)} WHERE id=?", [*row.values(), emp_id])
            return emp_id
        cur = con.execute(f"INSERT INTO employees({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                          list(row.values()))
        return cur.lastrowid


def employees(q: str = "", department: str = "", active_only: bool = True) -> list[dict]:
    sql, args = "SELECT * FROM employees WHERE 1=1", []
    if active_only:
        sql += " AND active=1"
    if department:
        sql += " AND department=?"
        args.append(department)
    if q:
        sql += " AND (fio LIKE ? OR iin LIKE ? OR position LIKE ? OR department LIKE ?)"
        args += [f"%{q}%"] * 4
    with db.connect() as con:
        return [_emp(r) for r in con.execute(sql + " ORDER BY fio", args)]


def employee(emp_id: int) -> dict:
    with db.connect() as con:
        r = con.execute("SELECT * FROM employees WHERE id=?", (emp_id,)).fetchone()
    if not r:
        raise db.UserError(f"Сотрудник №{emp_id} не найден")
    return _emp(r)


def delete_employee(emp_id: int) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM employees WHERE id=?", (emp_id,))


IMPORT_COLS = {
    "fio": ("фио", "ф.и.о.", "сотрудник", "работник"), "fio_rp": ("фио_рп", "фио (кого)", "кого"),
    "fio_dp": ("фио_дп", "фио (кому)", "кому"), "iin": ("иин",), "position": ("должность",),
    "department": ("отдел", "подразделение"), "salary": ("оклад", "зарплата"),
    "hire_date": ("дата приема", "дата_приема", "принят"), "fire_date": ("дата увольнения", "уволен"),
    "phone": ("телефон",), "address": ("адрес",),
}


def _cell(v) -> str:
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    return "" if v is None else str(v).strip()


def import_employees(file_name: str, content: bytes) -> dict:
    """Загрузка списка из Excel/CSV: первая строка — заголовки (ФИО, ИИН, Должность, Отдел, Оклад, …).
    Сотрудник с тем же ИИН (или ФИО) обновляется, новые добавляются. Незнакомые колонки — свои поля."""
    if file_name.lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        ws = load_workbook(io.BytesIO(content), data_only=True).active
        rows = [[_cell(c) for c in r] for r in ws.iter_rows(values_only=True)]
    elif file_name.lower().endswith(".csv"):
        import csv
        text = content.decode("utf-8-sig", errors="replace")
        rows = list(csv.reader(io.StringIO(text), delimiter=";" if text.count(";") > text.count(",") else ","))
    else:
        raise db.UserError("Список сотрудников — файл Excel (.xlsx) или CSV")
    rows = [r for r in rows if any(r)]
    if len(rows) < 2:
        raise db.UserError("В файле нет строк с сотрудниками")
    head = [key(h or "") for h in rows[0]]
    col = {}
    for f, names in IMPORT_COLS.items():
        for i, h in enumerate(head):
            if h in {key(n) for n in names} and i not in col.values():
                col[f] = i
                break
    if "fio" not in col:
        raise db.UserError("Не нашёл колонку «ФИО» в первой строке")
    known = {i for i in col.values()}
    existing = employees(active_only=False)
    by_iin = {e["iin"]: e for e in existing if e["iin"]}
    by_fio = {e["fio"].lower(): e for e in existing}
    added = updated = 0
    errors = []
    for n, r in enumerate(rows[1:], start=2):
        r = r + [""] * (len(head) - len(r))
        data = {f: r[i] for f, i in col.items()}
        if not data.get("fio"):
            continue
        extra = {rows[0][i].strip(): r[i] for i in range(len(head)) if i not in known and rows[0][i] and r[i]}
        old = by_iin.get(kz.digits(data.get("iin") or "")) or by_fio.get(" ".join(data["fio"].split()).lower())
        if old:
            merged = {**{k: old[k] for k in EMP_FIELDS}, **{k: v for k, v in data.items() if v},
                      "extra": {**old["extra"], **extra}}
        else:
            merged = {**data, "extra": extra}
        try:
            save_employee(merged, old["id"] if old else None)
            updated += bool(old)
            added += not old
        except db.UserError as e:
            errors.append(f"строка {n}: {e}")
    return {"added": added, "updated": updated, "errors": errors}


# ---------- шаблоны ----------

def save_template(name: str, kind: str, file_name: str, content: bytes) -> int:
    if not file_name.lower().endswith(".docx"):
        raise db.UserError("Шаблон — файл Word .docx (старый .doc откройте в Word и сохраните как .docx)")
    try:
        fields = template_fields(content)
    except Exception:
        raise db.UserError("Не получилось открыть файл как документ Word")
    kind = kind if kind in KINDS else "other"
    ts = datetime.now().strftime("%Y%m%d%H%M%S%f")
    path = hr_dir() / f"tpl_{ts}.docx"
    path.write_bytes(content)
    with db.connect() as con:
        cur = con.execute("INSERT INTO hr_templates(name,kind,file_name,file_path,fields,created_at) VALUES (?,?,?,?,?,?)",
                          ((name or Path(file_name).stem).strip(), kind, file_name, str(path),
                           json.dumps(fields, ensure_ascii=False), db.now()))
        return cur.lastrowid


def templates() -> list[dict]:
    with db.connect() as con:
        rows = con.execute("SELECT * FROM hr_templates ORDER BY kind, name").fetchall()
    return [{**dict(r), "fields": json.loads(r["fields"] or "[]"), "kind_name": KINDS.get(r["kind"], r["kind"])}
            for r in rows]


def template(tpl_id: int) -> dict:
    for t in templates():
        if t["id"] == tpl_id:
            return t
    raise db.UserError(f"Шаблон №{tpl_id} не найден")


def delete_template(tpl_id: int) -> None:
    t = template(tpl_id)
    with db.connect() as con:
        con.execute("DELETE FROM hr_templates WHERE id=?", (tpl_id,))
    Path(t["file_path"]).unlink(missing_ok=True)


def template_for(kind: str) -> dict | None:
    """Последний загруженный шаблон нужного вида."""
    cands = [t for t in templates() if t["kind"] == kind]
    return max(cands, key=lambda t: t["id"]) if cands else None


# ---------- значения полей ----------

def _date_ru(s: str) -> str:
    if s and re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return ".".join(reversed(s[:10].split("-")))
    return s or ""


def _initials(fio: str) -> str:
    p = fio.split()
    return (p[0] + " " + "".join(x[0] + "." for x in p[1:3])).strip() if p else ""


AUTO_FIELDS = ["ФИО", "ФИО_РП", "ФИО_ДП", "Фамилия", "Имя", "Отчество", "Инициалы", "ИИН", "Должность", "Отдел",
               "Подразделение", "Оклад", "Оклад_прописью", "Дата_приема", "Дата_увольнения", "Телефон", "Адрес",
               "Дата", "Номер", "Компания", "Организация", "БИН", "Адрес_компании", "Директор", "Руководитель"]


def values_for(emp: dict, extra: dict | None = None, number: str = "") -> dict:
    """Все значения, которые можно поставить в шаблон для этого сотрудника."""
    company = db.get_setting("company")
    parts = emp["fio"].split()
    salary = emp.get("salary") or 0
    v = {
        "ФИО": emp["fio"], "ФИО_РП": emp.get("fio_rp") or emp["fio"], "ФИО_ДП": emp.get("fio_dp") or emp["fio"],
        "Фамилия": parts[0] if parts else "", "Имя": parts[1] if len(parts) > 1 else "",
        "Отчество": " ".join(parts[2:]), "Инициалы": _initials(emp["fio"]),
        "ИИН": emp.get("iin"), "Должность": emp.get("position"), "Отдел": emp.get("department"),
        "Подразделение": emp.get("department"),
        "Оклад": f"{salary:,.0f}".replace(",", " ") if salary else "",
        "Оклад_прописью": kz.amount_in_words(salary) if salary else "",
        "Дата_приема": _date_ru(emp.get("hire_date")), "Дата_увольнения": _date_ru(emp.get("fire_date")),
        "Телефон": emp.get("phone"), "Адрес": emp.get("address"),
        "Дата": date.today().strftime("%d.%m.%Y"), "Номер": number,
        "Компания": company.get("name"), "Организация": company.get("name"), "БИН": company.get("bin"),
        "Адрес_компании": company.get("address"), "Директор": company.get("director"),
        "Руководитель": company.get("director"),
    }
    v.update(emp.get("extra") or {})
    v.update({k: x for k, x in (extra or {}).items() if x not in (None, "")})
    return v


def _workdays_after(start: date, n: int) -> date:
    """n-й рабочий день после даты (выходные пропускаем; праздники РК не учтены — сверяйтесь с календарём)."""
    d, left = start, n
    while left:
        d += timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d


def _next_number() -> str:
    year = date.today().year
    with db.connect() as con:
        n = con.execute("SELECT COUNT(*) FROM hr_docs WHERE substr(created_at,1,4)=?", (str(year),)).fetchone()[0]
    return f"{n + 1}-к"


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', " ", name).strip()[:120]


def generate(tpl_id: int, emp_ids: list[int], extra: dict | None = None, who: str = "") -> dict:
    """Выпускает документы по шаблону для сотрудников.
    Возвращает {"docs": [...], "missing": {...}, "file": путь, "file_name": имя} — .docx для одного, .zip для многих."""
    if not emp_ids:
        raise db.UserError("Выберите хотя бы одного сотрудника")
    tpl = template(tpl_id)
    docs, missing = [], {}
    for emp_id in emp_ids:
        emp = employee(emp_id)
        number = (extra or {}).get("Номер") or _next_number()
        data, miss = fill(tpl["file_path"], values_for(emp, extra, number))
        name = _safe(f"{KINDS.get(tpl['kind'], tpl['name'])} № {number} — {emp['fio']}") + ".docx"
        path = hr_dir() / f"doc_{datetime.now().strftime('%Y%m%d%H%M%S%f')}.docx"
        path.write_bytes(data)
        due = ""
        if tpl["kind"] in ESUTD:
            due = _workdays_after(date.today(), ESUTD[tpl["kind"]][1]).isoformat()
        with db.connect() as con:
            cur = con.execute("INSERT INTO hr_docs(number,kind,template_id,employee_id,fio,file_path,created_by,"
                              "created_at,esutd_due) VALUES (?,?,?,?,?,?,?,?,?)",
                              (number, tpl["kind"], tpl_id, emp_id, emp["fio"], str(path), who, db.now(), due))
            doc_id = cur.lastrowid
        db.log(None, "Кадровый документ", f"{name} (шаблон «{tpl['name']}»)", who or "система")
        docs.append({"id": doc_id, "number": number, "fio": emp["fio"], "file_name": name})
        if miss:
            missing[emp["fio"]] = miss
    if len(docs) == 1:
        return {"docs": docs, "missing": missing, "file": doc_file(docs[0]["id"])[0], "file_name": docs[0]["file_name"]}
    zpath = hr_dir() / f"pack_{datetime.now().strftime('%Y%m%d%H%M%S%f')}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        for d in docs:
            z.write(doc_file(d["id"])[0], d["file_name"])
    return {"docs": docs, "missing": missing, "file": str(zpath),
            "file_name": _safe(f"{KINDS.get(tpl['kind'], tpl['name'])} — {len(docs)} сотр.") + ".zip"}


def journal(limit: int = 200) -> list[dict]:
    with db.connect() as con:
        rows = con.execute("SELECT * FROM hr_docs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{**dict(r), "kind_name": KINDS.get(r["kind"], r["kind"])} for r in rows]


def doc_file(doc_id: int) -> tuple[str, str]:
    with db.connect() as con:
        r = con.execute("SELECT * FROM hr_docs WHERE id=?", (doc_id,)).fetchone()
    if not r or not Path(r["file_path"]).exists():
        raise db.UserError("Файл документа не найден")
    return r["file_path"], _safe(f"{KINDS.get(r['kind'], 'Документ')} № {r['number']} — {r['fio']}") + ".docx"


def mark_esutd(doc_id: int, who: str = "") -> None:
    with db.connect() as con:
        con.execute("UPDATE hr_docs SET esutd_done=? WHERE id=?", (db.now(), doc_id))
    db.log(None, "Внесено в ЕСУТД", f"кадровый документ №{doc_id}", who or "система")


def todo_items() -> list[dict]:
    """Дела по кадрам для «Моих дел»: внести договор / увольнение в ЕСУТД до срока."""
    with db.connect() as con:
        rows = con.execute("SELECT * FROM hr_docs WHERE esutd_due!='' AND esutd_done='' ORDER BY esutd_due").fetchall()
    out = []
    for r in rows:
        action = ESUTD.get(r["kind"], ("Внести в ЕСУТД", 0))[0]
        out.append({"doc_id": None, "hr_id": r["id"], "status": "hr", "group": "do", "action": action,
                    "what": f"{KINDS.get(r['kind'])} № {r['number']}, {r['fio']}", "updated_at": r["created_at"],
                    "done_by_ai": f"BuhFlow подготовил документ; срок внесения на enbek.kz — до {_date_ru(r['esutd_due'])}"})
    return out


# ---------- запрос словами в чате ----------

_KIND_WORDS = [
    ("contract", r"трудов\w*\s+договор|договор\w*\s+трудов"),
    ("fire", r"увольн|уволи"),
    ("vacation", r"отпуск"),
    ("transfer", r"приказ\w*\s+о\s+перевод|перев\w+\s+на\s+(другую\s+)?должност"),
    ("hire", r"при[её]м\w*\s+на\s+работ|приказ\w*\s+о\s+при[её]м|принять\s+на\s+работ|принят\w*\s+на\s+работ"),
]
HR_REQUEST = re.compile(r"(приказ|договор|кадров|сотрудник|увольн|уволи|отпуск|перевод|при[её]м)", re.I)
MAKE = re.compile(r"(сдела|созда|подготов|сформир|выпуст|оформ|нужен|нужна|нужно|напиши|составь)", re.I)


def detect_kind(message: str) -> str | None:
    for kind, rx in _KIND_WORDS:
        if re.search(rx, message, re.I):
            return kind
    return None


def find_employees(message: str) -> list[dict]:
    """Сотрудники, чья фамилия есть в сообщении (в любом падеже), или все — при «всем / всех»."""
    low = message.lower().replace("ё", "е")
    staff = employees()
    dep = [e for e in staff if e["department"] and e["department"].lower().replace("ё", "е") in low]
    if re.search(r"\bвс(ем|ех|е)\b", low):
        return dep or staff
    words = re.findall(r"[а-яәіңғүұқөһa-z]+", low)
    found = []
    for e in staff:
        sur = e["fio"].split()[0].lower().replace("ё", "е")
        stem = sur if len(sur) <= 4 else sur[:max(4, len(sur) - 2)]
        if any(w.startswith(stem) for w in words):
            found.append(e)
    return found or dep


def chat_request(message: str, who: str = "") -> str | None:
    """Если сообщение — просьба сделать кадровый документ, делает его и возвращает ответ. Иначе None."""
    if not (HR_REQUEST.search(message) and MAKE.search(message)):
        return None
    kind = detect_kind(message)
    if not kind:
        return None
    tpl = template_for(kind)
    if not tpl:
        return (f"Шаблона «{KINDS[kind]}» пока нет. Загрузите его в разделе «Кадры» → «Шаблоны»: "
                "файл Word, где вместо данных стоят поля вроде {ФИО}, {Должность}, {Дата_приема}.")
    emps = find_employees(message)
    if not emps:
        return ("Не понял, для кого документ. Напишите фамилию так, как она в справочнике сотрудников, "
                "или «всем из отдела …». Список — в разделе «Кадры» → «Сотрудники».")
    res = generate(tpl["id"], [e["id"] for e in emps], who=who)
    names = ", ".join(e["fio"] for e in emps[:5]) + (f" и ещё {len(emps) - 5}" if len(emps) > 5 else "")
    text = f"Готово: {KINDS[kind].lower()} — {names}. Документов: {len(res['docs'])}."
    if res["missing"]:
        fields = sorted({f for m in res["missing"].values() for f in m})
        text += f"\nНе заполнены поля: {', '.join(fields)}. Допишите их в карточке сотрудника или при выпуске."
    if kind in ESUTD:
        act = ESUTD[kind][0]
        text += f"\nПосле подписания: {act[0].lower() + act[1:]} (срок {ESUTD[kind][1]} раб. дн.) — добавил в «Мои дела»."
    text += "\nСкачать: раздел «Кадры» → «Журнал»."
    return text


SAMPLES = {"Трудовой договор": "contract", "Приказ о приёме": "hire", "Приказ об увольнении": "fire",
           "Приказ об отпуске": "vacation"}


def add_samples() -> int:
    """Добавляет образцы шаблонов (договор и три приказа), если такого вида ещё нет. Возвращает, сколько добавлено."""
    folder = Path(__file__).parent / "hr_samples"
    n = 0
    for name, kind in SAMPLES.items():
        f = folder / f"{name}.docx"
        if f.exists() and not template_for(kind):
            save_template(f"{name} (образец)", kind, f.name, f.read_bytes())
            n += 1
    return n
