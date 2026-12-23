"""Сканы, сверка, светофор, госреестры и обучение на правках."""
import copy
import json

import httpx
import pytest

# первым: test_all настраивает временную папку данных
from tests.test_all import OUR_BIN, SUPPLIER_BIN, SUPPLIER_INVOICE, client, login, make_bin, make_iik, run_worker
from app import batch, crosscheck, db, fields, kz, learn, llm, registry, worker


IIK = make_iik("601", "KZT5004100100")
OUR_IIK = make_iik("601", "KZT5004100555")


@pytest.fixture(autouse=True)
def clean():
    login()
    client.put("/api/settings/company", json={"name": "ТОО «Наша»", "bin": OUR_BIN, "iik": OUR_IIK, "bik": "HSBKKZKX"})
    client.put("/api/settings/onec", json={"enabled": False})
    yield
    llm.set_mock(None)
    registry._transport = None


def pdf(pages: list[list[str]]) -> bytes:
    from io import BytesIO

    from reportlab.pdfgen import canvas

    from app import invoice_pdf
    invoice_pdf._register()
    buf = BytesIO()
    c = canvas.Canvas(buf)
    for p in pages:
        c.setFont("DV", 10)
        for i, line in enumerate(p):
            c.drawString(40, 800 - i * 16, line)
        c.showPage()
    c.save()
    return buf.getvalue()


def invoice(number: str, bin_: str = SUPPLIER_BIN, iik: str = IIK, bik: str = "HSBKKZKX", total: float = 34000) -> tuple[list[str], dict]:
    data = copy.deepcopy(SUPPLIER_INVOICE)
    data.update(number=number, total=total)
    data["lines"] = [{"name": "Бумага А4", "qty": 1, "unit": "шт", "price": total, "amount": total}]
    data["vat_amount"] = round(total * 16 / 116, 2)
    data["seller"].update(bin=bin_, iik=iik, bik=bik)
    shown = f"{total:,.2f}".replace(",", " ").replace(".", ",")
    text = [f"Счёт на оплату № {number} от 05.03.2026", f"Поставщик: ТОО «Поставщик», БИН {bin_}", f"ИИК {iik}  БИК {bik}",
            f"Покупатель: ТОО «Наша», БИН {OUR_BIN}", f"Бумага А4  1 шт {shown} {shown}", f"Итого к оплате: {shown}"]
    return text, data


def send(pages, answers: dict, name="pachka.pdf") -> list[dict]:
    """Загружает пачку; answers: номер счёта → что «распознал» ИИ."""
    def ai(task, text):
        for number, data in answers.items():
            if f"№ {number} " in text:
                return data if task == "recognize" else {}
        return {}
    llm.set_mock(ai)
    r = client.post("/api/batches", files=[("files", (name, pdf(pages), "application/pdf"))])
    assert r.status_code == 200, r.text
    for _ in range(4):
        run_worker()
    return sorted(client.get(f"/api/documents?batch={r.json()['id']}").json(), key=lambda d: d["id"])


def test_batch_split_and_traffic_light():
    t1, d1 = invoice("9001", total=10100)
    t2, d2 = invoice("9002", total=20200)
    t3, d3 = invoice("9003", total=30300)
    d2 = {**d2, "number": "9802"}                       # ИИ ошибся в номере
    d3 = {**d3, "total": 99999}                         # и в сумме
    docs = send([t1, ["Приложение к счёту: условия поставки товара, срок и порядок приёмки, ответственность сторон"], t2, t3], {"9001": d1, "9002": d2, "9003": d3})
    assert len(docs) == 3 and "1-2" in docs[0]["file_name"]
    assert docs[1]["light"] != "green" and docs[2]["light"] != "green"
    assert any("9802" in x and "9002" in x for x in docs[1]["checks"]["reasons"])


def test_human_fix_teaches_next_documents():
    sup = make_bin("15054000777")
    t, d = invoice("7001", sup, total=11000)
    doc = send([t], {"7001": {**d, "contract": "мусор"}})[0]
    assert doc["light"] == "yellow"                     # контрагент ещё не подтверждён
    assert any("не подтверждён" in x for x in doc["checks"]["reasons"])
    fixed = {**doc["data"], "contract": "15/26"}
    client.put(f"/api/documents/{doc['id']}", json={"kind": doc["kind"], "data": fixed})
    assert client.post(f"/api/documents/{doc['id']}/approve").status_code == 200
    hint = learn.hint([sup], OUR_BIN)
    assert "15/26" in hint and "мусор" in hint and IIK in hint
    assert "7001" not in hint and "11000" not in hint   # чужие номер и сумму модели не показываем
    # следующий чистый счёт того же поставщика проходит сам
    t, d = invoice("7002", sup, total=12000)
    doc = send([t], {"7002": d})[0]
    assert doc["light"] == "green" and doc["status"] == "approved", doc["checks"]["reasons"]
    # тот же поставщик, но другой счёт: возможная подмена реквизитов
    other = make_iik("601", "KZT5004100999")
    t, d = invoice("7003", sup, iik=other, total=13000)
    doc = send([t], {"7003": d})[0]
    assert doc["light"] == "yellow" and any("Новый счёт" in x for x in doc["checks"]["reasons"])


def test_confirmed_but_wrong_field_stays_yellow():
    sup = make_bin("16054000888")
    party = {"name": "ТОО «Б»", "iik": IIK, "bik": "HSBKKZKX"}
    base = {"seller": {**party, "bin": sup}, "buyer": {"name": "", "bin": OUR_BIN}, "lines": [], "number": "1", "date": "2026-03-05",
            "total": 100, "vat_amount": 0, "vat_rate": None, "contract": ""}

    def approve(i, total):
        doc = {"id": 900000 + i, "kind": "invoice_in", "data": {**base, "total": total},
               "checks": {"machine": {"kind": "invoice_in", "data": base}, "fields": {"total": {"status": "ok"}}}}
        return learn.record(doc, "Бухгалтер")
    assert [f["field"] for f in approve(1, 200)] == ["total"]
    assert learn.shaky(sup) == {"total"}
    approve(2, 100), approve(3, 100)
    assert learn.shaky(sup) == {"total"}
    approve(4, 100)
    assert learn.shaky(sup) == set()                    # три документа подряд без правок
    assert client.get("/api/learning").json()["docs"] >= 4


def test_split_rules():
    p = lambda *lines: batch.page_info("\n".join(lines))  # noqa: E731
    long = "Условия поставки товара и порядок расчётов между сторонами по настоящему документу"
    pages = [p("Счёт на оплату № 1 от 01.03.2026", long), p(long, "страница 2 из 2"), batch.page_info("", blank=True),
             p("Счёт-фактура № 5 от 02.03.2026", long)]
    docs = batch.split(pages)
    assert [d["pages"] for d in docs] == [[0, 1], [3]]
    assert [d["doc_type"] for d in docs] == ["invoice", "sf"]


def test_ai_down_returns_batch_to_queue():
    def down(task, text):
        raise llm.AIUnavailable("нет связи")
    llm.set_mock(down)
    t, d = invoice("6001")
    r = client.post("/api/batches", files=[("files", ("a.pdf", pdf([t]), "application/pdf"))])
    run_worker(), run_worker()
    doc = client.get(f"/api/documents?batch={r.json()['id']}").json()[0]
    assert doc["status"] == "new"
    worker._ai_pause[0] = 0
    db.update_document(doc["id"], status="rejected")


def test_registry():
    bad = make_bin("12034000999")

    def answer(req: httpx.Request):
        assert "Поставщик" not in str(req.url)          # наружу уходит только БИН
        b = bad if bad in str(req.url) else SUPPLIER_BIN
        return httpx.Response(200, json=[{"bin": b, "nameru": 'ТОО "Поставщик"', "statusru": "Ликвидирован" if b == bad else "Зарегистрирован"}])
    registry._transport = httpx.MockTransport(answer)
    client.put("/api/settings/registry", json={"egov_enabled": True, "egov_key": "k"})
    try:
        t, d = invoice("5001", bad, total=15000)
        doc = send([t], {"5001": d})[0]
        assert doc["light"] != "green" and any("ликвидирован" in x.lower() for x in doc["checks"]["reasons"])
    finally:
        client.put("/api/settings/registry", json={"egov_enabled": False})
    assert client.get("/api/settings").json()["registry"]["egov_key"] != "k"


def test_iik_bank_and_words():
    assert kz.bik_by_iik(IIK) and fields.extract("Итого к оплате: 2 552 170,52")["total"] == 2552170.52
    assert crosscheck.critical("invoice_in") and "seller.iik" not in crosscheck.critical("avr_in")


def test_export_training(tmp_path):
    from tools import export_training
    n = export_training.main(tmp_path)
    rows = [json.loads(x) for x in (tmp_path / "dataset.jsonl").read_text(encoding="utf-8").splitlines()]
    assert n == len(rows) >= 1 and rows[0]["images"] is not None


def test_buyer_account_is_not_supplier_account():
    """ИИ записал поставщику наш счёт: зелёным такой документ быть не может."""
    t, d = invoice("4001", total=16000)
    t[3] += f", ИИК {OUR_IIK}"
    d["seller"]["iik"] = OUR_IIK
    doc = send([t], {"4001": d})[0]
    assert doc["light"] != "green" and doc["checks"]["fields"]["seller.iik"]["alt"] == IIK


def test_iik_misread_by_ocr():
    # так Tesseract прочитал настоящие ИИК на тестовых счетах
    assert fields.iiks("ИИК К7187225000012345678") == ["KZ18722S000012345678"]
    assert fields.iiks("К789601К7Т2233445566") == ["KZ89601KZT2233445566"]
    assert fields.iiks("К789601К7Т2233445567") == []


def test_total_in_words_wins_over_vat_cell():
    assert fields.extract("Итого\n60 000.00\nв том числе НДС 16%\n8 275.86\nВсего на сумму: Шестьдесят тысяч тенге 00 тиын")["total"] == 60000


def test_digital_table_rows_stay_together(tmp_path):
    from io import BytesIO

    from reportlab.pdfgen import canvas

    from app import invoice_pdf, ocr
    invoice_pdf._register()
    buf = BytesIO()
    c = canvas.Canvas(buf)
    c.setFont("DV", 10)
    for x, words in ((40, ["Номер документа", "АВР-45"]), (300, ["Дата составления", "30.11.2026"])):     # по столбцам
        for i, w in enumerate(words):
            c.drawString(x, 800 - i * 20, w)
    c.save()
    f = tmp_path / "t.pdf"
    f.write_bytes(buf.getvalue())
    text = ocr.digital_text(ocr.open_pdf(f), 0)
    assert text.splitlines()[1] == "АВР-45  30.11.2026"
    assert fields.table_header(text) == {"number": "АВР-45", "date": "2026-11-30"}
