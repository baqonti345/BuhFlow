"""Тестовые данные для модуля договоров — чтобы сразу посмотреть весь путь договора.

    python -m tools.demo_contracts

Создаёт пользователей «Сейлз» и «Юрист», компанию группы, услуги, двух клиентов и два договора:
один уже на проверке у юриста с правками клиента, второй — у клиента (ссылка на портал печатается в конце).
Повторный запуск ничего не дублирует.
"""
import os

os.environ["BUH_WORKER"] = "0"  # фоновая очередь не нужна

from fastapi.testclient import TestClient  # noqa: E402

from app import config, ct_store as st, db, kz  # noqa: E402
from app.web import app  # noqa: E402

PASSWORD = "demo12345"
IIK = "KZ86125KZT5004100100"


def make_bin(prefix11: str) -> str:
    for d in "0123456789":
        if kz.check_bin(prefix11 + d):
            return prefix11 + d
    return make_bin(str(int(prefix11) + 1).zfill(11))


def login(username: str) -> TestClient:
    c = TestClient(app)
    r = c.post("/api/login", json={"username": username, "password": PASSWORD})
    r.raise_for_status()
    return c


def main() -> None:
    with TestClient(app):  # создаёт таблицы и образец шаблона
        pass
    users = {u["username"] for u in db.list_users()}
    for login_, role, name in (("sales", "sales", "Айгерим (сейлз)"), ("lawyer", "lawyer", "Данияр (юрист)")):
        if login_ not in users:
            db.add_user(login_, PASSWORD, role, name)
    if st.select("ct_contracts"):
        print("Тестовые договоры уже есть — ничего не меняю.")
        return _print_links()

    co_id = st.insert("ct_companies", name='ТОО "MyBPO"', bin=make_bin("15054003333"), iik=IIK, bik="HSBKKZKX",
                      bank='АО "Народный банк Казахстана"', address="г. Алматы, ул. Сатпаева, 1",
                      signer="директора Абенова Д.К.", basis="Устава", city="г. Алматы",
                      number_prefix="MB-{ГГ}/", number_next=1)
    st.insert("ct_services", name="Бухгалтерское сопровождение", unit="мес.", price=150000, vat_rate=16, company_ids=[])
    st.insert("ct_services", name="Кадровое делопроизводство", unit="мес.", price=80000, vat_rate=16, company_ids=[])

    s = login("sales")
    party = s.post("/api/ct/parties", json={
        "name": 'ТОО "Алатау Логистик"', "bin": make_bin("18084005551"), "address": "г. Астана, пр. Мангилик Ел, 55",
        "bank": 'АО "Kaspi Bank"', "bik": "CASPKZKA", "iik": IIK, "contact": "Сериков Арман",
        "phone": "+7 701 000 00 01", "email": "a.serikov@alatau.kz", "signer": "директора Серикова А.Б.",
        "basis": "Устава"}).json()
    s.post("/api/ct/parties", json={"name": 'ИП "Жанар"', "bin": make_bin("20084007771"), "signer": "Жанар Е."})
    tpl = s.get("/api/ct/templates").json()[0]

    def contract(subject, items, clauses):
        c = s.post("/api/ct/contracts", json={
            "company_id": co_id, "party_id": party["id"], "template_id": tpl["id"], "date": db.now()[:10],
            "fields": {"subject": subject, "valid_until": f"{int(db.now()[:4]) + 1}-12-31"},
            "items": items, "clauses": clauses}).json()
        r = s.post(f"/api/ct/contracts/{c['id']}/send", json={"client_name": "Сериков Арман", "days": 30}).json()
        return r["url"].rsplit("/", 1)[1]

    # 1) договор на проверке у юриста: клиент уже внёс правки в портале
    tok = contract("бухгалтерское и кадровое сопровождение деятельности Заказчика",
                   [{"name": "Бухгалтерское сопровождение", "qty": 12, "unit": "мес.", "price": 150000, "vat_rate": 16},
                    {"name": "Кадровое делопроизводство", "qty": 12, "unit": "мес.", "price": 80000, "vat_rate": 16}],
                   {"оплата": 0})
    client = TestClient(app)
    blocks = client.get(f"/api/portal/{tok}").json()["blocks"]
    pay = next(b for b in blocks if b["text"].startswith("2.2."))
    resp = next(b for b in blocks if b["text"].startswith("3.1."))
    client.post(f"/api/portal/{tok}/changes", json={"kind": "edit", "block_id": pay["id"],
                                                    "text": pay["text"].replace("10 (десяти)", "30 (тридцати)")})
    client.post(f"/api/portal/{tok}/changes", json={"kind": "edit", "block_id": resp["id"],
                                                    "text": resp["text"].replace("0,1%", "0,01%").replace("10%", "3%")})
    client.post(f"/api/portal/{tok}/changes", json={"kind": "insert", "block_id": resp["id"],
                                                    "text": "3.2. Исполнитель несёт ответственность за сохранность переданных ему документов."})
    client.post(f"/api/portal/{tok}/comments", json={"block_id": pay["id"], "text": "Бюджет согласуется ежемесячно, 10 дней мало"})
    client.post(f"/api/portal/{tok}/submit")

    # 2) договор у клиента — откройте ссылку и попробуйте править как клиент
    contract("кадровое делопроизводство",
             [{"name": "Кадровое делопроизводство", "qty": 6, "unit": "мес.", "price": 80000, "vat_rate": 16}],
             {"оплата": 2})
    print("Готово.")
    _print_links()


def _print_links() -> None:
    base = f"http://localhost:{config.PORT}"
    print(f"\nВход: {base}/login — сейлз: sales / {PASSWORD}, юрист: lawyer / {PASSWORD}")
    for c in st.select("ct_contracts", "status='client'"):
        for link in st.links(c["id"]):
            if not link["revoked"]:
                print(f"Портал клиента (договор № {c['number']}): {base}/portal/{link['token']}")


if __name__ == "__main__":
    main()
