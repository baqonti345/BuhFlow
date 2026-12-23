"""Тройная проверка главных полей документа.

1. Алгоритм достаёт реквизиты из текста с проверкой контрольных цифр (fields.py).
2. ИИ заполняет все поля документа (llm.recognize).
3. Здесь ответы сверяются. Спорные поля ИИ читает ещё раз отдельным коротким вопросом.
Поле подтверждено, только если за него два независимых свидетельства.
"""
from . import config, db, fields, kz, llm
from .schema import FIELD_NAMES, INCOMING, get_path, normalize

SIDES = "стороны наоборот"
OK, DOUBT, CONFLICT = "ok", "doubt", "conflict"


def critical(kind: str) -> list[str]:
    party = "seller" if kind in INCOMING else "buyer"
    out = ["number", "date", "total", f"{party}.bin"]
    return out + ["seller.iik", "seller.bik"] if kind == "invoice_in" else out


def _set(data: dict, path: str, value) -> None:
    *head, last = path.split(".")
    for h in head:
        data = data[h]
    data[last] = value


def _norm(path: str, v):
    if path == "total":
        return round(float(v or 0), 2)
    if path == "number":
        return fields.norm_number(v)
    return str(v or "")


def _distance(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b)) + abs(len(a) - len(b))


def _valid(path: str, v) -> bool:
    return kz.check_bin(v) if path.endswith(".bin") else kz.check_iik(v) if path.endswith(".iik") else False


def _judge(path: str, data: dict, src: dict, text: str) -> tuple[str, list[str], object]:
    """(статус, кто подтвердил, вариант алгоритма)."""
    value = get_path(data, path)
    side = path.split(".")[0]
    if path.endswith(".bin"):
        found = {b["value"]: b["role"] for b in src["bins"]}
        other = data["buyer" if side == "seller" else "seller"]["bin"]
        if value in found:
            # метки сторон спорят с ИИ, только если алгоритм уверенно видит обе стороны наоборот
            swapped = found[value] and found[value] != side and found.get(other) == side
            return (DOUBT, [SIDES], None) if swapped else (OK, ["алгоритм"], None)
        rest = [v for v, role in found.items() if v != other and role in ("", side)]
        return (CONFLICT, [], rest[0]) if len(rest) == 1 else (DOUBT, [], None)
    if path.endswith(".iik"):
        # чужой счёт в поле поставщика: счёт покупателя или наш собственный
        our = kz.normalize_iik(db.get_setting("company").get("iik") or "")
        we_sell = data["seller"]["bin"] == kz.digits(db.get_setting("company").get("bin"))
        rest = [x for x in src["iiks"] if src["iik_role"].get(x) != "buyer" and (we_sell or x != our)]
        if value in rest:
            return OK, ["алгоритм"], None
        return (CONFLICT, [], rest[0]) if len(rest) == 1 else (DOUBT, [], None)
    if path.endswith(".bik"):
        by_iik = kz.bik_by_iik(data[side]["iik"]) if kz.check_iik(data[side]["iik"]) else ""
        if value and value == by_iik:
            return OK, ["код банка в ИИК"], None
        if value and value in src["biks"]:
            return OK, ["алгоритм"], None
        return (CONFLICT, [], by_iik) if by_iik else (DOUBT, [], None)
    if path == "number":
        if value and src["number"]:
            same = fields.norm_number(value) == fields.norm_number(src["number"])
            return (OK, ["алгоритм"], None) if same else (CONFLICT, [], src["number"])
        if len(fields.norm_number(value)) >= 3 and fields.has_number(text, value):
            return OK, ["алгоритм"], None
        return DOUBT, [], src["number"] or None
    if path == "date":
        if src["date"]:
            return (OK, ["алгоритм"], None) if value == src["date"] else (CONFLICT, [], src["date"])
        if value and src["dates"] == [value]:
            return OK, ["алгоритм"], None
        return DOUBT, [], None
    # total
    total = round(float(value or 0), 2)
    by = [name for name, v in (("алгоритм", src["total"]), ("сумма прописью", src["total_words"]))
          if v and abs(v - total) < 0.01]
    if by:
        return OK, by, None
    return (CONFLICT, [], src["total"]) if src["total"] else (DOUBT, [], None)


def _lines_match(data: dict) -> bool:
    s = round(sum(l["amount"] for l in data["lines"]), 2)
    t = round(float(data["total"] or 0), 2)
    return bool(data["lines"]) and (abs(s - t) < 0.05 or abs(s + data["vat_amount"] - t) < 0.05)


def _second(path: str, raw):
    """Ответ второго чтения в том же виде, что и основные данные."""
    side = {"seller": {}, "buyer": {}}
    if "." in path:
        s, k = path.split(".")
        side[s][k] = raw
        return get_path(normalize(side), path)
    return get_path(normalize({path: raw}), path)


def verify(kind: str, data: dict, text: str, images: list[bytes], title_line: str = "") -> tuple[dict, list[str]]:
    """Сверяет и при необходимости исправляет data. Возвращает (сверка по полям, что исправлено)."""
    src = fields.extract(text, title_line)
    paths = list(dict.fromkeys(critical(kind) + ["seller.bin", "buyer.bin"]))
    checks, notes = {}, []

    def fix(path, value, why):
        old = get_path(data, path)
        _set(data, path, value)
        if old:
            notes.append(f"{FIELD_NAMES.get(path, path)}: было {old}, стало {value} ({why})")
        else:
            notes.append(f"{FIELD_NAMES.get(path, path)}: дополнено {value} ({why})")

    for p in paths:
        status, by, alt = _judge(p, data, src, text)
        value = get_path(data, p)
        # контрольные цифры решают спор сами: у ИИ не сходятся, у алгоритма сходятся, отличие в паре цифр
        if status == CONFLICT and _valid(p, alt) and not _valid(p, value) and (not value or _distance(value, alt) <= 3):
            fix(p, alt, "контрольные цифры сходятся у алгоритма")
            status, by, alt = OK, ["алгоритм", "контрольные цифры"], None
        checks[p] = {"status": status, "by": by, "alt": alt}
    if "seller.bik" in checks and checks["seller.bik"]["status"] != OK:   # ИИК мог исправиться выше
        status, by, alt = _judge("seller.bik", data, src, text)
        checks["seller.bik"] = {"status": status, "by": by, "alt": alt}

    todo = [p for p, c in checks.items() if c["status"] != OK and p in llm.REREAD]
    if todo:
        try:
            again = llm.reread(text, images, todo)
        except llm.AIUnavailable:
            raise
        except llm.AIError:
            again = {}
        for p in todo:
            c = checks[p]
            if not again.get(p):
                continue
            v2, v1 = _second(p, again[p]), get_path(data, p)
            c["second"] = v2
            if c["alt"] and _norm(p, v2) == _norm(p, c["alt"]):
                fix(p, c["alt"], "алгоритм и второе чтение совпали")
                c.update(status=OK, by=["алгоритм", "второе чтение"], alt=None)
            elif c["status"] == DOUBT and c["by"] != [SIDES] and v1 and _norm(p, v2) == _norm(p, v1):
                # два чтения одной моделью ошибаются одинаково, поэтому нужна ещё независимая опора
                if _valid(p, v1):
                    c.update(status=OK, by=["два чтения", "контрольные цифры"])
                elif p == "total" and _lines_match(data):
                    c.update(status=OK, by=["два чтения", "сумма строк"])
    for p, c in checks.items():
        c["value"] = get_path(data, p)
    return checks, notes


def registry_party(kind: str, data: dict) -> str:
    return kz.digits((data.get("seller" if kind in INCOMING else "buyer") or {}).get("bin"))


def light(kind: str, data: dict, issues: list[dict], checks: dict, meta: dict) -> dict:
    """Светофор: {"color", "reasons"}. Зелёный — можно в 1С, жёлтый — посмотреть, красный — ошибка."""
    from . import learn, registry
    red = [i["text"] for i in issues if i["level"] == "error"]
    if meta.get("conf", 100) < 35 and not data.get("_edited"):
        red.append(f"Скан почти не читается (качество {meta['conf']} из 100)")
    if red:
        return {"color": "red", "reasons": red}
    yellow = [i["text"] for i in issues if i["level"] == "warning"]
    if not data.get("_edited"):     # поля, которые сохранил человек, он уже проверил
        yellow += list(meta.get("notes") or [])
        if meta.get("conf", 100) < 60:
            yellow.append(f"Плохое качество скана ({meta['conf']} из 100)")
        for p in critical(kind):
            c = checks.get(p) or {"status": DOUBT}
            if c["status"] == OK:
                continue
            name = FIELD_NAMES.get(p, p).capitalize()
            if c.get("by") == [SIDES]:
                yellow.append(f"{name}: похоже, поставщик и покупатель перепутаны местами")
                continue
            yellow.append(f"{name}: {config.AI_NAME} прочитал «{get_path(data, p)}», алгоритм «{c['alt']}»" if c.get("alt")
                          else f"{name}: «{get_path(data, p)}» прочитал только {config.AI_NAME}, подтверждения нет")
        for p in learn.shaky(registry_party(kind, data)) & set(critical(kind)):
            yellow.append(f"{FIELD_NAMES.get(p, p).capitalize()}: недавно бухгалтер исправлял это поле у этого контрагента, проверьте")
    if not db.get_setting("company").get("bin"):
        yellow.append("Не указан БИН нашей компании (Настройки → Компания)")
    bin_ = registry_party(kind, data)
    if bin_ and not db.catalog_party(bin_) and not learn.known_party(bin_) and (registry.cached(bin_) or {}).get("state") != "ok":
        yellow.append("Контрагент не подтверждён: его нет в справочнике 1С, в госреестре и среди уже проверенных вами")
    if kind == "invoice_in":
        used = learn.accounts(bin_)
        iik = data["seller"].get("iik")
        if used and iik and iik not in used:
            yellow.append("Новый счёт (ИИК) у этого поставщика: раньше вы одобряли другой. Уточните у поставщика, не подменены ли реквизиты")
    return {"color": "yellow" if yellow else "green", "reasons": list(dict.fromkeys(yellow))}
