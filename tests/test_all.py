"""Проверка всей цепочки без настоящих Ollama и 1С. Запуск: python -m pytest tests -q"""
import json
import os
import tempfile
import time
from email.message import EmailMessage

os.environ["BUH_DATA_DIR"] = tempfile.mkdtemp()
os.environ["ADMIN_PASSWORD"] = "secret123"
os.environ["BUH_WORKER"] = "0"

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import db, invoice_pdf, kz, llm, mail, onec, pipeline, schema, validate, worker  # noqa: E402
from app.web import app  # noqa: E402
from tests.fake1c import Fake1C  # noqa: E402


def make_bin(prefix11: str) -> str:
    """Дописывает контрольный разряд к 11 цифрам (для тестовых БИН)."""
    for d in "0123456789":
        if kz.check_bin(prefix11 + d):
            return prefix11 + d
    return make_bin(str(int(prefix11) + 1).zfill(11))


OUR_BIN = make_bin("19054001234")
SUPPLIER_BIN = make_bin("08014000555")
CLIENT_BIN = make_bin("21084002222")
IIK = "KZ86125KZT5004100100"

client = TestClient(app)
client.__enter__()


def login():
    r = client.post("/api/login", json={"username": "admin", "password": "secret123"})
    assert r.status_code == 200


def run_worker():
    """Один проход фоновой обработки."""
    worker.tick()


# ---------- реквизиты ----------

def test_kz_checks():
    assert kz.check_bin(OUR_BIN) and not kz.check_bin(OUR_BIN[:-1] + str((int(OUR_BIN[-1]) + 1) % 10))
    assert kz.check_iik(IIK) and kz.check_iik("kz86 125K ZT50 0410 0100")
    assert not kz.check_iik("KZ86125KZT5004100101")
    assert kz.check_bik("HSBKKZKX") and not kz.check_bik("123")
    assert kz.amount_in_words(1234.5) == "Одна тысяча двести тридцать четыре тенге 50 тиын"
    assert kz.amount_in_words(2_000_001) == "Два миллиона один тенге 00 тиын"
    assert kz.amount_in_words(11) == "Одиннадцать тенге 00 тиын"


def test_setup_company():
    login()
    r = client.put("/api/settings/company", json={"name": "ТОО «Наша»", "bin": OUR_BIN, "iik": IIK,
                                                   "bik": "HSBKKZKX", "bank": "Народный банк", "kbe": "17",
                                                   "director": "Иванов И.И.", "vat_payer": True})
    assert r.status_code == 200, r.text
    bad = client.put("/api/settings/company", json={"bin": "123456789012"})
    assert bad.status_code == 400


# ---------- распознавание входящего счёта ----------

SUPPLIER_INVOICE = {
    "doc_type": "invoice", "number": "145", "date": "05.03.2026",
    "seller": {"name": "ТОО «Поставщик»", "bin": SUPPLIER_BIN, "iik": IIK, "bik": "HSBKKZKX", "bank": "Halyk", "kbe": "17", "address": ""},
    "buyer": {"name": "ТОО «Наша»", "bin": OUR_BIN, "iik": "", "bik": "", "bank": "", "kbe": "", "address": ""},
    "lines": [{"name": "Бумага А4", "qty": 10, "unit": "пачка", "price": 2900, "amount": 29000},
              {"name": "Доставка", "qty": 1, "unit": "услуга", "price": 5000, "amount": 5000}],
    "total": "34 000,00", "vat_amount": 4689.66, "vat_rate": 16, "currency": "тенге",
}


def upload_pdf(name="schet.pdf") -> int:
    pdf = invoice_pdf.build({**pipeline.recalc(_fake_data()), "number": "1", "date": "2026-03-05"},
                            db.get_setting("company"))
    r = client.post("/api/documents/upload", files=[("files", (name, pdf, "application/pdf"))])
    assert r.status_code == 200, r.text
    return r.json()["ids"][0]


def _fake_data():
    from app.schema import normalize
    return normalize({"seller": {"name": "ТОО «Поставщик»", "bin": SUPPLIER_BIN, "iik": IIK, "bik": "HSBKKZKX"},
                      "buyer": {"name": "ТОО «Наша»", "bin": OUR_BIN},
                      "lines": [{"name": "Бумага А4", "qty": 10, "price": 2900}], "vat_rate": 16})


def test_upload_and_recognize():
    login()
    llm.set_mock(SUPPLIER_INVOICE)
    doc_id = upload_pdf()
    run_worker()
    doc = client.get(f"/api/documents/{doc_id}").json()
    assert doc["status"] == "review", doc
    assert doc["kind"] == "invoice_in"           # по БИН: мы покупатель
    assert doc["data"]["date"] == "2026-03-05"   # дата приведена к формату
    assert doc["data"]["total"] == 34000.0       # «34 000,00» → число
    assert doc["data"]["currency"] == "KZT"
    assert doc["data"]["knp"] == "710"           # КНП по умолчанию
    assert "Бумага" in doc["text"]               # текст PDF извлечён
    assert not validate.has_errors(doc["issues"]), doc["issues"]
    llm.set_mock(None)


def test_validation_catches_errors():
    login()
    bad = {**SUPPLIER_INVOICE, "number": "146", "seller": {**SUPPLIER_INVOICE["seller"], "bin": "123456789012", "iik": "KZ00"},
           "total": 50000}
    llm.set_mock(bad)
    doc_id = upload_pdf("bad.pdf")
    run_worker()
    llm.set_mock(None)
    doc = client.get(f"/api/documents/{doc_id}").json()
    texts = " ".join(i["text"] for i in doc["issues"])
    assert "БИН" in texts and "ИИК" in texts and "не сходится" in texts
    r = client.post(f"/api/documents/{doc_id}/approve")
    assert r.status_code == 400  # с ошибками одобрить нельзя


def test_duplicate_detected():
    login()
    llm.set_mock(SUPPLIER_INVOICE)
    doc_id = upload_pdf("dup.pdf")
    run_worker()
    llm.set_mock(None)
    doc = client.get(f"/api/documents/{doc_id}").json()
    assert any("дубль" in i["text"] for i in doc["issues"])


def test_vat_old_rate_warning():
    data = pipeline.recalc(_fake_data())
    data["vat_rate"] = 12
    data["date"] = "2026-02-01"
    issues = validate.check(0, "invoice_in", data)
    assert any("16%" in i["text"] for i in issues)


# ---------- 1С ----------

@pytest.fixture()
def fake1c(monkeypatch):
    fake = Fake1C()
    transport = httpx.MockTransport(fake)
    orig = onec.Client.__init__

    def init(self, cfg=None, transport_=None):
        orig(self, cfg, transport=transport)
    monkeypatch.setattr(onec.Client, "__init__", init)
    db.set_setting("onec", {"enabled": True, "url": "http://1c/buh", "user": "ai", "password": "x",
                            "organization_key": fake.org})
    yield fake
    db.set_setting("onec", {"enabled": False})


def test_onec_connection_and_mapping(fake1c):
    r = onec.test_connection()
    assert r["ok"] and r["organizations"][0]["name"] == "ТОО Наша"
    notes = onec.check_mapping()
    texts = " ".join(n["text"] for n in notes)
    assert "Document_СчетФактураПолученный" in texts  # такого нет в «нашей» 1С — показано
    assert "(необязательный)" in texts


def test_approve_creates_unposted_payment_in_1c(fake1c):
    login()
    doc = db.list_documents(status="review", kind="invoice_in")[-1]
    r = client.post(f"/api/documents/{doc['id']}/approve")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "sent", d.get("error")
    # контрагент создан по БИН, платёжка — непроведённая
    entities = [e for e, _ in fake1c.posts]
    assert entities == ["Catalog_Контрагенты", "Catalog_БанковскиеСчета", "Catalog_ДоговорыКонтрагентов",
                        "Document_ПлатежноеПоручениеИсходящее"]
    body = fake1c.posts[-1][1]
    assert body["Posted"] is False and body["СуммаДокумента"] == 34000.0
    assert body["Организация_Key"] == fake1c.org
    assert "Оплата по счёту № 145 от 05.03.2026" in body["НазначениеПлатежа"]
    assert body["КодНазначенияПлатежа"] == "710"
    # расшифровка платежа — одна строка с договором и суммой
    assert len(body["РасшифровкаПлатежа"]) == 1
    assert body["РасшифровкаПлатежа"][0]["СуммаПлатежа"] == 34000.0
    assert body["РасшифровкаПлатежа"][0]["ДоговорКонтрагента_Key"]
    # бухгалтер провёл в 1С → статус подтягивается
    ref = d["onec"][0]["ref"]
    fake1c.store["Document_ПлатежноеПоручениеИсходящее"][ref]["Posted"] = True
    r = client.post(f"/api/documents/{doc['id']}/sync").json()
    assert r["status"] == "posted"
    # правка после создания в 1С запрещена
    assert client.put(f"/api/documents/{doc['id']}", json={"data": {}}).status_code == 400


def test_sf_in_with_lines_and_existing_counterparty(fake1c):
    login()
    cp = "11111111-1111-1111-1111-111111111111"
    fake1c.store["Catalog_Контрагенты"][cp] = {"Ref_Key": cp, "Description": "ТОО «Поставщик»",
                                               "ИдентификационныйКодЛичности": SUPPLIER_BIN, "DeletionMark": False}
    sf = {**SUPPLIER_INVOICE, "doc_type": "sf", "number": "СФ-77", "esf_number": "ESF-123"}
    r = client.post("/api/documents/manual", json={"kind": "sf_in", "data": sf}).json()
    assert r["kind"] == "sf_in" and not validate.has_errors(r["issues"]), r["issues"]
    d = client.post(f"/api/documents/{r['id']}/approve").json()
    assert d["status"] == "sent", d.get("error")
    entity, body = fake1c.posts[-1]
    assert entity == "Document_ПоступлениеТоваровУслуг"
    assert body["Контрагент_Key"] == cp                           # нашёлся по БИН, не создан заново
    assert [l["Содержание"] for l in body["Услуги"]] == ["Бумага А4", "Доставка"]
    assert body["Услуги"][0]["Номенклатура_Key"]                  # номенклатура создана
    assert body["ДатаВходящегоДокумента"] == "2026-03-05T00:00:00"
    titles = [o["title"] for o in d["onec"]]
    assert titles[1] == "Счёт-фактура полученный" and d["onec"][1]["skipped"]  # нет в этой 1С — пропущен


# ---------- счёт клиенту ----------

def test_invoice_to_client_pdf():
    login()
    r = client.post("/api/documents/manual", json={"kind": "invoice_out", "data": {
        "buyer": {"name": "ТОО «Клиент & Ко»", "bin": CLIENT_BIN},
        "lines": [{"name": "Консультация", "qty": 2, "price": 50000}]}}).json()
    assert r["data"]["seller"]["bin"] == OUR_BIN and r["data"]["seller"]["iik"] == IIK
    assert r["data"]["total"] == 100000 and r["data"]["vat_amount"] == round(100000 * 16 / 116, 2)
    assert r["data"]["number"] == "1"
    assert not validate.has_errors(r["issues"]), r["issues"]
    pdf = client.get(f"/api/documents/{r['id']}/invoice.pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    from pypdf import PdfReader
    from io import BytesIO
    text = PdfReader(BytesIO(pdf.content)).pages[0].extract_text()
    assert "Сто тысяч тенге 00 тиын" in text and "Клиент & Ко" in text


# ---------- почта ----------

def make_mail(subject, body, attachment=None, in_reply_to=None, sender="supplier@post.kz"):
    m = EmailMessage()
    m["From"] = f"Поставщик <{sender}>"
    m["To"] = "buh@nasha.kz"
    m["Subject"] = subject
    m["Message-ID"] = "<abc123@post.kz>" if not in_reply_to else "<reply1@post.kz>"
    if in_reply_to:
        m["In-Reply-To"] = in_reply_to
    m.set_content(body)
    if attachment:
        m.add_attachment(attachment[1], maintype="application", subtype="pdf", filename=attachment[0])
    return m.as_bytes()


def test_mail_with_attachment_and_clarification(monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "send", lambda to, subject, body, doc_id=None, in_reply_to="", attachments=None:
                        (sent.append((to, subject, body, in_reply_to)), db.remember_sent("<our1@nasha.kz>", doc_id))[1] or "<our1@nasha.kz>")
    db.set_setting("mail", {**db.get_setting("mail"), "auto_clarify": True})
    pdf = invoice_pdf.build({**pipeline.recalc(_fake_data()), "number": "9", "date": "2026-03-07"}, db.get_setting("company"))
    ids = mail.handle_message(make_mail("Счёт на оплату", "Добрый день, во вложении счёт", ("Счет 9.pdf", pdf)))
    assert len(ids) == 1
    # ИИ не нашёл ИИК — должно уйти письмо-уточнение
    no_iik = {**SUPPLIER_INVOICE, "number": "9", "date": "2026-03-07",
              "seller": {**SUPPLIER_INVOICE["seller"], "iik": ""}}
    llm.set_mock(no_iik)
    run_worker()
    doc = db.get_document(ids[0])
    assert doc["status"] == "clarify", doc
    assert sent and "ИИК" in sent[0][2] and sent[0][3] == "<abc123@post.kz>"
    # поставщик ответил — ответ привязался к тому же документу
    llm.set_mock({**no_iik, "seller": {**no_iik["seller"], "iik": IIK}})
    again = mail.handle_message(make_mail("Re: Счёт на оплату", f"Наш ИИК {IIK}", in_reply_to="<our1@nasha.kz>"))
    assert again == ids
    run_worker()
    llm.set_mock(None)
    doc = db.get_document(ids[0])
    assert doc["status"] == "review" and doc["data"]["seller"]["iik"] == IIK
    assert "Ответ на уточнение" in doc["extra_text"]
    db.set_setting("mail", {**db.get_setting("mail"), "auto_clarify": False})


def test_mail_request_to_issue_invoice():
    ids = mail.handle_message(make_mail("Прошу выставить счёт", "Выставьте счёт на ТОО Клиент, услуги 100 000 тг",
                                        sender="client@client.kz"))
    llm.set_mock({"doc_type": "request", "buyer": {"name": "ТОО «Клиент»", "bin": CLIENT_BIN},
                  "lines": [{"name": "Услуги", "qty": 1, "unit": "усл", "price": 100000, "amount": 100000}],
                  "seller": {}, "total": 100000, "vat_amount": 0, "vat_rate": None, "currency": "KZT", "number": "", "date": ""})
    run_worker()
    llm.set_mock(None)
    doc = db.get_document(ids[0])
    assert doc["kind"] == "invoice_out" and doc["data"]["seller"]["bin"] == OUR_BIN


# ---------- прочее ----------

def test_export_and_api_token():
    login()
    x = client.get("/api/export.xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    tok = client.post("/api/settings/api-token").json()["token"]
    anon = TestClient(app)
    assert anon.post("/api/v1/documents", data={"data": "{}"}).status_code == 401
    r = anon.post("/api/v1/documents", headers={"Authorization": f"Bearer {tok}"},
                  data={"kind": "invoice_out", "data": '{"buyer":{"name":"ТОО Б","bin":"%s"},"lines":[{"name":"Услуга","qty":1,"price":5000}]}' % CLIENT_BIN})
    assert r.status_code == 200, r.text
    st = anon.get(f"/api/v1/documents/{r.json()['id']}", headers={"Authorization": f"Bearer {tok}"}).json()
    assert st["kind"] == "invoice_out" and st["data"]["total"] == 5000


def test_settings_hide_passwords_and_roles():
    login()
    client.put("/api/settings/mail", json={"imap_password": "topsecret"})
    s = client.get("/api/settings").json()
    assert s["mail"]["imap_password"] == "••••••"
    client.put("/api/settings/mail", json={"imap_password": "••••••", "imap_host": "imap.x.kz"})
    assert db.get_setting("mail")["imap_password"] == "topsecret"  # маска не затирает пароль
    client.post("/api/users", json={"username": "aigul", "password": "buh12345", "role": "operator", "name": "Айгуль"})
    op = TestClient(app)
    op.post("/api/login", json={"username": "aigul", "password": "buh12345"})
    assert op.get("/api/settings").status_code == 403
    assert op.get("/api/documents").status_code == 200


# ---------- мост к 1С (обработка в 1С опрашивает BuhFlow) ----------

def test_bridge_mode_end_to_end():
    """1С без веб-сервера: «обработка» забирает запросы через /api/bridge и отвечает как OData."""
    import json as _json
    import threading

    from app import bridge
    bridge.reset()
    fake = Fake1C()
    stop = threading.Event()
    # тестовый клиент — не 127.0.0.1, но мост пускает "testclient"

    def one_c():
        assert client.post("/api/bridge/hello", json={"base": "Тест_BuhFlow"}).status_code == 200
        while not stop.is_set():
            r = client.get("/api/bridge/next", params={"wait": 0.2})
            if r.status_code == 204:
                continue
            item = r.json()
            req = httpx.Request(item["method"], "http://x/odata/standard.odata/" + item["path"],
                                params=item["query"], content=item["body"].encode())
            resp = fake(req)
            client.post(f"/api/bridge/result/{item['id']}",
                        content=_json.dumps({"status": resp.status_code, "body": resp.content.decode(),
                                             "content_type": resp.headers.get("content-type", "")}).encode())

    db.set_setting("onec", {"enabled": True, "mode": "bridge", "url": "", "organization_key": fake.org})
    # пока обработка не запущена — понятная ошибка
    r = onec.test_connection()
    assert not r["ok"] and "Подключение BuhFlow" in r["message"]
    t = threading.Thread(target=one_c, daemon=True)
    t.start()
    import time as _time
    for _ in range(50):
        if bridge.online():
            break
        _time.sleep(0.05)
    try:
        r = onec.test_connection()
        assert r["ok"], r
        assert "через обработку" in r["message"] and r["organizations"][0]["name"] == "ТОО Наша"
        login()
        assert client.get("/api/bridge/status").json()["online"]
        sf = {**SUPPLIER_INVOICE, "doc_type": "sf", "number": "СФ-88", "esf_number": "ESF-888"}
        doc = client.post("/api/documents/manual", json={"kind": "sf_in", "data": sf}).json()
        d = client.post(f"/api/documents/{doc['id']}/approve").json()
        assert d["status"] == "sent", d.get("error")
        assert fake.posts[-1][0] == "Document_ПоступлениеТоваровУслуг"
    finally:
        stop.set()
        t.join(2)
        db.set_setting("onec", {"enabled": False, "mode": "odata"})


def test_iik_messages():
    """Опечатка в ИИК клиента — предупреждение с понятным текстом; ИИК поставщика, которому платим, — ошибка."""
    from app import validate
    data = schema.normalize({**SUPPLIER_INVOICE, "buyer": {"name": "ТОО Клиент", "bin": "080140005553", "iik": "KZ123456789987654321"}})
    out = validate.check(0, "invoice_out", data)
    iss = [i for i in out if i["field"] == "buyer.iik"]
    assert iss and iss[0]["level"] == "warning" and "контрольных цифр" in iss[0]["text"]
    data = schema.normalize({**SUPPLIER_INVOICE, "seller": {**SUPPLIER_INVOICE["seller"], "iik": "KZ12"}})
    iss = [i for i in validate.check(0, "invoice_in", data) if i["field"] == "seller.iik"]
    assert iss and iss[0]["level"] == "error" and "формата" in iss[0]["text"]


def test_avr_and_waybill_kinds():
    """Акты и накладные: вид определяется по тому, кто продавец; для каждого вида есть сопоставление с 1С."""
    our = db.get_setting("company")["bin"]
    for t in ("avr", "waybill"):
        incoming = schema.normalize({"doc_type": t, "seller": {"bin": "080140005553"}, "buyer": {"bin": our}})
        outgoing = schema.normalize({"doc_type": t, "seller": {"bin": our}, "buyer": {"bin": "080140005553"}})
        assert pipeline.detect_kind(incoming) == f"{t}_in"
        assert pipeline.detect_kind(outgoing) == f"{t}_out"
    mapping = db.get_mapping()
    for kind in ("avr_in", "avr_out", "waybill_in", "waybill_out"):
        assert kind in schema.KINDS and kind in schema.REQUIRED
        assert mapping["documents"][kind][0]["entity"].startswith("Document_")
    assert mapping["documents"]["waybill_in"][0]["tables"]["Товары"]["Номенклатура_Key"] == "@goods"
    assert mapping["lookups"]["goods"]["create"]["Услуга"] is False


def test_avr_in_goes_to_1c():
    """Акт от поставщика создаёт в 1С поступление услуг (без счёта-фактуры)."""
    fake = Fake1C()
    db.set_setting("onec", {"enabled": True, "mode": "odata", "url": "http://1c.local/base", "organization_key": fake.org})
    try:
        login()
        avr = {**SUPPLIER_INVOICE, "doc_type": "avr", "number": "АВР-12"}
        doc = client.post("/api/documents/manual", json={"kind": "avr_in", "data": avr}).json()
        d = onec.send(db.get_document(doc["id"]), onec.Client(transport=httpx.MockTransport(fake)))
        assert [o["entity"] for o in d] == ["Document_ПоступлениеТоваровУслуг"]
        body = fake.posts[-1][1]
        assert "Акт № АВР-12" in body["Комментарий"]
    finally:
        db.set_setting("onec", {"enabled": False, "mode": "odata"})


def test_send_to_1c_once_when_raced():
    """Одобрение и фоновая отправка одновременно — документ создаётся в 1С один раз."""
    import threading
    fake = Fake1C()
    db.set_setting("onec", {"enabled": True, "mode": "odata", "url": "http://1c.local/base", "organization_key": fake.org})
    orig = onec.Client

    def slow_client(*a, **kw):
        def handler(req):
            if req.method == "POST":
                time.sleep(0.2)
            return fake(req)
        return orig(*a, **{**kw, "transport": httpx.MockTransport(handler)})
    onec.Client = slow_client
    try:
        login()
        doc = client.post("/api/documents/manual", json={"kind": "avr_in", "data": {**SUPPLIER_INVOICE, "number": "АВР-77"}}).json()
        db.update_document(doc["id"], status="approved")
        before = len(fake.posts)
        ts = [threading.Thread(target=worker.send_to_1c, args=(db.get_document(doc["id"]),)) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        docs = [p for p in fake.posts[before:] if p[0] == "Document_ПоступлениеТоваровУслуг"]
        assert len(docs) == 1 and db.get_document(doc["id"])["status"] == "sent"
    finally:
        onec.Client = orig
        db.set_setting("onec", {"enabled": False, "mode": "odata"})


def test_fix_swapped_sides():
    """ИИ поставил нас продавцом, но ИИК — поставщика: стороны меняются местами."""
    our = db.get_setting("company")
    data = schema.normalize({"doc_type": "waybill",
                             "seller": {"name": our["name"], "bin": our["bin"], "iik": "KZ18722S000012345678"},
                             "buyer": {"name": "ТОО «КанцМир»", "bin": "080140005553"}})
    data = pipeline.fix_sides(data)
    assert data["seller"]["bin"] == "080140005553" and data["buyer"]["bin"] == our["bin"]
    assert data["seller"]["iik"] == "KZ18722S000012345678"
    assert pipeline.detect_kind(data) == "waybill_in"
    # наш собственный счёт с нашим ИИК не трогаем
    ours = schema.normalize({"doc_type": "invoice", "seller": {"bin": our["bin"], "iik": our.get("iik", "")},
                             "buyer": {"bin": "080140005553"}})
    assert pipeline.fix_sides(ours)["seller"]["bin"] == our["bin"]


# ---------- справочники из 1С ----------

def make_iik(bank3: str, account13: str) -> str:
    """Собирает ИИК с правильными контрольными цифрами (IBAN, модуль 97)."""
    bban = bank3 + "KZT" + account13 if len(bank3 + account13) == 13 else bank3 + account13
    num = "".join(str(int(c, 36)) for c in bban + "KZ00")
    return f"KZ{98 - int(num) % 97:02d}{bban}"


def test_catalogs_from_1c(fake1c):
    login()
    other_iik = make_iik("125", "KZT5004100999")
    assert kz.check_iik(other_iik) and other_iik != IIK
    bank = fake1c.add("Catalog_Банки", Description="АО «Банк»", Code="HSBKKZKX")
    sup = fake1c.add("Catalog_Контрагенты", Description="ТОО Поставщик Справочник", ИдентификационныйКодЛичности=SUPPLIER_BIN)
    fake1c.add("Catalog_БанковскиеСчета", Description=IIK, НомерСчета=IIK, Owner_Key=sup, Банк_Key=bank)
    for i in range(1100):  # больше одной страницы выборки
        fake1c.add("Catalog_Контрагенты", Description=f"ТОО Клиент {i:04d}", ИдентификационныйКодЛичности="")
    fake1c.add("Catalog_Номенклатура", Description="Аренда помещения", Услуга=True)
    try:
        r = onec.sync_catalogs()
        assert r["ok"], r["message"]
        assert r["parties"] >= 1101 and r["accounts"] >= 1 and r["items"] >= 1 and not r["cut"]
        assert fake1c.posts == []  # в 1С ничего не записано

        found = client.get("/api/parties", params={"q": "справочник"}).json()
        assert found and found[0]["source"] == "1С" and found[0]["iik"] == IIK and found[0]["bik"] == "HSBKKZKX"
        assert client.get("/api/items", params={"q": "аренда"}).json()[0]["name"] == "Аренда помещения"
        assert client.get("/api/catalogs").json()["parties_now"] >= 1101

        # дозаполнение пустых реквизитов поставщика по БИН
        data = {"seller": {"bin": SUPPLIER_BIN}, "buyer": {}}
        notes = pipeline.fill_from_catalog("invoice_in", data)
        assert data["seller"]["iik"] == IIK and data["seller"]["bik"] == "HSBKKZKX" and notes

        # проверки по справочнику
        base = {"number": "77", "date": "2026-12-01", "total": 1000, "lines": [],
                "buyer": {"name": "ТОО Наша", "bin": OUR_BIN}}
        changed = {**base, "seller": {"name": "ТОО Поставщик", "bin": SUPPLIER_BIN, "iik": other_iik, "bik": "HSBKKZKX"}}
        texts = [i["text"] for i in validate.check(0, "invoice_in", changed)]
        assert any("нет среди его счетов в 1С" in t for t in texts)
        same = {**base, "seller": {"name": "ТОО Поставщик", "bin": SUPPLIER_BIN, "iik": IIK, "bik": "HSBKKZKX"}}
        assert not any("1С" in i["text"] for i in validate.check(0, "invoice_in", same))
        new_bin = make_bin("05054007777")
        stranger = {**base, "seller": {"name": "ТОО Новый", "bin": new_bin, "iik": IIK, "bik": "HSBKKZKX"}}
        assert any("нет в справочнике 1С" in i["text"] for i in validate.check(0, "invoice_in", stranger))
    finally:
        db.replace_catalog("party", [])
        db.replace_catalog("item", [])


# ---------- чат с ИИ и «Мои дела» ----------

def test_chat_and_todo(monkeypatch):
    login()
    llm.set_mock({"doc_type": "request", "buyer": {"name": "ТОО «Чат-Клиент»", "bin": CLIENT_BIN},
                  "lines": [{"name": "Консультация", "qty": 2, "unit": "усл", "price": 50000, "amount": 100000}],
                  "seller": {}, "total": 100000, "vat_amount": 0, "vat_rate": None, "currency": "KZT",
                  "number": "CHAT-1", "date": ""})
    try:
        r = client.post("/api/chat", json={"text": f"Выставь счёт ТОО Чат-Клиент, БИН {CLIENT_BIN}, 2 консультации по 50 000 тг"})
        assert r.status_code == 200
        doc_id = r.json()["doc_id"]
        assert doc_id and "Без вашего одобрения" in r.json()["text"]
        run_worker()
    finally:
        llm.set_mock(None)
    doc = db.get_document(doc_id)
    assert doc["source"] == "chat" and doc["kind"] == "invoice_out"
    assert doc["data"]["seller"]["bin"] == OUR_BIN and doc["data"]["buyer"]["bin"] == CLIENT_BIN

    # черновик из чата попадает в «Мои дела»
    db.update_document(doc_id, status="review")
    todo = client.get("/api/todo").json()
    mine = [i for i in todo if i["doc_id"] == doc_id]
    assert mine and mine[0]["action"] == "Проверить и одобрить" and "Чат-Клиент" in mine[0]["what"]
    assert client.get("/api/counts").json()["todo"] >= 1

    # создан в 1С, но не проведён → «Провести в 1С» и «Отправить счёт клиенту»
    db.update_document(doc_id, status="sent", onec=[{"title": "Счёт на оплату", "number": "0000-77", "posted": False}])
    acts = {i["action"]: i for i in client.get("/api/todo").json() if i["doc_id"] == doc_id}
    assert "0000-77" in acts["Провести в 1С"]["done_by_ai"] and "Отправить счёт клиенту" in acts
    db.log(doc_id, "Счёт отправлен клиенту", "test")
    db.update_document(doc_id, status="posted")
    assert not [i for i in client.get("/api/todo").json() if i["doc_id"] == doc_id]

    # вопрос о делах — ответ из списка, без ИИ
    db.update_document(doc_id, status="review")
    r = client.post("/api/chat", json={"text": "Что у меня по делам?"}).json()
    assert r["doc_id"] is None and "Проверить и одобрить" in r["text"]

    # акт по фразе пока не создаём
    before = len(db.list_documents())
    r = client.post("/api/chat", json={"text": "Сделай акт для ТОО Чат-Клиент"}).json()
    assert r["doc_id"] is None and "Документ вручную" in r["text"] and len(db.list_documents()) == before

    # свободный вопрос — к ИИ, а если ИИ недоступен — подсказка
    llm.set_chat_mock("ЭСФ выписывает бухгалтер в 1С.")
    try:
        assert client.post("/api/chat", json={"text": "Кто выписывает ЭСФ?"}).json()["text"].startswith("ЭСФ")
    finally:
        llm.set_chat_mock(None)

    def down(*a, **k):
        raise llm.AIError("нет связи")
    monkeypatch.setattr(llm, "chat", down)
    assert "Я умею" in client.post("/api/chat", json={"text": "Как подключить 1С?"}).json()["text"]

    hist = client.get("/api/chat").json()
    assert hist[0]["role"] == "user" and any(m["doc_id"] == doc_id for m in hist)
    assert client.delete("/api/chat").json()["ok"] and client.get("/api/chat").json() == []
    db.update_document(doc_id, status="rejected")


# ---------- кадры: шаблоны, выпуск, правка, чат ----------

def _docx_bytes(paragraphs, split_field=False, table_cell=""):
    import io as _io
    from docx import Document as _D
    d = _D()
    for t in paragraphs:
        d.add_paragraph(t)
    if split_field:  # поле, разбитое Word на несколько кусков с разным оформлением
        p = d.add_paragraph("Должность: ")
        p.add_run("{Долж").bold = True
        p.add_run("ность}")
    if table_cell:
        d.add_table(rows=1, cols=1).rows[0].cells[0].text = table_cell
    b = _io.BytesIO()
    d.save(b)
    return b.getvalue()


def _docx_text(data: bytes) -> str:
    import io as _io
    from docx import Document as _D
    from app import hr as _hr
    return "\n".join(p.text for p in _hr._paragraphs(_D(_io.BytesIO(data))))


def test_hr_documents():
    import io as _io
    import zipfile as _zip
    from openpyxl import Workbook
    from app import assistant, hr
    login()
    db.set_setting("company", {**db.get_setting("company"), "name": "ТОО «Тест»", "director": "Ахметов А.А."})

    # сотрудники: один вручную, двое из Excel
    r = client.post("/api/hr/employees", json={"fio": "Иванов Иван Иванович", "fio_rp": "Иванова Ивана Ивановича",
                                                 "iin": "900101300123", "position": "бухгалтер", "department": "Бухгалтерия",
                                                 "salary": "350 000", "hire_date": "2026-12-21",
                                                 "extra": {"Испытательный_срок": "3 месяца"}})
    assert r.status_code == 200, r.text
    ivanov = r.json()
    assert client.post("/api/hr/employees", json={"fio": "Петров", "iin": "123"}).status_code == 400
    wb = Workbook()
    ws = wb.active
    ws.append(["ФИО", "ИИН", "Должность", "Отдел", "Оклад", "Дата приёма", "Табельный номер"])
    ws.append(["Сериков Нурлан Болатович", "880202400111", "менеджер", "Продажи", 400000, "2026-12-01", "T-7"])
    ws.append(["Ким Анна Сергеевна", "", "менеджер", "Продажи", 380000, "", "T-8"])
    ws.append(["Иванов Иван Иванович", "900101300123", "главный бухгалтер", "", "", "", ""])  # обновит, не задвоит
    buf = _io.BytesIO()
    wb.save(buf)
    r = client.post("/api/hr/employees/import", files={"file": ("staff.xlsx", buf.getvalue())})
    assert r.json() == {"added": 2, "updated": 1, "errors": []}, r.text
    staff = client.get("/api/hr/employees").json()
    assert len(staff) == 3
    assert next(e for e in staff if e["id"] == ivanov["id"])["position"] == "главный бухгалтер"
    assert next(e for e in staff if e["fio"].startswith("Сериков"))["extra"] == {"Табельный номер": "T-7"}

    # шаблон: поля в тексте, разбитые на куски и в таблице
    tpl_bytes = _docx_bytes(["ПРИКАЗ № {Номер} от {Дата}", "Принять {ФИО_РП}, ИИН {ИИН}, с {Дата_приема}, оклад {Оклад} ({Оклад_прописью}).",
                             "Испытательный срок: {Испытательный_срок}. Основание: {Основание}."],
                            split_field=True, table_cell="{Компания} / {Директор}")
    assert client.post("/api/hr/templates", data={"kind": "hire"}, files={"file": ("x.doc", b"123")}).status_code == 400
    r = client.post("/api/hr/templates", data={"kind": "hire", "name": "Приём"}, files={"file": ("Приём.docx", tpl_bytes)})
    assert r.status_code == 200, r.text
    tpl = r.json()
    assert "Должность" in tpl["fields"] and "Основание" in tpl["fields"] and tpl["kind_name"] == "Приказ о приёме на работу"

    # один сотрудник → docx
    r = client.post("/api/hr/generate", json={"template_id": tpl["id"], "employee_ids": [ivanov["id"]],
                                              "extra": {"Основание": "трудовой договор № 5"}})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["missing"] == {} and res["file_name"].endswith(".docx")
    text = _docx_text(client.get(res["download"]).content)
    assert "Принять Иванова Ивана Ивановича, ИИН 900101300123, с 21.12.2026, оклад 350 000" in text
    assert "Должность: главный бухгалтер" in text and "3 месяца" in text and "ТОО «Тест» / Ахметов А.А." in text
    assert "трудовой договор № 5" in text and "{" not in text and "1-к" in text

    # массово → zip, незаполненные поля видны
    others = [e["id"] for e in staff if e["id"] != ivanov["id"]]
    res = client.post("/api/hr/generate", json={"template_id": tpl["id"], "employee_ids": others}).json()
    assert res["file_name"].endswith(".zip") and len(res["docs"]) == 2
    assert "Основание" in res["missing"]["Ким Анна Сергеевна"]
    z = _zip.ZipFile(_io.BytesIO(client.get(res["download"]).content))
    assert len(z.namelist()) == 2 and any("Сериков" in n for n in z.namelist())
    assert client.get("/api/hr/download?path=../buh.db").status_code == 404

    # правка готового документа и шаблон из документа
    ready = _docx_bytes(["Принять Петрова Петра Петровича на должность юриста с 01.12.2026."])
    r = client.post("/api/hr/replace", data={"pairs": "Петрова Петра Петровича → Сидорова Сидора\n01.12.2026 -> 15.12.2026\nнет такого → x"},
                    files=[("files", ("Приказ.docx", ready))])
    assert r.status_code == 200
    assert "Принять Сидорова Сидора на должность юриста с 15.12.2026." in _docx_text(r.content)
    assert json.loads(r.headers["X-Replaced"])["нет такого"] == 0
    r = client.post("/api/hr/replace", data={"pairs": "Петрова Петра Петровича → {ФИО_РП}", "save_as": "Приём юриста",
                                             "kind": "hire"}, files=[("files", ("Приказ.docx", ready))])
    assert r.json()["template"]["fields"] == ["ФИО_РП"]

    # образцы шаблонов: трудового договора не было — добавится он и ещё 2 вида
    assert client.post("/api/hr/templates/samples").json()["added"] == 3
    assert client.post("/api/hr/templates/samples").json()["added"] == 0

    # чат: трудовой договор по фамилии в другом падеже → дело «внести в ЕСУТД»
    ans = assistant.answer("Сделай трудовой договор для Серикова", "admin")["text"]
    assert "Готово" in ans and "Сериков Нурлан Болатович" in ans and "ЕСУТД" in ans
    todo = [i for i in assistant.todo_items() if i.get("hr_id")]
    assert len(todo) == 1 and todo[0]["action"] == "Внести трудовой договор в ЕСУТД"
    assert client.post(f"/api/hr/docs/{todo[0]['hr_id']}/esutd").status_code == 200
    assert not [i for i in assistant.todo_items() if i.get("hr_id")]
    ans = assistant.answer("подготовь приказ об отпуске всем из отдела Продажи", "admin")["text"]
    assert "Документов: 2" in ans
    assert "для кого" in assistant.answer("сделай приказ об увольнении Жумабаеву", "admin")["text"]
    assert hr.detect_kind("сделай перевод контрагенту") is None
    assert len(client.get("/api/hr/journal").json()) == 6
    assert any(h["kind"] == "contract" for h in client.get("/api/hr/templates").json())


def test_hr_ai_edit():
    import io as _io
    from docx import Document as _D
    from app import llm
    login()
    doc = _D()
    doc.add_paragraph("ТРУДОВОЙ ДОГОВОР № 15")
    p = doc.add_paragraph("Работник ")
    p.add_run("Иванов Иван").bold = True        # ФИО разбито Word на куски с разным оформлением
    p.add_run(" Иванович, ИИН 900101300123, принимается на должность бухгалтера.")
    doc.add_paragraph("2. Оклад 350 000 (триста пятьдесят тысяч) тенге.")
    doc.add_table(rows=1, cols=1).rows[0].cells[0].text = "Подпись: Иванов И.И."
    b = _io.BytesIO()
    doc.save(b)
    data = b.getvalue()

    # текст для показа рядом с запросом
    r = client.post("/api/hr/doc-text", files={"file": ("Договор.docx", data)})
    assert r.status_code == 200 and "Иванов Иван Иванович" in r.json()["text"]
    assert client.post("/api/hr/doc-text", files={"file": ("Договор.pdf", b"%PDF")}).status_code == 400

    # запрос свободным текстом: ИИ отдаёт правки, BuhFlow вносит их в файл
    llm.set_hr_edit_mock({
        "changes": [{"find": "Иванов Иван Иванович", "replace": "Петров Пётр Петрович"},
                    {"find": "Иванов И.И.", "replace": "Петров П.П."},
                    {"find": "350 000 (триста пятьдесят тысяч)", "replace": "450 000 (четыреста пятьдесят тысяч)"},
                    {"find": "Сидоров", "replace": "Кто-то"},          # такого нет в тексте
                    {"find": "бухгалтера", "replace": "бухгалтера"}],  # без изменений — пропускается
        "insert": [{"after": "2. Оклад", "text": "3. Испытательный срок — 3 месяца."}],
        "note": "Проверьте дату начала работы."})
    try:
        r = client.post("/api/hr/ai-edit", data={"request": "Поменяй работника на Петрова Петра Петровича, оклад 450 000, "
                                                            "добавь испытательный срок 3 месяца\n900101300123 → 950505300777"},
                        files={"file": ("Договор Иванов.docx", data)})
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["name"] == "Договор Иванов (изменён).docx"
        assert res["missing"] == ["Сидоров"] and res["note"] == "Проверьте дату начала работы."
        assert len(res["done"]) == 5  # 3 замены от ИИ + 1 со стрелкой + вставка
        f = client.get(res["download"])
        assert f.status_code == 200 and "attachment" in f.headers["content-disposition"]
        out = _D(_io.BytesIO(f.content))
        text = _docx_text(f.content)
        assert "Петров Пётр Петрович" in text and "Иванов" not in text
        assert "950505300777" in text and "450 000 (четыреста пятьдесят тысяч)" in text
        paras = [x.text for x in out.paragraphs]
        assert paras[paras.index("2. Оклад 450 000 (четыреста пятьдесят тысяч) тенге.") + 1] == "3. Испытательный срок — 3 месяца."
        assert out.paragraphs[1].runs[1].bold  # оформление сохранилось
        assert res["text"] == "\n".join(t for t in text.split("\n") if t.strip())

        # результат — в шаблоны
        llm.set_hr_edit_mock({"changes": [{"find": "Петров Пётр Петрович", "replace": "{ФИО}"}], "insert": [], "note": ""})
        r = client.post("/api/hr/ai-edit", data={"request": "сделай шаблон"}, files={"file": ("Договор.docx", f.content)})
        t = client.post("/api/hr/edits/template", json={"file": r.json()["file"], "name": "Договор ИИ", "kind": "contract"})
        assert t.status_code == 200 and "ФИО" in t.json()["fields"]
        assert client.post("/api/hr/edits/template", json={"file": "../tpl_x.docx", "name": "x"}).status_code == 404
        assert client.get("/api/hr/download", params={"path": "tpl_x.docx"}).status_code == 404

        # ИИ недоступен: замены со стрелкой всё равно работают, без них — понятная ошибка
        llm.set_hr_edit_mock(llm.AIError("ИИ недоступен: нет связи"))
        r = client.post("/api/hr/ai-edit", data={"request": "Иванов И.И. → Ким А.С.\nи ещё поправь дату"},
                        files={"file": ("Договор.docx", data)})
        assert r.status_code == 200 and "ИИ недоступен" in r.json()["note"]
        assert "Ким А.С." in _docx_text(client.get(r.json()["download"]).content)
        r = client.post("/api/hr/ai-edit", data={"request": "поправь дату"}, files={"file": ("Договор.docx", data)})
        assert r.status_code == 400 and "стрелкой" in r.json()["detail"]

        # ИИ ничего не нашёл менять
        llm.set_hr_edit_mock({"changes": [], "insert": [], "note": "В документе нет даты начала работы."})
        r = client.post("/api/hr/ai-edit", data={"request": "поменяй дату начала"}, files={"file": ("Договор.docx", data)})
        assert r.status_code == 400 and "нет даты" in r.json()["detail"]
        assert client.post("/api/hr/ai-edit", data={"request": "x → y"}, files={"file": ("a.doc", b"1")}).status_code == 400
        assert client.post("/api/hr/ai-edit", data={"request": " "}, files={"file": ("a.docx", data)}).status_code in (400, 422)
    finally:
        llm.set_hr_edit_mock(None)
