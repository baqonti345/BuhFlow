"""ИИ-распознавание документов.

По умолчанию — локальная модель через Ollama (данные не покидают компьютер).
Также поддерживается любой сервис с OpenAI-совместимым API (LM Studio, vLLM, OpenAI).
ИИ только заполняет поля по схеме — решения принимают проверки и человек.
"""
import base64
import json
import re

import httpx

from . import config, db, doc_skills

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

SYSTEM = """Ты — """ + config.AI_NAME + """, помощник бухгалтера в Казахстане. Извлеки данные из документа строго по JSON-схеме.

Поле doc_type: "invoice" — счёт на оплату, "sf" — счёт-фактура (в т.ч. ЭСФ), "avr" — акт выполненных работ, "waybill" — накладная,
"request" — письмо с просьбой ВЫСТАВИТЬ НАМ счёт клиенту (buyer = клиент, seller пустой), "other" — всё остальное.
Если документ одновременно и счёт-фактура, и акт или накладная — выбирай "sf".
seller — тот, кто продаёт или выполняет работу; buyer — тот, кто платит. ИИК, БИК и банк почти всегда принадлежат seller.

Правила:
- НИЧЕГО не выдумывай. Если значения нет в документе — пустая строка "" (для чисел 0).
- Даты в формате ГГГГ-ММ-ДД. Числа — без пробелов, дробная часть через точку.
- total — итог К ОПЛАТЕ (с НДС). vat_amount — сумма НДС (0, если без НДС). vat_rate — ставка в процентах (16, 12, 10, 5, 0) или null, если «без НДС».
- prices_include_vat — true, если цены в строках указаны с НДС.
- lines — все строки таблицы товаров/услуг: name, qty, unit (шт, услуга, кг...), price, amount.
- currency — KZT, USD, RUB или EUR."""


class AIError(Exception):
    pass


class AIUnavailable(AIError):
    """Сервис ИИ не отвечает: документ не виноват, его нужно попробовать позже."""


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


def _user_prompt(text: str, extra: str, our_company: dict, images: bool = False) -> str:
    parts = []
    if our_company.get("bin"):
        parts.append(f"Наша компания: {our_company.get('name', '')}, БИН {our_company['bin']}. "
                     "Это поможет понять, кто продавец, а кто покупатель.")
    if extra:
        parts.append("Сопроводительный текст (письмо/уточнения):\n" + extra[:6000])
    if images:
        parts.append("Документ — на изображениях.")
        if text:
            parts.append("Черновик текста от программы чтения (в нём бывают ошибки, верь картинке):\n" + text[:8000])
    else:
        parts.append("Текст документа:\n" + text[:20000])
    parts.append("Верни только JSON.")
    return "\n\n".join(parts)


# Для тестов можно подменить ответ ИИ: словарём или функцией (задача, текст) → словарь
_mock_response = None


def set_mock(response) -> None:
    global _mock_response
    _mock_response = response


def _mock(task: str, text: str) -> dict:
    r = _mock_response(task, text) if callable(_mock_response) else _mock_response
    return json.loads(json.dumps(r))


def _ask(system: str, prompt: str, images: list[bytes], schema: dict) -> str:
    cfg = _cfg()
    model = cfg["vision_model"] if images else cfg["model"]
    return (_openai if cfg["provider"] == "openai" else _ollama)(cfg, model, system, prompt, images, schema)


def recognize(text: str, images: list[bytes], extra: str = "", doc_type: str = "", hint: str = "") -> tuple[dict, str]:
    """Возвращает (данные, сырой ответ модели). doc_type — вид, который узнал алгоритм: по нему берётся скилл."""
    if _mock_response is not None:
        return _mock("recognize", text), "mock"
    system = SYSTEM + "\n\n" + doc_skills.prompt_for(doc_type) + ("\n\n" + hint if hint else "")
    raw = _ask(system, _user_prompt(text, extra, db.get_setting("company"), bool(images)), images, SCHEMA)
    return _parse_json(raw), raw


# ---------- повторное чтение спорных полей ----------

REREAD = {
    "number": "номер документа из заголовка (не номер договора)",
    "date": "дата документа из заголовка, ГГГГ-ММ-ДД",
    "total": "итоговая сумма к оплате с НДС, число",
    "seller.bin": "БИН/ИИН поставщика (исполнителя, отправителя), 12 цифр",
    "buyer.bin": "БИН/ИИН покупателя (заказчика, получателя), 12 цифр",
    "seller.iik": "ИИК поставщика: KZ и 18 знаков",
    "seller.bik": "БИК банка поставщика, 8 знаков",
}


def reread(text: str, images: list[bytes], paths: list[str]) -> dict:
    """Второе, независимое чтение только нескольких полей. Первый ответ модели не показываем, чтобы не подсказывать."""
    if _mock_response is not None:
        got = _mock("reread", text)
        return {p: got.get(p) for p in paths}
    keys = {p.replace(".", "_"): p for p in paths}
    schema = {"type": "object", "properties": {k: {"type": "string"} for k in keys}, "required": list(keys)}
    system = ("Ты сверяешь реквизиты документа. Найди только перечисленные поля и перепиши их посимвольно. "
              "Если поле не видно или есть сомнение — пустая строка. Верни JSON.")
    prompt = "Поля:\n" + "\n".join(f"- {k}: {REREAD[p]}" for k, p in keys.items())
    # черновик текста сюда не даём: иначе модель повторит ошибку программы чтения
    prompt += "\n\nДокумент — на изображениях." if images else "\n\nТекст документа:\n" + text[:20000]
    got = _parse_json(_ask(system, prompt, images, schema))
    return {p: got.get(k) for k, p in keys.items()}


def classify_page(image: bytes) -> dict:
    """Короткий вопрос по одной странице, когда алгоритм не понял, начался ли новый документ."""
    if _mock_response is not None:
        return _mock("classify", "")
    types = ["invoice", "sf", "avr", "waybill", "other"]
    schema = {"type": "object", "properties": {"first_page": {"type": "boolean"},
                                                "doc_type": {"type": "string", "enum": types}},
              "required": ["first_page", "doc_type"]}
    system = ("Ты сортируешь пачку сканов бухгалтерии. first_page = true, если на странице есть шапка или заголовок, "
              "то есть с неё начинается документ; false, если это продолжение таблицы, подписи или приложение. "
              "doc_type: invoice — счёт на оплату, sf — счёт-фактура, avr — акт выполненных работ, "
              "waybill — накладная, other — другое. Верни JSON.")
    return _parse_json(_ask(system, "Определи страницу на изображении.", [image], schema))


def _ollama(cfg: dict, model: str, system: str, prompt: str, images: list[bytes], schema: dict) -> str:
    msg = {"role": "user", "content": prompt}
    if images:
        msg["images"] = [base64.b64encode(i).decode() for i in images]
    body = {"model": model, "stream": False, "format": schema,
            "messages": [{"role": "system", "content": system}, msg],
            "options": {"temperature": 0, "num_ctx": 16384}}
    try:
        r = httpx.post(cfg["url"].rstrip("/") + "/api/chat", json=body, timeout=float(cfg.get("timeout") or 300))
    except httpx.TimeoutException:
        raise AIError("ИИ не успел прочитать документ за отведённое время (Настройки → " + config.AI_NAME + " → Таймаут)")
    except httpx.HTTPError as e:
        raise AIUnavailable(f"Ollama недоступна по адресу {cfg['url']}: {e}. Запущена ли Ollama?")
    if r.status_code == 404:
        raise AIUnavailable(f"Модель «{model}» не найдена в Ollama. Скачайте её: ollama pull {model}")
    if r.status_code != 200:
        raise AIError(f"Ollama ответила ошибкой {r.status_code}: {r.text[:300]}")
    return r.json()["message"]["content"]


def _openai(cfg: dict, model: str, system: str, prompt: str, images: list[bytes], schema: dict) -> str:
    content: list | str = prompt
    if images:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(i).decode()}}
            for i in images]
    body = {"model": model, "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system + "\n\nJSON-схема:\n" + json.dumps(schema, ensure_ascii=False)},
                         {"role": "user", "content": content}]}
    headers = {"Authorization": f"Bearer {cfg.get('api_key') or 'none'}"}
    url = cfg["url"].rstrip("/")
    if not url.endswith("/v1"):
        url += "/v1"
    try:
        r = httpx.post(url + "/chat/completions", json=body, headers=headers,
                       timeout=float(cfg.get("timeout") or 300))
    except httpx.TimeoutException:
        raise AIError("ИИ-сервис не ответил за отведённое время")
    except httpx.HTTPError as e:
        raise AIUnavailable(f"ИИ-сервис недоступен: {e}")
    if r.status_code in (429, 502, 503):
        raise AIUnavailable(f"ИИ-сервис перегружен ({r.status_code})")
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


def chat(messages: list[dict], context: str) -> str:
    """Обычный текстовый ответ помощника. messages: [{"role": "user"|"assistant", "content": ...}]."""
    if _chat_mock is not None:
        return _chat_mock
    cfg = _cfg()
    system = CHAT_SYSTEM + "\n\nСводка на сейчас:\n" + context
    msgs = [{"role": "system", "content": system}] + messages[-12:]
    timeout = float(cfg.get("timeout") or 300)
    try:
        if cfg["provider"] == "openai":
            url = cfg["url"].rstrip("/")
            if not url.endswith("/v1"):
                url += "/v1"
            r = httpx.post(url + "/chat/completions", timeout=timeout,
                           headers={"Authorization": f"Bearer {cfg.get('api_key') or 'none'}"},
                           json={"model": cfg["model"], "temperature": 0.3, "messages": msgs})
            if r.status_code != 200:
                raise AIError(f"ИИ-сервис ответил ошибкой {r.status_code}: {r.text[:300]}")
            return r.json()["choices"][0]["message"]["content"].strip()
        r = httpx.post(cfg["url"].rstrip("/") + "/api/chat", timeout=timeout,
                       json={"model": cfg["model"], "stream": False, "messages": msgs,
                             "options": {"temperature": 0.3, "num_ctx": 8192}})
    except httpx.HTTPError as e:
        raise AIError(f"ИИ недоступен: {e}")
    if r.status_code != 200:
        raise AIError(f"Ollama ответила ошибкой {r.status_code}: {r.text[:300]}")
    return r.json()["message"]["content"].strip()
