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
