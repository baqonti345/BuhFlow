"""Справочники по законам РК: формат файлов, подбор разделов, суммы в тенге, чат."""
import datetime as dt
import re

import httpx
import pytest

from tests.test_all import client, login  # первым: задаёт папку данных до импорта app
from app import assistant, llm, skills

LAWS = sorted(p.parent.name for p in skills.SKILLS_DIR.glob("zakon-*/SKILL.md"))
MRP = {2026: 4325, 2027: 4693}
MZP = {2026: 85000, 2027: 110000}


def titles(question):
    return [f"{s['skill']}: {s['title']}" for s in skills.select(question)]


def num(text):
    return int(re.sub(r"\D", "", text))


@pytest.mark.parametrize("name", LAWS)
def test_file_format(name):
    meta, body = skills.parse((skills.SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8"))
    assert meta["name"] == name and meta["description"] and meta["triggers"]
    assert all(u.strip().startswith("https://") for u in meta["sources"].split(","))
    assert dt.date.fromisoformat(meta["checked"]) <= dt.date.fromisoformat(meta["valid_until"])
    parts = body.split("\n## ")[1:]
    assert parts and all(len(p) < 3000 for p in parts)  # раздел должен помещаться в подсказку
    assert skills.load(name) == body


def test_load_rejects_paths():
    with pytest.raises(ValueError):
        skills.load("../config")


def test_thresholds_match_mrp_and_mzp():
    text = skills.load("zakon-pokazateli")
    rows = re.findall(r"^\| ([\d ]+) (МРП|МЗП) \|[^|]*\| ([\d ]+) \| ([\d ]+) \|$", text, re.M)
    assert len(rows) == 14
    for n, unit, y26, y27 in rows:
        base = MRP if unit == "МРП" else MZP
        assert (num(y26), num(y27)) == (num(n) * base[2026], num(n) * base[2027]), n


@pytest.mark.parametrize("year,opvr", [(2026, 0.035), (2027, 0.045)])
def test_salary_example(year, opvr):
    """Пример в справочнике должен совпадать с расчётом по ставкам."""
    pay = 200000
    opv, vosms = pay * 0.10, pay * 0.02
    ipn = (pay - opv - vosms - 30 * MRP[year]) * 0.10
    so = min(max(pay - opv, MZP[year]), 7 * MZP[year]) * 0.05
    sn = max(pay - opv - vosms, 14 * MRP[year]) * 0.06
    text = skills.load("zakon-zarplata")
    part = text.split(f"200 000 в {year} году\n")[1].split("\n## ")[0].replace(" ", "")
    for value in (opv, vosms, ipn, pay - opv - vosms - ipn, pay * opvr, so, pay * 0.03, sn):
        assert re.search(rf"(?<!\d){round(value)}(?!\d)", part), value


@pytest.mark.parametrize("line,total", [("Доли в 2026", 100), ("Доли в 2027", 100)])
def test_single_payment_shares(line, total):
    row = next(x for x in skills.load("zakon-zarplata").splitlines() if x.startswith(line))
    assert round(sum(float(x.replace(",", ".")) for x in re.findall(r"([\d,]+)%", row)), 1) == total


@pytest.mark.parametrize("question,expected", [
    ("Какая ставка НДС?", "zakon-nds: Ставки НДС"),
    ("Когда вставать на учёт по НДС?", "zakon-nds: Когда вставать на учёт по НДС"),
    ("Какой срок сдачи НДС за 4 квартал?", "zakon-sroki: Сроки каждый квартал"),
    ("Купили у ИП на упрощёнке, можно на вычет по КПН?", "zakon-kpn: Что нельзя взять на вычет по КПН"),
    ("За сколько дней выписать ЭСФ?", "zakon-esf: Сроки выписки ЭСФ: за сколько дней выписать"),
    ("Как исправить счёт-фактуру?",
     "zakon-esf: Как исправить счёт-фактуру: исправленный, дополнительный ЭСФ, отзыв"),
    ("Сколько ОПВР в 2027 году?", "zakon-zarplata: Ставки с зарплаты по годам"),
    ("Сколько платит ИП за себя?", "zakon-zarplata: Платежи ИП за себя"),
    ("Ставка единого платежа", "zakon-zarplata: Единый платёж"),
    ("Какой проводкой провести покупку товара?", "zakon-provodki: Проводки: покупка товара и услуг"),
    ("Что изменится в плане счетов?", "zakon-plan-schetov: Что меняется в плане счетов с 1 января 2027"),
    ("Как часто проводить инвентаризацию?", "zakon-pervichnye-dokumenty: Инвентаризация: как часто проводить"),
    ("Нужна ли доверенность?", "zakon-pervichnye-dokumenty: Доверенность (форма Д-1)"),
])
def test_select(question, expected):
    assert expected in titles(question)


@pytest.mark.parametrize("question", ["Как подключить 1С?", "Привет", "Какие счета ждут оплаты?",
                                      "Какие документы осталось провести?"])
def test_select_ignores_other_questions(question):
    assert skills.select(question) == []


def test_follow_up_uses_previous_question():
    assert skills.select_for_chat(["Какая ставка ОПВР?", "а в 2027?"])
    assert not skills.select_for_chat(["Какая ставка ОПВР?", "Как подключить 1С?"])


def test_prompt_is_small_and_warns_when_outdated():
    found = skills.select("Какая ставка НДС?")
    text = skills.prompt(found, dt.date(2026, 12, 23))
    assert "Сегодня 23.12.2026" in text and "16%" in text and "устареть" not in text
    assert len(text) < skills.MAX_CHARS + 1000
    assert "устареть" in skills.prompt(found, dt.date(2028, 1, 10))
    assert "устареть" in skills.footer(found, dt.date(2028, 1, 10))


def test_laws_reach_the_model(monkeypatch):
    sent = {}

    def post(url, **kw):
        sent.update(kw["json"])
        return httpx.Response(200, json={"message": {"content": "16%"}})
    monkeypatch.setattr(llm.httpx, "post", post)
    login()
    r = client.post("/api/chat", json={"text": "Какая ставка НДС?"}).json()
    system = sent["messages"][0]["content"]
    assert "Ставки НДС" in system and "Oper AI" in system and "{name}" not in system
    assert r["text"].startswith("16%") and "adilet.zan.kz" in r["text"] and "23.12.2026" in r["text"]
    client.post("/api/chat", json={"text": "Как подключить 1С?"})
    assert "Вопрос о законодательстве" not in sent["messages"][0]["content"]


def test_chat_routing(monkeypatch):
    """Вопрос о правилах идёт к ИИ, просьба создать счёт и вопрос о делах работают как раньше."""
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "ОТВЕТ ИИ")
    login()
    for q in ("Как оформить счёт-фактуру?", "Какой проводкой провести покупку товара?"):
        assert client.post("/api/chat", json={"text": q}).json()["text"].startswith("ОТВЕТ ИИ")
    for q in ("Какие счёт-фактуры осталось проверить?", "Что надо провести?"):
        assert "Мои дела" in client.post("/api/chat", json={"text": q}).json()["text"]
    r = client.post("/api/chat", json={"text": "Выставь счёт ТОО Альфа, консультация 50 000 тг с НДС"}).json()
    assert r["doc_id"]


def test_reference_works_without_ai(monkeypatch):
    def down(*a, **k):
        raise llm.AIError("нет связи")
    monkeypatch.setattr(llm, "chat", down)
    login()
    text = client.post("/api/chat", json={"text": "Какая ставка НДС?"}).json()["text"]
    assert "Ставки НДС" in text and "16%" in text and "Источник" in text
    assert assistant.HELP in client.post("/api/chat", json={"text": "Как подключить 1С?"}).json()["text"]
