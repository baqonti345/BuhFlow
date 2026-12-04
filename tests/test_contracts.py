"""Модуль договоров: импорт клиентов, сборка, портал клиента, юрист, Word-сравнение, подписание."""
import copy
from io import BytesIO

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

from app import ct_docx, ct_logic, db
from app.web import app
from tests.test_all import IIK, login, make_bin

admin = TestClient(app)
sales = TestClient(app)
sales2 = TestClient(app)
lawyer = TestClient(app)
portal = TestClient(app)
GROUP_BIN = make_bin("15054003333")
CL1, CL2 = make_bin("18084005551"), make_bin("20084007771")
S = {}


def as_user(c: TestClient, username: str, password: str = "secret123"):
    r = c.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def test_setup_directories():
    as_user(admin, "admin")
    for login_, role in (("sales1", "sales"), ("sales2", "sales"), ("lawyer1", "lawyer"), ("buh1", "operator")):
        ok(admin.post("/api/users", json={"username": login_, "password": "secret123", "role": role, "name": login_}))
    as_user(sales, "sales1")
    as_user(sales2, "sales2")
    as_user(lawyer, "lawyer1")
    bad = admin.post("/api/ct/companies", json={"name": "ТОО", "bin": "123456789012"})
    assert bad.status_code == 400
    co = ok(admin.post("/api/ct/companies", json={
        "name": 'ТОО "MyBPO"', "bin": GROUP_BIN, "iik": IIK, "bik": "HSBKKZKX", "bank": 'АО "Народный банк"',
        "address": "г. Алматы, ул. Сатпаева, 1", "signer": "директора Абенова Д.К.", "basis": "Устава",
        "number_prefix": "MB-{ГГ}/", "number_next": 7}))
    S["company"] = co["id"]
    srv = ok(admin.post("/api/ct/services", json={"name": "Бухгалтерское сопровождение", "unit": "мес.",
                                                  "price": 150000, "vat_rate": 16}))
    S["service"] = srv["id"]
    assert sales.post("/api/ct/companies", json={"name": "x"}).status_code == 403
    # демо-шаблон и библиотека пунктов создаются при первом запуске
    tpl = ok(sales.get("/api/ct/templates"))
    assert tpl and "пункт.оплата" in tpl[0]["placeholders"]
    S["template"] = tpl[0]["id"]
    assert len(ok(sales.get("/api/ct/clauses"))) == 3


def test_roles_separated():
    buh = TestClient(app)
    as_user(buh, "buh1")
    assert buh.get("/api/ct/contracts").status_code == 403
    assert sales.get("/api/documents").status_code == 403
    assert lawyer.get("/api/counts").status_code == 403
    assert ok(sales.get("/api/me"))["role"] == "sales"


def test_import_from_bitrix():
    csv_text = ("Название компании;БИН;Юридический адрес;Банк;БИК;ИИК;Контакт;Рабочий телефон;Рабочий e-mail;Руководитель\n"
                f'ТОО "Клиент Один";{CL1};г. Астана, пр. Мангилик Ел, 5;АО "Kaspi Bank";CASPKZKA;{IIK};Сериков А.;+77010000001;a@one.kz;директора Серикова А.Б.\n'
                f'ТОО "Ошибка";123;г. Алматы;;;;;;;\n'
                f'ИП "Два";{CL2};г. Шымкент;АО "Halyk";HSBKKZKX;KZ00000;;;;Иванова И.И.\n').encode("cp1251")
    prev = ok(sales.post("/api/ct/import/preview", files={"file": ("companies.csv", csv_text, "text/csv")}))
    assert prev["mapping"]["bin"] == "БИН" and prev["mapping"]["signer"] == "Руководитель"
    assert len(prev["new"]) == 1 and len(prev["errors"]) == 2
    assert any("ИИК" in e for err in prev["errors"] for e in err["errors"])
    res = ok(sales.post("/api/ct/import/commit", json={"token": prev["token"], "mapping": prev["mapping"]}))
    assert res == {"added": 1, "updated": 0, "errors": 2}
    # повторная загрузка обновляет по БИН, а не создаёт дубль
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Название компании", "БИН", "Телефон"])
    wb.active.append(['ТОО "Клиент Один"', CL1, "+77019999999"])
    buf = BytesIO()
    wb.save(buf)
    prev = ok(sales.post("/api/ct/import/preview", files={"file": ("c.xlsx", buf.getvalue(), "application/octet-stream")}))
    assert len(prev["updated"]) == 1
    ok(sales.post("/api/ct/import/commit", json={"token": prev["token"], "mapping": prev["mapping"]}))
    parties = ok(sales.get("/api/ct/parties?q=Один"))
    assert len(parties) == 1 and parties[0]["phone"] == "+77019999999" and parties[0]["bank"] == 'АО "Kaspi Bank"'
    S["party"] = parties[0]["id"]


def test_build_contract():
    c = ok(sales.post("/api/ct/contracts", json={
        "company_id": S["company"], "party_id": S["party"], "template_id": S["template"], "date": "2027-01-12",
        "fields": {"subject": "бухгалтерское сопровождение", "valid_until": "2027-12-31"},
        "items": [{"service_id": S["service"], "name": "Бухгалтерское сопровождение", "qty": 12, "unit": "мес.",
                   "price": 150000, "vat_rate": 16}],
        "clauses": {"оплата": 1}}))
    S["id"] = c["id"]
    assert c["number"] == "MB-27/7" and c["status"] == "draft" and not c["missing"] and not c["unfilled"]
    text = "\n".join(b["text"] for b in c["blocks"])
    assert 'ТОО "Клиент Один"' in text and "12 января 2027 г." in text and "1 800 000,00" in text
    assert "100% предоплату" in text  # выбран 2-й вариант пункта «оплата»
    assert "Один миллион восемьсот тысяч тенге 00 тиын" in text
    table = [b for b in c["blocks"] if b["kind"] == "table"][0]
    assert table["rows"][1][1] == "Бухгалтерское сопровождение"
    assert c["labels"][next(b["id"] for b in c["blocks"] if b["text"].startswith("2.2."))] == "п. 2.2"
    # чужой сейлз договор не видит
    assert sales2.get(f"/api/ct/contracts/{c['id']}").status_code == 403
    assert not ok(sales2.get("/api/ct/contracts"))


def _block(c, start):
    return next(b for b in c["blocks"] if b["text"].startswith(start))


def test_portal_flow():
    r = ok(sales.post(f"/api/ct/contracts/{S['id']}/send", json={"client_name": "Сериков А.", "days": 7}))
    assert r["status"] == "client"
    S["token"] = r["url"].rsplit("/", 1)[1]
    assert portal.get(f"/portal/{S['token']}").status_code == 200
    p = ok(portal.get(f"/api/portal/{S['token']}"))
    assert p["can_edit"] and p["party"] == 'ТОО "Клиент Один"'
    pay = next(b for b in p["blocks"] if b["text"].startswith("2.2."))
    resp = next(b for b in p["blocks"] if b["text"].startswith("3.1."))
    new_pay = "2.2. Заказчик оплачивает услуги в течение 30 (тридцати) банковских дней с даты подписания акта."
    assert portal.post(f"/api/portal/{S['token']}/changes", json={"kind": "edit", "block_id": pay["id"],
                                                                  "text": pay["text"] + " "}).status_code == 400
    ok(portal.post(f"/api/portal/{S['token']}/changes", json={"kind": "edit", "block_id": pay["id"], "text": "черновик"}))
    p = ok(portal.post(f"/api/portal/{S['token']}/changes", json={"kind": "edit", "block_id": pay["id"], "text": new_pay}))
    assert len([ch for ch in p["changes"] if ch["block_id"] == pay["id"]]) == 1  # прежняя заменена
    ok(portal.post(f"/api/portal/{S['token']}/changes", json={"kind": "edit", "block_id": resp["id"],
                                                              "text": resp["text"].replace("0,1%", "0,01%")}))
    ok(portal.post(f"/api/portal/{S['token']}/changes", json={"kind": "insert", "block_id": resp["id"],
                                                              "text": "3.2. Исполнитель несёт ответственность за сохранность документов."}))
    ok(portal.post(f"/api/portal/{S['token']}/comments", json={"block_id": pay["id"], "text": "Нам нужна отсрочка"}))
    p = ok(portal.post(f"/api/portal/{S['token']}/submit"))
    assert p["status"] == "review" and not p["can_edit"]
    assert portal.post(f"/api/portal/{S['token']}/changes", json={"kind": "delete", "block_id": pay["id"]}).status_code == 400


def test_lawyer_review():
    c = ok(lawyer.get(f"/api/ct/contracts/{S['id']}"))
    pend = [ch for ch in c["changes"] if ch["status"] == "pending"]
    assert len(pend) == 3 and all(ch["source"] == "portal" for ch in pend)
    pay = next(ch for ch in pend if ch["label"] == "п. 2.2")
    assert "оплата" in pay["risks"] and any(seg["t"] == "ins" and "30" in seg["s"] for seg in pay["diff"])
    resp = next(ch for ch in pend if ch["label"] == "п. 3.1")
    ins = next(ch for ch in pend if ch["kind"] == "insert")
    # сейлз решения по правкам не принимает
    assert sales.post(f"/api/ct/contracts/{S['id']}/changes/{pay['id']}", json={"action": "accept"}).status_code == 403
    assert lawyer.post(f"/api/ct/contracts/{S['id']}/status", json={"action": "approve"}).status_code == 400
    ok(lawyer.post(f"/api/ct/contracts/{S['id']}/changes/{pay['id']}", json={
        "action": "counter", "text": "2.2. Заказчик оплачивает услуги в течение 15 (пятнадцати) банковских дней.",
        "comment": "30 дней не можем, предлагаем 15"}))
    ok(lawyer.post(f"/api/ct/contracts/{S['id']}/changes/{resp['id']}", json={"action": "reject", "comment": "Пеня стандартная"}))
    c = ok(lawyer.post(f"/api/ct/contracts/{S['id']}/changes/{ins['id']}", json={"action": "accept"}))
    assert c["version"] == 3 and c["pending"] == 0
    texts = [b["text"] for b in c["blocks"]]
    assert "2.2. Заказчик оплачивает услуги в течение 15 (пятнадцати) банковских дней." in texts
    assert texts.index("3.2. Исполнитель несёт ответственность за сохранность документов.") == \
        texts.index(next(t for t in texts if t.startswith("3.1."))) + 1
    # подстановка варианта из библиотеки
    blk = _block(c, "4.2.")
    c = ok(lawyer.post(f"/api/ct/contracts/{S['id']}/blocks/{blk['id']}", json={"code": "расторжение", "index": 1}))
    assert _block(c, "4.2.")["text"].startswith("4.2. Договор может быть расторгнут по соглашению")
    diff = ok(lawyer.get(f"/api/ct/contracts/{S['id']}/compare?a=1&b={c['version']}"))
    assert {d["label"] for d in diff} >= {"п. 2.2", "п. 3.2", "п. 4.2"}
    # клиент видит решения и ответ юриста
    p = ok(portal.get(f"/api/portal/{S['token']}"))
    assert {ch["status"] for ch in p["changes"]} == {"accepted", "rejected", "countered"}
    assert any(cm["role"] == "lawyer" and "15" in cm["text"] for cm in p["comments"])
    ok(lawyer.post(f"/api/ct/contracts/{S['id']}/status", json={"action": "return_client", "comment": "Посмотрите ответы"}))


def _edit_docx(content: bytes) -> bytes:
    doc = Document(BytesIO(content))
    ps = doc.paragraphs
    p51 = next(p for p in ps if p.text.startswith("5.1."))
    p51.runs[0].text = p51.text.replace("в суде по месту нахождения Исполнителя", "в суде по месту нахождения Заказчика")
    for r in p51.runs[1:]:
        r.text = ""
    p11 = next(p for p in ps if p.text.startswith("1.1."))
    new = copy.deepcopy(p11._p)
    p11._p.addnext(new)
    from docx.text.paragraph import Paragraph
    np = Paragraph(new, p11._parent)
    np.runs[0].text = "1.3. Услуги оказываются удалённо."
    for r in np.runs[1:]:
        r.text = ""
    p41 = next(p for p in ps if p.text.startswith("4.1."))
    p41._p.getparent().remove(p41._p)
    # правка в режиме рецензирования: вставка от имени юриста клиента
    p12 = next(p for p in ps if p.text.startswith("1.2."))
    ins = OxmlElement("w:ins")
    ins.set(qn("w:id"), "1")
    ins.set(qn("w:author"), "Юрист Клиента")
    ins.set(qn("w:date"), "2027-01-15T10:00:00Z")
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = " (может уточняться дополнительным соглашением)"
    r.append(t)
    ins.append(r)
    p12._p.append(ins)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_word_roundtrip():
    r = sales.get(f"/api/ct/contracts/{S['id']}/word?for_client=1")
    assert r.status_code == 200
    up = ct_docx.read_upload(r.content)
    assert up["contract_id"] == S["id"] and up["version"] == 4
    c = ok(sales.get(f"/api/ct/contracts/{S['id']}"))
    assert c["status"] == "client_word" and c["word_version"] == 4
    # пока Word у клиента, портал правки не принимает
    assert portal.post(f"/api/portal/{S['token']}/changes", json={"kind": "delete", "block_id": c["blocks"][0]["id"]}).status_code == 400
    edited = _edit_docx(r.content)
    res = ok(sales.post(f"/api/ct/contracts/{S['id']}/upload-word", files={"file": ("client.docx", edited, "application/octet-stream")}))
    assert res["base_version"] == 4 and res["identified"] and res["tracked"] and res["changes"] == 4
    c = ok(lawyer.get(f"/api/ct/contracts/{S['id']}"))
    assert c["status"] == "review"
    pend = {(ch["kind"], ch["label"]): ch for ch in c["changes"] if ch["status"] == "pending"}
    assert ("edit", "п. 5.1") in pend and "подсудность" in pend[("edit", "п. 5.1")]["risks"]
    assert ("delete", "п. 4.1") in pend and "Срок действия" in pend[("delete", "п. 4.1")]["fields"]
    assert pend[("edit", "п. 1.2")]["author"] == "Юрист Клиента"
    assert any(k == "insert" for k, _ in pend)
    res = ok(lawyer.post(f"/api/ct/contracts/{S['id']}/accept-all"))
    assert res["accepted"] == 4 and res["pending"] == 0


def test_conflict_when_portal_changed_meanwhile():
    c = ct_logic.st.get("ct_contracts", S["id"])
    blk = c["blocks"][1]
    # правка из старой версии по абзацу, который с тех пор менялся
    ct_logic.st.update("ct_contracts", S["id"], blocks=[{**b, "text": b["text"] + " (изм.)"} if b["id"] == blk["id"] else b
                                                        for b in c["blocks"]])
    c = ct_logic.st.get("ct_contracts", S["id"])
    cid = ct_logic.add_change(c, "edit", "word", "Клиент", block_id=blk["id"], old_text=blk["text"],
                              new_text="другое", base_version=c["version"] - 1)
    assert ct_logic.st.get("ct_changes", cid)["conflict"] == 1
    ct_logic.st.update("ct_changes", cid, status="rejected")
    ct_logic.st.update("ct_contracts", S["id"], blocks=[{**b, "text": blk["text"]} if b["id"] == blk["id"] else b for b in c["blocks"]])


def test_approve_export_sign():
    ok(lawyer.post(f"/api/ct/contracts/{S['id']}/status", json={"action": "approve"}))
    w = sales.get(f"/api/ct/contracts/{S['id']}/word")
    doc = Document(BytesIO(w.content))
    texts = [p.text for p in doc.paragraphs]
    i11 = next(i for i, t in enumerate(texts) if t.startswith("1.1."))
    assert texts[i11 + 1] == "1.3. Услуги оказываются удалённо."
    assert not any(t.startswith("4.1.") for t in texts)
    assert any("месту нахождения Заказчика" in t for t in texts)
    assert any("3.2. Исполнитель несёт" in t for t in texts)
    assert doc.tables[0].cell(1, 1).text == "Бухгалтерское сопровождение"  # таблица услуг на месте
    assert doc.core_properties.identifier.startswith(f"buhflow-contract:{S['id']}:v")
    pdf = sales.get(f"/api/ct/contracts/{S['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    ok(sales.post(f"/api/ct/contracts/{S['id']}/status", json={"action": "signing"}))
    c = ok(sales.post(f"/api/ct/contracts/{S['id']}/signed", files={"file": ("signed.pdf", pdf.content, "application/pdf")}))
    assert c["status"] == "signed"
    assert sales.get(f"/api/ct/contracts/{S['id']}/signed-file").status_code == 200
    assert sales.post(f"/api/ct/contracts/{S['id']}/status", json={"action": "cancel"}).status_code == 400


def test_links_revoke_and_expire():
    assert portal.get("/api/portal/nope").status_code == 404
    ok(sales.delete(f"/api/ct/contracts/{S['id']}/links/{S['token']}"))
    assert portal.get(f"/api/portal/{S['token']}").status_code == 404
    link = ct_logic.st.create_link(S["id"], "x", "", 1, "t")
    ct_logic.st.update("ct_links", link["token"], "token", expires_at="2000-01-01 00:00:00")
    assert portal.get(f"/api/portal/{link['token']}").status_code == 404


def test_template_upload_scan():
    doc = Document()
    doc.add_paragraph("Договор {{договор.номер}} с {{покупатель.наименование}}, {{непонятное.поле}}")
    doc.add_paragraph("{{пункт.конфиденциальность}}")
    buf = BytesIO()
    doc.save(buf)
    res = ok(admin.post("/api/ct/templates", data={"name": "Тест"}, files={"file": ("t.docx", buf.getvalue(), "application/octet-stream")}))
    assert res["unknown"] == ["непонятное.поле"] and res["missing_clauses"] == ["конфиденциальность"]
    res2 = ok(admin.post("/api/ct/templates", data={"template_id": str(res["id"])}, files={"file": ("t.docx", buf.getvalue(), "application/octet-stream")}))
    assert res2["version"] == 2
    assert admin.post("/api/ct/templates", files={"file": ("t.pdf", b"x", "application/pdf")}).status_code == 400
    assert db.get_setting("ct_import_mapping")["bin"] == "БИН"


def test_login_helper_still_works():
    login()
