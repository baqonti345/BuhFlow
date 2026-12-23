"""Казахстанские реквизиты: проверка БИН/ИИН, ИИК, БИК, КБе, КНП; сумма прописью."""
import re
from decimal import ROUND_HALF_UP, Decimal

# Ставки НДС: 16% базовая с 2026 г., 12% — документы до 2026 г., 10%/5%/0% — льготные
VAT_RATES = (16, 12, 10, 5, 0)


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def check_bin(value) -> bool:
    """Контрольный разряд БИН/ИИН (12 цифр)."""
    d = digits(value)
    if len(d) != 12:
        return False
    n = [int(c) for c in d]
    w1 = list(range(1, 12))
    s = sum(a * b for a, b in zip(n[:11], w1)) % 11
    if s == 10:
        w2 = [3, 4, 5, 6, 7, 8, 9, 10, 11, 1, 2]
        s = sum(a * b for a, b in zip(n[:11], w2)) % 11
        if s == 10:
            return False
    return s == n[11]


def normalize_iik(value) -> str:
    return re.sub(r"[\s-]", "", str(value or "")).upper()


def iik_format_ok(value) -> bool:
    """Формат ИИК верный (KZ + 18 символов), без проверки контрольных цифр."""
    return bool(re.fullmatch(r"KZ\d{2}[0-9A-Z]{16}", normalize_iik(value)))


def check_iik(value) -> bool:
    """ИИК (IBAN Казахстана): KZ + 2 контрольные цифры + 16 символов, проверка по модулю 97."""
    s = normalize_iik(value)
    if not re.fullmatch(r"KZ\d{2}[0-9A-Z]{16}", s):
        return False
    rearranged = s[4:] + s[:4]
    num = "".join(str(int(c, 36)) for c in rearranged)
    return int(num) % 97 == 1


def check_bik(value) -> bool:
    return bool(re.fullmatch(r"[A-Z]{4}KZ[A-Z0-9]{2}", str(value or "").strip().upper()))


def check_kbe(value) -> bool:
    return bool(re.fullmatch(r"[12][1-9]", str(value or "").strip()))


def check_knp(value) -> bool:
    return bool(re.fullmatch(r"\d{3}", str(value or "").strip()))


def money(x) -> Decimal:
    return Decimal(str(x or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ---------- банки ----------

# Код банка (позиции 5–7 в ИИК) → БИК. Справочник БИК РК, Нацбанк, сверено 2026-12-22:
# https://nationalbank.kz/ru/page/spravochnik-bik-rk-ps
BANKS = {
    "949": "ATYNKZKA", "913": "BKCHKZKA", "914": "BRKEKZKA", "722": "CASPKZKA", "766": "CEDUKZKA",
    "832": "CITIKZKA", "907": "DVKAKZKA", "700": "EABRKZKA", "948": "EURIKZKA", "009": "GCVPKZ2A",
    "972": "HCSKKZKA", "246": "HLALKZKZ", "601": "HSBKKZKX", "930": "ICBKKZKX", "550": "INEARUMM",
    "886": "INLMKZKA", "965": "IRTYKZKA", "715": "KCCJKZKK", "856": "KCJBKZKX", "927": "KICEKZKX",
    "821": "KINCKZKA", "070": "KKMFKZ2A", "719": "KMFBKZKK", "563": "KPSTKZKA", "551": "KSNVKZKA",
    "885": "KZIBKZKA", "724": "MOKFKZKA", "125": "NBRKKZKX", "849": "NURSKZKX", "435": "SHBKKZKA",
    "998": "TSESKZKA", "432": "VTBAKZKZ", "896": "ZAJSKZ22",
}


def bik_by_iik(iik) -> str:
    """БИК банка по номеру счёта. Пусто, если код банка в справочнике не найден."""
    s = normalize_iik(iik)
    return BANKS.get(s[4:7], "") if iik_format_ok(s) else ""


def is_legal_entity(bin_) -> bool:
    """БИН юрлица или филиала: пятая цифра 4 или 5. У ИИН там дата рождения (0–3), 6 — ИП с БИН."""
    d = digits(bin_)
    return len(d) == 12 and d[4] in "45"


# ---------- сумма прописью ----------

_UNITS = {
    "m": ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"],
    "f": ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"],
}
_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
          "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят",
         "восемьдесят", "девяносто"]
_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот",
             "восемьсот", "девятьсот"]
# (род, формы: 1, 2-4, 5+)
_ORDERS = [
    ("m", ("", "", "")),
    ("f", ("тысяча", "тысячи", "тысяч")),
    ("m", ("миллион", "миллиона", "миллионов")),
    ("m", ("миллиард", "миллиарда", "миллиардов")),
    ("m", ("триллион", "триллиона", "триллионов")),
]


def plural(n: int, forms: tuple[str, str, str]) -> str:
    n = abs(n) % 100
    if 11 <= n <= 19:
        return forms[2]
    n %= 10
    if n == 1:
        return forms[0]
    if 2 <= n <= 4:
        return forms[1]
    return forms[2]


def _triad(n: int, gender: str) -> list[str]:
    words = [_HUNDREDS[n // 100]]
    rest = n % 100
    if 10 <= rest <= 19:
        words.append(_TEENS[rest - 10])
    else:
        words += [_TENS[rest // 10], _UNITS[gender][rest % 10]]
    return [w for w in words if w]


def number_words(n: int, gender: str = "m") -> str:
    if n == 0:
        return "ноль"
    parts, order = [], 0
    while n > 0:
        tri = n % 1000
        if tri:
            g, forms = _ORDERS[order]
            words = _triad(tri, gender if order == 0 else g)
            if order:
                words.append(plural(tri, forms))
            parts = words + parts
        n //= 1000
        order += 1
    return " ".join(parts)


def amount_in_words(amount, currency: str = "KZT") -> str:
    """1234.5 → «Одна тысяча двести тридцать четыре тенге 50 тиын»."""
    value = money(amount)
    whole = int(value)
    cents = int((value - whole) * 100)
    if currency == "KZT":
        text = f"{number_words(whole)} тенге {cents:02d} тиын"
    elif currency == "RUB":
        text = f"{number_words(whole)} {plural(whole, ('рубль', 'рубля', 'рублей'))} {cents:02d} коп."
    else:
        text = f"{number_words(whole)} {currency} {cents:02d}"
    return text[0].upper() + text[1:]


_WORD_VALUES = {w: i for g in _UNITS.values() for i, w in enumerate(g) if w}
_WORD_VALUES.update({w: 10 + i for i, w in enumerate(_TEENS)})
_WORD_VALUES.update({w: i * 10 for i, w in enumerate(_TENS) if w})
_WORD_VALUES.update({w: i * 100 for i, w in enumerate(_HUNDREDS) if w})
_ORDER_VALUES = {f: 1000 ** i for i, (_, forms) in enumerate(_ORDERS) for f in forms if f}


def words_to_amount(text: str) -> float | None:
    """«Тридцать четыре тысячи тенге 00 тиын» → 34000.0. Незнакомое слово начинает счёт заново,
    поэтому результат годится только для подтверждения суммы, но не для спора с ней."""
    m = re.search(r"([а-яё\s]+?)\s*(?:тенге|тг)\b\.?\s*,?\s*(\d{2})?", (text or "").lower())
    if not m:
        return None
    total = part = 0
    seen = False
    for w in m[1].split():
        if w in _WORD_VALUES:
            part += _WORD_VALUES[w]
            seen = True
        elif w in _ORDER_VALUES:
            total += (part or 1) * _ORDER_VALUES[w]
            part = 0
            seen = True
        elif w == "ноль":
            seen = True
        else:
            total = part = 0
            seen = False
    return total + part + int(m[2] or 0) / 100 if seen else None
