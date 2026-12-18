"""ИИ-распознавание документов.

По умолчанию — локальная модель через Ollama (данные не покидают компьютер).
Также поддерживается любой сервис с OpenAI-совместимым API (LM Studio, vLLM, OpenAI).
ИИ только заполняет поля по схеме — решения принимают проверки и человек.
"""
import base64
import json
import re

import httpx

from . import db

PARTY = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in ("name", "bin", "iik", "bik", "bank", "kbe", "address")},
    "required": ["name", "bin", "iik", "bik", "bank", "kbe", "address"],
}

SCHEMA = {
    "type": "object",
    "properties": {
        "doc_type": {"type": "string", "enum": ["invoice", "sf", "avr", "waybill", "request", "other"]},
        "number": {"type": "string"},
        "date": {"type": "string"},
        "turnover_date": {"type": "string"},
        "due_date": {"type": "string"},
        "esf_number": {"type": "string"},
        "seller": PARTY,
        "buyer": PARTY,
        "contract": {"type": "string"},
        "currency": {"type": "string"},
        "vat_rate": {"type": ["number", "null"]},
        "prices_include_vat": {"type": "boolean"},
        "lines": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "qty": {"type": "number"}, "unit": {"type": "string"},
                           "price": {"type": "number"}, "amount": {"type": "number"},
                           "vat_amount": {"type": "number"}},
            "required": ["name", "qty", "unit", "price", "amount"]}},
        "total": {"type": "number"},
        "vat_amount": {"type": "number"},
        "knp": {"type": "string"},
        "purpose": {"type": "string"},
        "notes": {"type": "string"},
    },
    "required": ["doc_type", "number", "date", "seller", "buyer", "lines", "total", "vat_amount", "vat_rate", "currency"],
}

SYSTEM = """Ты — помощник бухгалтера в Казахстане. Извлеки данные из документа строго по JSON-схеме.

Виды документов (поле doc_type):
- "invoice" — СЧЁТ НА ОПЛАТУ. Продавец (seller) = поставщик/бенефициар: его ИИК (IBAN, начинается с KZ), БИК, КБе, банк. Покупатель (buyer) = плательщик.
- "sf" — СЧЁТ-ФАКТУРА (в т.ч. ЭСФ). Продавец = поставщик, покупатель = получатель. Ищи «дата совершения оборота» (turnover_date) и регистрационный номер ЭСФ (esf_number), если есть.
- "avr" — АКТ ВЫПОЛНЕННЫХ РАБОТ (ОКАЗАННЫХ УСЛУГ), форма Р-1. Исполнитель = seller, заказчик = buyer. Строки — работы и услуги.
- "waybill" — НАКЛАДНАЯ НА ОТПУСК ЗАПАСОВ НА СТОРОНУ (форма З-2) или товарная накладная. «Организация (ИП)» в шапке и «Организация — отправитель» = seller; «Организация — получатель» = buyer. Строки — товары с количеством и единицей.
ИИК, БИК и банк в документе почти всегда принадлежат продавцу (seller) — записывай их в seller вместе с его названием и БИН.
Если документ одновременно и счёт-фактура, и акт/накладная — выбирай "sf".
- "request" — письмо или заявка с просьбой ВЫСТАВИТЬ НАМ счёт клиенту: buyer = клиент (кому выставить), seller оставь пустым.
- "other" — всё остальное (договор, реклама, письмо без документа).

Правила:
- НИЧЕГО не выдумывай. Если значения нет в документе — пустая строка "" (для чисел 0).
- БИН/ИИН — ровно 12 цифр без пробелов. ИИК — KZ и 18 символов без пробелов. БИК — 8 латинских букв/цифр.
- Даты в формате ГГГГ-ММ-ДД. Числа — без пробелов, дробная часть через точку.
- total — итог К ОПЛАТЕ (с НДС). vat_amount — сумма НДС (0, если без НДС). vat_rate — ставка в процентах (16, 12, 10, 5, 0) или null, если «без НДС».
- prices_include_vat — true, если цены в строках указаны с НДС.
- lines — все строки таблицы товаров/услуг: name, qty, unit (шт, услуга, кг...), price, amount.
- knp — код назначения платежа (3 цифры), если указан. purpose — назначение платежа, если указано.
- currency — KZT, USD, RUB или EUR."""


class AIError(Exception):
    pass


def _cfg() -> dict:
    return db.get_setting("ai")


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise AIError("ИИ вернул ответ не в формате JSON")


def _user_prompt(text: str, extra: str, our_company: dict) -> str:
    parts = []
    if our_company.get("bin"):
        parts.append(f"Наша компания: {our_company.get('name', '')}, БИН {our_company['bin']}. "
                     "Это поможет понять, кто продавец, а кто покупатель.")
    if extra:
        parts.append("Сопроводительный текст (письмо/уточнения):\n" + extra[:6000])
    if text:
        parts.append("Текст документа:\n" + text[:20000])
    else:
        parts.append("Документ — на изображениях.")
    parts.append("Верни только JSON.")
    return "\n\n".join(parts)


# Для тестов можно подменить ответ ИИ
_mock_response: dict | None = None


def set_mock(response: dict | None) -> None:
    global _mock_response
    _mock_response = response


def recognize(text: str, images: list[bytes], extra: str = "") -> tuple[dict, str]:
    """Возвращает (данные, сырой ответ модели)."""
    if _mock_response is not None:
        return json.loads(json.dumps(_mock_response)), "mock"
    cfg = _cfg()
    prompt = _user_prompt(text, extra, db.get_setting("company"))
    model = cfg["vision_model"] if images and not text else cfg["model"]
    if cfg["provider"] == "openai":
        raw = _openai(cfg, model, prompt, images)
    else:
        raw = _ollama(cfg, model, prompt, images)
    return _parse_json(raw), raw


def _ollama(cfg: dict, model: str, prompt: str, images: list[bytes]) -> str:
    msg = {"role": "user", "content": prompt}
    if images:
        msg["images"] = [base64.b64encode(i).decode() for i in images]
    body = {"model": model, "stream": False, "format": SCHEMA,
            "messages": [{"role": "system", "content": SYSTEM}, msg],
            "options": {"temperature": 0, "num_ctx": 16384}}
    try:
        r = httpx.post(cfg["url"].rstrip("/") + "/api/chat", json=body, timeout=float(cfg.get("timeout") or 300))
    except httpx.HTTPError as e:
        raise AIError(f"Ollama недоступна по адресу {cfg['url']}: {e}. Запущена ли Ollama?")
    if r.status_code == 404:
        raise AIError(f"Модель «{model}» не найдена в Ollama. Скачайте её: ollama pull {model}")
    if r.status_code != 200:
        raise AIError(f"Ollama ответила ошибкой {r.status_code}: {r.text[:300]}")
    return r.json()["message"]["content"]


def _openai(cfg: dict, model: str, prompt: str, images: list[bytes]) -> str:
    content: list | str = prompt
    if images:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(i).decode()}}
            for i in images]
    body = {"model": model, "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": SYSTEM + "\n\nJSON-схема:\n" + json.dumps(SCHEMA, ensure_ascii=False)},
                         {"role": "user", "content": content}]}
    headers = {"Authorization": f"Bearer {cfg.get('api_key') or 'none'}"}
    url = cfg["url"].rstrip("/")
    if not url.endswith("/v1"):
        url += "/v1"
    try:
        r = httpx.post(url + "/chat/completions", json=body, headers=headers,
                       timeout=float(cfg.get("timeout") or 300))
    except httpx.HTTPError as e:
        raise AIError(f"ИИ-сервис недоступен: {e}")
    if r.status_code != 200:
        raise AIError(f"ИИ-сервис ответил ошибкой {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"]


def test_connection() -> dict:
    """Проверка: доступен ли сервис и скачаны ли модели."""
    cfg = _cfg()
    if cfg["provider"] == "openai":
        try:
            url = cfg["url"].rstrip("/")
            url = url if url.endswith("/v1") else url + "/v1"
            r = httpx.get(url + "/models", headers={"Authorization": f"Bearer {cfg.get('api_key') or 'none'}"}, timeout=15)
            r.raise_for_status()
            names = [m["id"] for m in r.json().get("data", [])]
        except Exception as e:
            return {"ok": False, "message": f"Нет связи: {e}"}
    else:
        try:
            r = httpx.get(cfg["url"].rstrip("/") + "/api/tags", timeout=15)
            r.raise_for_status()
            names = [m["name"] for m in r.json().get("models", [])]
        except Exception as e:
            return {"ok": False, "message": f"Ollama недоступна по адресу {cfg['url']}. Установите и запустите Ollama. ({e})"}

    def has(model):
        return any(n == model or n.split(":")[0] == model or n == model + ":latest" for n in names)

    missing = [m for m in {cfg["model"], cfg["vision_model"]} if m and not has(m)]
    if missing:
        return {"ok": False, "models": names,
                "message": "Связь есть, но не скачаны модели: " + ", ".join(missing)
                           + ". Выполните: " + "; ".join(f"ollama pull {m}" for m in missing)}
    return {"ok": True, "models": names, "message": "Связь есть, модели на месте"}


# ---------- свободный чат с помощником ----------

CHAT_SYSTEM = """Ты — ИИ-помощник бухгалтера в программе BuhFlow (Казахстан, 1С:Бухгалтерия для Казахстана).
BuhFlow распознаёт счета, счёт-фактуры, акты и накладные, проверяет их, после одобрения человеком
создаёт черновик в 1С (без проведения), а бухгалтер проводит его в 1С сам.
Отвечай по-русски, коротко и простыми словами. Опирайся на сводку о текущих делах ниже.
Не выдумывай номера, суммы и контрагентов, которых нет в сводке. Ничего не проводи и не отправляй сам:
ты можешь только подсказать. Чтобы создать счёт клиенту, человек пишет в этот чат, например:
«Выставь счёт ТОО Альфа, БИН …, услуги 50 000 тг»."""

_chat_mock: str | None = None


def set_chat_mock(text: str | None) -> None:
    global _chat_mock
    _chat_mock = text


def _complete(system: str, messages: list[dict], temperature: float = 0.3) -> str:
    """Один текстовый ответ модели (Ollama или OpenAI-совместимый сервис)."""
    cfg = _cfg()
    msgs = [{"role": "system", "content": system}] + messages
    timeout = float(cfg.get("timeout") or 300)
    try:
        if cfg["provider"] == "openai":
            url = cfg["url"].rstrip("/")
            if not url.endswith("/v1"):
                url += "/v1"
            r = httpx.post(url + "/chat/completions", timeout=timeout,
                           headers={"Authorization": f"Bearer {cfg.get('api_key') or 'none'}"},
                           json={"model": cfg["model"], "temperature": temperature, "messages": msgs})
            if r.status_code != 200:
                raise AIError(f"ИИ-сервис ответил ошибкой {r.status_code}: {r.text[:300]}")
            return r.json()["choices"][0]["message"]["content"].strip()
        r = httpx.post(cfg["url"].rstrip("/") + "/api/chat", timeout=timeout,
                       json={"model": cfg["model"], "stream": False, "messages": msgs,
                             "options": {"temperature": temperature, "num_ctx": 16384}})
    except httpx.HTTPError as e:
        raise AIError(f"ИИ недоступен: {e}")
    if r.status_code != 200:
        raise AIError(f"Ollama ответила ошибкой {r.status_code}: {r.text[:300]}")
    return r.json()["message"]["content"].strip()


def chat(messages: list[dict], context: str) -> str:
    """Обычный текстовый ответ помощника. messages: [{"role": "user"|"assistant", "content": ...}]."""
    if _chat_mock is not None:
        return _chat_mock
    return _complete(CHAT_SYSTEM + "\n\nСводка на сейчас:\n" + context, messages[-12:])


HR_EDIT_SYSTEM = """Ты помогаешь кадровику править документ Word (трудовой договор, приказ, доп. соглашение).
Тебе дают текст документа по абзацам и просьбу, что поменять. Ты не переписываешь документ целиком,
а возвращаешь точечные правки. Верни ТОЛЬКО JSON:
{"changes": [{"find": "точный фрагмент из текста", "replace": "новый текст"}],
 "insert": [{"after": "точный фрагмент абзаца, после которого вставить", "text": "текст нового абзаца"}],
 "note": "что сделать не получилось или что стоит проверить человеку, иначе пустая строка"}

Правила:
- "find" и "after" копируй из текста документа символ в символ (регистр, пробелы, кавычки). Бери фрагмент
  достаточно длинный, чтобы он не путался с другим местом, но не весь абзац, если меняется одно слово.
- Меняешь человека — замени ФИО во ВСЕХ формах, которые есть в тексте: именительный, родительный, дательный
  падеж, «Фамилия И.О.», инициалы. Каждую форму — отдельной правкой.
- Меняешь оклад цифрами — поменяй и сумму прописью, если она есть. Даты пиши в том же формате, что в документе.
- Удалить текст — "replace": "". Новый пункт или абзац — через "insert".
- Не трогай то, о чём не просили. Ничего не выдумывай: если для правки не хватает данных, не делай её
  и напиши об этом в "note".
- Если просят заменить данные на поля шаблона, ставь поля в фигурных скобках: {ФИО}, {ИИН}, {Должность}."""

_hr_edit_mock = None


def set_hr_edit_mock(value) -> None:
    """Для тестов: dict — готовый ответ, Exception — ошибка ИИ, None — настоящий вызов."""
    global _hr_edit_mock
    _hr_edit_mock = value


def hr_edit_plan(doc_text: str, request: str) -> dict:
    """Просит ИИ составить правки документа. Возвращает {"changes": [...], "insert": [...], "note": ""}."""
    if isinstance(_hr_edit_mock, Exception):
        raise _hr_edit_mock
    if _hr_edit_mock is not None:
        return json.loads(json.dumps(_hr_edit_mock))
    prompt = ("Текст документа (каждый абзац с новой строки):\n" + doc_text +
              "\n\nЧто нужно поменять:\n" + request.strip() + "\n\nВерни только JSON.")
    raw = _complete(HR_EDIT_SYSTEM, [{"role": "user", "content": prompt}], temperature=0.1)
    data = _parse_json(raw)
    if not isinstance(data, dict):
        raise AIError("ИИ вернул ответ не в том виде")
    return data
