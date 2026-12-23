"""ИИ-помощник: список дел для человека и чат.

«Мои дела» — то, что сделал ИИ (или BuhFlow), но что должен проверить или провести человек,
чтобы ничего не потерялось. Список собирается из статусов документов: как только человек
одобрил, провёл или отклонил документ, пункт исчезает сам.
"""
import re

from . import db, llm, skills
from .schema import INCOMING, KINDS

SENT_INVOICE = "Счёт отправлен клиенту"


def _money(x) -> str:
    try:
        return f"{float(x):,.0f}".replace(",", " ") + " ₸"
    except (TypeError, ValueError):
        return ""


def _what(d: dict) -> str:
    """Короткое описание документа: вид, номер, контрагент, сумма."""
    data = d.get("data") or {}
    party = (data.get("seller") if d["kind"] in INCOMING else data.get("buyer")) or {}
    parts = [KINDS.get(d["kind"], "Документ")]
    if data.get("number"):
        parts.append(f"№ {data['number']}")
    if party.get("name"):
        parts.append(party["name"])
    if data.get("total"):
        parts.append(_money(data["total"]))
    return ", ".join(parts)


def _onec_numbers(d: dict) -> str:
    nums = [f"{o.get('title', '')} № {o.get('number') or '—'}" for o in d.get("onec") or []
            if not o.get("skipped") and not o.get("posted")]
    return "; ".join(nums)


def todo_items() -> list[dict]:
    """Дела для человека. group: do — сделать самому, wait — ждём других."""
    onec_on = bool(db.get_setting("onec").get("enabled"))
    items = []
    for d in db.list_documents(status="review,approved,sent,error,clarify", limit=500):
        errs = sum(1 for i in d.get("issues") or [] if i.get("level") == "error")
        warns = sum(1 for i in d.get("issues") or [] if i.get("level") == "warning")
        it = {"doc_id": d["id"], "status": d["status"], "what": _what(d), "updated_at": d["updated_at"],
              "group": "do"}
        if d["status"] == "review":
            it["action"] = "Проверить и одобрить"
            note = []
            if errs:
                note.append(f"ошибок: {errs}")
            if warns:
                note.append(f"предупреждений: {warns}")
            it["done_by_ai"] = "ИИ распознал документ" + (f" ({', '.join(note)})" if note else ", замечаний нет")
        elif d["status"] == "approved":
            if onec_on:
                continue  # BuhFlow сам отправит в 1С в ближайшую минуту
            it["action"] = "Загрузить в 1С"
            it["done_by_ai"] = "Одобрен; подключение к 1С выключено — выгрузите Excel или включите подключение"
        elif d["status"] == "sent":
            it["action"] = "Провести в 1С"
            nums = _onec_numbers(d)
            it["done_by_ai"] = "BuhFlow создал в 1С черновик" + (f": {nums}" if nums else "")
        elif d["status"] == "error":
            it["action"] = "Разобраться с ошибкой"
            it["done_by_ai"] = (d.get("error") or "Документ не обработан")[:200]
        else:  # clarify
            it["action"] = "Ждём ответ контрагента"
            it["done_by_ai"] = "ИИ запросил недостающие данные"
            it["group"] = "wait"
        items.append(it)

    # счета клиентам, которые одобрены, но ещё не отправлены клиенту
    mailed = db.docs_with_event(SENT_INVOICE)
    for d in db.list_documents(status="approved,sent,posted", kind="invoice_out", limit=200):
        if d["id"] in mailed:
            continue
        items.append({"doc_id": d["id"], "status": d["status"], "what": _what(d), "updated_at": d["updated_at"],
                      "group": "do", "action": "Отправить счёт клиенту",
                      "done_by_ai": "Счёт готов (PDF), клиенту ещё не отправлен"})
    order = {"Разобраться с ошибкой": 0, "Проверить и одобрить": 1, "Провести в 1С": 2, "Загрузить в 1С": 3,
             "Отправить счёт клиенту": 4, "Ждём ответ контрагента": 9}
    items.sort(key=lambda i: (order.get(i["action"], 5), i["doc_id"]))
    return items


def todo_summary(items: list[dict] | None = None) -> str:
    items = todo_items() if items is None else items
    if not items:
        return "Дел нет: всё проверено и проведено."
    counts: dict[str, int] = {}
    for i in items:
        counts[i["action"]] = counts.get(i["action"], 0) + 1
    lines = [f"- {a}: {n}" for a, n in counts.items()]
    top = [f"  • №{i['doc_id']}: {i['action'].lower()} — {i['what']}" for i in items if i["group"] == "do"][:5]
    return "\n".join(lines + (["Первые по очереди:"] + top if top else []))


# ---------- чат ----------

_CREATE = re.compile(r"выстав|созда|оформ|сдела|подготов|сформир|составь|составить|нужен сч|нужно сч", re.I)
_DOC = re.compile(r"сч[её]т|акт|накладн|фактур|авр", re.I)
_OTHER_DOC = re.compile(r"\bакт|накладн|фактур|\bавр", re.I)
_TODO = re.compile(r"\bдел(а|о|ам|ах|у)?\b|задач|осталось|провест|провед|провери|висит|не забы|напомн|что сегодня", re.I)
# «Как оформить счёт-фактуру?» — вопрос о правилах, а не просьба создать документ или показать дела
_ASK = re.compile(r"\s*(как|какой|какая|какие|каким|какую|в какой|в какие|до какого|сколько|когда|кто|зачем|почему|"
                  r"нужн[оаы]? ли|можно ли|надо ли|обязан|должен|что такое|что будет|чем)\b", re.I)
_MY_TODO = re.compile(r"осталось|висит|у меня|\bдел(а|ам|ах)\b", re.I)

HELP = ("Я умею:\n"
        "- выставить счёт клиенту по фразе: «Выставь счёт ТОО Альфа, БИН 123456789012, консультация 50 000 тг»;\n"
        "- рассказать, что осталось проверить или провести: «Что у меня по делам?»;\n"
        "- ответить на вопрос по налогам и бухучёту Казахстана со ссылкой на закон: «Какой срок сдачи НДС?»;\n"
        "- ответить на вопрос по работе с BuhFlow и 1С.")


def _create_from_chat(message: str, who: str) -> tuple[str, int | None]:
    if _OTHER_DOC.search(message) and not re.search(r"сч[её]т на оплату|сч[её]т клиенту|выстав", message, re.I):
        return ("По фразе я пока готовлю только счёт на оплату клиенту. Акт, накладную и счёт-фактуру "
                "создайте через «＋ Документ вручную» — там можно выбрать клиента из справочника 1С."), None
    doc_id = db.create_document(source="chat", subject=message[:120], created_by=who,
                                text=f"Заявка из чата BuhFlow (просьба выставить счёт клиенту):\n{message}")
    db.log(doc_id, "Запрос в чате", message[:500], who)
    return (f"Принял. Готовлю черновик счёта — документ №{doc_id}. Через минуту он появится в «На проверку»: "
            "проверьте клиента и сумму, потом одобрите. Без вашего одобрения ничего не уйдёт ни в 1С, ни клиенту."), doc_id


def answer(message: str, who: str = "") -> dict:
    """Отвечает на сообщение в чате. Возвращает {"text", "doc_id"}."""
    message = (message or "").strip()
    if not message:
        raise db.UserError("Напишите сообщение")
    db.chat_add("user", message, who)
    doc_id = None
    about_law = bool(_ASK.match(message)) and not _MY_TODO.search(message) and bool(skills.select(message))
    if not about_law and _CREATE.search(message) and _DOC.search(message):
        text, doc_id = _create_from_chat(message, who)
    elif not about_law and _TODO.search(message):
        text = "Вот что сейчас ждёт вас:\n" + todo_summary() + "\nВсе пункты — в разделе «Мои дела»."
    elif re.fullmatch(r"(помощь|help|что ты умеешь\??|\?)", message, re.I):
        text = HELP
    else:
        hist = [{"role": "assistant" if m["role"] == "ai" else "user", "content": m["text"]}
                for m in db.chat_history(12)]
        laws = skills.select_for_chat([m["content"] for m in hist if m["role"] == "user"])
        try:
            text = llm.chat(hist, todo_summary(), skills.prompt(laws))
            if laws:
                text += "\n\n" + skills.footer(laws)
        except llm.AIError as e:
            if laws:  # справочник лежит в программе и работает без ИИ
                text = (f"ИИ сейчас недоступен ({e}). Вот что есть в справочнике по законам:\n\n"
                        f"{laws[0]['text'].removeprefix('## ')}\n\n{skills.footer(laws[:1])}")
            else:
                text = f"ИИ сейчас недоступен ({e}).\n\n{HELP}"
    db.chat_add("ai", text, "ИИ", doc_id)
    return {"text": text, "doc_id": doc_id}
