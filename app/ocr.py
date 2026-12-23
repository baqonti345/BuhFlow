"""Чтение сканов без ИИ: Tesseract превращает картинку страницы в текст.

Это первый, быстрый слой: по его тексту алгоритм делит пачку на документы и сверяет то,
что прочитал ИИ. Без Tesseract программа работает, но страницы разбирает только ИИ.
"""
import csv
import glob
import io
import os
import re
import shutil
import subprocess
import threading
from functools import lru_cache
from pathlib import Path

from . import config

LANGS = ("rus", "kaz", "eng")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
OCR_DPI = 240
MAX_SIDE = 3600
LOW_CONF = 60       # ниже — пробуем повернуть страницу
_pdf_lock = threading.Lock()   # pdfium не потокобезопасен


@lru_cache(maxsize=1)
def find_exe() -> str:
    env = os.environ.get("BUH_TESSERACT", "")
    if env and Path(env).exists():
        return env
    roots = [config.BASE_DIR, *list(config.BASE_DIR.parents)[:3]]
    found = [str(r / "tesseract" / "tesseract.exe") for r in roots]
    for var in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            found += glob.glob(os.path.join(base, "Tesseract-OCR", "tesseract.exe"))
            found += glob.glob(os.path.join(base, "Programs", "Tesseract-OCR", "tesseract.exe"))
    return next((f for f in found if Path(f).exists()), "") or shutil.which("tesseract") or ""


@lru_cache(maxsize=1)
def languages() -> tuple[str, ...]:
    exe = find_exe()
    if not exe:
        return ()
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, timeout=20, creationflags=NO_WINDOW)
        have = set((out.stdout + out.stderr).decode("utf-8", "ignore").split())
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(x for x in LANGS if x in have)


def available() -> bool:
    return "rus" in languages()


def status() -> dict:
    if not find_exe():
        return {"ok": False, "message": "Tesseract не найден. Без него сканы делит и читает только ИИ: "
                                        "это медленнее, и зелёных документов почти не будет"}
    langs = languages()
    if "rus" not in langs:
        return {"ok": False, "message": "Tesseract найден, но без русского языка. Переустановите его, отметив "
                                        "Russian и Kazakh в списке языков"}
    note = "" if "kaz" in langs else ". Казахский язык не установлен"
    return {"ok": True, "message": "Tesseract работает, языки: " + ", ".join(langs) + note}


def reset_cache() -> None:
    find_exe.cache_clear()
    languages.cache_clear()


def _run(args: list[str], png: bytes) -> str:
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}  # страницы читаем параллельно, каждую в один поток
    r = subprocess.run([find_exe(), "stdin", "stdout", *args], input=png, capture_output=True,
                       timeout=180, creationflags=NO_WINDOW, env=env)
    return r.stdout.decode("utf-8", "ignore")


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(OCR_DPI, OCR_DPI))
    return buf.getvalue()


def _rows(words: list[tuple]) -> str:
    """words: (середина по высоте, левый край, высота, правый край, текст).

    Собирает строки по высоте на странице: так ячейки одной строки таблицы остаются вместе.
    Большой промежуток — граница ячейки, там два пробела: иначе «25 900.00» склеится из двух чисел."""
    lines: list[dict] = []
    for y, x, h, x2, w in sorted(words):
        for line in lines[-6:]:
            if abs(line["y"] - y) <= max(8, 0.5 * min(h, line["h"])):
                line["w"].append((x, x2, w))
                line["y"] = 0.7 * line["y"] + 0.3 * y      # строка может идти с лёгким наклоном
                break
        else:
            lines.append({"y": y, "h": h, "w": [(x, x2, w)]})

    def join(line) -> str:
        out, prev = "", None
        for x, x2, w in sorted(line["w"]):
            out += ("" if prev is None else "  " if x - prev > 0.9 * line["h"] else " ") + w
            prev = x2
        return out
    return "\n".join(join(line) for line in lines)


def digital_text(pdf, index: int) -> str:
    """Текст страницы PDF строками, как их видит человек. Обычное извлечение рвёт таблицы по ячейкам."""
    with _pdf_lock:
        page = pdf[index]
        tp = page.get_textpage()
        words = []
        for i in range(tp.count_rects()):
            left, bottom, right, top = tp.get_rect(i)
            t = " ".join(tp.get_text_bounded(left, bottom, right, top).split())
            if t:
                words.append((-(top + bottom) / 2, left, top - bottom, right, t))
        tp.close()
        page.close()
    return _rows(words)


def _read(img) -> tuple[str, float]:
    # psm 3: Tesseract сам находит таблицы и не путает рамки с буквами
    tsv = _run(["-l", "+".join(languages()), "--psm", "3", "tsv"], _png(img))
    words, weight, total = [], 0, 0.0
    for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        word = (r.get("text") or "").strip()
        try:
            conf = float(r["conf"])
        except (TypeError, ValueError):
            continue
        if not word or conf < 0:
            continue
        words.append((int(r["top"]) + int(r["height"]) / 2, int(r["left"]), int(r["height"]), int(r["left"]) + int(r["width"]), word))
        total += conf * len(word)
        weight += len(word)
    return _rows(words), (total / weight if weight else 0.0)


def is_blank(img) -> bool:
    """Пустая страница: тёмных точек меньше 0,1 %."""
    small = img.convert("L")
    small.thumbnail((400, 400))
    hist = small.histogram()
    return sum(hist[:140]) / max(1, sum(hist)) < 0.001


def read_image(img) -> dict:
    """{text, conf, rotate, blank}. rotate — на сколько градусов повернуть страницу, чтобы её читать."""
    img = img.convert("L")
    if is_blank(img):
        return {"text": "", "conf": 0, "rotate": 0, "blank": True}
    if not available():
        return {"text": "", "conf": 0, "rotate": 0, "blank": False}
    text, conf = _read(img)
    rotate = 0
    if conf < LOW_CONF:
        m = re.search(r"Rotate:\s*(\d+)", _run(["-l", "osd", "--psm", "0"], _png(img)))
        angles = [int(m[1])] if m and int(m[1]) else [180, 90, 270]
        for a in angles:
            t2, c2 = _read(img.rotate(-a, expand=True, fillcolor=255))
            if c2 > conf + 10:
                text, conf, rotate = t2, c2, a
                break
    return {"text": text, "conf": round(conf), "rotate": rotate, "blank": False}


def render(pdf, index: int, dpi: int = OCR_DPI):
    """Страница PDF → картинка (под замком: pdfium не потокобезопасен)."""
    with _pdf_lock:
        page = pdf[index]
        w, h = page.get_size()
        scale = min(dpi / 72, MAX_SIDE / max(w, h, 1))
        img = page.render(scale=scale).to_pil()
        page.close()
    return img


def open_pdf(path):
    import pypdfium2 as pdfium
    with _pdf_lock:
        return pdfium.PdfDocument(str(path))
