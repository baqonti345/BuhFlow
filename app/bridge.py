"""Мост к 1С без веб-сервера.

Когда базу 1С нельзя опубликовать (нет IIS/Apache или прав администратора),
в 1С открывают обработку «Подключение BuhFlow» (tools/1c/ПодключениеBuhFlow.bsl).
Она раз в секунду спрашивает у BuhFlow, нет ли запросов, выполняет их в базе
и возвращает ответ в формате стандартного интерфейса OData. Для остального
кода BuhFlow это выглядит как обычное подключение по OData.
"""
import itertools
import threading
import time
from urllib.parse import unquote

import httpx

PREFIX = "/odata/standard.odata/"
WAIT_RESULT = 120  # сколько ждать ответа 1С на один запрос, сек
ONLINE_GAP = 15    # 1С считается подключённой, если опрашивала нас не позже, сек

_cond = threading.Condition()
_queue: list[dict] = []
_waiting: dict[int, dict] = {}
_ids = itertools.count(1)
state = {"last_poll": 0.0, "info": {}, "done": 0}


def online() -> bool:
    return time.time() - state["last_poll"] < ONLINE_GAP


def status() -> dict:
    return {"online": online(), "last_poll": state["last_poll"], "info": state["info"], "done": state["done"]}


class Transport(httpx.BaseTransport):
    """httpx-транспорт: вместо HTTP-запроса кладёт его в очередь для обработки 1С."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if not online():
            raise httpx.ConnectError(
                "1С не подключена: откройте в 1С обработку «Подключение BuhFlow» (C:\\1C_TEST_BuhFlow\\ПодключениеBuhFlow.epf)",
                request=request)
        path = unquote(request.url.path)
        path = path.split(PREFIX, 1)[1] if PREFIX in path else path.lstrip("/")
        query: dict[str, str] = {}
        for k, v in request.url.params.multi_items():
            query[k] = v
        item = {"id": next(_ids), "method": request.method, "path": path, "query": query,
                "body": request.content.decode("utf-8") if request.content else ""}
        slot = {"event": threading.Event()}
        with _cond:
            _waiting[item["id"]] = slot
            _queue.append(item)
            _cond.notify_all()
        if not slot["event"].wait(WAIT_RESULT):
            with _cond:
                _waiting.pop(item["id"], None)
                if item in _queue:
                    _queue.remove(item)
            raise httpx.ReadTimeout(f"1С не ответила за {WAIT_RESULT} с", request=request)
        r = slot["response"]
        return httpx.Response(int(r.get("status") or 200),
                              headers={"Content-Type": r.get("content_type") or "application/json; charset=utf-8"},
                              content=(r.get("body") or "").encode("utf-8"), request=request)


def next_request(wait: float = 1.0) -> dict | None:
    """Вызывает обработка 1С: отдаёт очередной запрос или None."""
    wait = max(0.0, min(float(wait), 25.0))
    deadline = time.time() + wait
    with _cond:
        state["last_poll"] = time.time()
        while not _queue:
            left = deadline - time.time()
            if left <= 0:
                break
            _cond.wait(left)
        state["last_poll"] = time.time()
        return _queue.pop(0) if _queue else None


def put_result(req_id: int, result: dict) -> bool:
    state["last_poll"] = time.time()
    with _cond:
        slot = _waiting.pop(int(req_id), None)
    if not slot:
        return False
    slot["response"] = result
    state["done"] += 1
    slot["event"].set()
    return True


def hello(info: dict) -> None:
    state["last_poll"] = time.time()
    state["info"] = {k: str(v)[:200] for k, v in (info or {}).items()}


def reset() -> None:
    """Для тестов."""
    with _cond:
        _queue.clear()
        _waiting.clear()
    state.update(last_poll=0.0, info={}, done=0)
