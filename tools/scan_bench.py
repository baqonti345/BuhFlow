"""Проверка деления пачки и светофора на искусственных сканах с заранее известными ответами.

    python -m tools.scan_bench            # 150 страниц
    python -m tools.scan_bench 60 7       # 60 страниц, другой набор случайных данных

Сканы настоящие (картинки с наклоном, шумом, размытием, перевёрнутыми страницами), Tesseract настоящий.
ИИ здесь НЕ настоящий: вместо модели подставляются правильные ответы, в которые намеренно внесены
ошибки. Поэтому числа показывают, ловит ли программа ошибки ИИ, а не насколько хороша сама модель.
"""
import json
import os
import random
import re
import sys
import tempfile
import time
from io import BytesIO

if __name__ == "__main__":
    os.environ["BUH_DATA_DIR"] = tempfile.mkdtemp()
    os.environ["BUH_WORKER"] = "0"

from PIL import Image, ImageFilter  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.pagesizes import A4, landscape  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle  # noqa: E402

from app import batch, crosscheck, db, invoice_pdf, kz, llm, mail, ocr, pipeline  # noqa: E402
from app.schema import normalize  # noqa: E402

NAMES = ["Астана Снаб", "Береке Сервис", "Жетісу Логистик", "Каспий Строй", "Медина Трейд", "Нур Электро",
         "Отрар Маркет", "Сапа Групп", "Тулпар Авто", "Шымкент Пром"]
GOODS = ["Бумага офисная А4", "Картридж для принтера", "Кабель ВВГ 3х2,5", "Стул офисный", "Услуги доставки",
         "Обслуживание компьютеров", "Аренда помещения", "Моющее средство", "Перчатки рабочие", "Светильник LED"]


def make_bin(rnd: random.Random) -> str:
    while True:
        p = f"{rnd.randint(5, 24):02d}{rnd.randint(1, 12):02d}4{rnd.choice('01')}{rnd.randint(0, 99999):05d}"
        for d in "0123456789":
            if kz.check_bin(p + d):
                return p + d


def make_iik(rnd: random.Random, code: str) -> str:
    acc = "".join(rnd.choice("0123456789") for _ in range(13))
    num = "".join(str(int(c, 36)) for c in code + acc + "KZ00")
    return f"KZ{98 - int(num) % 97:02d}{code}{acc}"


def _table(rows, widths, size=8):
    st = ParagraphStyle("s", fontName="DV", fontSize=size, leading=size * 1.25)
    t = Table([[Paragraph(str(c), st) for c in r] for r in rows], colWidths=[w * mm for w in widths], repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    return t


def _pdf(el, land=False) -> bytes:
    buf = BytesIO()
    SimpleDocTemplate(buf, pagesize=landscape(A4) if land else A4, leftMargin=12 * mm, rightMargin=12 * mm,
                      topMargin=12 * mm, bottomMargin=12 * mm).build(el)
    return buf.getvalue()


def build(kind: str, d: dict) -> bytes:
    if kind == "invoice":
        return invoice_pdf.build(d, {"director": "Ахметов А.А."})
    invoice_pdf._register()
    P = lambda t, size=9, b=False: Paragraph(t, ParagraphStyle("p", fontName="DVB" if b else "DV", fontSize=size, leading=size * 1.3))  # noqa: E731
    s, b, m = d["seller"], d["buyer"], invoice_pdf.money
    day = ".".join(reversed(d["date"].split("-")))
    if kind == "sf":
        rows = [["№", "Наименование", "Ед.", "Кол-во", "Цена без НДС", "Стоимость без НДС", "НДС", "Стоимость с НДС"]]
        rows += [[i, l["name"], l["unit"], l["qty"], m(l["price"]), m(l["amount"]), m(l["vat_amount"]),
                  m(l["amount"] + l["vat_amount"])] for i, l in enumerate(d["lines"], 1)]
        rows.append(["", "Всего по счету", "", "", "", m(d["total"] - d["vat_amount"]), m(d["vat_amount"]), m(d["total"])])
        return _pdf([P(f"СЧЕТ-ФАКТУРА № {d['number']} от {day}", 13, True), Spacer(1, 4 * mm),
                     P(f"Дата совершения оборота: {day}"), P(f"Поставщик: {s['name']}"), P(f"БИН поставщика: {s['bin']}"),
                     P(f"ИИК поставщика: {s['iik']} в банке, БИК {s['bik']}"), P(f"Получатель: {b['name']}"),
                     P(f"БИН получателя: {b['bin']}"), Spacer(1, 4 * mm), _table(rows, [8, 70, 14, 18, 30, 35, 30, 35])], True)
    if kind == "avr":
        rows = [["№", "Наименование работ (услуг)", "Дата", "Ед.", "Кол-во", "Цена", "Стоимость"]]
        rows += [[i, l["name"], day, l["unit"], l["qty"], m(l["price"]), m(l["amount"])] for i, l in enumerate(d["lines"], 1)]
        rows.append(["", "Итого", "", "", "", "", m(d["total"])])
        return _pdf([P("Приложение 50 к приказу Министра финансов Республики Казахстан", 7), P("Форма Р-1", 8), Spacer(1, 3 * mm),
                     _table([["Заказчик", b["name"], "ИИН/БИН", b["bin"]], ["Исполнитель", s["name"], "ИИН/БИН", s["bin"]]],
                            [28, 150, 25, 45]), P("Договор (контракт) № 12 от 10.01.2026"), Spacer(1, 3 * mm),
                     _table([["Номер документа", "Дата составления"], [d["number"], day]], [40, 40]), Spacer(1, 3 * mm),
                     P("АКТ ВЫПОЛНЕННЫХ РАБОТ (ОКАЗАННЫХ УСЛУГ)", 12, True), Spacer(1, 3 * mm),
                     _table(rows, [8, 100, 25, 16, 20, 35, 40]), Spacer(1, 6 * mm), P("Сдал (Исполнитель) ____________   Принял (Заказчик) ____________")], True)
    if kind == "waybill":
        rows = [["№", "Наименование", "Номенкл. номер", "Ед.", "Подлежит отпуску", "Отпущено", "Цена", "Сумма с НДС", "Сумма НДС"]]
        rows += [[i, l["name"], 1000 + i, l["unit"], l["qty"], l["qty"], m(l["price"]), m(l["amount"]), m(l["vat_amount"])]
                 for i, l in enumerate(d["lines"], 1)]
        rows.append(["", "Итого", "", "", "", "", "", m(d["total"]), m(d["vat_amount"])])
        return _pdf([P("Форма З-2", 8), P(f"Организация (индивидуальный предприниматель): {s['name']}   ИИН/БИН {s['bin']}"), Spacer(1, 3 * mm),
                     _table([["Номер документа", "Дата составления"], [d["number"], day]], [40, 40]), Spacer(1, 3 * mm),
                     P("НАКЛАДНАЯ НА ОТПУСК ЗАПАСОВ НА СТОРОНУ", 12, True), Spacer(1, 3 * mm),
                     P(f"Организация - получатель: {b['name']}   ИИН/БИН {b['bin']}"), Spacer(1, 3 * mm),
                     _table(rows, [8, 70, 22, 14, 24, 22, 30, 35, 30])], True)
    return _pdf([P(f"ДОВЕРЕННОСТЬ № {d['number']}", 13, True), P(f"Дата выдачи {day}"),
                 P(f"{b['name']}, БИН {b['bin']}, доверяет получить от {s['name']} материальные ценности по перечню. " * 6)])


def scan(img: Image.Image, rnd: random.Random, bad: bool = False) -> Image.Image:
    """Делает из чистой страницы скан: наклон, размытие, шум, серый фон."""
    img = img.convert("L").rotate(rnd.uniform(-1.2, 1.2), fillcolor=255, resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(1.5 if bad else rnd.uniform(0.3, 0.8)))
    noise = Image.effect_noise(img.size, 60 if bad else rnd.uniform(8, 25))
    return Image.blend(img, noise, 0.30 if bad else 0.10)


def make_pack(pages: int, seed: int, our: dict, out: str) -> list[dict]:
    import pypdfium2 as pdfium
    rnd = random.Random(seed)
    frames, truth, codes = [], [], [c for c in kz.BANKS if c in ("601", "722", "856", "965", "998", "948")]
    while len(frames) < pages:
        kind = rnd.choices(["invoice", "sf", "avr", "waybill", "other"], [35, 25, 18, 18, 4])[0]
        code = rnd.choice(codes)
        party = {"name": f"ТОО «{rnd.choice(NAMES)}»", "bin": make_bin(rnd), "iik": make_iik(rnd, code),
                 "bik": kz.BANKS[code], "bank": "АО «Банк»", "kbe": "17", "address": "г. Алматы, ул. Абая, 10"}
        n = rnd.randint(28, 45) if rnd.random() < 0.2 else rnd.randint(1, 7)
        lines = []
        for _ in range(n):
            q, p = rnd.randint(1, 40), rnd.randint(300, 90000)
            vat = q * p * 16 / 100 if kind == "sf" else q * p * 16 / 116
            lines.append({"name": rnd.choice(GOODS), "qty": q, "unit": "шт", "price": p, "amount": q * p, "vat_amount": round(vat, 2)})
        vat = round(sum(l["vat_amount"] for l in lines), 2)
        total = sum(l["amount"] for l in lines) + (vat if kind == "sf" else 0)
        d = normalize({"doc_type": kind, "number": rnd.choice(["{}", "А-{}", "{}/26", "00000{}"]).format(rnd.randint(1, 9999)),
                       "date": f"2026-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}", "seller": party, "buyer": our,
                       "lines": lines, "total": round(total, 2), "vat_amount": vat, "vat_rate": 16, "knp": "710",
                       "prices_include_vat": kind != "sf"})
        pdf = pdfium.PdfDocument(build(kind, d))
        bad = rnd.random() < 0.04
        first = len(frames) + 1
        for i in range(len(pdf)):
            img = scan(pdf[i].render(scale=200 / 72).to_pil(), rnd, bad)
            if rnd.random() < 0.05:
                img = img.rotate(180)
            frames.append(img)
        truth.append({"kind": kind, "data": d, "pages": list(range(first, len(frames) + 1)), "bad": bad})
        if rnd.random() < 0.08:
            frames.append(scan(Image.new("L", (1650, 2330), 255), rnd))     # пустой разделитель
    frames[0].save(out, format="PDF", save_all=True, append_images=frames[1:], resolution=200, quality=60)
    return truth


def spoil(rnd: random.Random, d: dict) -> tuple[dict, list[str]]:
    """Ошибается как модель: путает похожие цифры в одном из главных полей."""
    d, wrong = json.loads(json.dumps(d)), []
    pairs = {"3": "8", "8": "3", "1": "7", "7": "1", "0": "6", "6": "0", "5": "6", "9": "4", "4": "9", "2": "7"}

    def flip(s):
        idx = [i for i, c in enumerate(s) if c in pairs]
        i = rnd.choice(idx)
        return s[:i] + pairs[s[i]] + s[i + 1:]
    for path in ("number", "date", "seller.bin", "seller.iik", "total"):
        if rnd.random() < 0.10:
            if path == "date":
                d["date"] = d["date"][:-2] + f"{int(d['date'][-2:]) % 28 + 1:02d}"
            elif path == "total":
                d["total"] = round(d["total"] + 1000, 2)
            elif path == "number":
                d["number"] = flip(d["number"])
            else:
                s, k = path.split(".")
                d[s][k] = flip(d[s][k])
            wrong.append(path)
    return d, wrong


def main() -> None:
    pages = int(sys.argv[1]) if len(sys.argv) > 1 else 150
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    db.init()
    rnd = random.Random(seed + 1000)
    our = {"name": "ТОО «Наша Компания»", "bin": make_bin(random.Random(99)), "iik": "", "bik": "", "address": "г. Алматы"}
    db.set_setting("company", {**db.get_setting("company"), "name": our["name"], "bin": our["bin"]})
    path = mail.save_file(b"", "pachka.pdf")
    truth = make_pack(pages, seed, our, str(path))
    # поставщики «есть в 1С», иначе ни один документ не станет зелёным
    db.replace_catalog("party", [{"key": t["data"]["seller"]["bin"], "name": t["data"]["seller"]["name"],
                                  "bin": t["data"]["seller"]["bin"], "accounts": [{"iik": t["data"]["seller"]["iik"]}]} for t in truth])
    n_pages = batch._count_pages([{"path": str(path)}])
    print(f"Пачка: {n_pages} страниц, {len(truth)} документов, {path.stat().st_size / 1e6:.0f} МБ")

    llm.set_mock(lambda task, text: {})        # деление проверяем без ИИ
    asked = [0]

    def classify(task, text):
        asked[0] += 1
        raise llm.AIError("в проверке деления ИИ отключён")
    llm.set_mock(classify)
    t0 = time.time()
    batch.add([{"name": "pachka.pdf", "path": str(path)}], "проверка")
    batch.process(db.take_batch())
    sec = time.time() - t0
    docs = [db.get_document(d["id"]) for d in reversed(db.list_documents(limit=2000))]
    got = {tuple(d["ocr"].get("pages", [])): d for d in docs}
    exact = [t for t in truth if tuple(t["pages"]) in got]
    kinds = [t for t in exact if got[tuple(t["pages"])]["ocr"]["doc_type"] == t["kind"]]
    print(f"Деление: {sec:.0f} с ({sec / n_pages:.1f} с на страницу). Границы верны у {len(exact)} из {len(truth)}, "
          f"вид верен у {len(kinds)}. Вопросов к ИИ по страницам: {asked[0]}")
    for t in truth:
        if t not in exact:
            print("  граница:", t["kind"], t["pages"], "плохой скан" if t["bad"] else "")
    known = {tuple(p) for p in (t["pages"] for t in truth)}
    for k, d in got.items():
        if k not in known:
            print("  получилось:", k, d["ocr"].get("doc_type"), d["ocr"].get("why"), d["ocr"].get("notes"))

    stats = {"green": 0, "yellow": 0, "red": 0}
    ai_wrong = fixed = missed = reread = 0
    why: dict[str, int] = {}
    for t in exact:
        doc = got[tuple(t["pages"])]
        first, wrong = spoil(rnd, t["data"])
        second, _ = spoil(rnd, t["data"])

        def ai(task, text, first=first, second=second):
            nonlocal reread
            if task == "recognize":
                return first
            reread += 1
            return {"number": second["number"], "date": second["date"], "total": second["total"],
                    "seller.bin": second["seller"]["bin"], "buyer.bin": second["buyer"]["bin"],
                    "seller.iik": second["seller"]["iik"], "seller.bik": second["seller"]["bik"]}
        llm.set_mock(ai)
        pipeline.process(doc)
        r = db.get_document(doc["id"])
        stats[r["light"]] += 1
        if t["kind"] == "other":
            continue
        bad = [p for p in crosscheck.critical(r["kind"]) if crosscheck.get_path(r["data"], p) != crosscheck.get_path(t["data"], p)]
        ai_wrong += bool(set(wrong) & set(crosscheck.critical(r["kind"])))
        fixed += bool(wrong) and not bad
        if bad and r["light"] == "green":
            missed += 1
            print("  ЗЕЛЁНЫЙ С ОШИБКОЙ:", t["kind"], t["pages"], bad, [crosscheck.get_path(r["data"], p) for p in bad],
                  [crosscheck.get_path(t["data"], p) for p in bad])
        if not wrong and r["light"] != "green":
            for x in r["checks"]["reasons"]:
                x = re.sub(r"[«„].*?[»“]|\d+", "…", x)[:80]
                why[x] = why.get(x, 0) + 1
    llm.set_mock(None)
    print(f"Светофор: зелёных {stats['green']}, жёлтых {stats['yellow']}, красных {stats['red']}")
    print(f"ИИ ошибся в главных полях у {ai_wrong} документов, исправлено полностью {fixed}, "
          f"прошло в зелёные с ошибкой: {missed}. Повторных чтений: {reread}")
    if why:
        print("Почему не зелёные, хотя ИИ не ошибся:")
        for k, v in sorted(why.items(), key=lambda x: -x[1])[:12]:
            print(f"  {v}× {k}")
    if not ocr.available():
        print(ocr.status()["message"])


if __name__ == "__main__":
    main()
