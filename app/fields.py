"""Проверка № 1: реквизиты из текста документа алгоритмом, без ИИ.

БИН и ИИК ищутся с проверкой контрольных цифр, поэтому найденное значение почти наверняка верное.
"""
import re

from . import kz

_DIGIT_FIX = str.maketrans("ОOоoЗзIlІ|БбВSs", "000033111166855")
_LAT = str.maketrans("АВЕКМНОРСТХУавекмнорстху", "ABEKMHOPCTXYABEKMHOPCTXY")
_MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
           "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}
_SELLER = re.compile(r"поставщик|продавец|исполнитель|бенефициар|отправитель|получатель плат|подрядчик|жеткізуші|орындаушы", re.I)
_BUYER = re.compile(r"покупател|заказчик|плательщик|грузополучател|организация\W+получател|сатып алушы|тапсырыс", re.I)
# пробел между тысячами при чтении иногда пропадает: «1262 103,00»
MONEY = r"\d{1,6}(?:[ \u00a0]\d{3})+[.,]\d{2}|\d{1,3}(?:[ \u00a0]\d{3})+|\d+[.,]\d{2}|\d{3,}"


def _money(s: str) -> float:
    return float(re.sub(r"[ \u00a0]", "", s).replace(",", "."))


def bins(text: str) -> list[dict]:
    """Все БИН/ИИН с верным контрольным разрядом: [{value, role}], role — seller / buyer / ''."""
    out, seen, role = [], set(), ""
    for line in text.splitlines():
        spots = _spots(line)
        # БИН не бывает частью счёта KZ… и телефона, поэтому границы обязательны
        for m in re.finditer(r"(?<![\w])[\dОOоoЗзIl|Бб](?:[ ]?[\dОOоoЗзIl|Бб]){11}(?![\w])", line):
            raw = m[0]
            if sum(c.isdigit() for c in raw) < 10:
                continue
            v = raw.replace(" ", "").translate(_DIGIT_FIX)
            before = [r for pos, r in spots if pos < m.start()]
            r = before[-1] if before else role
            if kz.check_bin(v) and v not in seen:
                seen.add(v)
                out.append({"value": v, "role": r})
        if spots:
            role = spots[-1][1]
    return out


def iiks(text: str) -> list[str]:
    return [x["value"] for x in accounts(text)]


def _spots(line: str) -> list[tuple]:
    return sorted([(m.start(), "seller") for m in _SELLER.finditer(line)] + [(m.start(), "buyer") for m in _BUYER.finditer(line)])


def _iik(raw: str) -> str:
    """ИИК с верными контрольными цифрами или ''. Чинит только известные ошибки чтения."""
    s = re.sub(r"\s", "", raw).translate(_LAT).upper()
    head = "KZ" + s[2:7].translate(_DIGIT_FIX)   # контрольные цифры и код банка — всегда цифры
    tail = s[7:]
    cands = [head + tail, head + tail.translate(_DIGIT_FIX), head + re.sub(r"^K[72З3]T", "KZT", tail)]
    if head[4:] == "722":       # у Kaspi после кода банка стоит буква S или C
        cands += [head + "S" + tail[1:].translate(_DIGIT_FIX), head + "C" + tail[1:].translate(_DIGIT_FIX)]
    return next((c for c in cands if kz.check_iik(c)), "")


def accounts(text: str) -> list[dict]:
    """ИИК и чьи они: [{value, role}]."""
    out, role = [], ""
    for line in text.splitlines():
        spots = _spots(line)
        for m in re.finditer(r"[KК][ZzЗ27](?:[ ]?[0-9A-ZА-Яa-zа-я]){18}", line):
            v = _iik(m[0])
            before = [r for pos, r in spots if pos < m.start()]
            r = before[-1] if before else role
            if v and v not in [x["value"] for x in out]:
                out.append({"value": v, "role": r})
        if spots:
            role = spots[-1][1]
    return out


def biks(text: str) -> list[str]:
    known = set(kz.BANKS.values())
    words = re.findall(r"(?<!\w)[A-ZА-Я0-9]{8}(?!\w)", text)
    return list(dict.fromkeys(w for w in (x.translate(_LAT) for x in words) if w in known))


def parse_date(s: str) -> str:
    m = re.search(r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})(?!\d)", s)
    if m:
        d, mo, y = int(m[1]), int(m[2]), int(m[3])
    else:
        m = re.search(r"(?<!\d)(\d{1,2})[\"»”'’\s]+([а-я]+)\s+(\d{4})", s.lower())
        if not m:
            return ""
        d, y = int(m[1]), int(m[3])
        mo = next((n for k, n in _MONTHS.items() if m[2].startswith(k)), 0)
    y += 2000 if y < 100 else 0
    return f"{y}-{mo:02d}-{d:02d}" if 1 <= mo <= 12 and 1 <= d <= 31 else ""


def dates(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        for m in re.finditer(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|\d{1,2}[\"»”'’\s]+[А-Яа-я]+\s+\d{4}", line):
            d = parse_date(m[0])
            if d and d not in out:
                out.append(d)
    return out


_NUM = re.compile(r"(?:№|N[oº°]|Ne|Nе|Мо|\bN)\s*[:.]?\s*([0-9A-Za-zА-Яа-я][0-9A-Za-zА-Яа-я/\\_-]*)")


def header(line: str) -> dict:
    """Номер и дата из строки заголовка «… № 145 от 05.03.2026»."""
    m = _NUM.search(line)
    num = m[1] if m and any(c.isdigit() for c in m[1]) else ""
    return {"number": num, "date": parse_date(line)}


def table_header(text: str) -> dict:
    """Номер и дата из таблички «Номер документа | Дата составления» (формы Р-1 и З-2)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.search(r"номер\s+док|дата\s+состав", line, re.I):
            for nxt in lines[i:i + 5]:
                m = re.search(r"([0-9A-Za-zА-Яа-я][\w/\\-]*)\W{1,6}(\d{1,2}[./-]\d{1,2}[./-]\d{4})", nxt)
                if m and any(c.isdigit() for c in m[1]):
                    return {"number": m[1], "date": parse_date(m[2])}
    return {"number": "", "date": ""}


def amounts(text: str) -> set[float]:
    return {round(_money(m), 2) for m in _AMOUNT.findall(text)}


_AMOUNT = re.compile(rf"(?<![\w.,])(?:{MONEY})(?![\w])")


def _only_money(line: str) -> bool:
    return bool(_AMOUNT.search(line)) and not re.search(r"[A-Za-zА-Яа-я]{2,}", _AMOUNT.sub("", line))


def total(text: str) -> float | None:
    """Итог документа: строка «Итого к оплате» / «на сумму» / «Всего» / «Итого»."""
    best = {}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        low = line.lower()
        rank = next((n for n, pat in enumerate((r"к\s+оплате", r"на\s+сумму", r"\bвсего", r"\bитого"))
                     if re.search(pat, low)), None)
        if rank is None or re.search(r"(?:в\s+т\w*\s+числе|сумма)\s+ндс", low):
            continue
        nums = _AMOUNT.findall(line)
        if not nums:    # подпись и числа строки «Итого» при чтении могли попасть на соседние строки
            near = [x for x in lines[max(0, i - 1):i + 2] if _only_money(x)]
            nums = [n for x in near for n in _AMOUNT.findall(x)]
        if nums:
            best[rank] = max(_money(n) for n in nums)
    return best[min(best)] if best else None


def total_words(text: str) -> float | None:
    for m in re.finditer(r"(?:прописью|всего|сумм\w*)?\W*([А-ЯЁа-яё][а-яё\s]+(?:тенге|тг)\W{0,3}(?:\d{2})?)", text):
        v = kz.words_to_amount(m[1])
        if v:
            return v
    return None


def extract(text: str, title_line: str = "") -> dict:
    h = header(title_line) if title_line else {"number": "", "date": ""}
    if not (h["number"] and h["date"]):
        t = table_header(text)
        h = {k: h[k] or t[k] for k in h}
    acc, tot, words = accounts(text), total(text), total_words(text)
    if words and tot != words and words in amounts(text):    # число прописью есть и цифрами: это и есть итог
        tot = words
    return {"bins": bins(text), "iiks": [a["value"] for a in acc], "iik_role": {a["value"]: a["role"] for a in acc}, "biks": biks(text), "number": h["number"], "date": h["date"],
            "dates": dates(text), "total": tot, "total_words": words, "amounts": amounts(text)}


_SAME = str.maketrans("АВЕКМНРСТХУЗОІO", "ABEKMHPCTXY30I0")


def norm_number(s) -> str:
    """Номер для сравнения: без пробелов, регистра и разницы похожих букв."""
    return re.sub(r"[\s№.]", "", str(s or "")).upper().translate(_SAME).lstrip("0")


def has_number(text: str, number) -> bool:
    n = norm_number(number)
    if not n:
        return False
    return any(norm_number(t) == n for t in re.findall(r"[\w/\\-]+", text))
