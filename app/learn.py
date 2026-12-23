"""Обучение на правках бухгалтера.

Сама модель (Ollama) при этом не переучивается: программа запоминает, что исправил человек, и
использует это в следующих документах того же контрагента.

1. Когда человек одобряет документ, его значения сравниваются с тем, что распознала программа.
2. Перед распознаванием следующего документа ИИ получает подсказку: проверенные реквизиты
   контрагента и ошибки, которые он раньше делал в его документах.
3. Если поле было «подтверждено», а человек его всё же исправил, у этого контрагента оно остаётся
   жёлтым, пока три документа подряд не пройдут без правок.
4. Исправленные документы можно выгрузить (tools/export_training.py) для дообучения модели.
"""
import json

from . import db, kz
from .schema import FIELD_NAMES, INCOMING, get_path

TABLE = """
CREATE TABLE IF NOT EXISTS lessons (            -- документы, проверенные человеком
    doc_id  INTEGER PRIMARY KEY,
    ts      TEXT NOT NULL,
    who     TEXT DEFAULT '',
    kind    TEXT NOT NULL,
    party   TEXT DEFAULT '',                    -- БИН/ИИН контрагента
    good    TEXT NOT NULL,                      -- проверенные реквизиты контрагента (JSON)
    fixes   TEXT NOT NULL                       -- [{field, was, now, light}]
);
CREATE INDEX IF NOT EXISTS idx_lessons_party ON lessons(party, ts);
"""
FIELDS = ("kind", "number", "date", "total", "vat_amount", "vat_rate", "contract", "seller.name", "seller.bin",
          "seller.iik", "seller.bik", "buyer.name", "buyer.bin", "lines")
# эти значения у каждого документа свои: в подсказке их нет, чтобы модель не списала их из прошлого
UNIQUE = ("number", "date", "total", "vat_amount", "lines")
CALM = 3        # столько документов подряд без правки поля нужно, чтобы снова ему доверять


def _side(kind: str) -> str:
    return "seller" if kind in INCOMING else "buyer"


def _same(field: str, a, b) -> bool:
    if field == "lines":
        def key(rows):
            return [(str(r.get("name")).strip(), float(r.get("qty") or 0), round(float(r.get("amount") or 0), 2)) for r in rows or []]
        return key(a) == key(b)
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return a not in (None, "") and b not in (None, "") and abs(float(a) - float(b)) < 0.01 or a == b
    return str(a or "").strip() == str(b or "").strip()


def _value(field: str, kind: str, data: dict):
    return kind if field == "kind" else get_path(data, field)


def record(doc: dict, who: str) -> list[dict]:
    """Вызывается, когда документ одобрил человек. Возвращает список исправленных полей."""
    m = (doc.get("checks") or {}).get("machine")
    if not m:           # документ создан вручную: сравнивать не с чем
        return []
    kind, data = doc["kind"], doc["data"]
    marks = (doc["checks"].get("fields") or {})
    fixes = [{"field": f, "was": _value(f, m["kind"], m["data"]), "now": _value(f, kind, data),
              "sure": (marks.get(f) or {}).get("status") == "ok"}
             for f in FIELDS if not _same(f, _value(f, m["kind"], m["data"]), _value(f, kind, data))]
    party = data[_side(kind)]
    good = {k: party.get(k, "") for k in ("name", "iik", "bik", "bank")}
    good["vat_rate"], good["prices_include_vat"] = data.get("vat_rate"), data.get("prices_include_vat")
    with db.connect() as con:
        con.execute("INSERT OR REPLACE INTO lessons(doc_id,ts,who,kind,party,good,fixes) VALUES(?,?,?,?,?,?,?)",
                    (doc["id"], db.now(), who, kind, kz.digits(party.get("bin")),
                     json.dumps(good, ensure_ascii=False), json.dumps(fixes, ensure_ascii=False)))
    return fixes


def _rows(where: str, args: list, limit: int) -> list[dict]:
    with db.connect() as con:
        rows = con.execute(f"SELECT * FROM lessons WHERE {where} ORDER BY ts DESC, doc_id DESC LIMIT ?", [*args, limit]).fetchall()
    return [{**dict(r), "good": json.loads(r["good"]), "fixes": json.loads(r["fixes"])} for r in rows]


def known_party(bin_: str) -> dict | None:
    """Реквизиты контрагента из последнего документа, который проверил человек."""
    rows = _rows("party=?", [kz.digits(bin_)], 1) if bin_ else []
    return rows[0]["good"] if rows else None


def accounts(bin_: str) -> set[str]:
    """ИИК поставщика из всех счетов, которые одобрил человек."""
    rows = _rows("party=? AND kind='invoice_in'", [kz.digits(bin_)], 500) if bin_ else []
    return {r["good"]["iik"] for r in rows if r["good"].get("iik")}


def hint(bins: list[str], our_bin: str = "") -> str:
    """Подсказка для ИИ по контрагентам, чьи БИН алгоритм нашёл в документе."""
    parts = []
    for b in [x for x in bins if x != kz.digits(our_bin)][:2]:
        rows = _rows("party=?", [b], 20)
        if not rows:
            continue
        g = rows[0]["good"]
        parts.append(f"БИН {b} — {g['name']}. Проверенные реквизиты: ИИК {g['iik'] or 'не указан'}, БИК {g['bik'] or 'не указан'}. "
                     "Если в этом документе напечатано другое, пиши то, что напечатано.")
        seen = set()
        for r in rows:
            for f in r["fixes"]:
                if f["field"] in seen:
                    continue
                seen.add(f["field"])
                name = FIELD_NAMES.get(f["field"], {"kind": "вид документа", "vat_amount": "сумма НДС", "vat_rate": "ставка НДС"}.get(f["field"], f["field"]))
                if f["field"] in UNIQUE:
                    parts.append(f"- Раньше в документах этого контрагента ошибались в поле «{name}». Прочитай его особенно внимательно.")
                else:
                    parts.append(f"- Поле «{name}»: было прочитано «{f['was']}», бухгалтер исправил на «{f['now']}».")
    return "Опыт прошлых документов:\n" + "\n".join(parts) if parts else ""


def shaky(bin_: str) -> set[str]:
    """Поля, которым у этого контрагента пока нельзя верить, даже если сверка сошлась."""
    out = set()
    for r in _rows("party=?", [kz.digits(bin_)], CALM) if bin_ else []:
        out |= {f["field"] for f in r["fixes"] if f.get("sure")}
    return out


def stats(limit: int = 200) -> dict:
    """Точность по последним проверенным документам: сколько полей человек не менял."""
    rows = _rows("1=1", [], limit)
    n = len(rows)
    count: dict[str, int] = {}
    for r in rows:
        for f in r["fixes"]:
            count[f["field"]] = count.get(f["field"], 0) + 1
    names = {**FIELD_NAMES, "kind": "вид документа", "vat_amount": "сумма НДС", "vat_rate": "ставка НДС"}
    half = n // 2       # rows идут от новых к старым
    share = lambda part: round(100 * sum(1 for r in part if not r["fixes"]) / len(part)) if part else None  # noqa: E731
    return {"docs": n, "clean": sum(1 for r in rows if not r["fixes"]),
            "clean_new": share(rows[:half]) if half >= 5 else None, "clean_old": share(rows[half:]) if half >= 5 else None,
            "fields": [{"field": names.get(k, k), "fixed": v, "accuracy": round(100 * (n - v) / n)}
                       for k, v in sorted(count.items(), key=lambda x: -x[1])]}
